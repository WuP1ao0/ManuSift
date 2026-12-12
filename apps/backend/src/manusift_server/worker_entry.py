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
from manusift_server.cas import CasStore
from manusift_server.contracts import (
    AggregatedIssue,
    ArtifactRef,
    CalibratedFinding,
    DocumentOverview,
    ImageSummary,
    JobProgressEvent,
    PageRenderResponse,
    ProbeResult,
    ScreenResult,
    ScreeningStepRecord,
    TableSliceResponse,
    TableSummary,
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
    if not abs_p.exists():
        _atomic_write_bytes(abs_p, data)
    return ArtifactRef(artifact_id=digest, rel_path=rel, mime_type=mime, width=w, height=h)


def _table_display_meta(tbl: Any, *, fallback_source: str = "") -> tuple[str, str]:
    tid = str(getattr(tbl, "table_id", "") or "")
    src_path = str(getattr(tbl, "source_path", "") or getattr(tbl, "source_file", "") or "")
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
    if ir_path.exists() and art_idx_path.exists() and manifest_path.exists():
        doc = pickle.loads(ir_path.read_bytes())
        raw_map = json.loads(art_idx_path.read_text(encoding="utf-8"))
        art_map = {
            (int(k.split(":")[0]), int(k.split(":")[1])): v
            for k, v in raw_map.items()
        }
        tb_path = cas.doc_dir(doc_hash) / "text_blocks.json"
        if not tb_path.exists():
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
        ip = Path(getattr(img, "image_path", "") or "")
        ref: ArtifactRef | None = None
        if ip.exists():
            ext = ip.suffix.lower() or ".png"
            mime = "image/jpeg" if ext in (".jpg", ".jpeg") else "image/png"
            ref = _store_blob(
                cas,
                ip.read_bytes(),
                ext=ext,
                mime=mime,
                w=getattr(img, "width", None),
                h=getattr(img, "height", None),
            )
            key = (int(img.page), int(img.index))
            art_map[key] = ref.model_dump()
            serializable_art[f"{key[0]}:{key[1]}"] = ref.model_dump()
        image_summaries.append(
            ImageSummary(
                page=int(getattr(img, "page", 0)),
                index=int(getattr(img, "index", 0)),
                width=getattr(img, "width", None),
                height=getattr(img, "height", None),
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
        companion_files=[cp.name for cp in companion_paths if cp.exists()],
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
    pdf_path = Path(args.pdf)
    companions = [Path(p) for p in (args.companion or [])]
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
    if not ir_path.exists():
        raise FileNotFoundError(f"Cached ParsedDoc IR missing for doc_hash={args.doc_hash}")

    t0 = time.perf_counter()
    doc = pickle.loads(ir_path.read_bytes())
    raw_map = json.loads(art_idx_path.read_text(encoding="utf-8")) if art_idx_path.exists() else {}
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
    if not ir_path.exists():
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
    )
    _atomic_write_text(Path(args.result_out), resp.model_dump_json(indent=2))


def cmd_search_text(args: argparse.Namespace) -> None:
    import re

    cas = CasStore(Path(args.cas_root))
    tb_path = cas.doc_dir(args.doc_hash) / "text_blocks.json"
    if tb_path.exists():
        blocks = json.loads(tb_path.read_text(encoding="utf-8"))
    else:
        ir_path = cas.ir_path(args.doc_hash)
        if not ir_path.exists():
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
    if not staged_pdf.exists():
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
    else:
        cmd_list_detectors(args)


if __name__ == "__main__":
    main()
