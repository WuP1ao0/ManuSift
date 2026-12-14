"""PDF metadata + structure + XMP + peer-review timeline forensics detector (P0.1).

Inspects raw PDF ``/Info`` dictionary, XMP XML metadata packet (including
``xmpMM:History`` / ``stEvt:softwareAgent``), incremental-save ``%%EOF``
revision count, xref JavaScript/launch actions (token-boundary matched),
embedded files, and manuscript peer-review dates (Received / Revised /
Accepted / Published).
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from ..contracts import Finding, ParsedDoc
from ..path_utils import existing_file_path
from ..runtime_cache import get_pdf_raw_bytes, open_shared_pdf
from .base import DetectorResult


# Known paper-mill generator strings. Standalone publisher libraries like
# iText / iTextPDF (used heavily by Elsevier, Springer, etc.) are NOT flagged.
_SUSPICIOUS_PRODUCERS = {
    "cvbuilder",
    "paper-factory",
    "academic-template",
    "sci-paper-generator",
}

# Image-editing / graphic-design tools that indicate post-export manipulation
# when found in XMP history or XMP CreatorTool/Producer.
_IMAGE_EDITOR_TOOLS = (
    "photoshop",
    "illustrator",
    "gimp",
    "coreldraw",
    "biorender",
)

# Token-boundary regex for real PDF JS / Launch / SubmitForm actions (zero FP
# on benign dictionary keys such as /JSFontTable or /LaunchDate).
_JS_ACTION_RE = re.compile(
    r"/(?:JS|JavaScript|Launch|SubmitForm)(?![A-Za-z0-9_])"
)

_EOF_RE = re.compile(rb"(?:^|[\r\n])\s*%%EOF\b")

# Article types legitimately exempt from the <= 2 day peer-review turnaround flag.
_NON_ORIGINAL_ARTICLE_RE = re.compile(
    r"\b(?:editorial|letter\s+to\s+the\s+editor|corrigendum|erratum|"
    r"commentary|book\s+review|news\s+and\s+views|retraction\s+note|"
    r"expression\s+of\s+concern|author\s+correction|publisher\s+correction|"
    r"reply\s+to\s+comment|invited\s+commentary)\b",
    re.IGNORECASE,
)

_MONTH_MAP = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

_DATE_TOKEN_PAT = (
    r"(?:"
    r"\d{4}[-/]\d{1,2}[-/]\d{1,2}"
    r"|\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+\d{4}"
    r"|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4}"
    r")"
)

_TIMELINE_LABEL_PATTERNS: dict[str, re.Pattern[str]] = {
    "received": re.compile(
        r"\b(?:date\s+)?received(?:\s+in\s+final\s+form)?\s*[:\s]\s*(" + _DATE_TOKEN_PAT + r")",
        re.IGNORECASE,
    ),
    "revised": re.compile(
        r"\b(?:date\s+)?revised\s*[:\s]\s*(" + _DATE_TOKEN_PAT + r")",
        re.IGNORECASE,
    ),
    "accepted": re.compile(
        r"\b(?:date\s+)?accepted(?:\s+for\s+publication)?\s*[:\s]\s*(" + _DATE_TOKEN_PAT + r")",
        re.IGNORECASE,
    ),
    "published": re.compile(
        r"\bpublished(?:\s+online)?\s*[:\s]\s*(" + _DATE_TOKEN_PAT + r")",
        re.IGNORECASE,
    ),
}


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    if ":" in tag:
        return tag.rsplit(":", 1)[1]
    return tag


def _parse_xmp_xml(xml_text: str) -> dict[str, Any]:
    """Parse XMP XML into structured fields including ``xmpMM:History``."""
    out: dict[str, Any] = {
        "creator_tool": "",
        "producer": "",
        "create_date": "",
        "modify_date": "",
        "history": [],
    }
    if not xml_text or "<" not in xml_text:
        return out
    # Trim any xpacket processing instruction wrapper if malformed around XML.
    start = xml_text.find("<x:xmpmeta")
    if start == -1:
        start = xml_text.find("<rdf:RDF")
    end = xml_text.rfind("</x:xmpmeta>")
    if end != -1:
        end += len("</x:xmpmeta>")
    else:
        end = xml_text.rfind("</rdf:RDF>")
        if end != -1:
            end += len("</rdf:RDF>")
    snippet = xml_text[start:end] if (start != -1 and end > start) else xml_text

    try:
        root = ET.fromstring(snippet)
    except ET.ParseError:
        # Regex fallback for malformed/partial XMP packets
        for field, pat in (
            ("creator_tool", r"(?:xmp:)?CreatorTool[=>\"'\s]+([^<\"'\n]+)"),
            ("producer", r"(?:pdf:)?Producer[=>\"'\s]+([^<\"'\n]+)"),
            ("create_date", r"(?:xmp:)?CreateDate[=>\"'\s]+([^<\"'\n]+)"),
            ("modify_date", r"(?:xmp:)?ModifyDate[=>\"'\s]+([^<\"'\n]+)"),
        ):
            m = re.search(pat, xml_text, re.IGNORECASE)
            if m:
                out[field] = m.group(1).strip()
        for m in re.finditer(
            r"(?:stEvt:)?softwareAgent\s*=\s*[\"']([^\"']+)[\"']|"
            r"<(?:stEvt:)?softwareAgent[^>]*>([^<]+)</(?:stEvt:)?softwareAgent>",
            xml_text,
            re.IGNORECASE,
        ):
            agent = (m.group(1) or m.group(2) or "").strip()
            if agent:
                out["history"].append({"softwareAgent": agent, "action": "", "when": ""})
        return out

    def _assign(key: str, val: str) -> None:
        v = val.strip()
        if v and not out[key]:
            out[key] = v

    for elem in root.iter():
        lname = _local_name(elem.tag)
        # Check XML attributes on rdf:Description or any node
        for attr_k, attr_v in elem.attrib.items():
            aname = _local_name(attr_k)
            if aname == "CreatorTool":
                _assign("creator_tool", attr_v)
            elif aname == "Producer":
                _assign("producer", attr_v)
            elif aname == "CreateDate":
                _assign("create_date", attr_v)
            elif aname == "ModifyDate":
                _assign("modify_date", attr_v)

        # Check child element text
        text_val = (elem.text or "").strip()
        if lname == "CreatorTool" and text_val:
            _assign("creator_tool", text_val)
        elif lname == "Producer" and text_val:
            _assign("producer", text_val)
        elif lname == "CreateDate" and text_val:
            _assign("create_date", text_val)
        elif lname == "ModifyDate" and text_val:
            _assign("modify_date", text_val)
        elif lname == "History":
            for li in elem.iter():
                if _local_name(li.tag) != "li":
                    continue
                entry: dict[str, str] = {"softwareAgent": "", "action": "", "when": ""}
                for ak, av in li.attrib.items():
                    an = _local_name(ak)
                    if an in entry and av.strip():
                        entry[an] = av.strip()
                for child in li:
                    cn = _local_name(child.tag)
                    if cn in entry and (child.text or "").strip():
                        entry[cn] = (child.text or "").strip()
                if any(entry.values()):
                    out["history"].append(entry)

    return out


def _read_pdf_metadata(path: str | None) -> dict[str, Any]:
    """Extract the ``/Info`` dictionary and parsed XMP packet from the PDF."""
    p = existing_file_path(path)
    if p is None:
        return {}
    try:
        pikepdf = __import__("pikepdf")
    except ImportError:
        return {}
    try:
        with pikepdf.open(p) as pdf:
            info = dict(pdf.docinfo or {})
            xmp_raw: str | None = None
            try:
                if "/Metadata" in pdf.Root:
                    xmp_raw = bytes(pdf.Root.Metadata.read_bytes()).decode(
                        "utf-8", errors="replace"
                    )
            except Exception:  # noqa: BLE001
                xmp_raw = None
            if not xmp_raw:
                try:
                    with pdf.open_metadata() as meta:
                        xmp_raw = str(meta)
                except Exception:  # noqa: BLE001
                    xmp_raw = None
            xmp_parsed = _parse_xmp_xml(xmp_raw) if xmp_raw else {}
            return {
                "info": info,
                "xmp_present": bool(xmp_raw),
                "xmp": xmp_parsed,
            }
    except Exception:  # noqa: BLE001
        return {}


def _parse_pdf_date(s: Any) -> datetime | None:
    """Parse a PDF date string (``D:YYYYMMDDhhmmss``) or ISO-8601 XMP date."""
    if s is None:
        return None
    raw = str(s).strip()
    if not raw:
        return None
    # ISO-8601 (XMP: 2024-05-10T14:22:01+02:00 or 2024-05-10)
    iso_m = re.match(r"^(\d{4})-(\d{2})-(\d{2})(?:[T\s](\d{2}):(\d{2})(?::(\d{2}))?)?", raw)
    if iso_m:
        try:
            y, mo, d = int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3))
            hh = int(iso_m.group(4) or 0)
            mm = int(iso_m.group(5) or 0)
            ss = int(iso_m.group(6) or 0)
            return datetime(y, mo, d, hh, mm, ss)
        except ValueError:
            return None
    if raw.startswith("D:"):
        raw = raw[2:]
    for sep in ("+", "-", "Z", "z"):
        idx = raw.find(sep)
        if idx >= 8:
            raw = raw[:idx]
            break
    digits = "".join(ch for ch in raw if ch.isdigit())
    for length, fmt in ((14, "%Y%m%d%H%M%S"), (12, "%Y%m%d%H%M"), (8, "%Y%m%d")):
        if len(digits) >= length:
            try:
                return datetime.strptime(digits[:length], fmt)
            except ValueError:
                continue
    return None


def _parse_human_date(token: str) -> datetime | None:
    """Parse manuscript editorial dates (ISO, '10 May 2025', 'May 10, 2025')."""
    s = token.strip().rstrip(".")
    # ISO: YYYY-MM-DD or YYYY/MM/DD
    m = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$", s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    # DD Month YYYY
    m = re.match(r"^(\d{1,2})\s+([A-Za-z]{3,9})\.?,?\s+(\d{4})$", s)
    if m:
        mo = _MONTH_MAP.get(m.group(2).lower())
        if mo:
            try:
                return datetime(int(m.group(3)), mo, int(m.group(1)))
            except ValueError:
                return None
    # Month DD, YYYY
    m = re.match(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})$", s)
    if m:
        mo = _MONTH_MAP.get(m.group(1).lower())
        if mo:
            try:
                return datetime(int(m.group(3)), mo, int(m.group(2)))
            except ValueError:
                return None
    return None


def _extract_peer_review_dates(doc: ParsedDoc) -> dict[str, datetime]:
    """Parse Received / Revised / Accepted / Published dates from front & back matter."""
    if not doc.text_blocks:
        return {}
    max_page = max(int(getattr(b, "page", 0)) for b in doc.text_blocks)
    relevant_text = "\n".join(
        getattr(b, "text", "") or ""
        for b in doc.text_blocks
        if int(getattr(b, "page", 0)) <= 1
        or int(getattr(b, "page", 0)) >= max(0, max_page - 1)
    )
    dates: dict[str, datetime] = {}
    for label, pat in _TIMELINE_LABEL_PATTERNS.items():
        m = pat.search(relevant_text)
        if m:
            dt = _parse_human_date(m.group(1))
            if dt is not None:
                dates[label] = dt
    return dates


def _is_non_original_article(doc: ParsedDoc) -> bool:
    """Detect Editorials, Letters, Corrigenda, Commentaries, etc."""
    meta = doc.metadata or {}
    title = str(meta.get("title") or meta.get("Title") or "")
    front = "\n".join(
        getattr(b, "text", "") or ""
        for b in doc.text_blocks
        if int(getattr(b, "page", 0)) == 0
    )[:1500]
    return bool(_NON_ORIGINAL_ARTICLE_RE.search(title + "\n" + front))


def _tool_tokens(s: str) -> set[str]:
    """Normalize a PDF tool string to significant brand/tool tokens."""
    low = s.lower()
    # Map common TeX / Adobe variants to shared family tokens so harmless
    # /Info vs XMP variants don't trigger false discrepancies.
    if any(k in low for k in ("tex", "latex", "dvips", "hyperref", "xetex", "luatex")):
        return {"tex"}
    toks = {
        t
        for t in re.findall(r"[a-z]{3,}", low)
        if t not in {"pdf", "inc", "corp", "adobe", "library", "writer", "for", "with", "the", "version"}
    }
    return toks


def _count_eof_bytes(data: bytes) -> int:
    """Fast O(n) C-memchr %%EOF counter (~0.2ms on 10MB vs ~130ms regex backtracking)."""
    if not data:
        return 0
    count = 0
    pos = 0
    n = len(data)
    while True:
        idx = data.find(b"%%EOF", pos)
        if idx < 0:
            break
        # Verify start-of-line (ignoring horizontal whitespace) and word boundary after %%EOF
        end = idx + 5
        after_ok = end >= n or not (48 <= data[end] <= 57 or 65 <= data[end] <= 90 or 97 <= data[end] <= 122 or data[end] == 95)
        if after_ok:
            j = idx - 1
            while j >= 0 and data[j] in (32, 9):
                j -= 1
            if j < 0 or data[j] in (10, 13):
                count += 1
        pos = end
    return count


def _count_eof_revisions(path: str | None) -> int:
    p = existing_file_path(path)
    if p is None:
        return 0
    try:
        with p.open("rb") as fh:
            data = fh.read()
        return _count_eof_bytes(data)
    except OSError:
        return 0


def _read_pdf_structure(
    path: str | None, *, pdf_doc: Any | None = None, raw_bytes: bytes | None = None
) -> dict[str, Any]:
    """Read fonts, JS/launch actions, embedded files, %%EOF revisions, and XMP using shared fitz handle."""
    p = existing_file_path(path)
    if p is None and pdf_doc is None and not raw_bytes:
        return {}
    if raw_bytes is None:
        if p is not None:
            try:
                raw_bytes = p.read_bytes()
            except OSError:
                raw_bytes = b""
        else:
            raw_bytes = b""
    eof_count = _count_eof_bytes(raw_bytes) if raw_bytes else 0
    # Fast byte pre-check: require exact JS/Launch/SubmitForm/EmbeddedFile token boundary
    # (never trigger full xref scan on routine /OpenAction or /JSFontTable!).
    has_action_marker = bool(
        raw_bytes
        and re.search(
            rb"/(?:JavaScript|JS|Launch|SubmitForm|EmbeddedFile)(?![A-Za-z0-9_])",
            raw_bytes,
        )
    )
    try:
        import pymupdf as fitz
    except ImportError:
        return {"eof_count": eof_count}

    owned = False
    doc = pdf_doc
    if doc is None:
        if p is None:
            return {"eof_count": eof_count}
        try:
            doc = fitz.open(str(p))
            owned = True
        except Exception:  # noqa: BLE001
            return {"eof_count": eof_count}

    fonts: set[str] = set()
    js_actions: list[str] = []
    embedded_files: list[str] = []
    xmp_fallback = ""
    info_dict: dict[str, Any] = {}
    try:
        raw_meta = doc.metadata or {}
        key_map = {
            "title": "/Title",
            "author": "/Author",
            "subject": "/Subject",
            "keywords": "/Keywords",
            "creator": "/Creator",
            "producer": "/Producer",
            "creationDate": "/CreationDate",
            "modDate": "/ModDate",
        }
        for fk, pk in key_map.items():
            val = raw_meta.get(fk)
            if val is not None and str(val) != "":
                info_dict[pk] = str(val)
        try:
            xmp_fallback = doc.get_xml_metadata() or ""
        except Exception:  # noqa: BLE001
            xmp_fallback = ""
        for i in range(min(len(doc), 8)):
            page = doc[i]
            for font in page.get_fonts(full=False):
                if len(font) >= 4 and font[3]:
                    fonts.add(font[3])
            if getattr(page, "first_link", None) is not None:
                for link in page.get_links():
                    if link.get("kind") == fitz.LINK_LAUNCH:
                        js_actions.append(f"page {i + 1}: LINK_LAUNCH")
        if has_action_marker:
            for xref in range(1, doc.xref_length()):
                try:
                    obj = doc.xref_object(xref)
                except Exception:  # noqa: BLE001
                    continue
                if not obj:
                    continue
                for m in _JS_ACTION_RE.finditer(obj):
                    js_actions.append(f"xref {xref}: {m.group(0)}")
                if re.search(r"/EmbeddedFile(?![A-Za-z0-9_])", obj):
                    embedded_files.append(f"xref {xref}")
    finally:
        if owned:
            doc.close()
    return {
        "fonts": sorted(fonts),
        "js_actions": js_actions,
        "embedded_files": embedded_files,
        "eof_count": eof_count,
        "xmp_fallback": xmp_fallback,
        "fitz_info": info_dict,
    }


class PdfMetadataDetector:
    """Run metadata, XMP, structure, and peer-review timeline forensics."""

    name = "pdf_metadata"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        findings: list[Finding] = []
        path = doc.source_path
        raw_bytes = get_pdf_raw_bytes(doc)
        with open_shared_pdf(doc) as shared_pdf:
            structure = _read_pdf_structure(path, pdf_doc=shared_pdf, raw_bytes=raw_bytes)
        info = structure.get("fitz_info") or {}
        xmp_raw = structure.get("xmp_fallback") or ""
        xmp: dict[str, Any] = _parse_xmp_xml(xmp_raw) if xmp_raw else {}
        meta: dict[str, Any] = {}
        if not info and not xmp and path:
            meta = _read_pdf_metadata(path)
            info = meta.get("info", {})
            xmp = meta.get("xmp") or {}

        now = datetime.now()
        future_cutoff = now + timedelta(days=7)

        # ---- /Title RETRACTED stamp ----
        title_value = str(info.get("/Title", "") or "")
        if title_value.strip().upper().startswith("RETRACTED"):
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="high",
                    title=(
                        "PDF /Title field starts with "
                        "'RETRACTED:' -- the paper has "
                        "been officially retracted by the "
                        "publisher (Frontiers stamping convention)"
                    ),
                    location=path or "<no path>",
                    evidence=json.dumps({"title": title_value[:200]}),
                )
            )

        info_creation: datetime | None = None
        info_mod: datetime | None = None
        info_producer_raw = ""
        info_creator_raw = ""

        # ---- /Info dictionary checks ----
        if path and not info and meta:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium",
                    title="PDF has no /Info dictionary (metadata stripped or absent)",
                    location=path or "<no path>",
                    evidence=json.dumps({"info_empty": True}),
                )
            )
        elif info:
            info_creation = _parse_pdf_date(info.get("/CreationDate"))
            info_mod = _parse_pdf_date(info.get("/ModDate"))
            if info_creation and info_mod:
                if info_mod < info_creation:
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity="high",
                            title="PDF modification date is earlier than creation date",
                            location=path or "<no path>",
                            evidence=json.dumps(
                                {
                                    "creation": str(info_creation),
                                    "mod": str(info_mod),
                                }
                            ),
                        )
                    )
                elif info_mod - info_creation > timedelta(days=365):
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity="low",
                            title="PDF modification date is more than 1 year after creation date",
                            location=path or "<no path>",
                            evidence=json.dumps(
                                {
                                    "creation": str(info_creation),
                                    "mod": str(info_mod),
                                }
                            ),
                        )
                    )

            # Future-date check (mod_date > now + 7 days or creation_date > now + 7 days)
            if (info_mod and info_mod > future_cutoff) or (
                info_creation and info_creation > future_cutoff
            ):
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="high",
                        title="PDF metadata timestamp is in the future",
                        location=path or "<no path>",
                        evidence=json.dumps(
                            {
                                "creation": str(info_creation) if info_creation else None,
                                "mod": str(info_mod) if info_mod else None,
                                "now": now.isoformat(timespec="seconds"),
                            }
                        ),
                    )
                )

            info_producer_raw = str(info.get("/Producer") or "")
            info_creator_raw = str(info.get("/Creator") or "")
            producer = info_producer_raw.lower()
            creator = info_creator_raw.lower()
            suspicious = [
                s
                for s in _SUSPICIOUS_PRODUCERS
                if s in producer or s in creator
            ]
            if suspicious:
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="medium",
                        title=(
                            "PDF producer/creator name matches known "
                            f"paper-mill tools ({suspicious})"
                        ),
                        location=path or "<no path>",
                        evidence=json.dumps(
                            {
                                "producer": info_producer_raw,
                                "creator": info_creator_raw,
                                "matches": suspicious,
                            }
                        ),
                    )
                )

            # Empty /Author check (handles pikepdf.String("") properly)
            author_val = str(info.get("/Author") or "").strip()
            if not author_val:
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="low",
                        title="PDF has no /Author field",
                        location=path or "<no path>",
                        evidence=json.dumps({"author_empty": True}),
                    )
                )

            subject = str(info.get("/Subject") or "")
            if len(subject) >= 80 and (
                "pdftex" in producer
                or "miktex" in producer
                or "latex" in creator
            ):
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="low",
                        title=(
                            "PDF /Subject holds abstract-length text under a "
                            "TeX producer (re-export / non-journal pipeline signal)"
                        ),
                        location=path or "<no path>",
                        evidence=json.dumps(
                            {
                                "subject_len": len(subject),
                                "producer": info_producer_raw[:120],
                                "creator": info_creator_raw[:120],
                            }
                        ),
                    )
                )

        # ---- XMP XML forensics ----
        if xmp:
            xmp_creator = str(xmp.get("creator_tool") or "")
            xmp_producer = str(xmp.get("producer") or "")
            xmp_create_dt = _parse_pdf_date(xmp.get("create_date"))
            xmp_mod_dt = _parse_pdf_date(xmp.get("modify_date"))
            history: list[dict[str, str]] = list(xmp.get("history") or [])

            # XMP future-date check
            if (xmp_mod_dt and xmp_mod_dt > future_cutoff) or (
                xmp_create_dt and xmp_create_dt > future_cutoff
            ):
                if not any("future" in f.title.lower() for f in findings):
                    findings.append(
                        Finding.make(
                            trace_id=doc.trace_id,
                            detector=self.name,
                            severity="high",
                            title="PDF XMP timestamp is in the future",
                            location=path or "<no path>",
                            evidence=json.dumps(
                                {
                                    "xmp_create_date": xmp.get("create_date"),
                                    "xmp_modify_date": xmp.get("modify_date"),
                                }
                            ),
                        )
                    )

            # Image-editor touchups in xmpMM:History or XMP CreatorTool/Producer
            history_agents = [
                h.get("softwareAgent", "") for h in history if h.get("softwareAgent")
            ]
            history_editor_hits = sorted(
                {
                    tool
                    for agent in history_agents
                    for tool in _IMAGE_EDITOR_TOOLS
                    if tool in agent.lower()
                }
            )
            xmp_field_editor_hits = sorted(
                {
                    tool
                    for val in (xmp_creator, xmp_producer)
                    for tool in _IMAGE_EDITOR_TOOLS
                    if val and tool in val.lower()
                }
            )
            all_editor_hits = sorted(set(history_editor_hits) | set(xmp_field_editor_hits))
            if all_editor_hits:
                sev = "high" if history_editor_hits else "medium"
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity=sev,
                        title=(
                            f"PDF XMP metadata reveals image-editor touchup "
                            f"({', '.join(all_editor_hits)})"
                        ),
                        location=path or "<no path>",
                        evidence=json.dumps(
                            {
                                "check": "xmp_image_editor",
                                "matched_tools": all_editor_hits,
                                "xmp_creator_tool": xmp_creator,
                                "xmp_producer": xmp_producer,
                                "history_agents": history_agents[:10],
                            }
                        ),
                    )
                )

            # /Info vs XMP tool discrepancy
            tool_mismatches: list[dict[str, str]] = []
            if info_creator_raw and xmp_creator:
                t_info = _tool_tokens(info_creator_raw)
                t_xmp = _tool_tokens(xmp_creator)
                if t_info and t_xmp and not (t_info & t_xmp):
                    tool_mismatches.append(
                        {
                            "field": "Creator",
                            "info": info_creator_raw,
                            "xmp": xmp_creator,
                        }
                    )
            if info_producer_raw and xmp_producer:
                t_info = _tool_tokens(info_producer_raw)
                t_xmp = _tool_tokens(xmp_producer)
                if t_info and t_xmp and not (t_info & t_xmp):
                    tool_mismatches.append(
                        {
                            "field": "Producer",
                            "info": info_producer_raw,
                            "xmp": xmp_producer,
                        }
                    )
            if tool_mismatches:
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="medium",
                        title="PDF /Info and XMP metadata disagree on software tool",
                        location=path or "<no path>",
                        evidence=json.dumps(
                            {
                                "check": "info_xmp_tool_mismatch",
                                "mismatches": tool_mismatches,
                            }
                        ),
                    )
                )

            # /Info vs XMP date discrepancy (> 2 days difference)
            date_mismatches: list[dict[str, str]] = []
            if info_creation and xmp_create_dt and abs((info_creation - xmp_create_dt).days) > 2:
                date_mismatches.append(
                    {
                        "field": "CreateDate",
                        "info": info_creation.isoformat(),
                        "xmp": xmp_create_dt.isoformat(),
                    }
                )
            if info_mod and xmp_mod_dt and abs((info_mod - xmp_mod_dt).days) > 2:
                date_mismatches.append(
                    {
                        "field": "ModifyDate",
                        "info": info_mod.isoformat(),
                        "xmp": xmp_mod_dt.isoformat(),
                    }
                )
            if date_mismatches:
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="medium",
                        title="PDF /Info and XMP metadata disagree on timestamps",
                        location=path or "<no path>",
                        evidence=json.dumps(
                            {
                                "check": "info_xmp_date_mismatch",
                                "mismatches": date_mismatches,
                            }
                        ),
                    )
                )

        # ---- Incremental-save %%EOF revisions ----
        eof_count = int(structure.get("eof_count") or 0)
        if eof_count >= 4:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium" if eof_count >= 6 else "low",
                    title=(
                        f"PDF carries {eof_count} incremental-save %%EOF "
                        "revisions (post-export edits)"
                    ),
                    location=path or "<no path>",
                    evidence=json.dumps(
                        {
                            "check": "incremental_eof_revisions",
                            "eof_count": eof_count,
                        }
                    ),
                )
            )

        # ---- Implausible peer-review timeline check ----
        pr_dates = _extract_peer_review_dates(doc)
        received = pr_dates.get("received")
        revised = pr_dates.get("revised")
        accepted = pr_dates.get("accepted")
        published = pr_dates.get("published")
        if received and accepted:
            delta_days = (accepted - received).days
            if delta_days < 0:
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="high",
                        title=(
                            "Implausible peer-review timeline: Accepted date "
                            f"({accepted.date()}) precedes Received date ({received.date()})"
                        ),
                        location="front-matter",
                        evidence=json.dumps(
                            {
                                "check": "peer_review_timeline_inverted",
                                "received": received.date().isoformat(),
                                "accepted": accepted.date().isoformat(),
                                "revised": revised.date().isoformat() if revised else None,
                                "published": published.date().isoformat() if published else None,
                                "delta_days": delta_days,
                            }
                        ),
                    )
                )
            elif 0 <= delta_days <= 2 and not _is_non_original_article(doc):
                findings.append(
                    Finding.make(
                        trace_id=doc.trace_id,
                        detector=self.name,
                        severity="medium",
                        title=(
                            "Implausible peer-review timeline: accepted within "
                            f"{delta_days} day(s) of submission"
                        ),
                        location="front-matter",
                        evidence=json.dumps(
                            {
                                "check": "peer_review_timeline_ultra_fast",
                                "received": received.date().isoformat(),
                                "accepted": accepted.date().isoformat(),
                                "delta_days": delta_days,
                            }
                        ),
                    )
                )
        if received and revised and revised < received:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="high",
                    title=(
                        "Implausible peer-review timeline: Revised date "
                        f"({revised.date()}) precedes Received date ({received.date()})"
                    ),
                    location="front-matter",
                    evidence=json.dumps(
                        {
                            "check": "peer_review_revised_before_received",
                            "received": received.date().isoformat(),
                            "revised": revised.date().isoformat(),
                        }
                    ),
                )
            )

        # ---- Structure findings ----
        js = structure.get("js_actions", [])
        if js:
            sev = "high" if len(js) >= 3 else "medium"
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity=sev,
                    title=f"PDF contains {len(js)} JavaScript / launch action(s)",
                    location=path or "<no path>",
                    evidence=json.dumps({"actions": js[:10], "count": len(js)}),
                )
            )
        embedded = structure.get("embedded_files", [])
        if embedded:
            findings.append(
                Finding.make(
                    trace_id=doc.trace_id,
                    detector=self.name,
                    severity="medium",
                    title=f"PDF contains {len(embedded)} embedded file(s)",
                    location=path or "<no path>",
                    evidence=json.dumps({"files": embedded[:10], "count": len(embedded)}),
                )
            )
        return DetectorResult(
            detector=self.name, findings=findings, ok=True
        )
