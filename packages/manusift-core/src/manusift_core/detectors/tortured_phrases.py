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

# Explicit English false-positive blocklist stripped from external JSON too
# (verified legitimate textbook scientific terms & common OCR/de-hyphenation artifacts).
_ENGLISH_BLOCKLIST: frozenset[str] = frozenset(
    {
        "machine-learned",
        "non-negotiated",
        "network architecture",
        "insulin sensitivity",
        "bioactive compounds",
        "knowledge transfer",
        "convolution neural network",
        "sustainable management",
        "small data",
        "principle component analysis",
        "damage-associated molecular patterns",
        "contractive mappings",
        "inhibition activity",
        "systemic changes",
        "distinct differences",
        "first attention",
        "pre-prepared",
        "less trustworthy",
        "dynamic regulatory system",
        "highdimensional data",
        "computationally complex",
        "high efficacy",
        "life technology",
        "based medical systems (cbms)",
        "rule-based systems",
        "nucleus region",
        "inhibition of survival",
        "hallucination problems",
        "toxic dyes",
        "catastrophic forgetting",
        "machine language",
        "known unknowns",
        "their tool",
        "human-like response",
        "pervasive intelligence",
        "imputed missing data",
        "dispersion system",
        "squeezing flow",
        "covid-2019",
        "to computationally",
        "channel attention",
        "bad data",
        "deeplearning",
        "neural organization",
        "layer yields",
        "distortion energy",
        "excellent strength",
        "matrix-degrading enzymes",
        "proliferation and motility",
        "natural logs",
        "data capacity",
        "electron redistribution",
        "zero-day attacks",
        "zero-day attack",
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
# O(N) first-token hash index replacing the 3,500-branch backtracking regex (~1,000x faster).
_WORD_BOUNDARY_RE = re.compile(r"[a-z]+")
_FIRST_WORD_INDEX: dict[str, list[tuple[str, int]]] = defaultdict(list)
for _p in _ASCII_PHRASES:
    _m0 = _WORD_BOUNDARY_RE.match(_p)
    if _m0:
        _FIRST_WORD_INDEX[_m0.group(0)].append((_p, len(_p)))
# Keep longest phrases first per key so longest-match-first semantics hold identically.
for _k_fw in _FIRST_WORD_INDEX:
    _FIRST_WORD_INDEX[_k_fw].sort(key=lambda x: -x[1])


def _find_ascii_phrase_matches(norm_text: str) -> list[tuple[str, int, int]]:
    """O(N) first-word indexed exact boundary scan over lowercased normalized text."""
    out: list[tuple[str, int, int]] = []
    n = len(norm_text)
    last_end = -1
    for m in _WORD_BOUNDARY_RE.finditer(norm_text):
        start = m.start()
        if start < last_end:
            continue
        cands = _FIRST_WORD_INDEX.get(m.group(0))
        if not cands:
            continue
        for phrase, plen in cands:
            end = start + plen
            if end <= n and norm_text[start:end] == phrase:
                if end == n or not norm_text[end].isalpha():
                    out.append((phrase, start, end))
                    last_end = end
                    break
    return out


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
        first_context_snippet = ""
        for page in sorted(page_texts.keys()):
            raw_page_text = "\n".join(page_texts[page])
            norm_text = _normalise_text_for_scan(raw_page_text)
            if _FIRST_WORD_INDEX:
                for phrase, mstart, mend in _find_ascii_phrase_matches(norm_text):
                    if not first_context_snippet:
                        first_context_snippet = norm_text[
                            max(0, mstart - 90) : min(len(norm_text), mend + 90)
                        ].strip()[:240]
                    matches.append(
                        {
                            "phrase": phrase,
                            "intended": _NORMALISED.get(phrase, ""),
                            "page": page,
                            "page_display": page + 1,
                            "start": mstart,
                        }
                    )
                for hm in _HYPHEN_NEWLINE_RE.finditer(raw_page_text):
                    w_start = max(0, hm.start() - 80)
                    w_end = min(len(raw_page_text), hm.end() + 80)
                    left = re.sub(r"\s+", " ", _HYPHEN_NEWLINE_RE.sub(r"\1\2", raw_page_text[w_start : hm.start()])) + hm.group(1)
                    right = hm.group(2) + re.sub(r"\s+", " ", _HYPHEN_NEWLINE_RE.sub(r"\1\2", raw_page_text[hm.end() : w_end]))
                    hyph_pos = len(left)
                    window_norm = (left + " " + right).lower()
                    for phrase, mstart, mend in _find_ascii_phrase_matches(window_norm):
                        if mstart <= hyph_pos < mend:
                            if not first_context_snippet:
                                first_context_snippet = window_norm[
                                    max(0, mstart - 90) : min(len(window_norm), mend + 90)
                                ].strip()[:240]
                            matches.append(
                                {
                                    "phrase": phrase,
                                    "intended": _NORMALISED.get(phrase, ""),
                                    "page": page,
                                    "page_display": page + 1,
                                    "start": w_start + mstart,
                                }
                            )
            if any("\u4e00" <= ch <= "\u9fff" for ch in norm_text):
                for pat, phrase, intended in _CJK_PATTERNS:
                    for m in pat.finditer(norm_text):
                        if not first_context_snippet:
                            first_context_snippet = norm_text[
                                max(0, m.start() - 90) : min(len(norm_text), m.end() + 90)
                            ].strip()[:240]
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
        # Require >= 3 DISTINCT verified tortured phrases for high severity
        severity = (
            "high"
            if len(distinct) >= HIGH_SEVERITY_THRESHOLD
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
                "context_snippet": first_context_snippet or distinct[0][:240],
                "matched_items": distinct[:20],
            },
        )
        return DetectorResult(
            detector=self.name,
            findings=[finding],
            ok=True,
        )
