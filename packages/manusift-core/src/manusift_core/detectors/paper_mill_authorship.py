"""Paper-mill / peer-review authorship-signal detector (P0-PEER).

Probes local PDF authorship signals without duplicating ``tortured_phrases``
or penalizing legitimate small single-lab teams:
  1. Extreme single-unit authorship concentration (ONLY when ``n_authors > 12``,
     never punishing small/medium labs of ``<= 12`` authors).
  2. Free-mail correspondence clusters (deduplicated emails, scanning front and
     back matter).
  3. Widespread multi-affiliation stacking (3+ authors each stacking 3+
     affiliations, not a single joint-appointment researcher).
  4. Retracted article banner on page 1 paired with a thin ``REVIEWED BY``
     roster (strictly restricted to page-1 title/header/watermark banners,
     never matching body prose mentioning retracted works).
"""
from __future__ import annotations

import json
import re

from ..contracts import Finding, ParsedDoc
from .base import DetectorResult


_AFFILIATION_KEYWORDS = re.compile(
    r"\b(department of|university of|hospital|institute of|"
    r"school of|college of|college|academy of|faculty of|"
    r"research center|research institute|center for|"
    r"laboratory of|medical center|clinic of|school)\b",
    re.IGNORECASE,
)

_BYLINE_DIGIT_RE = re.compile(r"(?<!\d)\d{1,2}(?!\d)")

_AUTHOR_ENTRY_RE = re.compile(
    r"\b[A-Z][A-Za-z\u00C0-\u024F\-']+"
    r"(?:\s+[A-Z][A-Za-z\u00C0-\u024F\-']+){1,3}"
    r"(?:\s*[*,†‡]?\s*(?:\d{1,2})?\b)*"
)

_AUTHOR_WITH_INDEX_RE = re.compile(
    r"(?<![A-Za-z])"
    r"([A-Z][A-Za-z\u00C0-\u024F\-']+"
    r"(?:\s+[A-Z][A-Za-z\u00C0-\u024F\-']+){1,3})"
    r"\s*(\d{1,2}(?:\s*,\s*\d{1,2})*)"
    r"(?:\s*[*,†‡*]+)?"
)

_FREE_MAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "qq.com",
        "163.com",
        "126.com",
        "yahoo.com",
        "yahoo.com.cn",
        "hotmail.com",
        "outlook.com",
        "live.com",
        "foxmail.com",
        "sina.com",
        "sohu.com",
        "mail.com",
        "protonmail.com",
        "yandex.com",
        "gmx.com",
    }
)
_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@(?P<domain>[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b"
)

_RETRACTED_BANNER_RE = re.compile(
    r"^\s*(?:RETRACTED(?:\s+ARTICLE|\s+MANUSCRIPT|\s+PAPER)?(?:\s*[:!—\-]|\s*$))",
    re.IGNORECASE | re.MULTILINE,
)


def _get_byline(doc: ParsedDoc, max_chars: int = 4000) -> str:
    parts: list[str] = []
    total = 0
    for tb in doc.text_blocks:
        t = getattr(tb, "text", "")
        if not t:
            continue
        parts.append(t)
        total += len(t)
        if total >= max_chars * 2:
            break
    text = "\n".join(parts)
    m = re.search(
        r"((?:[A-Z][A-Za-z\u00C0-\u024F'\-]+(?:\s+[A-Z][A-Za-z\u00C0-\u024F'\-]+){0,3}\s*\d)"
        r".{0,1200}?(?:University|Institute|College|Hospital|Department))",
        text,
        re.DOTALL,
    )
    if m:
        start = max(0, m.start() - 80)
        return text[start : start + max_chars]
    upper = text.upper()
    for marker in ("*CORRESPONDENCE", "CORRESPONDENCE", "CITATION"):
        idx = upper.find(marker)
        if idx != -1 and idx < len(text) // 2:
            return text[idx : idx + max_chars]
    return text[:max_chars]


def _extract_affiliations(byline: str) -> list[str]:
    if not byline:
        return []
    candidates = re.split(r"[\.\n]", byline)
    affs: list[str] = []
    seen: set[str] = set()
    for chunk in candidates:
        chunk = chunk.strip()
        if len(chunk) < 8 or len(chunk) > 400:
            continue
        if not _AFFILIATION_KEYWORDS.search(chunk):
            continue
        norm = re.sub(r"[^a-z\s]", " ", chunk.lower())
        norm = re.sub(r"\s+", " ", norm).strip()
        if len(norm) < 10 or norm in seen:
            continue
        seen.add(norm)
        affs.append(norm)
    return affs


def _count_authors(byline: str) -> int:
    head = byline[:2500]
    indexed = list(_AUTHOR_WITH_INDEX_RE.finditer(head))
    if indexed:
        names: list[str] = []
        seen: set[str] = set()
        for m in indexed:
            name = re.sub(r"\s+", " ", m.group(1).strip())
            if len(name.split()) < 2:
                continue
            low = name.lower()
            if any(
                bad in low
                for bad in (
                    "university",
                    "department",
                    "school of",
                    "institute",
                    "faculty",
                    "hospital",
                    "retracted",
                    "of technology",
                    "of management",
                    "of economics",
                )
            ):
                continue
            if len(name) < 4 or name in seen:
                continue
            seen.add(name)
            names.append(name)
        if names:
            return len(names)

    matches = list(_AUTHOR_ENTRY_RE.finditer(head))
    if not matches:
        return 0
    count = 0
    last_end = -200
    for m in matches:
        if m.start() - last_end > 220:
            if count > 0:
                break
            last_end = m.end()
            count = 1
            continue
        count += 1
        last_end = m.end()
    return count


def _count_multi_affiliation_authors(byline: str) -> int:
    n = 0
    for m in _AUTHOR_WITH_INDEX_RE.finditer(byline[:2500]):
        idxs = [x.strip() for x in m.group(2).split(",") if x.strip()]
        if len(idxs) >= 3:
            n += 1
    return n


def _free_emails_in_text(text: str) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for m in _EMAIL_RE.finditer(text or ""):
        email = m.group(0).lower()
        domain = (m.group("domain") or "").lower()
        if domain in _FREE_MAIL_DOMAINS and email not in seen:
            seen.add(email)
            out.append(email)
    return out


def _probe_affiliation_concentration(
    byline: str,
) -> list[Finding]:
    """Flag ONLY extreme single-unit authorship concentration on large teams
    (``n_authors > 12``). Small and medium single-lab papers (``<= 12``
    authors) are completely normal and never penalized."""
    out: list[Finding] = []
    n_authors = _count_authors(byline)
    if n_authors <= 12:
        return out
    affs = _extract_affiliations(byline)
    if not affs:
        return out
    ratio = len(affs) / n_authors
    severity: str | None = None
    # Large single-consortium teams (e.g. 20 authors across 2-3 hospitals/universities)
    # are common in legitimate biomedical/environmental studies; keep low/informational.
    if n_authors >= 20 and ratio <= 0.15:
        severity = "low"
    elif n_authors > 12 and ratio <= 0.20:
        severity = "low"
    if severity is not None:
        out.append(Finding.make(
            trace_id="",
            detector="paper_mill_authorship",
            severity=severity,
            title=(
                f"{n_authors} authors but only "
                f"{len(affs)} distinct affiliation(s) "
                f"(ratio {ratio:.2f}) -- possible paper-mill "
                f"co-authorship pattern"
            ),
            location="byline",
            evidence=json.dumps({
                "n_authors": n_authors,
                "n_affiliations": len(affs),
                "affiliation_ratio": round(ratio, 3),
                "affiliations_sample": affs[:5],
            }),
        ))
    return out


def _probe_free_email(byline: str, full_text: str) -> list[Finding]:
    """Flag multi-author free-mail clusters (deduplicated across front & back)."""
    region = byline + "\n" + full_text[:5000] + "\n" + full_text[-5000:]
    free_emails = _free_emails_in_text(region)
    if not free_emails:
        return []
    all_emails = list(dict.fromkeys(m.group(0).lower() for m in _EMAIL_RE.finditer(region)))
    n_authors = _count_authors(byline)
    # Only elevate to medium when >= 3 distinct free-mail addresses dominate;
    # 1-2 free-mail addresses are low severity at most.
    if len(free_emails) >= 3 and len(free_emails) > len(all_emails) / 2:
        sev = "medium"
    elif len(free_emails) >= 2:
        sev = "low"
    else:
        return []
    return [Finding.make(
        trace_id="",
        detector="paper_mill_authorship",
        severity=sev,
        title=(
            f"{len(free_emails)} distinct free-mail author address(es) "
            f"({free_emails[0]}) -- common in paper-mill / low-control "
            f"corresponding-author patterns"
        ),
        location="byline",
        evidence=json.dumps({
            "free_emails": free_emails[:5],
            "total_emails": len(all_emails),
            "n_authors": n_authors,
        }),
    )]


def _probe_multi_affiliation_stacking(byline: str) -> list[Finding]:
    """Flag widespread affiliation stacking (3+ authors each listing 3+
    affiliation indices). A single joint-appointment author is normal."""
    n = _count_multi_affiliation_authors(byline)
    if n < 3:
        return []
    n_authors = _count_authors(byline)
    sev = "medium" if n >= 4 else "low"
    return [Finding.make(
        trace_id="",
        detector="paper_mill_authorship",
        severity=sev,
        title=(
            f"{n} author(s) list 3+ affiliation indices -- "
            f"affiliation stacking seen in paper-mill bylines"
        ),
        location="byline",
        evidence=json.dumps({
            "n_multi_affil_authors": n,
            "n_authors": n_authors,
        }),
    )]


def _probe_retracted_thin_peer_review(doc: ParsedDoc, full_text: str) -> list[Finding]:
    """Retracted Frontiers-style articles with a thin REVIEWED BY roster.

    Strictly checks page-1 title/header/watermark banner (or PDF /Title)
    for ``RETRACTED`` so normal papers mentioning retracted works in body
    prose or references never false-positive.
    """
    if not full_text:
        return []
    page0_text = "\n".join(
        getattr(tb, "text", "") or ""
        for tb in doc.text_blocks
        if getattr(tb, "page", 0) == 0
    )
    meta_title = str(
        (doc.metadata or {}).get("title")
        or (doc.metadata or {}).get("Title")
        or ""
    ).strip()
    has_retracted_banner = (
        meta_title.upper().startswith("RETRACTED")
        or bool(_RETRACTED_BANNER_RE.search(page0_text[:2500]))
    )
    if not has_retracted_banner:
        return []
    upper = page0_text.upper()
    if "REVIEWED BY" not in upper:
        return []
    start = upper.find("REVIEWED BY")
    end_markers = (
        "*CORRESPONDENCE",
        "CORRESPONDENCE",
        "SPECIALTY SECTION",
        "RECEIVED ",
        "CITATION",
    )
    end = len(page0_text)
    for m in end_markers:
        j = upper.find(m, start + 10)
        if j != -1:
            end = min(end, j)
    block = page0_text[start:end]
    people = []
    for line in re.split(r"[\n,]", block):
        line = line.strip()
        if len(line) < 5 or len(line) > 60:
            continue
        if re.search(
            r"university|institute|laboratory|college|department|"
            r"reviewed by|china|united kingdom|usa|reviewer",
            line,
            re.I,
        ):
            continue
        if re.match(
            r"^[A-Z][A-Za-z\u00C0-\u024F'\-]+"
            r"(?:\s+[A-Z][A-Za-z\u00C0-\u024F'\-]+){0,3}$",
            line,
        ):
            people.append(line)
    if not (1 <= len(people) <= 3):
        return []
    return [Finding.make(
        trace_id="",
        detector="paper_mill_authorship",
        severity="medium",
        title=(
            f"Retracted article with thin peer-review roster "
            f"({len(people)} named reviewer(s)) -- consistent with "
            f"peer-review manipulation investigations"
        ),
        location="front-matter",
        evidence=json.dumps({
            "n_reviewers": len(people),
            "reviewers_sample": people[:5],
            "retracted_marker": True,
        }),
    )]


class PaperMillAuthorshipDetector:
    """Multi-probe paper-mill / peer-review authorship detector."""

    name = "paper_mill_authorship"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        findings: list[Finding] = []
        byline = _get_byline(doc)
        full_text = "\n".join(
            getattr(tb, "text", "") for tb in doc.text_blocks
        )
        probes = (
            _probe_affiliation_concentration(byline),
            _probe_free_email(byline, full_text),
            _probe_multi_affiliation_stacking(byline),
            _probe_retracted_thin_peer_review(doc, full_text),
        )
        for batch in probes:
            for f in batch:
                findings.append(Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=f.severity,
                    title=f.title,
                    location=f.location,
                    evidence=f.evidence,
                ))
        return DetectorResult(
            detector=self.name,
            findings=findings,
            ok=True,
        )
