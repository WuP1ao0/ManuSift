"""Shared helpers for M2 gold.v2 loci extraction (bench_500, 500 positives).

Read-only inputs live in benchmarks/bench_500/shards/* and
benchmarks/pilot_50/workstreams/gold_audit/audited_gold_20.json.
All writes stay inside benchmarks/bench_500/workstreams/gold_v2/.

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

BENCH = Path(__file__).resolve().parents[3]          # D:\ManuSift\benchmarks\bench_500
ROOT = BENCH.parents[1]                              # D:\ManuSift
SHARDS = BENCH / "shards"
SCRIPTS_BENCH = BENCH / "scripts"
OUT_DIR = BENCH / "workstreams" / "gold_v2"
CACHE_DIR = OUT_DIR / "cache"
PILOT_AUDITED = ROOT / "benchmarks" / "pilot_50" / "workstreams" / "gold_audit" / "audited_gold_20.json"
if str(SCRIPTS_BENCH) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_BENCH))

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


def normalize_notice(raw: dict, shard_name: str) -> dict:
    """Unify the 4 shard notice schemas (list s1/s5; dict.notices s2/s3/s4/s6)."""
    n = raw or {}
    rw = n.get("rw") if isinstance(n.get("rw"), dict) else {}
    doi = (n.get("doi") or "").strip().lower()
    notice_doi = (n.get("notice_doi") or "").strip().lower() or None
    self_notice = bool(notice_doi and doi and notice_doi == doi) or bool(n.get("notice_doi_same_as_article"))

    notice_text = n.get("notice_text") if isinstance(n.get("notice_text"), str) else ""
    text_source = n.get("notice_text_source") or n.get("notice_source") or ""
    if isinstance(text_source, list):
        text_source = ";".join(str(x) for x in text_source)

    # s3 nested crossref/europepmc abstracts are evidence only when they belong
    # to a distinct notice DOI (self-DOI abstracts are the article abstract).
    extra_texts: list[tuple[str, str]] = []
    cr = n.get("crossref") if isinstance(n.get("crossref"), dict) else {}
    if cr.get("abstract") and not self_notice:
        extra_texts.append(("crossref_abstract_s3", clean_text(cr["abstract"])))
    for hit in _as_list(n.get("europepmc_hits")):
        if isinstance(hit, dict) and hit.get("abstractText") and not self_notice:
            extra_texts.append(("europepmc_abstract_s3", clean_text(hit["abstractText"])))
    ns = n.get("notice_sources") if isinstance(n.get("notice_sources"), dict) else {}
    crc = ns.get("crossref_notice") if isinstance(ns.get("crossref_notice"), dict) else {}
    if crc.get("abstract") and not self_notice:
        extra_texts.append(("crossref_abstract_s4cache", clean_text(crc["abstract"])))

    rw_reason = n.get("rw_reason_all") or rw.get("reason_all") or rw.get("reason") or ""
    rw_primary = n.get("rw_primary_token") or rw.get("primary_token") or ""
    if rw_primary and rw_primary not in str(rw_reason):
        rw_reason = (str(rw_primary) + ("; " + str(rw_reason) if rw_reason else "")).strip()
    rw_notes = n.get("rw_notes") or rw.get("notes") or ""

    pubpeer: list[str] = []
    pubpeer += _urls_from(n.get("pubpeer_urls"))
    if isinstance(n.get("pubpeer_url"), str):
        pubpeer.append(n["pubpeer_url"])
    if isinstance(rw.get("pubpeer_url"), str) and rw["pubpeer_url"]:
        pubpeer.append(rw["pubpeer_url"])
    for u in _urls_from(rw.get("urls")) + _urls_from(n.get("rw_urls")):
        if "pubpeer.com" in u:
            pubpeer.append(u)
    for u in _urls_from(n.get("evidence_links")) + _urls_from(n.get("evidence_urls")):
        if "pubpeer.com" in u:
            pubpeer.append(u)
    seen: set[str] = set()
    pubpeer = [u for u in pubpeer if u and not (u in seen or seen.add(u))]

    rw_urls = _urls_from(rw.get("urls")) + _urls_from(n.get("rw_urls"))
    evidence_links = _urls_from(n.get("evidence_links")) + _urls_from(n.get("evidence_urls"))

    notice_url = n.get("notice_url") or (f"https://doi.org/{notice_doi}" if notice_doi else "")
    return {
        "doi": doi,
        "shard": shard_name,
        "notice_doi": notice_doi,
        "notice_doi_same_as_article": self_notice,
        "notice_title": n.get("notice_title") or cr.get("title") or "",
        "notice_url": notice_url or "",
        "notice_pmcid": n.get("notice_pmcid") or n.get("epmc_notice_pmcid") or "",
        "notice_text_init": notice_text or "",
        "notice_text_init_len": len(notice_text or ""),
        "notice_text_source_init": str(text_source)[:120],
        "extra_texts_init": extra_texts,
        "figure_mentions_field": canonical_field_mentions(n.get("figure_mentions")),
        "pubpeer_urls": pubpeer,
        "rw_reason_all": str(rw_reason or ""),
        "rw_primary_token": str(rw_primary or ""),
        "rw_notes": str(rw_notes or ""),
        "rw_urls": rw_urls,
        "evidence_links": evidence_links,
        "errors_init": _as_list(n.get("errors")),
    }


def load_all() -> tuple[dict[str, dict], dict[str, dict]]:
    """Return (positives_by_doi, unified_notices_by_doi) for all 500."""
    positives: dict[str, dict] = {}
    notices: dict[str, dict] = {}
    for shard in sorted(SHARDS.iterdir()):
        if not shard.is_dir():
            continue
        pos_doc = json.loads((shard / "shard_positives.json").read_text(encoding="utf-8"))
        for p in pos_doc.get("positives") or []:
            positives[p["doi"].lower()] = p
        nd_doc = json.loads((shard / "shard_notices.json").read_text(encoding="utf-8"))
        raw_list = nd_doc if isinstance(nd_doc, list) else (nd_doc.get("notices") or [])
        for raw in raw_list:
            if isinstance(raw, dict) and raw.get("doi"):
                u = normalize_notice(raw, shard.name)
                notices[u["doi"]] = u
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


def choose_fraud_method(modality: str, evidence_low: str, tokens: list[str]) -> tuple[str, int, str]:
    """Return (modality, fraud_method_id, rule_name). Specific keyword rules first,
    then RW-token map (preferring a token in the shard modality), then default."""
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
