"""Harvest val_v2 Shard S3 (s3_multimodal_visual_chem): 22 retracted positives +
22 paired hard negatives, STRICTLY no companion Excel on either side.

Reads (read-only):
  benchmarks/val_v2/pools/s3_multimodal_visual_chem_pool.json
  benchmarks/val_v2/manifests/exclusion_index.json (via val_v2_lib)
  benchmarks/val_v2/scripts/val_v2_lib.py

Writes ONLY inside benchmarks/val_v2/shards/s3_multimodal_visual_chem/.

Design:
  - Batch OpenAlex enrichment for all 1,500 pool DOIs (cached in cache/http).
  - Pre-filter: excluded DOIs, excluded ORCIDs/OpenAlex author IDs, OpenAlex
    is_retracted, OA status (ranked, not hard-required).
  - Positives acquired in parallel waves (ThreadPoolExecutor, 8 workers) with
    val_v2_lib.acquire_clean_pdf(allow_strip=True) -> clean audit, page-1 title
    check, metadata sanitized.  Prefer embedded_images >= 2.
  - Negatives paired sequentially per positive (Tier-1 same journal +-1/+-2 yr,
    Tier-2 same topic/publisher), naturally clean (allow_strip=False),
    require_tabular=False so companion_files=[] and
    has_tabular_companion=False on BOTH sides (pair-level Excel parity).
  - Modality targets: image_reuse 11, image_tamper 9, table_source_data 2
    (processed tamper-first because that pool slice is scarcest), >=5 pairs
    with domain chem_materials, per-journal cap floor(0.35*22)=7 positives.
  - Checkpoint: full state in cache/checkpoint.json after every pair;
    shard_positives/negatives/pairs/funnel rewritten every 5 pairs.
    Resumable: re-running continues from checkpoint; unreferenced PDFs in
    pos_pdfs/neg_pdfs are removed as orphans at startup and at the end.

Usage:
  D:\\ManuSift\\.venv\\Scripts\\python.exe -X utf8 scripts/run_s3.py [--fresh] [--workers 8]
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import shutil
import sys
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
import pikepdf

ROOT = Path(r"D:\ManuSift")
SHARD_ID = "s3_multimodal_visual_chem"
COHORT = "multimodal_non_excel"
SHARD_DIR = ROOT / "benchmarks" / "val_v2" / "shards" / SHARD_ID
POOL_PATH = ROOT / "benchmarks" / "val_v2" / "pools" / "s3_multimodal_visual_chem_pool.json"
SCRIPTS_DIR = ROOT / "benchmarks" / "val_v2" / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))
import val_v2_lib as v2  # noqa: E402

POS_DIR = SHARD_DIR / "pos_pdfs"
NEG_DIR = SHARD_DIR / "neg_pdfs"
CACHE_DIR = SHARD_DIR / "cache"
HTTP_CACHE = CACHE_DIR / "http"
TMP_DIR = SHARD_DIR / "_tmp"
CHECKPOINT = CACHE_DIR / "checkpoint.json"

TARGET_PAIRS = 22
MODALITY_TARGETS = {"image_tamper": 9, "image_reuse": 11, "table_source_data": 2}
MODALITY_ORDER = ["image_tamper", "image_reuse", "table_source_data"]
CHEM_MIN_PAIRS = 5
MAX_JOURNAL_POS = 7  # floor(0.35 * 22) = 7 (7/22 = 31.8% <= 35%)
PREFIX_RANK = {"10.1371": 0, "10.3390": 1, "10.3389": 2, "10.1007": 3, "10.7759": 3, "10.1155": 4}

LOCK = threading.Lock()
# When True (repair pass), positive acquisition uses the enhanced route:
# lib acquire first, then strip_v3 (character-stream, ToUnicode-aware
# watermark removal) plus extra OA sources (PMC S3 / PMC page / Unpaywall /
# Semantic Scholar).  The main harvest uses the stock val_v2_lib path only.
ENHANCED_ACQUIRE = False


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def journal_key(rec: dict) -> str:
    return (rec.get("journal") or "").strip().lower()


# ---------------------------------------------------------------- state -----
class State:
    def __init__(self) -> None:
        self.positives: list[dict] = []
        self.negatives: list[dict] = []
        self.pairs: list[dict] = []
        self.reserve: list[dict] = []  # clean positives not (yet) paired
        self.failed_pos_dois: set[str] = set()
        self.neg_failed_dois: set[str] = set()
        self.neg_lowimg_dois: set[str] = set()
        self.funnel: Counter = Counter()

    @property
    def used_pos_dois(self) -> set[str]:
        s = {r["doi"] for r in self.positives} | {r["doi"] for r in self.reserve}
        return s

    @property
    def used_neg_dois(self) -> set[str]:
        return {r["doi"] for r in self.negatives}

    @property
    def used_shas(self) -> set[str]:
        s = {r["pdf_sha256"] for r in self.positives} | {r["pdf_sha256"] for r in self.negatives}
        s |= {r["pdf_sha256"] for r in self.reserve}
        return s

    def modality_count(self, mod: str) -> int:
        return sum(1 for r in self.positives if r.get("modality") == mod)

    def chem_pairs(self) -> int:
        return sum(1 for r in self.positives if r.get("domain") == "chem_materials")

    def journal_counts(self) -> Counter:
        return Counter(journal_key(r) for r in self.positives)

    def next_pair_seq(self) -> int:
        return len(self.pairs) + 1

    def save_checkpoint(self) -> None:
        data = {
            "positives": self.positives,
            "negatives": self.negatives,
            "pairs": self.pairs,
            "reserve": self.reserve,
            "failed_pos_dois": sorted(self.failed_pos_dois),
            "neg_failed_dois": sorted(self.neg_failed_dois),
            "neg_lowimg_dois": sorted(self.neg_lowimg_dois),
            "funnel": dict(self.funnel),
        }
        write_json_atomic(CHECKPOINT, data)

    @classmethod
    def load(cls) -> "State":
        st = cls()
        if CHECKPOINT.exists():
            d = json.loads(CHECKPOINT.read_text(encoding="utf-8"))
            st.positives = d.get("positives") or []
            st.negatives = d.get("negatives") or []
            st.pairs = d.get("pairs") or []
            st.reserve = d.get("reserve") or []
            st.failed_pos_dois = set(d.get("failed_pos_dois") or [])
            st.neg_failed_dois = set(d.get("neg_failed_dois") or [])
            st.neg_lowimg_dois = set(d.get("neg_lowimg_dois") or [])
            st.funnel = Counter(d.get("funnel") or {})
        return st


def write_shard_outputs(st: State, *, final: bool = False) -> None:
    pos = sorted(st.positives, key=lambda r: r.get("pair_id") or "")
    neg = sorted(st.negatives, key=lambda r: r.get("pair_id") or "")
    pairs = sorted(st.pairs, key=lambda r: r.get("pair_id") or "")
    write_json_atomic(SHARD_DIR / "shard_positives.json", pos)
    write_json_atomic(SHARD_DIR / "shard_negatives.json", neg)
    write_json_atomic(SHARD_DIR / "shard_pairs.json", pairs)
    funnel = build_funnel(st, final=final)
    write_json_atomic(SHARD_DIR / "shard_funnel.json", funnel)


def build_funnel(st: State, *, final: bool = False) -> dict:
    by_mod = dict(Counter(r.get("modality") for r in st.positives))
    by_dom = dict(Counter(r.get("domain") for r in st.positives))
    by_method = dict(Counter(r.get("acquisition_method") for r in st.positives))
    neg_method = dict(Counter(r.get("acquisition_method") for r in st.negatives))
    journals = Counter(journal_key(r) for r in st.positives)
    tier = dict(Counter(str(r.get("match_tier")) for r in st.negatives))
    return {
        "shard": SHARD_ID,
        "cohort": COHORT,
        "target_pairs": TARGET_PAIRS,
        "achieved_pos": len(st.positives),
        "achieved_neg": len(st.negatives),
        "achieved_pairs": len(st.pairs),
        "modality_targets": MODALITY_TARGETS,
        "achieved_by_modality": by_mod,
        "achieved_by_domain": by_dom,
        "chem_materials_pairs": st.chem_pairs(),
        "chem_materials_min": CHEM_MIN_PAIRS,
        "max_journal_share": 0.35,
        "max_journal_pos_cap": MAX_JOURNAL_POS,
        "top_journals_pos": journals.most_common(10),
        "distinct_journals_pos": len(journals),
        "achieved_pos_by_method": by_method,
        "achieved_neg_by_method": neg_method,
        "neg_match_tiers": tier,
        "watermark_stripped_pos": sum(1 for r in st.positives if r.get("watermark_stripped")),
        "watermark_stripped_neg": sum(1 for r in st.negatives if r.get("watermark_stripped")),
        "pos_embedded_ge2": sum(1 for r in st.positives if (r.get("embedded_images") or 0) >= 2),
        "neg_embedded_ge2": sum(1 for r in st.negatives if (r.get("embedded_images") or 0) >= 2),
        "reserve_clean_unpaired_pos": len(st.reserve),
        "final": final,
        "funnel": dict(st.funnel),
    }


def cleanup_orphans(st: State) -> None:
    keep = {str(Path(r["pdf_path"])) for r in st.positives + st.negatives + st.reserve}
    removed = 0
    for d in (POS_DIR, NEG_DIR):
        if not d.exists():
            continue
        for p in d.glob("*.pdf"):
            if str(p) not in keep:
                p.unlink(missing_ok=True)
                removed += 1
    if removed:
        print(f"[cleanup] removed {removed} orphan PDFs", flush=True)


# ------------------------------------------------------------ candidates ----
def enrich_candidates(pool: dict, oa_map: dict[str, dict], excl: dict[str, set[str]], st: State) -> dict[str, list[dict]]:
    """Filter + rank pool candidates per modality. Returns ordered lists."""
    by_mod: dict[str, list[dict]] = {m: [] for m in MODALITY_ORDER}
    for cand in pool["candidates"]:
        doi = v2.norm_doi(cand.get("doi"))
        if not doi or doi in excl["dois"]:
            st.funnel["prefilter_excluded_doi"] += 1
            continue
        oa = oa_map.get(doi)
        if oa is None:
            st.funnel["prefilter_oa_missing"] += 1
            continue
        st.funnel["prefilter_oa_found"] += 1
        authors = v2.extract_authors_from_oa(oa)
        if v2.overlaps_excluded_authors(authors, excl):
            st.funnel["prefilter_excluded_author"] += 1
            continue
        rec = dict(cand)
        rec["doi"] = doi
        rec["_oa"] = oa
        rec["_authors"] = authors
        by_mod.setdefault(cand.get("modality") or "image_reuse", []).append(rec)

    ordered: dict[str, list[dict]] = {}
    for mod, lst in by_mod.items():
        def rank_key(c: dict):
            oa = c["_oa"]
            prefix = (c.get("prefix") or c["doi"].split("/")[0])
            return (
                0 if oa.get("is_retracted") else 1,
                0 if ((oa.get("open_access") or {}).get("is_oa")) else 1,
                PREFIX_RANK.get(prefix, 5),
                0 if c.get("domain") == "chem_materials" else 1,
                -(int(c.get("year") or 0)),
                c["doi"],
            )

        lst_sorted = sorted(lst, key=rank_key)
        st.funnel[f"candidates_{mod}"] = len(lst_sorted)
        st.funnel[f"candidates_{mod}_oa_retracted"] = sum(1 for c in lst_sorted if c["_oa"].get("is_retracted"))
        if mod == "table_source_data":
            ordered[mod] = lst_sorted  # PLOS/MDPI first: highest yield, need only 2
        else:
            ordered[mod] = diversify_by_journal(lst_sorted)
    return ordered


def diversify_by_journal(sorted_cands: list[dict]) -> list[dict]:
    """Round-robin over journals preserving the rank order within each journal."""
    ordered: list[dict] = []
    remaining = list(sorted_cands)
    counts: Counter = Counter()
    while remaining:
        best = min(range(len(remaining)), key=lambda i: (counts[(remaining[i].get("journal") or "").strip().lower()], i))
        c = remaining.pop(best)
        ordered.append(c)
        counts[(c.get("journal") or "").strip().lower()] += 1
    return ordered


# ------------------------------------------------- strip_v3 (repair) ----
# Character-stream, ToUnicode-aware lossless watermark removal used
# only by the repair pass (see acquire_enhanced).  Developed against
# Frontiers/MDPI stamped PDFs whose title labels and diagonal
# watermarks the stock stripper cannot remove (per-character Tj
# streams, nested/subtype-less form XObjects, notice paragraphs).
# Image XObjects are never modified.
WM_WORD = re.compile(r'\b(retracted|withdrawn)\b', re.I)
NOTICE_RE = re.compile(r'(has been retracted|has been withdrawn|retraction notice was|this paper has been|this article has been|article withdrawn|retracted\s*:\s*\d{1,2}\s+[a-z]+\s+\d{4})', re.I)


def _dst_text(hexstr: str) -> str:
    try:
        b = bytes.fromhex(hexstr)
    except Exception:
        return ''
    if len(b) >= 2 and len(b) % 2 == 0:
        try:
            return b.decode('utf-16-be')
        except Exception:
            pass
    return b.decode('latin-1', errors='ignore')


def parse_tounicode(data: bytes):
    """Parse a ToUnicode CMap -> (forward {code_bytes: str}, code_lengths, reverse {char: code_bytes})."""
    txt = data.decode('latin-1', errors='ignore')
    fwd: dict[bytes, str] = {}
    codelens: set[int] = set()
    for m in re.finditer(r'beginbfcodespacerange(.*?)endbfcodespacerange', txt, re.S):
        for a, _b in re.findall(r'<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>', m.group(1)):
            codelens.add(max(1, len(a) // 2))
    for m in re.finditer(r'beginbfchar(.*?)endbfchar', txt, re.S):
        for src, dst in re.findall(r'<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>', m.group(1)):
            try:
                fwd[bytes.fromhex(src)] = _dst_text(dst)
            except Exception:
                pass
    for m in re.finditer(r'beginbfrange(.*?)endbfrange', txt, re.S):
        body = m.group(1)
        for lo, _hi, arr in re.findall(r'<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*\[(.*?)\]', body, re.S):
            dsts = re.findall(r'<([0-9A-Fa-f]+)>', arr)
            lob = int(lo, 16)
            n = max(1, len(lo) // 2)
            for i, d in enumerate(dsts):
                try:
                    fwd[(lob + i).to_bytes(n, 'big')] = _dst_text(d)
                except Exception:
                    pass
        body2 = re.sub(r'\[.*?\]', '', body, flags=re.S)
        for lo, hi, dst in re.findall(r'<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>\s*<([0-9A-Fa-f]+)>', body2):
            lob = int(lo, 16)
            hib = int(hi, 16)
            n = max(1, len(lo) // 2)
            db = bytes.fromhex(dst)
            if len(db) >= 2 and len(db) % 2 == 0:
                base = int.from_bytes(db[-2:], 'big')
                prefix = db[:-2]
                for code in range(lob, hib + 1):
                    try:
                        fwd[code.to_bytes(n, 'big')] = (prefix + (base + (code - lob)).to_bytes(2, 'big')).decode('utf-16-be', errors='ignore')
                    except Exception:
                        pass
            elif db:
                base = db[0]
                for code in range(lob, hib + 1):
                    fwd[code.to_bytes(n, 'big')] = chr(base + (code - lob))
    if not codelens:
        codelens = {2} if any(len(k) == 2 for k in fwd) else {1}
    rev: dict[str, bytes] = {}
    for code, ch in fwd.items():
        if len(ch) == 1 and (ch not in rev or len(code) < len(rev[ch])):
            rev[ch] = code
    return fwd, codelens, rev


def build_font_maps(res):
    out: dict[str, tuple] = {}
    if res is None:
        return out
    try:
        fonts = res.get('/Font')
    except Exception:
        return out
    if not fonts:
        return out
    try:
        names = list(fonts.keys())
    except Exception:
        return out
    for name in names:
        try:
            f = fonts[name]
            tu = f.get('/ToUnicode') if hasattr(f, 'get') else None
            if tu is None:
                desc = f.get('/DescendantFonts') if hasattr(f, 'get') else None
                if desc and len(desc) > 0:
                    tu = desc[0].get('/ToUnicode')
            if isinstance(tu, pikepdf.Stream):
                out[str(name)] = parse_tounicode(tu.read_bytes())
        except Exception:
            continue
    return out


def decode_bytes(b: bytes, fmap=None) -> str:
    if fmap:
        fwd, codelens, _rev = fmap
        out = []
        i = 0
        while i < len(b):
            matched = False
            for n in sorted(codelens, reverse=True):
                chunk = b[i:i + n]
                if len(chunk) == n and chunk in fwd:
                    out.append(fwd[chunk])
                    i += n
                    matched = True
                    break
            if not matched:
                c = b[i]
                out.append(chr(c) if 32 <= c < 127 else '')
                i += 1
        return ''.join(out)
    return decode_str(b)


def decode_str(o) -> str:
    try:
        b = bytes(o)
    except Exception:
        return str(o)
    if b.startswith(b'\xfe\xff'):
        try:
            return b[2:].decode('utf-16-be', errors='ignore')
        except Exception:
            pass
    if len(b) >= 2 and b[0] == 0 and b[1] != 0:
        try:
            return b.decode('utf-16-be', errors='ignore')
        except Exception:
            pass
    return b.decode('latin-1', errors='ignore')


def clean_text(t: str) -> str:
    # remove "RETRACTED:"/"WITHDRAWN:" prefix labels and bare words, tidy spaces
    # (no word-boundary requirement: Tj operands may glue the word to neighbours)
    t = re.sub(r'(retracted|withdrawn)\s*[:\-]?\s*', '', t, flags=re.I)
    t = re.sub(r'\s+', ' ', t).strip()
    t = re.sub(r'\s+([.,;])', r'\1', t)
    return t.strip(' :')


def contains_wm_bytes(data: bytes) -> bool:
    if re.search(rb'retracted|withdrawn', data, re.I):
        return True
    if 'RETRACTED'.encode('utf-16-be') in data or 'Retracted'.encode('utf-16-be') in data:
        return True
    return False


def op_text(operands) -> str:
    parts = []
    for o in operands:
        if isinstance(o, pikepdf.Array):
            for el in o:
                if isinstance(el, pikepdf.String):
                    parts.append(decode_str(el))
        elif isinstance(o, pikepdf.String):
            parts.append(decode_str(o))
    return ''.join(parts)


def op_text_spaced(operands) -> str:
    """TJ element strings joined with spaces (word-level reconstruction for
    detection; TJ arrays glue words without spaces when joined with '')."""
    parts = []
    for o in operands:
        if isinstance(o, pikepdf.Array):
            for el in o:
                if isinstance(el, pikepdf.String):
                    parts.append(decode_str(el))
        elif isinstance(o, pikepdf.String):
            parts.append(decode_str(o))
    return ' '.join(parts)


def _str_bytes(o) -> bytes:
    try:
        return bytes(o)
    except Exception:
        return str(o).encode('latin-1', errors='ignore')


def op_text_font(operands, fmap, spaced: bool = False) -> str:
    parts = []
    for o in operands:
        if isinstance(o, pikepdf.Array):
            for el in o:
                if isinstance(el, pikepdf.String):
                    parts.append(decode_bytes(_str_bytes(el), fmap))
        elif isinstance(o, pikepdf.String):
            parts.append(decode_bytes(_str_bytes(o), fmap))
    return (' ' if spaced else '').join(parts)


def clean_operands_font(operands, operator, fmap):
    """Clean string operands; with a ToUnicode map, re-encode cleaned text
    back into the font's glyph codes. Returns None if re-encoding is not
    possible for some character (caller then drops the whole operation)."""
    if not fmap:
        return clean_operands(operands, operator)
    _fwd, _cl, rev = fmap

    def encode_text(t: str):
        out = b''
        for ch in t:
            code = rev.get(ch)
            if code is None:
                return None
            out += code
        return out

    def clean_element(el):
        t = decode_bytes(_str_bytes(el), fmap)
        ct = clean_text(t)
        if ct == t:
            return el
        if not ct:
            return None  # drop element
        enc = encode_text(ct)
        if enc is None:
            return 'FAIL'
        return pikepdf.String(enc)

    op = str(operator)
    new = []
    for o in operands:
        if op == 'TJ' and isinstance(o, pikepdf.Array):
            arr = pikepdf.Array()
            for el in o:
                if isinstance(el, pikepdf.String):
                    r = clean_element(el)
                    if r == 'FAIL':
                        return None
                    if r is not None:
                        arr.append(r)
                else:
                    arr.append(el)
            new.append(arr)
        elif isinstance(o, pikepdf.String):
            r = clean_element(o)
            if r == 'FAIL':
                return None
            new.append(r if r is not None else pikepdf.String(b''))
        else:
            new.append(o)
    return new


def clean_operands(operands, operator):
    """Return new operands with retracted words removed from string elements."""
    op = str(operator)
    new = []
    for o in operands:
        if op in ('TJ',) and isinstance(o, pikepdf.Array):
            arr = pikepdf.Array()
            for el in o:
                if isinstance(el, pikepdf.String):
                    ct = clean_text(decode_str(el))
                    if ct:
                        arr.append(pikepdf.String(ct))
                else:
                    arr.append(el)
            new.append(arr)
        elif isinstance(o, pikepdf.String):
            ct = clean_text(decode_str(o))
            new.append(pikepdf.String(ct))
        else:
            new.append(o)
    return new


NOTICE_SQUASHED = ('hasbeenretracted', 'hasbeenwithdrawn', 'retractionnoticewas',
                   'thispaperhasbeen', 'thisarticlehasbeen', 'articlewithdrawn')
DATE_NOTICE_RE = re.compile(r'retracted\s*:\s*\d{1,2}\s+[a-z]+\s+\d{4}', re.I)


def _encode_element(text: str, fmap):
    """Re-encode cleaned element text into glyph-code bytes. None on failure."""
    if fmap:
        rev = fmap[2]
        out = b''
        for ch in text:
            code = rev.get(ch)
            if code is None:
                return None
            out += code
        return out
    try:
        return text.encode('latin-1')
    except Exception:
        return None


def _process_block(block_ops, font_maps):
    """Sanitise one BT..ET block at the character-stream level.

    Some producers emit one Tj per character, so the word RETRACTED may be
    spread across many operations.  We therefore build the block's decoded
    character stream (ToUnicode-aware), locate retracted/withdrawn spans
    and retraction-notice spans in whitespace-squashed coordinates, map
    them back to elements, and delete/rebuild only the affected string
    elements.  Non-text operators pass through; images are never touched.
    """
    # --- collect elements with font/size context -------------------------
    elements = []          # dicts: op_idx, arr_idx (None for single-string ops), text, fmap, size
    op_font = []           # per-op (font_name, size, fmap) snapshot
    cur_font = None
    cur_size = 0.0
    for oi, (operands, operator) in enumerate(block_ops):
        op_str = str(operator)
        if op_str == 'Tf':
            try:
                if len(operands) >= 2:
                    cur_font = str(operands[0])
                    cur_size = float(operands[1])
            except Exception:
                pass
        fmap = font_maps.get(cur_font) if (font_maps and cur_font) else None
        op_font.append((cur_font, cur_size, fmap))
        if op_str == 'TJ':
            for o in operands:
                if isinstance(o, pikepdf.Array):
                    for ai, el in enumerate(o):
                        if isinstance(el, pikepdf.String):
                            elements.append({
                                'op': oi, 'arr': ai, 'fmap': fmap, 'size': cur_size,
                                'text': decode_bytes(_str_bytes(el), fmap),
                            })
        elif op_str in ('Tj', "'", '"'):
            for ai, o in enumerate(operands):
                if isinstance(o, pikepdf.String):
                    elements.append({
                        'op': oi, 'arr': ai, 'fmap': fmap, 'size': cur_size,
                        'text': decode_bytes(_str_bytes(o), fmap),
                    })
    if not elements:
        return list(block_ops)

    concat = ''.join(e['text'] for e in elements)
    starts = []
    pos = 0
    for e in elements:
        starts.append(pos)
        pos += len(e['text'])
    ends = [starts[i] + len(elements[i]['text']) for i in range(len(elements))]

    # whitespace-squashed coordinates -> concat coordinates
    squash_map = []
    squashed_chars = []
    for i, ch in enumerate(concat):
        if not ch.isspace():
            squash_map.append(i)
            squashed_chars.append(ch.lower())
    squashed = ''.join(squashed_chars)

    remove_spans: list[tuple[int, int]] = []   # spans in concat coordinates to delete chars from
    drop_elements: set[int] = set()            # element indexes to drop entirely

    def add_span_from_squashed(a: int, b: int) -> None:
        if a >= len(squash_map) or b <= a:
            return
        ca = squash_map[a]
        cb = squash_map[min(b, len(squash_map)) - 1] + 1
        remove_spans.append((ca, cb))

    for word in ('retracted', 'withdrawn'):
        start = 0
        while True:
            j = squashed.find(word, start)
            if j < 0:
                break
            add_span_from_squashed(j, j + len(word))
            # swallow a following ':' label separator (in squashed coords)
            k = j + len(word)
            if k < len(squash_map) and concat[squash_map[k]] == ':':
                add_span_from_squashed(k, k + 1)
            start = j + len(word)
    for pat in NOTICE_SQUASHED:
        start = 0
        while True:
            j = squashed.find(pat, start)
            if j < 0:
                break
            add_span_from_squashed(j, j + len(pat))
            # drop whole elements intersecting the notice span
            ca = squash_map[j]
            cb = squash_map[min(j + len(pat), len(squash_map)) - 1] + 1
            for ei in range(len(elements)):
                if starts[ei] < cb and ends[ei] > ca:
                    drop_elements.add(ei)
            start = j + len(pat)

    # per-element notice / date-notice / display-size drops
    for ei, e in enumerate(elements):
        t = e['text']
        if e['size'] >= 36 and t.strip():
            drop_elements.add(ei)
        elif NOTICE_RE.search(t) or DATE_NOTICE_RE.search(t):
            drop_elements.add(ei)

    if not remove_spans and not drop_elements:
        return list(block_ops)

    def element_new_text(ei: int):
        """Cleaned text for element ei, or None if dropped, or 'FAIL'."""
        if ei in drop_elements:
            return None
        e = elements[ei]
        t = e['text']
        s, en = starts[ei], ends[ei]
        chars = list(t)
        removed = False
        for ci in range(len(chars)):
            g = s + ci
            for a, b in remove_spans:
                if a <= g < b:
                    chars[ci] = ''
                    removed = True
                    break
        if not removed:
            return t
        nt = clean_text(''.join(chars))
        return nt if nt else None

    # --- rebuild ops ------------------------------------------------------
    new_ops = []
    # group element indexes by op
    by_op: dict[int, list[int]] = {}
    for ei, e in enumerate(elements):
        by_op.setdefault(e['op'], []).append(ei)

    for oi, (operands, operator) in enumerate(block_ops):
        op_str = str(operator)
        if oi not in by_op:
            new_ops.append((operands, operator))
            continue
        eis = by_op[oi]
        if op_str == 'TJ':
            arr_obj = None
            for o in operands:
                if isinstance(o, pikepdf.Array):
                    arr_obj = o
                    break
            if arr_obj is None:
                new_ops.append((operands, operator))
                continue
            new_arr = pikepdf.Array()
            fail = False
            for el in arr_obj:
                if not isinstance(el, pikepdf.String):
                    new_arr.append(el)
            # rebuild in original order using element records
            new_arr = pikepdf.Array()
            arr_elements = [ei for ei in eis]
            # map element index by array position
            str_positions = [ai for ai, el in enumerate(arr_obj) if isinstance(el, pikepdf.String)]
            pos_to_ei = {elements[ei]['arr']: ei for ei in eis}
            for ai, el in enumerate(arr_obj):
                if not isinstance(el, pikepdf.String):
                    new_arr.append(el)
                    continue
                ei = pos_to_ei.get(ai)
                if ei is None:
                    new_arr.append(el)
                    continue
                nt = element_new_text(ei)
                if nt is None:
                    continue
                if nt == elements[ei]['text']:
                    new_arr.append(el)
                else:
                    enc = _encode_element(nt, elements[ei]['fmap'])
                    if enc is None:
                        fail = True
                        break
                    new_arr.append(pikepdf.String(enc))
            if fail:
                continue  # drop whole op
            if len(new_arr) == 0:
                continue
            new_operands = [new_arr if isinstance(o, pikepdf.Array) else o for o in operands]
            new_ops.append((new_operands, operator))
        else:
            # single-string ops: Tj, ', "
            new_operands = list(operands)
            fail = False
            dropped = False
            for ei in eis:
                ai = elements[ei]['arr']
                nt = element_new_text(ei)
                if nt is None:
                    dropped = True
                    break
                if nt != elements[ei]['text']:
                    enc = _encode_element(nt, elements[ei]['fmap'])
                    if enc is None:
                        fail = True
                        break
                    new_operands[ai] = pikepdf.String(enc)
            if fail or dropped:
                continue
            new_ops.append((new_operands, operator))
    return new_ops


TEXT_RUN_OPS = {'BT', 'ET', 'Tf', 'Td', 'TD', 'Tm', 'T*', 'TL', 'Tw', 'Tc', 'Tz',
                'Ts', 'Tr', 'Tj', 'TJ', "'", '"', 'BDC', 'BMC', 'EMC'}


def process_ops(ops, font_maps=None):
    """Sanitise a content stream.

    The stream is segmented into maximal runs of text-state operations
    (graphics operators break a run).  Each run is processed at the
    character-stream level (_process_block), so a word spread across many
    single-character BT blocks (Frontiers style) is still detected and
    removed glyph-by-glyph.  Images are never modified.
    """
    new_ops = []
    run: list = []

    def flush():
        if run:
            new_ops.extend(_process_block(run, font_maps))
            run.clear()

    for operands, operator in ops:
        if str(operator) in TEXT_RUN_OPS:
            run.append((operands, operator))
        else:
            flush()
            new_ops.append((operands, operator))
    flush()
    return new_ops


def strip_v3(raw_pdf: Path, out_pdf: Path):
    try:
        with pikepdf.open(raw_pdf) as pdf:
            if pdf.is_encrypted or len(pdf.pages) < 3:
                return None
            root = pdf.Root
            if '/OCProperties' in root:
                ocp = root['/OCProperties']
                if '/OCGs' in ocp:
                    keep = []
                    for ocg in ocp['/OCGs']:
                        nm = str(ocg.get('/Name', ''))
                        if not v2.sl.WATERMARK_WORD_RE.search(nm) and 'watermark' not in nm.lower():
                            keep.append(ocg)
                    ocp['/OCGs'] = pikepdf.Array(keep)
            # annotations per page (lib logic)
            for page in pdf.pages:
                if '/Annots' in page:
                    keep_annots = []
                    for ann in page['/Annots']:
                        try:
                            aobj = ann.get_object() if hasattr(ann, 'get_object') else ann
                            sub = str(aobj.get('/Subtype', ''))
                            txt = f"{aobj.get('/Contents','')} {aobj.get('/T','')} {aobj.get('/Name','')} {aobj.get('/Subj','')}"
                            drop = sub in ('/Watermark', '/Stamp') or v2.sl.WATERMARK_WORD_RE.search(txt)
                            if not drop and '/AP' in aobj and '/N' in aobj['/AP']:
                                apn = aobj['/AP']['/N']
                                if isinstance(apn, pikepdf.Stream) and contains_wm_bytes(apn.read_bytes()):
                                    drop = True
                            if not drop:
                                keep_annots.append(ann)
                        except Exception:
                            keep_annots.append(ann)
                    if keep_annots:
                        page['/Annots'] = pikepdf.Array(keep_annots)
                    else:
                        del page['/Annots']
            # collect all form xobjects recursively (page level + nested)
            forms = []
            seen = set()

            def walk(res, inherited=None):
                effective = res if res is not None else inherited
                if effective is None:
                    return
                try:
                    xobjs = effective.get('/XObject')
                except Exception:
                    return
                if not xobjs:
                    return
                for name in list(xobjs.keys()):
                    try:
                        xo = xobjs[name]
                    except Exception:
                        continue
                    if not isinstance(xo, pikepdf.Stream):
                        continue
                    # accept /Form and subtype-less content XObjects (Frontiers quirk);
                    # never touch /Image XObjects
                    if '/Subtype' in xo and str(xo.get('/Subtype')) != '/Form':
                        continue
                    key = xo.objgen if hasattr(xo, 'objgen') else id(xo)
                    if key in seen:
                        continue
                    seen.add(key)
                    try:
                        xo_res = xo.get('/Resources')
                    except Exception:
                        xo_res = None
                    forms.append((xo, xo_res if xo_res is not None else effective))
                    walk(xo_res, effective)

            for page in pdf.pages:
                walk(page.get('/Resources'))
                # annotation appearance streams can also carry stamped text
                if '/Annots' in page:
                    for ann in page['/Annots']:
                        try:
                            aobj = ann.get_object() if hasattr(ann, 'get_object') else ann
                            ap = aobj.get('/AP')
                            if not ap:
                                continue
                            stack = [ap.get('/N'), ap.get('/D'), ap.get('/R')]
                            while stack:
                                s = stack.pop()
                                if s is None:
                                    continue
                                if isinstance(s, pikepdf.Stream):
                                    key = s.objgen if hasattr(s, 'objgen') else id(s)
                                    if key not in seen:
                                        seen.add(key)
                                        forms.append((s, page.get('/Resources')))
                                else:
                                    try:
                                        for v in s.values():
                                            stack.append(v)
                                    except Exception:
                                        pass
                        except Exception:
                            continue
            # inventory fallback: content streams not reachable via Resources
            # (e.g. subtype-less orphan/pattern streams). Blacklist streams
            # referenced as ToUnicode/metadata/font/embedded files.
            skip_keys = {'/ToUnicode', '/Metadata', '/FontFile', '/FontFile2', '/FontFile3',
                         '/EF', '/EmbeddedFile', '/PieceInfo', '/ColorSpace'}
            blacklist = set()

            def collect_blacklist(o, depth=0):
                if depth > 4:
                    return
                try:
                    if isinstance(o, pikepdf.Stream):
                        blacklist.add(o.objgen)
                    elif isinstance(o, pikepdf.Array):
                        for el in o:
                            collect_blacklist(el, depth + 1)
                    elif hasattr(o, 'keys'):
                        for kk in o.keys():
                            collect_blacklist(o[kk], depth + 1)
                except Exception:
                    return

            page_content_ids = set()
            for page in pdf.pages:
                c = page.get('/Contents')
                try:
                    if isinstance(c, pikepdf.Stream):
                        page_content_ids.add(c.objgen)
                    elif isinstance(c, pikepdf.Array):
                        for el in c:
                            if isinstance(el, pikepdf.Stream):
                                page_content_ids.add(el.objgen)
                except Exception:
                    pass
            for obj in pdf.objects:
                try:
                    ks = list(obj.keys())
                except Exception:
                    continue
                for kk in ks:
                    if kk in skip_keys:
                        try:
                            collect_blacklist(obj[kk])
                        except Exception:
                            pass
            inv_added = 0
            for obj in pdf.objects:
                if not isinstance(obj, pikepdf.Stream):
                    continue
                if obj.objgen in seen or obj.objgen in blacklist or obj.objgen in page_content_ids:
                    continue
                sub = str(obj.get('/Subtype', '')) if '/Subtype' in obj else ''
                if sub in ('/Image', '/XML', '/FontFile', '/FontFile2', '/FontFile3', '/Metadata'):
                    continue
                if str(obj.get('/Type', '')) in ('/Metadata', '/ObjStm', '/XRef'):
                    continue
                try:
                    data = obj.read_bytes()
                except Exception:
                    continue
                if b'begincmap' in data or data[:200].find(b'/CIDInit') >= 0 or b'<rdf' in data[:500]:
                    continue
                if b'BT' not in data or (b'Tj' not in data and b'TJ' not in data):
                    continue
                seen.add(obj.objgen)
                forms.append((obj, None))
                inv_added += 1
            # blank small watermark-only forms; process BT blocks in all forms
            for xo, xo_res in forms:
                try:
                    data = xo.read_bytes()
                except Exception:
                    continue
                if contains_wm_bytes(data) and len(data) < 4000:
                    # only blank if the form's text is mostly the watermark word
                    try:
                        ops0 = pikepdf.parse_content_stream(xo)
                        txt0 = ''.join(op_text(o) for o, op in ops0 if str(op) in ('Tj','TJ',"'",'"'))
                    except Exception:
                        txt0 = ''
                    if txt0 and len(clean_text(txt0)) <= 2:
                        xo.write(b'')
                        continue
                try:
                    ops = pikepdf.parse_content_stream(xo)
                    new_ops = process_ops(ops, build_font_maps(xo_res) or None)
                    xo.write(pikepdf.unparse_content_stream(new_ops))
                except Exception as e:
                    continue
            # page content streams
            for page in pdf.pages:
                try:
                    ops = pikepdf.parse_content_stream(page)
                    new_ops = process_ops(ops, build_font_maps(page.get('/Resources')) or None)
                    page.Contents = pdf.make_stream(pikepdf.unparse_content_stream(new_ops))
                except Exception as e:
                    continue
            if pdf.docinfo:
                for k in list(pdf.docinfo.keys()):
                    val = str(pdf.docinfo[k])
                    if v2.sl.WATERMARK_WORD_RE.search(val):
                        pdf.docinfo[k] = re.sub(r"\[?\b(RETRACTED|WITHDRAWN)\b[:\s\]]*", '', val, flags=re.I).strip()
            with pdf.open_metadata(set_pikepdf_as_editor=False) as xmp:
                for k in list(xmp.keys()):
                    v = xmp.get(k)
                    if isinstance(v, str) and v2.sl.WATERMARK_WORD_RE.search(v):
                        xmp[k] = re.sub(r"\[?\b(RETRACTED|WITHDRAWN)\b[:\s\]]*", '', v, flags=re.I).strip()
            out_pdf.parent.mkdir(parents=True, exist_ok=True)
            pdf.save(out_pdf)
    except Exception as e:
        out_pdf.unlink(missing_ok=True)
        return None
    audit = v2.audit_pdf(out_pdf, check_visual_red=True)
    if audit['clean']:
        audit['watermark_stripped'] = True
        return audit
    out_pdf.unlink(missing_ok=True)
    return None


# ---------------------------------------------------------- positives -------
def build_pos_record(cand: dict, pdf_info: dict, out_pdf: Path) -> dict:
    oa = cand["_oa"]
    pl = oa.get("primary_location") or {}
    src = pl.get("source") or {}
    return {
        "doi": cand["doi"],
        "label": "positive",
        "cohort": COHORT,
        "shard": SHARD_ID,
        "pair_id": "",
        "domain": cand.get("domain"),
        "modality": cand.get("modality"),
        "title": (oa.get("title") or cand.get("title") or "").strip(),
        "pool_title": cand.get("title") or "",
        "journal": (src.get("display_name") or cand.get("journal") or "").strip(),
        "journal_source_id": src.get("id") or "",
        "publisher": src.get("host_organization_name") or cand.get("publisher") or "",
        "year": int(oa.get("publication_year") or cand.get("year") or 0),
        "pmcid": ((oa.get("ids") or {}).get("pmcid") or ""),
        "primary_topic": ((oa.get("primary_topic") or {}).get("display_name") or ""),
        "primary_topic_id": ((oa.get("primary_topic") or {}).get("id") or ""),
        "authors": cand["_authors"],
        "has_tabular_companion": False,
        "companion_files": [],
        "rw_record_id": cand.get("rw_record_id"),
        "rw_notice_doi": cand.get("rw_notice_doi"),
        "rw_reasons": cand.get("rw_reasons") or [],
        "rw_subject": cand.get("rw_subject") or "",
        "rw_urls": cand.get("rw_urls") or "",
        **pdf_info,
    }


def _extra_pdf_urls(client: httpx.Client, doi: str, oa_work: dict | None) -> list[tuple[str, str]]:
    """Additional legitimate OA PDF sources for the repair pass: PMC OA S3
    bucket, PMC article-page PDF links, Unpaywall locations, Semantic
    Scholar openAccessPdf.  All are public OA APIs / open pages."""
    out: list[tuple[str, str]] = []
    seen: set[str] = set()

    def add(tag: str, u: str | None) -> None:
        if u and u.startswith("http") and u not in seen:
            seen.add(u)
            out.append((tag, u))

    pmcid = ((oa_work or {}).get("ids") or {}).get("pmcid") or ""
    if pmcid:
        pid = pmcid.rstrip("/").split("/")[-1]
        if not pid.upper().startswith("PMC"):
            pid = "PMC" + pid
        try:
            r = client.get(f"https://pmc-oa-opendata.s3.amazonaws.com/?list-type=2&prefix={pid}", timeout=15.0)
            if r.status_code == 200:
                for key in re.findall(r"<Key>([^<]+)</Key>", r.text):
                    if key.lower().endswith(".pdf"):
                        add("pmc_s3_pdf", f"https://pmc-oa-opendata.s3.amazonaws.com/{key}")
        except Exception:
            pass
        try:
            r = client.get(f"https://pmc.ncbi.nlm.nih.gov/articles/{pid}/", timeout=15.0)
            if r.status_code == 200 and r.text:
                for href in re.findall(r'href="([^"]+\.pdf[^"]*)"', r.text)[:4]:
                    href = href.replace("&amp;", "&")
                    add("pmc_page_pdf", href if href.startswith("http") else f"https://pmc.ncbi.nlm.nih.gov{href}")
        except Exception:
            pass
    try:
        upw = v2.cached_get_json(
            client,
            f"https://api.unpaywall.org/v2/{quote(doi, safe='')}?email=benchmark@manusift.example",
            HTTP_CACHE, retries=1,
        )
        for loc in (upw or {}).get("oa_locations") or []:
            add("unpaywall_pdf", loc.get("url_for_pdf"))
    except Exception:
        pass
    try:
        s2 = v2.cached_get_json(
            client,
            f"https://api.semanticscholar.org/graph/v1/paper/DOI:{quote(doi, safe='')}?fields=openAccessPdf",
            HTTP_CACHE, retries=1,
        )
        add("s2_openaccess", ((s2 or {}).get("openAccessPdf") or {}).get("url"))
    except Exception:
        pass
    return out


def acquire_enhanced(client, doi, oa_work, out_pdf: Path, tmp_dir: Path,
                     expected_title: str, excl_shas: set[str]) -> dict[str, Any] | None:
    """Lib acquisition order + strip_v3 fallback + extra OA sources (repair)."""
    d = v2.norm_doi(doi)
    tag = v2.short_hash(d)
    urls: list[tuple[str, str]] = []
    seen_u: set[str] = set()

    def add(tag_u: str, u_u: str | None) -> None:
        if u_u and u_u.startswith("http") and u_u not in seen_u:
            seen_u.add(u_u)
            urls.append((tag_u, u_u))

    for t, u in v2.ranked_pdf_urls(d, oa_work):
        add(t, u)
    if d.startswith("10.1038/"):
        add("nature_pdf", f"https://www.nature.com/articles/{d.split('/', 1)[1]}.pdf")
    if d.startswith(("10.1186/", "10.1007/")):
        add("springer_pdf", f"https://link.springer.com/content/pdf/{d}.pdf")
    pmcid = ((oa_work or {}).get("ids") or {}).get("pmcid") or ""
    if pmcid:
        pid = pmcid.rstrip("/").split("/")[-1]
        if pid.upper().startswith("PMC"):
            add("epmc_pdf", f"https://europepmc.org/articles/{pid.upper()}?pdf=render")
    for t, u in _extra_pdf_urls(client, d, oa_work):
        add(t, u)

    tmp_dir.mkdir(parents=True, exist_ok=True)
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    for src_tag, url in urls[:14]:
        safe_tag = re.sub(r"[^A-Za-z0-9_-]+", "_", src_tag)
        raw_p = tmp_dir / f"{tag}_{safe_tag}.raw.pdf"
        clean_p = tmp_dir / f"{tag}_{safe_tag}.clean.pdf"
        clean3_p = tmp_dir / f"{tag}_{safe_tag}.clean3.pdf"
        try:
            ok, _reason = v2.download_pdf_url(client, url, raw_p)
            if not ok or not raw_p.exists():
                continue
            raw_sha = v2.sha256_file(raw_p)
            if raw_sha in excl_shas:
                continue
            aud = v2.audit_pdf(raw_p, check_visual_red=True)
            chosen = None
            stripped = False
            method = "open_api"
            sub = src_tag
            if aud.get("clean"):
                chosen = raw_p
            elif int(aud.get("page_count") or 0) >= 3:
                s1 = v2.try_lossless_watermark_strip(raw_p, clean_p)
                if s1 and clean_p.exists():
                    chosen = clean_p
                    stripped = True
                    method = "lossless_strip"
                else:
                    s3 = strip_v3(raw_p, clean3_p)
                    if s3 and clean3_p.exists():
                        chosen = clean3_p
                        stripped = True
                        method = "lossless_strip"
                        sub = f"{src_tag}_strip_v3"
            if chosen is None:
                continue
            if expected_title and not v2.title_matches_pdf(expected_title, chosen):
                continue
            shutil.copy2(chosen, out_pdf)
            v2.sanitize_pdf_metadata_inplace(out_pdf)
            final_aud = v2.audit_pdf(out_pdf, check_visual_red=True)
            if not final_aud.get("clean"):
                out_pdf.unlink(missing_ok=True)
                continue
            final_sha = v2.sha256_file(out_pdf)
            if final_sha in excl_shas:
                out_pdf.unlink(missing_ok=True)
                continue
            return {
                "pdf_path": str(out_pdf),
                "pdf_sha256": final_sha,
                "raw_sha256": raw_sha,
                "page_count": int(final_aud.get("page_count") or 0),
                "embedded_images": int(final_aud.get("embedded_images") or 0),
                "bytes": out_pdf.stat().st_size,
                "avg_chars_per_page": float(final_aud.get("avg_chars_per_page") or 0.0),
                "red_stamp_max_ratio": float(final_aud.get("red_stamp_max_ratio") or 0.0),
                "metadata": final_aud.get("metadata") or {},
                "clean": True,
                "watermarked": False,
                "watermark_stripped": stripped,
                "acquisition_method": method,
                "sub_source": sub,
                "source_url": url,
            }
        except Exception:
            continue
        finally:
            raw_p.unlink(missing_ok=True)
            clean_p.unlink(missing_ok=True)
            clean3_p.unlink(missing_ok=True)
    return None


def try_acquire_positive(cand: dict, excl_shas: set[str]) -> dict | None:
    doi = cand["doi"]
    tag = v2.short_hash(doi)
    out_pdf = POS_DIR / f"{cand.get('domain')}__{cand.get('modality')}__{tag}.pdf"
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    expected_title = cand.get("title") or (cand["_oa"].get("title") or "")
    try:
        with v2.make_client(15.0) as client:
            if ENHANCED_ACQUIRE:
                info = acquire_enhanced(
                    client, doi, cand["_oa"], out_pdf, TMP_DIR,
                    expected_title=expected_title, excl_shas=excl_shas,
                )
            else:
                info = v2.acquire_clean_pdf(
                    client, doi, cand["_oa"], out_pdf, TMP_DIR,
                    expected_title=expected_title, allow_strip=True, excl_shas=excl_shas,
                )
    except Exception:
        info = None
    if not info:
        out_pdf.unlink(missing_ok=True)
        return None
    return build_pos_record(cand, info, out_pdf)


def overlaps_any_negatives(pos_authors: list[dict], negatives: list[dict]) -> bool:
    for n in negatives:
        if v2.overlaps_author_list(pos_authors, n.get("authors") or []):
            return True
    return False


# ---------------------------------------------------------- negatives -------
def find_negative(
    client: httpx.Client,
    pos: dict,
    all_pos: list[dict],
    st: State,
    excl: dict[str, set[str]],
    *,
    min_images: int = 2,
    max_attempts: int = 25,
) -> dict | None:
    """Tier-1 same-journal / Tier-2 topic+publisher search (mirrors val_v2_lib
    .find_paired_hard_negative) with persistent failure blacklists and an
    embedded-image floor. require_tabular is always False here by design."""
    pos_doi = v2.norm_doi(pos["doi"])
    pos_year = int(pos.get("year") or 2020)
    pos_authors = pos.get("authors") or []
    src_id = (pos.get("journal_source_id") or "").strip().rstrip("/").split("/")[-1]
    topic_id = (pos.get("primary_topic_id") or "").strip().rstrip("/").split("/")[-1]
    pref = pos_doi.split("/", 1)[0]

    queries: list[tuple[int, str]] = []
    if src_id:
        queries.append((1, f"primary_location.source.id:{src_id},publication_year:{pos_year-1}-{pos_year+1},is_retracted:false,open_access.is_oa:true,type:article"))
        queries.append((1, f"primary_location.source.id:{src_id},publication_year:{pos_year-2}-{pos_year+2},is_retracted:false,open_access.is_oa:true,type:article"))
    if topic_id:
        queries.append((2, f"primary_topic.id:{topic_id},publication_year:{pos_year-2}-{pos_year+2},is_retracted:false,open_access.is_oa:true,type:article"))

    sel = "id,doi,title,publication_year,authorships,primary_topic,open_access,locations,ids,is_retracted,primary_location,biblio"
    seen: set[str] = set()
    attempts = 0
    for tier, filt in queries:
        if attempts >= max_attempts:
            break
        url = str(httpx.URL("https://api.openalex.org/works", params={
            "filter": filt, "per-page": 50, "select": sel, "mailto": v2.sl.OPENALEX_MAILTO,
        }))
        res = v2.cached_get_json(client, url, HTTP_CACHE)
        works = (res or {}).get("results") or []
        if tier == 2:
            works.sort(key=lambda w: (0 if v2.norm_doi(w.get("doi")).startswith(pref + "/") else 1,
                                      abs(int(w.get("publication_year") or pos_year) - pos_year)))
        for w in works:
            if attempts >= max_attempts:
                break
            if w.get("is_retracted"):
                continue
            ndoi = v2.norm_doi(w.get("doi"))
            if not ndoi or ndoi == pos_doi or ndoi in seen:
                continue
            seen.add(ndoi)
            if ndoi in st.used_neg_dois or ndoi in st.used_pos_dois or ndoi in excl["dois"]:
                continue
            if ndoi in st.neg_failed_dois:
                continue
            if min_images >= 2 and ndoi in st.neg_lowimg_dois:
                continue
            ntitle = (w.get("title") or "").strip()
            if not ntitle or "retract" in ntitle.lower() or "erratum" in ntitle.lower() \
                    or "corrigendum" in ntitle.lower() or "correction" in ntitle.lower():
                continue
            n_authors = v2.extract_authors_from_oa(w)
            if v2.overlaps_excluded_authors(n_authors, excl):
                st.funnel["neg_skipped_excluded_author"] += 1
                continue
            if v2.overlaps_author_list(n_authors, pos_authors):
                st.funnel["neg_skipped_pos_author_overlap"] += 1
                continue
            # zero overlap with ANY accepted positive (not just this pair)
            if any(v2.overlaps_author_list(n_authors, p.get("authors") or []) for p in all_pos):
                st.funnel["neg_skipped_anypos_author_overlap"] += 1
                continue

            pmcid = (w.get("ids") or {}).get("pmcid") or ""
            if pmcid:
                pmcid = pmcid.rstrip("/").split("/")[-1]
            out_pdf = NEG_DIR / f"{v2.short_hash(ndoi)}.pdf"
            attempts += 1
            st.funnel["neg_candidates_attempted"] += 1
            try:
                pdf_info = v2.acquire_clean_pdf(
                    client, ndoi, w, out_pdf, TMP_DIR,
                    expected_title=ntitle, allow_strip=False,
                    excl_shas=excl["shas"] | st.used_shas,
                )
            except Exception:
                pdf_info = None
            if not pdf_info:
                out_pdf.unlink(missing_ok=True)
                st.neg_failed_dois.add(ndoi)
                st.funnel["neg_pdf_failed"] += 1
                continue
            if int(pdf_info.get("embedded_images") or 0) < min_images:
                out_pdf.unlink(missing_ok=True)
                st.neg_lowimg_dois.add(ndoi)
                st.funnel["neg_rejected_low_images"] += 1
                continue
            pl = w.get("primary_location") or {}
            src = pl.get("source") or {}
            return {
                "pos_doi": pos_doi,
                "doi": ndoi,
                "label": "negative",
                "cohort": COHORT,
                "shard": SHARD_ID,
                "pair_id": "",
                "domain": pos.get("domain"),
                "modality": pos.get("modality"),
                "match_tier": tier,
                "match_tier_label": "tier1_same_journal" if tier == 1 else "tier2_same_topic_publisher",
                "title": ntitle,
                "journal": src.get("display_name") or pos.get("journal") or "",
                "journal_source_id": src.get("id") or "",
                "year": int(w.get("publication_year") or pos_year),
                "pmcid": pmcid,
                "authors": n_authors,
                "has_tabular_companion": False,
                "companion_files": [],
                **pdf_info,
            }
    return None


def pair_positive(pos: dict, st: State, excl: dict[str, set[str]], neg_client: httpx.Client) -> bool:
    all_pos = list(st.positives) + [pos]
    neg = find_negative(neg_client, pos, all_pos, st, excl, min_images=2, max_attempts=25)
    if neg is None:
        neg = find_negative(neg_client, pos, all_pos, st, excl, min_images=0, max_attempts=15)
        if neg is not None:
            st.funnel["neg_lowimg_fallback_used"] += 1
    if neg is None:
        return False
    seq = st.next_pair_seq()
    pair_id = f"s3_pair_{seq:02d}"
    pos["pair_id"] = pair_id
    neg["pair_id"] = pair_id
    pair = {
        "pair_id": pair_id,
        "pos_doi": pos["doi"],
        "neg_doi": neg["doi"],
        "positive_doi": pos["doi"],
        "negative_doi": neg["doi"],
        "cohort": COHORT,
        "shard": SHARD_ID,
        "domain": pos.get("domain"),
        "modality": pos.get("modality"),
        "match_tier": neg.get("match_tier"),
        "match_tier_label": neg.get("match_tier_label"),
        "pos_journal": pos.get("journal"),
        "neg_journal": neg.get("journal"),
        "pos_year": pos.get("year"),
        "neg_year": neg.get("year"),
        "pos_pdf_path": pos.get("pdf_path"),
        "neg_pdf_path": neg.get("pdf_path"),
        "pos_pdf_sha256": pos.get("pdf_sha256"),
        "neg_pdf_sha256": neg.get("pdf_sha256"),
        "pos_embedded_images": pos.get("embedded_images"),
        "neg_embedded_images": neg.get("embedded_images"),
        "has_tabular_companion": False,
        "companion_files": [],
    }
    st.positives.append(pos)
    st.negatives.append(neg)
    st.pairs.append(pair)
    st.funnel[f"neg_paired_tier{neg.get('match_tier')}"] += 1
    print(f"[pair {pair_id}] {pos.get('modality')} tier{neg.get('match_tier')} "
          f"pos={pos['doi']} neg={neg['doi']} pos_img={pos.get('embedded_images')} neg_img={neg.get('embedded_images')}", flush=True)
    st.save_checkpoint()
    if len(st.pairs) % 5 == 0:
        write_shard_outputs(st)
        print(f"[checkpoint] {len(st.pairs)} pairs written", flush=True)
    return True


# --------------------------------------------------------------- waves ------
def next_wave(cands: list[dict], st: State, size: int) -> list[dict]:
    skip = st.used_pos_dois | st.failed_pos_dois
    wave = []
    for c in cands:
        if c["doi"] in skip:
            continue
        wave.append(c)
        if len(wave) >= size:
            break
    return wave


def acquire_wave(wave: list[dict], st: State, excl: dict[str, set[str]], workers: int) -> list[dict]:
    """Parallel clean-PDF acquisition; returns cleaned positive records in
    chem-first acceptance order. Failures/low-image are recorded in state."""
    excl_shas = excl["shas"] | st.used_shas
    results: list[dict | None] = [None] * len(wave)
    if wave:
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
            futs = {ex.submit(try_acquire_positive, c, excl_shas): i for i, c in enumerate(wave)}
            for fut in concurrent.futures.as_completed(futs):
                i = futs[fut]
                try:
                    results[i] = fut.result()
                except Exception:
                    results[i] = None
    cleaned: list[dict] = []
    for cand, rec in zip(wave, results):
        st.funnel["pos_candidates_attempted"] += 1
        if rec is None:
            st.failed_pos_dois.add(cand["doi"])
            st.funnel["pos_failed"] += 1
            continue
        if int(rec.get("embedded_images") or 0) < 2:
            Path(rec["pdf_path"]).unlink(missing_ok=True)
            st.failed_pos_dois.add(cand["doi"])
            st.funnel["pos_rejected_low_images"] += 1
            continue
        if rec.get("pdf_sha256") in st.used_shas or rec.get("pdf_sha256") in excl["shas"]:
            Path(rec["pdf_path"]).unlink(missing_ok=True)
            st.failed_pos_dois.add(cand["doi"])
            st.funnel["pos_rejected_sha_dup_or_excluded"] += 1
            continue
        st.funnel["pos_clean"] += 1
        cleaned.append(rec)
    # chem-first within the wave stabilises the >=5 chem-pairs target
    cleaned.sort(key=lambda r: 0 if r.get("domain") == "chem_materials" else 1)
    return cleaned


def process_modality(mod: str, ordered: dict[str, list[dict]], st: State,
                     excl: dict[str, set[str]], neg_client: httpx.Client, workers: int,
                     quota: int, respect_total: bool = True) -> None:
    wave_no = 0
    while st.modality_count(mod) < quota and (len(st.pairs) < TARGET_PAIRS or not respect_total):
        wave = next_wave(ordered.get(mod) or [], st, workers)
        if not wave:
            print(f"[{mod}] candidate list exhausted at {st.modality_count(mod)}/{quota}", flush=True)
            break
        wave_no += 1
        print(f"[{mod}] wave {wave_no}: trying {len(wave)} candidates "
              f"(paired so far: {len(st.pairs)}, {mod}={st.modality_count(mod)}/{quota})", flush=True)
        cleaned = acquire_wave(wave, st, excl, workers)
        for rec in cleaned:
            if st.modality_count(mod) >= quota or (respect_total and len(st.pairs) >= TARGET_PAIRS):
                st.reserve.append(rec)
                st.funnel["pos_reserve_quota"] += 1
                continue
            if st.journal_counts()[journal_key(rec)] >= MAX_JOURNAL_POS:
                Path(rec["pdf_path"]).unlink(missing_ok=True)
                st.failed_pos_dois.add(rec["doi"])
                st.funnel["pos_rejected_journal_cap"] += 1
                continue
            if overlaps_any_negatives(rec.get("authors") or [], st.negatives):
                Path(rec["pdf_path"]).unlink(missing_ok=True)
                st.failed_pos_dois.add(rec["doi"])
                st.funnel["pos_rejected_neg_author_overlap"] += 1
                continue
            if not pair_positive(rec, st, excl, neg_client):
                st.reserve.append(rec)
                st.funnel["pos_reserve_unpaired"] += 1
                print(f"[reserve] clean positive unpaired (no negative found): {rec['doi']}", flush=True)
        st.save_checkpoint()


def backfill(st: State, ordered: dict[str, list[dict]], excl: dict[str, set[str]],
             neg_client: httpx.Client, workers: int) -> None:
    # 1) clean reserves first (quota extras / previously unpaired)
    for rec in list(st.reserve):
        if len(st.pairs) >= TARGET_PAIRS:
            break
        if st.journal_counts()[journal_key(rec)] >= MAX_JOURNAL_POS:
            continue
        if overlaps_any_negatives(rec.get("authors") or [], st.negatives):
            continue
        st.reserve.remove(rec)
        if not pair_positive(rec, st, excl, neg_client):
            st.reserve.append(rec)
    # 2) continue acquiring from modality lists until target or exhaustion
    # (a single all-fail wave must NOT stop the loop: pools are large and
    # per-wave yield is low, so keep cycling until every list is exhausted)
    while len(st.pairs) < TARGET_PAIRS:
        any_wave = False
        for mod in MODALITY_ORDER:
            if len(st.pairs) >= TARGET_PAIRS:
                break
            wave = next_wave(ordered.get(mod) or [], st, workers)
            if not wave:
                continue
            any_wave = True
            print(f"[backfill:{mod}] trying {len(wave)} candidates (paired: {len(st.pairs)})", flush=True)
            cleaned = acquire_wave(wave, st, excl, workers)
            for rec in cleaned:
                if len(st.pairs) >= TARGET_PAIRS:
                    st.reserve.append(rec)
                    continue
                if st.journal_counts()[journal_key(rec)] >= MAX_JOURNAL_POS:
                    Path(rec["pdf_path"]).unlink(missing_ok=True)
                    st.failed_pos_dois.add(rec["doi"])
                    st.funnel["pos_rejected_journal_cap"] += 1
                    continue
                if overlaps_any_negatives(rec.get("authors") or [], st.negatives):
                    Path(rec["pdf_path"]).unlink(missing_ok=True)
                    st.failed_pos_dois.add(rec["doi"])
                    st.funnel["pos_rejected_neg_author_overlap"] += 1
                    continue
                if not pair_positive(rec, st, excl, neg_client):
                    st.reserve.append(rec)
                    st.funnel["pos_reserve_unpaired"] += 1
            st.save_checkpoint()
        if not any_wave:
            break


def trim_excess_pairs(st: State) -> None:
    """Remove pairs down to TARGET_PAIRS, sacrificing image_reuse first
    (repair pass trades overshoot modalities for scarce image_tamper)."""
    while len(st.pairs) > TARGET_PAIRS:
        victim = None
        for pref_mod in ("image_reuse", "table_source_data", "image_tamper"):
            for pr in reversed(st.pairs):
                if pr.get("modality") == pref_mod:
                    victim = pr
                    break
            if victim is not None:
                break
        if victim is None:
            victim = st.pairs[-1]
        pid = victim["pair_id"]
        for rec in list(st.positives) + list(st.negatives):
            if rec.get("pair_id") == pid:
                Path(rec["pdf_path"]).unlink(missing_ok=True)
        st.positives = [r for r in st.positives if r.get("pair_id") != pid]
        st.negatives = [r for r in st.negatives if r.get("pair_id") != pid]
        st.pairs = [r for r in st.pairs if r.get("pair_id") != pid]
        st.funnel["repair_removed_pairs"] += 1
        st.funnel[f"repair_removed_{victim.get('modality')}"] += 1
        print(f"[repair] trimmed pair {pid} ({victim.get('modality')} pos={victim.get('pos_doi')})", flush=True)
    st.save_checkpoint()


def renumber_pairs(st: State) -> None:
    """Reassign pair_ids in modality order (tamper, reuse, table), stable
    within modality, and rewrite shard outputs."""
    rank = {"image_tamper": 0, "image_reuse": 1, "table_source_data": 2}
    indexed = sorted(enumerate(st.pairs), key=lambda t: (rank.get(t[1].get("modality"), 3), t[0]))
    ordered_pairs = [pr for _i, pr in indexed]
    new_id_by_pos: dict[str, str] = {}
    for i, pr in enumerate(ordered_pairs, 1):
        nid = f"s3_pair_{i:02d}"
        pr["pair_id"] = nid
        new_id_by_pos[pr["pos_doi"]] = nid
    for r in st.positives:
        if r["doi"] in new_id_by_pos:
            r["pair_id"] = new_id_by_pos[r["doi"]]
    for r in st.negatives:
        if r.get("pos_doi") in new_id_by_pos:
            r["pair_id"] = new_id_by_pos[r["pos_doi"]]
    st.pairs = ordered_pairs
    st.positives.sort(key=lambda r: r.get("pair_id") or "")
    st.negatives.sort(key=lambda r: r.get("pair_id") or "")
    st.save_checkpoint()
    write_shard_outputs(st)


# ----------------------------------------------------------------- main -----
def main() -> int:
    global ENHANCED_ACQUIRE
    ap = argparse.ArgumentParser()
    ap.add_argument("--fresh", action="store_true", help="discard checkpoint and existing PDFs")
    ap.add_argument("--repair", action="store_true",
                    help="retry failed image_tamper candidates with enhanced acquisition (strip_v3), swap out excess pairs, renumber")
    ap.add_argument("--workers", type=int, default=8)
    args = ap.parse_args()

    for d in (POS_DIR, NEG_DIR, CACHE_DIR, HTTP_CACHE, TMP_DIR):
        d.mkdir(parents=True, exist_ok=True)

    if args.fresh:
        CHECKPOINT.unlink(missing_ok=True)
        for fn in ("shard_positives.json", "shard_negatives.json", "shard_pairs.json",
                   "shard_funnel.json", "shard_audit.json", "shard_report.md"):
            (SHARD_DIR / fn).unlink(missing_ok=True)
        for d in (POS_DIR, NEG_DIR):
            for p in d.glob("*.pdf"):
                p.unlink(missing_ok=True)
    st = State.load()
    cleanup_orphans(st)
    print(f"[resume] pairs={len(st.pairs)} reserve={len(st.reserve)} "
          f"failed_pos={len(st.failed_pos_dois)}", flush=True)

    excl = v2.load_exclusion_sets()
    pool = json.loads(POOL_PATH.read_text(encoding="utf-8"))
    print(f"[pool] candidates={len(pool['candidates'])} cohort={pool.get('cohort')} "
          f"targets={pool.get('modality_targets')} chem_min={pool.get('domain_min_targets')}", flush=True)

    # Batch OpenAlex enrichment (cached) for every pool DOI not already resolved
    # to a terminal state. Failed/unattempted candidates are retried in waves.
    all_dois = [v2.norm_doi(c["doi"]) for c in pool["candidates"]]
    t0 = time.time()
    with v2.make_client(20.0) as client:
        oa_map = v2.openalex_batch_by_dois(client, all_dois, HTTP_CACHE)
    print(f"[openalex] resolved {len(oa_map)}/{len(all_dois)} DOIs in {time.time()-t0:.1f}s", flush=True)
    st.funnel["oa_resolved"] = len(oa_map)

    ordered = enrich_candidates(pool, oa_map, excl, st)
    for mod in MODALITY_ORDER:
        print(f"[candidates] {mod}: {len(ordered.get(mod) or [])} after prefilter", flush=True)

    with v2.make_client(15.0) as neg_client:
        if args.repair:
            print(f"[repair] starting pairs={len(st.pairs)} "
                  f"by_modality={dict(Counter(r.get('modality') for r in st.positives))}", flush=True)
            st.funnel["repair_mode"] = 1
            tamper_dois = {c["doi"] for c in ordered.get("image_tamper") or []}
            retry_dois = tamper_dois - st.used_pos_dois
            st.failed_pos_dois -= retry_dois
            st.funnel["repair_tamper_retry_candidates"] = len(retry_dois)
            print(f"[repair] enhanced retry of {len(retry_dois)} previously failed image_tamper candidates", flush=True)
            ENHANCED_ACQUIRE = True
            try:
                process_modality("image_tamper", ordered, st, excl, neg_client, args.workers,
                                 MODALITY_TARGETS["image_tamper"], respect_total=False)
            finally:
                ENHANCED_ACQUIRE = False
            trim_excess_pairs(st)
            renumber_pairs(st)
            print(f"[repair] after tamper repair+trim pairs={len(st.pairs)} "
                  f"by_modality={dict(Counter(r.get('modality') for r in st.positives))}", flush=True)
            if len(st.pairs) < TARGET_PAIRS:
                backfill(st, ordered, excl, neg_client, args.workers)
                renumber_pairs(st)
        else:
            for mod in MODALITY_ORDER:
                if len(st.pairs) >= TARGET_PAIRS:
                    break
                process_modality(mod, ordered, st, excl, neg_client, args.workers, MODALITY_TARGETS[mod])
            if len(st.pairs) < TARGET_PAIRS:
                backfill(st, ordered, excl, neg_client, args.workers)

    # Final cleanup: unused reserves and any orphans; remove _tmp entirely.
    for rec in st.reserve:
        Path(rec["pdf_path"]).unlink(missing_ok=True)
    st.reserve = []
    cleanup_orphans(st)
    write_shard_outputs(st, final=True)
    st.save_checkpoint()
    shutil.rmtree(TMP_DIR, ignore_errors=True)

    funnel = build_funnel(st, final=True)
    print(f"[done] pairs={len(st.pairs)} pos={len(st.positives)} neg={len(st.negatives)} "
          f"by_modality={funnel['achieved_by_modality']} chem={funnel['chem_materials_pairs']} "
          f"pos_img>=2={funnel['pos_embedded_ge2']} neg_img>=2={funnel['neg_embedded_ge2']}", flush=True)
    if len(st.pairs) < TARGET_PAIRS:
        print(f"[WARNING] target {TARGET_PAIRS} pairs NOT reached; see shard_funnel.json", flush=True)
    return 0 if len(st.pairs) == TARGET_PAIRS else 2


if __name__ == "__main__":
    raise SystemExit(main())
