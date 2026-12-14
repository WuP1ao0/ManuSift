"""Author email domain analyser (P2.2).

Scans both front matter and back matter (correspondence sections) for author
email addresses, deduplicates repeated appearances of the exact same email
address (e.g. corresponding author listed in both byline and footnote), and
flags ONLY free-mail / disposable email domain patterns (never institutional
domains such as ``.edu``, ``.ac.*``, ``.gov``, ``.org``, universities, or
hospitals).
"""
from __future__ import annotations

import json
import re
from collections import Counter

from ..contracts import Finding, ParsedDoc
from .base import DetectorResult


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
        "aol.com",
        "icloud.com",
        "me.com",
        "mail.com",
        "protonmail.com",
        "proton.me",
        "yandex.com",
        "yandex.ru",
        "gmx.com",
        "139.com",
        "yeah.net",
    }
)

_DISPOSABLE_MAIL_DOMAINS = frozenset(
    {
        "mailinator.com",
        "guerrillamail.com",
        "10minutemail.com",
        "tempmail.com",
        "temp-mail.org",
        "yopmail.com",
        "trashmail.com",
        "sharklasers.com",
        "throwawaymail.com",
        "getnada.com",
        "dispostable.com",
    }
)

_EMAIL_RE = re.compile(
    r"\b[A-Za-z0-9._%+-]+@"
    r"(?P<domain>[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b"
)

_CORRESPONDENCE_BLOCK_RE = re.compile(
    r"\b(?:correspond(?:ence|ing)|e-?mail|contact|author\s+information|"
    r"affiliations?)\b",
    re.IGNORECASE,
)


def _is_institutional_domain(domain: str) -> bool:
    """Return True if the domain is institutional (or any non-free/non-disposable domain)."""
    d = domain.lower().strip()
    if d in _FREE_MAIL_DOMAINS or d in _DISPOSABLE_MAIL_DOMAINS:
        return False
    if (
        d.endswith(".edu")
        or ".edu." in d
        or ".ac." in d
        or d.endswith(".gov")
        or ".gov." in d
        or d.endswith(".org")
        or ".org." in d
        or d.endswith(".mil")
    ):
        return True
    return True


def _collect_author_emails(doc: ParsedDoc) -> list[str]:
    """Collect deduplicated author emails from front matter, back matter, and
    any explicit correspondence blocks."""
    blocks = [getattr(b, "text", "") or "" for b in doc.text_blocks]
    full_text = "\n".join(b for b in blocks if b)
    if not full_text.strip():
        return []

    regions: list[str] = []
    # Front matter (first 6000 chars)
    regions.append(full_text[:6000])
    # Back matter (last 6000 chars, where journals like Nature/IEEE/Frontiers
    # often place correspondence/author-information blocks)
    if len(full_text) > 6000:
        regions.append(full_text[-6000:])
    # Any intermediate block explicitly mentioning correspondence/email
    for txt in blocks:
        if _CORRESPONDENCE_BLOCK_RE.search(txt):
            regions.append(txt)

    unique_emails: list[str] = []
    seen: set[str] = set()
    for region in regions:
        for m in _EMAIL_RE.finditer(region):
            email = m.group(0).lower()
            if email not in seen:
                seen.add(email)
                unique_emails.append(email)
    return unique_emails


def _email_context_snippet(doc: ParsedDoc, target_email: str) -> str:
    """Extract <=240 char context snippet around the first occurrence of ``target_email``."""
    full_text = "\n".join(getattr(b, "text", "") or "" for b in doc.text_blocks)
    if not full_text or not target_email:
        return target_email[:240]
    pos = full_text.lower().find(target_email.lower())
    if pos < 0:
        return target_email[:240]
    raw_snip = full_text[max(0, pos - 90) : min(len(full_text), pos + len(target_email) + 90)]
    return re.sub(r"\s+", " ", raw_snip).strip()[:240]


class AuthorEmailAnalyzer:
    """Inspect front and back matter author emails for free-mail / disposable
    domain patterns without penalizing institutional domains or repeated
    corresponding-author email listings."""

    name = "author_emails"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        if not doc.text_blocks or not any(
            (getattr(b, "text", "") or "").strip() for b in doc.text_blocks
        ):
            return DetectorResult(
                detector=self.name,
                findings=[
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="info",
                        title="No author email addresses found in front or back matter",
                        location="byline",
                        evidence=json.dumps({"emails_found": 0}),
                    )
                ],
                ok=True,
            )

        # Deduplicate repeated appearances of the exact same email address
        # (corresponding author listed in byline + footnote is normal).
        emails = _collect_author_emails(doc)
        if not emails:
            return DetectorResult(
                detector=self.name,
                findings=[
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="info",
                        title="No author email addresses found in front or back matter",
                        location="byline",
                        evidence=json.dumps({"emails_found": 0}),
                    )
                ],
                ok=True,
            )

        domains = Counter(e.split("@", 1)[1] for e in emails)
        disposable_emails = [
            e for e in emails if e.split("@", 1)[1] in _DISPOSABLE_MAIL_DOMAINS
        ]
        free_domains = Counter(
            {
                d: c
                for d, c in domains.items()
                if d in _FREE_MAIL_DOMAINS or d in _DISPOSABLE_MAIL_DOMAINS
            }
        )
        free_mail_count = sum(free_domains.values())

        findings: list[Finding] = []

        # 1. Disposable email domain (always suspicious).
        if disposable_emails:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium",
                    title=(
                        f"{len(disposable_emails)} author email(s) use a "
                        f"disposable mail domain"
                    ),
                    location="byline",
                    evidence=json.dumps(
                        {
                            "disposable_emails": disposable_emails[:10],
                            "total": len(emails),
                        }
                    ),
                    raw={
                        "context_snippet": _email_context_snippet(doc, disposable_emails[0]),
                        "matched_items": disposable_emails[:20],
                    },
                )
            )

        # 2. Shared free-mail / disposable domain majority (NEVER institutional).
        if free_domains:
            top_free, top_free_count = free_domains.most_common(1)[0]
            if (
                not _is_institutional_domain(top_free)
                and top_free_count > len(emails) / 2
                and len(emails) >= 3
            ):
                top_free_emails = [
                    e for e in emails if e.split("@", 1)[1] == top_free
                ]
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="medium" if top_free_count >= 4 else "low",
                        title=(
                            f"Majority of author emails ({top_free_count}/{len(emails)}) "
                            f"share free-mail domain ({top_free})"
                        ),
                        location="byline",
                        evidence=json.dumps(
                            {
                                "top_domain": top_free,
                                "top_count": top_free_count,
                                "total": len(emails),
                                "domain_counts": dict(domains),
                            }
                        ),
                        raw={
                            "context_snippet": _email_context_snippet(
                                doc, top_free_emails[0] if top_free_emails else top_free
                            ),
                            "matched_items": top_free_emails[:20],
                        },
                    )
                )

        # 3. Overall free-mail majority across mixed free-mail providers.
        if (
            free_mail_count >= 3
            and free_mail_count > len(emails) / 2
            and not any(
                "share free-mail domain" in f.title for f in findings
            )
        ):
            all_free_emails = [
                e for e in emails if e.split("@", 1)[1] in free_domains
            ]
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium" if free_mail_count >= 4 else "low",
                    title=(
                        f"{free_mail_count} of "
                        f"{len(emails)} author emails use "
                        f"a free-mail domain"
                    ),
                    location="byline",
                    evidence=json.dumps(
                        {
                            "free_mail_count": free_mail_count,
                            "total": len(emails),
                            "domains": dict(domains),
                        }
                    ),
                    raw={
                        "context_snippet": _email_context_snippet(
                            doc, all_free_emails[0] if all_free_emails else ""
                        ),
                        "matched_items": all_free_emails[:20],
                    },
                )
            )

        return DetectorResult(
            detector=self.name, findings=findings, ok=True
        )
