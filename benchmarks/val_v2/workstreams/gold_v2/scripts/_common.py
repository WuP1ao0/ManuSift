"""Shared helpers for M2 gold.v2 loci extraction (val_v2, 100 positives).

Adapted from benchmarks/bench_500/workstreams/gold_v2/scripts/_common.py
(same PubPeer-100 taxonomy, TOKEN_RULES and choose_fraud_method rules).
Read-only inputs live in benchmarks/val_v2/shards/*, benchmarks/val_v2/pools/*
and benchmarks/pilot_50/data/retraction_watch.csv.
All writes stay inside benchmarks/val_v2/workstreams/gold_v2/.

Definitions (mirroring pilot gold_audit/scripts/verify_pdf_loci.py):
  Category A = accessible evidence names a concrete artefact
               (figure/table/sub-figure/statistic-specific term).
  Category B = notice text accessible/usable but generic (no concrete artefact).
  Category C = notice full text not accessible/usable; token-level evidence only.

verifiable_from_artifacts (product decision 4B, strict):
  True only when the locus names a concrete artefact AND pymupdf locates it
  in the local clean PDF (or a downloaded companion). Ethics/authorship/
  peer-review loci (fraud_method_id 93/88/89) are external artefacts and are
  never marked verifiable from the PDF alone. Everything else that cannot be
  located is honestly False with an unverifiable_reason (refusal slice).
"""
from __future__ import annotations

import html as html_mod
import json
import re
import sys
from pathlib import Path

VAL_V2 = Path(__file__).resolve().parents[3]         # D:\ManuSift\benchmarks\val_v2
ROOT = VAL_V2.parents[1]                             # D:\ManuSift
SHARDS = VAL_V2 / "shards"
POOLS = VAL_V2 / "pools"
SCRIPTS_VAL = VAL_V2 / "scripts"
OUT_DIR = VAL_V2 / "workstreams" / "gold_v2"
CACHE_DIR = OUT_DIR / "cache"
RW_CSV = ROOT / "benchmarks" / "pilot_50" / "data" / "retraction_watch.csv"
BENCH = VAL_V2  # back-compat alias (not used for val paths)
SHARD_NAMES = ("s1_excel_nature_bmc", "s2_excel_springer_plos_frontiers",
               "s3_multimodal_visual_chem", "s4_multimodal_stats_text_cs")
if str(SCRIPTS_VAL) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_VAL))
if str(ROOT / "benchmarks" / "bench_500" / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "benchmarks" / "bench_500" / "scripts"))

MODALITIES = ("image_reuse", "image_tamper", "table_source_data",
              "stats_inconsistency", "text_papermill", "citation_metadata")

# ---------------------------------------------------------------- RW tokens
# token -> (modality, representative fraud_method_id); base map from pilot
# gold_audit/scripts/semi_auto_extract.py TOKEN_RULES, extended with tokens
# observed in the 500-paper pool (generic tokens map to their modality default).
TOKEN_RULES: list[tuple[str, str, int]] = [
    ("Manipulation of Images", "image_tamper", 21),
    ("Falsification/Fabrication of Image", "image_tamper", 23),
    ("Error in Image", "image_tamper", 30),
    ("Unreliable Image", "image_tamper", 25),
    ("Duplication of/in Image", "image_reuse", 1),
    ("Plagiarism of Image", "image_reuse", 4),
    ("Concerns/Issues about Image", "image_reuse", 3),
    ("Original Data and/or Images not Provided and/or not Available", "image_reuse", 2),
    ("Duplication of Data", "table_source_data", 48),
    ("Plagiarism of Data", "table_source_data", 49),
    ("Falsification/Fabrication of Data", "table_source_data", 66),
    ("Manipulation of Data", "table_source_data", 66),
    ("Error in Data", "table_source_data", 59),
    ("Concerns/Issues about Data", "table_source_data", 62),
    ("Unreliable Data", "table_source_data", 66),
    ("Results Not Reproducible", "table_source_data", 60),
    ("Error in Analyses", "stats_inconsistency", 74),
    ("Falsification/Fabrication of Results", "stats_inconsistency", 78),
    ("Manipulation of Results", "stats_inconsistency", 67),
    ("Error in Results and/or Conclusions", "stats_inconsistency", 74),
    ("Unreliable Results and/or Conclusions", "stats_inconsistency", 74),
    ("Concerns/Issues about Results and/or Conclusions", "stats_inconsistency", 74),
    ("Error in Methods", "stats_inconsistency", 74),
    ("Concerns/Issues about Methods", "stats_inconsistency", 68),
    ("Paper Mill", "text_papermill", 83),
    ("Computer-Aided Content or Computer-Generated Content", "text_papermill", 92),
    ("Plagiarism of Text", "text_papermill", 81),
    ("Plagiarism of/in Article", "text_papermill", 81),
    ("Euphemisms for Plagiarism", "text_papermill", 81),
    ("Duplication of/in Article", "text_papermill", 90),
    ("Duplication of Text", "text_papermill", 81),
    ("Euphemisms for Duplication", "text_papermill", 90),
    ("Salami Slicing", "text_papermill", 90),
    ("Taken from Dissertation/Thesis", "text_papermill", 81),
    ("Taken via Translation", "text_papermill", 91),
    ("Error in Text", "text_papermill", 83),
    ("Cites Retracted Work", "citation_metadata", 85),
    ("Concerns/Issues about Referencing/Attributions", "citation_metadata", 85),
    ("False/Forged Authorship", "citation_metadata", 88),
    ("Concerns/Issues about Authorship/Affiliation", "citation_metadata", 88),
    ("False/Forged Affiliation", "citation_metadata", 88),
    ("Compromised Peer Review", "citation_metadata", 89),
    ("Concerns/Issues about Peer Review", "citation_metadata", 89),
    ("Rogue Editor", "citation_metadata", 89),
    ("Taken via Peer Review", "citation_metadata", 89),
    ("Lack of IRB/IACUC Approval and/or Compliance", "citation_metadata", 93),
    ("Informed/Patient Consent - None/Withdrawn", "citation_metadata", 93),
    ("Ethical Violations by Author", "citation_metadata", 93),
    ("Concerns/Issues about Human Subject Welfare", "citation_metadata", 93),
    ("Concerns/Issues about Animal Welfare", "citation_metadata", 93),
]
TOKEN_MAP = {tok.lower(): (mod, fid) for tok, mod, fid in TOKEN_RULES}

MODALITY_DEFAULT_FID = {
    "image_reuse": 1, "image_tamper": 30, "table_source_data": 62,
    "stats_inconsistency": 74, "text_papermill": 83, "citation_metadata": 85,
}
# fid whose artefact lives outside the PDF (ethics / authorship / peer review)
EXTERNAL_FIDS = {88, 89, 93}

# ---------------------------------------------------------------- text utils
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")


def clean_text(t: str | None) -> str:
    if not t:
        return ""
    t = html_mod.unescape(str(t))
    t = TAG_RE.sub(" ", t)
    return WS_RE.sub(" ", t).strip()


BLOCKED_MARKERS = ("are you a robot", "captcha", "cloudflare", "just a moment",
                   "browser check", "安全验证", "正在进行安全验证", "enable javascript",
                   "please enable javascript")
JS_MARKERS = ("document.getelementbyid", "sitecatalyst", "window.location",
              "var ", "function(", "mustardcut", "{max-width", ":not(", "twnum")
RETRACT_ACTION_RE = re.compile(
    r"(has been retracted|have retracted|has retracted|is being retracted|"
    r"retracted this article|retract(ed|s)?\s+the article|article\s+(was|is)\s+withdrawn|"
    r"remove(d)?\s+this article|retraction note|notice of retraction|"
    r"editor[s]?\s+(in chief\s+)?(have|has|decided)|no longer have confidence|"
    r"lost confidence|publisher.{0,40}retract)", re.I)
CONCERN_RE = re.compile(
    r"(concern|overlap|duplicat|identical|similar to|error|incorrect|inaccur|"
    r"irregular|mismatch|manipulat|falsif|fabricat|unreliable|questionable|"
    r"flaw|reus(e|ed)|splic|tamper|mislabel|unavailable|unable to verify|"
    r"does not (match|exist)|not reproducible|plagiar|fabricated data)", re.I)


def is_usable_notice_text(text: str | None) -> bool:
    """True when text looks like readable retraction-notice body (not JS/bot-wall/article abstract handled by caller)."""
    t = clean_text(text or "")
    if len(t) < 120:
        return False
    low = t.lower()
    js_hits = sum(low.count(m) for m in JS_MARKERS)
    blocked_hits = sum(low.count(m) for m in BLOCKED_MARKERS)
    has_action = bool(RETRACT_ACTION_RE.search(t))
    has_concern = bool(CONCERN_RE.search(t))
    if blocked_hits >= 1 and not has_action:
        return False
    if js_hits >= 3 and not has_action:
        return False
    if has_action or has_concern:
        return True
    # long PMC/publisher full text without the exact verbs still counts if it is
    # evidently a notice record (retraction in first 2000 chars)
    if len(t) >= 2000 and "retract" in low[:2000]:
        return True
    return False


# ---------------------------------------------------------------- fig/table mentions
_SUPP_FIG_RE = re.compile(r"(?i)\bsupplementary\s+(?:figure|fig\.?)\s*([0-9]+[a-zA-Z]?)\b")
_SUPP_TAB_RE = re.compile(r"(?i)\bsupplementary\s+table\s*([0-9]+[a-zA-Z]?)\b")
_SFIG_RE = re.compile(r"(?i)\bfig(?:ure)?\.?\s*S([0-9]+[a-zA-Z]?)\b")
_STAB_RE = re.compile(r"(?i)\btable\s*S([0-9]+[a-zA-Z]?)\b")
_FIG_RE = re.compile(r"(?i)\bfig(?:ure)?s?\.?\s*([0-9]{1,3})\s*([A-Za-z])?\b")
_TAB_RE = re.compile(r"(?i)\btables?\s*([0-9]{1,3})\s*([A-Za-z])?\b")
_RANGE_RE = re.compile(r"(?i)\b(fig(?:ure)?s?|tables?)\s*([0-9]{1,3})\s*(?:-|–|—|to)\s*([0-9]{1,3})\b")


def _norm_fig(num: str, panel: str | None) -> str:
    s = f"Figure {num}"
    if panel:
        s += panel.upper()
    return s


def _norm_tab(num: str, panel: str | None) -> str:
    s = f"Table {num}"
    if panel and len(panel) == 1 and panel.isalpha():
        # Table 1A style is rare; keep only when letter was attached in source
        s += panel.upper()
    return s


def mentions_in_window(text: str) -> list[str]:
    """All Figure/Table mentions in text (no filtering), natural-sorted unique."""
    t = text or ""
    out: set[str] = set()
    for m in _SUPP_FIG_RE.finditer(t):
        out.add(f"Supplementary Figure {m.group(1)}")
    for m in _SFIG_RE.finditer(t):
        out.add(f"Supplementary Figure S{m.group(1)}")
    for m in _SUPP_TAB_RE.finditer(t):
        out.add(f"Supplementary Table {m.group(1)}")
    for m in _STAB_RE.finditer(t):
        out.add(f"Supplementary Table S{m.group(1)}")
    for m in _RANGE_RE.finditer(t):
        kind = m.group(1).lower()
        a, b = int(m.group(2)), int(m.group(3))
        if 0 < b - a <= 5:
            for n in range(a, b + 1):
                out.add(f"Figure {n}" if kind.startswith("fig") else f"Table {n}")
    # enumerated lists: "Figs. 2 and 3", "Figures 1, 3 and 5", "Tables 1 and 2"
    _LIST_FIG_RE = re.compile(r"(?i)\bfig(?:ure)?s?\.?\s*((?:[0-9]+[A-Za-z]?\s*(?:,|and|&)\s*)+[0-9]+[A-Za-z]?)")
    _LIST_TAB_RE = re.compile(r"(?i)\btables?\s*((?:[0-9]+[A-Za-z]?\s*(?:,|and|&)\s*)+[0-9]+[A-Za-z]?)")
    list_spans = []
    for m in _LIST_FIG_RE.finditer(t):
        list_spans.append(m.span())
        for num, panel in re.findall(r"([0-9]+)([A-Za-z])?", m.group(1)):
            out.add(_norm_fig(num, panel.upper() if panel and panel.isupper() else
                              (panel if panel else None)))
    for m in _LIST_TAB_RE.finditer(t):
        list_spans.append(m.span())
        for num, panel in re.findall(r"([0-9]+)([A-Za-z])?", m.group(1)):
            out.add(_norm_tab(num, panel.upper() if panel and panel.isupper() else None))
    # plain mentions excluding positions already covered by supp/range/list patterns
    supp_spans = [m.span() for m in _SUPP_FIG_RE.finditer(t)] + [m.span() for m in _SFIG_RE.finditer(t)] \
        + [m.span() for m in _SUPP_TAB_RE.finditer(t)] + [m.span() for m in _STAB_RE.finditer(t)] \
        + [m.span() for m in _RANGE_RE.finditer(t)] + list_spans

    def _in_supp(span):
        return any(span[0] >= s[0] and span[1] <= s[1] for s in supp_spans)

    for m in _FIG_RE.finditer(t):
        if _in_supp(m.span()):
            continue
        panel = m.group(2)
        # a bare letter glued to the number is a panel (2A); a separated single
        # letter word (e.g. "Fig. 1 A ...") also panel — regex allows \s*; but
        # avoid swallowing the next word's first letter: require letter attached
        # or uppercase. group includes following letter only if adjacent-ish.
        raw = m.group(0)
        pn = None
        mm = re.search(r"([0-9]+)([A-Za-z])\s*$", raw)
        if mm and mm.group(2).isupper():
            pn = mm.group(2)
        elif mm and not re.search(r"\s+[A-Za-z]\s*$", raw):
            pn = mm.group(2)  # attached lowercase panel like 7c
        out.add(_norm_fig(m.group(1), pn))
    for m in _TAB_RE.finditer(t):
        if _in_supp(m.span()):
            continue
        raw = m.group(0)
        pn = None
        mm = re.search(r"([0-9]+)([A-Za-z])\s*$", raw)
        if mm and (mm.group(2).isupper() and len(mm.group(1)) >= 1 and raw.rstrip()[-1].isupper()):
            # Table panels are uncommon; only keep attached uppercase letter
            if re.search(r"[0-9][A-Z]\s*$", raw):
                pn = mm.group(2)
        out.add(_norm_tab(m.group(1), pn))

    def _key(s: str):
        kind = 0 if s.startswith("Figure") else 1 if s.startswith("Table") else 2 if "Figure" in s else 3
        mm = re.search(r"([0-9]+)", s)
        return (kind, int(mm.group(1)) if mm else 0, s)

    return sorted(out, key=_key)


CANONICAL_MENTION_RE = re.compile(
    r"^\s*(supplementary\s+)?(fig\.?|figure|table)\s*[0-9]+[a-zA-Z]?\s*$", re.I)


def canonical_field_mentions(vals) -> list[str]:
    """Filter a stored figure_mentions field down to canonical Figure/Table labels."""
    out: list[str] = []
    seen: set[str] = set()
    for v in vals or []:
        if not isinstance(v, str) or not CANONICAL_MENTION_RE.match(v):
            continue
        ms = mentions_in_window(v)
        for m in ms:
            if m not in seen:
                seen.add(m)
                out.append(m)
    return out


def extract_targets(evidence_text: str, field_mentions: list[str] | None = None) -> list[str]:
    """Figure/Table targets named in a concern context (or field mentions, trusted).

    Long publisher/PMC texts contain boilerplate and references to figures in
    passing; a mention counts as a named locus target only when its +/-350-char
    window contains a concern/retraction keyword. Short notices (<2500 chars)
    are treated as wholly on-topic. Field mentions (s2 canonical) are trusted.
    """
    t = clean_text(evidence_text or "")
    targets = mentions_in_window(t)
    if len(t) >= 2500 and targets:
        kept = []
        low = t.lower()
        for tg in targets:
            # keep the target if ANY occurrence sits in a concern window
            pat = re.compile(rf"(?i)\b{fig_tab_token_re(tg)}\b")
            hit = False
            for mm in pat.finditer(t):
                win = low[max(0, mm.start() - 350): mm.end() + 350]
                if CONCERN_RE.search(win) or "retract" in win:
                    hit = True
                    break
            if hit:
                kept.append(tg)
        targets = kept
    merged: list[str] = []
    seen: set[str] = set()
    order = {s: i for i, s in enumerate(mentions_in_window(t + " " + tg_join(field_mentions or [])))}
    for tg in list(field_mentions or []) + targets:
        if tg not in seen:
            seen.add(tg)
            merged.append(tg)
    merged.sort(key=lambda s: order.get(s, 99))
    # stable natural sort fallback
    def _k(s: str):
        kind = 0 if s.startswith("Figure") else 1 if s.startswith("Table") else 2 if "Figure" in s else 3
        mm = re.search(r"([0-9]+)", s)
        return (kind, int(mm.group(1)) if mm else 0, s)
    return sorted(merged, key=_k)


def tg_join(vals) -> str:
    return " ".join(vals or [])


def fig_tab_token_re(target: str) -> str:
    parts = target.split()
    if parts and parts[0].lower() == "supplementary":
        token = parts[-1]
        num = token.lstrip("Ss")
        if parts[1].lower().startswith("fig"):
            return (r"(supplementary\s+fig(?:ure)?\.?\s*" + re.escape(num)
                    + r"|fig(?:ure)?\.?\s*S" + re.escape(num) + r")")
        return (r"(supplementary\s+table\s*" + re.escape(num)
                + r"|table\s*S" + re.escape(num) + r")")
    kind = parts[0].lower()
    num = parts[-1]
    if kind.startswith("fig"):
        return r"fig(?:ure)?s?\.?\s*" + re.escape(num)
    return r"tables?\s*" + re.escape(num)


STAT_SPECIFIC_RE = re.compile(
    r"(\bGRIM(MER)?\b|\bSPRITE\b|\bBenford\b|impossible\s+(mean|standard deviation|sd)\b|"
    r"tortured phrase|degrees of freedom.{0,40}(incorrect|wrong|inconsistent|error)|"
    r"p\s*[- ]?hacking)", re.I)


# ---------------------------------------------------------------- loading shards
def _as_list(v) -> list:
    if v is None:
        return []
    if isinstance(v, list):
        return v
    return [v]


def _urls_from(obj) -> list[str]:
    out: list[str] = []
    for u in _as_list(obj):
        if isinstance(u, str) and u.startswith("http"):
            out.append(u)
        elif isinstance(u, dict):
            for key in ("url", "href"):
                if isinstance(u.get(key), str):
                    out.append(u[key])
    return out


_URL_RE = re.compile(r"https?://[^\s\"'<>\]\)},;]+")


def _urls_split(obj) -> list[str]:
    """URLs from str/list/dict, splitting ';'-joined strings (S3 rw_urls)."""
    out: list[str] = []
    for u in _as_list(obj):
        if isinstance(u, str):
            for piece in re.split(r"[;\s]+", u.strip()):
                piece = piece.strip().strip(".,)")
                if piece.startswith("http"):
                    out.append(piece)
        elif isinstance(u, dict):
            for key in ("url", "href", "path"):
                if isinstance(u.get(key), str) and u[key].startswith("http"):
                    out.append(u[key])
    return out


def _pubpeer_urls_from_texts(texts: list[str]) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for t in texts or []:
        for u in _URL_RE.findall(t or ""):
            u = u.rstrip(".,)")
            if "pubpeer.com" in u and u not in seen:
                seen.add(u)
                out.append(u)
    return out


_POOL_CACHE: dict | None = None
_RW_CACHE: dict | None = None


def load_pools() -> dict[str, dict]:
    """doi(lower) -> pool candidate (rw_fid_hint, rw_reasons, rw_notice_doi, rw_urls...)."""
    global _POOL_CACHE
    if _POOL_CACHE is not None:
        return _POOL_CACHE
    pools: dict[str, dict] = {}
    if POOLS.exists():
        for p in sorted(POOLS.glob("*_pool.json")):
            try:
                doc = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            for c in doc.get("candidates") or []:
                if isinstance(c, dict) and c.get("doi"):
                    pools[norm_doi_fix(c["doi"])] = c
    _POOL_CACHE = pools
    return pools


def load_rw_csv() -> dict[str, dict]:
    """OriginalPaperDOI(lower) -> simplified RW row from pilot_50 retraction_watch.csv."""
    global _RW_CACHE
    if _RW_CACHE is not None:
        return _RW_CACHE
    import csv as _csv
    rows: dict[str, dict] = {}
    if RW_CSV.exists():
        with RW_CSV.open(encoding="utf-8", errors="ignore", newline="") as fh:
            for r in _csv.DictReader(fh):
                orig = norm_doi_fix(r.get("OriginalPaperDOI") or "")
                if not orig:
                    continue
                rows[orig] = {
                    "record_id": (r.get("Record ID") or "").strip(),
                    "reason": (r.get("Reason") or "").strip(),
                    "notes": (r.get("Notes") or "").strip(),
                    "urls": (r.get("URLS") or "").strip(),
                    "retraction_doi": norm_doi_fix(r.get("RetractionDOI") or "") or None,
                    "retraction_nature": (r.get("RetractionNature") or "").strip(),
                    "subject": (r.get("Subject") or "").strip(),
                }
    _RW_CACHE = rows
    return rows


def normalize_notice(pos: dict, shard_name: str, pool_cand: dict | None = None,
                     rw_row: dict | None = None) -> dict:
    """Build the unified notice record for a val_v2 positive.

    val_v2 shards store no notice_text / shard_notices.json: evidence comes
    from the positive record itself (rw_reasons, notice_doi or rw_notice_doi,
    rw_urls on S3), the shard pool candidate (rw_fid_hint, rw_notice_doi,
    rw_urls) and the Retraction Watch CSV row (Reason, Notes with PubPeer
    links, RetractionDOI). Output keys mirror bench_500 normalize_notice.
    """
    n = pos or {}
    pool = pool_cand or {}
    rwrow = rw_row or {}
    doi = norm_doi_fix(n.get("doi") or "")
    notice_doi_raw = n.get("notice_doi") or n.get("rw_notice_doi") or pool.get("rw_notice_doi") or rwrow.get("retraction_doi")
    notice_doi = norm_doi_fix(notice_doi_raw) or None
    self_notice = bool(notice_doi and doi and notice_doi == doi)

    reasons: list[str] = []
    for src in (n.get("rw_reasons"), pool.get("rw_reasons")):
        for t in _as_list(src):
            if isinstance(t, str) and t.strip() and t.strip() not in reasons:
                reasons.append(t.strip())
    if not reasons and rwrow.get("reason"):
        reasons = parse_rw_tokens(rwrow["reason"])
    rw_reason = "; ".join(reasons)
    rw_primary = reasons[0] if reasons else ""

    rw_urls: list[str] = []
    for src in (n.get("rw_urls"), pool.get("rw_urls"), rwrow.get("urls")):
        for u in _urls_split(src):
            if u not in rw_urls:
                rw_urls.append(u)
    rw_notes = str(rwrow.get("notes") or "")
    pubpeer = _pubpeer_urls_from_texts(rw_urls + [rw_notes, str(n.get("rw_urls") or ""),
                                                  str(pool.get("rw_urls") or "")])
    for u in _urls_from(n.get("pubpeer_urls")) + _urls_from(n.get("evidence_links")):
        if "pubpeer.com" in u and u not in pubpeer:
            pubpeer.append(u)

    fid_hint = pool.get("rw_fid_hint")
    try:
        fid_hint = int(fid_hint) if fid_hint is not None else None
    except (TypeError, ValueError):
        fid_hint = None

    notice_url = n.get("notice_url") or (f"https://doi.org/{notice_doi}" if notice_doi else "")
    return {
        "doi": doi,
        "shard": n.get("shard") or shard_name,
        "cohort": n.get("cohort") or pool.get("cohort") or "",
        "notice_doi": notice_doi,
        "notice_doi_same_as_article": self_notice,
        "notice_title": "",
        "notice_url": notice_url or "",
        "notice_pmcid": "",
        "notice_text_init": "",
        "notice_text_init_len": 0,
        "notice_text_source_init": "",
        "extra_texts_init": [],
        "figure_mentions_field": canonical_field_mentions(n.get("figure_mentions")),
        "pubpeer_urls": pubpeer,
        "rw_reason_all": rw_reason,
        "rw_primary_token": rw_primary,
        "rw_notes": rw_notes,
        "rw_urls": rw_urls,
        "evidence_links": list(rw_urls),
        "rw_fid_hint": fid_hint,
        "rw_record_id": str(n.get("rw_record_id") or pool.get("rw_record_id") or rwrow.get("record_id") or ""),
        "article_pmcid": str(n.get("pmcid") or ""),
        "errors_init": [],
    }


def _positives_from_doc(doc) -> list[dict]:
    """S1/S2 store {'positives': [...]}; S3/S4 store a bare list."""
    if isinstance(doc, list):
        return [p for p in doc if isinstance(p, dict)]
    if isinstance(doc, dict):
        vals = doc.get("positives")
        return [p for p in vals if isinstance(p, dict)] if isinstance(vals, list) else []
    return []


def load_all() -> tuple[dict[str, dict], dict[str, dict]]:
    """Return (positives_by_doi, unified_notices_by_doi) for all 100 val positives."""
    pools = load_pools()
    rwrows = load_rw_csv()
    positives: dict[str, dict] = {}
    notices: dict[str, dict] = {}
    for shard_name in SHARD_NAMES:
        shard = SHARDS / shard_name
        if not shard.is_dir():
            continue
        doc = json.loads((shard / "shard_positives.json").read_text(encoding="utf-8"))
        for p in _positives_from_doc(doc):
            if not p.get("doi"):
                continue
            doi = norm_doi_fix(p["doi"])
            positives[doi] = p
            notices[doi] = normalize_notice(p, shard_name, pools.get(doi), rwrows.get(doi))
    return positives, notices


def norm_doi_fix(s: str | None) -> str:
    if not s:
        return ""
    s = str(s).strip().lower()
    for pfx in ("https://doi.org/", "http://doi.org/", "doi:"):
        if s.startswith(pfx):
            s = s[len(pfx):]
    return s.strip()


def parse_rw_tokens(reason_all: str) -> list[str]:
    return [t.strip() for t in (reason_all or "").split(";") if t.strip()]


# ---------------------------------------------------------------- fraud-method rules
def _has(text_low: str, *pats: str) -> bool:
    return any(re.search(p, text_low) for p in pats)


def choose_fraud_method(modality: str, evidence_low: str, tokens: list[str],
                        fid_hint: int | None = None) -> tuple[str, int, str]:
    """Return (modality, fraud_method_id, rule_name). Specific keyword rules first,
    then pool rw_fid_hint when it matches a present RW token, then RW-token map
    (preferring a token in the shard modality), then default."""
    t = evidence_low or ""
    # --- strong cross-modality specifics (also correct the modality) ---
    if _has(t, r"\bgrim\b", r"\bgrimmer\b", r"impossible (mean|standard deviation)"):
        return "stats_inconsistency", 71, "kw:impossible_mean_grim"
    if _has(t, r"\bsprite\b"):
        return "stats_inconsistency", 73, "kw:sprite"
    if _has(t, r"\bbenford\b"):
        return "table_source_data", 54, "kw:benford"
    if _has(t, r"tortured phrase"):
        return "text_papermill", 82, "kw:tortured_phrase"
    # concrete image artefact named in a citation-cell notice outranks a generic
    # ethics/authorship mention elsewhere in the same notice (single-locus schema:
    # the locatable artefact is the primary locus; external reasons stay unverifiable)
    if modality == "citation_metadata":
        if _has(t, r"flip(ped)?\b.{0,50}(horizontally|vertically|image|figure|band)",
                r"(bands?|images?).{0,50}(identical but flipped|flipped horizontally|flipped vertically)"):
            return "image_reuse", 11, "kw:flip_reuse_over_citation_cell"
        if _has(t, r"image duplication concerns", r"duplicated images?\b.{0,40}(fig|figure)"):
            return "image_reuse", 1, "kw:image_duplication_over_citation_cell"
    if _has(t, r"p\s*[- ]?hacking", r"optional stopping"):
        return "stats_inconsistency", 67, "kw:p_hacking"
    if _has(t, r"loading control", r"β-actin", r"beta-actin", r"β actin"):
        if _has(t, r"reus|duplicat|same|overlap|shared"):
            return "image_reuse", 5, "kw:loading_control_reuse"
    # --- modality-scoped specifics ---
    if modality == "image_reuse":
        if _has(t, r"rotat(ed|ion)?\b.{0,30}(reuse|duplicat|similar|overlap)", r"180[-\s]degree"):
            return modality, 12, "kw:rotation_reuse"
        if _has(t, r"flip(ped)?\b", r"mirror(ed|ing)?\b"):
            return modality, 11, "kw:flip_reuse"
        if _has(t, r"supplementary.{0,60}(main|primary).{0,40}(duplicat|same|overlap|identical)",
                r"(main|primary).{0,60}supplementary.{0,40}(duplicat|same|overlap)"):
            return modality, 7, "kw:si_vs_main_dup"
        if _has(t, r"different magnification|different zoom|same field.{0,40}(different|zoom|magnif)"):
            return modality, 9, "kw:magnification_same_field"
        if _has(t, r"grayscale|grey[- ]scale|color channel|colour channel|pseudo[- ]?colou?r"):
            return modality, 10, "kw:colour_conversion_reuse"
        if _has(t, r"previously published|different authors|earlier (paper|publication|article).{0,60}(different|by other)"):
            return modality, 4, "kw:cross_paper_reuse"
        if _has(t, r"panels?.{0,60}(represent|representing|label).{0,40}different",
                r"same (image|figure).{0,40}different (conditions|samples|treatments)"):
            return modality, 2, "kw:same_image_multiple_panels"
        if _has(t, r"partial overlap|overlapping region|overlap.{0,30}(fig|figure)"):
            return modality, 3, "kw:cross_figure_partial_overlap"
        if _has(t, r"duplicat|identical image|same image|image reuse|reused"):
            return modality, 1, "kw:generic_image_duplication"
    elif modality == "image_tamper":
        if _has(t, r"splic", r"vertical seam", r"gel seam"):
            return modality, 23, "kw:splicing"
        if _has(t, r"copy[- ]move|copy and paste|cloned (band|lane|strip)", r"clone[- ]stamp"):
            return modality, 21, "kw:copy_move"
        if _has(t, r"eras(ed|ing|ure).{0,30}(band|lane|background)|removed (band|lane)"):
            return modality, 22, "kw:band_erasure"
        if _has(t, r"background.{0,40}(eras|clean|removed|blanked)"):
            return modality, 25, "kw:background_erasure"
        if _has(t, r"sharpen|blurred.{0,30}(band|region|area)"):
            return modality, 26, "kw:local_sharpen_blur"
        if _has(t, r"non-uniform|uneven (image )?enhancement|inconsistent enhancement"):
            return modality, 30, "kw:nonuniform_enhancement"
        if _has(t, r"added (a )?(false |fake )?(band|strip)", r"fake band"):
            return modality, 28, "kw:added_band"
        if _has(t, r"duplicate cells|cloned cells|same cell.{0,30}(multiple|repeated)"):
            return modality, 31, "kw:cell_cloning"
        if _has(t, r"\bcolon(y|ies)\b.{0,40}(duplicat|identical|repeated)"):
            return modality, 32, "kw:colony_duplication"
        if _has(t, r"facs|flow cytometry"):
            return modality, 33, "kw:facs_manipulation"
        if _has(t, r"\bAI[- ]generated (image|figure|microscop|blot)|generated by (artificial intelligence|ai)\b"):
            return modality, 39, "kw:ai_generated_image"
        if _has(t, r"enhanc"):
            return modality, 27, "kw:local_beautification"
    elif modality == "table_source_data":
        if _has(t, r"identical (values|numbers|data).{0,40}(column|group|table)",
                r"exact(ly)? the same values"):
            return modality, 41, "kw:column_copy"
        if _has(t, r"fixed (offset|difference)|constant difference|same difference.{0,40}(every|all|each)"):
            return modality, 42, "kw:fixed_offset"
        if _has(t, r"decimal.{0,40}(identical|same|tails)|trailing digits.{0,40}(identical|same)"):
            return modality, 46, "kw:decimal_tail_reuse"
        if _has(t, r"repeated (sequence|block|values).{0,40}(table|data)|sequence.{0,30}reused"):
            return modality, 48, "kw:sequence_reuse"
        if _has(t, r"duplicate row|repeated row"):
            return modality, 50, "kw:duplicate_row"
        if _has(t, r"near[- ]identical rows|almost identical rows"):
            return modality, 51, "kw:near_duplicate_row"
        if _has(t, r"standard deviation.{0,40}(identical|same|constant)|identical.{0,20}(sd|sem)"):
            return modality, 56, "kw:constant_sd"
        if _has(t, r"standard deviation (of|is|=)\s*0|sd\s*=\s*0"):
            return modality, 57, "kw:zero_sd"
        if _has(t, r"error bars?.{0,50}(impossible|inconsistent|too (large|small)|incorrect)"):
            return modality, 58, "kw:error_bars"
        if _has(t, r"(figures?|graphs?).{0,80}(do not match|inconsistent with|differ from).{0,40}(source|raw|underlying) data",
                r"source data.{0,60}(do not match|inconsistent|differ)"):
            return modality, 59, "kw:figure_source_data_mismatch"
        if _has(t, r"zero[- ]fill|filled (missing|gaps?) with zero|zeros in place of missing"):
            return modality, 61, "kw:zero_fill_missing"
        if _has(t, r"same pattern.{0,50}(across|in) (multiple|several|figures|tables)|shared fingerprint"):
            return modality, 62, "kw:cross_figure_source_fingerprint"
    elif modality == "stats_inconsistency":
        if _has(t, r"degrees of freedom|incorrect (df|degrees)|wrong (df|degrees of freedom)",
                r"\bt\b.{0,20}statistic.{0,40}(inconsistent|incorrect|does not match)"):
            return modality, 74, "kw:df_statistic_mismatch"
        if _has(t, r"percent(age)?s?.{0,50}(incompatible|inconsistent|impossible).{0,40}(\bn\b|count|denominator)"):
            return modality, 75, "kw:percent_count_mismatch"
        if _has(t, r"selective (reporting|outcome)|outcome switching|cherry[- ]pick"):
            return modality, 69, "kw:selective_reporting"
        if _has(t, r"outlier.{0,50}(removed|excluded|deleted).{0,40}(without|not (declared|reported|disclosed))"):
            return modality, 70, "kw:undeclared_outlier_removal"
        if _has(t, r"implausibly large effect|effect size.{0,30}(too large|implausible)"):
            return modality, 78, "kw:implausible_effect_size"
        if _has(t, r"correlation matrix.{0,40}(negative|not positive|invalid)"):
            return modality, 79, "kw:correlation_matrix"
        if _has(t, r"questionnaire|scale scores?.{0,40}fabricat"):
            return modality, 80, "kw:fabricated_scales"
    elif modality == "text_papermill":
        if _has(t, r"citation cartel|forced citation|coercive citation"):
            return modality, 84, "kw:citation_cartel"
        if _has(t, r"duplicate publication|redundant publication|published (the same|twice|elsewhere).{0,40}(same|already)"):
            return modality, 90, "kw:duplicate_publication"
        if _has(t, r"translat(ed|ion).{0,40}plagiar|plagiar.{0,40}translat"):
            return modality, 91, "kw:translation_plagiarism"
        if _has(t, r"ai[- ]generated|chatgpt|large language model.{0,30}(wrote|generated|authored)"):
            return modality, 92, "kw:ai_generated_text"
        if _has(t, r"template.{0,30}(abstract|manuscript|paper)|paper mill template"):
            return modality, 83, "kw:template_papermill"
        if _has(t, r"plagiari"):
            return modality, 81, "kw:text_plagiarism"
    elif modality == "citation_metadata":
        if _has(t, r"cites? (a |the )?retracted|引用.*撤稿|retracted (work|article|paper).{0,40}cit"):
            return modality, 85, "kw:cited_retracted"
        if _has(t, r"non[- ]existent references?|references?.{0,40}(do not exist|not exist|fabricated|fake|unable to verify)",
                r"fake references?"):
            return modality, 86, "kw:fake_references"
        if _has(t, r"peer review.{0,50}(manipulat|compromis|fake|subvert|fabricat)",
                r"fake reviewer"):
            return modality, 89, "kw:peer_review_manipulation"
        if _has(t, r"ethics approval|ethical approval|irb approval|consent.{0,30}(missing|none|no )",
                r"no ethics|without (ethics|irb) approval"):
            return modality, 93, "kw:ethics_approval"
        if _has(t, r"ghost author|authorship (sold|for sale|incorrect)|false authorship|authors?hip.{0,30}issues?"):
            return modality, 88, "kw:authorship_problem"
    # --- RW token fallback: prefer token in the shard modality, else first mapped token ---
    mapped: list[tuple[str, int, str]] = []
    for tok in tokens:
        hit = TOKEN_MAP.get(tok.strip().lower())
        if hit:
            mapped.append((hit[0], hit[1], tok))
    # pool rw_fid_hint wins among token fids (95/100 val hints match a token fid):
    # it disambiguates which present token the shard builder considered primary.
    if fid_hint is not None:
        for mod, fid, tok in mapped:
            if fid == fid_hint and mod == modality:
                return modality, fid, f"rw_fid_hint:{tok}"
    for mod, fid, tok in mapped:
        if mod == modality:
            return modality, fid, f"rw_token:{tok}"
    if mapped:
        # token evidence contradicts shard modality: keep shard modality for the
        # paper's quota cell but use the token's representative fid only when it
        # belongs to the same broad family; otherwise modality default.
        return modality, MODALITY_DEFAULT_FID.get(modality, 74), "rw_token_modality_mismatch_default"
    return modality, MODALITY_DEFAULT_FID.get(modality, 74), "modality_default"


def best_sentence(text: str, targets: list[str]) -> str:
    t = clean_text(text or "")
    if not t:
        return ""
    # protect abbreviations whose '.' would otherwise fragment sentences at "Fig. 1 ..."
    t = re.sub(r"\b(Figs?|Prof|Dr|Vol|No|vs|al|et al)\.", r"\1", t)
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9])", t)
    target_nums = [re.search(r"([0-9]+[A-Za-z]?)\s*$", x).group(1) if re.search(r"([0-9]+[A-Za-z]?)\s*$", x) else "" for x in targets]
    _BOILER = ("skip to main content", "html{", "line-height", "springer nature link",
               "log in", "advertisement", "find a journal", "publish with us",
               "track your research", "saved research", "cart home", "menu")
    best, best_score = "", -1
    for s in parts:
        if len(s) < 25:
            continue
        sc = 0
        if any(b in s.lower() for b in _BOILER):
            sc -= 5
        if RETRACT_ACTION_RE.search(s):
            sc += 3
        if CONCERN_RE.search(s):
            sc += 2
        for n in target_nums:
            if n and re.search(rf"(?i)\bfig(?:ure)?\.?\s*{re.escape(n)}\b|\btable\s*{re.escape(n)}\b", s):
                sc += 3
        if 80 <= len(s) <= 420:
            sc += 1
        if sc > best_score:
            best, best_score = s, sc
    if best_score <= 0:
        # fallback: window around first concern keyword
        m = CONCERN_RE.search(t) or RETRACT_ACTION_RE.search(t)
        if m:
            best = t[max(0, m.start() - 80): m.start() + 240]
        else:
            best = t[:320]
    return best.strip()[:340]
