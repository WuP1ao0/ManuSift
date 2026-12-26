"""Deterministic extraction of code/data artifact links, persistent IDs, and DAS flags.

Consolidates and repurposes legacy ``data_availability_concern.py``,
``supplementary.py``, and ``compliance.py`` into reproduction-oriented
:class:`manusift_primitives.schemas.ArtifactLink` records with grounded
:class:`SourceAnchor` coordinates and fast-fail availability flags.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import unquote

from manusift_primitives.path_utils import existing_file_path
from manusift_primitives.schemas import ArtifactLink, SourceAnchor

from ..contracts import ParsedDoc, TextBlock

_URL_RE = re.compile(r"https?://[^\s<>\"'{}\[\]]+", re.IGNORECASE)
_DOI_RE = re.compile(r"\b(10\.\d{4,9}/[^\s,;}\[\]\"'<>]+)", re.IGNORECASE)
_ARXIV_RE = re.compile(r"\barXiv\s*[:]\s*(\d{4}\.\d{4,5}(?:v\d+)?|[a-z\-]+/\d{7})\b", re.IGNORECASE)
_ARXIV_URL_ID_RE = re.compile(
    r"^https?://(?:(?:www|export)\.)?arxiv\.org/(?:abs|pdf)/"
    r"(\d{4}\.\d{4,5}(?:v\d+)?|[a-z\-]+/\d{7}(?:v\d+)?)(?:\.pdf)?/?$",
    re.IGNORECASE,
)
_ARXIV_TOKEN_ID_RE = re.compile(
    r"^arxiv:(\d{4}\.\d{4,5}(?:v\d+)?|[a-z\-]+/\d{7}(?:v\d+)?)$",
    re.IGNORECASE,
)
_DOI_URL_ID_RE = re.compile(
    r"^https?://(?:dx\.)?doi\.org/(10\.\d{4,9}/\S+?)/?$",
    re.IGNORECASE,
)
_WRAPPED_URL_RE = re.compile(
    r"(https?://[^\s<>\"'{}\[\]]+)[ \t]*\r?\n[ \t]*([^\s<>\"'{}\[\]]+)",
    re.IGNORECASE,
)
_WRAPPED_DOI_RE = re.compile(
    r"(?<![A-Za-z0-9/])(10\.\d{4,9}/[^\s,;}\[\]\"'<>]*)[ \t]*\r?\n[ \t]*([^\s,;}\[\]\"'<>]+)",
    re.IGNORECASE,
)
_TRAILING_URL_CONT_RE = re.compile(r"(https?://[^\s<>\"'{}\[\]]+)$", re.IGNORECASE)
_TRAILING_DOI_CONT_RE = re.compile(
    r"(?<![A-Za-z0-9/])(10\.\d{4,9}/[^\s,;}\[\]\"'<>]*)$",
    re.IGNORECASE,
)
_BRACKET_PAIRS: tuple[tuple[str, str], ...] = (("(", ")"), ("[", "]"), ("{", "}"))
_PROSE_STOPWORDS: frozenset[str] = frozenset(
    {
        "and",
        "or",
        "for",
        "with",
        "from",
        "that",
        "which",
        "where",
        "when",
        "while",
        "into",
        "onto",
        "upon",
        "within",
        "without",
        "using",
        "via",
        "under",
        "over",
        "between",
        "through",
        "during",
        "before",
        "after",
        "is",
        "are",
        "was",
        "were",
        "be",
        "been",
        "has",
        "have",
        "had",
        "but",
        "nor",
        "yet",
        "so",
    }
)
_OWNER_REPO_HOSTS: frozenset[str] = frozenset(
    {"github.com", "www.github.com", "gitlab.com", "www.gitlab.com", "bitbucket.org"}
)
_DOI_HOSTS: frozenset[str] = frozenset({"doi.org", "dx.doi.org", "www.doi.org"})
_ARXIV_HOSTS: frozenset[str] = frozenset({"arxiv.org", "www.arxiv.org", "export.arxiv.org"})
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


def _clean_target(raw: str) -> str:
    """Strip trailing sentence punctuation and unbalanced closing brackets."""
    cleaned = raw.strip()
    while cleaned:
        if cleaned[-1] in ".,;:":
            cleaned = cleaned[:-1]
            continue
        stripped_bracket = False
        for opener, closer in _BRACKET_PAIRS:
            if cleaned.endswith(closer) and cleaned.count(closer) > cleaned.count(opener):
                cleaned = cleaned[:-1]
                stripped_bracket = True
                break
        if not stripped_bracket:
            break
    return cleaned


def _is_continuation_token(
    token: str,
    *,
    after_hyphen: bool,
    has_trailing_words: bool,
) -> bool:
    """Return True if ``token`` looks like a wrapped URL/DOI continuation rather than prose."""
    core = _clean_target(token)
    if not core:
        return False
    low = core.lower()
    if low.startswith(("http://", "https://", "ftp://", "mailto:", "arxiv:", "doi:", "www.")):
        return False
    if has_trailing_words and low in _PROSE_STOPWORDS:
        return False
    if after_hyphen:
        return bool(core[0].islower() or core[0].isdigit())
    if not (core[0].isalnum() or core[0] in "_~%(@"):
        return False
    return not (core[0].isupper() and bool(re.fullmatch(r"[A-Z][a-z]*", core)))


def _trailing_continuable_kind(text: str) -> tuple[bool, bool]:
    """Return ``(is_continuable, after_hyphen)`` if ``text`` ends with an incomplete URL/DOI."""
    stripped = text.rstrip()
    if not stripped:
        return False, False
    for pattern, seps in ((_TRAILING_URL_CONT_RE, "/?=&~#%"), (_TRAILING_DOI_CONT_RE, "/")):
        match = pattern.search(stripped)
        if not match:
            continue
        prefix = match.group(1)
        if prefix[-1] in seps:
            return True, False
        if len(prefix) >= 2 and prefix[-1] == "-" and prefix[-2].isalnum():
            return True, True
    return False, False


def _has_trailing_words_on_line(buf: str, pos: int) -> bool:
    nl = buf.find("\n", pos)
    tail = buf[pos:] if nl == -1 else buf[pos:nl]
    return bool(re.match(r"^[ \t]+\S", tail))


def _rejoin_wrapped_urls_and_dois(text: str) -> str:
    """Rejoin URLs and DOIs wrapped across line breaks inside a single text block."""
    if "\n" not in text and "\r" not in text:
        return text
    cur = re.sub(r"[\u00ad\u200b]+(?=\r?\n)", "", text)
    for _ in range(16):
        prev = cur
        for pattern, seps in ((_WRAPPED_URL_RE, "/?=&~#%"), (_WRAPPED_DOI_RE, "/")):

            def _sub(m: re.Match[str], _buf: str = cur, _seps: str = seps) -> str:
                prefix, next_tok = m.group(1), m.group(2)
                ends_sep = prefix[-1] in _seps
                ends_hyph = len(prefix) >= 2 and prefix[-1] == "-" and prefix[-2].isalnum()
                if not (ends_sep or ends_hyph):
                    return m.group(0)
                if _is_continuation_token(
                    next_tok,
                    after_hyphen=ends_hyph,
                    has_trailing_words=_has_trailing_words_on_line(_buf, m.end()),
                ):
                    return f"{prefix}{next_tok}"
                return m.group(0)

            cur = pattern.sub(_sub, cur)
        if cur == prev:
            break
    return cur


def _prepare_blocks_with_url_rejoin(
    blocks: Sequence[TextBlock],
) -> list[tuple[int, tuple[float, float, float, float] | None, str]]:
    """Rejoin wrapped URLs/DOIs within each block and across consecutive same-page blocks."""
    prepared: list[tuple[int, tuple[float, float, float, float] | None, str]] = []
    for blk in blocks:
        raw_txt = blk.text or ""
        if not raw_txt.strip():
            continue
        pg = int(blk.page)
        bb = (
            (float(blk.bbox[0]), float(blk.bbox[1]), float(blk.bbox[2]), float(blk.bbox[3]))
            if blk.bbox and len(blk.bbox) == 4
            else None
        )
        txt = _rejoin_wrapped_urls_and_dois(raw_txt)

        if prepared and prepared[-1][0] == pg:
            prev_pg, prev_bb, prev_txt = prepared[-1]
            rem = txt.lstrip()
            absorbed = False
            while rem:
                continuable, after_hyph = _trailing_continuable_kind(prev_txt)
                if not continuable:
                    break
                m_tok = re.match(r"^(\S+)(.*)$", rem, re.DOTALL)
                if not m_tok:
                    break
                first_tok, after_tok = m_tok.group(1), m_tok.group(2)
                if not _is_continuation_token(
                    first_tok,
                    after_hyphen=after_hyph,
                    has_trailing_words=_has_trailing_words_on_line(after_tok, 0),
                ):
                    break
                prev_txt = f"{prev_txt.rstrip()}{first_tok}"
                rem = after_tok.lstrip()
                absorbed = True

            if absorbed:
                if not rem:
                    merged_bb = (
                        (
                            min(prev_bb[0], bb[0]),
                            min(prev_bb[1], bb[1]),
                            max(prev_bb[2], bb[2]),
                            max(prev_bb[3], bb[3]),
                        )
                        if prev_bb is not None and bb is not None
                        else (prev_bb or bb)
                    )
                    prepared[-1] = (prev_pg, merged_bb, prev_txt)
                    continue
                prepared[-1] = (prev_pg, prev_bb, prev_txt)
                txt = _rejoin_wrapped_urls_and_dois(rem)

        prepared.append((pg, bb, txt))
    return prepared


def _canonical_keys_for_target(cleaned: str) -> set[str]:
    """Compute case-insensitive canonical dedup keys for URL, arXiv, and DOI targets."""
    low = cleaned.lower()
    keys: set[str] = {low}
    if low.startswith(("http://", "https://")):
        norm_url = re.sub(r"^https?://", "", cleaned, flags=re.IGNORECASE).rstrip("/").lower()
        if norm_url:
            keys.add(f"url:{norm_url}")
    m_ax = _ARXIV_URL_ID_RE.match(cleaned) or _ARXIV_TOKEN_ID_RE.match(cleaned)
    if m_ax:
        aid = m_ax.group(1).lower()
        keys.add(f"arxiv:{aid}")
        keys.add(f"arxiv_base:{re.sub(r'v\d+$', '', aid)}")
    m_doi = _DOI_URL_ID_RE.match(cleaned)
    if m_doi:
        raw_d = _clean_target(m_doi.group(1))
        unq_d = _clean_target(unquote(raw_d))
        if raw_d:
            keys.add(f"doi:{raw_d.lower()}")
        if unq_d:
            keys.add(f"doi:{unq_d.lower()}")
    return keys


def _strip_url_scheme_lower(url_or_path: str) -> str | None:
    stripped = url_or_path.strip()
    if not stripped.lower().startswith(("http://", "https://")):
        return None
    return re.sub(r"^https?://", "", stripped, flags=re.IGNORECASE).lower()


def _suppress_truncated_prefix_stubs(links: list[ArtifactLink]) -> list[ArtifactLink]:
    """Drop bare host/prefix URL stubs when a strictly longer matching URL exists on that page."""
    by_page: dict[int | None, list[str]] = {}
    for lk in links:
        ns = _strip_url_scheme_lower(lk.url_or_path)
        if ns is not None:
            by_page.setdefault(lk.anchor.page, []).append(ns)

    def _is_stub(lk: ArtifactLink) -> bool:
        raw = _strip_url_scheme_lower(lk.url_or_path)
        if raw is None:
            return False
        base = raw.rstrip("/")
        if not base:
            return True
        peers = by_page.get(lk.anchor.page) or ()
        parts = base.split("/")
        host, path_parts = parts[0], parts[1:]
        if (
            not path_parts
            or (host in _OWNER_REPO_HOSTS and len(path_parts) == 1)
            or (host in _DOI_HOSTS and len(path_parts) == 1)
            or (host in _ARXIV_HOSTS and path_parts in (["abs"], ["pdf"]))
        ):
            prefix = f"{base}/"
            return any(u.rstrip("/") != base and u.startswith(prefix) for u in peers)
        if raw[-1] in "/?=&~#%-":
            return any(len(u.rstrip("/")) > len(base) and u.startswith(raw) for u in peers)
        return False

    return [lk for lk in links if not _is_stub(lk)]


def extract_artifact_links(doc: ParsedDoc) -> dict[str, Any]:
    """Extract all code/data links, persistent IDs, PDF attachments, and DAS flags from ``doc``."""
    meta = doc.metadata or {}
    source_kind = str(meta.get("source_kind") or "pdf")
    source_path = str(doc.source_path or "")

    links: list[ArtifactLink] = []
    seen_keys: set[str] = set()
    seen_embedded_dois: set[str] = set()

    def _add_link(
        kind: str,
        target: str,
        label: str,
        *,
        page: int | None = None,
        bbox: tuple[float, float, float, float] | None = None,
        excerpt: str = "",
    ) -> None:
        cleaned = _clean_target(target)
        if not cleaned:
            return
        cand_keys = _canonical_keys_for_target(cleaned)
        if cand_keys & seen_keys:
            return
        seen_keys.update(cand_keys)
        if cleaned.lower().startswith(("http://", "https://")):
            for dm in _DOI_RE.finditer(unquote(cleaned)):
                emb = _clean_target(dm.group(1)).lower()
                if emb:
                    seen_embedded_dois.add(emb)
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

    def _add_doi(
        raw_doi: str, *, page: int | None, bbox: tuple[float, float, float, float] | None, ex: str
    ) -> None:
        doi = _clean_target(raw_doi)
        if not doi:
            return
        norm_doi = _clean_target(unquote(doi)).lower()
        if f"doi:{norm_doi}" in seen_keys or norm_doi in seen_embedded_dois:
            return
        doi_url = f"https://doi.org/{doi}"
        kind, label = _classify_url_kind(doi_url)
        _add_link(kind, doi_url, label, page=page, bbox=bbox, excerpt=ex)

    # 1. Ingest authoritative PDF /URI annotations first for exact bboxes and visible anchor text.
    for raw_ann in meta.get("pdf_uri_links") or ():
        if not isinstance(raw_ann, Mapping):
            continue
        ann_uri = _clean_target(str(raw_ann.get("uri") or ""))
        if not ann_uri.lower().startswith(("http://", "https://")):
            continue
        ann_page = int(raw_ann["page"]) if raw_ann.get("page") is not None else 0
        raw_bbox = raw_ann.get("bbox")
        ann_bbox = (
            (float(raw_bbox[0]), float(raw_bbox[1]), float(raw_bbox[2]), float(raw_bbox[3]))
            if isinstance(raw_bbox, (list, tuple)) and len(raw_bbox) == 4
            else None
        )
        anchor_text = str(raw_ann.get("anchor_text") or "").strip()
        kind, label = _classify_url_kind(ann_uri)
        _add_link(
            kind, ann_uri, label, page=ann_page, bbox=ann_bbox, excerpt=anchor_text or ann_uri
        )

    # 2. Scan body text blocks after intra-block and same-page cross-block URL/DOI rejoin.
    blocks = list(doc.text_blocks or [])
    for pg, bb, txt in _prepare_blocks_with_url_rejoin(blocks):
        for m in _URL_RE.finditer(txt):
            url = _clean_target(m.group(0))
            if url:
                kind, label = _classify_url_kind(url)
                _add_link(
                    kind, url, label, page=pg, bbox=bb, excerpt=_snippet(txt, m.start(), m.end())
                )

        for m in _DOI_RE.finditer(txt):
            _add_doi(m.group(1), page=pg, bbox=bb, ex=_snippet(txt, m.start(), m.end()))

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

    # 3. Include explicit LaTeX/JATS metadata URLs/DOIs if not already seen.
    for u in meta.get("urls") or ():
        u_clean = _clean_target(str(u))
        if u_clean:
            kind, label = _classify_url_kind(u_clean)
            _add_link(kind, u_clean, label, page=0, excerpt="latex_metadata_url")
    for d in meta.get("dois") or ():
        _add_doi(str(d), page=0, bbox=None, ex="latex_metadata_doi")

    attachments = _read_pdf_embedded_attachments(source_path)
    for att in attachments:
        _add_link(
            "pdf_embedded_attachment",
            str(att["name"]),
            f"PDF attachment ({att['size_bytes']} B)",
            page=0,
            excerpt=f"embedded attachment: {att['name']}",
        )

    # 4. Suppress truncated prefix stubs superseded by a strictly longer URL on the same page.
    links = _suppress_truncated_prefix_stubs(links)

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
