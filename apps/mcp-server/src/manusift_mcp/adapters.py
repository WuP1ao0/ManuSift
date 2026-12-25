"""Built-in adapter registry & progressive discovery metadata for ``adapter_catalog``.

Zero heavy imports: optional ``manusift_core.detectors`` entry-point plugins are
inspected purely via ``importlib.metadata.entry_points`` metadata (never loaded
into the Layer 3 control plane).
"""

from __future__ import annotations

from importlib.metadata import entry_points
from typing import Any

ADAPTER_REGISTRY: dict[str, dict[str, Any]] = {
    # ------------------------------------------------------------------
    # Deterministic Verifiers (MVP v1 available + Phase 2 declared stubs)
    # ------------------------------------------------------------------
    "table_numeric_diff": {
        "adapter_id": "table_numeric_diff",
        "kind": "verifier",
        "version": "0.4.0",
        "status": "available",
        "execution_mode": "worker",
        "summary": "Key-aligned cell-by-cell half-ULP & tolerance table diff with fail-closed 100x unit-scale escalation.",
        "capabilities": [
            "half_ulp_bounds",
            "key_alignment",
            "transpose_detection",
            "unit_ambiguity_escalation",
        ],
        "param_schema": {
            "type": "object",
            "required": ["reproduced_source"],
            "properties": {
                "table_id": {"type": "string", "description": "Cached paper table_id in bundle_id"},
                "paper_table": {
                    "type": "object",
                    "description": "Inline paper table {headers, rows}",
                },
                "reproduced_source": {
                    "description": "Path to reproduced CSV/XLSX or inline {headers, rows} table"
                },
                "key_cols": {"type": "array", "items": {"type": "string"}},
                "rtol": {"type": "number", "default": 1e-3},
                "atol": {"type": "number", "default": 1e-6},
                "allow_transpose": {"type": "boolean", "default": True},
                "allow_pct_scale": {"type": "boolean", "default": True},
            },
        },
    },
    "stat_recompute": {
        "adapter_id": "stat_recompute",
        "kind": "verifier",
        "version": "0.4.0",
        "status": "available",
        "execution_mode": "in_process",
        "summary": "Sub-1ms pure-stdlib recomputation for t, F, chi2, z, r, OR/HR/RR CI, GRIM, GRIMMER, DEBIT, and k/n.",
        "capabilities": [
            "statcheck",
            "grim",
            "grimmer",
            "debit",
            "or_ci",
            "ulp_rounding_intervals",
        ],
        "param_schema": {
            "type": "object",
            "required": ["test_type"],
            "properties": {
                "test_type": {
                    "type": "string",
                    "enum": [
                        "z",
                        "t",
                        "F",
                        "r",
                        "chi2",
                        "OR_CI",
                        "GRIM",
                        "GRIMMER",
                        "DEBIT",
                        "k_over_n",
                    ],
                },
                "stat_value": {"type": "number"},
                "df": {"type": "number", "default": 1},
                "df2": {"type": "number"},
                "reported_p": {"type": "number"},
                "p_op": {"type": "string", "default": "="},
                "sd": {"type": "number"},
                "ci_low": {"type": "number"},
                "ci_high": {"type": "number"},
                "k": {"type": "integer"},
                "n": {"type": "integer"},
                "decimals": {"type": "integer"},
                "alpha": {"type": "number", "default": 0.05},
            },
        },
    },
    "doc_stats": {
        "adapter_id": "doc_stats",
        "kind": "verifier",
        "version": "0.4.0",
        "status": "available",
        "execution_mode": "worker",
        "summary": "Document-wide statistical consistency audit (statcheck, GRIM/GRIMMER/DEBIT, OR-CI, k/n) over cached bundle IR.",
        "capabilities": ["document_statcheck", "table_grim_grimmer_debit", "or_ci_audit"],
        "param_schema": {
            "type": "object",
            "properties": {
                "bundle_id": {"type": "string", "description": "Ingested bundle identifier"},
            },
        },
    },
    "xlsx_eval": {
        "adapter_id": "xlsx_eval",
        "kind": "verifier",
        "version": "0.4.0",
        "status": "available",
        "execution_mode": "worker",
        "summary": "Bounded OOXML spreadsheet formula evaluator comparing computed formula outputs against cached cell values.",
        "capabilities": ["ooxml_formula_eval", "cached_value_diff", "replicate_summary_crosscheck"],
        "param_schema": {
            "type": "object",
            "properties": {
                "xlsx_path": {
                    "type": "string",
                    "description": "Path to .xlsx/.xlsm workbook (optional if bundle has companion)",
                },
                "use_bundle_text": {"type": "boolean", "default": True},
            },
        },
    },
    "bio_reagents": {
        "adapter_id": "bio_reagents",
        "kind": "verifier",
        "version": "0.4.0",
        "status": "available",
        "execution_mode": "worker",
        "summary": "Screens ingested manuscripts for ICLAC misidentified cell lines and nucleotide/primer reagent anomalies.",
        "capabilities": ["iclac_cell_lines", "nucleotide_primer_screen"],
        "param_schema": {
            "type": "object",
            "properties": {
                "bundle_id": {"type": "string", "description": "Ingested bundle identifier"},
            },
        },
    },
    "pdf_security": {
        "adapter_id": "pdf_security",
        "kind": "verifier",
        "version": "0.4.0",
        "status": "available",
        "execution_mode": "worker",
        "summary": "Detects stealth white-on-white, micro-font (<1.5pt), off-page, and hidden prompt-injection spans in PDFs.",
        "capabilities": ["stealth_text_scan", "prompt_injection_preflight"],
        "param_schema": {
            "type": "object",
            "properties": {
                "pdf_path": {
                    "type": "string",
                    "description": "Path to PDF file (optional if bundle_id supplied)",
                },
            },
        },
    },
    "log_diagnose": {
        "adapter_id": "log_diagnose",
        "kind": "verifier",
        "version": "0.4.0",
        "status": "available",
        "execution_mode": "in_process",
        "summary": "Deterministic CAS log compaction (<=4KB) + 14-class execution failure classification + user-frame slicing.",
        "capabilities": [
            "cas_log_compaction",
            "14_class_failure_taxonomy",
            "traceback_user_frame_slice",
        ],
        "param_schema": {
            "type": "object",
            "properties": {
                "stderr_text": {"type": "string"},
                "stdout_text": {"type": "string", "default": ""},
                "exit_code": {"type": "integer", "default": 1},
                "repo_root": {"type": "string"},
                "max_bytes": {"type": "integer", "default": 3500},
            },
        },
    },
    "equation_symbolic_dim": {
        "adapter_id": "equation_symbolic_dim",
        "kind": "verifier",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "worker",
        "summary": "Symbolic algebra, gradient check, and dimensional homogeneity verification using SymPy and Pint.",
        "capabilities": [
            "symbolic_equivalence",
            "schwarz_zippel_fallback",
            "gradient_verification",
            "dimensional_analysis",
        ],
        "param_schema": {
            "type": "object",
            "properties": {
                "equations": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": "List of equation specs ({id, lhs, rhs, expr, derivative_wrt, expected_derivative, units})",
                },
                "checks": {"type": "array", "items": {"type": "object"}},
                "symbol_units": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Map of symbol name to SI/Pint unit string",
                },
            },
        },
    },
    "formal_proof_check": {
        "adapter_id": "formal_proof_check",
        "kind": "verifier",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "worker",
        "summary": "Deterministic Lean 4 / Coq / Isabelle static sorry/axiom audit and optional proof kernel compilation.",
        "capabilities": [
            "lean4_lake_check",
            "coq_admitted_audit",
            "isabelle_oops_audit",
            "sorry_axiom_gate",
        ],
        "param_schema": {
            "type": "object",
            "required": ["project_path"],
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Path to proof directory or file",
                },
                "prover": {
                    "type": "string",
                    "enum": ["auto", "lean4", "coq", "isabelle"],
                    "default": "auto",
                },
                "target_theorems": {"type": "array", "items": {"type": "string"}},
                "run_kernel": {"type": "boolean", "default": False},
                "timeout_s": {"type": "integer", "default": 120},
            },
        },
    },
    "curve_visual_diff": {
        "adapter_id": "curve_visual_diff",
        "kind": "verifier",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "worker",
        "summary": "Curve-series DTW/RMSE/Frechet diff, PDF vector axis calibration, and figure image SSIM/pHash heatmap overlay.",
        "capabilities": [
            "dtw_curve_diff",
            "frechet_distance",
            "pdf_vector_calibration",
            "ssim_phash_overlay",
        ],
        "param_schema": {
            "type": "object",
            "properties": {
                "mode": {
                    "type": "string",
                    "enum": ["series", "image", "pdf_vector"],
                    "default": "series",
                },
                "target_points": {"type": "array", "items": {"type": "array"}},
                "reproduced_points": {"type": "array", "items": {"type": "array"}},
                "target_img_path": {"type": "string"},
                "reproduced_img_path": {"type": "string"},
                "pdf_path": {"type": "string"},
                "page_0idx": {"type": "integer", "default": 0},
                "rmse_max": {"type": "number", "default": 0.05},
                "dtw_max": {"type": "number", "default": 0.1},
                "r2_min": {"type": "number", "default": 0.95},
                "ssim_min": {"type": "number", "default": 0.85},
            },
        },
    },
    "wetlab_protocol_lint": {
        "adapter_id": "wetlab_protocol_lint",
        "kind": "verifier",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "worker",
        "summary": "Static pre-execution Autoprotocol/LabOP/Protocols.io/prose wet-lab protocol linter (Pint stoichiometry, instrument bounds, RRID/ICLAC, ARRIVE/MDAR/CONSORT; wetlab_static_lint_only).",
        "capabilities": [
            "wetlab_static_lint_only",
            "pint_stoichiometry",
            "instrument_physical_bounds",
            "rrid_iclac_screen",
            "arrive_mdar_consort_checklist",
        ],
        "param_schema": {
            "type": "object",
            "required": ["protocol_source"],
            "properties": {
                "protocol_source": {
                    "description": "Inline Autoprotocol/LabOP/Protocols.io dict, prose text, or path to protocol file",
                },
                "protocol_format": {
                    "type": "string",
                    "enum": ["auto", "autoprotocol", "labop", "protocols_io", "prose"],
                    "default": "auto",
                },
                "dilutions": {"type": "array", "items": {"type": "object"}},
                "molarity_recipes": {"type": "array", "items": {"type": "object"}},
                "allow_network": {"type": "boolean", "default": False},
            },
        },
    },
    "offline_replay": {
        "adapter_id": "offline_replay",
        "kind": "verifier",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "in_process",
        "summary": "100% air-gapped cryptographic verifier for exported RO-Crate 1.1 & IEEE 2791 BCO replay crates (`manusift-mcp replay --offline`).",
        "capabilities": [
            "air_gapped_sha256_verify",
            "ro_crate_1_1_validation",
            "ieee_2791_bco_etag",
            "path_jail_symlink_guard",
            "deterministic_replay_digest",
        ],
        "param_schema": {
            "type": "object",
            "required": ["crate_dir"],
            "properties": {
                "crate_dir": {
                    "type": "string",
                    "description": "Path to exported replay crate directory",
                },
                "verify_bco": {"type": "boolean", "default": True},
                "strict_extra_files": {"type": "boolean", "default": False},
            },
        },
    },
    # ------------------------------------------------------------------
    # Resolvers
    # ------------------------------------------------------------------
    "local_workspace": {
        "adapter_id": "local_workspace",
        "kind": "resolver",
        "version": "0.4.0",
        "status": "available",
        "execution_mode": "worker",
        "summary": "Pure-stdlib bounded BFS workspace scanner classifying manuscripts, companions, code, and manifests.",
        "capabilities": ["pdf_scoring", "companion_discovery", "manifest_detection"],
        "param_schema": {
            "type": "object",
            "required": ["folder_path"],
            "properties": {
                "folder_path": {"type": "string"},
                "max_depth": {"type": "integer", "default": 4},
                "max_entries": {"type": "integer", "default": 2000},
            },
        },
    },
    "arxiv_latex": {
        "adapter_id": "arxiv_latex",
        "kind": "resolver",
        "version": "0.4.0",
        "status": "available",
        "execution_mode": "worker",
        "summary": "Source-first local LaTeX manuscript parser extracting sections, booktabs tables, equations, and DOIs/URLs.",
        "capabilities": ["latex_tables", "equation_extraction", "arxiv_id_detection"],
        "param_schema": {
            "type": "object",
            "required": ["latex_path"],
            "properties": {
                "latex_path": {"type": "string"},
            },
        },
    },
    "doi_links": {
        "adapter_id": "doi_links",
        "kind": "resolver",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "in_process",
        "summary": "18-registry polite-pool scholarly link classifier & FAIR Signposting resolver with ICPSR/MIMIC/dbGaP NDA blocking.",
        "capabilities": [
            "18_registry_classification",
            "fair_signposting",
            "nda_blocker_gate",
            "registry_cache",
        ],
        "param_schema": {
            "type": "object",
            "properties": {
                "bundle_id": {"type": "string"},
                "urls_or_ids": {"type": "array", "items": {"type": "string"}},
                "verify_links": {"type": "boolean", "default": False},
                "timeout_s": {"type": "number", "default": 5.0},
            },
        },
    },
    "jats_xml_ingest": {
        "adapter_id": "jats_xml_ingest",
        "kind": "resolver",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "worker",
        "summary": "Lossless PMC/bioRxiv/eLife JATS XML ingest (colspan/rowspan tables, equations, funding, RRIDs, zero XXE).",
        "capabilities": ["jats_tables", "jats_equations", "rrid_extraction", "xxe_safe"],
        "param_schema": {
            "type": "object",
            "required": ["jats_path"],
            "properties": {
                "jats_path": {"type": "string"},
                "companion_paths": {"type": "array", "items": {"type": "string"}},
            },
        },
    },
    "sci_data_reader": {
        "adapter_id": "sci_data_reader",
        "kind": "resolver",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "worker",
        "summary": "Bounded scientific data reader (.csv.gz/.tsv.gz/.jsonl.gz/.npy/.npz/.mat/.parquet/.h5) with allow_pickle=False & TruncationEvents.",
        "capabilities": ["gzip_bomb_guard", "allow_pickle_false", "truncation_honesty"],
        "param_schema": {
            "type": "object",
            "required": ["file_path"],
            "properties": {
                "file_path": {"type": "string"},
                "key": {"type": "string"},
                "limit": {"type": "integer", "default": 50},
            },
        },
    },
    "cas_hardened_fetcher": {
        "adapter_id": "cas_hardened_fetcher",
        "kind": "resolver",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "in_process",
        "summary": "Allowlisted HTTPS streaming CAS fetcher with SSRF IP guard, zip-slip/bomb unpacker & pure-bytes pickle opcode scanner.",
        "capabilities": [
            "ssrf_allowlist",
            "sha256_verify",
            "archive_bomb_guard",
            "pure_bytes_picklescan",
        ],
        "param_schema": {
            "type": "object",
            "required": ["url_or_ref"],
            "properties": {
                "url_or_ref": {"type": "string"},
                "expected_sha256": {"type": "string"},
                "max_bytes_budget": {"type": "integer", "default": 524288000},
                "allowed_domains": {"type": "array", "items": {"type": "string"}},
                "unpack": {"type": "boolean", "default": False},
                "allow_network": {"type": "boolean", "default": True},
            },
        },
    },
    "provenance_graph": {
        "adapter_id": "provenance_graph",
        "kind": "resolver",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "in_process",
        "summary": "SQLite-backed Paper -> Claim -> Target -> Env -> Run -> VerificationCheck lineage & causal artifact impact engine.",
        "capabilities": [
            "claim_lineage_bfs",
            "artifact_impact_analysis",
            "idempotent_graph_upserts",
            "graph_snapshot_resource",
        ],
        "param_schema": {
            "type": "object",
            "required": ["bundle_id"],
            "properties": {
                "bundle_id": {"type": "string"},
                "claim_id": {"type": "string"},
                "impact_node_id": {"type": "string"},
                "include_graph": {"type": "boolean", "default": False},
            },
        },
    },
    # ------------------------------------------------------------------
    # Environment Builders & Static Auditors
    # ------------------------------------------------------------------
    "python_repo_audit": {
        "adapter_id": "python_repo_audit",
        "kind": "env_builder",
        "version": "0.4.0",
        "status": "available",
        "execution_mode": "worker",
        "summary": "Static repository audit: AST import union vs manifests, hardcoded paths, .ipynb hazards, SpecVsCodeDiff, and host capability probe.",
        "capabilities": [
            "ast_import_diff",
            "hardcoded_path_scan",
            "notebook_state_audit",
            "spec_vs_code_diff",
        ],
        "param_schema": {
            "type": "object",
            "required": ["repo_path"],
            "properties": {
                "repo_path": {"type": "string"},
                "paper_params": {"type": "object"},
            },
        },
    },
    "time_travel_uv_pixi": {
        "adapter_id": "time_travel_uv_pixi",
        "kind": "env_builder",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "in_process",
        "summary": "Publication-date time-travel lockfile & OCI/Apptainer builder (uv --exclude-newer, Posit P3M, pixi, renv, julia, elan, Guix, Nix).",
        "capabilities": [
            "date_anchored_lockfile",
            "7_ecosystem_policy",
            "dockerfile_apptainer_gen",
            "sbom_receipt",
        ],
        "param_schema": {
            "type": "object",
            "properties": {
                "bundle_id": {"type": "string"},
                "repo_path": {"type": "string"},
                "pub_date": {"type": "string"},
                "repo_commit_date": {"type": "string"},
                "backend": {"type": "string", "default": "uv"},
                "detected_languages": {"type": "array", "items": {"type": "string"}},
                "lockfiles": {"type": "array", "items": {"type": "string"}},
                "cuda_required": {"type": "boolean", "default": False},
                "execute_solver": {"type": "boolean", "default": False},
                "timeout_s": {"type": "integer", "default": 120},
            },
        },
    },
    # ------------------------------------------------------------------
    # Runners
    # ------------------------------------------------------------------
    "local_managed_subprocess": {
        "adapter_id": "local_managed_subprocess",
        "kind": "runner",
        "version": "0.4.0",
        "status": "available",
        "execution_mode": "in_process",
        "summary": "Managed async subprocess execution with wall-clock timeout, CAS log compaction, 14-class failure diagnosis, and retry circuit breaker.",
        "capabilities": [
            "bounded_timeout",
            "cas_log_compaction",
            "14_class_diagnosis",
            "retry_circuit_breaker",
        ],
        "param_schema": {
            "type": "object",
            "required": ["command"],
            "properties": {
                "command": {"type": "array", "items": {"type": "string"}},
                "cwd": {"type": "string"},
                "timeout_s": {"type": "number", "default": 60.0},
                "dry_run": {"type": "boolean", "default": False},
            },
        },
    },
    "airgapped_container_runner": {
        "adapter_id": "airgapped_container_runner",
        "kind": "runner",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "in_process",
        "summary": "Cross-OS --network=none sandbox runner (Podman+gVisor, WSL2, Lima, Apptainer) + auto-smoke budget extrapolator; refuses native Windows.",
        "capabilities": [
            "network_none",
            "windows_native_forbidden",
            "auto_smoke_extrapolator",
            "determinism_env",
        ],
        "param_schema": {
            "type": "object",
            "required": ["command"],
            "properties": {
                "command": {"type": "array", "items": {"type": "string"}},
                "sandbox_mode": {
                    "type": "string",
                    "enum": ["trusted_local", "sandbox_only", "dry_run_sandbox"],
                    "default": "sandbox_only",
                },
                "sandbox_backend": {"type": "string"},
                "image_ref": {"type": "string"},
                "profile": {"type": "string", "default": "quick_smoke"},
                "smoke_units": {"type": "number"},
                "full_units": {"type": "number"},
                "max_wall_s": {"type": "number"},
            },
        },
    },
    "hpc_slurm_apptainer": {
        "adapter_id": "hpc_slurm_apptainer",
        "kind": "runner",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "in_process",
        "summary": "Remote Slurm + air-gapped Apptainer .sif GPU runner with fail-closed E_POLICY_BUDGET_EXCEEDED approval gate.",
        "capabilities": [
            "slurm_sbatch_render",
            "apptainer_network_none",
            "compute_budget_gate",
            "squeue_sacct_scancel",
        ],
        "param_schema": {
            "type": "object",
            "required": ["host", "user"],
            "properties": {
                "host": {"type": "string"},
                "user": {"type": "string"},
                "sif_path": {"type": "string"},
                "gpu_type": {"type": "string", "default": "default"},
                "gpu_count": {"type": "integer", "default": 0},
                "cpus": {"type": "integer", "default": 4},
                "mem_gb": {"type": "integer", "default": 16},
                "wall_minutes": {"type": "integer", "default": 60},
                "max_usd": {"type": "number", "default": 10.0},
                "max_wall_minutes": {"type": "integer", "default": 120},
                "approval_token": {"type": "string"},
                "execute": {"type": "boolean", "default": False},
            },
        },
    },
    "hpc_ssh_gpu": {
        "adapter_id": "hpc_ssh_gpu",
        "kind": "runner",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "in_process",
        "summary": "Remote non-interactive SSH air-gapped GPU container runner (Podman/Docker --network=none) with fail-closed budget gate.",
        "capabilities": [
            "ssh_batchmode_runner",
            "container_network_none",
            "rsync_artifact_staging",
            "compute_budget_gate",
        ],
        "param_schema": {
            "type": "object",
            "required": ["host", "user"],
            "properties": {
                "host": {"type": "string"},
                "user": {"type": "string"},
                "image_ref": {"type": "string"},
                "ssh_runtime": {
                    "type": "string",
                    "enum": ["podman", "docker"],
                    "default": "podman",
                },
                "gpu_type": {"type": "string", "default": "default"},
                "gpu_count": {"type": "integer", "default": 0},
                "cpus": {"type": "integer", "default": 4},
                "mem_gb": {"type": "integer", "default": 16},
                "wall_minutes": {"type": "integer", "default": 60},
                "max_usd": {"type": "number", "default": 10.0},
                "max_wall_minutes": {"type": "integer", "default": 120},
                "approval_token": {"type": "string"},
                "execute": {"type": "boolean", "default": False},
            },
        },
    },
    # ------------------------------------------------------------------
    # Exporters
    # ------------------------------------------------------------------
    "cas_rocrate_exporter": {
        "adapter_id": "cas_rocrate_exporter",
        "kind": "exporter",
        "version": "0.4.0",
        "status": "active",
        "execution_mode": "in_process",
        "summary": "Path-jailed exporter producing verified CAS artifacts, lockfiles, OCI/Apptainer recipes, RO-Crate 1.1 JSON-LD, and IEEE 2791 BCO.",
        "capabilities": [
            "path_jail_guard",
            "ro_crate_1_1",
            "ieee_2791_bco",
            "sha256_verified_export",
        ],
        "param_schema": {
            "type": "object",
            "required": ["dest_rel_path"],
            "properties": {
                "dest_rel_path": {"type": "string"},
                "export_format": {
                    "type": "string",
                    "enum": [
                        "artifact",
                        "lockfile",
                        "container_recipe",
                        "offline_replay_crate",
                        "ro_crate",
                        "bco",
                    ],
                    "default": "artifact",
                },
                "sha256": {"type": "string"},
                "bundle_id": {"type": "string"},
                "env_digest": {"type": "string"},
                "export_root": {"type": "string"},
            },
        },
    },
}


def discover_detector_entry_points() -> list[dict[str, Any]]:
    """Inspect optional ``manusift_core.detectors`` plugin metadata without loading modules."""
    discovered: list[dict[str, Any]] = []
    eps = entry_points(group="manusift_core.detectors")
    for ep in sorted(eps, key=lambda item: item.name):
        dist_ver = ep.dist.version if ep.dist is not None else "unknown"
        discovered.append(
            {
                "adapter_id": f"detector:{ep.name}",
                "kind": "forensic_detector",
                "version": dist_ver,
                "status": "available_plugin",
                "execution_mode": "worker",
                "summary": f"Optional detector plugin entry point `{ep.value}`.",
                "capabilities": ["optional_entry_point"],
                "param_schema": {"type": "object", "properties": {}},
            }
        )
    return discovered


def list_adapters(*, kind: str | None = None) -> list[dict[str, Any]]:
    """Return compact progressive-discovery summaries filtered by optional ``kind``."""
    all_entries = [
        *[ADAPTER_REGISTRY[k] for k in sorted(ADAPTER_REGISTRY)],
        *discover_detector_entry_points(),
    ]
    filtered = [entry for entry in all_entries if kind is None or entry["kind"] == kind]
    return [
        {
            "adapter_id": entry["adapter_id"],
            "kind": entry["kind"],
            "version": entry["version"],
            "status": entry["status"],
            "execution_mode": entry["execution_mode"],
            "summary": str(entry["summary"])[:96],
            "capabilities": list(entry.get("capabilities") or ())[:3],
        }
        for entry in filtered
    ]


def get_adapter_spec(adapter_id: str) -> dict[str, Any] | None:
    """Return full adapter specification including ``param_schema`` for one ``adapter_id``."""
    if adapter_id in ADAPTER_REGISTRY:
        return dict(ADAPTER_REGISTRY[adapter_id])
    for plugin in discover_detector_entry_points():
        if plugin["adapter_id"] == adapter_id:
            return plugin
    return None


__all__ = [
    "ADAPTER_REGISTRY",
    "discover_detector_entry_points",
    "get_adapter_spec",
    "list_adapters",
]
