"""Paper-mill template detector (P2.4).

Scans extracted section headings for genuinely tortured / machine-translated
headings characteristic of paper-mill templates (e.g. "Associated Works",
"Material and Technique", "Experimentation and Outcomes", "Ending Comments",
"Literature Assessment", "Methodology and Methods").

Standard academic headings ("Materials and Methods", "Results and Discussion",
"Experimental Section", "Concluding Remarks", "Literature Review",
"Theoretical Framework", "Research Methodology") are explicitly NOT flagged.
Requires >= 2 matches for ``medium`` and >= 4 matches for ``high``.
"""
from __future__ import annotations

import json
import re
from typing import Any

from ..contracts import Finding, ParsedDoc
from .base import DetectorResult


# Curated list of genuinely tortured / machine-translated section headings
# observed in paper-mill templates. Standard academic headings are excluded.
_NON_STANDARD: dict[str, str] = {
    "associated works": "Related work",
    "associated literature": "Related literature",
    "material and technique": "Materials and methods",
    "materials and techniques": "Materials and methods",
    "material and tactic": "Materials and methods",
    "experimentation and outcomes": "Experiments and results",
    "experimentation and results": "Experiments and results",
    "experiments and outcomes": "Experiments and results",
    "exploratory outcomes": "Experimental results",
    "ending comments": "Concluding remarks",
    "ending remarks": "Concluding remarks",
    "closing comments": "Concluding remarks",
    "literature assessment": "Literature review",
    "literature appraisal": "Literature review",
    "methodology and methods": "Methods",
    "methods and methodology": "Methods",
    "background and introduction": "Introduction",
    "discussion and results": "Results and discussion",
    "conclusion and discussion": "Discussion and conclusion",
    "conclusions and discussion": "Discussion and conclusions",
    "outcomes and discussion": "Results and discussion",
    "outcomes and analysis": "Results and analysis",
    "hypothetical framework": "Theoretical framework",
    "proposed technique": "Proposed method",
}


# Matches numbered, Roman-numeral (upper or lower case), subsection, or bare
# headings such as "1. Introduction", "2.1 Proposed Technique", "I. Associated Works".
_HEADING = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*\.?|\d+\)|\([a-zA-Z]\)|[IVXivx]+\.)?\s*"
    r"([A-Z][A-Za-z][A-Za-z \-]{1,80}[A-Za-z])\s*:?\s*$"
)


def _normalise_heading(s: str) -> str:
    s = s.strip().rstrip(":")
    s = re.sub(r"\s+", " ", s)
    return s.lower()


def _extract_headings(
    text: str, max_headings: int = 80
) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        line = line.strip()
        if not line or len(line) > 100:
            continue
        m = _HEADING.match(line)
        if not m:
            continue
        heading = m.group(1).strip()
        norm = _normalise_heading(heading)
        if norm in seen:
            continue
        seen.add(norm)
        out.append(heading)
        if len(out) >= max_headings:
            break
    return out


class PaperMillTemplateDetector:
    """Scan the document for genuinely tortured / paper-mill section headings."""

    name = "paper_mill_template"

    MEDIUM_SEVERITY_THRESHOLD = 2
    HIGH_SEVERITY_THRESHOLD = 4

    def run(self, doc: ParsedDoc) -> DetectorResult:
        text = "\n".join(
            getattr(b, "text", "") for b in doc.text_blocks
        )
        if not text:
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )
        headings = _extract_headings(text)
        flagged: list[dict[str, Any]] = []
        for h in headings:
            norm = _normalise_heading(h)
            if norm in _NON_STANDARD:
                flagged.append(
                    {
                        "heading": h,
                        "intended": _NON_STANDARD[norm],
                    }
                )
        if len(flagged) < self.MEDIUM_SEVERITY_THRESHOLD:
            return DetectorResult(
                detector=self.name, findings=[], ok=True
            )
        severity = (
            "high"
            if len(flagged) >= self.HIGH_SEVERITY_THRESHOLD
            else "medium"
        )
        finding = Finding.make(
            trace_id=doc.trace_id,
            detector=self.name,
            severity=severity,
            title=(
                f"Document uses {len(flagged)} "
                f"tortured/non-standard section heading(s) "
                f"common in paper-mill output"
            ),
            location="text",
            evidence=json.dumps(
                {
                    "flagged_headings": flagged,
                    "total_headings": len(headings),
                }
            ),
        )
        return DetectorResult(
            detector=self.name,
            findings=[finding],
            ok=True,
        )
