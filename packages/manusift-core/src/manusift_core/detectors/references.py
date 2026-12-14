"""Reference-list forensics detectors (P1.2-P1.3).

Inspects the bibliography / references section for:
  1. ``ref_format_anomaly``:
     - Mixing 3+ distinct citation styles (Vancouver, APA, IEEE, Chicago).
     - Malformed or placeholder DOI syntax (e.g. ``10.12/bad``, ``10.xxxx/foo``).
     - Impossible publication years (``> current_year + 1`` or ``< 1800``).
     - Impossible / reversed full-number page ranges (e.g. ``500-100``).
     - Extreme self-citation ratio (``>= 45%`` of references sharing a byline
       author surname when ``>= 10`` references are present).
  2. ``ref_duplicate``:
     - Same DOI / PMID / arXiv ID with conflicting metadata (year, surname, title).
     - Exact or near-exact duplicate references (by shared ID or normalized text).
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime
from typing import Any

from ..contracts import Finding, ParsedDoc
from .base import DetectorResult


# Standard valid DOI matcher (4-9 digit registrant prefix >= 1000).
_DOI_RE = re.compile(r"\b10\.\d{4,9}/[^\s,;)\]]+")
# Broader candidate matcher used to catch malformed/placeholder DOIs.
_DOI_CANDIDATE_RE = re.compile(
    r"(?:(?:doi\s*[:=]\s*|https?://(?:dx\.)?doi\.org/)(?P<labeled>[^\s,;)\]]+))"
    r"|(?:\b(?P<bare>10\.[A-Za-z0-9]{1,12}/[^\s,;)\]]*))",
    re.IGNORECASE,
)
_VALID_DOI_RE = re.compile(r"^10\.(\d{4,9})/(\S+)$")
_PLACEHOLDER_DOI_SUFFIX_RE = re.compile(
    r"^(?:x{2,}|0{3,}|placeholder|todo|tbd|example|test|none|n/a|xxx.*)$",
    re.IGNORECASE,
)

_PMID_RE = re.compile(r"\bPMID:\s*(\d+)\b", re.IGNORECASE)
_ARXIV_RE = re.compile(r"\barXiv:(\d{4}\.\d{4,5})\b", re.IGNORECASE)
_YEAR_RE = re.compile(r"\b((?:1[89]|20)\d{2})\b")
_ANY_4DIGIT_YEAR_RE = re.compile(r"\b([12]\d{3})\b")
_PAREN_YEAR_RE = re.compile(r"\(\s*((?:1[0-9]|20|21)\d{2})[a-z]?\s*\)")
_TITLE_QUOTED = re.compile(r'["“]([^"”]{12,220})["”]')

_REF_HEADING_RE = re.compile(
    r"^\s*(?:(?:\d+(?:\.\d+)*|[IVX]+)[.)]?\s+)?"
    r"(?:references|bibliography|works\s+cited|literature\s+cited|"
    r"reference\s+list|cited\s+literature)\s*:?\s*$",
    re.IGNORECASE | re.MULTILINE,
)

_POST_REF_HEADING_RE = re.compile(
    r"^\s*(?:(?:\d+(?:\.\d+)*|[IVX]+)[.)]?\s+)?"
    r"(?:appendix(?:\s+[A-Z0-9]+)?|supplementary\s+(?:material|information|data|files?)|"
    r"supporting\s+information|extended\s+data)\s*:?\s*$",
    re.IGNORECASE,
)

_NUMBERED_REF_START_RE = re.compile(r"^(?:\[\d+\]|\d+[.)])\s+\S")
_UNNUMBERED_REF_START_RE = re.compile(
    r"^[A-Z][A-Za-z\u00C0-\u024F'\-]+,\s+[A-Z]"
)

_PAGE_RANGE_RE = re.compile(
    r"(?:(?P<prefix>pp?\.?\s*|:\s*|,\s*))(?P<start>\d{1,5})\s*[-–—]\s*(?P<end>\d{1,5})(?!\s*[-–—]\s*\d)\b"
)

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)

_NON_SURNAME_WORDS = frozenset(
    {
        "abstract",
        "acknowledgments",
        "acknowledgements",
        "affiliation",
        "affiliations",
        "analysis",
        "april",
        "article",
        "august",
        "author",
        "authors",
        "background",
        "center",
        "centre",
        "china",
        "clinical",
        "college",
        "conclusion",
        "conclusions",
        "conflict",
        "correspondence",
        "corresponding",
        "data",
        "december",
        "department",
        "discussion",
        "division",
        "editor",
        "email",
        "engineering",
        "faculty",
        "february",
        "figure",
        "funding",
        "hospital",
        "institute",
        "introduction",
        "january",
        "journal",
        "july",
        "june",
        "keywords",
        "laboratory",
        "march",
        "materials",
        "may",
        "medical",
        "medicine",
        "methods",
        "national",
        "nature",
        "november",
        "october",
        "original",
        "paper",
        "published",
        "received",
        "references",
        "research",
        "results",
        "review",
        "revised",
        "school",
        "science",
        "section",
        "september",
        "states",
        "study",
        "summary",
        "table",
        "united",
        "university",
    }
)


def _normalize_doi(raw: str) -> str:
    doi = raw.strip()
    low = doi.lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "https://dx.doi.org/", "http://dx.doi.org/", "doi:"):
        if low.startswith(prefix):
            doi = doi[len(prefix) :]
            break
    return doi.rstrip(".,;:)]}").lower()


def _slice_references_section(text: str) -> tuple[str, bool]:
    """Return ``(section_text, found_heading)`` for the bibliography section.

    Uses the last standalone References/Bibliography heading so a Table of
    Contents entry near the start of the PDF does not prematurely match.
    """
    if not text:
        return "", False
    matches = list(_REF_HEADING_RE.finditer(text))
    if not matches:
        return text, False
    start = matches[-1].end()
    tail = text[start:]
    lines = tail.splitlines()
    kept: list[str] = []
    for line in lines:
        if len(kept) >= 3 and _POST_REF_HEADING_RE.match(line.strip()):
            break
        kept.append(line)
    return "\n".join(kept), True


def _extract_own_dois(doc: ParsedDoc) -> set[str]:
    """Identify the paper's own DOI(s) from metadata and page-1 front matter."""
    own: set[str] = set()
    meta = doc.metadata or {}
    for val in meta.values():
        if isinstance(val, str):
            for m in _DOI_RE.finditer(val):
                own.add(_normalize_doi(m.group(0)))

    page0_blocks = [b for b in doc.text_blocks if getattr(b, "page", 0) == 0]
    for b in page0_blocks:
        txt = getattr(b, "text", "") or ""
        # Stop scanning a single-page doc once we reach a References heading.
        ref_hdr = _REF_HEADING_RE.search(txt)
        head_txt = txt[: ref_hdr.start()] if ref_hdr else txt
        for line in head_txt.splitlines():
            s = line.strip()
            if _NUMBERED_REF_START_RE.match(s):
                continue
            for m in _DOI_RE.finditer(s):
                own.add(_normalize_doi(m.group(0)))

    # Also catch running-header/footer DOIs repeated across multiple pages.
    doi_pages: dict[str, set[int]] = {}
    for b in doc.text_blocks:
        txt = getattr(b, "text", "") or ""
        page = getattr(b, "page", 0)
        bbox = getattr(b, "bbox", (0.0, 0.0, 0.0, 0.0))
        is_edge = len(bbox) >= 4 and (bbox[1] < 90 or bbox[1] > 740)
        if not is_edge:
            continue
        for m in _DOI_RE.finditer(txt):
            doi = _normalize_doi(m.group(0))
            doi_pages.setdefault(doi, set()).add(page)
    for doi, pages in doi_pages.items():
        if len(pages) >= 2:
            own.add(doi)

    return own


def _extract_references(text: str, *, slice_section: bool = True) -> list[str]:
    """Pull reference entries out of the bibliography text.

    When a References/Bibliography heading is present and ``slice_section`` is
    True, scans only that section. Merges wrapped continuation lines that
    belong to a preceding numbered reference while keeping one-ref-per-line
    and one-ref-per-block lists cleanly separated.
    """
    section, found_heading = _slice_references_section(text) if slice_section else (text, False)
    refs: list[str] = []
    in_numbered = False

    for raw_line in section.splitlines():
        line = raw_line.strip()
        if not line:
            in_numbered = False
            continue
        if _NUMBERED_REF_START_RE.match(line):
            refs.append(line)
            in_numbered = True
            continue
        if _UNNUMBERED_REF_START_RE.match(line) and (
            _YEAR_RE.search(line)
            or _PAREN_YEAR_RE.search(line)
            or _DOI_RE.search(line)
            or _DOI_CANDIDATE_RE.search(line)
            or len(line) > 35
        ):
            refs.append(line)
            in_numbered = False
            continue
        if in_numbered and refs and not _REF_HEADING_RE.match(line):
            # Continuation line of the previous numbered reference.
            refs[-1] = refs[-1] + " " + line
            continue
        if _DOI_RE.search(line) or _DOI_CANDIDATE_RE.search(line):
            refs.append(line)
            in_numbered = False
            continue
        if found_heading and (_ANY_4DIGIT_YEAR_RE.search(line) and len(line) > 25):
            refs.append(line)
            in_numbered = False
            continue
        if not found_heading and _YEAR_RE.search(line) and len(line) > 30:
            refs.append(line)
            in_numbered = False
            continue

    return refs


def _classify_style(ref: str) -> str:
    """Return a short label for the reference style:

      * ``vancouver`` -- "1. Author AB, Author CD. Title. Journal. 2020;1:1-10."
      * ``apa``       -- "Author, A. (2020). Title. Journal, 1, 1-10."
      * ``ieee``      -- "[1] A. B. Author, \"Title,\" Journal, vol. 1, 2020."
      * ``chicago``   -- "Author, A. B. \"Title.\" Journal 1 (2020): 1-10."
      * ``unknown``   -- could not classify.
    """
    has_quoted_title = bool(_TITLE_QUOTED.search(ref))
    has_paren_year = bool(_PAREN_YEAR_RE.search(ref))
    has_year = bool(_YEAR_RE.search(ref)) or has_paren_year
    has_semicolon = ";" in ref
    has_ieee_marker = bool(
        re.search(r"\b(?:vol\.|no\.|pp\.|in\s+proc\.)", ref, re.IGNORECASE)
    )
    starts_bracket_num = bool(re.match(r"^\[\d+\]\s+", ref.strip()))

    if has_quoted_title:
        if has_ieee_marker or starts_bracket_num:
            return "ieee"
        if has_paren_year and not has_semicolon:
            return "chicago"
        return "ieee"

    if has_paren_year:
        # APA / Harvard style: "(2020)" without quoted title (distinguished
        # from Vancouver "2020;12(3):1-10" where the parens hold an issue no.).
        if not re.search(r"\b(?:19|20)\d{2}\s*;", ref):
            return "apa"

    if has_year and re.search(r"\b(?:19|20)\d{2}\s*;", ref):
        return "vancouver"

    if has_year and has_semicolon:
        return "vancouver"

    if has_year and (has_ieee_marker or starts_bracket_num):
        return "ieee"

    if has_year and re.match(r"^[A-Z][A-Za-z\u00C0-\u024F'\-]+,\s+[A-Z]\.", ref.strip()):
        return "apa"

    return "unknown"


def _find_malformed_dois(refs: list[str]) -> list[dict[str, str]]:
    """Detect malformed or placeholder DOI strings in references."""
    bad: list[dict[str, str]] = []
    seen: set[str] = set()
    for ref in refs:
        for m in _DOI_CANDIDATE_RE.finditer(ref):
            raw_tok = (m.group("labeled") or m.group("bare") or "").strip()
            cleaned = _normalize_doi(raw_tok)
            if not cleaned or cleaned in seen:
                continue
            # Ignore non-DOI URLs/tokens unless labeled or starting with 10.
            if not cleaned.startswith("10."):
                if m.group("labeled"):
                    seen.add(cleaned)
                    bad.append({"doi": cleaned, "reason": "missing_10_prefix", "ref": ref[:160]})
                continue
            vm = _VALID_DOI_RE.match(cleaned)
            if not vm:
                seen.add(cleaned)
                bad.append({"doi": cleaned, "reason": "invalid_prefix_or_syntax", "ref": ref[:160]})
                continue
            prefix_str, suffix = vm.group(1), vm.group(2)
            if int(prefix_str) < 1000:
                seen.add(cleaned)
                bad.append({"doi": cleaned, "reason": "prefix_below_1000", "ref": ref[:160]})
                continue
            if _PLACEHOLDER_DOI_SUFFIX_RE.match(suffix) or "xxxx" in cleaned.lower():
                seen.add(cleaned)
                bad.append({"doi": cleaned, "reason": "placeholder_doi", "ref": ref[:160]})
                continue
    return bad


def _find_impossible_years(refs: list[str]) -> list[dict[str, Any]]:
    """Detect publication years > current_year + 1 or < 1800 in references."""
    max_valid_year = datetime.now().year + 1
    bad: list[dict[str, Any]] = []
    for ref in refs:
        # Strip DOIs, URLs, PMIDs, arXiv IDs, and page ranges so numbers
        # inside identifiers/pages aren't misread as years.
        scrubbed = _URL_RE.sub(" ", ref)
        scrubbed = _DOI_RE.sub(" ", scrubbed)
        scrubbed = _PMID_RE.sub(" ", scrubbed)
        scrubbed = _ARXIV_RE.sub(" ", scrubbed)
        scrubbed = re.sub(r"\b(?:ISBN|ISSN|Grant|No\.|Vol\.|pp?\.?)\s*[0-9\-X]+", " ", scrubbed, flags=re.IGNORECASE)
        scrubbed = re.sub(r"\b\d{1,5}\s*[-–—]\s*\d{1,5}\b", " ", scrubbed)

        found_year: int | None = None
        # Priority 1: year in parentheses "(2099)" or "(1700)"
        for m in _PAREN_YEAR_RE.finditer(scrubbed):
            yr = int(m.group(1))
            if yr > max_valid_year or yr < 1800:
                found_year = yr
                break
        # Priority 2: year in typical punctuation slots (", 2099." / "2099;" / ". 2099.")
        if found_year is None:
            for m in re.finditer(r"(?:^|[.,;\s])([12]\d{3})(?=[;,.)\s]|$)", scrubbed):
                yr = int(m.group(1))
                if yr > max_valid_year or (1000 <= yr < 1800):
                    # Guard against trailing page numbers after a colon (e.g. ": 1500").
                    prefix_ctx = scrubbed[max(0, m.start() - 3) : m.start() + 1]
                    if ":" in prefix_ctx:
                        continue
                    found_year = yr
                    break
        if found_year is not None:
            bad.append(
                {
                    "year": found_year,
                    "reason": "future_year" if found_year > max_valid_year else "pre_1800_year",
                    "ref": ref[:160],
                }
            )
    return bad


def _find_impossible_page_ranges(refs: list[str]) -> list[dict[str, Any]]:
    """Detect reversed full-number page ranges (e.g. ``500-100``)."""
    bad: list[dict[str, Any]] = []
    for ref in refs:
        scrubbed = _URL_RE.sub(" ", ref)
        scrubbed = _DOI_RE.sub(" ", scrubbed)
        scrubbed = re.sub(r"\b(?:ISBN|ISSN)\s*[0-9\-X]+", " ", scrubbed, flags=re.IGNORECASE)
        # Remove ISO dates like 2020-05-01
        scrubbed = re.sub(r"\b\d{4}-\d{2}(?:-\d{2})?\b", " ", scrubbed)
        for m in _PAGE_RANGE_RE.finditer(scrubbed):
            start_s = m.group("start")
            end_s = m.group("end")
            start = int(start_s)
            end = int(end_s)
            if start == 0 or end == 0:
                continue
            # Only flag full numbers (len(end_s) >= len(start_s)) with end < start,
            # so legitimate abbreviated ranges like "123-45" (= 123-145) are never flagged.
            if len(end_s) >= len(start_s) and end < start:
                # Avoid false positives on year spans unless preceded by ":" or "p."/"pp."
                prefix = (m.group("prefix") or "").strip().lower()
                if 1900 <= start <= 2099 and 1900 <= end <= 2099 and prefix == ",":
                    continue
                bad.append(
                    {
                        "page_range": f"{start_s}-{end_s}",
                        "start": start,
                        "end": end,
                        "ref": ref[:160],
                    }
                )
                break
    return bad


def _extract_byline_surnames(doc: ParsedDoc) -> set[str]:
    """Extract plausible author surnames from metadata and page-1 byline."""
    surnames: set[str] = set()

    def _add_name(full_name: str) -> None:
        cleaned = re.sub(r"[\d*†‡§¶()\[\]]+", " ", full_name).strip()
        if not cleaned:
            return
        if "," in cleaned:
            # "Smith, John"
            cand = cleaned.split(",", 1)[0].strip()
        else:
            toks = [t.strip(".,;:") for t in cleaned.split() if t.strip(".,;:")]
            if len(toks) < 2:
                return
            cand = toks[-1]
        cand_low = cand.lower()
        if (
            len(cand) >= 3
            and re.fullmatch(r"[A-Za-z\u00C0-\u024F'\-]+", cand)
            and cand_low not in _NON_SURNAME_WORDS
        ):
            surnames.add(cand_low)

    meta_author = str((doc.metadata or {}).get("author") or (doc.metadata or {}).get("Author") or "")
    if meta_author.strip():
        for part in re.split(r"[;]|(?:\band\b)|,", meta_author):
            _add_name(part)

    page0_text = "\n".join(
        getattr(b, "text", "") for b in doc.text_blocks if getattr(b, "page", 0) == 0
    )
    if not page0_text:
        return surnames
    # Restrict to the front matter before Abstract / Introduction / References.
    cut = re.search(
        r"\b(?:abstract|introduction|background|summary|references)\b",
        page0_text,
        re.IGNORECASE,
    )
    front = page0_text[: cut.start()] if cut else page0_text[:1500]
    for line in front.splitlines():
        s = line.strip()
        if not s or len(s) > 250:
            continue
        if re.search(
            r"\b(?:university|department|institute|hospital|college|school|doi:|http|@)\b",
            s,
            re.IGNORECASE,
        ):
            continue
        # Comma-separated author lists: "Alice Smith1, Bob Jones2, Carol Lee"
        parts = re.split(r",\s*|\s+and\s+|;\s*", s)
        person_like = [
            p.strip()
            for p in parts
            if re.match(
                r"^[A-Z][A-Za-z\u00C0-\u024F'\-.]+(?:\s+[A-Z][A-Za-z\u00C0-\u024F'\-.]+){1,3}"
                r"(?:\s*[\d*†‡,]+)?$",
                p.strip(),
            )
        ]
        if person_like:
            for p in person_like:
                _add_name(p)

    return surnames


class ReferenceFormatAnomalyDetector:
    """Check the reference list for mixed styles, malformed DOIs,
    impossible years/page ranges, and extreme self-citation ratios."""

    name = "ref_format_anomaly"

    STYLE_THRESHOLD = 3
    SELF_CITATION_MIN_REFS = 10
    SELF_CITATION_RATIO_THRESHOLD = 0.45

    def run(self, doc: ParsedDoc) -> DetectorResult:
        text = "\n".join(
            getattr(b, "text", "") for b in doc.text_blocks
        )
        if not text:
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )
        refs = _extract_references(text, slice_section=True)
        if not refs:
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )

        findings: list[Finding] = []

        # 1. Mixed citation styles
        if len(refs) >= self.STYLE_THRESHOLD:
            styles = Counter(_classify_style(r) for r in refs)
            distinct = {s for s, count in styles.items() if count > 0}
            real = distinct - {"unknown"}
            if len(real) >= self.STYLE_THRESHOLD:
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="medium",
                        title=(
                            f"Reference list mixes {len(real)} "
                            f"distinct styles ({sorted(real)})"
                        ),
                        location="references",
                        evidence=json.dumps(
                            {
                                "check": "mixed_styles",
                                "distinct_styles": sorted(real),
                                "style_counts": dict(styles),
                                "reference_count": len(refs),
                            }
                        ),
                        raw={
                            "context_snippet": re.sub(r"\s+", " ", refs[0]).strip()[:240],
                            "matched_items": sorted(real)[:20],
                        },
                    )
                )

        # 2. Malformed / placeholder DOI syntax
        bad_dois = _find_malformed_dois(refs)
        if bad_dois:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium",
                    title=(
                        f"Reference list contains {len(bad_dois)} "
                        f"malformed or placeholder DOI(s)"
                    ),
                    location="references",
                    evidence=json.dumps(
                        {
                            "check": "malformed_doi",
                            "count": len(bad_dois),
                            "examples": bad_dois[:10],
                        }
                    ),
                    raw={
                        "context_snippet": str(bad_dois[0])[:240],
                        "matched_items": [str(x)[:160] for x in bad_dois[:20]],
                    },
                )
            )

        # 3. Impossible publication years (> current_year + 1 or < 1800)
        bad_years = _find_impossible_years(refs)
        if bad_years:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium",
                    title=(
                        f"Reference list contains {len(bad_years)} "
                        f"impossible publication year(s)"
                    ),
                    location="references",
                    evidence=json.dumps(
                        {
                            "check": "impossible_year",
                            "count": len(bad_years),
                            "examples": bad_years[:10],
                        }
                    ),
                    raw={
                        "context_snippet": str(bad_years[0])[:240],
                        "matched_items": [str(x)[:160] for x in bad_years[:20]],
                    },
                )
            )

        # 4. Impossible / reversed page ranges (end < start for full numbers)
        bad_pages = _find_impossible_page_ranges(refs)
        if bad_pages:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium",
                    title=(
                        f"Reference list contains {len(bad_pages)} "
                        f"reversed/impossible page range(s)"
                    ),
                    location="references",
                    evidence=json.dumps(
                        {
                            "check": "impossible_page_range",
                            "count": len(bad_pages),
                            "examples": bad_pages[:10],
                        }
                    ),
                    raw={
                        "context_snippet": str(bad_pages[0])[:240],
                        "matched_items": [str(x)[:160] for x in bad_pages[:20]],
                    },
                )
            )

        # 5. Extreme self-citation ratio (>= 45% when >= 10 refs)
        if len(refs) >= self.SELF_CITATION_MIN_REFS:
            surnames = _extract_byline_surnames(doc)
            if surnames:
                surname_pat = re.compile(
                    r"\b(?:" + "|".join(re.escape(s) for s in sorted(surnames)) + r")\b",
                    re.IGNORECASE,
                )
                matched_refs = 0
                matched_names: Counter[str] = Counter()
                first_matched_ref = ""
                for r in refs:
                    # Check the author segment (first 180 chars of the reference).
                    hits = surname_pat.findall(r[:180])
                    if hits:
                        matched_refs += 1
                        if not first_matched_ref:
                            first_matched_ref = r
                        for h in set(w.lower() for w in hits):
                            matched_names[h] += 1
                ratio = matched_refs / len(refs)
                if ratio >= self.SELF_CITATION_RATIO_THRESHOLD:
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity="medium",
                            title=(
                                f"Extreme self-citation ratio: "
                                f"{matched_refs}/{len(refs)} ({ratio:.0%}) "
                                f"references match byline surname(s)"
                            ),
                            location="references",
                            evidence=json.dumps(
                                {
                                    "check": "extreme_self_citation",
                                    "matched_references": matched_refs,
                                    "total_references": len(refs),
                                    "ratio": round(ratio, 3),
                                    "matched_surnames": dict(matched_names.most_common(10)),
                                }
                            ),
                            raw={
                                "context_snippet": re.sub(r"\s+", " ", first_matched_ref).strip()[:240],
                                "matched_items": [
                                    name for name, _cnt in matched_names.most_common(20)
                                ],
                            },
                        )
                    )

        return DetectorResult(
            detector=self.name,
            findings=findings,
            ok=True,
        )


def _normalize_ref_text(ref: str) -> str:
    """Strip leading reference number and normalize whitespace/punctuation."""
    s = re.sub(r"^(?:\[\d+\]|\d+[.)])\s*", "", ref.strip())
    s = re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()
    return s


class DuplicateReferenceDetector:
    """Emit findings for duplicate references:
      - Same DOI / PMID / arXiv ID with conflicting metadata (high/low).
      - Exact duplicate references (shared ID or normalized title/text) (medium).
    """

    name = "ref_duplicate"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        text = "\n".join(
            getattr(b, "text", "") for b in doc.text_blocks
        )
        if not text:
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )
        refs = _extract_references(text, slice_section=True)
        if len(refs) < 2:
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )

        own_dois = _extract_own_dois(doc)

        # Build a per-id index, excluding the paper's own DOI(s).
        id_to_ref: dict[str, list[tuple[int, str]]] = {}
        for idx, r in enumerate(refs):
            for m in _DOI_RE.finditer(r):
                doi = _normalize_doi(m.group(0))
                if not doi or doi in own_dois:
                    continue
                key = "doi:" + doi
                id_to_ref.setdefault(key, []).append((idx, r))
            for m in _PMID_RE.finditer(r):
                key = "pmid:" + m.group(1)
                id_to_ref.setdefault(key, []).append((idx, r))
            for m in _ARXIV_RE.finditer(r):
                key = "arxiv:" + m.group(1)
                id_to_ref.setdefault(key, []).append((idx, r))

        findings: list[Finding] = []
        flagged_pairs: set[tuple[int, int]] = set()

        for key, group in id_to_ref.items():
            if len(group) < 2:
                continue
            base_idx, base = group[0]
            emitted_conflict = False
            for other_idx, other in group[1:]:
                if other_idx == base_idx:
                    continue
                pair = (min(base_idx, other_idx), max(base_idx, other_idx))
                conflict = _references_conflict(base, other)
                if conflict:
                    flagged_pairs.add(pair)
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity=(
                                "low" if conflict == "title" else "high"
                            ),
                            title=(
                                f"Duplicate reference: "
                                f"{key} appears with "
                                f"conflicting metadata ({conflict})"
                            ),
                            location="references",
                            evidence=json.dumps(
                                {
                                    "id": key,
                                    "conflict": conflict,
                                    "ref_a": base[:200],
                                    "ref_b": other[:200],
                                }
                            ),
                            raw={
                                "context_snippet": re.sub(r"\s+", " ", base).strip()[:240],
                                "matched_items": [
                                    re.sub(r"\s+", " ", base).strip()[:160],
                                    re.sub(r"\s+", " ", other).strip()[:160],
                                ],
                            },
                        )
                    )
                    emitted_conflict = True
                    break
            if not emitted_conflict:
                # Exact duplicate reference sharing the same ID.
                other_idx, other = group[1]
                pair = (min(base_idx, other_idx), max(base_idx, other_idx))
                if pair not in flagged_pairs:
                    flagged_pairs.add(pair)
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity="medium",
                            title=(
                                f"Exact duplicate reference: "
                                f"{key} appears {len(group)} times"
                            ),
                            location="references",
                            evidence=json.dumps(
                                {
                                    "id": key,
                                    "kind": "exact_duplicate_id",
                                    "count": len(group),
                                    "ref_a": base[:200],
                                    "ref_b": other[:200],
                                }
                            ),
                            raw={
                                "context_snippet": re.sub(r"\s+", " ", base).strip()[:240],
                                "matched_items": [
                                    re.sub(r"\s+", " ", r_txt).strip()[:160]
                                    for _idx, r_txt in group[:20]
                                ],
                            },
                        )
                    )

        # Also detect exact/near-exact duplicate references without matching IDs
        # (normalized full reference text or normalized title + year + surname).
        norm_groups: dict[str, list[tuple[int, str]]] = {}
        for idx, r in enumerate(refs):
            norm = _normalize_ref_text(r)
            if len(norm) >= 30:
                norm_groups.setdefault(norm, []).append((idx, r))

        for norm, group in norm_groups.items():
            if len(group) < 2:
                continue
            i0, r0 = group[0]
            i1, r1 = group[1]
            pair = (min(i0, i1), max(i0, i1))
            if pair in flagged_pairs:
                continue
            flagged_pairs.add(pair)
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium",
                    title=(
                        f"Exact duplicate reference entry appears "
                        f"{len(group)} times"
                    ),
                    location="references",
                    evidence=json.dumps(
                        {
                            "kind": "exact_duplicate_text",
                            "count": len(group),
                            "ref_a": r0[:200],
                            "ref_b": r1[:200],
                        }
                    ),
                    raw={
                        "context_snippet": re.sub(r"\s+", " ", r0).strip()[:240],
                        "matched_items": [
                            re.sub(r"\s+", " ", r_txt).strip()[:160]
                            for _idx, r_txt in group[:20]
                        ],
                    },
                )
            )

        return DetectorResult(
            detector=self.name,
            findings=findings,
            ok=True,
        )


def _references_conflict(a: str, b: str) -> str | None:
    """Return the conflict kind when two references with the
    same DOI/PMID/arXiv ID disagree: ``"year"``,
    ``"surname"``, or ``"title"`` -- None when they are
    consistent."""
    years_a = _YEAR_RE.findall(a)
    years_b = _YEAR_RE.findall(b)
    if years_a and years_b and years_a != years_b:
        return "year"
    surname_a = _first_surname(a)
    surname_b = _first_surname(b)
    if (
        surname_a
        and surname_b
        and surname_a.lower() != surname_b.lower()
    ):
        return "surname"
    title_a = _first_30_after_year(a)
    title_b = _first_30_after_year(b)
    if title_a and title_b and title_a != title_b:
        return "title"
    return None


def _first_surname(ref: str) -> str:
    """Pull the first surname from a reference paragraph."""
    tokens = re.split(r"[\s,;]+", ref)
    for tok in tokens:
        tok = tok.strip(".,;:'\"()[]")
        if len(tok) >= 2 and any(c.isupper() for c in tok):
            return tok
    return ""


def _first_30_after_year(ref: str) -> str:
    """Return the first 30 characters of the text *after* the first
    four-digit year in the reference, lowercased and stripped of
    punctuation."""
    m = _YEAR_RE.search(ref)
    if not m:
        return ""
    after = ref[m.end() :]
    after = re.sub(r"[^a-z0-9]+", " ", after.lower())
    return after[:30].strip()
