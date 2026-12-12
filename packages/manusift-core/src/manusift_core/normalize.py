"""Normalize legacy detector Findings into strict, UI-ready structured evidence dictionaries.

Even for legacy detectors that emitted empty `raw={}` (e.g. `stat_pvalue`, `stat_grim`,
`image_noise_inconsistency`, `pdf_metadata`), this normalizer extracts structured numbers,
pages, and coordinates so the Tauri Evidence UI never needs to regex-parse raw strings.
"""
from __future__ import annotations

import re
from typing import Any

from .contracts import Finding

_RE_STAT_PVAL = re.compile(
    r"reported\s*p\s*[=<>≤≥]\s*([0-9.eE+-]+).*?(?:computed|recomputed|expected)\s*p?\s*[=≈]\s*([0-9.eE+-]+)",
    re.IGNORECASE,
)
_RE_STAT_N = re.compile(r"\bn\s*=\s*(\d+)", re.IGNORECASE)
_RE_PAGE_NUM = re.compile(r"\bpage\s+(\d+)", re.IGNORECASE)
_RE_IMG_IDX = re.compile(r"\bimage\s+(\d+)", re.IGNORECASE)
_RE_BLOCKS = re.compile(r"\((\d+)\s*,\s*(\d+)\)")


def _safe_float(v: Any) -> float | None:
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def _safe_int(v: Any) -> int | None:
    try:
        return int(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def normalize_finding(
    finding: Finding,
    image_artifacts: dict[tuple[int, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Convert a `Finding` into a strict discriminated-union dict matching v2 contracts."""
    raw: dict[str, Any] = finding.raw if isinstance(finding.raw, dict) else {}
    det = str(finding.detector)
    art_map = image_artifacts or {}

    cal = raw.get("calibration") if isinstance(raw.get("calibration"), dict) else {}
    orig_sev = cal.get("original_severity")
    if orig_sev not in ("info", "low", "medium", "high"):
        orig_sev = None

    evidence: dict[str, Any]
    if det in ("image_dup", "page_raster_dup", "panel_dup", "panel_duplicate", "cross_paper_image") or (
        det == "image_forensics" and ("image_a" in raw and "image_b" in raw)
    ):
        img_a = raw.get("image_a") if isinstance(raw.get("image_a"), dict) else {}
        img_b = raw.get("image_b") if isinstance(raw.get("image_b"), dict) else {}
        pa = _safe_int(img_a.get("page", raw.get("page_a")))
        pb = _safe_int(img_b.get("page", raw.get("page_b")))
        ia = _safe_int(img_a.get("index"))
        ib = _safe_int(img_b.get("index"))
        evidence = {
            "kind": "image_pair",
            "algorithm": str(raw.get("algorithm") or raw.get("kind") or raw.get("backend") or det),
            "page_a": pa,
            "page_b": pb,
            "image_index_a": ia,
            "image_index_b": ib,
            "left_artifact": art_map.get((pa, ia)) if pa is not None and ia is not None else None,
            "right_artifact": art_map.get((pb, ib)) if pb is not None and ib is not None else None,
            "overlay_artifact": None,
            "bbox_a": None,
            "bbox_b": None,
            "hamming_distance": _safe_int(raw.get("hamming", raw.get("hash_distance"))),
            "match_count": _safe_int(raw.get("match_count")),
            "inlier_count": _safe_int(raw.get("inlier_count")),
            "ransac_model": str(raw["ransac_model"]) if raw.get("ransac_model") is not None else None,
        }
    elif det in ("image_forensics", "image_sift_copymove", "image_noise_inconsistency", "ai_generated_figure"):
        p = _safe_int(raw.get("page"))
        idx = _safe_int(raw.get("index"))
        # Fallback extraction for legacy image_noise_inconsistency which put page/index in location
        if p is None:
            mp = _RE_PAGE_NUM.search(finding.location or "")
            if mp:
                p = int(mp.group(1))
        if idx is None:
            mi = _RE_IMG_IDX.search(finding.location or "")
            if mi:
                idx = int(mi.group(1))
        metrics: dict[str, float] = {}
        for mk in ("ela_global_std", "ela_max_local_std", "ghost_strength", "risk_score", "threshold"):
            fv = _safe_float(raw.get(mk))
            if fv is not None:
                metrics[mk] = fv
        blocks = _RE_BLOCKS.findall(finding.location or "")
        if blocks:
            metrics["anomalous_block_count"] = float(len(blocks))
        evidence = {
            "kind": "image_region",
            "sub_kind": str(raw.get("kind") or det),
            "page": p,
            "image_index": idx,
            "artifact": art_map.get((p, idx)) if p is not None and idx is not None else None,
            "heatmap_artifact": None,
            "regions": [],
            "metrics": metrics,
        }
    elif det.startswith("table_") or det == "source_data_consistency":
        evidence = {
            "kind": "table_relation",
            "check": str(raw.get("check") or raw.get("kind") or det),
            "left_table": str(raw["left_table"]) if raw.get("left_table") is not None else None,
            "left_column": str(raw["left_column"]) if raw.get("left_column") is not None else None,
            "right_table": str(raw["right_table"]) if raw.get("right_table") is not None else None,
            "right_column": str(raw["right_column"]) if raw.get("right_column") is not None else None,
            "sample_size": _safe_int(raw.get("n")),
            "match_fraction": _safe_float(raw.get("match_fraction")),
            "offset": _safe_float(raw.get("offset", raw.get("integer_offset"))),
            "ratio": _safe_float(raw.get("ratio")),
            "p_value": _safe_float(raw.get("p_raw")),
            "q_bh": _safe_float(raw.get("q_bh")),
            "pubpeer_pattern": str(raw["pubpeer_pattern"]) if raw.get("pubpeer_pattern") is not None else None,
        }
    elif det.startswith("stat_") or det in ("figure_grim", "figure_stat_text"):
        ev_text = str(finding.evidence or "")
        ev_json: dict[str, Any] = {}
        if ev_text.lstrip().startswith("{"):
            try:
                import json as _json
                parsed_ev = _json.loads(ev_text)
                if isinstance(parsed_ev, dict):
                    ev_json = parsed_ev
            except ValueError:
                pass
        merged = {**ev_json, **raw}
        rep_val = _safe_float(
            merged.get("reported_p", merged.get("p_reported", merged.get("reported", merged.get("mean"))))
        )
        rec_val = _safe_float(
            merged.get("computed_p", merged.get("p_computed", merged.get("expected")))
        )
        n_val = _safe_int(merged.get("n", merged.get("sample_n")))
        if rep_val is None or rec_val is None:
            m = _RE_STAT_PVAL.search(ev_text)
            if m:
                rep_val = rep_val if rep_val is not None else _safe_float(m.group(1))
                rec_val = rec_val if rec_val is not None else _safe_float(m.group(2))
        if n_val is None:
            mn = _RE_STAT_N.search(ev_text)
            if mn:
                n_val = int(mn.group(1))
        page_val = _safe_int(merged.get("page"))
        if page_val is None:
            mp = _RE_PAGE_NUM.search(finding.location or "")
            if mp:
                page_val = int(mp.group(1))
        evidence = {
            "kind": "stat_check",
            "test_type": det,
            "page": page_val,
            "reported_text": ev_text[:300],
            "reported_value": rep_val,
            "recomputed_value": rec_val,
            "sample_n": n_val,
        }
    elif det in (
        "text_patterns",
        "text_tortured_phrases",
        "compliance",
        "data_availability_concern",
        "author_emails",
        "paper_mill_authorship",
        "paper_mill_template",
        "ref_duplicate",
        "ref_format_anomaly",
        "citation_network",
        "cited_retraction",
    ):
        page_val = _safe_int(raw.get("sample_block_page", raw.get("page")))
        if page_val is None:
            mp = _RE_PAGE_NUM.search(finding.location or "")
            if mp:
                page_val = int(mp.group(1))
        evidence = {
            "kind": "text_span",
            "check": str(raw.get("check") or raw.get("kind") or det),
            "page": page_val,
            "phrase": str(raw["phrase"]) if raw.get("phrase") is not None else None,
            "count": _safe_int(raw.get("count")) or 1,
            "bbox": None,
        }
    elif det in ("metadata", "pdf_metadata", "supplementary"):
        evidence = {
            "kind": "metadata",
            "source_file": str(raw["source_file"]) if raw.get("source_file") is not None else None,
            "field": str(raw["field"]) if raw.get("field") is not None else (finding.location or None),
            "value": str(raw["value"]) if raw.get("value") is not None else str(finding.evidence or "")[:200],
        }
    else:
        kv = {
            k: v
            for k, v in raw.items()
            if isinstance(v, (str, int, float, bool)) or v is None
        }
        evidence = {
            "kind": "generic",
            "check": str(raw.get("check") or raw.get("kind") or det),
            "summary_kv": kv,
        }

    return {
        "finding_id": str(finding.finding_id),
        "detector": det,
        "severity": finding.severity,
        "original_severity": orig_sev,
        "title": str(finding.title),
        "evidence_summary": str(finding.evidence)[:500],
        "location": str(finding.location),
        "evidence": evidence,
    }
