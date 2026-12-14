"""Isolated Forensic Worker subprocess for ManuSift v2.

This is the ONLY module in `manusift_server` that imports `manusift_core` (PyMuPDF, OpenCV,
SciPy, scikit-image, openpyxl). It runs inside an isolated child process spawned by
`worker_manager.py` and communicates progress strictly over a dedicated loopback TCP socket
(NEVER stdout), making it 100% immune to C/Python library stdout chatter and OOM crashes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pickle
import socket
import sys
import time
from pathlib import Path
from typing import Any

from manusift_core import (
    CoreConfig,
    ingest_document,
    list_registered_detectors,
    normalize_finding,
    run_screening,
    run_single_detector,
)
from manusift_core.contracts import ParsedDoc
from manusift_server.cas import CasStore
from manusift_server.path_utils import existing_file_path
from manusift_server.contracts import (
    AggregatedIssue,
    ArtifactRef,
    BBox,
    CalibratedFinding,
    DocumentOverview,
    EvidenceCoverageSummary,
    ImageSummary,
    JobProgressEvent,
    PageRenderResponse,
    ProbeResult,
    ScreenResult,
    ScreeningStepRecord,
    TableSliceResponse,
    TableSummary,
    VlmVisualCandidate,
)


class _EventChannel:
    def __init__(self, port: int) -> None:
        self._sock: socket.socket | None = None
        if port > 0:
            self._sock = socket.create_connection(("127.0.0.1", port), timeout=5.0)

    def emit(self, ev: JobProgressEvent) -> None:
        if self._sock is not None:
            self._sock.sendall((ev.model_dump_json() + "\n").encode("utf-8"))

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


def _store_blob(cas: CasStore, data: bytes, ext: str, mime: str, w: int | None = None, h: int | None = None) -> ArtifactRef:
    digest = hashlib.sha256(data).hexdigest()[:16]
    clean_ext = ext if ext.startswith(".") else f".{ext}"
    rel = f"blobs/{digest}{clean_ext}"
    abs_p = cas.root / rel
    if not abs_p.is_file():
        _atomic_write_bytes(abs_p, data)
    return ArtifactRef(artifact_id=digest, rel_path=rel, mime_type=mime, width=w, height=h)


def _table_display_meta(tbl: Any, *, fallback_source: str = "") -> tuple[str, str]:
    tid = str(getattr(tbl, "table_id", "") or "")
    src_path = str(getattr(tbl, "source_path", "") or getattr(tbl, "source_file", "") or "").strip()
    source_file = Path(src_path).name if src_path else fallback_source

    fig = str(getattr(tbl, "fig_name", "") or "").strip()
    sheet = str(getattr(tbl, "sheet_name", "") or "").strip()
    caption = str(getattr(tbl, "caption", "") or getattr(tbl, "title", "") or "").strip()
    kind = str(getattr(tbl, "source_kind", "") or "").strip()

    if fig and sheet and fig.lower() != sheet.lower():
        title = f"{sheet} — {fig}"
    elif fig:
        title = fig
    elif sheet:
        title = sheet
    elif caption:
        title = caption
    elif kind == "pdf_native":
        page_idx = getattr(tbl, "source_index", None)
        title = f"Page {int(page_idx) + 1} ({tid})" if isinstance(page_idx, int) else tid
    else:
        title = tid
    return title, source_file


def _write_text_blocks_cache(cas: CasStore, doc_hash: str, doc: Any) -> Path:
    tb_path = cas.doc_dir(doc_hash) / "text_blocks.json"
    blocks = [
        {"page": int(getattr(b, "page", 0)), "text": str(getattr(b, "text", "") or "")}
        for b in (getattr(doc, "text_blocks", []) or [])
        if str(getattr(b, "text", "") or "").strip()
    ]
    _atomic_write_text(tb_path, json.dumps(blocks, ensure_ascii=False))
    return tb_path


def _ingest_or_load_cas(
    cas: CasStore,
    *,
    pdf_path: Path,
    companion_paths: list[Path],
    doc_hash: str,
    config: CoreConfig,
) -> tuple[Any, dict[tuple[int, int], dict[str, Any]], bool, float]:
    ir_path = cas.ir_path(doc_hash)
    art_idx_path = cas.artifacts_index_path(doc_hash)
    manifest_path = cas.manifest_path(doc_hash)

    t0 = time.perf_counter()
    if ir_path.is_file() and art_idx_path.is_file() and manifest_path.is_file():
        try:
            doc = pickle.loads(ir_path.read_bytes())
            if not isinstance(doc, ParsedDoc):
                raise TypeError(f"cached IR has unexpected type: {type(doc).__name__}")
            for tbl in getattr(doc, "tables", None) or []:
                sk = str(getattr(tbl, "source_kind", "") or "").strip().lower()
                rows = getattr(tbl, "rows", None) or []
                if sk in ("xlsx", "csv") and rows:
                    if (
                        not hasattr(tbl, "row_source_numbers")
                        or not hasattr(tbl, "col_source_offset")
                        or not isinstance(tbl.row_source_numbers, (list, tuple))
                        or len(tbl.row_source_numbers) != len(rows)
                    ):
                        raise ValueError("stale_ir_missing_row_source_numbers")
            raw_map = json.loads(art_idx_path.read_text(encoding="utf-8"))
            if not isinstance(raw_map, dict):
                raise TypeError("artifacts index must be a mapping")
            art_map = {
                (int(k.split(":")[0]), int(k.split(":")[1])): v
                for k, v in raw_map.items()
            }
        except (
            OSError,
            EOFError,
            pickle.UnpicklingError,
            ImportError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
        ) as exc:
            sys.stderr.write(f"cas_cache_corrupt doc_hash={doc_hash} err={exc!r}; re-ingesting\n")
        else:
            tb_path = cas.doc_dir(doc_hash) / "text_blocks.json"
            if not tb_path.is_file():
                _write_text_blocks_cache(cas, doc_hash, doc)
            return doc, art_map, True, round((time.perf_counter() - t0) * 1000.0, 1)

    doc_dir = cas.doc_dir(doc_hash)
    doc_dir.mkdir(parents=True, exist_ok=True)
    work_dir = doc_dir / "work"
    doc = ingest_document(
        pdf_path,
        trace_id=doc_hash,
        work_dir=work_dir,
        companion_paths=companion_paths,
        config=config,
    )

    art_map: dict[tuple[int, int], dict[str, Any]] = {}
    serializable_art: dict[str, dict[str, Any]] = {}
    image_summaries: list[ImageSummary] = []

    for img in getattr(doc, "images", []) or []:
        ip = existing_file_path(getattr(img, "image_path", None))
        ref: ArtifactRef | None = None
        if ip is not None:
            ext = ip.suffix.lower() or ".png"
            mime = "image/jpeg" if ext in (".jpg", ".jpeg") else "image/png"
            try:
                ref = _store_blob(
                    cas,
                    ip.read_bytes(),
                    ext=ext,
                    mime=mime,
                    w=getattr(img, "width", None),
                    h=getattr(img, "height", None),
                )
            except OSError:
                ref = None
            if ref is not None:
                key = (int(img.page), int(img.index))
                art_map[key] = ref.model_dump()
                serializable_art[f"{key[0]}:{key[1]}"] = ref.model_dump()
        raw_bb = getattr(img, "bbox", None)
        img_bbox = (
            BBox(
                x0=float(raw_bb[0]),
                y0=float(raw_bb[1]),
                x1=float(raw_bb[2]),
                y1=float(raw_bb[3]),
                coord_space="pdf_pt",
            )
            if raw_bb is not None and len(raw_bb) == 4
            else None
        )
        image_summaries.append(
            ImageSummary(
                page=int(getattr(img, "page", 0)),
                index=int(getattr(img, "index", 0)),
                width=getattr(img, "width", None),
                height=getattr(img, "height", None),
                bbox=img_bbox,
                artifact=ref,
            )
        )

    table_summaries: list[TableSummary] = []
    for t_idx, tbl in enumerate(getattr(doc, "tables", []) or []):
        tid = str(getattr(tbl, "table_id", "") or f"table_{t_idx}")
        headers = [str(h) for h in (getattr(tbl, "headers", None) or [])]
        rows = getattr(tbl, "rows", None) or []
        col_count = len(headers) if headers else (max((len(r) for r in rows), default=0))
        tbl_title, tbl_source = _table_display_meta(tbl, fallback_source=pdf_path.name)
        table_summaries.append(
            TableSummary(
                table_id=tid,
                title=tbl_title or tid,
                source_file=tbl_source or pdf_path.name,
                row_count=len(rows),
                col_count=col_count,
                headers=headers[:50],
            )
        )

    pages_seen = {int(getattr(b, "page", 0)) for b in (getattr(doc, "text_blocks", []) or [])}
    pages_seen.update(int(getattr(i, "page", 0)) for i in (getattr(doc, "images", []) or []) if int(getattr(i, "page", 0)) < 1000)
    page_count = (max(pages_seen) + 1) if pages_seen else 0

    overview = DocumentOverview(
        doc_hash=doc_hash,
        source_filename=pdf_path.name,
        page_count=page_count,
        image_count=len(image_summaries),
        table_count=len(table_summaries),
        companion_files=[cp.name for cp in companion_paths if existing_file_path(cp) is not None],
        images=image_summaries,
        tables=table_summaries,
    )

    _atomic_write_bytes(ir_path, pickle.dumps(doc, protocol=pickle.HIGHEST_PROTOCOL))
    _atomic_write_text(art_idx_path, json.dumps(serializable_art, ensure_ascii=False, indent=2))
    _atomic_write_text(manifest_path, overview.model_dump_json(indent=2))
    _write_text_blocks_cache(cas, doc_hash, doc)

    return doc, art_map, False, round((time.perf_counter() - t0) * 1000.0, 1)


def cmd_screen(args: argparse.Namespace) -> None:
    cas = CasStore(Path(args.cas_root))
    pdf_path = existing_file_path(args.pdf)
    if pdf_path is None:
        raise FileNotFoundError(f"PDF not found or not a file: {args.pdf!r}")
    companions = [
        p for raw in (args.companion or []) if (p := existing_file_path(raw)) is not None
    ]
    doc_hash = args.doc_hash or cas.compute_doc_hash(pdf_path, companions)

    cfg = CoreConfig(
        cache_dir=cas.root / "_net_cache",
        fingerprint_index_path=None,
        crossref_enabled=False,
        openalex_enabled=False,
        das_resolution_enabled=False,
        finding_calibrate=True,
    )

    ch = _EventChannel(args.event_port)
    t_total0 = time.perf_counter()
    try:
        if args.inject_stdout_noise:
            print("NOISY LIBRARY STDOUT BANNER {{{ invalid json", flush=True)

        ch.emit(JobProgressEvent(
            event_type="job_started",
            job_id=args.job_id,
            stage="ingest",
            tier="ingest",
            progress_pct=0,
            message=f"Starting {args.tier} forensic screen",
        ))

        doc, art_map, cache_hit, parse_ms = _ingest_or_load_cas(
            cas, pdf_path=pdf_path, companion_paths=companions, doc_hash=doc_hash, config=cfg
        )
        ch.emit(JobProgressEvent(
            event_type="ingest_done",
            job_id=args.job_id,
            stage="ingest",
            tier="ingest",
            progress_pct=5,
            duration_ms=parse_ms,
            message=f"Ingest {'cache hit' if cache_hit else 'fresh parse'} ({parse_ms}ms)",
        ))

        cumulative_findings = 0

        def _on_step_start(
            dname: str,
            module_file: str,
            category: str,
            det_tier: str,
            idx: int,
            total: int,
        ) -> None:
            ch.emit(JobProgressEvent(
                event_type="detector_started",
                job_id=args.job_id,
                stage=dname,
                detector=dname,
                module_file=module_file,
                category=category,
                tier=det_tier,
                steps_done=idx - 1,
                steps_total=total,
                progress_pct=min(95, 5 + int(90 * (idx - 1) / max(total, 1))),
                cumulative_findings=cumulative_findings,
            ))

        def _on_step(step: Any, idx: int, total: int) -> None:
            nonlocal cumulative_findings
            if args.inject_delay_ms > 0:
                time.sleep(args.inject_delay_ms / 1000.0)
            if args.inject_crash_detector and step.detector == args.inject_crash_detector:
                os._exit(137)
            cumulative_findings += int(getattr(step, "finding_count", 0) or 0)
            ev_type = (
                "detector_done"
                if step.status == "done"
                else ("detector_skipped" if step.status == "skipped" else "detector_failed")
            )
            ch.emit(JobProgressEvent(
                event_type=ev_type,
                job_id=args.job_id,
                stage=step.detector,
                detector=step.detector,
                module_file=getattr(step, "module_file", ""),
                category=getattr(step, "category", "other"),
                tier=getattr(step, "tier", ""),
                steps_done=idx,
                steps_total=total,
                progress_pct=min(95, 5 + int(90 * idx / max(total, 1))),
                duration_ms=step.duration_ms,
                finding_count=step.finding_count,
                cumulative_findings=cumulative_findings,
                message=step.reason,
            ))

        if args.inject_crash_detector == "__before_screen__":
            os._exit(137)

        outcome = run_screening(
            doc,
            tier=args.tier,
            config=cfg,
            on_step=_on_step,
            on_step_start=_on_step_start,
        )

        typed_findings = [
            CalibratedFinding.model_validate(normalize_finding(f, art_map))
            for f in outcome.findings
        ]
        finding_detector_by_id = {f.finding_id: f.detector for f in typed_findings}
        typed_issues = [
            AggregatedIssue(
                issue_id=str(iss.issue_id),
                kind=str(iss.kind),
                severity=iss.severity,
                title=str(iss.title),
                member_count=int(getattr(iss, "member_count", len(iss.finding_ids))),
                finding_ids=list(iss.finding_ids),
                primary_detector=str(
                    getattr(iss, "primary_detector", "")
                    or next(
                        (finding_detector_by_id[fid] for fid in iss.finding_ids if fid in finding_detector_by_id),
                        "",
                    )
                ),
            )
            for iss in outcome.issues
        ]
        typed_steps = [
            ScreeningStepRecord(
                detector=s.detector,
                module_file=getattr(s, "module_file", ""),
                category=getattr(s, "category", "other"),
                tier=getattr(s, "tier", ""),
                status=s.status,
                duration_ms=s.duration_ms,
                finding_count=s.finding_count,
                reason=s.reason,
            )
            for s in outcome.steps
        ]

        cov_summary = (
            EvidenceCoverageSummary.model_validate(outcome.evidence_coverage.to_dict())
            if getattr(outcome, "evidence_coverage", None) is not None
            else None
        )
        result = ScreenResult(
            job_id=args.job_id,
            doc_hash=doc_hash,
            status="done",
            verdict=outcome.verdict,
            score=outcome.score,
            parse_ms=parse_ms,
            total_ms=round((time.perf_counter() - t_total0) * 1000.0, 1),
            cache_hit=cache_hit,
            finding_count=len(typed_findings),
            issue_count=len(typed_issues),
            findings=typed_findings,
            issues=typed_issues,
            detector_errors=outcome.detector_errors,
            steps=typed_steps,
            evidence_coverage=cov_summary,
        )
        _atomic_write_text(Path(args.result_out), result.model_dump_json(indent=2))

        ch.emit(JobProgressEvent(
            event_type="job_done",
            job_id=args.job_id,
            stage="done",
            steps_done=len(outcome.steps),
            steps_total=len(outcome.steps),
            progress_pct=100,
            duration_ms=result.total_ms,
            finding_count=result.finding_count,
            cumulative_findings=result.finding_count,
            message=f"verdict={result.verdict}, score={result.score}, issues={result.issue_count}",
        ))
    finally:
        ch.close()


def cmd_probe(args: argparse.Namespace) -> None:
    cas = CasStore(Path(args.cas_root))
    ir_path = cas.ir_path(args.doc_hash)
    art_idx_path = cas.artifacts_index_path(args.doc_hash)
    if not ir_path.is_file():
        raise FileNotFoundError(f"Cached ParsedDoc IR missing for doc_hash={args.doc_hash}")

    t0 = time.perf_counter()
    doc = pickle.loads(ir_path.read_bytes())
    raw_map = json.loads(art_idx_path.read_text(encoding="utf-8")) if art_idx_path.is_file() else {}
    art_map = {(int(k.split(":")[0]), int(k.split(":")[1])): v for k, v in raw_map.items()}
    cfg = CoreConfig(cache_dir=cas.root / "_net_cache", fingerprint_index_path=None)
    res = run_single_detector(doc, args.detector, config=cfg)
    if not res.ok:
        raise RuntimeError(res.error or f"detector {args.detector} failed")
    typed = [CalibratedFinding.model_validate(normalize_finding(f, art_map)) for f in res.findings]
    out = ProbeResult(
        doc_hash=args.doc_hash,
        detector=args.detector,
        cache_hit=True,
        parse_pdf_calls=0,
        duration_ms=round((time.perf_counter() - t0) * 1000.0, 1),
        findings=typed,
    )
    _atomic_write_text(Path(args.result_out), out.model_dump_json(indent=2))


def cmd_table_slice(args: argparse.Namespace) -> None:
    cas = CasStore(Path(args.cas_root))
    ir_path = cas.ir_path(args.doc_hash)
    if not ir_path.is_file():
        raise FileNotFoundError(f"Cached ParsedDoc IR missing for doc_hash={args.doc_hash}")

    doc = pickle.loads(ir_path.read_bytes())
    target = None
    for idx, tbl in enumerate(getattr(doc, "tables", []) or []):
        tid = str(getattr(tbl, "table_id", "") or f"table_{idx}")
        if tid == args.table_id:
            target = tbl
            break
    if target is None:
        raise KeyError(f"Table not found: {args.table_id}")

    headers = [str(h) for h in (getattr(target, "headers", None) or [])]
    all_rows = getattr(target, "rows", None) or []
    offset = max(0, int(args.offset))
    limit = max(1, min(int(args.limit), 500))
    sliced = [[str(c) if c is not None else "" for c in row] for row in all_rows[offset : offset + limit]]
    raw_row_nums = getattr(target, "row_source_numbers", None) or []
    sliced_row_nums = [int(x) for x in raw_row_nums[offset : offset + limit]]
    col_offset = int(getattr(target, "col_source_offset", 0) or 0)

    tbl_title, tbl_source = _table_display_meta(target, fallback_source="")
    resp = TableSliceResponse(
        doc_hash=args.doc_hash,
        table_id=args.table_id,
        title=tbl_title or args.table_id,
        source_file=tbl_source,
        headers=headers,
        rows=sliced,
        total_rows=len(all_rows),
        offset=offset,
        limit=limit,
        row_source_numbers=sliced_row_nums,
        col_source_offset=col_offset,
    )
    _atomic_write_text(Path(args.result_out), resp.model_dump_json(indent=2))


def cmd_search_text(args: argparse.Namespace) -> None:
    import re

    cas = CasStore(Path(args.cas_root))
    tb_path = cas.doc_dir(args.doc_hash) / "text_blocks.json"
    if tb_path.is_file():
        blocks = json.loads(tb_path.read_text(encoding="utf-8"))
    else:
        ir_path = cas.ir_path(args.doc_hash)
        if not ir_path.is_file():
            raise FileNotFoundError(f"Cached ParsedDoc IR missing for doc_hash={args.doc_hash}")
        doc = pickle.loads(ir_path.read_bytes())
        _write_text_blocks_cache(cas, args.doc_hash, doc)
        blocks = json.loads(tb_path.read_text(encoding="utf-8"))

    query = str(args.query or "")
    use_regex = bool(args.regex)
    limit = max(1, min(int(args.limit), 100))
    pattern = re.compile(query if use_regex else re.escape(query), re.IGNORECASE)

    matches: list[dict[str, Any]] = []
    total_hits = 0
    for blk in blocks:
        text = str(blk.get("text") or "")
        page = int(blk.get("page", 0))
        for m in pattern.finditer(text):
            total_hits += 1
            if len(matches) < limit:
                s = max(0, m.start() - 80)
                e = min(len(text), m.end() + 100)
                snip = re.sub(r"\s+", " ", text[s:e]).strip()
                matches.append(
                    {
                        "page": page,
                        "page_1based": page + 1,
                        "match": m.group(0),
                        "snippet": snip,
                    }
                )
    out = {
        "doc_hash": args.doc_hash,
        "query": query,
        "regex": use_regex,
        "match_count": total_hits,
        "truncated": total_hits > len(matches),
        "parse_pdf_calls": 0,
        "matches": matches,
    }
    _atomic_write_text(Path(args.result_out), json.dumps(out, ensure_ascii=False, indent=2))


def cmd_render_page(args: argparse.Namespace) -> None:
    import pymupdf

    cas = CasStore(Path(args.cas_root))
    staged_pdf = cas.doc_dir(args.doc_hash) / "work" / args.doc_hash / "inputs" / "original.pdf"
    if not staged_pdf.is_file():
        raise FileNotFoundError(f"Staged PDF not found for doc_hash={args.doc_hash}")

    dpi = max(72, min(int(args.dpi), 300))
    doc = pymupdf.open(staged_pdf)
    try:
        if args.page < 0 or args.page >= len(doc):
            raise IndexError(f"Page {args.page} out of range (0..{len(doc)-1})")
        page = doc[args.page]
        pix = page.get_pixmap(dpi=dpi, alpha=False)
        png_bytes = pix.tobytes("png")
        ref = _store_blob(cas, png_bytes, ext=".png", mime="image/png", w=pix.width, h=pix.height)
    finally:
        doc.close()

    resp = PageRenderResponse(doc_hash=args.doc_hash, page=args.page, dpi=dpi, artifact=ref)
    _atomic_write_text(Path(args.result_out), resp.model_dump_json(indent=2))


def cmd_prepare_visual_crops(args: argparse.Namespace) -> None:
    """Build side-by-side / region-highlighted PNG montages in CAS for Stage-2 VLM verification."""
    import io
    import pymupdf
    from PIL import Image, ImageDraw
    from manusift_core.postprocess.risk_scoring import CALIBRATED_MEDIUM_WEIGHTS

    cas = CasStore(Path(args.cas_root))
    res_path = existing_file_path(args.job_result)
    if res_path is None:
        raise FileNotFoundError(f"ScreenResult missing: {args.job_result}")
    sr = ScreenResult.model_validate_json(res_path.read_text(encoding="utf-8"))
    staged_pdf = cas.doc_dir(args.doc_hash) / "work" / args.doc_hash / "inputs" / "original.pdf"

    visual_dets = {
        "image_dup",
        "image_forensics",
        "image_sift_copymove",
        "panel_duplicate",
        "panel_dup",
        "page_raster_dup",
        "pdf_vector_curve_duplication",
    }

    def _prio(f: CalibratedFinding) -> tuple[float, str]:
        ev_d = f.evidence.model_dump()
        ch = f"image_forensics::{ev_d.get('sub_kind')}" if f.detector == "image_forensics" else f.detector
        w = CALIBRATED_MEDIUM_WEIGHTS.get(ch, CALIBRATED_MEDIUM_WEIGHTS.get(f.detector, 0.1))
        return (-w, f.finding_id)

    cands = [f for f in sr.findings if f.detector in visual_dets and f.severity == "medium"]
    cands.sort(key=_prio)
    max_cands = max(1, min(int(args.max_candidates), 20))

    pdf_doc = pymupdf.open(staged_pdf) if staged_pdf.is_file() else None
    out_items: list[dict[str, Any]] = []

    def _load_art_img(ref: Any) -> Image.Image | None:
        if ref is None:
            return None
        rel = getattr(ref, "rel_path", None) if not isinstance(ref, dict) else ref.get("rel_path")
        if not rel:
            return None
        try:
            p = cas.resolve_safe_artifact(str(rel))
            with Image.open(p) as im:
                return im.convert("RGB")
        except Exception:
            return None

    def _render_pdf_crop(page_idx: int | None, bbox: Any) -> Image.Image | None:
        if pdf_doc is None or page_idx is None or page_idx < 0 or page_idx >= len(pdf_doc):
            return None
        pg = pdf_doc[page_idx]
        clip = pg.rect
        if bbox is not None:
            bb = bbox.model_dump() if hasattr(bbox, "model_dump") else bbox
            if isinstance(bb, dict) and bb.get("coord_space") == "pdf_pt":
                r = pymupdf.Rect(float(bb["x0"]) - 8, float(bb["y0"]) - 8, float(bb["x1"]) + 8, float(bb["y1"]) + 8) & pg.rect
                if not r.is_empty and r.width >= 8 and r.height >= 8:
                    clip = r
        pix = pg.get_pixmap(dpi=144, clip=clip, alpha=False)
        return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)

    def _fit_panel(im: Image.Image, max_side: int = 480) -> Image.Image:
        w, h = im.size
        if max(w, h) > max_side:
            sc = max_side / float(max(w, h))
            im = im.resize((max(16, int(w * sc)), max(16, int(h * sc))), Image.Resampling.LANCZOS)
        return im

    def _draw_box_if_px(im: Image.Image, bbox: Any) -> Image.Image:
        if bbox is None:
            return im
        bb = bbox.model_dump() if hasattr(bbox, "model_dump") else bbox
        if not isinstance(bb, dict) or bb.get("coord_space") != "image_px":
            return im
        out = im.copy()
        draw = ImageDraw.Draw(out)
        draw.rectangle(
            [float(bb["x0"]), float(bb["y0"]), float(bb["x1"]), float(bb["y1"])],
            outline=(220, 38, 38),
            width=3,
        )
        return out

    try:
        for f in cands:
            if len(out_items) >= max_cands:
                break
            ev = f.evidence
            montage: Image.Image | None = None
            pages: list[int] = []
            if ev.kind == "image_pair":
                if ev.page_a is not None:
                    pages.append(int(ev.page_a))
                if ev.page_b is not None and int(ev.page_b) not in pages:
                    pages.append(int(ev.page_b))
                left = _load_art_img(ev.left_artifact) or _render_pdf_crop(ev.page_a, ev.bbox_a)
                right = _load_art_img(ev.right_artifact) or _render_pdf_crop(ev.page_b, ev.bbox_b)
                if left is not None and right is not None:
                    left = _fit_panel(_draw_box_if_px(left, ev.bbox_a))
                    right = _fit_panel(_draw_box_if_px(right, ev.bbox_b))
                    gap = 12
                    hdr = 26
                    mw = left.width + right.width + gap
                    mh = max(left.height, right.height) + hdr
                    canvas = Image.new("RGB", (mw, mh), (245, 245, 245))
                    draw = ImageDraw.Draw(canvas)
                    pa_lbl = f"P{(ev.page_a or 0) + 1}" if ev.page_a is not None else "Left"
                    pb_lbl = f"P{(ev.page_b or 0) + 1}" if ev.page_b is not None else "Right"
                    draw.text((8, 6), f"LEFT ({pa_lbl}) - {f.detector}", fill=(20, 20, 20))
                    draw.text((left.width + gap + 8, 6), f"RIGHT ({pb_lbl})", fill=(20, 20, 20))
                    canvas.paste(left, (0, hdr))
                    canvas.paste(right, (left.width + gap, hdr))
                    montage = canvas
                elif left is not None:
                    montage = _fit_panel(_draw_box_if_px(left, ev.bbox_a))
            elif ev.kind == "image_region":
                if ev.page is not None:
                    pages.append(int(ev.page))
                base_im = _load_art_img(ev.artifact)
                if base_im is not None:
                    im_box = base_im.copy()
                    for reg in ev.regions[:8]:
                        im_box = _draw_box_if_px(im_box, reg)
                    montage = _fit_panel(im_box, max_side=640)
                else:
                    first_reg = ev.regions[0] if ev.regions else None
                    crop = _render_pdf_crop(ev.page, first_reg)
                    if crop is not None:
                        montage = _fit_panel(crop, max_side=640)

            if montage is None:
                continue
            buf = io.BytesIO()
            montage.save(buf, format="PNG", optimize=True)
            ref = _store_blob(cas, buf.getvalue(), ext=".png", mime="image/png", w=montage.width, h=montage.height)
            cand_obj = VlmVisualCandidate(
                finding_id=f.finding_id,
                detector=f.detector,
                severity=f.severity,
                title=f.title,
                location=f.location,
                montage_artifact=ref,
                pages=pages,
            )
            out_items.append(cand_obj.model_dump())
    finally:
        if pdf_doc is not None:
            pdf_doc.close()

    _atomic_write_text(Path(args.result_out), json.dumps(out_items, ensure_ascii=False, indent=2))


def cmd_extract_phashes(args: argparse.Namespace) -> None:
    """Export non-degenerate image pHashes from cached ParsedDoc IR (zero PDF re-parse)."""
    cas = CasStore(Path(args.cas_root))
    ir_path = cas.ir_path(args.doc_hash)
    if not ir_path.is_file():
        raise FileNotFoundError(f"Cached ParsedDoc IR missing for doc_hash={args.doc_hash}")
    doc = pickle.loads(ir_path.read_bytes())
    entries: list[dict[str, Any]] = []
    for im in getattr(doc, "images", []) or []:
        ph = str(getattr(im, "phash", "") or "").strip().lower()
        if len(ph) != 16:
            continue
        w = int(getattr(im, "width", 0) or 0)
        h = int(getattr(im, "height", 0) or 0)
        if w < 48 or h < 48:
            continue
        entries.append(
            {
                "page": int(getattr(im, "page", 0)),
                "index": int(getattr(im, "index", 0)),
                "phash": ph,
                "width": w,
                "height": h,
            }
        )
    _atomic_write_text(Path(args.result_out), json.dumps(entries, ensure_ascii=False, indent=2))


def cmd_list_detectors(args: argparse.Namespace) -> None:
    _atomic_write_text(Path(args.result_out), json.dumps(list_registered_detectors(), indent=2))


def main() -> None:
    p = argparse.ArgumentParser(prog="manusift-worker")
    sub = p.add_subparsers(dest="cmd", required=True)

    ps = sub.add_parser("screen")
    ps.add_argument("--job-id", required=True)
    ps.add_argument("--pdf", required=True)
    ps.add_argument("--companion", action="append", default=[])
    ps.add_argument("--cas-root", required=True)
    ps.add_argument("--doc-hash", default="")
    ps.add_argument("--tier", choices=["fast", "full"], default="full")
    ps.add_argument("--event-port", type=int, default=0)
    ps.add_argument("--result-out", required=True)
    ps.add_argument("--inject-stdout-noise", action="store_true")
    ps.add_argument("--inject-crash-detector", default=None)
    ps.add_argument("--inject-delay-ms", type=int, default=0)

    pp = sub.add_parser("probe")
    pp.add_argument("--doc-hash", required=True)
    pp.add_argument("--detector", required=True)
    pp.add_argument("--cas-root", required=True)
    pp.add_argument("--result-out", required=True)

    pt = sub.add_parser("table-slice")
    pt.add_argument("--doc-hash", required=True)
    pt.add_argument("--table-id", required=True)
    pt.add_argument("--offset", type=int, default=0)
    pt.add_argument("--limit", type=int, default=100)
    pt.add_argument("--cas-root", required=True)
    pt.add_argument("--result-out", required=True)

    pr = sub.add_parser("render-page")
    pr.add_argument("--doc-hash", required=True)
    pr.add_argument("--page", type=int, required=True)
    pr.add_argument("--dpi", type=int, default=150)
    pr.add_argument("--cas-root", required=True)
    pr.add_argument("--result-out", required=True)

    pst = sub.add_parser("search-text")
    pst.add_argument("--doc-hash", required=True)
    pst.add_argument("--query", required=True)
    pst.add_argument("--regex", action="store_true")
    pst.add_argument("--limit", type=int, default=15)
    pst.add_argument("--cas-root", required=True)
    pst.add_argument("--result-out", required=True)

    pvc = sub.add_parser("prepare-visual-crops")
    pvc.add_argument("--doc-hash", required=True)
    pvc.add_argument("--job-result", required=True)
    pvc.add_argument("--max-candidates", type=int, default=6)
    pvc.add_argument("--cas-root", required=True)
    pvc.add_argument("--result-out", required=True)

    pep = sub.add_parser("extract-phashes")
    pep.add_argument("--doc-hash", required=True)
    pep.add_argument("--cas-root", required=True)
    pep.add_argument("--result-out", required=True)

    pl = sub.add_parser("list-detectors")
    pl.add_argument("--result-out", required=True)

    args = p.parse_args()
    if args.cmd == "screen":
        cmd_screen(args)
    elif args.cmd == "probe":
        cmd_probe(args)
    elif args.cmd == "table-slice":
        cmd_table_slice(args)
    elif args.cmd == "render-page":
        cmd_render_page(args)
    elif args.cmd == "search-text":
        cmd_search_text(args)
    elif args.cmd == "prepare-visual-crops":
        cmd_prepare_visual_crops(args)
    elif args.cmd == "extract-phashes":
        cmd_extract_phashes(args)
    else:
        cmd_list_detectors(args)


if __name__ == "__main__":
    main()
