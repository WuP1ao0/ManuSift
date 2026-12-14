"""Offline biomedical reagent forensic detectors.

Implements two deterministic, 100% offline detectors:

1. ``MisidentifiedCellLineDetector`` (``bio_misidentified_cell_lines``):
   Screens manuscript text blocks (excluding References) and tables against
   a curated offline ICLAC register of misidentified and cross-contaminated
   cell lines, with strict context, short-token, and meta-science guards.

2. ``NucleotideReagentDetector`` (``bio_nucleotide_reagent_screen``):
   Extracts 5'->3' nucleotide sequences (PCR primers, siRNA/shRNA/sgRNA)
   from manuscript prose and tables and runs four offline structural &
   consistency checks: cross-target reuse, identical Forward/Reverse primers,
   invalid non-nucleotide letter typos, and extreme homopolymer/GC anomalies.
"""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, NamedTuple

from ..contracts import ExtractedTable, Finding, ParsedDoc, Severity
from .base import DetectorResult

_DATA_PATH = Path(__file__).resolve().parent / "data" / "iclac_misidentified_cell_lines.json"

_REFERENCES_HEADING_RE = re.compile(
    r"^\s*(?:\d+\.?\s+)?(?:references|bibliography|works\s+cited|literature\s+cited)\s*$",
    re.IGNORECASE,
)

_BIO_CONTEXT_RE = re.compile(
    r"\b(?:"
    r"cells?|cell\s+lines?|lines?|cultur(?:e|ed|ing)|dmem|rpmi(?:-?1640)?|fbs|"
    r"fetal\s+bovine\s+serum|atcc|cctcc|dsmz|ecacc|jcrb|riken|"
    r"transfect(?:ed|ion)|xenografts?|purchased\s+from|obtained\s+from|"
    r"incubat(?:ed|ion)|mycoplasma|passag(?:e|ed)|medium|media|"
    r"viability|proliferat(?:ion|ed)|apoptosis|migration|invasion|"
    r"cck-?8|mtt|transwell|colony\s+formation|western\s+blot|"
    r"carcinoma|adenocarcinoma|hepatocyte|glioblastoma|melanoma|"
    r"sarcoma|leukemia|lymphoma|tumor|tumour|cancer|in\s+vitro"
    r")\b",
    re.IGNORECASE,
)

_IMMEDIATE_CELL_PREFIX_RE = re.compile(
    r"\b(?:cell\s+lines?|cells?|sublines?|hepatocytes?|atcc|cctcc|dsmz|ecacc)\s*"
    r"(?:(?:and|or)\s+[A-Za-z0-9\-]+\s*)?[:(\s]*$",
    re.IGNORECASE,
)

_IMMEDIATE_CELL_SUFFIX_RE = re.compile(
    r"^(?:\s*\([^)]{0,24}\))?\s*"
    r"(?:(?:and|or)\s+[A-Za-z0-9\-]+\s+)?"
    r"(?:(?:human|amnion|liver|normal|cancer|carcinoma)\s+)?"
    r"\b(?:cell\s+lines?|cells?|sublines?|hepatocytes?|atcc|cultur(?:e|ed))\b",
    re.IGNORECASE,
)

_US_STATE_FL_RE = re.compile(r",\s*$")

_META_SCIENCE_GUARD_RE = re.compile(
    r"\b(?:"
    r"iclac|misidentif(?:ied|ication)|cross-?contaminat(?:ed|ion)|"
    r"contaminat(?:ed|ion)|hela\s+derivative|derived\s+from\s+hela|"
    r"str\s+profil(?:e|ing)|cellosaurus|problematic\s+cell\s+line|"
    r"authentic\s+stock|register\s+of\s+misidentified|"
    r"known\s+to\s+be\s+(?:a\s+)?hela|actually\s+(?:a\s+)?hela"
    r")\b",
    re.IGNORECASE,
)

_UNIT_BEFORE_KB_RE = re.compile(r"\d(?:\.\d+)?\s*$", re.IGNORECASE)

_AMBIGUOUS_SHORT_TOKENS = {
    "kb",
    "wish",
    "fl",
    "av3",
    "bg1",
    "int",
    "lo2",
    "l02",
    "hsg",
    "l132",
    "btb",
    "ku7",
    "te7",
    "58f",
    "610b",
    "aro",
    "dro",
    "dami",
    "wkd",
}


def _normalize_token_key(token: str) -> str:
    return re.sub(r"[\s\-–—_/]+", "", token).lower()


def _build_flexible_token_regex(token: str, *, case_sensitive: bool) -> re.Pattern[str]:
    parts = re.split(r"[\s\-–—]+", token.strip())
    escaped_parts = [re.escape(p) for p in parts if p]
    if len(escaped_parts) > 1:
        joined = r"[\s\-–—]?".join(escaped_parts)
    else:
        joined = escaped_parts[0]
    pattern = rf"(?<![A-Za-z0-9]){joined}(?![A-Za-z0-9])"
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(pattern, flags)


class _CellLinePattern(NamedTuple):
    alias: str
    pattern: re.Pattern[str]
    is_short_ambig: bool
    canonical: str
    claimed_origin: str
    true_origin: str
    iclac_table: int


class _IclacRegister(NamedTuple):
    entry_count: int
    patterns: tuple[_CellLinePattern, ...]
    by_token: dict[str, tuple[int, ...]]


_ALNUM_TOK_RE = re.compile(r"[a-z0-9]+")


@lru_cache(maxsize=1)
def _load_iclac_register() -> _IclacRegister:
    raw = json.loads(_DATA_PATH.read_text(encoding="utf-8"))
    entries = raw.get("entries", [])
    compiled: list[_CellLinePattern] = []
    for entry in entries:
        canonical = str(entry["canonical"])
        claimed_origin = str(entry["claimed_origin"])
        true_origin = str(entry["true_origin"])
        iclac_table = int(entry.get("iclac_table", 1))
        synonyms = [str(s) for s in entry.get("synonyms", [])]
        ambiguous_entry = bool(entry.get("ambiguous_short", False))
        all_names = sorted({canonical, *synonyms}, key=len, reverse=True)
        for name in all_names:
            norm = _normalize_token_key(name)
            is_short_ambig = (
                norm in _AMBIGUOUS_SHORT_TOKENS
                or (ambiguous_entry and len(norm) <= 4)
            )
            case_sensitive = is_short_ambig or name.isalpha() and len(name) <= 4
            compiled.append(
                _CellLinePattern(
                    alias=name,
                    pattern=_build_flexible_token_regex(name, case_sensitive=case_sensitive),
                    is_short_ambig=is_short_ambig,
                    canonical=canonical,
                    claimed_origin=claimed_origin,
                    true_origin=true_origin,
                    iclac_table=iclac_table,
                )
            )
    compiled.sort(key=lambda item: (-len(item.alias), item.canonical, item.alias))
    tok_map: dict[str, list[int]] = {}
    for idx, item in enumerate(compiled):
        toks = _ALNUM_TOK_RE.findall(item.alias.lower())
        keys = set()
        if toks:
            keys.add(toks[0])
        nk = _normalize_token_key(item.alias)
        if nk:
            keys.add(nk)
        for k in keys:
            tok_map.setdefault(k, []).append(idx)
    return _IclacRegister(
        entry_count=len(entries),
        patterns=tuple(compiled),
        by_token={k: tuple(v) for k, v in tok_map.items()},
    )


def _split_non_reference_blocks(doc: ParsedDoc) -> list[tuple[int, str]]:
    blocks = sorted(
        doc.text_blocks or [],
        key=lambda b: (b.page, b.bbox[1] if b.bbox else 0.0, b.bbox[0] if b.bbox else 0.0),
    )
    out: list[tuple[int, str]] = []
    in_references = False
    for blk in blocks:
        text = blk.text or ""
        if not text.strip():
            continue
        lines = text.splitlines()
        kept_lines: list[str] = []
        for line in lines:
            if not in_references and _REFERENCES_HEADING_RE.match(line.strip()):
                in_references = True
                break
            if not in_references:
                kept_lines.append(line)
        if kept_lines:
            out.append((int(blk.page), "\n".join(kept_lines)))
        if in_references:
            break
    return out


def _extract_sentence_window(text: str, start: int, end: int) -> str:
    left_sep = max(text.rfind(".", 0, start), text.rfind("\n", 0, start), text.rfind(";", 0, start))
    sent_start = max(0, left_sep + 1 if left_sep >= 0 else start - 180)
    right_candidates = [pos for pos in (text.find(".", end), text.find("\n", end)) if pos != -1]
    sent_end = min(len(text), min(right_candidates) + 1 if right_candidates else end + 180)
    return text[sent_start:sent_end].strip()


def _snippet(text: str, start: int, end: int, radius: int = 120) -> str:
    s = max(0, start - radius)
    e = min(len(text), end + radius)
    return re.sub(r"\s+", " ", text[s:e]).strip()


class MisidentifiedCellLineDetector:
    """Detect ICLAC-registered misidentified / cross-contaminated cell lines."""

    name = "bio_misidentified_cell_lines"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        register = _load_iclac_register()
        findings: list[Finding] = []
        best_hits: dict[str, dict[str, Any]] = {}
        sources_scanned = 0

        page_chunks: dict[int, list[str]] = {}
        for page_idx, text in _split_non_reference_blocks(doc):
            page_chunks.setdefault(page_idx, []).append(text)

        scan_units: list[tuple[int, str, str]] = []
        for page_idx in sorted(page_chunks):
            scan_units.append((page_idx, "\n".join(page_chunks[page_idx]), f"Page {page_idx + 1}"))

        for t_idx, table in enumerate(doc.tables or []):
            t_text = self._table_to_text(table)
            if not t_text.strip():
                continue
            page_0idx = int(table.source_index) if table.source_kind == "pdf_native" else 0
            loc = (
                f"Page {page_0idx + 1} (Table {table.table_id})"
                if table.source_kind == "pdf_native"
                else f"Table {table.table_id}"
            )
            scan_units.append((page_0idx, t_text, loc))

        severity_rank = {"info": 0, "low": 1, "medium": 2, "high": 3}

        for page_0idx, text, location in scan_units:
            sources_scanned += 1
            if not _BIO_CONTEXT_RE.search(text):
                continue
            text_toks = set(_ALNUM_TOK_RE.findall(text.lower()))
            cand_indices: set[int] = set()
            for tok in text_toks:
                hit_idxs = register.by_token.get(tok)
                if hit_idxs:
                    cand_indices.update(hit_idxs)
            if not cand_indices:
                continue
            matched_spans: list[tuple[int, int]] = []
            for p_idx in sorted(cand_indices):
                item = register.patterns[p_idx]
                canonical = item.canonical
                for match in item.pattern.finditer(text):
                    start, end = match.span()
                    if any(start < m_end and end > m_start for m_start, m_end in matched_spans):
                        continue
                    matched_text = match.group(0)

                    norm_m = _normalize_token_key(matched_text)
                    if norm_m == "kb":
                        pre_ctx = text[max(0, start - 16) : start]
                        if _UNIT_BEFORE_KB_RE.search(pre_ctx):
                            continue
                    if norm_m == "fl" and _US_STATE_FL_RE.search(text[max(0, start - 6) : start]):
                        continue

                    if item.is_short_ambig:
                        pre_near = text[max(0, start - 36) : start]
                        post_near = text[end : min(len(text), end + 36)]
                        if not (
                            _IMMEDIATE_CELL_PREFIX_RE.search(pre_near)
                            or _IMMEDIATE_CELL_SUFFIX_RE.search(post_near)
                        ):
                            continue

                    bio_window = text[max(0, start - 300) : min(len(text), end + 300)]
                    if not _BIO_CONTEXT_RE.search(bio_window):
                        continue

                    matched_spans.append((start, end))
                    sent = _extract_sentence_window(text, start, end)
                    meta_ack = bool(_META_SCIENCE_GUARD_RE.search(sent))
                    if meta_ack:
                        sev: Severity = "info"
                    elif item.iclac_table == 1:
                        sev = "high"
                    else:
                        sev = "medium"

                    hit = {
                        "severity": sev,
                        "page": page_0idx,
                        "location": location,
                        "phrase": matched_text,
                        "snippet": _snippet(text, start, end),
                        "canonical": canonical,
                        "claimed_origin": item.claimed_origin,
                        "true_origin": item.true_origin,
                        "iclac_table": item.iclac_table,
                        "meta_acknowledged": meta_ack,
                        "occurrences": 1,
                    }
                    prev = best_hits.get(canonical)
                    if prev is None:
                        best_hits[canonical] = hit
                    else:
                        prev["occurrences"] += 1
                        if severity_rank[sev] > severity_rank[prev["severity"]]:
                            hit["occurrences"] = prev["occurrences"]
                            best_hits[canonical] = hit

        for canonical, hit in sorted(best_hits.items()):
            table_label = (
                "ICLAC Table 1 (no known authentic stock)"
                if hit["iclac_table"] == 1
                else "ICLAC Table 2 (authentic stock exists; contamination widely reported)"
            )
            ack_note = " [acknowledged in meta-science context]" if hit["meta_acknowledged"] else ""
            title = f"Misidentified cell line '{canonical}' ({table_label}){ack_note}"
            evidence = (
                f"Detected '{hit['phrase']}' (canonical: {canonical}; {table_label}). "
                f"Claimed origin: {hit['claimed_origin']}. "
                f"True ICLAC identity: {hit['true_origin']}. "
                f"Context: \"{hit['snippet']}\""
            )
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=hit["severity"],
                    title=title,
                    evidence=evidence,
                    location=hit["location"],
                    raw={
                        "kind": "text_span",
                        "page": hit["page"],
                        "phrase": hit["phrase"],
                        "snippet": hit["snippet"],
                        "context_snippet": str(hit["snippet"])[:240],
                        "matched_items": [canonical],
                        "cell_line": canonical,
                        "claimed_origin": hit["claimed_origin"],
                        "true_origin": hit["true_origin"],
                        "iclac_table": hit["iclac_table"],
                        "occurrences": hit["occurrences"],
                        "meta_acknowledged": hit["meta_acknowledged"],
                    },
                )
            )

        return DetectorResult(
            detector=self.name,
            ok=True,
            findings=findings,
            stats={
                "sources_scanned": sources_scanned,
                "register_size": register.entry_count,
                "cell_lines_flagged": len(findings),
            },
        )

    @staticmethod
    def _table_to_text(table: ExtractedTable) -> str:
        lines: list[str] = []
        if table.headers:
            lines.append(" | ".join(str(h or "") for h in table.headers))
        for row in table.rows or []:
            lines.append(" | ".join(str(c or "") for c in row))
        return "\n".join(lines)


_PRIMER_CONTEXT_RE = re.compile(
    r"\b(?:"
    r"primers?|oligo(?:nucleotide)?s?|si-?rna|sh-?rna|sg-?rna|g-?rna|mi-?rna|"
    r"qpcr|rt-?pcr|rt-?qpcr|pcr|forward|reverse|sense|antisense|"
    r"5['′]\s*[-–—→>]?\s*3['′]|5['′]\s*[-–—]|[-–—]\s*3['′]|sequences?"
    r")\b",
    re.IGNORECASE,
)

_PEPTIDE_HEADER_RE = re.compile(
    r"\b(?:peptide|protein|amino\s*acid|epitope|aa\s+seq|polypeptide|motif)\b",
    re.IGNORECASE,
)

_EXPLICIT_53_SEQ_RE = re.compile(
    r"5\s*['′]?\s*[-–—:]*\s*([A-Za-z][A-Za-z\s\-–—]{13,80}[A-Za-z])\s*[-–—:]*\s*3\s*['′]?",
)

_BARE_NUC_SEQ_RE = re.compile(
    r"(?<![A-Za-z0-9])([ACGTUacgtu]{15,65})(?![A-Za-z0-9])"
)

_BARE_TYPO_SEQ_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Z]{15,65})(?![A-Za-z0-9])"
)

_INVALID_NON_IUPAC_RE = re.compile(r"[EFIJLOPQXZ]")
_VALID_NUC_BASES = set("ACGTU")
_INVALID_NUC_LETTERS = set("EFIJLOPQXZ")
_HOMOPOLYMER_RE = re.compile(r"([ACGTU])\1{9,}")

_ADAPTER_EXEMPT_RE = re.compile(
    r"\b(?:oligo\s*\(?d?t\)?|poly-?[at]|adapter|adaptor|linker|barcode|umi)\b",
    re.IGNORECASE,
)

_ROLE_FORWARD_RE = re.compile(r"\b(?:forward|fwd|sense|upstream|5['′]\s*primer)\b|(?:^|[-_\s])(?:f|for|fw|s)$", re.IGNORECASE)
_ROLE_REVERSE_RE = re.compile(r"\b(?:reverse|rev|antisense|downstream|3['′]\s*primer)\b|(?:^|[-_\s])(?:r|rev|rv|as)$", re.IGNORECASE)

_NEGATIVE_CONTROL_RE = re.compile(
    r"\b(?:nc|si-?nc|sh-?nc|scr|scrambl(?:e|ed)?|neg(?:ative)?\s*control|ctrl|control|non-?targeting|mock)\b",
    re.IGNORECASE,
)

_INLINE_GENE_ROLE_RE = re.compile(
    r"(?P<gene>[A-Za-z0-9][A-Za-z0-9_\-\.]{1,22})\s*"
    r"(?P<role>forward|reverse|fwd|rev|sense|antisense|F|R)\s*[:=\-]?\s*"
    r"(?:5\s*['′]?\s*[-–—]?\s*)?(?P<seq>[A-Za-z][A-Za-z\s\-–—]{13,75}[A-Za-z])(?:\s*[-–—]?\s*3\s*['′]?)?",
    re.IGNORECASE,
)


def _clean_sequence_letters(raw_seq: str) -> str:
    return re.sub(r"[\s\-–—]+", "", raw_seq).upper()


_EMBEDDED_NUC_SEQ_RE = re.compile(r"[ACGTU]{10,}", re.IGNORECASE)
_ROLE_PREFIX_CELL_RE = re.compile(
    r"^\s*(?:forward|reverse|fwd|rev|sense|antisense|primer|sequence|seq|5\s*['′]|3\s*['′])\s*[:=\-]",
    re.IGNORECASE,
)
_GREEK_BETA_ACTIN_RE = re.compile(r"^(?:[βΒb]|beta)[\s\-_]*actin$", re.IGNORECASE)


def _cell_contains_sequence(cell: str) -> bool:
    if not cell:
        return False
    if _ROLE_PREFIX_CELL_RE.search(cell) or _EXPLICIT_53_SEQ_RE.search(cell):
        return True
    cleaned = _clean_sequence_letters(cell)
    if _classify_sequence_candidate(cell).kind != "reject":
        return True
    if _EMBEDDED_NUC_SEQ_RE.search(cleaned):
        return True
    return False


def _normalize_target_name(raw_label: str) -> str:
    s = re.sub(r"\s+", " ", (raw_label or "").strip())
    if not s:
        return ""
    if _ROLE_PREFIX_CELL_RE.search(s) or _EXPLICIT_53_SEQ_RE.search(s):
        return ""
    # Reject cells embedding a >=10-nt primer sequence (e.g. "REVERSE: AACCTCCTGAAGTGCTGCTCC" or bare DNA)
    if _EMBEDDED_NUC_SEQ_RE.search(_clean_sequence_letters(s)):
        return ""
    s = re.sub(
        r"[\s\-_]*\(?(\bforward\b|\breverse\b|\bfwd\b|\brev\b|\bsense\b|\bantisense\b)\)?\s*$",
        "",
        s,
        flags=re.IGNORECASE,
    )
    s = re.sub(r"[\s\-_]+(?:f|r|fw|rv|as)$", "", s, flags=re.IGNORECASE)
    s = s.strip(" :;,-_()[]")
    if not s or len(s) > 28 or len(s.split()) > 3 or ":" in s:
        return ""
    if s.isdigit() or sum(ch.isalnum() for ch in s) < 2:
        return ""
    if _GREEK_BETA_ACTIN_RE.match(s) or s.lower() == "actin":
        return "ACTB"
    if s.lower() in {
        "",
        "primer",
        "primers",
        "sequence",
        "sequences",
        "forward",
        "reverse",
        "sense",
        "antisense",
        "gene",
        "target",
        "name",
        "oligo",
        "5'-3'",
        "5'->3'",
        "were",
        "was",
        "are",
        "been",
        "have",
        "with",
        "from",
        "that",
        "this",
        "used",
        "using",
        "shown",
        "each",
        "both",
        "also",
        "into",
        "than",
        "then",
        "when",
        "where",
        "which",
        "while",
        "only",
        "more",
        "such",
        "for",
        "and",
        "the",
        "not",
        "but",
        "table",
        "figure",
        "forward",
        "reverse",
        "sense",
        "antisense",
        "primer",
        "primers",
        "sequence",
        "sequences",
        "probe",
        "probes",
        "gene",
        "genes",
        "human",
        "mouse",
        "rat",
        "mice",
        "rats",
        "control",
        "sample",
        "samples",
        "method",
        "methods",
        "results",
        "assay",
        "pcr",
        "qpcr",
        "rt-pcr",
        "sirna",
        "shrna",
        "sgrna",
        "mrna",
        "cdna",
        "dna",
        "rna",
    }:
        return ""
    return s.upper()


def _infer_role(label: str) -> str:
    if _ROLE_FORWARD_RE.search(label or ""):
        return "forward"
    if _ROLE_REVERSE_RE.search(label or ""):
        return "reverse"
    return "unknown"


SequenceKind = Literal["valid", "typo", "reject"]


class _SequenceClassification(NamedTuple):
    kind: SequenceKind
    cleaned: str
    invalid_chars: list[str]


def _classify_sequence_candidate(raw_seq: str) -> _SequenceClassification:
    cleaned = _clean_sequence_letters(raw_seq)
    if not (15 <= len(cleaned) <= 65):
        return _SequenceClassification("reject", cleaned, [])
    if not cleaned.isalpha():
        return _SequenceClassification("reject", cleaned, [])
    valid_count = sum(1 for ch in cleaned if ch in _VALID_NUC_BASES)
    if valid_count == len(cleaned):
        return _SequenceClassification("valid", cleaned, [])
    invalid_non_iupac = sorted({ch for ch in cleaned if ch in _INVALID_NUC_LETTERS})
    other_bad = [ch for ch in cleaned if ch not in _VALID_NUC_BASES]
    ratio = valid_count / len(cleaned)
    if ratio >= 0.88 and 1 <= len(other_bad) <= 3 and invalid_non_iupac:
        return _SequenceClassification("typo", cleaned, invalid_non_iupac)
    return _SequenceClassification("reject", cleaned, [])


class NucleotideReagentDetector:
    """Offline structural & consistency screening of PCR primers and siRNA/shRNA sequences."""

    name = "bio_nucleotide_reagent_screen"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        records: list[dict[str, Any]] = []
        tables_scanned = 0
        blocks_scanned = 0

        for table in doc.tables or []:
            tables_scanned += 1
            records.extend(self._extract_from_table(table))

        for page_0idx, text in _split_non_reference_blocks(doc):
            blocks_scanned += 1
            records.extend(self._extract_from_text_block(page_0idx, text))

        findings: list[Finding] = []
        emitted_keys: set[tuple[str, str]] = set()

        for rec in records:
            if rec["kind"] != "typo":
                continue
            key = ("invalid_nucleotide_typo", rec["seq"])
            if key in emitted_keys:
                continue
            emitted_keys.add(key)
            bad_chars = ", ".join(rec["invalid_chars"])
            target_str = rec["target"] or "unlabeled reagent"
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium",
                    title=f"Invalid non-nucleotide letter(s) [{bad_chars}] in reagent sequence ({target_str})",
                    evidence=(
                        f"Reagent sequence '{rec['seq']}' (target: {target_str}) contains "
                        f"non-IUPAC letter(s) [{bad_chars}], typical of OCR or copy-paste corruption. "
                        f"Context: \"{rec['snippet']}\""
                    ),
                    location=rec["location"],
                    raw={
                        "kind": "text_span",
                        "page": rec["page"],
                        "phrase": rec["seq"],
                        "snippet": rec["snippet"],
                        "context_snippet": str(rec["snippet"])[:240],
                        "matched_items": [rec["seq"]] + ([rec["target"]] if rec["target"] else []),
                        "check": "invalid_nucleotide_typo",
                        "invalid_chars": rec["invalid_chars"],
                        "targets": [rec["target"]] if rec["target"] else [],
                    },
                )
            )

        valid_records = [r for r in records if r["kind"] == "valid"]

        by_seq: dict[str, list[dict[str, Any]]] = {}
        for rec in valid_records:
            if len(rec["seq"]) >= 16 and rec["target"]:
                by_seq.setdefault(rec["seq"], []).append(rec)

        for seq, recs in sorted(by_seq.items()):
            distinct_targets = sorted({r["target"] for r in recs})
            if len(distinct_targets) < 2:
                continue
            has_ctrl = any(_NEGATIVE_CONTROL_RE.search(t) for t in distinct_targets)
            has_non_ctrl = any(not _NEGATIVE_CONTROL_RE.search(t) for t in distinct_targets)
            ctrl_note = " (target gene and negative/scrambled control share identical sequence!)" if (has_ctrl and has_non_ctrl) else ""
            first = recs[0]
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="high",
                    title=f"Identical nucleotide sequence assigned to multiple targets: {', '.join(distinct_targets[:4])}",
                    evidence=(
                        f"Exact {len(seq)}-nt sequence '{seq}' is claimed for distinct targets "
                        f"{', '.join(distinct_targets)}{ctrl_note}. Context: \"{first['snippet']}\""
                    ),
                    location=first["location"],
                    raw={
                        "kind": "text_span",
                        "page": first["page"],
                        "phrase": seq,
                        "snippet": first["snippet"],
                        "context_snippet": str(first["snippet"])[:240],
                        "matched_items": ([seq] + distinct_targets)[:20],
                        "check": "cross_target_sequence_reuse",
                        "targets": distinct_targets,
                        "control_target_collision": bool(has_ctrl and has_non_ctrl),
                    },
                )
            )

        by_target_role: dict[str, dict[str, list[dict[str, Any]]]] = {}
        for rec in valid_records:
            if rec["target"] and rec["role"] in ("forward", "reverse"):
                by_target_role.setdefault(rec["target"], {"forward": [], "reverse": []})[rec["role"]].append(rec)

        for target, roles in sorted(by_target_role.items()):
            fwd_seqs = {r["seq"]: r for r in roles["forward"]}
            rev_seqs = {r["seq"]: r for r in roles["reverse"]}
            for seq in sorted(set(fwd_seqs) & set(rev_seqs)):
                if len(seq) < 15:
                    continue
                key = ("identical_forward_reverse", f"{target}:{seq}")
                if key in emitted_keys:
                    continue
                emitted_keys.add(key)
                rec = fwd_seqs[seq]
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="high",
                        title=f"Identical Forward and Reverse primer sequence for {target}",
                        evidence=(
                            f"Target '{target}' lists the exact same {len(seq)}-nt sequence '{seq}' "
                            f"for both Forward and Reverse primers. Context: \"{rec['snippet']}\""
                        ),
                        location=rec["location"],
                        raw={
                            "kind": "text_span",
                            "page": rec["page"],
                            "phrase": seq,
                            "snippet": rec["snippet"],
                            "context_snippet": str(rec["snippet"])[:240],
                            "matched_items": [target, seq],
                            "check": "identical_forward_reverse",
                            "targets": [target],
                        },
                    )
                )

        for rec in valid_records:
            seq = rec["seq"]
            if _ADAPTER_EXEMPT_RE.search(rec["snippet"]) or _ADAPTER_EXEMPT_RE.search(rec["target"]):
                continue
            homo_m = _HOMOPOLYMER_RE.search(seq)
            gc_pct = 100.0 * sum(1 for ch in seq if ch in ("G", "C")) / len(seq)
            is_extreme_gc = (16 <= len(seq) <= 30) and (gc_pct < 10.0 or gc_pct > 92.0)
            if homo_m:
                key = ("extreme_homopolymer", seq)
                if key not in emitted_keys:
                    emitted_keys.add(key)
                    run_str = homo_m.group(0)
                    target_str = rec["target"] or "unlabeled reagent"
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity="medium",
                            title=f"Extreme homopolymer run ({len(run_str)}x '{run_str[0]}') in nucleotide reagent ({target_str})",
                            evidence=(
                                f"Reagent sequence '{seq}' ({target_str}) contains a {len(run_str)}-base "
                                f"homopolymer run '{run_str}', implausible for a functional primer/oligo. "
                                f"Context: \"{rec['snippet']}\""
                            ),
                            location=rec["location"],
                            raw={
                                "kind": "text_span",
                                "page": rec["page"],
                                "phrase": seq,
                                "snippet": rec["snippet"],
                                "context_snippet": str(rec["snippet"])[:240],
                                "matched_items": [seq] + ([rec["target"]] if rec["target"] else []),
                                "check": "extreme_homopolymer",
                                "homopolymer_len": len(run_str),
                                "gc_pct": round(gc_pct, 2),
                                "targets": [rec["target"]] if rec["target"] else [],
                            },
                        )
                    )
            elif is_extreme_gc:
                key = ("extreme_gc_content", seq)
                if key not in emitted_keys:
                    emitted_keys.add(key)
                    target_str = rec["target"] or "unlabeled reagent"
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity="medium",
                            title=f"Extreme GC content ({gc_pct:.1f}%) in {len(seq)}-nt primer ({target_str})",
                            evidence=(
                                f"PCR primer sequence '{seq}' ({target_str}) has GC content {gc_pct:.1f}% "
                                f"(outside [10%, 92%]), implausible for standard PCR amplification. "
                                f"Context: \"{rec['snippet']}\""
                            ),
                            location=rec["location"],
                            raw={
                                "kind": "text_span",
                                "page": rec["page"],
                                "phrase": seq,
                                "snippet": rec["snippet"],
                                "context_snippet": str(rec["snippet"])[:240],
                                "matched_items": [seq] + ([rec["target"]] if rec["target"] else []),
                                "check": "extreme_gc_content",
                                "gc_pct": round(gc_pct, 2),
                                "targets": [rec["target"]] if rec["target"] else [],
                            },
                        )
                    )

        return DetectorResult(
            detector=self.name,
            ok=True,
            findings=findings,
            stats={
                "tables_scanned": tables_scanned,
                "blocks_scanned": blocks_scanned,
                "sequences_extracted": len(records),
                "findings_emitted": len(findings),
            },
        )

    def _extract_from_table(self, table: ExtractedTable) -> list[dict[str, Any]]:
        headers = [str(h or "").strip() for h in (table.headers or [])]
        rows = table.rows or []
        if not rows:
            return []

        header_joined = " ".join(headers)
        if _PEPTIDE_HEADER_RE.search(header_joined) and not _PRIMER_CONTEXT_RE.search(header_joined):
            return []

        table_has_primer_ctx = bool(_PRIMER_CONTEXT_RE.search(header_joined))
        if not table_has_primer_ctx:
            sample_text = " ".join(
                str(c or "") for row in rows[:8] for c in row
            )
            table_has_primer_ctx = bool(_PRIMER_CONTEXT_RE.search(sample_text))

        num_cols = max([len(headers), *(len(r) for r in rows)], default=0)
        peptide_cols: set[int] = set()
        for c in range(num_cols):
            h = headers[c] if c < len(headers) else ""
            if _PEPTIDE_HEADER_RE.search(h):
                peptide_cols.add(c)
                continue
            alpha_cells = 0
            low_nuc_cells = 0
            for r in rows:
                if c >= len(r):
                    continue
                cleaned = _clean_sequence_letters(str(r[c] or ""))
                if len(cleaned) >= 12 and cleaned.isalpha():
                    alpha_cells += 1
                    frac = sum(1 for ch in cleaned if ch in _VALID_NUC_BASES) / len(cleaned)
                    if frac < 0.75:
                        low_nuc_cells += 1
            if alpha_cells >= 2 and low_nuc_cells / alpha_cells >= 0.5:
                peptide_cols.add(c)

        gene_col: int | None = None
        dir_col: int | None = None
        for idx, h in enumerate(headers):
            hl = h.lower()
            if gene_col is None and re.search(r"\b(?:gene|target|primer\s*name|name|symbol|rna|sirna|shrna|lncrna|mirna)\b", hl):
                gene_col = idx
            if dir_col is None and re.search(r"\b(?:direction|strand|orientation|type|role)\b", hl):
                dir_col = idx

        page_0idx = int(table.source_index) if table.source_kind == "pdf_native" else 0
        loc = (
            f"Page {page_0idx + 1} (Table {table.table_id})"
            if table.source_kind == "pdf_native"
            else f"Table {table.table_id}"
        )

        extracted: list[dict[str, Any]] = []
        last_target = ""

        for row in rows:
            row_strs = [str(c or "").strip() for c in row]
            row_joined = " | ".join(row_strs)

            row_target_raw = ""
            if (
                gene_col is not None
                and gene_col < len(row_strs)
                and row_strs[gene_col]
                and not _cell_contains_sequence(row_strs[gene_col])
            ):
                row_target_raw = row_strs[gene_col]
            elif row_strs:
                for c_idx, cell in enumerate(row_strs):
                    if not cell or _cell_contains_sequence(cell):
                        continue
                    row_target_raw = cell
                    break

            row_target = _normalize_target_name(row_target_raw)
            if row_target:
                last_target = row_target
            elif last_target and any(
                _ROLE_FORWARD_RE.search(s) or _ROLE_REVERSE_RE.search(s) for s in row_strs[:2]
            ):
                row_target = last_target

            row_dir_raw = row_strs[dir_col] if (dir_col is not None and dir_col < len(row_strs)) else ""
            row_role_hint = _infer_role(row_dir_raw) if row_dir_raw else _infer_role(row_target_raw)

            for c_idx, cell in enumerate(row_strs):
                if c_idx in peptide_cols or not cell:
                    continue
                col_header = headers[c_idx] if c_idx < len(headers) else ""
                col_role = _infer_role(col_header)
                role = col_role if col_role != "unknown" else row_role_hint

                candidates: list[str] = []
                for m in _EXPLICIT_53_SEQ_RE.finditer(cell):
                    candidates.append(m.group(1))
                if not candidates and (table_has_primer_ctx or col_role != "unknown" or _PRIMER_CONTEXT_RE.search(col_header)):
                    for m in _BARE_TYPO_SEQ_RE.finditer(_clean_sequence_letters(cell)):
                        candidates.append(m.group(1))

                for raw_seq in candidates:
                    classified = _classify_sequence_candidate(raw_seq)
                    if classified.kind == "reject":
                        continue
                    extracted.append(
                        {
                            "kind": classified.kind,
                            "seq": classified.cleaned,
                            "invalid_chars": classified.invalid_chars,
                            "target": row_target,
                            "role": role,
                            "page": page_0idx,
                            "location": loc,
                            "snippet": row_joined[:220],
                        }
                    )
        return extracted

    def _extract_from_text_block(self, page_0idx: int, text: str) -> list[dict[str, Any]]:
        if not _PRIMER_CONTEXT_RE.search(text):
            return []
        loc = f"Page {page_0idx + 1}"
        extracted: list[dict[str, Any]] = []
        seen_spans: set[tuple[int, int]] = set()

        for m in _INLINE_GENE_ROLE_RE.finditer(text):
            raw_seq = m.group("seq")
            classified = _classify_sequence_candidate(raw_seq)
            if classified.kind == "reject":
                continue
            target = _normalize_target_name(m.group("gene"))
            role = _infer_role(m.group("role"))
            seen_spans.add(m.span("seq"))
            extracted.append(
                {
                    "kind": classified.kind,
                    "seq": classified.cleaned,
                    "invalid_chars": classified.invalid_chars,
                    "target": target,
                    "role": role,
                    "page": page_0idx,
                    "location": loc,
                    "snippet": _snippet(text, m.start(), m.end(), 100),
                }
            )

        for m in _EXPLICIT_53_SEQ_RE.finditer(text):
            if any(m.start(1) >= s and m.end(1) <= e for s, e in seen_spans):
                continue
            classified = _classify_sequence_candidate(m.group(1))
            if classified.kind == "reject":
                continue
            seen_spans.add(m.span(1))
            ctx = text[max(0, m.start() - 80) : min(len(text), m.end() + 40)]
            extracted.append(
                {
                    "kind": classified.kind,
                    "seq": classified.cleaned,
                    "invalid_chars": classified.invalid_chars,
                    "target": self._guess_inline_target(text[max(0, m.start() - 60) : m.start()]),
                    "role": _infer_role(ctx),
                    "page": page_0idx,
                    "location": loc,
                    "snippet": _snippet(text, m.start(), m.end(), 100),
                }
            )

        for m in _BARE_NUC_SEQ_RE.finditer(text):
            if any(m.start(1) >= s and m.end(1) <= e for s, e in seen_spans):
                continue
            near = text[max(0, m.start() - 120) : min(len(text), m.end() + 120)]
            if not _PRIMER_CONTEXT_RE.search(near):
                continue
            classified = _classify_sequence_candidate(m.group(1))
            if classified.kind == "reject":
                continue
            extracted.append(
                {
                    "kind": classified.kind,
                    "seq": classified.cleaned,
                    "invalid_chars": classified.invalid_chars,
                    "target": self._guess_inline_target(text[max(0, m.start() - 60) : m.start()]),
                    "role": _infer_role(near),
                    "page": page_0idx,
                    "location": loc,
                    "snippet": _snippet(text, m.start(), m.end(), 100),
                }
            )

        return extracted

    @staticmethod
    def _guess_inline_target(prefix: str) -> str:
        m = re.search(
            r"([A-Za-z][A-Za-z0-9\-_]{1,18})\s*(?:\(?(?:forward|reverse|fwd|rev|sense|antisense|primer|sirna|shrna)\)?\s*)?[:=\-]?\s*$",
            prefix,
            re.IGNORECASE,
        )
        if not m:
            return ""
        return _normalize_target_name(m.group(1))
