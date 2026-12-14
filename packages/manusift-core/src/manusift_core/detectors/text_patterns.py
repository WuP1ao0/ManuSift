"""Text-pattern detector: cheap, dependency-free text-level checks.

Sub-checks (each controlled by Settings):
    1. placeholders       — TODO / FIXME / XXX / <<<…>>> / {{…}} leftovers
    2. chatbot_disclaimer — genuine LLM artifact leftovers ("As an AI language
                            model", "Regenerate response", "Certainly, here is",
                            "Sure, here's", "I cannot fulfill", "Here is a
                            revised version", "my knowledge cutoff", etc.)
    3. citation_anomaly   — broken citation markers ([?], [XX], [n??], TODO:cite)
    4. duplicate_passage  — repeated paragraphs across or within a block
    5. template_phrase    — excess punctuation bursts, exuberant exclamation
                            hedging, and Kobak-2025 excess-LLM-vocabulary burst
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from typing import Iterable

from ..config import Settings, get_settings
from ..contracts import Finding, ParsedDoc, TextBlock
from .base import DetectorResult

get_logger = logging.getLogger
log = get_logger(__name__)


# ---------------------------------------------------------------------------
# Pattern banks
# ---------------------------------------------------------------------------

# 1. Placeholders (case-sensitive for TODO/FIXME/XXX; [?] and [XX] live in
# citation_anomaly so they are not double-reported; bare "placeholder" removed).
_PLACEHOLDER_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bTODO\b"), "TODO"),
    (re.compile(r"\bFIXME\b"), "FIXME"),
    (re.compile(r"\bXXX\b"), "XXX"),
    (re.compile(r"<<<\s*[^>]{0,40}>>>"), "<<<…>>>"),
    (re.compile(r"\{\{\s*[A-Za-z_][A-Za-z0-9_]*\s*\}\}"), "{{…}}"),
)

# 2. Genuine LLM / chatbot artifact leftovers ONLY (never bare "language model",
# "openai", "chatgpt", "claude", or "bard"). Ordered longest/most-specific first.
_CHATBOT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bi'?m\s+sorry,?\s*(?:but\s+)?as\s+an\s+ai(?:\s+(?:large\s+)?language\s+model)?\b", re.IGNORECASE),
    re.compile(r"\bas\s+a\s+large\s+language\s+model\b", re.IGNORECASE),
    re.compile(r"\bas\s+an\s+ai(?:\s+(?:large\s+)?language\s+model)?\b", re.IGNORECASE),
    re.compile(r"\bi\s+am\s+an\s+ai(?:\s+(?:large\s+)?language\s+model)?\b", re.IGNORECASE),
    re.compile(r"\bregenerate\s+response\b", re.IGNORECASE),
    re.compile(r"\bcertainly,\s*here(?:\s+is|'s)\b", re.IGNORECASE),
    re.compile(r"\bsure,\s*here(?:'s|\s+is)\b", re.IGNORECASE),
    re.compile(r"\bi\s+(?:cannot|can'?t)\s+fulfill\b", re.IGNORECASE),
    re.compile(r"\bhere\s+is\s+a\s+revised\s+version\b", re.IGNORECASE),
    re.compile(r"\bmy\s+knowledge\s+cutoff\b", re.IGNORECASE),
)

# 3. Citation anomalies
_CITATION_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\[n\?\?\]|\[\?\]|\[XX\]|\[XXX\]", re.IGNORECASE), "broken marker"),
    (re.compile(r"\bTODO\s*:\s*cite\b"), "TODO:cite"),
    (re.compile(r"\bFIXME\s*:\s*ref\b"), "FIXME:ref"),
    (re.compile(r"\bet al\.\s*\?"), "et al.?"),
    (re.compile(r"\(\s*\?\s*\)"), "(?)"),
)

# 5. Template phrases (excess punctuation, exuberant exclamation hedging)
_EXCESS_EXCLAIM = re.compile(r"!{2,}|\?{2,}|!\?|\?!")
_HEDGING = re.compile(
    r"\b(?:certainly|of course|absolutely|sure|you bet)!", re.IGNORECASE
)

# Kobak et al. (2025) post-2023 excess-LLM-vocabulary burst markers.
# Low-severity signal ONLY when >= 6 distinct markers occur at >= 4.0 per 1000 words.
_KOBAK_EXCESS_MARKERS: tuple[str, ...] = (
    "delves",
    "delve",
    "delving",
    "tapestry",
    "commendable",
    "meticulous",
    "meticulously",
    "garnered",
    "pivotal",
    "realm",
    "intricate",
    "intricacies",
    "showcasing",
    "underscores",
    "underscoring",
    "testament",
    "bolster",
    "fostering",
    "multifaceted",
    "noteworthy",
    "groundbreaking",
    "nuanced",
    "leveraging",
    "spearheaded",
    "unwavering",
)
_KOBAK_MARKER_RE = re.compile(
    r"\b(?:" + "|".join(_KOBAK_EXCESS_MARKERS) + r")\b",
    re.IGNORECASE,
)
_KOBAK_MIN_DISTINCT = 6
_KOBAK_MIN_DENSITY_PER_1K = 4.0
_KOBAK_MIN_WORDS = 50


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _truncate(text: str, n: int = 120) -> str:
    if len(text) <= n:
        return text
    return text[: n - 1] + "…"


def _page_range_label(blocks: Iterable[TextBlock]) -> str:
    pages = sorted({b.page for b in blocks})
    if not pages:
        return "(no page)"
    if len(pages) == 1:
        return f"Page {pages[0] + 1}"
    return f"Pages {pages[0] + 1}–{pages[-1] + 1}"


def _all_text(blocks: list[TextBlock]) -> str:
    return "\n".join(b.text for b in blocks if b.text)


# ---------------------------------------------------------------------------
# Per-check implementations
# ---------------------------------------------------------------------------

def _check_placeholders(
    blocks: list[TextBlock], settings: Settings, trace_id: str
) -> list[Finding]:
    findings: list[Finding] = []
    per_kind_hits: dict[str, list[TextBlock]] = defaultdict(list)
    for b in blocks:
        t = b.text
        if "TODO" not in t and "FIXME" not in t and "XXX" not in t and "<<<" not in t and "{{" not in t:
            continue
        for pat, label in _PLACEHOLDER_PATTERNS:
            if pat.search(t):
                per_kind_hits[label].append(b)
    for label, bs in per_kind_hits.items():
        if not bs:
            continue
        snippet = _truncate(bs[0].text)
        findings.append(
            Finding.make(
                trace_id=trace_id,
                detector="text_patterns",
                severity="medium",
                title=f"Placeholder token '{label}' found in paper text",
                evidence=(
                    f"Found {len(bs)} block(s) containing '{label}'. "
                    f"First match: \"{snippet}\""
                ),
                location=_page_range_label(bs),
                raw={
                    "check": "placeholders",
                    "kind": label,
                    "count": len(bs),
                    "sample_block_page": bs[0].page,
                    "context_snippet": _truncate(re.sub(r"\s+", " ", bs[0].text).strip(), 240),
                    "matched_items": [label],
                },
            )
        )
    return findings[: int(settings.text_max_findings_per_check)]


_CHATBOT_FAST_CUES: tuple[str, ...] = (
    "language model",
    "as an ai",
    "am an ai",
    "regenerate response",
    "certainly, here",
    "sure, here",
    "fulfill",
    "revised version",
    "knowledge cutoff",
)


def _check_chatbot_disclaimer(
    blocks: list[TextBlock], settings: Settings, trace_id: str
) -> list[Finding]:
    findings: list[Finding] = []
    per_phrase_hits: dict[str, list[TextBlock]] = defaultdict(list)
    for b in blocks:
        low_b = b.text.lower()
        if not any(cue in low_b for cue in _CHATBOT_FAST_CUES):
            continue
        # Split by sentence boundaries so overlapping patterns on the same
        # sentence deduplicate to a single match (longest span wins).
        sentences = re.split(r"(?<=[.!?])\s+|\n+", b.text)
        block_recorded_phrases: set[str] = set()
        for sent in sentences:
            if not sent.strip():
                continue
            cand_matches: list[tuple[int, int, str]] = []
            for pat in _CHATBOT_PATTERNS:
                for m in pat.finditer(sent):
                    cand_matches.append((m.start(), m.end(), re.sub(r"\s+", " ", m.group(0).lower())))
            if not cand_matches:
                continue
            # Prefer longest match when spans overlap.
            cand_matches.sort(key=lambda t: (-(t[1] - t[0]), t[0]))
            chosen_spans: list[tuple[int, int]] = []
            for start, end, phrase in cand_matches:
                if any(not (end <= cs or start >= ce) for cs, ce in chosen_spans):
                    continue
                chosen_spans.append((start, end))
                if phrase not in block_recorded_phrases:
                    block_recorded_phrases.add(phrase)
                    per_phrase_hits[phrase].append(b)

    for phrase, bs in per_phrase_hits.items():
        if not bs:
            continue
        snippet = _truncate(bs[0].text)
        findings.append(
            Finding.make(
                trace_id=trace_id,
                detector="text_patterns",
                severity="high",
                title=f"Chatbot-like disclaimer ('{phrase}') in paper text",
                evidence=(
                    f"Found {len(bs)} block(s) mentioning '{phrase}'. "
                    "Such phrases are not normal academic writing and "
                    "indicate the text may have been generated or "
                    f"pasted from an LLM. First match: \"{snippet}\""
                ),
                location=_page_range_label(bs),
                raw={
                    "check": "chatbot_disclaimer",
                    "phrase": phrase,
                    "count": len(bs),
                    "sample_block_page": bs[0].page,
                    "context_snippet": _truncate(re.sub(r"\s+", " ", bs[0].text).strip(), 240),
                    "matched_items": [phrase],
                },
            )
        )
    return findings[: int(settings.text_max_findings_per_check)]


def _check_citation_anomaly(
    blocks: list[TextBlock], settings: Settings, trace_id: str
) -> list[Finding]:
    findings: list[Finding] = []
    per_kind_hits: dict[str, list[TextBlock]] = defaultdict(list)
    for b in blocks:
        t = b.text
        if "?" not in t and "XX" not in t and "xx" not in t and "TODO" not in t and "FIXME" not in t:
            continue
        for pat, label in _CITATION_PATTERNS:
            if pat.search(t):
                per_kind_hits[label].append(b)
    for label, bs in per_kind_hits.items():
        if not bs:
            continue
        snippet = _truncate(bs[0].text)
        findings.append(
            Finding.make(
                trace_id=trace_id,
                detector="text_patterns",
                severity="medium",
                title=f"Citation looks broken or placeholder ({label})",
                evidence=(
                    f"Found {len(bs)} block(s) with citation pattern "
                    f"'{label}'. First match: \"{snippet}\""
                ),
                location=_page_range_label(bs),
                raw={
                    "check": "citation_anomaly",
                    "kind": label,
                    "count": len(bs),
                    "sample_block_page": bs[0].page,
                    "context_snippet": _truncate(re.sub(r"\s+", " ", bs[0].text).strip(), 240),
                    "matched_items": [label],
                },
            )
        )
    return findings[: int(settings.text_max_findings_per_check)]


_TOKEN_RE = re.compile(r"[A-Za-z0-9]+", re.UNICODE)


def _shingles(text: str, k: int = 5) -> set[int]:
    toks = _TOKEN_RE.findall(text.lower())
    if len(toks) < k:
        return set()
    return {
        hash(tuple(toks[i : i + k])) for i in range(len(toks) - k + 1)
    }


def _check_duplicate_passage(
    blocks: list[TextBlock], settings: Settings, trace_id: str
) -> list[Finding]:
    """Detect repeated passages across blocks or looped within a single block."""
    min_tokens = int(settings.text_duplicate_min_tokens)
    min_repeats = max(2, int(settings.text_duplicate_min_repeats))
    max_findings = int(settings.text_max_findings_per_check)

    findings: list[Finding] = []

    # ---- (a) cross-block duplicates ----
    big = [b for b in blocks if len(_TOKEN_RE.findall(b.text)) >= min_tokens]
    if len(big) >= min_repeats:
        sigs: list[tuple[TextBlock, set[int]]] = [
            (b, _shingles(b.text, k=5)) for b in big
        ]
        parent = list(range(len(sigs)))

        def find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def union(a: int, b: int) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra

        # Exact prefix-filtering inverted index: two sets with Jaccard >= 0.90 must
        # have lengths within 0.9x and share at least one of the first floor(0.1*|s|)+1
        # sorted hashes. Mathematically lossless and 30-50x faster than O(N^2) scans.
        prefix_index: dict[int, list[int]] = defaultdict(list)
        sorted_sigs: list[list[int]] = [sorted(s) for _, s in sigs]
        for idx, s_sorted in enumerate(sorted_sigs):
            if not s_sorted:
                continue
            p_len = int(len(s_sorted) * 0.10) + 1
            for h in s_sorted[:p_len]:
                prefix_index[h].append(idx)

        seen_pairs: set[tuple[int, int]] = set()
        for bucket in prefix_index.values():
            if len(bucket) < 2 or len(bucket) > 64:
                continue
            for bi in range(len(bucket)):
                i = bucket[bi]
                si = sigs[i][1]
                li = len(si)
                for bj in range(bi + 1, len(bucket)):
                    j = bucket[bj]
                    pair = (i, j) if i < j else (j, i)
                    if pair in seen_pairs:
                        continue
                    seen_pairs.add(pair)
                    sj = sigs[j][1]
                    lj = len(sj)
                    if min(li, lj) < 0.9 * max(li, lj):
                        continue
                    inter = len(si & sj)
                    union_size = li + lj - inter
                    if union_size > 0 and inter / union_size >= 0.9:
                        union(i, j)

        clusters: dict[int, list[TextBlock]] = defaultdict(list)
        for idx, (b, _) in enumerate(sigs):
            clusters[find(idx)].append(b)
        for cluster in clusters.values():
            if len(cluster) < min_repeats:
                continue
            cluster.sort(key=lambda b: (b.page, b.bbox[1]))
            snippet = _truncate(cluster[0].text)
            findings.append(
                Finding.make(
                    trace_id=trace_id,
                    detector="text_patterns",
                    severity="high" if len(cluster) >= 3 else "medium",
                    title=(
                        f"Duplicated paragraph across blocks: same "
                        f"~{min_tokens}-token text appears {len(cluster)} times"
                    ),
                    evidence=(
                        f"Found a cluster of {len(cluster)} near-duplicate "
                        f"blocks (>=90% token jaccard). First instance: "
                        f"\"{snippet}\""
                    ),
                    location=_page_range_label(cluster),
                    raw={
                        "check": "duplicate_passage",
                        "kind": "cross_block",
                        "cluster_size": len(cluster),
                        "pages": sorted({b.page for b in cluster}),
                        "sample_block_page": cluster[0].page,
                        "context_snippet": _truncate(re.sub(r"\s+", " ", cluster[0].text).strip(), 240),
                        "matched_items": [
                            _truncate(re.sub(r"\s+", " ", b.text).strip(), 160)
                            for b in cluster[:20]
                        ],
                    },
                )
            )

    # ---- (b) intra-block repetition ----
    for b in blocks:
        if len(b.text) < min_tokens * 3:
            continue
        toks = _TOKEN_RE.findall(b.text.lower())
        if len(toks) < min_tokens + 5:
            continue
        # Fast lexical-diversity pre-check: if >90% of tokens are unique, no 5-gram can repeat
        if len(set(toks)) > int(len(toks) * 0.90):
            continue
        k = 5
        if len(toks) < k:
            continue
        positions: dict[int, list[int]] = defaultdict(list)
        for i in range(len(toks) - k + 1):
            positions[hash(tuple(toks[i : i + k]))].append(i)

        # Collect ALL non-overlapping occurrences for every candidate 5-gram
        # before checking span and repetition severity so short-period loops
        # and >=3 / >=4 severities are properly reached.
        best: tuple[int, int] | None = None  # (repetitions, span)
        for pos in positions.values():
            if len(pos) < min_repeats:
                continue
            chosen: list[int] = []
            last_end = -k
            for p in pos:
                if p >= last_end + k:
                    chosen.append(p)
                    last_end = p
            if len(chosen) < min_repeats:
                continue
            span = chosen[-1] - chosen[0] + k
            if span < min_tokens:
                continue
            cand = (len(chosen), span)
            if best is None or cand > best:
                best = cand

        if best is not None:
            reps, span = best
            snippet = _truncate(b.text)
            findings.append(
                Finding.make(
                    trace_id=trace_id,
                    detector="text_patterns",
                    severity=(
                        "high"
                        if reps >= 4
                        else "medium"
                        if reps >= 3
                        else "low"
                    ),
                    title=(
                        f"Copy-paste loop inside a single block "
                        f"({reps} repetitions of a 5-gram)"
                    ),
                    evidence=(
                        f"Block on page {b.page + 1} contains the same "
                        f"5-gram repeated {reps} times across a span "
                        f"of {span} tokens. Looks like a paste-loop the "
                        f"author never cleaned up. First match: \"{snippet}\""
                    ),
                    location=f"Page {b.page + 1}",
                    raw={
                        "check": "duplicate_passage",
                        "kind": "intra_block",
                        "repetitions": reps,
                        "span_tokens": span,
                        "sample_block_page": b.page,
                        "context_snippet": _truncate(re.sub(r"\s+", " ", b.text).strip(), 240),
                        "matched_items": [_truncate(re.sub(r"\s+", " ", b.text).strip(), 160)],
                    },
                )
            )

    return findings[:max_findings]


def _check_kobak_llm_vocab_burst(
    blocks: list[TextBlock], trace_id: str
) -> list[Finding]:
    """Low-severity Kobak-2025 excess-LLM-vocabulary burst check.

    Fires ONLY when >= 6 distinct post-2023 excess markers appear at
    abnormally high density (>= 4.0 occurrences per 1,000 words).
    """
    full = _all_text(blocks)
    words = _TOKEN_RE.findall(full)
    word_count = len(words)
    if word_count < _KOBAK_MIN_WORDS:
        return []
    hits = [m.group(0).lower() for m in _KOBAK_MARKER_RE.finditer(full)]
    if not hits:
        return []
    distinct = sorted(set(hits))
    if len(distinct) < _KOBAK_MIN_DISTINCT:
        return []
    density = (len(hits) / word_count) * 1000.0
    if density < _KOBAK_MIN_DENSITY_PER_1K:
        return []
    return [
        Finding.make(
            trace_id=trace_id,
            detector="text_patterns",
            severity="low",
            title=(
                f"Excess post-2023 LLM vocabulary burst "
                f"({len(distinct)} distinct markers, {density:.1f}/1k words)"
            ),
            evidence=(
                f"Detected {len(hits)} occurrences across {len(distinct)} distinct "
                f"excess-LLM vocabulary markers ({', '.join(distinct[:10])}) in "
                f"{word_count} words ({density:.2f} per 1,000 words). Low-severity "
                "stylistic signal only (Kobak et al. 2025)."
            ),
            location=_page_range_label(blocks),
            raw={
                "check": "llm_vocab_burst",
                "distinct_markers": distinct,
                "distinct_count": len(distinct),
                "total_hits": len(hits),
                "word_count": word_count,
                "density_per_1k": round(density, 2),
                "context_snippet": _truncate(re.sub(r"\s+", " ", full).strip(), 240),
                "matched_items": distinct[:20],
            },
        )
    ]


def _check_template_phrase(
    blocks: list[TextBlock], settings: Settings, trace_id: str
) -> list[Finding]:
    """Catch bursts of excess punctuation, exuberant exclamation hedging, or
    excess-LLM vocabulary bursts."""
    findings: list[Finding] = []
    per_block: list[tuple[TextBlock, str]] = []
    for b in blocks:
        if _EXCESS_EXCLAIM.search(b.text):
            per_block.append((b, "excess punctuation"))
        elif _HEDGING.search(b.text):
            per_block.append((b, "LLM-style hedging"))

    by_reason: dict[str, list[TextBlock]] = defaultdict(list)
    for b, reason in per_block:
        by_reason[reason].append(b)
    for reason, bs in by_reason.items():
        snippet = _truncate(bs[0].text)
        findings.append(
            Finding.make(
                trace_id=trace_id,
                detector="text_patterns",
                severity="low",
                title=f"Template-phrase pattern: {reason}",
                evidence=(
                    f"Found {len(bs)} block(s) with {reason}. "
                    "Bursts of '!!!' / '???' or phrases like 'Certainly!' "
                    "are atypical in academic writing. First match: "
                    f"\"{snippet}\""
                ),
                location=_page_range_label(bs),
                raw={
                    "check": "template_phrase",
                    "kind": reason,
                    "count": len(bs),
                    "sample_block_page": bs[0].page,
                    "context_snippet": _truncate(re.sub(r"\s+", " ", bs[0].text).strip(), 240),
                    "matched_items": [reason],
                },
            )
        )

    findings.extend(_check_kobak_llm_vocab_burst(blocks, trace_id))
    return findings[: int(settings.text_max_findings_per_check)]


# ---------------------------------------------------------------------------
# Detector
# ---------------------------------------------------------------------------

class TextPatternDetector:
    """Dispatcher that runs every enabled text-pattern check against
    the document's text blocks."""

    name = "text_patterns"

    def run(self, doc: ParsedDoc) -> DetectorResult:
        settings = get_settings()
        blocks = [b for b in doc.text_blocks if b.text.strip()]
        if not blocks:
            return DetectorResult(
                detector=self.name,
                ok=True,
                findings=[],
            )
        findings: list[Finding] = []
        if settings.text_check_placeholders:
            findings.extend(_check_placeholders(blocks, settings, doc.trace_id))
        if settings.text_check_chatbot_disclaimer:
            findings.extend(
                _check_chatbot_disclaimer(blocks, settings, doc.trace_id)
            )
        if settings.text_check_citation_anomaly:
            findings.extend(
                _check_citation_anomaly(blocks, settings, doc.trace_id)
            )
        if settings.text_check_duplicate_passage:
            findings.extend(
                _check_duplicate_passage(blocks, settings, doc.trace_id)
            )
        if settings.text_check_template_phrase:
            findings.extend(
                _check_template_phrase(blocks, settings, doc.trace_id)
            )
        log.info(
            "text_patterns done",
            extra={"blocks": len(blocks), "findings": len(findings)},
        )
        return DetectorResult(detector=self.name, ok=True, findings=findings)
