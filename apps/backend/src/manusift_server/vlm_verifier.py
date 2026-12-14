"""Stage-2 Vision-Language Model (VLM) Visual Adjudication Service (P1.3).

Strictly adheres to control-plane boundary purity (ZERO heavy imports: no cv2,
PIL, PyMuPDF, or manusift_core). Delegates crop/montage generation to the
isolated worker subprocess (`prepare-visual-crops`), then sends base64 PNG
montages to any OpenAI-compatible Vision API to separate genuine experimental
image duplication/splicing from benign schematics, colorbars, and legends.
"""
from __future__ import annotations

import base64
import json
import math
import os
import re
from pathlib import Path
from typing import Any

import httpx

from .cas import CasStore
from .contracts import (
    CalibratedFinding,
    ScreenResult,
    Severity,
    Verdict,
    VlmAction,
    VlmClassification,
    VlmVerifyRequest,
    VlmVerifyResponse,
    VlmVisualAdjudication,
    VlmVisualCandidate,
)
from .jobs_db import JobStore
from .worker_manager import WorkerManager

_VALID_CLASSIFICATIONS: set[str] = {
    "confirmed_experimental_duplication",
    "confirmed_splicing_or_tampering",
    "benign_schematic_or_diagram",
    "benign_colorbar_or_legend",
    "benign_unrelated_similarity",
    "inconclusive",
}

_VLM_SYSTEM_PROMPT = (
    "You are an expert scientific image-integrity adjudicator reviewing a candidate "
    "visual match flagged by an offline forensic screening detector. "
    "Examine the provided figure montage carefully and distinguish genuine experimental "
    "manipulation (duplicated Western blot bands, microscopy fields, flow cytometry "
    "plots, histology tiles, gel splicing, or copy-move cloning) from benign publisher "
    "or scientific artifacts (repeated schematic icons, workflow boxes, axis/colorbar "
    "templates, legend symbols, institutional logos, or coincidentally similar plots).\n\n"
    "Respond ONLY with a valid JSON object matching this exact schema:\n"
    '{"classification": "<one of: confirmed_experimental_duplication | '
    "confirmed_splicing_or_tampering | benign_schematic_or_diagram | "
    'benign_colorbar_or_legend | benign_unrelated_similarity | inconclusive>", '
    '"confidence": <float 0.0..1.0>, '
    '"rationale": "<concise 1-2 sentence forensic explanation>"}'
)

_JSON_BLOCK_RE = re.compile(r"\{[\s\S]*\}")


def _parse_vlm_json(text: str) -> tuple[VlmClassification, float, str]:
    raw = (text or "").strip()
    m = _JSON_BLOCK_RE.search(raw)
    if not m:
        return "inconclusive", 0.0, f"Unparseable VLM response: {raw[:160]}"
    try:
        obj = json.loads(m.group(0))
    except ValueError:
        return "inconclusive", 0.0, f"Invalid JSON in VLM response: {raw[:160]}"
    cls = str(obj.get("classification") or "inconclusive").strip()
    if cls not in _VALID_CLASSIFICATIONS:
        cls = "inconclusive"
    try:
        conf = max(0.0, min(1.0, float(obj.get("confidence", 0.0))))
    except (TypeError, ValueError):
        conf = 0.0
    rationale = str(obj.get("rationale") or "").strip()[:400] or "No rationale provided."
    return cls, round(conf, 4), rationale  # type: ignore[return-value]


def _decide_action(
    classification: VlmClassification,
    confidence: float,
    *,
    promote_threshold: float,
    demote_threshold: float,
) -> tuple[VlmAction, Severity]:
    if classification in ("confirmed_experimental_duplication", "confirmed_splicing_or_tampering"):
        if confidence >= promote_threshold:
            return "promote_to_high", "high"
        return "keep_medium", "medium"
    if classification in (
        "benign_schematic_or_diagram",
        "benign_colorbar_or_legend",
        "benign_unrelated_similarity",
    ):
        if confidence >= demote_threshold:
            return "demote_to_info", "info"
        return "keep_medium", "medium"
    return "keep_medium", "medium"


def _recompute_verdict_from_findings(findings: list[CalibratedFinding]) -> tuple[Verdict, float]:
    h = sum(1 for f in findings if f.severity == "high")
    m = sum(1 for f in findings if f.severity == "medium")
    l = sum(1 for f in findings if f.severity == "low")
    verdict: Verdict = "flagged" if h >= 1 else ("suspect" if m >= 4 else "clean")
    raw_risk = 4.0 * h + 0.35 * min(m, 15) + 0.02 * l
    score = round(1.0 - math.exp(-raw_risk / 3.0), 4) if raw_risk > 0 else 0.0
    return verdict, score


class VlmVisualVerifier:
    """Control-plane Stage-2 VLM visual adjudicator for medium-tier image findings."""

    def __init__(self, *, cas: CasStore, jobs_db: JobStore, workers: WorkerManager) -> None:
        self.cas = cas
        self.jobs_db = jobs_db
        self.workers = workers

    def _resolve_vlm_config(self, req: VlmVerifyRequest) -> tuple[str, str, str]:
        api_key = (
            os.environ.get("MANUSIFT_VLM_API_KEY")
            or os.environ.get("MANUSIFT_LLM_API_KEY")
            or ""
        ).strip()
        base_url = (
            os.environ.get("MANUSIFT_VLM_BASE_URL")
            or os.environ.get("MANUSIFT_LLM_BASE_URL")
            or "https://api.openai.com/v1"
        ).strip().rstrip("/")
        model = (
            req.model
            or os.environ.get("MANUSIFT_VLM_MODEL")
            or os.environ.get("MANUSIFT_LLM_MODEL")
            or "gpt-4o-mini"
        ).strip()
        return api_key, base_url, model

    async def _call_vlm(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        cand: VlmVisualCandidate,
        png_bytes: bytes,
    ) -> tuple[VlmClassification, float, str]:
        b64 = base64.b64encode(png_bytes).decode("ascii")
        user_text = (
            f"Detector: {cand.detector}\n"
            f"Title: {cand.title}\n"
            f"Location: {cand.location}\n"
            f"Pages: {cand.pages}\n"
            "Adjudicate whether this visual match is genuine experimental image manipulation "
            "or a benign schematic/colorbar/legend/coincidental similarity."
        )
        payload: dict[str, Any] = {
            "model": model,
            "temperature": 0.0,
            "max_tokens": 300,
            "messages": [
                {"role": "system", "content": _VLM_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": user_text},
                        {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                    ],
                },
            ],
        }
        use_trust_env = not any(h in base_url for h in ("127.0.0.1", "localhost"))
        async with httpx.AsyncClient(timeout=45.0, trust_env=use_trust_env) as client:
            resp = await client.post(
                f"{base_url}/chat/completions",
                headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                json=payload,
            )
            resp.raise_for_status()
            data = resp.json()
            content = (
                ((data.get("choices") or [{}])[0].get("message") or {}).get("content")
                or ""
            )
            return _parse_vlm_json(str(content))

    async def verify_job(self, job_id: str, req: VlmVerifyRequest) -> VlmVerifyResponse:
        job = self.jobs_db.get(job_id)
        if job is None:
            raise KeyError(f"job_not_found:{job_id}")
        res_path = self.jobs_db.get_result_path(job_id)
        if res_path is None or not res_path.is_file():
            raise FileNotFoundError(f"job_result_not_ready:{job_id}")

        sr = ScreenResult.model_validate_json(res_path.read_text(encoding="utf-8"))
        prior_verdict: Verdict = sr.verdict
        prior_score: float = sr.score

        candidates = await self.workers.prepare_visual_crops(
            sr.doc_hash,
            res_path,
            max_candidates=req.max_candidates,
        )

        api_key, base_url, model = self._resolve_vlm_config(req)
        if not api_key:
            return VlmVerifyResponse(
                job_id=job_id,
                doc_hash=sr.doc_hash,
                mode="unconfigured_offline",
                model="",
                candidates_prepared=len(candidates),
                promoted_count=0,
                demoted_count=0,
                prior_verdict=prior_verdict,
                new_verdict=prior_verdict,
                prior_score=prior_score,
                new_score=prior_score,
                adjudications=[],
                candidates=candidates,
            )

        adjudications: list[VlmVisualAdjudication] = []
        severity_updates: dict[str, Severity] = {}
        promoted = 0
        demoted = 0

        for cand in candidates:
            art_path = self.cas.resolve_safe_artifact(cand.montage_artifact.rel_path)
            png_bytes = art_path.read_bytes()
            cls, conf, rationale = await self._call_vlm(
                api_key=api_key,
                base_url=base_url,
                model=model,
                cand=cand,
                png_bytes=png_bytes,
            )
            action, new_sev = _decide_action(
                cls,
                conf,
                promote_threshold=req.promote_confidence_threshold,
                demote_threshold=req.demote_confidence_threshold,
            )
            if action == "promote_to_high":
                promoted += 1
                severity_updates[cand.finding_id] = "high"
            elif action == "demote_to_info":
                demoted += 1
                severity_updates[cand.finding_id] = "info"
            adjudications.append(
                VlmVisualAdjudication(
                    finding_id=cand.finding_id,
                    detector=cand.detector,
                    prior_severity=cand.severity,
                    new_severity=new_sev,
                    classification=cls,
                    confidence=conf,
                    action=action,
                    rationale=rationale,
                    montage_artifact=cand.montage_artifact,
                )
            )

        new_verdict = prior_verdict
        new_score = prior_score
        if req.apply_verdict and severity_updates:
            updated_findings: list[CalibratedFinding] = []
            for f in sr.findings:
                if f.finding_id in severity_updates:
                    updated_findings.append(
                        f.model_copy(
                            update={
                                "original_severity": f.original_severity or f.severity,
                                "severity": severity_updates[f.finding_id],
                            }
                        )
                    )
                else:
                    updated_findings.append(f)
            sev_rank = {"info": 0, "low": 1, "medium": 2, "high": 3}
            f_sev_by_id = {f.finding_id: f.severity for f in updated_findings}
            updated_issues = []
            for iss in sr.issues:
                member_sevs = [f_sev_by_id[fid] for fid in iss.finding_ids if fid in f_sev_by_id]
                new_iss_sev = max(member_sevs, key=lambda s: sev_rank[s]) if member_sevs else iss.severity
                updated_issues.append(iss.model_copy(update={"severity": new_iss_sev}))
            new_verdict, new_score = _recompute_verdict_from_findings(updated_findings)
            updated_sr = sr.model_copy(
                update={
                    "findings": updated_findings,
                    "issues": updated_issues,
                    "verdict": new_verdict,
                    "score": new_score,
                }
            )
            tmp = res_path.with_name(f"{res_path.name}.vlm.tmp")
            tmp.write_text(updated_sr.model_dump_json(indent=2), encoding="utf-8")
            os.replace(tmp, res_path)
            self.jobs_db.update(job_id, verdict=new_verdict, score=new_score)

        return VlmVerifyResponse(
            job_id=job_id,
            doc_hash=sr.doc_hash,
            mode="vlm_verified",
            model=model,
            candidates_prepared=len(candidates),
            promoted_count=promoted,
            demoted_count=demoted,
            prior_verdict=prior_verdict,
            new_verdict=new_verdict,
            prior_score=prior_score,
            new_score=new_score,
            adjudications=adjudications,
            candidates=candidates,
        )
