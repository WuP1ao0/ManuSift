"""Deterministic extraction of code/data artifact links, persistent IDs, and DAS flags.

Consolidates and repurposes legacy ``data_availability_concern.py``,
``supplementary.py``, and ``compliance.py`` into reproduction-oriented
:class:`manusift_primitives.schemas.ArtifactLink` records with grounded
:class:`SourceAnchor` coordinates and fast-fail availability flags.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from manusift_primitives.path_utils import existing_file_path
from manusift_primitives.schemas import ArtifactLink, SourceAnchor

from ..contracts import ParsedDoc

_URL_RE = re.compile(r"https?://[^\s<>\"'{}\])]+", re.IGNORECASE)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s,;}\])\"'<>]+)", re.IGNORECASE)
_ARXIV_RE = re.compile(r"\barXiv\s*[:]\s*(\d{4}\.\d{4,5}(?:v\d+)?|[a-z\-]+/\d{7})\b", re.IGNORECASE)
_SWHID_RE = re.compile(
    r"\b(swh:1:(?:cnt|dir|rel|rev|snp):[0-9a-f]{40}(?:;[^\s,;)\]]+)?)\b", re.IGNORECASE
)
_RRID_RE = re.compile(r"\b(RRID\s*:\s*[A-Za-z0-9_:\-]+)\b")
_GEO_RE = re.compile(r"\b((?:GSE|GSM|GPL)\d{3,})\b")
_SRA_RE = re.compile(r"\b((?:PRJNA|PRJEB|PRJDB|SRP|SRR|ERP|DRP|ERR|DRR)\d{4,})\b")
_PRIDE_RE = re.compile(r"\b(PXD\d{5,})\b")
_PDB_RE = re.compile(r"\bPDB(?:\s+ID|\s+code)?\s*[:#]?\s*([1-9][A-Za-z0-9]{3})\b", re.IGNORECASE)
_MP_RE = re.compile(r"\b(mp-\d{1,7})\b")
_NCT_RE = re.compile(r"\b(NCT[0-9Xx*#]{3,14})\b")
_CHICTR_RE = re.compile(r"\b(ChiCTR(?:-[A-Za-z]{2,5}-)?[0-9Xx*#]{3,16})\b", re.IGNORECASE)
_ISRCTN_RE = re.compile(r"\b(ISRCTN[0-9Xx*#]{3,14})\b", re.IGNORECASE)
_PROSPERO_RE = re.compile(r"\b(CRD[0-9Xx*#]{5,16})\b")

_DAS_HEADING_RE = re.compile(
    r"(?:^|\n|\.\s+|\?\s+| {1,})(?<![A-Za-z0-9])"
    r"(?:\d+(?:\.\d+)?\.?\s+)?"
    r"(data availability(?:\s+statement)?|data sharing|data deposition|"
    r"availability of data(?: and materials)?|data and materials availability|"
    r"availability of materials|raw data availability|open research|"
    r"resource availability|code and data availability)(?=[:.\n\s]|$)",
    re.IGNORECASE,
)

_AVAILABLE_ON_REQUEST_RE = re.compile(
    r"\b(?:available (?:from |upon )?(?:a )?(?:reasonable )?request|"
    r"available from the (?:corresponding )?author(?:s)?(?: (?:on|upon) (?:reasonable )?request)?|"
    r"will be made available (?:upon|on) (?:reasonable )?request|"
    r"(?:can|may) be (?:obtained|requested) from the (?:corresponding )?author|"
    r"further inquiries can be directed to|"
    r"will be made available by the authors?|"
    r"without undue reservation)\b",
    re.IGNORECASE,
)

_RAW_UNAVAILABLE_RE = re.compile(
    r"\b(?:raw data (?:are|is|were) (?:no longer|not) (?:available|accessible)|"
    r"source data (?:are|is) not available|"
    r"underlying data (?:are|is) not available|"
    r"data sharing is not applicable)\b",
    re.IGNORECASE,
)

_RESTRICTED_RE = re.compile(
    r"\b(?:not publicly available due to (?:ethical|legal|privacy|confidentiality)|"
    r"access (?:is )?restricted (?:by|due to)|"
    r"available (?:subject|with) (?:ethical|legal|privacy|confidentiality) (?:approval|restrictions)|"
    r"cannot be shared (?:publicly )?due to|"
    r"data use agreement|dbgap|mimic|icpsr|restricted[- ]access)\b",
    re.IGNORECASE,
)

_WITHIN_MANUSCRIPT_RE = re.compile(
    r"\b(?:all (?:relevant |underlying )?data (?:are|is) "
    r"(?:included |presented |reported |shown )?(?:with)?in (?:the |this )?(?:manuscript|paper|article)|"
    r"available only within the (?:paper|manuscript|article))\b",
    re.IGNORECASE,
)

_SUSPICIOUS_EXTS: frozenset[str] = frozenset({"exe", "dll", "bat", "sh", "msi", "js", "vbs", "scr"})


def _classify_url_kind(url: str) -> tuple[str, str]:
    low = url.lower()
    if "github.com" in low:
        return "code_repo", "GitHub"
    if "gitlab.com" in low or "gitlab." in low:
        return "code_repo", "GitLab"
    if "bitbucket.org" in low:
        return "code_repo", "Bitbucket"
    if "codeocean.com" in low:
        return "code_repo", "CodeOcean"
    if "huggingface.co" in low:
        return "model_or_data_repo", "HuggingFace"
    if "zenodo.org" in low or "10.5281/zenodo" in low:
        return "data_repo", "Zenodo"
    if "figshare.com" in low or "10.6084/m9.figshare" in low:
        return "data_repo", "Figshare"
    if "datadryad.org" in low or "dryad." in low or "10.5061/dryad" in low:
        return "data_repo", "Dryad"
    if "osf.io" in low or "10.17605/osf.io" in low:
        return "data_repo", "OSF"
    if "dataverse" in low:
        return "data_repo", "Dataverse"
    if "mendeley.com" in low:
        return "data_repo", "Mendeley"
    if "kaggle.com" in low:
        return "data_repo", "Kaggle"
    if "arxiv.org" in low:
        return "preprint", "arXiv"
    if "ncbi.nlm.nih.gov" in low or "ebi.ac.uk" in low:
        return "bio_accession", "NCBI/EBI"
    if "materialsproject.org" in low:
        return "materials_repo", "MaterialsProject"
    if "softwareheritage.org" in low:
        return "code_archive", "SoftwareHeritage"
    if "doi.org/" in low:
        return "doi", "DOI"
    return "url", "URL"


def _read_pdf_embedded_attachments(path: str | None) -> list[dict[str, Any]]:
    p = existing_file_path(path)
    if p is None or p.suffix.lower() != ".pdf":
        return []
    try:
        import pikepdf
    except ImportError:
        return []
    try:
        with pikepdf.open(p) as pdf:
            names = sorted(str(k) for k in pdf.attachments)
            out: list[dict[str, Any]] = []
            for name in names:
                size = 0
                try:
                    size = len(bytes(pdf.attachments[name].get_file()))
                except Exception:  # noqa: BLE001
                    try:
                        size = len(bytes(pdf.attachments[name]))
                    except Exception:  # noqa: BLE001
                        size = 0
                ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
                out.append(
                    {
                        "name": name,
                        "size_bytes": size,
                        "ext": ext,
                        "suspicious_executable": ext in _SUSPICIOUS_EXTS,
                    }
                )
            return out
    except Exception:  # noqa: BLE001
        return []


def _extract_das_section(text: str) -> str | None:
    m = _DAS_HEADING_RE.search(text)
    if not m:
        return None
    chunk = text[m.end() : m.end() + 5000]
    nxt = re.search(r"\n\s*(?:[A-Z][A-Z\s]{4,}|\d+\.\s+[A-Z][a-z]+)", chunk)
    if nxt:
        chunk = chunk[: nxt.start()]
    words = chunk.split()
    return " ".join(words[:600])


def _is_placeholder_digits(digits: str) -> bool:
    if not digits or len(set(digits)) == 1:
        return True
    return digits in ("12345678", "87654321", "01234567", "1234567890")


def _validate_trial_ids(text: str) -> list[dict[str, Any]]:
    if not any(tok in text for tok in ("NCT", "ISRCTN", "CRD")) and "chictr" not in text.lower():
        return []
    max_year = datetime.now().year + 1
    issues: list[dict[str, Any]] = []
    seen: set[str] = set()

    for m in _NCT_RE.finditer(text):
        raw_id = m.group(1)
        if raw_id.upper() in seen:
            continue
        seen.add(raw_id.upper())
        body = raw_id[3:]
        if not body.isdigit() or _is_placeholder_digits(body):
            issues.append(
                {"id": raw_id, "registry": "ClinicalTrials.gov", "reason": "placeholder_id"}
            )
        elif len(body) != 8:
            issues.append(
                {
                    "id": raw_id,
                    "registry": "ClinicalTrials.gov",
                    "reason": f"invalid_digit_count ({len(body)} != 8)",
                }
            )

    for m in _ISRCTN_RE.finditer(text):
        raw_id = m.group(1)
        if raw_id.upper() in seen:
            continue
        seen.add(raw_id.upper())
        body = raw_id[6:]
        if not body.isdigit() or _is_placeholder_digits(body):
            issues.append({"id": raw_id, "registry": "ISRCTN", "reason": "placeholder_id"})
        elif len(body) != 8:
            issues.append(
                {
                    "id": raw_id,
                    "registry": "ISRCTN",
                    "reason": f"invalid_digit_count ({len(body)} != 8)",
                }
            )

    for m in _PROSPERO_RE.finditer(text):
        raw_id = m.group(1)
        if raw_id.upper() in seen:
            continue
        seen.add(raw_id.upper())
        body = raw_id[3:]
        if not body.isdigit() or _is_placeholder_digits(body):
            issues.append({"id": raw_id, "registry": "PROSPERO", "reason": "placeholder_id"})
        elif len(body) != 11 or not body.startswith("4"):
            issues.append(
                {"id": raw_id, "registry": "PROSPERO", "reason": "invalid_prospero_syntax"}
            )
        else:
            yr = int(body[1:5])
            if yr > max_year or yr < 2011:
                issues.append(
                    {"id": raw_id, "registry": "PROSPERO", "reason": f"implausible_year ({yr})"}
                )

    for m in _CHICTR_RE.finditer(text):
        raw_id = m.group(1)
        if raw_id.upper() in seen:
            continue
        seen.add(raw_id.upper())
        tail = raw_id[6:]
        digits = tail.split("-")[-1] if tail.startswith("-") else tail
        if not digits.isdigit() or _is_placeholder_digits(digits):
            issues.append({"id": raw_id, "registry": "ChiCTR", "reason": "placeholder_id"})
        elif len(digits) not in (8, 10):
            issues.append(
                {
                    "id": raw_id,
                    "registry": "ChiCTR",
                    "reason": f"invalid_digit_count ({len(digits)})",
                }
            )

    return issues


def _snippet(text: str, start: int, end: int, radius: int = 80) -> str:
    return re.sub(r"\s+", " ", text[max(0, start - radius) : min(len(text), end + radius)]).strip()


def extract_artifact_links(doc: ParsedDoc) -> dict[str, Any]:
    """Extract all code/data links, persistent IDs, PDF attachments, and DAS flags from ``doc``."""
    source_kind = str((doc.metadata or {}).get("source_kind") or "pdf")
    source_path = str(doc.source_path or "")

    links: list[ArtifactLink] = []
    seen_targets: set[str] = set()

    def _add_link(
        kind: str,
        target: str,
        label: str,
        *,
        page: int | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        excerpt: str = "",
    ) -> None:
        cleaned = target.strip().rstrip(".,;:)]}")
        norm = cleaned.lower()
        if not cleaned or norm in seen_targets:
            return
        seen_targets.add(norm)
        links.append(
            ArtifactLink(
                kind=kind,
                url_or_path=cleaned,
                label=label,
                resolved=False,
                anchor=SourceAnchor(
                    source_kind=source_kind,
                    path=source_path,
                    page=page,
                    bbox=bbox,
                    excerpt=excerpt[:240],
                ),
            )
        )

    blocks = list(doc.text_blocks or [])
    for blk in blocks:
        txt = blk.text or ""
        if not txt:
            continue
        pg = int(blk.page)
        bb = blk.bbox if blk.bbox and len(blk.bbox) == 4 else None

        for m in _URL_RE.finditer(txt):
            url = m.group(0).rstrip(".,;:)]}")
            kind, label = _classify_url_kind(url)
            _add_link(kind, url, label, page=pg, bbox=bb, excerpt=_snippet(txt, m.start(), m.end()))

        for m in _DOI_RE.finditer(txt):
            doi = m.group(1).rstrip(".,;:)]}")
            doi_url = f"https://doi.org/{doi}"
            if any(doi.lower() in s for s in seen_targets):
                continue
            kind, label = _classify_url_kind(doi_url)
            _add_link(
                kind, doi_url, label, page=pg, bbox=bb, excerpt=_snippet(txt, m.start(), m.end())
            )

        for pat, kind, label, prefix in (
            (_ARXIV_RE, "preprint", "arXiv", "arXiv:"),
            (_SWHID_RE, "code_archive", "SoftwareHeritage", ""),
            (_RRID_RE, "reagent_rrid", "RRID", ""),
            (_GEO_RE, "bio_accession", "GEO", ""),
            (_SRA_RE, "bio_accession", "SRA/BioProject", ""),
            (_PRIDE_RE, "bio_accession", "ProteomeXchange", ""),
            (_PDB_RE, "bio_accession", "PDB", "PDB:"),
            (_MP_RE, "materials_repo", "MaterialsProject", ""),
            (_NCT_RE, "trial_registry", "ClinicalTrials.gov", ""),
            (_CHICTR_RE, "trial_registry", "ChiCTR", ""),
            (_ISRCTN_RE, "trial_registry", "ISRCTN", ""),
            (_PROSPERO_RE, "trial_registry", "PROSPERO", ""),
        ):
            for m in pat.finditer(txt):
                val = m.group(1).strip()
                target = (
                    f"{prefix}{val}"
                    if prefix and not val.lower().startswith(prefix.lower())
                    else val
                )
                _add_link(
                    kind, target, label, page=pg, bbox=bb, excerpt=_snippet(txt, m.start(), m.end())
                )

    # Include explicit LaTeX metadata URLs/DOIs if not already seen in stripped body text
    meta = doc.metadata or {}
    for u in meta.get("urls") or ():
        kind, label = _classify_url_kind(str(u))
        _add_link(kind, str(u), label, page=0, excerpt="latex_metadata_url")
    for d in meta.get("dois") or ():
        doi_str = str(d)
        if not any(doi_str.lower() in s for s in seen_targets):
            doi_url = f"https://doi.org/{doi_str}"
            kind, label = _classify_url_kind(doi_url)
            _add_link(kind, doi_url, label, page=0, excerpt="latex_metadata_doi")

    attachments = _read_pdf_embedded_attachments(source_path)
    for att in attachments:
        _add_link(
            "pdf_embedded_attachment",
            str(att["name"]),
            f"PDF attachment ({att['size_bytes']} B)",
            page=0,
            excerpt=f"embedded attachment: {att['name']}",
        )

    full_text = "\n".join(b.text for b in blocks if b.text)
    das_section = _extract_das_section(full_text)
    das_scope = das_section if das_section is not None else full_text
    has_public_repo = any(
        lk.kind
        in (
            "code_repo",
            "data_repo",
            "model_or_data_repo",
            "bio_accession",
            "materials_repo",
            "code_archive",
        )
        for lk in links
    )

    available_upon_request = (
        bool(_AVAILABLE_ON_REQUEST_RE.search(das_scope)) and not has_public_repo
    )
    raw_data_unavailable = bool(_RAW_UNAVAILABLE_RE.search(das_scope))
    restricted_access = bool(_RESTRICTED_RE.search(das_scope))
    within_manuscript_only = bool(_WITHIN_MANUSCRIPT_RE.search(das_scope)) and not has_public_repo
    trial_id_issues = _validate_trial_ids(full_text)

    return {
        "links": [lk.to_dict() for lk in links],
        "availability": {
            "das_section_found": das_section is not None,
            "das_excerpt": (das_section or "")[:400],
            "has_public_repo_link": has_public_repo,
            "available_upon_request": available_upon_request,
            "raw_data_unavailable": raw_data_unavailable,
            "restricted_access": restricted_access,
            "within_manuscript_only": within_manuscript_only,
            "fast_fail_data_blocked": bool(
                (available_upon_request or raw_data_unavailable or restricted_access)
                and not has_public_repo
            ),
        },
        "embedded_attachments": attachments,
        "trial_id_issues": trial_id_issues,
    }


__all__ = ["extract_artifact_links"]
