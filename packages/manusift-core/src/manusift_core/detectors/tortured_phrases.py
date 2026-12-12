"""Tortured-phrases detector (P1.1).

Scans document text (normalized for line-wrap and hyphenation across lines)
against the verified Cabanac / PaperGuard tortured-phrase dictionary plus a
high-precision set of back-translated Chinese tortured phrases.

Maps every match back to its actual page (1-based display in ``location``,
0-based pages in ``raw``).
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..contracts import Finding, ParsedDoc
from .base import DetectorResult


# Hand-curated core list of tortured phrases. Valid English phrases such as
# "machine-learned" and "non-negotiated" are explicitly excluded.
_TORTURED_CORE: dict[str, str] = {
    "unpresidented": "unprecedented",
    "non-negotiables": "non-negotiable",
    "sars-cov-19": "SARS-CoV-2",
    "covid-2019": "COVID-19",
    "deeply learning": "deep learning",
    "deeply-learned": "deep learning",
    "deeply learnt": "deep learning",
    "to computationally": "to compute",
}

# Explicit English false-positive blocklist stripped from external JSON too.
_ENGLISH_BLOCKLIST: frozenset[str] = frozenset(
    {
        "machine-learned",
        "non-negotiated",
    }
)

# High-precision verified back-translated Chinese tortured phrases only.
# Standard Chinese scientific/ML terms (机器学习, 随机森林, 支持向量机,
# 交叉验证, 过拟合, 归一化, 精确率, etc.) are strictly excluded.
_TORTURED_CN: dict[str, str] = {
    "伪造智能": "artificial intelligence",
    "假冒意识": "artificial intelligence",
    "胸脯危险": "breast cancer",
    "乳房危险": "breast cancer",
    "随机丛林": "random forest",
    "不规则森林": "random forest",
    "支持向量机器": "support vector machine",
    "深刻学习": "deep learning",
    "旗舰卷积网络": "convolutional neural network",
    "大脑网络组织": "neural network",
    "巨大信息": "big data",
    "信息挖掘矿": "data mining",
    "云层计算": "cloud computing",
    "信号对噪音比率": "signal-to-noise ratio",
}


def _normalise_phrase(s: str) -> str:
    """Lowercase, collapse whitespace, strip."""
    return re.sub(r"\s+", " ", s.strip().lower())


_HYPHEN_NEWLINE_RE = re.compile(r"([A-Za-z])-\s*\n\s*([A-Za-z])")


def _normalise_text_for_scan(text: str) -> str:
    """De-hyphenate word splits across line breaks and collapse whitespace."""
    dehyph = _HYPHEN_NEWLINE_RE.sub(r"\1\2", text)
    return re.sub(r"\s+", " ", dehyph).lower()


def _load_external() -> dict[str, str]:
    data_path = Path(__file__).with_name("tortured_phrases_data.json")
    try:
        raw = json.loads(data_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    out: dict[str, str] = {}
    for k, v in raw.items():
        norm = _normalise_phrase(str(k))
        if norm and norm not in _ENGLISH_BLOCKLIST:
            out[norm] = str(v)
    return out


_EXTERNAL = _load_external()
_TORTURED: dict[str, str] = {**_EXTERNAL, **_TORTURED_CORE}
for _blocked in _ENGLISH_BLOCKLIST:
    _TORTURED.pop(_blocked, None)

_NORMALISED: dict[str, str] = {
    _normalise_phrase(k): v
    for k, v in _TORTURED.items()
    if _normalise_phrase(k) not in _ENGLISH_BLOCKLIST
}
for _k, _v in _TORTURED_CN.items():
    _NORMALISED.setdefault(_k, _v)


def _has_cjk(s: str) -> bool:
    return any(
        "\u4e00" <= ch <= "\u9fff"
        or "\u3040" <= ch <= "\u309f"
        or "\u30a0" <= ch <= "\u30ff"
        for ch in s
    )


_ASCII_PHRASES = sorted(
    (p for p in _NORMALISED if p and not _has_cjk(p)),
    key=len,
    reverse=True,
)
_ASCII_PATTERN: re.Pattern[str] | None = None
if _ASCII_PHRASES:
    _ASCII_PATTERN = re.compile(
        r"(?<![A-Za-z])(?:"
        + "|".join(re.escape(p) for p in _ASCII_PHRASES)
        + r")(?![A-Za-z])",
        re.IGNORECASE,
    )

_CJK_PATTERNS: list[tuple[re.Pattern[str], str, str]] = []
for _phrase in sorted(
    (p for p in _NORMALISED if p and _has_cjk(p)),
    key=len,
    reverse=True,
):
    _pat = re.compile(r"(?<![\u4e00-\u9fff])" + re.escape(_phrase) + r"(?![\u4e00-\u9fff])")
    _CJK_PATTERNS.append((_pat, _phrase, _NORMALISED[_phrase]))


HIGH_SEVERITY_THRESHOLD = 3


def _format_pages_location(pages_0based: list[int]) -> str:
    if not pages_0based:
        return "text"
    if len(pages_0based) == 1:
        return f"Page {pages_0based[0] + 1}"
    return "Pages " + ", ".join(str(p + 1) for p in pages_0based)


class TorturedPhrasesDetector:
    """Scan the document text for the curated set of tortured phrases."""

    name = "text_tortured_phrases"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        if not doc.text_blocks:
            return DetectorResult(
                detector=self.name,
                findings=[],
                ok=True,
            )

        # Group text blocks by 0-based page so matches retain accurate page
        # provenance while still catching phrases wrapped across blocks on a page.
        page_texts: dict[int, list[str]] = defaultdict(list)
        for b in doc.text_blocks:
            txt = getattr(b, "text", "") or ""
            if txt.strip():
                page_texts[int(getattr(b, "page", 0))].append(txt)

        if not page_texts:
            return DetectorResult(
                detector=self.name,
                findings=[],
                ok=True,
            )

        matches: list[dict[str, Any]] = []
        for page in sorted(page_texts.keys()):
            raw_page_text = "\n".join(page_texts[page])
            norm_text = _normalise_text_for_scan(raw_page_text)
            if _ASCII_PATTERN is not None:
                for m in _ASCII_PATTERN.finditer(norm_text):
                    phrase = _normalise_phrase(m.group(0))
                    matches.append(
                        {
                            "phrase": phrase,
                            "intended": _NORMALISED.get(phrase, ""),
                            "page": page,
                            "page_display": page + 1,
                            "start": m.start(),
                        }
                    )
                # Also catch hyphen-wrapped multi-word phrases like "bosom-\nperil"
                # where replacing "-\n" with a space (rather than joining) forms a
                # tortured phrase straddling that exact hyphen break.
                for hm in _HYPHEN_NEWLINE_RE.finditer(raw_page_text):
                    w_start = max(0, hm.start() - 80)
                    w_end = min(len(raw_page_text), hm.end() + 80)
                    left = re.sub(r"\s+", " ", _HYPHEN_NEWLINE_RE.sub(r"\1\2", raw_page_text[w_start : hm.start()])) + hm.group(1)
                    right = hm.group(2) + re.sub(r"\s+", " ", _HYPHEN_NEWLINE_RE.sub(r"\1\2", raw_page_text[hm.end() : w_end]))
                    hyph_pos = len(left)
                    window_norm = (left + " " + right).lower()
                    for m in _ASCII_PATTERN.finditer(window_norm):
                        if m.start() <= hyph_pos < m.end():
                            phrase = _normalise_phrase(m.group(0))
                            matches.append(
                                {
                                    "phrase": phrase,
                                    "intended": _NORMALISED.get(phrase, ""),
                                    "page": page,
                                    "page_display": page + 1,
                                    "start": w_start + m.start(),
                                }
                            )
            for pat, phrase, intended in _CJK_PATTERNS:
                for m in pat.finditer(norm_text):
                    matches.append(
                        {
                            "phrase": phrase,
                            "intended": intended,
                            "page": page,
                            "page_display": page + 1,
                            "start": m.start(),
                        }
                    )

        if not matches:
            return DetectorResult(
                detector=self.name,
                findings=[],
                ok=True,
            )

        distinct = sorted({m["phrase"] for m in matches})
        pages_0based = sorted({int(m["page"]) for m in matches})
        total = len(matches)
        severity = (
            "high"
            if total >= HIGH_SEVERITY_THRESHOLD
            else "medium"
        )
        finding = Finding.make(
            trace_id=doc.trace_id,
            detector=self.name,
            severity=severity,
            title=(
                f"Document contains {len(distinct)} "
                f"distinct tortured phrase(s) "
                f"({total} total occurrences)"
            ),
            location=_format_pages_location(pages_0based),
            evidence=json.dumps(
                {
                    "distinct_phrases": [
                        {
                            "phrase": p,
                            "likely_intended": _NORMALISED[p],
                        }
                        for p in distinct
                    ],
                    "total_occurrences": total,
                    "pages": pages_0based,
                    "examples": matches[:10],
                },
                ensure_ascii=False,
            ),
            raw={
                "pages": pages_0based,
                "distinct_count": len(distinct),
                "total_occurrences": total,
                "phrases": distinct,
            },
        )
        return DetectorResult(
            detector=self.name,
            findings=[finding],
            ok=True,
        )
