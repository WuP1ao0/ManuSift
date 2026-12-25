# ManuSift v0.4 — System Architecture

> **Status:** Active target architecture on branch `feat/repro-mcp-v0.4`  
> **Related ADRs:** [ADR-0001](adr/0001-reposition-to-reproduction-mcp.md) · [ADR-0002](adr/0002-layered-package-dag-and-zero-heavy-control-plane.md) · [ADR-0003](adr/0003-retire-pickle-ir-for-sqlite-fts-json-cas.md) · [ADR-0004](adr/0004-zero-hidden-llm-and-fail-closed-escalation.md)

---

## 1. Architectural Thesis

ManuSift v0.4 repositions `D:\ManuSift` from an academic-integrity desktop workbench (`v0.3.2`) into a **Deterministic Paper-Reproduction MCP Server**. External AI Agent Harnesses (**Claude Code**, **Codex CLI**, **Cursor**, **OpenHands**, **Antigravity**) retain 100% of cognitive reasoning, scientific judgment, and code authoring; ManuSift deterministically offloads all high-entropy, zero-decision mechanical work behind a strict **4-layer acyclic package DAG**.

Four non-negotiable engineering invariants govern the entire system:

1. **Zero Heavy Imports in the Control Plane (`MS002`, `MS003`):** `apps/mcp-server` (Layer 3), the control-plane surface of `packages/manusift-runtime` (Layer 2a), and `packages/manusift-sandbox` (Layer 2b) forbid heavy PDF, CV, scientific, symbolic, XML, and ML imports (`cv2`, `scipy`, `skimage`, `pymupdf`, `fitz`, `openpyxl`, `pdfplumber`, `pikepdf`, `torch`, `easyocr`, `numpy`, `PIL`, `imagehash`, `sympy`, `pint`, `lxml`). This preserves **`<250ms` cold boot**, **`<45MB` RSS**, and crash/OOM isolation for host agent sessions.
2. **Stdout-Immune Out-of-Band Worker IPC (`MS005`):** In MCP `stdio` mode, `stdout` is reserved exclusively for JSON-RPC frames. Heavy `manusift_core` execution happens strictly inside isolated child subprocesses spawned via `worker_entry.py`, streaming progress over an ephemeral loopback TCP socket (`127.0.0.1:0`) and persisting outputs via atomic temp-file + `os.replace`.
3. **Parse-Once Safe Canonical IR (`MS004`):** Legacy `parsed_doc.pkl` is retired. Every ingested manuscript, claim graph, execution telemetry stream, and verification record is stored in a schema-versioned **SQLite WAL + FTS5 + JSON CAS** store so all downstream queries execute at `parse_calls = 0` without arbitrary-code-execution risk.
4. **Zero Hidden LLMs & Fail-Closed Escalation (`MS006`):** ManuSift never calls any generative LLM internally. Whenever deterministic parsing or execution hits genuine ambiguity, it halts guessing and emits a typed Escalation payload (`never_guessed: true`) back to the outer harness.

---

## 2. Strict 4-Layer Acyclic Package DAG (5 Workspace Members)

```mermaid
flowchart TB
    Harness["External Agent Harnesses (Claude Code / Codex / Cursor / OpenHands / Antigravity)"]

    subgraph L3["Layer 3: apps/mcp-server (manusift_mcp)"]
        MCP["Thin MCP Shell: stdio + Streamable HTTP + replay --offline CLI | 15/15 Active Tools (15-Tool Ceiling) | 7 manusift:// Templates"]
    end

    subgraph L2["Layer 2: Control Plane & Sandbox (ZERO heavy imports)"]
        CP["L2a manusift-runtime: Worker Supervisor | SQLite WAL + FTS5 + ProvenanceGraph | Log Compactor | 14-Class Failure Classifier"]
        WE["L2a Isolated Subprocess Bridge: worker_entry.py (ONLY file permitted to import manusift_core)"]
        SB["L2b manusift-sandbox: 18-Registry Resolver | Hardened CAS Fetcher | Time-Travel | --network=none & HPC Runners | RO-Crate/BCO Export & Offline Replay"]
    end

    subgraph L1["Layer 1: packages/manusift-core (manusift_core)"]
        CORE["Heavy Deterministic Engine: PDF/LaTeX/JATS/Sci-Data Ingest, Extraction, Repo Audit, Verifiers (SymPy/Pint/Formal/Curve/Stat/Wet-Lab), packs/bio/"]
        INT["Optional External Plugins via entry_points(manusift_core.detectors)"]
    end

    subgraph L0["Layer 0: packages/manusift-primitives (manusift_primitives)"]
        PRIM["Pure Python 3.12 Stdlib ONLY (0 third-party deps): path_utils, table_coords, stats_math, cas, coverage"]
    end

    Harness <-->|"MCP JSON-RPC (stdio / Streamable HTTP)"| MCP
    MCP --> CP
    MCP --> SB
    MCP --> PRIM
    CP --> PRIM
    SB --> PRIM
    CP -->|"Loopback TCP IPC (127.0.0.1:0) + Win32 Job / cgroups"| WE
    WE --> CORE
    CORE --> PRIM
    INT -.->|"entry_points(manusift_core.detectors)"| CORE
```

### Layer Specification Matrix

| Layer | Directory & Import Name | Allowed Workspace Dependencies | Allowed Third-Party Dependencies | Forbidden Imports (AST-Enforced) | Core Responsibilities |
| :---: | :--- | :--- | :--- | :--- | :--- |
| **Layer 0** | `packages/manusift-primitives` (`manusift_primitives`) | **None (`{}`)** | **None (Pure Python 3.12 stdlib ONLY)** | Any third-party or workspace package | Single-source foundation: `path_utils.py` (`existing_file_path`, `existing_dir_path`), `table_coords.py` (`resolve_a1_to_table_coord`, A1 mapping), `stats_math.py` (`_reg_gamma_q`, `_reg_inc_beta`, statcheck, GRIM, GRIMMER, DEBIT, OR/HR/RR CI), `cas.py` (SHA-256 content-addressed store & traversal guard), `coverage.py` (honest abstention & coverage state primitives), `escalation.py`, `schemas.py`. |
| **Layer 1** | `packages/manusift-core` (`manusift_core`) | `manusift_primitives` | Scientific, PDF, CV, symbolic, XML, and spreadsheet libraries (`pymupdf`, `pdfplumber`, `pikepdf`, `openpyxl`, `numpy`, `cv2`, `scipy`, `lxml`, `sympy`, `pint`; optional `pyarrow`, `h5py`) | `mcp`, `fastapi`, `uvicorn`, `manusift_runtime`, `manusift_sandbox`, `manusift_mcp`, all LLM SDKs (`MS006`). `manusift_core/__init__.py` MUST NOT eagerly import heavy libs (`MS002`, incl. `sympy`, `pint`, `lxml`). | Heavy deterministic ingest (`pdf`, `pdf_tables`, `xlsx`, arXiv `.tar.gz`/`.tex` `latex`, PMC/bioRxiv/eLife `jats` XML, bounded `sci_data`), extraction (`figure_panels`, `vector_curves`, `artifact_links`, `chart_targets`), static repo/notebook auditing (`repo_auditor`, `workspace_scanner`), deterministic verifiers (`table_numeric_diff`, `stat_recompute`, `xlsx_eval`, `pdf_security`, `equation_symbolic_dim`, `formal_proof_check`, `curve_visual_diff`, `wetlab_protocol_lint`), domain packs (`packs/bio/`), and `entry_points("manusift_core.detectors")` plugin hosting. |
| **Layer 2a** | `packages/manusift-runtime` (`manusift_runtime`) | `manusift_primitives` *(EXCEPTION: **ONLY** `worker_entry.py` inside isolated child subprocesses may import `manusift_core`)* | Control plane: `pydantic` + Python 3.12 stdlib ONLY | `manusift_sandbox`, `manusift_mcp`, `mcp`, all heavy libs (`cv2`, `scipy`, `skimage`, `pymupdf`, `fitz`, `openpyxl`, `pdfplumber`, `pikepdf`, `torch`, `easyocr`, `numpy`, `PIL`, `imagehash`, `sympy`, `pint`, `lxml`), `fastapi`, `uvicorn`, unsafe deserializers (`MS004`), all LLM SDKs (`MS006`), stdout writes (`MS005`, except `cli.py` non-MCP helper). | Isolated worker pool supervisor, loopback TCP IPC (`127.0.0.1:0`), WAL SQLite + FTS5 + JSON CAS IR persistence (incl. `env_builds`, `registry_cache`, `provenance_nodes`, `provenance_edges`), `ProvenanceGraph` lineage & impact engine, CAS log compactor (`<=4KB` response budgeting), 14-class deterministic failure classifier & retry-loop circuit breaker (`repeat_count >= 2`), Win32 Job Object (`KILL_ON_JOB_CLOSE`) / POSIX process-group cleanup, and `cli.py` JSON output helper. |
| **Layer 2b** | `packages/manusift-sandbox` (`manusift_sandbox`) | `manusift_primitives` | `pydantic`, `httpx` + Python 3.12 stdlib ONLY | `manusift_core`, `manusift_runtime`, `manusift_mcp`, `mcp`, `fastapi`, `uvicorn`, all heavy libs (`MS002`, incl. `sympy`, `pint`, `lxml`), unsafe deserializers (`MS004`), all LLM SDKs (`MS006`), `print`/`sys.stdout.write` (`MS005`). | 18-registry polite-pool scholarly resolver & FAIR Signposting (`registries.py`), SSRF/allowlist/zip-bomb/pure-bytes-picklescan CAS fetcher (`fetcher.py`), 7-ecosystem publication-date time-travel env planner/builder & OCI/Apptainer/SBOM generator (`time_travel.py`), cross-OS `--network=none` sandbox runner + auto-smoke budget extrapolator (`runner.py`), remote Slurm+Apptainer & SSH GPU offload runners with fail-closed `E_POLICY_BUDGET_EXCEEDED` gate (`hpc.py`), path-jailed RO-Crate 1.1 / IEEE 2791 BCO exporter (`exporter.py`), and 100% air-gapped cryptographic replay crate verifier (`replay.py`). |
| **Layer 3** | `apps/mcp-server` (`manusift_mcp` / `manusift-mcp`) | `manusift_primitives`, `manusift_runtime`, `manusift_sandbox` | `mcp`, `pydantic`, `httpx` + Python 3.12 stdlib ONLY | `manusift_core` (NEVER imported directly), all heavy libs (`MS002`, incl. `sympy`, `pint`, `lxml`), `fastapi`, `uvicorn`, all LLM SDKs (`MS006`), `print`/`sys.stdout.write` (`MS005`). | Thin MCP protocol shell (`stdio` default + optional `Streamable HTTP`), `<250ms` cold boot, `<45MB` RSS, **15/15 active composable tools** (exact 15-tool hard ceiling), **7 active `manusift://` Resource Templates**, air-gapped `manusift-mcp replay --offline` CLI subcommand, dual-channel `content` + `structuredContent` + `ResourceLink` formatting, Fail-Closed Escalation envelope serialization. |

---

## 3. v0.3.2 -> v0.4 Workspace Migration Map

ManuSift v0.4 evolves directly from the proven systems-engineering foundations of `v0.3.2` without a greenfield rewrite. During transition, every legacy and new workspace member has an explicit disposition:

| Path | v0.3.2 Role | v0.4 Disposition | Migration Status & Notes |
| :--- | :--- | :--- | :--- |
| `packages/manusift-primitives` | *(Did not exist; duplicated across core & backend)* | **Layer 0 (Active — Core Foundation)** | **Delivered.** Pure-stdlib single source of truth (`MS009`) for `path_utils`, `table_coords`, `stats_math`, `cas`, `coverage`, `escalation`, and `schemas`. |
| `packages/manusift-core` | 59-detector forensic kernel (`51,431 LOC`, 79 files) | **Layer 1 (Active — Refactored Core Engine)** | **Delivered (Phase 1–3).** Lazy `__init__.py` & `api.py` (zero eager heavy imports incl. `sympy`/`pint`/`lxml`), `ingest/` (`figure_mode="reproduction"`, arXiv `.tar.gz`/`.tex` `latex.py`, PMC/bioRxiv/eLife `jats.py`, bounded `sci_data.py`), `extract/`, static `audit/` (`repo_auditor`, `workspace_scanner`), `verify/` (`table_diff`, `stat_verifier`, `xlsx_eval`, `pdf_security`, `equation_verifier`, `formal_proof_verifier`, `curve_diff`, `wetlab_lint` `wetlab_static_lint_only`), and `packs/bio/`. Legacy 36 forensic-only detectors were directly retired; `entry_points("manusift_core.detectors")` metadata discovery is preserved for optional future domain plugins. |
| `packages/manusift-runtime` | *(Lived inside legacy `apps/backend/src/manusift_server`)* | **Layer 2a (Active — Runtime & Persistent IR)** | **Delivered (Phase 1–3).** SQLite WAL + FTS5 + JSON CAS IR (`ir_store`, `state_db` incl. `env_builds`, `registry_cache`, `provenance_nodes`, `provenance_edges`, zero `pickle`), `ProvenanceGraph` lineage & impact engine (`provenance_graph.py`), stdout-immune loopback TCP (`127.0.0.1:0`) worker pool (`worker_manager`, `worker_entry`) with Win32 Job Object / POSIX process-group cleanup, CAS `log_compactor` (`<=4KB`), 14-class `failure_classifier`, `RetryCircuitBreaker`, and non-MCP `cli.py` JSON emitter. |
| `packages/manusift-sandbox` | *(Did not exist)* | **Layer 2b (Active — Sandbox, Time-Travel, HPC & Replay)** | **Delivered (Phase 2–3).** Zero-heavy-import Layer 2b package housing the 18-registry polite-pool resolver & FAIR Signposting (`registries.py`), SSRF/allowlist/zip-bomb/pure-bytes-picklescan CAS fetcher (`fetcher.py`), 7-ecosystem date-anchored time-travel env planner/builder & OCI/Apptainer/SBOM generator (`time_travel.py`), cross-OS `--network=none` sandbox runner + auto-smoke budget extrapolator (`runner.py`), remote Slurm+Apptainer & SSH GPU offload runners with fail-closed `E_POLICY_BUDGET_EXCEEDED` gate (`hpc.py`), path-jailed RO-Crate 1.1 / IEEE 2791 BCO exporter (`exporter.py`), and 100% air-gapped cryptographic replay crate verifier (`replay.py`). |
| `apps/mcp-server` | *(Did not exist)* | **Layer 3 (Active — Primary v0.4 Entrypoint)** | **Delivered (Phase 1–3).** Native `mcp` SDK server (`manusift-mcp`) exposing all **15/15 active tools** (exact 15-tool hard ceiling), **7 active `manusift://` Resource Templates**, and the air-gapped `manusift-mcp replay --offline` CLI subcommand over `stdio` and Streamable HTTP (`<250ms` cold boot, zero heavy imports, zero `manusift_core` imports). |
| `apps/backend` | FastAPI control plane (`5,848 LOC`, 12 files, 22 HTTP routes, internal LLM loop) | **Retired & Deleted (v0.4.0)** | Directly deleted in v0.4.0 after migrating reusable primitives and runtime infrastructure (`cas`, `path_utils`, `stats_math`, `state_db`, `worker_manager`, `worker_entry`, `workspace_scanner`) into Layers 0–3. Legacy FastAPI routes and internal LLM/VLM loops (`MS006`) are permanently removed. |
| `apps/desktop`, `contracts/`, `benchmarks/` | Tauri v2 + React 19 desktop forensic workbench (`~30,358 LOC`), OpenAPI Rust/TS codegen, forensic benchmarks | **Retired & Deleted (v0.4.0)** | Directly deleted in v0.4.0 to eliminate Rust/TS OpenAPI codegen drag and keep the workspace strictly focused on the deterministic MCP server. The proven Win32 Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`) zero-orphan sidecar pattern from `sidecar.rs` was salvaged into `packages/manusift-runtime`. |

### Disposition of the 59 v0.3.2 Detector Specifications

| Tier | Spec Count | v0.4 Disposition | Representative Capabilities |
| :--- | :---: | :--- | :--- |
| **Tier A — Direct Reuse** | **8** | `manusift_core.verify` & `packs/bio` | `stat_grim`, `stat_pvalue`, `stat_percent`, `stat_clinical_integrity`, `stat_sprite`, `stat_corr_psd`, `bio_misidentified_cell_lines`, `bio_nucleotide_reagent_screen`. |
| **Tier B — Refactor / Repurpose** | **15** | `manusift_core.extract` & `verify` | `source_data_consistency` (-> key-aligned `table_numeric_diff`), `xlsx_xml_formula_forensics` (OOXML parser + `_SimpleExcelEvaluator`), `pdf_hidden_prompt_injection` (mandatory `paper_ingest` security preflight), `panel_segmentation` (`figure_panels`), `pdf_vector_curve_duplication` (`vector_curves`), `data_availability_concern` / `supplementary` / `compliance` (`artifact_links`), chart/figure extractors (`chart_targets`). |
| **Tier C — Directly Retired (v0.4.0)** | **36** | **Removed from v0.4.0 core** *(optional future plugins supported via `entry_points("manusift_core.detectors")`)* | 14 image-tampering specs, 3 PDF-tampering/metadata specs, 9 table-fabrication specs, 9 paper-mill/text/citation specs, 1 `stat_pvalue_pileup`. Direct retirement shed `imagehash`/`scikit-image` from default installs while `adapter_catalog` preserves `entry_points` discovery for optional future domain packs. |

---

## 4. Canonical Reproduction IR & Safe Persistence (`parse_calls = 0`)

To eliminate `pickle` arbitrary-code-execution hazards ([`ADR-0003`](adr/0003-retire-pickle-ir-for-sqlite-fts-json-cas.md), `MS004`) and ensure zero-reparse latency across multi-turn agent sessions, `packages/manusift-runtime` persists all state under `MANUSIFT_WORKSPACE` (default `.manusift_repro/`):

```text
.manusift_repro/
├── ir.sqlite                            # SQLite 3 (WAL mode, JSON1, FTS5) — metadata, IR graph, jobs, op_cache, ledger
├── blobs/sha256/{aa}/{bb}/{sha256}      # Immutable CAS blobs (PDFs, LaTeX tarballs, XLSX/CSV, datasets, PNG crops)
├── ir/{bundle_id}/                      # Schema-versioned JSON IR artifacts (outline, tables, anchors, claims)
├── tables/{bundle_id}/{tid}.parquet     # Phase 2 typed Arrow/Parquet large tables & digitized curve series
├── logs/{run_id}/{stream}.jsonl         # Compacted/indexed stdout & stderr streams (Zstd in Phase 2)
├── envs/{env_digest}/                   # Resolved lockfiles, OCI/Apptainer build recipes, SBOMs (Phase 2)
└── crates/{ledger_id}/                  # Exportable RO-Crate 1.1 / IEEE 2791 BCO replay bundles (Phase 2/3)
```

### Five Versioned Canonical IR Entities (`ir_schema_version = "1.0.0"`)

1. **`PaperBundle`**: Created once by `paper_ingest` (keyed by `bndl_<sha256[:16]>`). Holds normalized identifiers (DOI, arXiv ID+version, PMCID/PMID, OpenReview ID), bibliographic metadata (`pub_date` time-travel anchor), source asset hashes, parser tier & honest truncation flags, extracted artifact/DAS links, and `pdf_hidden_prompt_injection` security preflight results.
2. **`ClaimAndTargetGraph`**: Deterministic DAG of `ClaimNode`, `TargetTableCell` (with exact `reported_decimals` for half-ULP rounding bounds `0.5 * 10^(-d)`), `EquationNode`, `FigureSeriesNode`, and `StatTestNode` linked by typed `RelationEdge`s and pinned to exact `SourceAnchor` coordinates (`source_kind`, `blob_sha256`, `rel_path`, `page_0idx`, `bbox_pdf_pts`, `line_start`/`line_end`, `sheet_name`, `cell_a1`).
3. **`ArtifactAndEnvSpec`**: Outputs of `artifacts_resolve` and `env_plan`: resolved code/data artifacts, static `repo_audit` inventory (AST import union, hardcoded paths/`setwd()`, `.ipynb` execution-order hazards, `SpecVsCodeDiff`), host hardware/CUDA probe, publication-date `TimeTravelPolicy` (Phase 2), entrypoints, and explicit missing-artifact gaps.
4. **`ExecutionRun`**: Immutable execution receipt linking `spec_id`, `env_digest`, `SandboxReceipt` (backend, `network_mode`, hardware, determinism env vars), resource telemetry (`wall_ms`, `peak_rss_mb`, `peak_vram_mb`, `exit_code`), CAS log URIs, deterministic `ErrorDiagnosis` (14-class taxonomy + repeat-count signature hash), and SHA-256 `produced_artifacts[]`.
5. **`VerificationLedger`**: Append-only audit ledger tying `ClaimAndTargetGraph` targets to `ExecutionRun` or static verifier outputs. Deterministically computes the **L0–L5 coverage tier**, **`BlockerCertificate`** for unreachable levels, **ACM v1.1 badges**, structured gap attribution (`author_artifact` | `environment` | `policy_gate` | `compute_budget`), and all harness `decision_log_id` overrides recorded via the Escalation Contract.

### SQLite Core Tables (`ir.sqlite`, `PRAGMA journal_mode=WAL`)

- `bundles` — `bundle_id PK`, `doc_hash UNIQUE`, bibliographic/time-travel metadata, JSON payload.
- `text_fts` — `FTS5` virtual table (`porter unicode61`) for sub-5ms zero-reparse full-text search across ingested papers.
- `claim_graphs`, `env_specs`, `env_builds`, `execution_runs`, `ledger_checks` — versioned JSON IR tables indexed by `bundle_id` / `spec_id` / `ledger_id`.
- `provenance_nodes`, `provenance_edges` — deterministic SQLite lineage graph (`Paper -> Claim -> Target -> Env -> Run -> VerificationCheck -> DecisionOverride/Blocker`) supporting `trace_claim_lineage`, `trace_artifact_impact`, and `manusift://graph/{graph_id}/claims`.
- `jobs` — durable async job state (`queued`, `building`, `running`, `succeeded`, `failed`, `timed_out`, `oom_killed`, `cancelled`) with startup crash recovery (`_recover_interrupted_jobs`).
- `op_cache` — content-addressed idempotency cache keyed by `sha256(input_digests + adapter_id + adapter_ver + canonical_params)`.
- `registry_cache` — polite-pool API cache with `ETag` and `ttl_s` for external scholarly registries.

---

## 5. Out-of-Band Worker IPC & Zero-Orphan Process Lifecycle

```mermaid
sequenceDiagram
    participant H as External Harness
    participant M as L3 apps/mcp-server (stdio)
    participant R as L2 manusift-runtime
    participant W as L2 worker_entry.py (Child Process)
    participant C as L1 manusift-core

    H->>M: JSON-RPC tools/call (paper_ingest / run_execute)
    M->>R: dispatch_worker(task_spec)
    R->>R: Bind loopback TCP listener 127.0.0.1:0
    R->>W: Spawn subprocess (Win32 Job Object / Linux cgroup)
    W->>C: Import heavy libs ONLY inside child process
    loop Progress & Telemetry
        W-->>R: JSON-lines over 127.0.0.1:0 TCP (never stdout!)
        R-->>M: Progress event / job state update
        M-->>H: MCP notifications/progress (clean stdout JSON-RPC)
    end
    W->>W: Atomic write result via temp + os.replace to CAS
    W-->>R: Completion receipt + exit code 0
    R->>R: Compact logs <=4KB, classify errors if exit != 0
    R-->>M: Compact typed response + manusift:// ResourceLinks
    M-->>H: JSON-RPC result (content <=400 tok + structuredContent <=4KB)
```

Key reliability guarantees:
- **Zero `stdio` Corruption (`MS005`):** Native C/C++/CUDA libraries (`pymupdf`, `cv2`, `torch`, `R`) routinely write warnings to OS stdout/stderr. Child workers redirect/capture stdout & stderr to CAS log files and emit structured events exclusively over loopback TCP (`127.0.0.1:0`).
- **Zero Orphan Process Trees:** On Windows, `packages/manusift-runtime` attaches worker process trees to a Win32 Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` (salvaged from v0.3.2 `sidecar.rs`). On Linux, workers and execution sandboxes run inside dedicated cgroups v2 scopes reaped cleanly via `cgroup.kill` / `PR_SET_PDEATHSIG`.
- **Crash & OOM Fault Containment:** If a native PDF parser segfaults or a worker OOMs, the MCP server stays alive, marks the job failed, extracts the anchored stderr tail, classifies the error under the 14-class taxonomy, and returns a clean structured error payload.

---

## 6. Two-Phase Network Isolation & Cross-OS Execution (Phase 2 — Delivered)

Running untrusted third-party research code safely requires strict separation of network-enabled setup from air-gapped execution, implemented in Layer 2b (`packages/manusift-sandbox`):

1. **Phase A — Acquisition & Build (`artifacts_fetch`, `env_build`):** Network egress validates HTTPS against a domain allowlist and blocks RFC1918, link-local (`169.254.169.254`), and loopback SSRF IP targets. Archives pass zip-slip, symlink, max-file (`10,000`), decompression-ratio (`100:1`), and byte-budget guards; PyTorch `.pt`/`.pkl` artifacts undergo **pure-bytes Python pickle protocol 0..5 opcode scanning** (`scan_pickle_bytes`, zero `import pickle`) before sandbox mount.
2. **Phase B — Air-Gapped Execution (`run_execute`):** Enforces **`--network=none`** in `sandbox_only`/`dry_run_sandbox` modes with read-only CAS inputs, non-root UID, `--cap-drop=ALL`, `no-new-privileges`, hard CPU/RAM/VRAM/disk/wall quotas, automatic smoke-test budget extrapolation (`COMPUTE_BUDGET_EXCEEDED`), and deterministic environment flags (`PYTHONHASHSEED=0`, `CUBLAS_WORKSPACE_CONFIG=:4096:8`, `TZ=UTC`, `LC_ALL=C`). Native Windows execution of untrusted paper code is hard-blocked (`E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN`).

| Host OS | Control Plane & Core Ingest/Verify Workers | Untrusted Research Code Sandbox (`run_execute`) |
| :--- | :--- | :--- |
| **Linux** | Native Python 3.12 + POSIX PGID / cgroups | Rootless Podman or Docker + **gVisor (`runsc`)** (or `bwrap`) + `--network=none` + NVIDIA Container Toolkit |
| **Windows** | Native Python 3.12 + **Win32 Job Object (`KILL_ON_JOB_CLOSE`)** | **NEVER runs natively on Windows (`E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN`)** — routed into **WSL2 Linux VM** with Rootless Podman/Docker + CUDA-on-WSL2 |
| **macOS** | Native Python 3.12 | **Lima / Colima** lightweight Linux VM running OCI containers (stamps `arch_drift_warning` in `SandboxReceipt` when emulating `x86_64` or CPU-only) |
| **HPC Cluster** | Local or remote Streamable HTTP control plane | **Apptainer `.sif`** (`--containall --no-home --net --network=none --nv`) via remote **Slurm (`sbatch`/`squeue`/`sacct`/`scancel`)** or **SSH GPU** (`hpc.py`), strictly gated by `E_POLICY_BUDGET_EXCEEDED` |

---

## 7. Composable MCP Tool Surface Summary

Layer 3 (`apps/mcp-server`) exposes all **15/15 active composable tools** (exact **15-tool hard ceiling**, `<4.5k` schema tokens), **7 active `manusift://` Resource Templates** (including `manusift://graph/{graph_id}/claims`), and the non-MCP air-gapped CLI subcommand `manusift-mcp replay --offline`, with domain-specific adapters discovered lazily via `adapter_catalog`:

- **Phase 1 Spine (Tools #1–#12 — Active):** `paper_ingest`, `bundle_inspect`, `bundle_query`, `claims_extract`, `artifacts_resolve`, `env_plan`, `run_execute`, `job_inspect`, `job_cancel`, `verify_run`, `ledger_report`, `adapter_catalog`.
- **Phase 2 Expansion (Tools #13–#15 — Active, 15-Tool Ceiling):** `artifacts_fetch`, `env_build`, `cas_export`.
- **Phase 3 Capabilities (Wired Without Exceeding 15-Tool Ceiling):** `ProvenanceGraph` lineage/impact (`ledger_report` + 7th resource template `manusift://graph/{graph_id}/claims`), remote Slurm+Apptainer / SSH GPU runners (`run_execute` `hpc_slurm`/`hpc_ssh_gpu`), `wetlab_protocol_lint` (`verify_run`), and air-gapped replay verification (`manusift-mcp replay --offline`).

For complete tool schemas, `ToolAnnotations`, all 7 active `manusift://` Resource Templates, the offline replay CLI, the Fail-Closed Escalation Contract (`never_guessed: true`), and the 14-class failure taxonomy, see [`docs/MCP_CONTRACT.md`](MCP_CONTRACT.md).
