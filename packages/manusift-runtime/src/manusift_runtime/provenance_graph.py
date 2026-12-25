"""Deterministic SQLite-backed Provenance Graph & Lineage Engine (Phase 3, P3-01).

Tracks the complete ``Paper -> Claim -> Target -> Artifact/Env -> ExecutionRun
-> VerificationCheck -> DecisionOverride/Blocker`` DAG inside :class:`StateDB`
using pure Python stdlib (zero heavy imports, zero ``pickle``).

Provides:
- Idempotent node/edge upserts with deterministic SHA-256 ``edge_id`` keys;
- Atomic end-to-end claim verification recording (``record_claim_verification``);
- Cycle-safe deterministic BFS claim lineage tracing (``trace_claim_lineage``);
- Causal downstream impact analysis (``trace_artifact_impact``);
- Compact, bounded, sorted JSON graph snapshots (``export_graph_snapshot``).
"""

from __future__ import annotations

import hashlib
import json
from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

from .state_db import StateDB

PROVENANCE_NODE_KINDS: frozenset[str] = frozenset(
    {
        "paper",
        "claim",
        "target_cell",
        "equation",
        "artifact",
        "env_build",
        "execution_run",
        "verification_check",
        "decision_override",
        "blocker",
    }
)

PROVENANCE_RELATIONS: frozenset[str] = frozenset(
    {
        "CONTAINS",
        "TARGETS",
        "USES_ARTIFACT",
        "BUILT_ENV",
        "EXECUTED_ON",
        "PRODUCED",
        "VERIFIED_BY",
        "OVERRIDDEN_BY",
        "BLOCKED_BY",
    }
)

_TARGET_KINDS: frozenset[str] = frozenset({"target_cell", "equation"})
_CLAIM_OR_TARGET_KINDS: frozenset[str] = frozenset({"claim", "target_cell", "equation"})


def compute_edge_id(bundle_id: str, src_id: str, dst_id: str, relation: str) -> str:
    """Compute a deterministic content-addressed ``edge_id`` for idempotent upserts."""
    raw = json.dumps(
        [bundle_id, src_id, dst_id, relation],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return f"edge_{hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]}"


def _require_non_empty(value: str, field_name: str) -> str:
    cleaned = str(value).strip()
    if not cleaned:
        raise ValueError(f"{field_name} must be a non-empty string")
    return cleaned


def _validate_node_kind(node_kind: str) -> str:
    if node_kind not in PROVENANCE_NODE_KINDS:
        allowed = ", ".join(sorted(PROVENANCE_NODE_KINDS))
        raise ValueError(f"Unknown provenance node_kind {node_kind!r}; expected one of: {allowed}")
    return node_kind


def _validate_relation(relation: str) -> str:
    if relation not in PROVENANCE_RELATIONS:
        allowed = ", ".join(sorted(PROVENANCE_RELATIONS))
        raise ValueError(f"Unknown provenance relation {relation!r}; expected one of: {allowed}")
    return relation


def _node_sort_key(node: Mapping[str, Any]) -> tuple[str, str]:
    return (str(node.get("node_kind", "")), str(node.get("node_id", "")))


def _edge_sort_key(edge: Mapping[str, Any]) -> tuple[str, str, str, str]:
    return (
        str(edge.get("src_id", "")),
        str(edge.get("relation", "")),
        str(edge.get("dst_id", "")),
        str(edge.get("edge_id", "")),
    )


class ProvenanceGraph:
    """Deterministic SQLite-backed provenance graph for reproduction lineage queries."""

    def __init__(self, db: StateDB) -> None:
        self.db = db

    def record_node(
        self,
        bundle_id: str,
        node_id: str,
        node_kind: str,
        label: str = "",
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Idempotently upsert one typed provenance node."""
        clean_bundle = _require_non_empty(bundle_id, "bundle_id")
        clean_node = _require_non_empty(node_id, "node_id")
        clean_kind = _validate_node_kind(node_kind)
        return self.db.upsert_provenance_node(
            node_id=clean_node,
            bundle_id=clean_bundle,
            node_kind=clean_kind,
            label=str(label),
            payload=payload,
        )

    def link(
        self,
        bundle_id: str,
        src_id: str,
        dst_id: str,
        relation: str,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Idempotently upsert a directed provenance edge with deterministic ``edge_id``."""
        clean_bundle = _require_non_empty(bundle_id, "bundle_id")
        clean_src = _require_non_empty(src_id, "src_id")
        clean_dst = _require_non_empty(dst_id, "dst_id")
        clean_rel = _validate_relation(relation)
        edge_id = compute_edge_id(clean_bundle, clean_src, clean_dst, clean_rel)
        return self.db.upsert_provenance_edge(
            edge_id=edge_id,
            bundle_id=clean_bundle,
            src_id=clean_src,
            dst_id=clean_dst,
            relation=clean_rel,
            metadata=metadata,
        )

    def record_claim_verification(
        self,
        bundle_id: str,
        *,
        claim_id: str,
        target_ids: Sequence[str] = (),
        run_id: str | None = None,
        env_digest: str | None = None,
        artifact_ids: Sequence[str] = (),
        check_id: str,
        verifier: str,
        status: str,
        decision_log_ids: Sequence[str] = (),
        blocker_codes: Sequence[str] = (),
    ) -> dict[str, Any]:
        """Atomically record an end-to-end claim verification lineage chain."""
        clean_bundle = _require_non_empty(bundle_id, "bundle_id")
        clean_claim = _require_non_empty(claim_id, "claim_id")
        clean_check = _require_non_empty(check_id, "check_id")
        clean_verifier = _require_non_empty(verifier, "verifier")
        clean_status = _require_non_empty(status, "status")

        clean_run = run_id.strip() if isinstance(run_id, str) and run_id.strip() else None
        clean_env = (
            env_digest.strip() if isinstance(env_digest, str) and env_digest.strip() else None
        )
        clean_targets = sorted({t.strip() for t in target_ids if isinstance(t, str) and t.strip()})
        clean_artifacts = sorted(
            {a.strip() for a in artifact_ids if isinstance(a, str) and a.strip()}
        )
        clean_decisions = sorted(
            {d.strip() for d in decision_log_ids if isinstance(d, str) and d.strip()}
        )
        clean_blockers = sorted(
            {b.strip() for b in blocker_codes if isinstance(b, str) and b.strip()}
        )

        existing_nodes = {n["node_id"]: n for n in self.db.list_provenance_nodes(clean_bundle)}
        existing_papers = [n for n in existing_nodes.values() if n["node_kind"] == "paper"]
        existing_papers.sort(key=_node_sort_key)

        node_specs: dict[str, dict[str, Any]] = {}
        edge_specs: dict[str, dict[str, Any]] = {}

        def _ensure_node(
            nid: str,
            default_kind: str,
            default_label: str,
            default_payload: Mapping[str, Any],
            *,
            overwrite: bool = False,
        ) -> None:
            prior = existing_nodes.get(nid)
            if prior is not None and not overwrite:
                merged_payload = dict(default_payload)
                merged_payload.update(prior.get("payload") or {})
                node_specs[nid] = {
                    "node_id": nid,
                    "bundle_id": clean_bundle,
                    "node_kind": prior["node_kind"],
                    "label": prior["label"] or default_label,
                    "payload": merged_payload,
                }
            else:
                node_specs[nid] = {
                    "node_id": nid,
                    "bundle_id": clean_bundle,
                    "node_kind": default_kind,
                    "label": default_label,
                    "payload": dict(default_payload),
                }

        def _add_edge(
            src: str,
            dst: str,
            rel: str,
            meta: Mapping[str, Any] | None = None,
        ) -> None:
            eid = compute_edge_id(clean_bundle, src, dst, rel)
            edge_specs[eid] = {
                "edge_id": eid,
                "bundle_id": clean_bundle,
                "src_id": src,
                "dst_id": dst,
                "relation": rel,
                "metadata": dict(meta or {}),
            }

        # 1. Paper root node
        if existing_papers:
            paper_id = str(existing_papers[0]["node_id"])
            paper_label = str(existing_papers[0]["label"] or paper_id)
            paper_payload = dict(existing_papers[0].get("payload") or {"bundle_id": clean_bundle})
        else:
            bundle_rec = self.db.get_bundle(clean_bundle)
            paper_id = clean_bundle
            paper_label = (
                str(bundle_rec["title"])
                if bundle_rec is not None and bundle_rec.get("title")
                else clean_bundle
            )
            paper_payload = {"bundle_id": clean_bundle}
            if bundle_rec is not None:
                paper_payload["doc_hash"] = bundle_rec["doc_hash"]
                if bundle_rec.get("pub_date"):
                    paper_payload["pub_date"] = bundle_rec["pub_date"]
        _ensure_node(paper_id, "paper", paper_label, paper_payload)

        # 2. Claim node
        _ensure_node(clean_claim, "claim", clean_claim, {"claim_id": clean_claim})
        _add_edge(paper_id, clean_claim, "CONTAINS")

        # 3. VerificationCheck node
        check_payload: dict[str, Any] = {
            "check_id": clean_check,
            "claim_id": clean_claim,
            "verifier": clean_verifier,
            "status": clean_status,
            "run_id": clean_run,
            "env_digest": clean_env,
        }
        _ensure_node(
            clean_check,
            "verification_check",
            f"{clean_verifier}:{clean_status}",
            check_payload,
            overwrite=True,
        )
        _add_edge(
            clean_claim,
            clean_check,
            "VERIFIED_BY",
            {"verifier": clean_verifier, "status": clean_status},
        )

        # 4. Target nodes (target_cell / equation)
        for tid in clean_targets:
            _ensure_node(tid, "target_cell", tid, {"target_id": tid})
            _add_edge(clean_claim, tid, "TARGETS")
            _add_edge(
                tid,
                clean_check,
                "VERIFIED_BY",
                {"verifier": clean_verifier, "status": clean_status},
            )

        # 5. Environment build node (optional)
        if clean_env is not None:
            env_rec = self.db.get_env_build(clean_env)
            env_payload: dict[str, Any] = {"env_digest": clean_env}
            if env_rec is not None:
                env_payload["backend"] = env_rec["backend"]
                env_payload["status"] = env_rec["status"]
                if env_rec.get("anchor_date"):
                    env_payload["anchor_date"] = env_rec["anchor_date"]
            _ensure_node(clean_env, "env_build", clean_env, env_payload)

        # 6. ExecutionRun node (optional)
        if clean_run is not None:
            run_rec = self.db.get_run(clean_run)
            run_payload: dict[str, Any] = {"run_id": clean_run}
            if run_rec is not None:
                run_payload["exit_code"] = run_rec["exit_code"]
                if run_rec.get("error_class"):
                    run_payload["error_class"] = run_rec["error_class"]
            _ensure_node(clean_run, "execution_run", clean_run, run_payload)
            _add_edge(clean_run, clean_check, "PRODUCED")
            if clean_env is not None:
                _add_edge(clean_run, clean_env, "EXECUTED_ON")
        elif clean_env is not None:
            _add_edge(clean_check, clean_env, "EXECUTED_ON")

        # 7. Artifact nodes
        for aid in clean_artifacts:
            _ensure_node(aid, "artifact", aid, {"artifact_id": aid})
            if clean_env is not None:
                _add_edge(aid, clean_env, "BUILT_ENV")
            if clean_run is not None:
                _add_edge(clean_run, aid, "USES_ARTIFACT")
            else:
                _add_edge(clean_claim, aid, "USES_ARTIFACT")
                _add_edge(clean_check, aid, "USES_ARTIFACT")

        # 8. DecisionOverride nodes
        for dec_id in clean_decisions:
            _ensure_node(dec_id, "decision_override", dec_id, {"decision_log_id": dec_id})
            _add_edge(clean_check, dec_id, "OVERRIDDEN_BY")

        # 9. Blocker nodes (bundle-scoped node_id prevents multi-bundle primary-key collisions)
        blocker_prefix = f"blocker:{clean_bundle}:"
        for bcode in clean_blockers:
            blocker_nid = bcode if bcode.startswith(blocker_prefix) else f"{blocker_prefix}{bcode}"
            code_label = bcode.removeprefix(blocker_prefix)
            _ensure_node(
                blocker_nid,
                "blocker",
                code_label,
                {"code": code_label, "bundle_id": clean_bundle},
            )
            _add_edge(clean_check, blocker_nid, "BLOCKED_BY")

        ordered_nodes = sorted(node_specs.values(), key=_node_sort_key)
        ordered_edges = sorted(edge_specs.values(), key=_edge_sort_key)
        saved_nodes, saved_edges = self.db.upsert_provenance_batch(ordered_nodes, ordered_edges)
        return {
            "bundle_id": clean_bundle,
            "paper_id": paper_id,
            "claim_id": clean_claim,
            "check_id": clean_check,
            "verifier": clean_verifier,
            "status": clean_status,
            "node_count": len(saved_nodes),
            "edge_count": len(saved_edges),
            "node_ids": sorted(n["node_id"] for n in saved_nodes),
            "edge_ids": sorted(e["edge_id"] for e in saved_edges),
        }

    def _load_bundle_graph(
        self, bundle_id: str
    ) -> tuple[
        dict[str, dict[str, Any]],
        dict[str, list[dict[str, Any]]],
        dict[str, list[dict[str, Any]]],
    ]:
        nodes = self.db.list_provenance_nodes(bundle_id)
        edges = self.db.list_provenance_edges(bundle_id)
        nodes_by_id: dict[str, dict[str, Any]] = {n["node_id"]: n for n in nodes}
        outgoing: dict[str, list[dict[str, Any]]] = {}
        incoming: dict[str, list[dict[str, Any]]] = {}
        for edge in edges:
            outgoing.setdefault(edge["src_id"], []).append(edge)
            incoming.setdefault(edge["dst_id"], []).append(edge)
        for edge_list in outgoing.values():
            edge_list.sort(key=lambda e: (e["relation"], e["dst_id"], e["edge_id"]))
        for edge_list in incoming.values():
            edge_list.sort(key=lambda e: (e["relation"], e["src_id"], e["edge_id"]))
        return nodes_by_id, outgoing, incoming

    def trace_claim_lineage(self, bundle_id: str, claim_id: str) -> dict[str, Any]:
        """Cycle-safe deterministic BFS returning full upstream/downstream claim lineage."""
        clean_bundle = _require_non_empty(bundle_id, "bundle_id")
        clean_claim = _require_non_empty(claim_id, "claim_id")
        nodes_by_id, outgoing, incoming = self._load_bundle_graph(clean_bundle)

        if clean_claim not in nodes_by_id:
            return {
                "bundle_id": clean_bundle,
                "claim_id": clean_claim,
                "found": False,
                "paper": None,
                "claim": None,
                "targets": [],
                "artifacts": [],
                "env_builds": [],
                "execution_runs": [],
                "verification_checks": [],
                "decision_overrides": [],
                "blockers": [],
                "nodes": [],
                "edges": [],
                "complete_chain": False,
            }

        visited_nodes: set[str] = {clean_claim}
        visited_edges: dict[str, dict[str, Any]] = {}

        # Upstream structural pass: Paper --CONTAINS--> Claim (does not fan out to sibling claims)
        up_queue: deque[str] = deque([clean_claim])
        up_seen: set[str] = {clean_claim}
        while up_queue:
            cur = up_queue.popleft()
            for edge in incoming.get(cur, ()):
                if edge["relation"] != "CONTAINS":
                    continue
                src_id = edge["src_id"]
                src_node = nodes_by_id.get(src_id)
                if src_node is None:
                    continue
                if src_node["node_kind"] not in ("paper", "claim"):
                    continue
                visited_edges[edge["edge_id"]] = edge
                visited_nodes.add(src_id)
                if src_id not in up_seen:
                    up_seen.add(src_id)
                    up_queue.append(src_id)

        # Downstream & provenance-support BFS starting strictly from claim_id
        queue: deque[tuple[str, bool]] = deque([(clean_claim, True)])

        def _visit(edge: dict[str, Any], nxt_id: str, direct_claim_scope: bool) -> None:
            if nxt_id not in nodes_by_id:
                return
            visited_edges[edge["edge_id"]] = edge
            if nxt_id not in visited_nodes:
                visited_nodes.add(nxt_id)
                queue.append((nxt_id, direct_claim_scope))

        while queue:
            cur_id, direct_claim_scope = queue.popleft()
            cur_kind = nodes_by_id[cur_id]["node_kind"]

            # Outgoing transitions
            for edge in outgoing.get(cur_id, ()):
                rel = edge["relation"]
                dst_id = edge["dst_id"]
                dst_node = nodes_by_id.get(dst_id)
                if dst_node is None:
                    continue
                dst_kind = dst_node["node_kind"]

                if cur_kind in _CLAIM_OR_TARGET_KINDS:
                    if rel in (
                        "TARGETS",
                        "VERIFIED_BY",
                        "USES_ARTIFACT",
                        "BUILT_ENV",
                        "EXECUTED_ON",
                        "PRODUCED",
                        "OVERRIDDEN_BY",
                        "BLOCKED_BY",
                    ):
                        next_direct = dst_kind in _TARGET_KINDS or (
                            dst_kind == "artifact" and rel == "USES_ARTIFACT"
                        )
                        _visit(edge, dst_id, next_direct)
                elif cur_kind == "verification_check":
                    if rel in (
                        "OVERRIDDEN_BY",
                        "BLOCKED_BY",
                        "USES_ARTIFACT",
                        "EXECUTED_ON",
                        "BUILT_ENV",
                        "VERIFIED_BY",
                    ):
                        _visit(edge, dst_id, False)
                elif cur_kind == "execution_run":
                    if rel in (
                        "EXECUTED_ON",
                        "USES_ARTIFACT",
                        "BUILT_ENV",
                        "OVERRIDDEN_BY",
                        "BLOCKED_BY",
                    ):
                        _visit(edge, dst_id, False)
                elif cur_kind == "env_build":
                    if rel in ("USES_ARTIFACT", "OVERRIDDEN_BY", "BLOCKED_BY"):
                        _visit(edge, dst_id, False)
                elif cur_kind == "artifact" and (
                    rel in ("USES_ARTIFACT", "OVERRIDDEN_BY", "BLOCKED_BY")
                    or (rel == "BUILT_ENV" and direct_claim_scope and dst_kind == "env_build")
                ):
                    _visit(edge, dst_id, False)

            # Incoming provenance-support transitions (never cross into sibling claims)
            for edge in incoming.get(cur_id, ()):
                rel = edge["relation"]
                src_id = edge["src_id"]
                src_node = nodes_by_id.get(src_id)
                if src_node is None:
                    continue
                src_kind = src_node["node_kind"]

                if cur_kind == "verification_check":
                    if (
                        rel == "PRODUCED" and src_kind in ("execution_run", "artifact", "env_build")
                    ) or (rel == "VERIFIED_BY" and src_kind == "execution_run"):
                        _visit(edge, src_id, False)
                elif cur_kind == "execution_run":
                    if rel == "EXECUTED_ON" and src_kind == "env_build":
                        _visit(edge, src_id, False)
                elif cur_kind == "env_build":
                    if rel == "BUILT_ENV" and src_kind == "artifact":
                        _visit(edge, src_id, False)
                elif (
                    cur_kind == "artifact"
                    and rel == "PRODUCED"
                    and src_kind in ("execution_run", "artifact")
                ):
                    _visit(edge, src_id, False)

        discovered_nodes = sorted(
            (nodes_by_id[nid] for nid in visited_nodes),
            key=_node_sort_key,
        )
        discovered_edges = sorted(visited_edges.values(), key=_edge_sort_key)

        papers = [n for n in discovered_nodes if n["node_kind"] == "paper"]
        paper = papers[0] if papers else None
        claim_node = nodes_by_id[clean_claim]
        targets = [n for n in discovered_nodes if n["node_kind"] in _TARGET_KINDS]
        artifacts = [n for n in discovered_nodes if n["node_kind"] == "artifact"]
        env_builds = [n for n in discovered_nodes if n["node_kind"] == "env_build"]
        execution_runs = [n for n in discovered_nodes if n["node_kind"] == "execution_run"]
        verification_checks = [
            n for n in discovered_nodes if n["node_kind"] == "verification_check"
        ]
        decision_overrides = [n for n in discovered_nodes if n["node_kind"] == "decision_override"]
        blockers = [n for n in discovered_nodes if n["node_kind"] == "blocker"]

        complete_chain = bool(
            paper is not None
            and claim_node is not None
            and targets
            and execution_runs
            and verification_checks
        )

        return {
            "bundle_id": clean_bundle,
            "claim_id": clean_claim,
            "found": True,
            "paper": paper,
            "claim": claim_node,
            "targets": targets,
            "artifacts": artifacts,
            "env_builds": env_builds,
            "execution_runs": execution_runs,
            "verification_checks": verification_checks,
            "decision_overrides": decision_overrides,
            "blockers": blockers,
            "nodes": discovered_nodes,
            "edges": discovered_edges,
            "complete_chain": complete_chain,
        }

    def trace_artifact_impact(self, bundle_id: str, start_node_id: str) -> dict[str, Any]:
        """Deterministic downstream causal traversal from an artifact, env, or code node."""
        clean_bundle = _require_non_empty(bundle_id, "bundle_id")
        clean_start = _require_non_empty(start_node_id, "start_node_id")
        nodes_by_id, outgoing, incoming = self._load_bundle_graph(clean_bundle)

        if clean_start not in nodes_by_id:
            return {
                "bundle_id": clean_bundle,
                "start_node_id": clean_start,
                "found": False,
                "start_node": None,
                "claims": [],
                "targets": [],
                "artifacts": [],
                "env_builds": [],
                "execution_runs": [],
                "verification_checks": [],
                "affected_node_ids": [],
                "affected_count": 0,
                "edges": [],
            }

        visited_nodes: set[str] = {clean_start}
        visited_edges: dict[str, dict[str, Any]] = {}
        queue: deque[str] = deque([clean_start])

        def _visit_impact(edge: dict[str, Any], nxt_id: str) -> None:
            if nxt_id not in nodes_by_id:
                return
            visited_edges[edge["edge_id"]] = edge
            if nxt_id not in visited_nodes:
                visited_nodes.add(nxt_id)
                queue.append(nxt_id)

        while queue:
            cur_id = queue.popleft()
            cur_kind = nodes_by_id[cur_id]["node_kind"]

            # Forward causal impact edges: src change impacts dst
            for edge in outgoing.get(cur_id, ()):
                rel = edge["relation"]
                dst_id = edge["dst_id"]
                dst_node = nodes_by_id.get(dst_id)
                if dst_node is None:
                    continue
                dst_kind = dst_node["node_kind"]

                if (
                    rel in ("BUILT_ENV", "PRODUCED")
                    or (rel == "CONTAINS" and cur_kind == "paper")
                    or (rel == "VERIFIED_BY" and cur_kind == "execution_run")
                    or (
                        rel == "EXECUTED_ON"
                        and cur_kind == "env_build"
                        and dst_kind == "execution_run"
                    )
                ):
                    _visit_impact(edge, dst_id)

            # Reverse dependency edges: dst change impacts src consumer/subject
            for edge in incoming.get(cur_id, ()):
                rel = edge["relation"]
                src_id = edge["src_id"]
                src_node = nodes_by_id.get(src_id)
                if src_node is None:
                    continue
                src_kind = src_node["node_kind"]

                if (
                    rel in ("USES_ARTIFACT", "TARGETS", "OVERRIDDEN_BY", "BLOCKED_BY")
                    or (rel == "EXECUTED_ON" and src_kind != "env_build")
                    or (rel == "VERIFIED_BY" and src_kind in _CLAIM_OR_TARGET_KINDS)
                ):
                    _visit_impact(edge, src_id)

        affected_nodes = sorted(
            (nodes_by_id[nid] for nid in visited_nodes if nid != clean_start),
            key=_node_sort_key,
        )
        traversed_edges = sorted(visited_edges.values(), key=_edge_sort_key)

        return {
            "bundle_id": clean_bundle,
            "start_node_id": clean_start,
            "found": True,
            "start_node": nodes_by_id[clean_start],
            "claims": [n for n in affected_nodes if n["node_kind"] == "claim"],
            "targets": [n for n in affected_nodes if n["node_kind"] in _TARGET_KINDS],
            "artifacts": [n for n in affected_nodes if n["node_kind"] == "artifact"],
            "env_builds": [n for n in affected_nodes if n["node_kind"] == "env_build"],
            "execution_runs": [n for n in affected_nodes if n["node_kind"] == "execution_run"],
            "verification_checks": [
                n for n in affected_nodes if n["node_kind"] == "verification_check"
            ],
            "affected_node_ids": sorted(n["node_id"] for n in affected_nodes),
            "affected_count": len(affected_nodes),
            "edges": traversed_edges,
        }

    def export_graph_snapshot(
        self,
        bundle_id: str,
        *,
        node_kind: str | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Export a compact, deterministically sorted JSON provenance graph snapshot."""
        clean_bundle = _require_non_empty(bundle_id, "bundle_id")
        if node_kind is not None:
            _validate_node_kind(node_kind)
        safe_limit = max(1, int(limit))

        all_nodes = self.db.list_provenance_nodes(clean_bundle, node_kind=node_kind)
        all_nodes.sort(key=_node_sort_key)
        kept_nodes = all_nodes[:safe_limit]

        all_bundle_edges = self.db.list_provenance_edges(clean_bundle)
        if node_kind is not None:
            kept_ids = {n["node_id"] for n in kept_nodes}
            matching_edges = [
                e for e in all_bundle_edges if e["src_id"] in kept_ids or e["dst_id"] in kept_ids
            ]
        else:
            matching_edges = all_bundle_edges
        matching_edges.sort(key=_edge_sort_key)
        kept_edges = matching_edges[:safe_limit]

        truncated = len(all_nodes) > len(kept_nodes) or len(matching_edges) > len(kept_edges)
        return {
            "bundle_id": clean_bundle,
            "node_kind": node_kind,
            "limit": safe_limit,
            "node_count": len(kept_nodes),
            "edge_count": len(kept_edges),
            "total_nodes": len(all_nodes),
            "total_edges": len(matching_edges),
            "truncated": truncated,
            "nodes": kept_nodes,
            "edges": kept_edges,
        }


__all__ = [
    "PROVENANCE_NODE_KINDS",
    "PROVENANCE_RELATIONS",
    "ProvenanceGraph",
    "compute_edge_id",
]
