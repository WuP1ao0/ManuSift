"""Normalize legacy detector Findings into strict, UI-ready structured evidence dictionaries.

Even for legacy detectors that emitted empty `raw={}` (e.g. `stat_pvalue`, `stat_grim`,
`image_noise_inconsistency`, `pdf_metadata`), this normalizer extracts structured numbers,
pages, and coordinates so the Tauri Evidence UI never needs to regex-parse raw strings.
"""
from __future__ import annotations

import json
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

_VALID_COORD_SPACES = ("normalized", "pdf_pt", "image_px")


def _safe_float(v: Any) -> float | None:
    try:
        if isinstance(v, bool) or v is None:
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _safe_int(v: Any) -> int | None:
    try:
        if isinstance(v, bool) or v is None:
            return None
        return int(v)
    except (TypeError, ValueError):
        return None


def _to_bbox(
    val: Any,
    *,
    default_space: str = "image_px",
    xywh: bool = False,
) -> dict[str, Any] | None:
    if isinstance(val, dict):
        x0 = _safe_float(val.get("x0"))
        y0 = _safe_float(val.get("y0"))
        x1 = _safe_float(val.get("x1"))
        y1 = _safe_float(val.get("y1"))
        if None not in (x0, y0, x1, y1):
            space = str(val.get("coord_space") or default_space)
            if space not in _VALID_COORD_SPACES:
                space = default_space
            return {"x0": x0, "y0": y0, "x1": x1, "y1": y1, "coord_space": space}
        x = _safe_float(val.get("x"))
        y = _safe_float(val.get("y"))
        w = _safe_float(val.get("w", val.get("width")))
        h = _safe_float(val.get("h", val.get("height")))
        if None not in (x, y, w, h):
            return {"x0": x, "y0": y, "x1": x + w, "y1": y + h, "coord_space": default_space}
        return None

    if isinstance(val, (list, tuple)) and len(val) == 4:
        nums = [_safe_float(c) for c in val]
        if any(n is None for n in nums):
            return None
        a, b, c, d = nums[0], nums[1], nums[2], nums[3]
        assert a is not None and b is not None and c is not None and d is not None
        if xywh:
            return {"x0": a, "y0": b, "x1": a + c, "y1": b + d, "coord_space": default_space}
        return {"x0": a, "y0": b, "x1": c, "y1": d, "coord_space": default_space}
    return None


def _lookup_artifact(
    art_map: dict[tuple[int, int], dict[str, Any]],
    page: int | None,
    idx: int | None,
    *,
    allow_page_fallback: bool = False,
) -> dict[str, Any] | None:
    if page is None:
        return None
    if idx is not None and idx >= 0:
        hit = art_map.get((page, idx))
        if hit is not None:
            return hit
        if page > 0:
            hit = art_map.get((page - 1, idx))
            if hit is not None:
                return hit
    if allow_page_fallback:
        for (ap, _ai), ref in sorted(art_map.items()):
            if ap == page:
                return ref
    return None


def normalize_finding(
    finding: Finding,
    image_artifacts: dict[tuple[int, int], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Convert a `Finding` into a strict discriminated-union dict matching v2 contracts."""
    raw: dict[str, Any] = finding.raw if isinstance(finding.raw, dict) else {}
    ev_text = str(finding.evidence or "")
    ev_json: dict[str, Any] = {}
    if ev_text.lstrip().startswith("{"):
        try:
            parsed_ev = json.loads(ev_text)
            if isinstance(parsed_ev, dict):
                ev_json = parsed_ev
        except ValueError:
            pass
    merged: dict[str, Any] = {**ev_json, **raw}

    det = str(finding.detector)
    art_map = image_artifacts or {}

    cal = merged.get("calibration") if isinstance(merged.get("calibration"), dict) else {}
    orig_sev = cal.get("prior_severity") or cal.get("original_severity")
    if orig_sev not in ("info", "low", "medium", "high"):
        orig_sev = None

    evidence: dict[str, Any]
    if (
        det
        in (
            "image_dup",
            "page_raster_dup",
            "panel_dup",
            "panel_duplicate",
            "cross_paper_image",
            "image_ssim",
            "imagehash_ahash",
            "imagehash_dhash",
            "imagehash_phash",
            "imagehash_whash",
        )
        or (det == "image_forensics" and ("image_a" in merged and "image_b" in merged))
    ):
        img_a = merged.get("image_a") if isinstance(merged.get("image_a"), dict) else {}
        img_b = merged.get("image_b") if isinstance(merged.get("image_b"), dict) else {}
        is_same_img_panel = det == "panel_duplicate"
        is_cross_paper = det == "cross_paper_image"
        is_imagehash = det.startswith("imagehash_")

        pa = _safe_int(img_a.get("page", merged.get("page_a", merged.get("page"))))
        if is_cross_paper:
            pb = _safe_int(merged.get("matched_page", img_b.get("page", merged.get("page_b"))))
        else:
            pb = _safe_int(img_b.get("page", merged.get("page_b", merged.get("page") if is_same_img_panel else None)))

        ia = _safe_int(
            img_a.get(
                "index",
                merged.get(
                    "image_index_a",
                    merged.get("index", merged.get("image_index")) if is_same_img_panel else None,
                ),
            )
        )
        if is_cross_paper:
            ib = _safe_int(merged.get("matched_index", img_b.get("index")))
        else:
            ib = _safe_int(
                img_b.get(
                    "index",
                    merged.get(
                        "image_index_b",
                        merged.get("index", merged.get("image_index")) if is_same_img_panel else None,
                    ),
                )
            )

        if is_same_img_panel:
            bbox_a = _to_bbox(merged.get("panel_a", merged.get("bbox_a")), xywh=not isinstance(merged.get("panel_a", merged.get("bbox_a")), dict))
            bbox_b = _to_bbox(merged.get("panel_b", merged.get("bbox_b")), xywh=not isinstance(merged.get("panel_b", merged.get("bbox_b")), dict))
        else:
            raw_bba = merged.get("bbox_a")
            raw_bbb = merged.get("bbox_b")
            bbox_a = _to_bbox(raw_bba, xywh=not isinstance(raw_bba, dict))
            bbox_b = _to_bbox(raw_bbb, xywh=not isinstance(raw_bbb, dict))

        left_art = _lookup_artifact(art_map, pa, ia, allow_page_fallback=is_imagehash)
        right_art = (
            None
            if is_cross_paper
            else _lookup_artifact(art_map, pb, ib, allow_page_fallback=is_imagehash)
        )

        hamming = _safe_int(
            merged.get(
                "hamming",
                merged.get("hash_distance", merged.get("phash_hamming", merged.get("phash"))),
            )
        )
        algo = str(
            merged.get("algorithm")
            or merged.get("transform")
            or merged.get("kind")
            or merged.get("backend")
            or det
        )
        evidence = {
            "kind": "image_pair",
            "algorithm": algo,
            "page_a": pa,
            "page_b": pb,
            "image_index_a": ia,
            "image_index_b": ib,
            "left_artifact": left_art,
            "right_artifact": right_art,
            "overlay_artifact": None,
            "bbox_a": bbox_a,
            "bbox_b": bbox_b,
            "hamming_distance": hamming,
            "match_count": _safe_int(merged.get("match_count")),
            "inlier_count": _safe_int(merged.get("inlier_count", merged.get("ransac_inliers"))),
            "ransac_model": (
                str(merged["ransac_model"])
                if merged.get("ransac_model") is not None
                else (
                    str(merged["transform"])
                    if merged.get("transform") is not None and det in ("panel_duplicate", "panel_dup")
                    else None
                )
            ),
        }
    elif det in (
        "image_forensics",
        "image_sift_copymove",
        "image_noise_inconsistency",
        "ai_generated_figure",
        "pdf_occlusion_and_clipped_images",
        "pdf_vector_curve_duplication",
        "image_statistics",
        "chart_data_extract",
    ):
        p = _safe_int(merged.get("page"))
        idx = _safe_int(merged.get("index", merged.get("image_index")))
        if p is None:
            mp = _RE_PAGE_NUM.search(finding.location or "")
            if mp:
                p = max(0, int(mp.group(1)) - 1)
        if idx is None:
            mi = _RE_IMG_IDX.search(finding.location or "")
            if mi:
                idx = int(mi.group(1))

        regions: list[dict[str, Any]] = []
        raw_regions = merged.get("regions")
        if isinstance(raw_regions, list) and raw_regions:
            for reg in raw_regions:
                bb = _to_bbox(reg, xywh=True)
                if bb is not None:
                    regions.append(bb)
        else:
            for rk, is_xywh in (
                ("bbox", False),
                ("bbox_b", False),
                ("bbox_a", True),
            ):
                if rk in merged:
                    bb = _to_bbox(
                        merged[rk],
                        default_space="pdf_pt" if det.startswith("pdf_") else "image_px",
                        xywh=(is_xywh and not isinstance(merged[rk], dict)),
                    )
                    if bb is not None:
                        regions.append(bb)
            if det == "image_sift_copymove" and "bbox_b" in merged and not isinstance(merged["bbox_b"], dict):
                regions = [
                    bb
                    for bb in (
                        _to_bbox(merged.get("bbox_a"), xywh=True),
                        _to_bbox(merged.get("bbox_b"), xywh=True),
                    )
                    if bb is not None
                ]
            if not regions and det == "image_noise_inconsistency":
                outliers = merged.get("outliers")
                bs = _safe_int(merged.get("block_size")) or 32
                if isinstance(outliers, list):
                    for o in outliers[:32]:
                        if isinstance(o, dict):
                            rr = _safe_int(o.get("row"))
                            cc = _safe_int(o.get("col"))
                            if rr is not None and cc is not None:
                                regions.append(
                                    {
                                        "x0": float(cc * bs),
                                        "y0": float(rr * bs),
                                        "x1": float((cc + 1) * bs),
                                        "y1": float((rr + 1) * bs),
                                        "coord_space": "image_px",
                                    }
                                )

        metrics: dict[str, float] = {}
        for mk in (
            "ela_global_std",
            "ela_max_local_std",
            "ghost_strength",
            "risk_score",
            "threshold",
            "keypoint_count",
            "match_count",
            "largest_cluster",
            "ransac_inliers",
            "outlier_count",
            "split_ratio",
            "visible_ratio",
            "hidden_std",
            "rms_dist",
            "residual_r",
            "vertex_count",
            "page_b",
        ):
            fv = _safe_float(merged.get(mk))
            if fv is not None:
                metrics[mk] = fv
        blocks = _RE_BLOCKS.findall(finding.location or "")
        if blocks and "outlier_count" not in metrics:
            metrics["anomalous_block_count"] = float(len(blocks))

        evidence = {
            "kind": "image_region",
            "sub_kind": str(merged.get("check") or merged.get("kind") or det),
            "page": p,
            "image_index": idx if (idx is not None and idx >= 0) else None,
            "artifact": _lookup_artifact(art_map, p, idx),
            "heatmap_artifact": None,
            "regions": regions,
            "metrics": metrics,
        }
    elif det.startswith("table_") or det in (
        "source_data_consistency",
        "xlsx_xml_formula_forensics",
        "figure_table_consistency",
    ):
        left_table_raw = merged.get("left_table", merged.get("table", merged.get("sheet")))
        if left_table_raw is None and merged.get("file"):
            left_table_raw = merged.get("file")
        elif merged.get("file") and merged.get("sheet") and left_table_raw == merged.get("sheet"):
            left_table_raw = f"{merged['file']}::{merged['sheet']}"
        left_col_raw = merged.get(
            "left_column",
            merged.get("column", merged.get("cell", merged.get("label"))),
        )
        right_table_raw = merged.get("right_table", merged.get("table_b"))
        right_col_raw = merged.get("right_column", merged.get("column_b"))

        p_val = _safe_float(merged.get("p_raw", merged.get("pvalue", merged.get("p_value"))))
        q_bh = _safe_float(merged.get("q_bh"))
        sample_n = _safe_int(
            merged.get(
                "n",
                merged.get(
                    "total_numeric",
                    merged.get(
                        "series_len",
                        merged.get(
                            "source_total",
                            merged.get("numeric_cells"),
                        ),
                    ),
                ),
            )
        )
        if isinstance(merged.get("tests"), list) and merged["tests"]:
            best_t = min(
                (t for t in merged["tests"] if isinstance(t, dict)),
                key=lambda t: _safe_float(t.get("q_bh")) if _safe_float(t.get("q_bh")) is not None else 1.0,
                default=None,
            )
            if isinstance(best_t, dict):
                if p_val is None:
                    p_val = _safe_float(best_t.get("p_raw"))
                if q_bh is None:
                    q_bh = _safe_float(best_t.get("q_bh"))
                if sample_n is None:
                    sample_n = _safe_int(best_t.get("n"))

        tbl_page = _safe_int(merged.get("page"))
        if tbl_page is None:
            mp = _RE_PAGE_NUM.search(finding.location or "")
            if mp:
                tbl_page = max(0, int(mp.group(1)) - 1)
        tbl_bbox = _to_bbox(merged.get("bbox"), default_space="pdf_pt")

        evidence = {
            "kind": "table_relation",
            "check": str(merged.get("check") or merged.get("kind") or det),
            "page": tbl_page,
            "bbox": tbl_bbox,
            "left_table": str(left_table_raw) if left_table_raw is not None else None,
            "left_column": str(left_col_raw) if left_col_raw is not None else None,
            "right_table": str(right_table_raw) if right_table_raw is not None else None,
            "right_column": str(right_col_raw) if right_col_raw is not None else None,
            "sample_size": sample_n,
            "match_fraction": _safe_float(
                merged.get(
                    "match_fraction",
                    merged.get(
                        "overlap",
                        merged.get(
                            "round_ratio",
                            merged.get("monotonicity", merged.get("rel_diff")),
                        ),
                    ),
                )
            ),
            "offset": _safe_float(
                merged.get(
                    "offset",
                    merged.get(
                        "integer_offset",
                        merged.get("max_jump", merged.get("constant")),
                    ),
                )
            ),
            "ratio": _safe_float(
                merged.get("ratio", merged.get("mad", merged.get("excess_mad")))
            ),
            "p_value": p_val,
            "q_bh": q_bh,
            "pubpeer_pattern": str(merged["pubpeer_pattern"]) if merged.get("pubpeer_pattern") is not None else None,
        }
    elif det.startswith("stat_") or det in ("figure_grim", "figure_stat_text", "forest_plot"):
        rep_val = _safe_float(
            merged.get(
                "reported_p",
                merged.get(
                    "p_reported",
                    merged.get(
                        "reported",
                        merged.get(
                            "reported_mean",
                            merged.get(
                                "mean",
                                merged.get(
                                    "percentage",
                                    merged.get(
                                        "percent",
                                        merged.get("estimate", merged.get("p_combined")),
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
            )
        )
        rec_val = _safe_float(
            merged.get(
                "computed_p",
                merged.get(
                    "p_computed",
                    merged.get(
                        "expected",
                        merged.get(
                            "expected_midpoint",
                            merged.get(
                                "expected_sd",
                                merged.get(
                                    "implied_count",
                                    merged.get(
                                        "expected_count",
                                        merged.get("z_stouffer", merged.get("deviation")),
                                    ),
                                ),
                            ),
                        ),
                    ),
                ),
            )
        )
        n_val = _safe_int(
            merged.get(
                "n",
                merged.get(
                    "sample_n",
                    merged.get(
                        "n_used",
                        merged.get("k_variables", merged.get("df")),
                    ),
                ),
            )
        )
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

        test_type = (
            str(merged.get("check") or det)
            if det in ("stat_clinical_integrity", "forest_plot")
            else det
        )
        evidence = {
            "kind": "stat_check",
            "test_type": test_type,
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
        "bio_misidentified_cell_lines",
        "bio_nucleotide_reagent_screen",
        "pdf_hidden_prompt_injection",
    ):
        page_val = _safe_int(merged.get("sample_block_page", merged.get("page")))
        if page_val is None:
            mp = _RE_PAGE_NUM.search(finding.location or "")
            if mp:
                page_val = int(mp.group(1))
        phrase_val = merged.get("phrase")
        if phrase_val is None and merged.get("cell_line") is not None:
            phrase_val = merged.get("cell_line")
        evidence = {
            "kind": "text_span",
            "check": str(merged.get("check") or merged.get("kind") or det),
            "page": page_val,
            "phrase": str(phrase_val) if phrase_val is not None else None,
            "count": _safe_int(merged.get("count", merged.get("occurrences"))) or 1,
            "bbox": _to_bbox(merged.get("bbox"), default_space="pdf_pt"),
        }
    elif det in ("metadata", "pdf_metadata", "supplementary"):
        src_file = merged.get("source_file", merged.get("file"))
        field_val = merged.get("field", merged.get("check"))
        val = merged.get("value")
        evidence = {
            "kind": "metadata",
            "source_file": str(src_file) if src_file is not None else None,
            "field": str(field_val) if field_val is not None else (finding.location or None),
            "value": str(val) if val is not None else str(finding.evidence or "")[:200],
        }
    else:
        kv = {
            k: v
            for k, v in merged.items()
            if isinstance(v, (str, int, float, bool)) or v is None
        }
        evidence = {
            "kind": "generic",
            "check": str(merged.get("check") or merged.get("kind") or det),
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
