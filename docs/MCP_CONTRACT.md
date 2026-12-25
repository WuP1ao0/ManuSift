# ManuSift v0.4 — MCP Protocol & Tool Contract

> **Protocol Target:** Model Context Protocol (MCP `2025-11-25` through `2026-07-28`)  
> **Transports:** `stdio` (default local harness mode) · `Streamable HTTP` (shared workstation / remote GPU mode) · `replay --offline` (air-gapped cryptographic crate verifier CLI)  
> **Hard Ceilings:** **15/15 active tools** (12 Phase 1 + 3 Phase 2 = exact **15-tool hard ceiling**, `<4.5k` schema tokens) · **7 active `manusift://` Resource Templates** · `content <= 400 tokens` · `structuredContent <= 4 KB` default cap · `never_guessed: true`

---

## 1. Dual-Channel Wire Contract & Context Hygiene

Poorly designed MCP servers trigger the "150k-token MCP paradox" by exposing dozens of overlapping micro-tools and returning raw PDF dumps, large CSVs, or verbose logs inline. ManuSift v0.4 enforces four strict wire invariants across **every** tool response:

1. **Dual-Channel Output:**
   - **`content`** (human/LLM channel): Compact Markdown or key-value summary strictly capped at **`<= 400 tokens`**, presenting top-line status, key metrics, escalations, and next-step hints.
   - **`structuredContent`** (machine channel): Strict Pydantic-validated JSON conforming to each tool's declared JSON Schema `outputSchema`, capped at **`<= 4 KB`** by default.
2. **Zero Inline Bulk Payloads (`ResourceLink` Rule):** Raw PDFs, LaTeX source trees, tables exceeding **50 rows**, full build/training stdout/stderr logs, datasets, and rendered PNGs/crops are **NEVER** inlined into tool responses. They are persisted in CAS and returned as typed MCP `ResourceLink`s (`manusift://...`) with `{uri, name, mimeType, size, sha256}`.
3. **Zero Silent Truncation:** Whenever a list, slice, or log tail is truncated to respect the 4 KB cap, the response MUST include explicit `truncated: true`, exact pagination cursors (`offset`, `limit`, `next_cursor`), and `omitted_count` / `total_count`.
4. **Hybrid Async Execution:** Long-running operations support both native MCP Tasks (`io.modelcontextprotocol/tasks`: `CreateTaskResult`, `tasks/get`, `tasks/update`, `tasks/cancel`) when negotiated by the client **and** universal durable `job_id` polling via `job_inspect(cursor, tail_lines, wait_ms)` + `job_cancel` for complete compatibility across Claude Code, Codex CLI, Cursor, OpenHands, and Antigravity.

---

## 2. Core MCP Tool Surface (15/15 Active — Exact 15-Tool Hard Ceiling)

Domain diversity (CS/ML, Math/Formal Proofs, Physics/Chem/Materials, Biomedicine/Clinical/Wet-Lab, Economics/Social Sciences, Engineering/EDA/Robotics, and optional external plugins via `entry_points("manusift_core.detectors")`) lives behind pluggable adapters discovered on demand via `adapter_catalog` — never by adding new top-level MCP tools beyond the 15-tool ceiling.

### 2.1 Phase 1 Spine (Tools #1–#12 — Active)

| # | Tool Name | Stage | Sync / Async | MCP `ToolAnnotations` (`RO` / `Idem` / `OpenWorld` / `Destr`) | Key Inputs | Key `structuredContent` Outputs & `ResourceLink`s |
| :-: | :--- | :--- | :--- | :---: | :--- | :--- |
| 1 | **`paper_ingest`** | Ingest | Optional Async | `false` / `true` / `false` / `false` | Local PDF / arXiv `.tar.gz`/`.tex` LaTeX / folder `path`, optional `jats_path` (PMC/bioRxiv/eLife JATS XML), `companion_paths`, `figure_mode` (`fast` \| `reproduction`), `check_prompt_injection`, `force_reparse` | `bundle_id`, `doc_hash`, `parser_tier`, `security_preflight` (mandatory `pdf_hidden_prompt_injection` result), `structure_counts`, `truncation_flags`, `manusift://bundle/{bundle_id}/outline` |
| 2 | **`bundle_inspect`** | Ingest | Sync `<20ms` | `true` / `true` / `false` / `false` | `bundle_id` | Zero-reparse (`parse_calls=0`) bibliographic metadata, section outline, table/figure/equation inventories, extracted artifact/DAS/RRID links, honest coverage & truncation flags |
| 3 | **`bundle_query`** | Ingest | Sync / Fast Worker | `true` / `true` / `false` / `false` | `bundle_id`, `mode` (`fts` \| `regex` \| `table_slice` \| `equation_ast` \| `page_render` \| `panel_crop` \| `curve_series` \| `sci_data`), query/coordinates, `offset`, `limit`, `col_filter`, `file_path`, `key` | Zero-reparse search snippets with `SourceAnchor`, paginated table slice (`<=50` rows inline, `ResourceLink` to `manusift://bundle/{bundle_id}/table/{table_id}`), equation AST, bounded scientific data preview (`.csv.gz`/`.npy`/`.npz`/`.mat`/`.parquet`/`.h5`), or CAS `ResourceLink` (`manusift://cas/{sha256}`) to rendered PNG / panel crops / digitized curve series |
| 4 | **`claims_extract`** | IR | Sync / Fast Worker | `true` / `true` / `false` / `false` | `bundle_id`, optional target filters (`table_ids`, `claim_types`) | `graph_id`, `claim_counts_by_type`, top `TargetTableCell`s (with `reported_decimals` for half-ULP bounds), `EquationNode`s, `FigureSeriesNode`s, `StatTestNode`s, CAS `ResourceLink` (`manusift://cas/{sha256}`) |
| 5 | **`artifacts_resolve`** | Resolve | Sync / Bounded Async | `true` / `true` / `true` / `false` | `bundle_id` or explicit `urls_or_ids[]` across 18 registries (GitHub/GitLab/HF/Zenodo/Dataverse/OSF/Dryad/Figshare/DOI/SWHID/GEO/PDB/ICPSR/RRID/etc.), optional `verify_links`, `timeout_s` | `manifest_id`, `resolved[]` (canonical URL, registry, kind, FAIR Signposting links, cached polite-pool status), `missing[]`, `restricted_gates[]` (`dua_nda_restricted` / `request_only` -> `E_POLICY_NDA_REQUIRED` `BlockerCertificate`) |
| 6 | **`env_plan`** | Audit / Env | Sync `<500ms` | `true` / `true` / `false` / `false` | `repo_path`, optional `bundle_id`, `paper_params`, `include_workspace_scan`, `include_time_travel`, `pub_date`, `repo_commit_date` | Static `repo_audit` (AST import dependency union, hardcoded path/`setwd()` scanner, `.ipynb` out-of-order/hidden-state check, CLI/config index, paper-vs-code `SpecVsCodeDiff`), host hardware/CUDA & cross-OS sandbox capability probe, 7-ecosystem publication-date `time_travel_policy`, and auto-smoke planner. |
| 7 | **`run_execute`** | Exec | **Async** (Task + `job_id`) | `false` / `false` / `false` / `false` | `command[]`, optional `cwd`, `bundle_id`, `spec_id`, `profile` (`quick_smoke` \| `standard_repro` \| `formal_proof` \| `heavy_gpu_offload`), `param_overrides`, `decision_log_id`, `timeout_s`, `env_digest`, `code_hash`, `dry_run`, `background`, `sandbox_mode` (`trusted_local` \| `sandbox_only` \| `dry_run_sandbox` \| `hpc_slurm` \| `hpc_ssh_gpu`), `sandbox_backend`, `image_ref`, `smoke_units`, `full_units`, `max_wall_s`, `hpc_spec` (`host`, `user`, `sif_path`/`image_ref`, `gpu_type`, `gpu_count`, `cpus`, `mem_gb`, `wall_minutes`, `max_usd`, `max_wall_minutes`, `approval_token`, `execute`) | Managed, cross-OS `--network=none` sandbox (Podman+gVisor, WSL2, Lima, Apptainer; native Windows hard-blocked with `E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN`), or budget-gated remote HPC/GPU (`hpc_slurm` Slurm+Apptainer `.sif` & `hpc_ssh_gpu` SSH GPU: unapproved spend returns `status="escalate"` + `E_POLICY_BUDGET_EXCEEDED` + blocking `COMPUTE_BUDGET_EXCEEDED`), stdout-immune IPC, wall-clock watchdog, auto-smoke budget extrapolator, CAS log compaction (`<=4KB`), 14-class failure diagnosis, `repeat_count >= 2` circuit breaker, and `ProvenanceGraph` `execution_run` recording. Returns `run_id`, `job_id`, `sandbox_receipt`, `sbatch_script` (HPC dry-run), and `manusift://run/{run_id}/logs/combined` + CAS `ResourceLink`s. |
| 8 | **`job_inspect`** | Ops | Sync / Bounded Wait (`<=wait_ms`) | `true` / `true` / `false` / `false` | `job_id`, `stream` (`combined` \| `stdout` \| `stderr`), `cursor`, `tail_lines`, `wait_ms` | `job_status`, `progress_pct`, `wall_ms`, `exit_code`, **14-class deterministic `error_diagnosis` & retry-loop circuit breaker** (`repeat_count >= 2`), cursor-paginated `log_slice`, CAS & stream `ResourceLink`s |
| 9 | **`job_cancel`** | Ops | Sync | `false` / `true` / `false` / `true` | `job_id`, optional `reason` | Cleanly terminates entire process tree (Win32 Job Object `KILL_ON_JOB_CLOSE` / POSIX process-group kill), captures partial receipts, updates durable job state |
| 10 | **`verify_run`** | Verify | Sync / Async | `false` / `true` / `false` / `false` | `adapter`, optional `bundle_id`, `run_id`, `claim_id`, `params`, `decision_log_id` | Dispatches pluggable deterministic verifiers, appends `VerificationRecord`s to `VerificationLedger`, and records end-to-end `ProvenanceGraph` claim verification lineage (`record_claim_verification`). **Active adapters:** `stat_recompute` (pure-stdlib `<1ms`: `t`/`F`/`chi2`/`z`/`r`/OR/HR/CI/GRIM/GRIMMER/DEBIT/`k_over_n`), `log_diagnose`, `table_numeric_diff`, `xlsx_eval`, `bio_reagents`, `pdf_security`, `doc_stats`, **`equation_symbolic_dim`** (lazy SymPy + Pint + Schwarz-Zippel), **`formal_proof_check`** (Lean 4/Coq/Isabelle static `sorry`/axiom audit + optional kernel), **`curve_visual_diff`** (DTW/RMSE/Fréchet/PDF-vector calibration/SSIM+pHash heatmap), and **`wetlab_protocol_lint`** (`wetlab_static_lint_only`: Autoprotocol/LabOP/Protocols.io/prose, lazy Pint stoichiometry, instrument bounds, RRID/ICLAC, ARRIVE/MDAR/CONSORT checklist, L5 `WETLAB_PHYSICAL_EXECUTION_REQUIRED` `BlockerCertificate`). |
| 11 | **`ledger_report`** | Report | Sync `<50ms` | `true` / `true` / `false` / `false` | `bundle_id`, optional `format` (`summary` \| `full_links`), `claim_id`, `impact_node_id`, `include_graph` | Deterministically computes achieved **L0–L5 coverage level**, objective epistemic ceiling $L_{\max}(P)$, **`BlockerCertificate`** for unreachable levels, **ACM v1.1 badges**, gap attribution (`author_artifact` \| `environment` \| `policy_gate` \| `compute_budget`), recorded `decision_log_id` overrides, optional compact SQLite `ProvenanceGraph` queries (`claim_lineage`, `artifact_impact`, `provenance_graph` within `<=4KB`), and immutable `manusift://ledger/{ledger_id}/report` + `manusift://graph/{bundle_id}/claims` + CAS receipt `ResourceLink`s |
| 12 | **`adapter_catalog`** | Meta | Sync `<5ms` | `true` / `true` / `false` / `false` | Optional `kind` (`resolver` \| `env_builder` \| `runner` \| `verifier` \| `exporter` \| `forensic_detector`), optional `adapter_id` | Compact index of registered domain adapters (including active Phase 3 `wetlab_protocol_lint`, `hpc_slurm_apptainer`, `hpc_ssh_gpu`, `provenance_graph`, `offline_replay`, and optional `entry_points("manusift_core.detectors")` plugins) OR full JSON Schema & capability spec for one requested adapter without upfront tool-schema bloat |

### 2.2 Phase 2 Expansion (Tools #13–#15 — Active, Exact 15-Tool Hard Ceiling)

| # | Tool Name | Phase | Sync / Async | MCP `ToolAnnotations` (`RO` / `Idem` / `OpenWorld` / `Destr`) | Key Inputs | Key `structuredContent` Outputs & `ResourceLink`s |
| :-: | :--- | :---: | :--- | :---: | :--- | :--- |
| 13 | **`artifacts_fetch`** | Phase 2 (Active) | **Async** (Task + `job_id`) | `false` / `true` / `true` / `false` | `url_or_ref`, optional `expected_sha256`, `max_bytes_budget` (default `524_288_000`), `allowed_domains[]`, `unpack`, `allow_network`, `bundle_id` | Allowlisted HTTPS streaming download with SSRF private/loopback/metadata IP guard, NDA/ICPSR fail-closed gate (`E_POLICY_NDA_REQUIRED`), SHA-256 verification, zip-slip/symlink/bomb-safe unpack (`<=10k` files, `<=100:1` ratio), pure-bytes pickle protocol 0..5 opcode scan (`scan_pickle_bytes`), and CAS `ResourceLink` (`manusift://cas/{sha256}`) |
| 14 | **`env_build`** | Phase 2 (Active) | **Async** (Task + `job_id`) | `false` / `true` / `true` / `false` | Optional `bundle_id`, `repo_path`, `pub_date`, `repo_commit_date`, `backend` (`uv` \| `pixi` \| `renv` \| `julia` \| `elan` \| `guix` \| `nix` \| `oci` \| `apptainer`), `detected_languages[]`, `lockfiles[]`, `cuda_required`, `execute_solver`, `timeout_s` | Builds publication-date time-travel lockfile (`uv --exclude-newer`, Posit P3M, `pixi`, `renv`, Julia, `elan`/`lake`, Guix, Nix), non-root OCI `Dockerfile`, `Apptainer.def`, and SBOM in CAS; persists `env_builds` record and emits content-addressed `env_digest` + `manusift://cas/{sha256}` `ResourceLink`s |
| 15 | **`cas_export`** | Phase 2 (Active) | Sync | `false` / `true` / `false` / `false` | `dest_rel_path`, `export_format` (`artifact` \| `lockfile` \| `container_recipe` \| `offline_replay_crate` \| `ro_crate` \| `bco`), optional `sha256`, `bundle_id`, `env_digest`, `export_root` | Strict path-jailed export (`resolve_jailed_export_path`, blocking `..`, absolute paths, drive letters, NUL bytes, symlink escapes) of CAS blobs, lockfiles, OCI/Apptainer recipes, **RO-Crate 1.1** JSON-LD bundles, or **IEEE 2791 BCO** skeletons with verified SHA-256 manifest |

> **Hard Ceiling Governance:** Adding a 16th top-level tool is forbidden without an approved ADR explicitly superseding this contract. New scientific domains, file formats, registries, and verifiers MUST be implemented as adapters discoverable via `adapter_catalog`.

---

## 3. `manusift://` Resource URI Templates

All bulk artifacts are exposed via MCP `resources/templates/list` and `resources/read` so harnesses pull exact windows on demand without re-invoking tools.

### 3.1 Active Resource Templates (7 Templates in `apps/mcp-server`)

```text
manusift://cas/{sha256}
manusift://bundle/{bundle_id}/outline
manusift://bundle/{bundle_id}/table/{table_id}
manusift://run/{run_id}/logs/{stream}
manusift://ledger/{ledger_id}/report
manusift://ledger/{ledger_id}/rocrate
manusift://graph/{graph_id}/claims
```

| URI Template | MIME Type | Purpose |
| :--- | :--- | :--- |
| `manusift://cas/{sha256}` | Artifact-specific (`application/json`, `text/plain`, `image/png`, `application/pdf`) | Raw immutable CAS blob (validated 64-hex SHA-256; path-traversal guarded). Also serves spilled >4 KB tool payloads, verification receipts, rendered page/panel PNGs, lockfiles/recipes, and digitized curve JSON. |
| `manusift://bundle/{bundle_id}/outline` | `application/json` | Compact zero-reparse bundle manifest, tables/links inventory, security preflight, and coverage (`parse_calls = 0`) |
| `manusift://bundle/{bundle_id}/table/{table_id}` | `application/json` | Paginated zero-reparse table rows and headers (`bundle_query(mode="table_slice")` provides custom `offset`/`limit`/`col_filter`) |
| `manusift://run/{run_id}/logs/{stream}` | `text/plain` | Paginated `stdout`, `stderr`, or `combined` log window for an execution run |
| `manusift://ledger/{ledger_id}/report` | `application/json` | Immutable L0–L5 reproducibility ledger receipt JSON (also addressable by `bundle_id` for latest receipt) |
| `manusift://ledger/{ledger_id}/rocrate` | `application/ld+json` | Live **RO-Crate 1.1 JSON-LD** provenance manifest built deterministically from StateDB + CAS for `ledger_id` or `bundle_id` |
| `manusift://graph/{graph_id}/claims` | `application/json` | Canonical deterministic SQLite **`ProvenanceGraph`** snapshot (`Paper -> Claim -> Target -> Env -> Run -> VerificationCheck -> DecisionOverride/Blocker`) for a `bundle_id` or `claims_extract` `graph_id` |

### 3.2 Optional Future Convenience Resource Templates

```text
manusift://bundle/{bundle_id}/figure/{figure_id}/series
manusift://bundle/{bundle_id}/figure/{figure_id}/image
manusift://bundle/{bundle_id}/page/{page_0idx}?dpi=150
manusift://ledger/{ledger_id}/diff/{check_id}
```

| URI Template | Status | MIME Type | Purpose |
| :--- | :---: | :--- | :--- |
| `manusift://bundle/{bundle_id}/figure/{figure_id}/series` | Served via CAS | `application/json` / `text/csv` | Convenience alias for extracted source-data or digitized vector/raster `(x, y)` series (currently addressed via `manusift://cas/{sha256}`) |
| `manusift://bundle/{bundle_id}/figure/{figure_id}/image` | Served via CAS | `image/png` | Convenience alias for cropped figure or segmented multi-panel PNG (currently addressed via `manusift://cas/{sha256}`) |
| `manusift://bundle/{bundle_id}/page/{page_0idx}?dpi=150` | Served via CAS | `image/png` | Convenience alias for on-demand rendered PDF page PNG (currently addressed via `manusift://cas/{sha256}`) |
| `manusift://ledger/{ledger_id}/diff/{check_id}` | Served via CAS | `application/json` / `image/png` | Convenience alias for full cell-by-cell numerical diff or curve/visual residual overlay (currently addressed via `manusift://cas/{sha256}`) |

---

## 4. Fail-Closed Escalation Contract (`never_guessed: true`)

Per **Gate G4** and [`ADR-0004`](adr/0004-zero-hidden-llm-and-fail-closed-escalation.md), ManuSift **never silently guesses** across ambiguous units, competing git branches/paper revisions, conflicting hyperparameters, unresolved hardcoded paths, hardware/ABI conflicts, or borderline stochastic drift. Instead, every tool response uses a uniform envelope with `never_guessed: true` and typed `escalations[]`.

### 4.1 Canonical Response & Escalation JSON Schema

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "title": "ManuSiftMcpResponse",
  "type": "object",
  "required": [
    "schema_version",
    "tool",
    "status",
    "run_id",
    "never_guessed",
    "provenance",
    "payload",
    "escalations",
    "budget_telemetry"
  ],
  "properties": {
    "schema_version": { "const": "1.0" },
    "tool": { "type": "string" },
    "status": {
      "type": "string",
      "enum": [
        "ok",
        "partial_with_escalations",
        "escalate",
        "blocked_external",
        "failed_deterministic"
      ]
    },
    "run_id": { "type": "string" },
    "never_guessed": { "const": true },
    "provenance": {
      "type": "object",
      "required": ["adapter_versions", "ir_schema_version"],
      "properties": {
        "bundle_id": { "type": ["string", "null"] },
        "ir_schema_version": { "type": "string" },
        "adapter_versions": { "type": "object", "additionalProperties": { "type": "string" } },
        "decision_log_ids": { "type": "array", "items": { "type": "string" } }
      }
    },
    "payload": {
      "type": "object",
      "description": "Compact deterministic output (<= 4 KB default cap)"
    },
    "handles": {
      "type": "array",
      "items": {
        "type": "object",
        "required": ["uri", "kind", "sha256", "bytes", "summary"],
        "properties": {
          "uri": { "type": "string", "pattern": "^manusift://" },
          "kind": {
            "type": "string",
            "enum": ["pdf_section", "table_slice", "image_crop", "log_full", "data_profile", "lockfile", "receipt"]
          },
          "sha256": { "type": "string" },
          "bytes": { "type": "integer", "minimum": 0 },
          "summary": { "type": "string" }
        }
      }
    },
    "escalations": {
      "type": "array",
      "items": {
        "type": "object",
        "required": [
          "escalation_id",
          "code",
          "severity",
          "blocking",
          "question",
          "candidates",
          "evidence",
          "impact_scope",
          "next_override_param"
        ],
        "properties": {
          "escalation_id": { "type": "string" },
          "code": {
            "type": "string",
            "enum": [
              "AMBIGUOUS_ARTIFACT_SOURCE",
              "MULTIPLE_ARTIFACT_REVISIONS",
              "EXTERNAL_DATA_BLOCKED",
              "AMBIGUOUS_TABLE_UNIT",
              "AMBIGUOUS_UNCERTAINTY_TYPE",
              "LOW_CONFIDENCE_OCR",
              "CONFLICTING_HYPERPARAM_SPEC",
              "UNDERSPECIFIED_PARAM",
              "MULTIPLE_ENTRYPOINTS",
              "UNSATISFIABLE_CONSTRAINTS",
              "HARDWARE_OR_ABI_INCOMPATIBLE",
              "SYSTEM_PRIVILEGE_REQUIRED",
              "UNRESOLVED_DATA_PATH",
              "DATA_COUNT_MISMATCH",
              "SCHEMA_DRIFT",
              "COMPUTE_BUDGET_EXCEEDED",
              "AMBIGUOUS_METRIC_ALIGNMENT",
              "BORDERLINE_VARIANCE_DRIFT",
              "REPEATED_FAILURE_LOOP"
            ]
          },
          "severity": { "type": "string", "enum": ["blocking", "warning", "advisory"] },
          "blocking": { "type": "boolean" },
          "question": { "type": "string" },
          "candidates": {
            "type": "array",
            "items": {
              "type": "object",
              "required": ["candidate_id", "value", "rationale", "provenance_refs"],
              "properties": {
                "candidate_id": { "type": "string" },
                "value": {},
                "confidence": { "type": ["number", "null"], "minimum": 0, "maximum": 1 },
                "rationale": { "type": "string" },
                "provenance_refs": { "type": "array", "items": { "type": "string" } }
              }
            }
          },
          "evidence": {
            "type": "array",
            "items": {
              "type": "object",
              "required": ["ref", "excerpt"],
              "properties": {
                "ref": { "type": "string" },
                "excerpt": { "type": "string" },
                "handle_uri": { "type": "string" }
              }
            }
          },
          "impact_scope": { "type": "string" },
          "next_override_param": {
            "type": "object",
            "required": ["tool", "arg_patch"],
            "properties": {
              "tool": { "type": "string" },
              "arg_patch": { "type": "object" }
            }
          }
        }
      }
    },
    "budget_telemetry": {
      "type": "object",
      "required": ["wall_ms", "cache_hit", "raw_bytes_suppressed"],
      "properties": {
        "wall_ms": { "type": "integer", "minimum": 0 },
        "cache_hit": { "type": "boolean" },
        "raw_bytes_suppressed": { "type": "integer", "minimum": 0 },
        "parse_calls": { "type": "integer", "minimum": 0 }
      }
    }
  }
}
```

### 4.2 Concrete Wire Example & `decision_log_id` Provenance Roundtrip

When `env_plan` runs static `repo_audit` and discovers a 3-way hyperparameter conflict between main text, Appendix B, and `configs/base.yaml`:

```json
{
  "schema_version": "1.0",
  "tool": "env_plan",
  "status": "partial_with_escalations",
  "run_id": "run_20261225_a91f",
  "never_guessed": true,
  "provenance": {
    "bundle_id": "bndl_4b91e0c87d1a9023",
    "ir_schema_version": "1.0.0",
    "adapter_versions": { "repo_audit": "0.4.0" },
    "decision_log_ids": []
  },
  "payload": {
    "repo_sha": "8f3c1e2a9d",
    "entry_points": ["scripts/train_main.py"],
    "undeclared_imports": ["scipy", "einops"],
    "hardcoded_paths": [
      { "file": "src/loader.py", "line": 18, "raw": "/home/author/datasets/cifar100" }
    ],
    "spec_vs_code_summary": { "matched_params": 14, "conflicting_params": 1 }
  },
  "handles": [
    {
      "uri": "manusift://bundle/bndl_4b91e0c87d1a9023/table/tbl_a1?offset=0&limit=50",
      "kind": "table_slice",
      "sha256": "4b91e0c87d1a90234410f9d2c7e8b1234567890abcdef1234567890abcdef123",
      "bytes": 18420,
      "summary": "Appendix B Table A1 extracted grid (12x8)"
    }
  ],
  "escalations": [
    {
      "escalation_id": "esc_001",
      "code": "CONFLICTING_HYPERPARAM_SPEC",
      "severity": "blocking",
      "blocking": true,
      "question": "Learning rate differs across Section 4.1, Appendix B Table A1, and repo default config. Which value should be pinned for Table 2 reproduction?",
      "candidates": [
        { "candidate_id": "c_main", "value": 0.0001, "confidence": null, "rationale": "Paper Section 4.1 prose", "provenance_refs": ["pdf:p5:sec4.1:L14"] },
        { "candidate_id": "c_appx", "value": 0.0003, "confidence": null, "rationale": "Paper Appendix B Table A1", "provenance_refs": ["pdf:p14:tableA1:R4C2"] },
        { "candidate_id": "c_code", "value": 0.0005, "confidence": null, "rationale": "Repo configs/base.yaml default", "provenance_refs": ["repo:configs/base.yaml:L12"] }
      ],
      "evidence": [
        { "ref": "pdf:p5:sec4.1:L14", "excerpt": "...trained with AdamW using a learning rate of 1e-4..." },
        { "ref": "pdf:p14:tableA1:R4C2", "excerpt": "lr | 3e-4 (all vision benchmarks)" },
        { "ref": "repo:configs/base.yaml:L12", "excerpt": "optimizer:\n  lr: 5.0e-4" }
      ],
      "impact_scope": "run_execute training run & verify_run Table 2 primary metric",
      "next_override_param": {
        "tool": "run_execute",
        "arg_patch": {
          "param_overrides": { "optimizer.lr": "<chosen_value>" },
          "decision_log_id": "esc_001"
        }
      }
    }
  ],
  "budget_telemetry": {
    "wall_ms": 412,
    "cache_hit": false,
    "raw_bytes_suppressed": 284900,
    "parse_calls": 0
  }
}
```

When the outer harness calls `run_execute` passing `param_overrides` and `decision_log_id: "esc_001"`, `packages/manusift-runtime` binds that explicit choice into the immutable `ExecutionRun` and surfaces it in `ledger_report`, preserving a 100% auditable line between deterministic automation and external agent/human judgment.

---

## 5. 14-Class Deterministic Failure Taxonomy & Circuit Breaker

`job_inspect` deterministically classifies every non-zero execution exit, signal, and runtime traceback into exactly one of **14 canonical failure classes** and slices the innermost user-code frame (`±15` lines) without dumping raw multi-megabyte logs:

| # | Failure Class | Deterministic Detection Signals | Typical Root Cause |
| :-: | :--- | :--- | :--- |
| 1 | **`ENV_MISSING_DEP`** | `ModuleNotFoundError`, `ImportError`, R `there is no package called`, missing CLI binary (`exit 127`) | Undeclared Python/R/Julia package or missing entrypoint binary |
| 2 | **`ENV_VERSION_CONFLICT`** | `ResolutionImpossible`, `UnsatisfiableError`, `pip`/`uv`/`conda`/`renv` solver conflict graph | Incompatible dependency pins or post-publication library drift |
| 3 | **`ENV_CUDA_ABI`** | `CUDA driver version is insufficient`, `undefined symbol: _ZN...`, `nvcc`/cuDNN/PyTorch wheel ABI mismatch | Host GPU driver or CUDA toolkit incompatible with wheel build |
| 4 | **`ENV_SYS_LIB`** | `OSError: lib*.so.*: cannot open shared object file`, missing `gcc`/`gfortran`/`libxml2` headers | Missing OS-level shared library or native build toolchain |
| 5 | **`PATH_NOT_FOUND`** | `FileNotFoundError`, `ENOENT`, R `cannot change working directory` (`setwd()`) | Hardcoded author path or unmounted dataset path |
| 6 | **`DATA_SCHEMA_ERROR`** | `KeyError` on column, `ValueError` shape/dtype mismatch, CSV/Parquet/HDF5 schema parse error | Dataset schema drift, wrong delimiter, or mismatched file version |
| 7 | **`DATA_EMPTY_OR_NAN`** | Zero-row input/split, all-NaN tensor/column, `ZeroDivisionError` on empty batch | Corrupt archive, empty filtered split, or uninitialized input |
| 8 | **`RESOURCE_OOM_VRAM`** | `torch.cuda.OutOfMemoryError`, `CUDNN_STATUS_ALLOC_FAILED`, `RESOURCE_EXHAUSTED` (GPU) | Batch size or model footprint exceeds available GPU VRAM |
| 9 | **`RESOURCE_OOM_RAM`** | `MemoryError`, SIGKILL (`exit 137`) with cgroup `oom_kill > 0` | Host RAM ceiling exceeded during data load or simulation |
| 10 | **`EXEC_TIMEOUT`** | Wall-clock timeout or idle-output/0%-GPU stall watchdog triggered | Infinite loop, deadlock, or compute runtime exceeding profile cap |
| 11 | **`SYNTAX_OR_API_ERROR`** | `SyntaxError`, `AttributeError`, `TypeError` (e.g., `np.float` removed, `weights_only=True` break) | Deprecated library API or Python/R version syntax break |
| 12 | **`NUMERICAL_DIVERGENCE`** | Watchdog detects `loss=NaN`/`Inf`, solver non-convergence, singular matrix (`LinAlgError`) | Unstable precision/LR, unseeded divergence, or ill-conditioned solver |
| 13 | **`OUTPUT_MISSING`** | Process exits `0` but expected output artifacts declared in `EntrypointSpec` were not written | Silent early return, wrong output directory, or skipped evaluation stage |
| 14 | **`METRIC_MISMATCH`** | `verify_run` records `discrepant` beyond configured half-ULP / tolerance / rank bounds | Reproduced values disagree with paper targets or flip claimed ranking |

### Retry-Loop Circuit Breaker (`REPEATED_FAILURE_LOOP`)

Every diagnosed failure computes a deterministic **error signature hash**:
```text
error_sig = sha256(error_class + normalized_root_frame + canonical_message_template)
```
`packages/manusift-runtime` tracks `error_sig` across consecutive runs for the same `spec_id`. When **`repeat_count >= 2`** with an identical `error_sig` and no causative change in `env_digest`, `command`, or `code_hash`, `job_inspect` immediately trips the circuit breaker by emitting a blocking escalation with `code: "REPEATED_FAILURE_LOOP"`, the diff between repeated attempts, and a directive to pivot strategy — eliminating CORE-Bench's **4.8x failed-run cost sink**.

---

## 6. Structured MCP Error Codes

For protocol-level or policy-level non-success tool returns, `structuredContent` carries `{code, retryable, owner, message, remediation}`:

| Code | Owner | Retryable | Meaning & Deterministic Harness Recovery |
| :--- | :--- | :-: | :--- |
| `E_INGEST_PROMPT_INJECTION_FLAGGED` | `author_artifact` | No | Hidden white-on-white, `<1.5pt`, off-page, or `3 Tr` prompt-injection text found; quarantine text and record flag in ledger. |
| `E_INGEST_ARCHIVE_BOMB` | `author_artifact` | No | Zip-slip, illegal symlink, max-file (`>10k`), or decompression-ratio (`>100:1`) limit triggered; refuse unpack safely. |
| `E_RESOLVE_RATE_LIMITED` | `environment` | Yes | Upstream scholarly registry throttled (`retry_after_s` returned); wait or fall back to cached mirror / SWHID. |
| `E_RESOLVE_ARTIFACT_MISSING` | `author_artifact` | No | Repo 404 (absent in Software Heritage) or dead dataset URL; record `MissingGap` and cap at L1 static verification. |
| `E_POLICY_NDA_REQUIRED` | `policy_gate` | No | Dataset requires DUA/NDA/credentialed access (ICPSR, MIMIC, dbGaP); emit `BlockerCertificate` and request explicit local user provisioning. |
| `E_POLICY_BUDGET_EXCEEDED` | `policy_gate` | No | Predicted bytes, VRAM, disk, or compute exceeds policy cap; request approval or downgrade to L3 proxy smoke run. |
| `E_ENV_SOLVE_CONFLICT` | `author_artifact` | Yes | Time-travel lockfile solve unsatisfiable; inspect `conflict_graph` and escalate constraint override. |
| `E_SANDBOX_NETWORK_BLOCKED` | `author_artifact` | Yes | Code attempted live network fetch inside `--network=none` run; extract attempted URL, fetch via `artifacts_fetch`, re-run air-gapped. |
| `E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN` | `environment` | No | Untrusted paper code execution refused natively on Windows host; route into WSL2 Linux container (`Podman`/`Docker`) or emit `BlockerCertificate`. |
| `E_SANDBOX_OOM_HOST` | `environment` | Yes | Container/worker exceeded host RAM quota (`cgroup oom_kill`); lower concurrency/batch size or raise profile cap. |
| `E_SANDBOX_OOM_CUDA` | `environment` | Yes | GPU VRAM ceiling exceeded; downscale batch/precision or request `heavy_gpu_offload` profile. |
| `E_SANDBOX_TIMEOUT` | `environment` | Yes | Wall or idle-output timeout hit; inspect `job_inspect` log tail and telemetry for hang vs. slow convergence. |
| `E_VERIFY_PROOF_SORRY_OR_AXIOM` | `author_artifact` | No | Formal proof compiled but contains `sorryAx`, `Admitted`, or non-standard axioms. |
| `E_VERIFY_DECISION_DISCREPANCY` | `author_artifact` | No | Recomputed statistic or reproduced metric flips significance ($\alpha=0.05$) or claimed baseline ranking beyond tolerance. |

---

## 7. Harness Interoperability Matrix

| Harness | Transport | Async Handling | Bulk Artifact Handling | Tool Budget Benefit |
| :--- | :--- | :--- | :--- | :--- |
| **Claude Code** | `stdio` (`.mcp.json`) | Native MCP Tasks + `job_inspect(wait_ms=10000)` | `ResourceLink` + read-only CAS paths | `readOnlyHint=true` enables smooth auto-approval on IR inspection; 12–15 tools stay well under deferral limits. |
| **Codex CLI** | `stdio` / Streamable HTTP | `job_inspect` polling + `notifications/progress` | `content <= 400 tokens` + paginated `bundle_query` | Eliminates raw log & PDF context saturation across long debug loops. |
| **Cursor** | `stdio` (`.cursor/mcp.json`) | `job_inspect` + `ResourceLink` | Zero workspace file spam until explicit `cas_export` | Stays far under Cursor's ~40-tool ceiling alongside other MCP servers. |
| **Antigravity / Multi-Agent** | `stdio` or shared `Streamable HTTP` | Native MCP Tasks (`tasks/get`, `input_required`) | Pydantic `structuredContent` for deterministic agent handoffs | Parallel workers share one WAL SQLite + CAS store at `parse_calls = 0`. |

---

## 8. Offline Air-Gapped Replay CLI (`manusift-mcp replay --offline`)

To support third-party L5 enclave attestation, journal peer review, and air-gapped verification without starting an MCP server or touching the network, `manusift-mcp` exposes a dedicated non-MCP CLI subcommand (strictly separated from `stdio` JSON-RPC framing; JSON output delegated lazily to `manusift_runtime.cli.emit_cli_json`):

```powershell
manusift-mcp replay --offline --crate <crate_dir> [--output <report.json>] [--no-verify-bco] [--strict-extra]
```

| Flag | Required | Behavior |
| :--- | :---: | :--- |
| `--offline` | Yes | Enforces 100% air-gapped cryptographic verification (zero network imports or calls). |
| `--crate <dir>` | Yes | Directory produced by `cas_export(export_format="offline_replay_crate" \| "ro_crate")`. |
| `--output <path>` | No | Writes deterministic canonical JSON report atomically to `<path>` instead of `stdout`. |
| `--no-verify-bco` | No | Skips optional IEEE 2791-2020 BioCompute Object (`bco.json`) domain & ETag validation. |
| `--strict-extra` | No | Fails verification if any unindexed extra file exists inside `<crate_dir>`. |

**Deterministic Exit Codes:**
- **`0`**: `status == "verified_intact"` — RO-Crate 1.1 structure, every referenced file's streaming SHA-256 & byte size, symlink/path-jail guards, and optional IEEE 2791 BCO domains/ETag verified cleanly; emits host-path-independent `replay_digest`.
- **`2`**: `status == "tampered_or_incomplete"` or `"invalid_crate"` — reports exact `tampered_files[]`, `missing_files[]`, `path_escape_attempts[]`, `extra_files[]`, and BCO/RO-Crate structural errors.
