"""Supplementary-file scanner (P2.3).

Inspects the PDF for embedded attachments via ``pikepdf``:
  * Flags suspicious executable/script embedded files (``.exe``, ``.dll``,
    ``.bat``, ``.sh``, ``.msi``, ``.js``, ``.vbs``, ``.scr``) at ``high``.
  * Does NOT flag the absence of PDF-internal ``pdf.attachments`` at
    ``medium``/``high`` because academic journals distribute supplementary
    files externally. Only emits an ``info`` note when the manuscript
    explicitly cites supplementary tables/figures/files AND neither companion
    spreadsheets/CSVs nor an external supplementary URL/DOI are present.
"""
from __future__ import annotations

import json
import re
from typing import Any

from ..contracts import Finding, ParsedDoc
from .base import DetectorResult


_SUSPICIOUS_EXTS = {
    "exe",
    "dll",
    "bat",
    "sh",
    "msi",
    "js",
    "vbs",
    "scr",
}

_CLAIMS_SUPP_RE = re.compile(
    r"\b(?:supplementary|supplemental)\s+"
    r"(?:table|figure|fig\.?|file|data|material|information|appendix|movie|video)\b",
    re.IGNORECASE,
)

_EXTERNAL_LINK_RE = re.compile(
    r"(?:https?://\S+|\b10\.\d{4,9}/[^\s,;)\]]+|"
    r"\b(?:zenodo|figshare|dryad|osf\.io|github\.com|gitlab\.com|mendeley)\b)",
    re.IGNORECASE,
)


def _read_embedded_files(path: str | None) -> list[dict[str, Any]]:
    """Read the embedded-file list from a PDF using ``pikepdf``."""
    from ..path_utils import existing_file_path

    p = existing_file_path(path)
    if p is None:
        return []
    try:
        import pikepdf
    except ImportError:
        return []
    try:
        with pikepdf.open(p) as pdf:
            try:
                count = len(pdf.attachments)
            except Exception:  # noqa: BLE001
                count = 0
            if count == 0:
                return []
            out: list[dict[str, Any]] = []
            for raw_name in list(pdf.attachments.keys()):
                name = str(raw_name)
                size = 0
                try:
                    data = bytes(
                        pdf.attachments[raw_name].get_file()
                    )
                    size = len(data)
                except Exception:  # noqa: BLE001
                    try:
                        data = bytes(pdf.attachments[raw_name])
                        size = len(data)
                    except Exception:  # noqa: BLE001
                        size = 0
                ext = (
                    name.rsplit(".", 1)[-1].lower()
                    if "." in name
                    else ""
                )
                out.append(
                    {
                        "name": name,
                        "size_bytes": size,
                        "ext": ext,
                    }
                )
            return out
    except Exception:  # noqa: BLE001
        return []


def _claims_supplementary(text: str) -> bool:
    """Return True only when the document explicitly references a
    supplementary table/figure/file/data/material/appendix/movie/video
    (never bare 'supplement' such as 'vitamin D supplement')."""
    return bool(_CLAIMS_SUPP_RE.search(text or ""))


class SupplementaryFileDetector:
    """Inspect the PDF for embedded attachments and flag executable/script
    payloads at high severity without false-positiving on external journal SI."""

    name = "supplementary"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        path = doc.source_path
        files = _read_embedded_files(path)
        text = " ".join(
            getattr(b, "text", "") for b in doc.text_blocks
        )
        findings: list[Finding] = []
        if not files:
            has_companion = any(
                getattr(t, "source_kind", "") in ("xlsx", "csv")
                for t in (doc.tables or [])
            )
            has_external_url_or_doi = bool(_EXTERNAL_LINK_RE.search(text))
            if (
                _claims_supplementary(text)
                and not has_companion
                and not has_external_url_or_doi
            ):
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="info",
                        title=(
                            "Supplementary material referenced without "
                            "companion files or external link"
                        ),
                        location="pdf",
                        evidence=json.dumps(
                            {
                                "embedded_count": 0,
                                "companion_files": False,
                                "external_link_found": False,
                                "claims_supplementary": True,
                            }
                        ),
                    )
                )
            return DetectorResult(
                detector=self.name,
                findings=findings,
                ok=True,
            )

        total_size = sum(f["size_bytes"] for f in files)
        names = [f["name"] for f in files]
        suspicious = [
            f for f in files if f["ext"] in _SUSPICIOUS_EXTS
        ]
        if suspicious:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="high",
                    title=(
                        f"PDF contains {len(suspicious)} "
                        f"suspicious embedded file(s)"
                    ),
                    location="pdf",
                    evidence=json.dumps(
                        {
                            "files": suspicious,
                            "all_files": names,
                        }
                    ),
                )
            )
        else:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="info",
                    title=(
                        f"PDF carries {len(files)} embedded "
                        f"file(s) totalling {total_size} bytes"
                    ),
                    location="pdf",
                    evidence=json.dumps(
                        {
                            "files": names,
                            "sizes": [
                                f["size_bytes"] for f in files
                            ],
                            "total_bytes": total_size,
                        }
                    ),
                )
            )
        return DetectorResult(
            detector=self.name,
            findings=findings,
            ok=True,
        )
