"""Numeric-table extraction from manuscript text layers (pure stdlib + lazy PyMuPDF)."""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from manusift_primitives.path_utils import existing_file_path

from ..contracts import ExtractedTable, TextBlock

log = logging.getLogger(__name__)

MAX_ROWS_PER_TABLE = 2_000
MAX_COLS_PER_TABLE = 64
MAX_TOTAL_ROWS_EXTRACT = 10_000
MAX_TEXT_CHARS_EXTRACT = 5_000_000
MAX_SECONDS_EXTRACT = 2.0

_SAMPLE_SIZE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "n",
        re.compile(
            r"\b(?:n|N|sample\s*size|total\s*n|subjects)\s*[=:]\s*(\d{1,5})\b", re.IGNORECASE
        ),
    ),
)
_MEAN_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "mean",
        re.compile(
            r"\b(?:mean|average|avg)\s*(?:of|=|:|±)?\s*(?:[a-zA-Z\-]+?\s+)?(-?\d+\.\d{1,4})\b",
            re.IGNORECASE,
        ),
    ),
    ("mean", re.compile(r"\bM\s*(?:=|:|±)\s*(-?\d+\.\d{1,4})\b")),
)
_SD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "sd",
        re.compile(
            r"\b(?:SD|S\.D\.|SEM|S\.E\.M|SE|S\.E\.|std\.?\s*dev\.?)\s*[=:]?\s*(-?\d+\.\d{1,4})\b",
            re.IGNORECASE,
        ),
    ),
)
_PVALUE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "p_value",
        re.compile(
            r"\b(?:p|P|p[-\s]*value|significance)\s*(?:[<>]=?|=|is|was)\s*"
            r"(\.?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?)\b",
            re.IGNORECASE,
        ),
    ),
)
_PCT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("pct", re.compile(r"(-?\d+(?:\.\d+)?)\s*%")),
)
_NON_OUTCOME_PCT_AFTER_RE = re.compile(
    r"^\s*(?:CO\s*2|CO₂|O\s*2|O₂|N\s*2|FBS|FCS|BSA|CI\b|PBS|SDS|DMSO|"
    r"PFA|EtOH|ethanol|methanol|glycerol|sucrose|Triton|Tween|"
    r"agarose|acrylamide|milk|serum|saline|humidity|confidence\s+interval)\b",
    re.IGNORECASE,
)
_STATISTIC_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "t",
        re.compile(
            r"\bt\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\)\s*[=:]\s*(-?\d+\.\d{1,4})\b", re.IGNORECASE
        ),
    ),
    ("F", re.compile(r"\bF\s*\(\s*\d+(?:\s*,\s*\d+)?\s*\)\s*[=:]\s*(-?\d+\.\d{1,4})\b")),
    (
        "chi2",
        re.compile(r"\b(?:chi[- ]?square|χ²|chi2|χ2)\s*[=:]?\s*(-?\d+\.\d{1,4})\b", re.IGNORECASE),
    ),
    ("r", re.compile(r"\br\s*=\s*(-?\d+\.\d{1,4})\b")),
)
_FIG_LABEL_RE = re.compile(r"\b(?:fig|figure)\.?\s*([Ss]?\d+[A-Za-z]?)\b", re.IGNORECASE)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z(])")


@dataclass
class _StatRow:
    n: str | None = None
    mean: str | None = None
    sd: str | None = None
    p_value: str | None = None
    pct: str | None = None
    t: str | None = None
    F: str | None = None
    chi2: str | None = None
    r: str | None = None
    context: str = ""
    fig_name: str = ""
    page: int = 0

    def is_empty(self) -> bool:
        return not any(
            getattr(self, key)
            for key in ("n", "mean", "sd", "p_value", "pct", "t", "F", "chi2", "r")
        )

    def to_row_dict(self) -> dict[str, str]:
        return {
            k: v
            for k, v in (
                ("n", self.n),
                ("mean", self.mean),
                ("sd", self.sd),
                ("p_value", self.p_value),
                ("pct", self.pct),
                ("t", self.t),
                ("F", self.F),
                ("chi2", self.chi2),
                ("r", self.r),
            )
            if v is not None
        }


def _split_sentences(text: str) -> list[str]:
    if not text:
        return []
    return [x.strip() for x in _SENTENCE_SPLIT.split(text) if x.strip()]


def _fig_name_from_text(text: str) -> str:
    m = _FIG_LABEL_RE.search(text)
    return f"Fig.{m.group(1)}" if m else ""


def _match_patterns(
    text: str,
    patterns: tuple[tuple[str, re.Pattern[str]], ...],
) -> dict[str, str]:
    out: dict[str, str] = {}
    for col, pat in patterns:
        if col in out:
            continue
        m = pat.search(text)
        if m and m.lastindex and m.lastindex >= 1:
            out[col] = m.group(1)
    return out


def _match_outcome_pct(sentence: str) -> str | None:
    for _, pat in _PCT_PATTERNS:
        for m in pat.finditer(sentence):
            after = sentence[m.end() : m.end() + 32]
            if not _NON_OUTCOME_PCT_AFTER_RE.match(after):
                return m.group(1)
    return None


def _row_from_sentence(sentence: str, page: int, fig_name: str = "") -> _StatRow | None:
    n = _match_patterns(sentence, _SAMPLE_SIZE_PATTERNS)
    mean = _match_patterns(sentence, _MEAN_PATTERNS)
    sd = _match_patterns(sentence, _SD_PATTERNS)
    p = _match_patterns(sentence, _PVALUE_PATTERNS)
    pct_val = _match_outcome_pct(sentence)
    stat = _match_patterns(sentence, _STATISTIC_PATTERNS)
    row = _StatRow(
        n=n.get("n"),
        mean=mean.get("mean"),
        sd=sd.get("sd"),
        p_value=p.get("p_value"),
        pct=pct_val,
        t=stat.get("t"),
        F=stat.get("F"),
        chi2=stat.get("chi2"),
        r=stat.get("r"),
        context=sentence[:200],
        fig_name=fig_name or _fig_name_from_text(sentence),
        page=page,
    )
    return None if row.is_empty() else row


def _assemble_table(
    rows: list[_StatRow],
    page: int,
    fig_name: str = "",
    *,
    truncation_info: dict[str, Any] | None = None,
) -> ExtractedTable | None:
    if not rows:
        return None
    canonical_order = ["n", "mean", "sd", "p_value", "pct", "t", "F", "chi2", "r"]
    all_headers = [h for h in canonical_order if any(getattr(r, h) is not None for r in rows)]
    headers = all_headers[:MAX_COLS_PER_TABLE]
    if not headers:
        return None
    table_rows = [[r.to_row_dict().get(h, "") for h in headers] for r in rows[:MAX_ROWS_PER_TABLE]]
    trunc: dict[str, Any] = dict(truncation_info or {})
    if len(rows) > MAX_ROWS_PER_TABLE:
        trunc["truncated_rows"] = True
    if len(all_headers) > MAX_COLS_PER_TABLE:
        trunc["truncated_cols"] = True
    return ExtractedTable(
        table_id=f"pdf_text_stat:p{page}:{fig_name}" if fig_name else f"pdf_text_stat:p{page}",
        source_kind="pdf_text_stat",
        source_path="(text-layer extraction)",
        sheet_name="",
        source_index=max(0, page - 1),
        headers=headers,
        rows=table_rows,
        fig_name=fig_name,
        truncation_info=trunc,
    )


def extract_tables_from_text(
    text_blocks: Iterable[TextBlock],
    source_path: str = "",
    max_tables: int = 50,
) -> list[ExtractedTable]:
    """Assemble synthetic statistical-descriptor tables from manuscript text blocks."""
    if not text_blocks:
        return []
    deadline = time.perf_counter() + MAX_SECONDS_EXTRACT
    per_group_rows: dict[tuple[int, str], list[_StatRow]] = {}
    per_group_truncated_rows: set[tuple[int, str]] = set()
    total_rows = 0
    total_chars = 0
    deadline_hit = False
    global_truncated_rows = False

    for b_idx, block in enumerate(text_blocks):
        if (b_idx & 31) == 0 and time.perf_counter() >= deadline:
            deadline_hit = True
            global_truncated_rows = True
            break
        text = getattr(block, "text", "") or ""
        if not text:
            continue
        remaining_chars = MAX_TEXT_CHARS_EXTRACT - total_chars
        if remaining_chars <= 0:
            global_truncated_rows = True
            break
        if len(text) > remaining_chars:
            text = text[:remaining_chars]
            global_truncated_rows = True
        total_chars += len(text)
        page = int(getattr(block, "page", 0) or 0)
        fig_name = _fig_name_from_text(text)
        for sent in _split_sentences(text):
            r = _row_from_sentence(sent, page, fig_name)
            if r is not None:
                gkey = (page, r.fig_name)
                bucket = per_group_rows.setdefault(gkey, [])
                if len(bucket) < MAX_ROWS_PER_TABLE:
                    bucket.append(r)
                    total_rows += 1
                    if total_rows >= MAX_TOTAL_ROWS_EXTRACT:
                        global_truncated_rows = True
                        break
                else:
                    per_group_truncated_rows.add(gkey)
        if total_rows >= MAX_TOTAL_ROWS_EXTRACT:
            break

    out: list[ExtractedTable] = []
    sorted_keys = sorted(per_group_rows)
    truncated_tables = False
    for idx_k, (page, fig_name) in enumerate(sorted_keys):
        t_trunc: dict[str, Any] = {}
        if global_truncated_rows or (page, fig_name) in per_group_truncated_rows:
            t_trunc["truncated_rows"] = True
        if deadline_hit:
            t_trunc["deadline_hit"] = True
        t = _assemble_table(
            [r for r in per_group_rows[(page, fig_name)] if not r.is_empty()],
            page,
            fig_name,
            truncation_info=t_trunc,
        )
        if t is not None:
            out.append(t)
            if len(out) >= max_tables:
                if idx_k + 1 < len(sorted_keys):
                    truncated_tables = True
                break
    if truncated_tables:
        for t in out:
            t.truncation_info["truncated_sheets"] = True
    log.info(
        "extract_tables_from_text: %d table(s) from %d page(s) (source=%s)",
        len(out),
        len({page for page, _ in per_group_rows}),
        source_path or "<unknown>",
    )
    return out


def extract_tables_from_pdf_path(pdf_path: str | Path) -> list[ExtractedTable]:
    """Open a PDF lazily and run :func:`extract_tables_from_text` on its text blocks."""
    resolved_pdf = existing_file_path(pdf_path)
    if resolved_pdf is None:
        return []
    try:
        import pymupdf
    except ImportError:
        log.warning("extract_tables_from_pdf_path: PyMuPDF missing")
        return []
    blocks: list[TextBlock] = []
    try:
        with pymupdf.open(str(resolved_pdf)) as pdf:
            for p_index, page in enumerate(pdf, start=1):
                try:
                    for b in page.get_text("blocks") or []:
                        if not b or len(b) < 5:
                            continue
                        x0, y0, x1, y1, text = b[:5]
                        if text and str(text).strip():
                            blocks.append(
                                TextBlock(page=p_index, bbox=(x0, y0, x1, y1), text=str(text))
                            )
                except Exception as exc:  # noqa: BLE001
                    log.debug("text block extraction failed on page %d: %s", p_index, exc)
                    continue
    except Exception as exc:  # noqa: BLE001
        log.warning("extract_tables_from_pdf_path: failed to open %s: %s", pdf_path, exc)
        return []
    return extract_tables_from_text(blocks, source_path=str(resolved_pdf))


__all__ = ["extract_tables_from_pdf_path", "extract_tables_from_text"]
