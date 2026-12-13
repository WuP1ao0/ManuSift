"""Compliance statement extractor & trial-ID validator (P2.1).

Checks for required compliance disclosures with domain-appropriate gating:
  1. ``data_availability`` — checked on all manuscripts.
  2. ``funding`` — checked on all manuscripts.
  3. ``conflict_of_interest`` — checked on all manuscripts.
  4. ``ethics_approval`` — gated strictly on human/animal-subject indicators
     (``patients``, ``participants``, ``mice``, ``rats``, ``informed consent``,
     ``biopsy``, ``IRB``, ``IACUC``) so CS/math/physics papers produce 0 FPs.
  5. ``trial_registration`` — gated strictly on clinical-trial indicators
     (``randomized``, ``placebo``, ``clinical trial``, ``CONSORT``,
     ``NCT\\d``, ``ChiCTR``).

When clinical trial registration IDs ARE present (``NCT``, ``ChiCTR``,
``ISRCTN``, ``PROSPERO CRD``), validates syntax and flags placeholder or
malformed IDs (e.g. ``NCT00000000``, wrong digit counts, or ``ChiCTR`` year
> current_year + 1).
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from ..contracts import Finding, ParsedDoc
from .base import DetectorResult


_PATTERNS: dict[str, re.Pattern[str]] = {
    "data_availability": re.compile(
        r"\b(data availability|data availability statement|"
        r"data are available|data is available|raw data are|"
        r"data sharing|data access|data deposition|open research|"
        r"code and data availability|raw data underlying)\b",
        re.IGNORECASE,
    ),
    "ethics_approval": re.compile(
        r"\b(ethics approval|ethical approval|"
        r"institutional review board|irb approval|"
        r"animal care and use|iacuc|ethics committee|"
        r"ethical review|research ethics|ethics statement|"
        r"approved by the (?:ethics|institutional|animal))\b",
        re.IGNORECASE,
    ),
    "funding": re.compile(
        r"\b(funding|funded by|financial support|grant number|"
        r"grant support|funder|sponsored by|"
        r"supported by (?:a |the )?(?:grant|award|funding|"
        r"national|nih|nsf|erc|nsfc|wellcome|ministry|foundation))\b",
        re.IGNORECASE,
    ),
    "conflict_of_interest": re.compile(
        r"\b(conflict[s]? of interest|competing interests|"
        r"conflict of interest statement|coi statement|"
        r"no conflict[s]?|disclosure statement|disclosures)\b",
        re.IGNORECASE,
    ),
    "trial_registration": re.compile(
        r"\b(trial registration|clinicaltrials\.gov|"
        r"chictr\.org\.cn|anzctr\.org\.au|isrctn\.com|"
        r"clinical trials? registry|unique trial id|"
        r"registered (?:at|with|in|under)\s+(?:clinicaltrials|chictr|isrctn|prospero|anzctr|eudract)|"
        r"NCT\d+|ChiCTR[-A-Za-z0-9]+|ISRCTN\d+|CRD\d{6,})\b",
        re.IGNORECASE,
    ),
}

# Domain gates: prevent false positives on CS / math / physics / theory papers.
_CLINICAL_TRIAL_GATE_RE = re.compile(
    r"\b(?:randomized|randomised|placebo|clinical\s+trial|consort|"
    r"double[- ]blind|single[- ]blind|NCT\d+|ChiCTR[-A-Za-z0-9]*)\b",
    re.IGNORECASE,
)

_HUMAN_ANIMAL_GATE_RE = re.compile(
    r"\b(?:patients?|participants?|mice|mouse|rats?|informed\s+consent|"
    r"biops(?:y|ies)|irb|iacuc|human\s+subjects?|animal\s+experiments?|"
    r"volunteers?|cadavers?|xenograft|primates?|zebrafish)\b",
    re.IGNORECASE,
)

# Trial ID extractors for syntax validation.
_NCT_ID_RE = re.compile(r"\b(NCT[0-9Xx*#]{3,14})\b")
_CHICTR_ID_RE = re.compile(r"\b(ChiCTR(?:-[A-Za-z]{2,5}-)?[0-9Xx*#]{3,16})\b", re.IGNORECASE)
_ISRCTN_ID_RE = re.compile(r"\b(ISRCTN[0-9Xx*#]{3,14})\b", re.IGNORECASE)
_PROSPERO_ID_RE = re.compile(r"\b(CRD[0-9Xx*#]{5,16})\b")

_BASE_REQUIRED = [
    "data_availability",
    "funding",
    "conflict_of_interest",
]

REQUIRED = [
    "data_availability",
    "ethics_approval",
    "funding",
    "conflict_of_interest",
    "trial_registration",
]


def _is_placeholder_digits(digits: str) -> bool:
    if not digits:
        return True
    if len(set(digits)) == 1:
        # e.g. 00000000, 11111111, 99999999
        return True
    if digits in ("12345678", "87654321", "01234567", "1234567890"):
        return True
    return False


def _validate_trial_ids(text: str) -> list[dict[str, Any]]:
    """Validate syntax of NCT, ChiCTR, ISRCTN, and PROSPERO CRD IDs."""
    max_year = datetime.now().year + 1
    issues: list[dict[str, Any]] = []
    seen: set[str] = set()

    # 1. ClinicalTrials.gov: NCT + exactly 8 digits
    for m in _NCT_ID_RE.finditer(text):
        raw_id = m.group(1)
        key = raw_id.upper()
        if key in seen:
            continue
        seen.add(key)
        body = raw_id[3:]
        if not body.isdigit():
            issues.append(
                {
                    "id": raw_id,
                    "registry": "ClinicalTrials.gov",
                    "reason": "placeholder_non_digit",
                    "severity": "high",
                }
            )
        elif _is_placeholder_digits(body):
            issues.append(
                {
                    "id": raw_id,
                    "registry": "ClinicalTrials.gov",
                    "reason": "placeholder_digits",
                    "severity": "high",
                }
            )
        elif len(body) != 8:
            issues.append(
                {
                    "id": raw_id,
                    "registry": "ClinicalTrials.gov",
                    "reason": f"invalid_digit_count ({len(body)} != 8)",
                    "severity": "medium",
                }
            )

    # 2. ChiCTR: ChiCTRYYNNNNNNNN (10 digits, 20YY <= max_year) or
    #    ChiCTR-XXX-YYNNNNNN (legacy 8 digits) or 4-digit year check
    for m in _CHICTR_ID_RE.finditer(text):
        raw_id = m.group(1)
        key = raw_id.upper()
        if key in seen:
            continue
        seen.add(key)
        tail = raw_id[6:]
        if tail.startswith("-"):
            # Legacy format: ChiCTR-<TYPE>-<8 digits>
            parts = tail.split("-")
            digits = parts[-1] if len(parts) >= 3 else ""
            if not digits.isdigit():
                issues.append(
                    {
                        "id": raw_id,
                        "registry": "ChiCTR",
                        "reason": "placeholder_non_digit",
                        "severity": "high",
                    }
                )
            elif _is_placeholder_digits(digits):
                issues.append(
                    {
                        "id": raw_id,
                        "registry": "ChiCTR",
                        "reason": "placeholder_digits",
                        "severity": "high",
                    }
                )
            elif len(digits) != 8:
                issues.append(
                    {
                        "id": raw_id,
                        "registry": "ChiCTR",
                        "reason": f"invalid_legacy_digit_count ({len(digits)} != 8)",
                        "severity": "medium",
                    }
                )
            else:
                yr = 2000 + int(digits[:2])
                if yr > max_year or yr < 2005:
                    issues.append(
                        {
                            "id": raw_id,
                            "registry": "ChiCTR",
                            "reason": f"implausible_year ({yr})",
                            "severity": "high",
                        }
                    )
        else:
            digits = tail
            if not digits.isdigit():
                issues.append(
                    {
                        "id": raw_id,
                        "registry": "ChiCTR",
                        "reason": "placeholder_non_digit",
                        "severity": "high",
                    }
                )
            elif _is_placeholder_digits(digits):
                issues.append(
                    {
                        "id": raw_id,
                        "registry": "ChiCTR",
                        "reason": "placeholder_digits",
                        "severity": "high",
                    }
                )
            elif len(digits) == 10:
                # Modern ChiCTRYYNNNNNNNN; also catch 4-digit year typos like 2099...
                if digits.startswith(("19", "20", "21")) and int(digits[:4]) > max_year:
                    yr = int(digits[:4])
                    issues.append(
                        {
                            "id": raw_id,
                            "registry": "ChiCTR",
                            "reason": f"future_year ({yr} > {max_year})",
                            "severity": "high",
                        }
                    )
                else:
                    yr = 2000 + int(digits[:2])
                    if yr > max_year or yr < 2005:
                        issues.append(
                            {
                                "id": raw_id,
                                "registry": "ChiCTR",
                                "reason": f"implausible_year ({yr})",
                                "severity": "high",
                            }
                        )
            else:
                # Also detect explicit 4-digit future year (e.g. ChiCTR20990001)
                if len(digits) >= 4 and digits[:4].isdigit() and int(digits[:4]) > max_year:
                    yr = int(digits[:4])
                    issues.append(
                        {
                            "id": raw_id,
                            "registry": "ChiCTR",
                            "reason": f"future_year ({yr} > {max_year})",
                            "severity": "high",
                        }
                    )
                else:
                    issues.append(
                        {
                            "id": raw_id,
                            "registry": "ChiCTR",
                            "reason": f"invalid_digit_count ({len(digits)} != 10)",
                            "severity": "medium",
                        }
                    )

    # 3. ISRCTN: ISRCTN + 8 digits
    for m in _ISRCTN_ID_RE.finditer(text):
        raw_id = m.group(1)
        key = raw_id.upper()
        if key in seen:
            continue
        seen.add(key)
        body = raw_id[6:]
        if not body.isdigit() or _is_placeholder_digits(body):
            issues.append(
                {
                    "id": raw_id,
                    "registry": "ISRCTN",
                    "reason": "placeholder_id",
                    "severity": "high",
                }
            )
        elif len(body) != 8:
            issues.append(
                {
                    "id": raw_id,
                    "registry": "ISRCTN",
                    "reason": f"invalid_digit_count ({len(body)} != 8)",
                    "severity": "medium",
                }
            )

    # 4. PROSPERO: CRD4YYYYNNNNNN (11 digits, starts with '4' + 4-digit year)
    for m in _PROSPERO_ID_RE.finditer(text):
        raw_id = m.group(1)
        key = raw_id.upper()
        if key in seen:
            continue
        seen.add(key)
        body = raw_id[3:]
        if not body.isdigit() or _is_placeholder_digits(body):
            issues.append(
                {
                    "id": raw_id,
                    "registry": "PROSPERO",
                    "reason": "placeholder_id",
                    "severity": "high",
                }
            )
        elif len(body) != 11 or not body.startswith("4"):
            issues.append(
                {
                    "id": raw_id,
                    "registry": "PROSPERO",
                    "reason": f"invalid_prospero_syntax ({raw_id})",
                    "severity": "medium",
                }
            )
        else:
            yr = int(body[1:5])
            if yr > max_year or yr < 2011:
                issues.append(
                    {
                        "id": raw_id,
                        "registry": "PROSPERO",
                        "reason": f"implausible_year ({yr})",
                        "severity": "high",
                    }
                )

    return issues


class ComplianceStatementDetector:
    """Scan document text for applicable compliance statements and validate
    any clinical trial registration IDs."""

    name = "compliance"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        text = " ".join(
            getattr(b, "text", "") for b in doc.text_blocks
        )
        if not text:
            return DetectorResult(
                detector=self.name,
                findings=[],
                ok=True,
            )

        findings: list[Finding] = []

        # Fast substring pre-check before running 4 full-text trial-ID regexes
        if "NCT" in text or "ISRCTN" in text or "CRD" in text or "chictr" in text.lower():
            id_issues = _validate_trial_ids(text)
        else:
            id_issues = []
        for issue in id_issues:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=issue["severity"],
                    title=(
                        f"Malformed or placeholder {issue['registry']} "
                        f"registration ID: {issue['id']}"
                    ),
                    location="text",
                    evidence=json.dumps(issue),
                    raw=issue,
                )
            )

        present: dict[str, list[str]] = {}
        for label, pat in _PATTERNS.items():
            m = pat.search(text)
            if m:
                present[label] = [text[max(0, m.start() - 30) : m.end() + 30]]

        # Domain-gated requirement list: only demand ethics_approval when
        # human/animal-subject indicators exist, and trial_registration when
        # clinical-trial indicators exist.
        required = list(_BASE_REQUIRED)
        if _HUMAN_ANIMAL_GATE_RE.search(text):
            required.append("ethics_approval")
        if _CLINICAL_TRIAL_GATE_RE.search(text):
            required.append("trial_registration")

        missing = [r for r in required if r not in present]
        for label in missing:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="low",
                    title=(
                        f"Missing compliance "
                        f"statement: {label.replace('_', ' ')}"
                    ),
                    location="text",
                    evidence=json.dumps(
                        {
                            "category": label,
                            "present": sorted(present.keys()),
                            "missing": missing,
                        }
                    ),
                )
            )
        return DetectorResult(
            detector=self.name,
            findings=findings,
            ok=True,
        )
