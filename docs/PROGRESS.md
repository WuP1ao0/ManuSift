# ManuSift v0.4 — Engineering Progress & Verification Log

> **Active Branch:** `feat/repro-mcp-v0.4`  
> **Baseline Commit (v0.3.2):** `3e81edf` (`feat(core,backend): add pinpoint table/cell/A1 forensic annotations & stat/text anchors`)  
> **Status Badges:** `DONE` · `IN_PROGRESS` · `QUEUED` · `BLOCKED`

---

## 1. Current Sprint Snapshot

- **Active Focus:** **Phase 0, Phase 1 & Phase 2 Complete (15/15 Tools, 6 Resource Templates, 5 Layers Isolated) — Ready for Commit / Phase 3 Kickoff**
- **Completed:**
  - **Phase 0 (`P0-01`–`P0-08`):** Enterprise governance docs & ADRs `0001`–`0004`, 10-rule AST linter (`MS001`–`MS010`) + `check_docs_sync.py` + lint suite, dual-OS CI/hygiene workflows (`.github/workflows/`), pure-stdlib Layer 0 `packages/manusift-primitives`, direct retirement/deletion of legacy `apps/desktop`, OpenAPI `contracts/`, and `benchmarks/`, lazy-import `manusift_core/__init__.py` & `api.py` + `figure_mode="reproduction"`.
  - **Phase 1 MVP v1 (`P1-01`–`P1-09`):** Layer 2a `packages/manusift-runtime` (SQLite WAL + FTS5 + JSON CAS IR retiring `parsed_doc.pkl`, stdout-immune loopback TCP `127.0.0.1:0` worker pool with Win32 Job Object / POSIX PGID cleanup, CAS log compactor `<=4KB`, 14-class failure classifier & `RetryCircuitBreaker`), Layer 3 `apps/mcp-server` (12 MVP v1 tools, 5 canonical `manusift://` Resource Templates, live `stdio` JSON-RPC framing smoke test), Layer 1 `manusift-core` ingest/extract/audit/verify/packs refactor, and direct retirement/deletion of legacy `apps/backend` and the 36 Tier C forensic-only v0.3.2 detectors (preserving `entry_points("manusift_core.detectors")` plugin discovery in `adapter_catalog`).
  - **Phase 2 (`P2-01`–`P2-06`):** Layer 2b `packages/manusift-sandbox` (zero heavy imports, zero `manusift_core`/`manusift_runtime`/`mcp`/`pickle`: 18-registry polite-pool & FAIR Signposting resolver, SSRF/zip-bomb/pure-bytes-picklescan CAS fetcher, 7-ecosystem date-anchored time-travel env planner/builder w/ OCI/Apptainer/SBOM, cross-OS `--network=none` sandbox runner w/ native-Windows hard block & auto-smoke budget extrapolator, path-jailed RO-Crate 1.1 / IEEE 2791 BCO exporter); Layer 1 source-first arXiv `.tar.gz`/`.tex` LaTeX, XXE-safe lazy-`lxml` JATS XML, bounded `sci_data` readers, and lazy-`sympy`/`pint` `equation_symbolic_dim`, `formal_proof_check`, & `curve_visual_diff` verifiers; Layer 3 expanded to exact **15/15 active tools** (`+artifacts_fetch`, `+env_build`, `+cas_export`) and **6 active `manusift://` Resource Templates** (`+manusift://ledger/{ledger_id}/rocrate`), verified with **361/361 passing tests** across 6 suites and **5-layer CI fresh-subprocess isolation** (`17.9 ms` L3 cold boot).
- **Next Up:** Phase 3 (`P3-01`–`P3-04`) — full SQLite `Claim -> Target -> Execution -> Verification` lineage queries, remote Slurm+Apptainer/SSH GPU runners with budget gates, `wetlab_protocol_lint`, and offline air-gapped `manusift-mcp replay --offline` CLI.

---

## 2. Phase 0 — Foundation, Governance & Boundary Hygiene

| Task ID | Deliverable | Owner Layer / Area | Status | Notes / Reference |
| :--- | :--- | :--- | :---: | :--- |
| `P0-01` | Enterprise governance docs (`AGENTS.md`, `CONTRIBUTING.md`, `README.md`, `docs/*`) | Governance / Docs | `DONE` | All 14 canonical governance, contract, guardrail, and ADR files authored and ground-truth synced on `feat/repro-mcp-v0.4`. |
| `P0-02` | Architectural Decision Records (`ADR-0001` through `ADR-0004` + index) | `docs/adr/` | `DONE` | Repositioning, 4-layer DAG, `pickle` retirement, zero hidden LLM & fail-closed escalation. |
| `P0-03` | 10-rule Architecture & Boundary AST Linter (`MS001`–`MS010`) + Docs Sync check | `scripts/lint/`, `tests/lint/` | `DONE` | Pure-stdlib `check_architecture.py` & `check_docs_sync.py` verified with 130/130 `pytest` cases & `python -S`. |
| `P0-04` | Cross-platform CI matrix (`ubuntu-latest` + `windows-latest`, Python 3.12) + Hygiene & GitHub templates | `.github/` | `DONE` | `ci.yml` (including L0–L3 fresh-subprocess isolation), `hygiene.yml`, PR template, and issue templates authored & YAML-validated. |
| `P0-05` | Extract Layer 0 pure-stdlib `packages/manusift-primitives` (`path_utils`, `table_coords`, `stats_math`, `cas`, `coverage`, `escalation`, `schemas`) | `packages/manusift-primitives` | `DONE` | Pure Python 3.12 stdlib only (`0` third-party deps); verified by stdlib-purity AST & fresh-subprocess isolation tests. |
| `P0-06` | Directly retire & delete `apps/desktop`, legacy OpenAPI `contracts/`, and `benchmarks/` from v0.4 workspace | Workspace root | `DONE` | Deleted from `feat/repro-mcp-v0.4`; Win32 Job Object (`KILL_ON_JOB_CLOSE`) pattern salvaged into `packages/manusift-runtime`. |
| `P0-07` | Eliminate eager `cv2`/`numpy` import from `manusift_core/__init__.py` & `api.py` + add `figure_mode="reproduction"` | `packages/manusift-core` | `DONE` | Lazy PEP 562 `__init__.py` & `api.py` verified with 0 eager heavy imports (`MS002`) and lossless `figure_mode="reproduction"` ingest. |
| `P0-08` | Phase 0 Exit Gate: green `uv lock --check`, Ruff, `MS001`–`MS010`, `check_docs_sync.py`, L0–L3 isolation, and full `pytest` | CI / All | `DONE` | 100% green across all CI & hygiene gates on `feat/repro-mcp-v0.4`. |

---

## 3. Phase 1 — MVP v1 Spine (12 Composable MCP Tools & Safe Canonical IR)

| Task ID | Deliverable | Target Modules / Tools | Status | Notes / Reference |
| :--- | :--- | :--- | :---: | :--- |
| `P1-01` | Layer 2 `packages/manusift-runtime` scaffold: SQLite WAL + FTS5 + JSON CAS IR (retire `parsed_doc.pkl`, `MS004`) | `packages/manusift-runtime` | `DONE` | `state_db.py` + `ir_store.py` (WAL, FTS5, `op_cache`, zero `pickle`); [ADR-0003](adr/0003-retire-pickle-ir-for-sqlite-fts-json-cas.md). |
| `P1-02` | Stdout-immune loopback TCP (`127.0.0.1:0`) worker pool + Win32 Job Object / POSIX PGID cleanup | `packages/manusift-runtime` | `DONE` | `worker_manager.py` + `worker_entry.py` (sole L2->L1 bridge) with zero-orphan process-tree teardown. |
| `P1-03` | CAS log compactor (`<=4KB`), 14-class deterministic failure classifier & `repeat_count >= 2` circuit breaker (**M01, M05**) | `packages/manusift-runtime` | `DONE` | `log_compactor.py` + `failure_classifier.py` (`RetryCircuitBreaker` emitting `REPEATED_FAILURE_LOOP`); [`docs/MCP_CONTRACT.md`](MCP_CONTRACT.md) §5. |
| `P1-04` | Layer 3 `apps/mcp-server` thin shell (`stdio` + Streamable HTTP, `<250ms` boot, `<45MB` RSS) + 5 `manusift://` Resource Templates | `apps/mcp-server` | `DONE` | Zero heavy imports, zero `manusift_core` imports (`MS002`, `MS003`, `MS005`), ~30ms cold boot, live `stdio` JSON-RPC smoke test (`test_mcp_stdio_smoke.py`). |
| `P1-05` | Ingest & IR tools (`paper_ingest` w/ mandatory `pdf_hidden_prompt_injection`, `bundle_inspect`, `bundle_query`, `claims_extract`) (**M02**) | Tools #1–#4 | `DONE` | Zero-reparse (`parse_calls=0`) + dual-channel `<=400 tok` / `<=4KB` CAS spill + local LaTeX/PDF/XLSX ingest. |
| `P1-06` | Resolve, static `repo_audit` + host hardware/CUDA probe (`artifacts_resolve`, `env_plan`) (**M04, M06, M09, M10**) | Tools #5–#6 | `DONE` | `repo_auditor.py` + `workspace_scanner.py` emit `SpecVsCodeDiff`, `BlockerCertificate`s, and `never_guessed: true` escalations. |
| `P1-07` | Managed execution & job ops (`run_execute`, `job_inspect`, `job_cancel`) (**M01, M05**) | Tools #7–#9 | `DONE` | Bounded async subprocess execution, `decision_log_id` provenance roundtrip, paginated CAS log slices, `job_cancel` process-tree kill. |
| `P1-08` | Deterministic verifiers & receipts (`verify_run`, `ledger_report`, `adapter_catalog`) (**M03, M08**) | Tools #10–#12 | `DONE` | `table_numeric_diff`, `stat_recompute`, `log_diagnose`, `xlsx_eval`, `bio_reagents`, `pdf_security`, `doc_stats`, L0–L5 + `BlockerCertificate` + progressive adapter discovery. |
| `P1-09` | Directly retire legacy `apps/backend` and 36 Tier C forensic-only v0.3.2 detectors; preserve `entry_points` plugin discovery | Workspace / `manusift-core` | `DONE` | Directly deleted legacy `apps/backend` & 36 forensic-only detectors (shedding `imagehash`/`scikit-image`); `adapter_catalog` inspects `entry_points("manusift_core.detectors")` metadata without loading heavy modules. |

---

## 4. Phase 2 — Time-Travel Environments, Air-Gapped Sandbox & Source-First LaTeX/JATS (`+3` Tools -> 15-Tool Ceiling)

| Task ID | Deliverable | Target Modules / Tools | Status | Notes / Reference |
| :--- | :--- | :--- | :---: | :--- |
| `P2-01` | Source-first ingest: arXiv `.tar.gz`/`.tex` LaTeX, PMC/bioRxiv/eLife JATS XML, and bounded scientific data readers (`.csv.gz`/`.npy`/`.npz`/`.mat`/`.parquet`/`.h5`) | `packages/manusift-core` | `DONE` | Pure-stdlib bomb-safe `latex.py` (`\input`/`\newcommand` expansion), XXE-safe lazy-`lxml` `jats.py`, and bounded `sci_data.py` (`allow_pickle=False` + `TruncationEvent` honesty); eliminates PDF OCR loss on LaTeX/JATS papers. |
| `P2-02` | 18-registry polite-pool resolver & `artifacts_fetch` (allowlisted egress, SSRF guard, zip-slip/bomb guard, pure-bytes `picklescan`) (**M06, M07**) | `packages/manusift-sandbox`, Tool #13 | `DONE` | Layer 2b `registries.py` (18 registries, FAIR Signposting, `E_POLICY_NDA_REQUIRED` gate) + `fetcher.py` (pure-bytes pickle protocol 0..5 scanner, zero `import pickle`); brings live surface to 13/15 tools. |
| `P2-03` | `packages/manusift-sandbox`: time-travel `env_build` (`uv --exclude-newer`, P3M, `pixi`, `renv`, Julia, `elan`, Guix/Nix, OCI/Apptainer/SBOM) (**M11**) | `packages/manusift-sandbox`, Tool #14 | `DONE` | Layer 2b `time_travel.py` + `state_db.py` `env_builds` persistence emitting content-addressed `env_digest` + CAS handles; brings live surface to 14/15 tools. |
| `P2-04` | `--network=none` execution backends (Linux Podman+gVisor/Docker/bwrap, Windows WSL2, macOS Lima, Apptainer) + auto-smoke-test extrapolator (**M12**) | `packages/manusift-sandbox` | `DONE` | Layer 2b `runner.py` hard-blocks native Windows execution (`E_SANDBOX_WINDOWS_NATIVE_FORBIDDEN`), stamps macOS `arch_drift_warning`, and emits `COMPUTE_BUDGET_EXCEEDED` escalations. |
| `P2-05` | Phase 2 verifiers: `equation_symbolic_dim` (lazy SymPy+Pint), `formal_proof_check` (Lean 4/Coq/Isabelle), `curve_visual_diff` (DTW/RMSE/Fréchet/SSIM+pHash) (**M13**) | `packages/manusift-core` | `DONE` | `equation_verifier.py` (lazy `sympy`/`pint` + seeded Schwarz-Zippel), `formal_proof_verifier.py` (`E_VERIFY_PROOF_SORRY_OR_AXIOM` + optional kernel), `curve_diff.py` (vector axis calibration + 3-panel residual PNG). |
| `P2-06` | Path-jailed `cas_export` (artifacts, lockfiles, OCI/Apptainer recipes, RO-Crate 1.1 JSON-LD, IEEE 2791 BCO) + 6th resource template | `packages/manusift-sandbox`, Tool #15 | `DONE` | Layer 2b `exporter.py` (`resolve_jailed_export_path`) wired to Tool #15 `cas_export` (exact **15/15 ceiling**) and `manusift://ledger/{ledger_id}/rocrate` (6/6 active resource templates). |

---

## 5. Phase 3 — Provenance Graph, Remote HPC/GPU & L5 Enclave Handoff

| Task ID | Deliverable | Target Modules / Area | Status | Notes / Reference |
| :--- | :--- | :--- | :---: | :--- |
| `P3-01` | Full `Claim -> Target -> Execution -> Verification` SQLite provenance graph queries | `packages/manusift-runtime` | `QUEUED` | End-to-end lineage tracking. |
| `P3-02` | Remote HPC / GPU runners (Slurm + Apptainer `.sif`, SSH GPU) with explicit budget approval gates | `packages/manusift-sandbox` | `QUEUED` | `E_POLICY_BUDGET_EXCEEDED` escalation gate. |
| `P3-03` | `wetlab_protocol_lint` (Autoprotocol/LabOP + SciCrunch RRID/Cellosaurus/PubChem) | `packages/manusift-core` | `QUEUED` | Explicitly scoped as `wetlab_static_lint_only`. |
| `P3-04` | Offline air-gapped RO-Crate 1.1 / IEEE 2791 BCO replay CLI (`manusift-mcp replay --offline`) | `apps/mcp-server` | `QUEUED` | Third-party L5 enclave & peer-review verification. |

---

## 6. Verification Log

| Date (UTC) | Commit / Branch | Commands Run | Outcome | Summary |
| :--- | :--- | :--- | :---: | :--- |
| `2026-12-25` | `3e81edf` (`v0.3.2` baseline) | Pre-pivot read-only codebase audit (`run_0dc7c2d4bffa`) | `BASELINE` | Verified 79 core files (`51,431 LOC`), 12 backend files (`5,848 LOC`), 59 detector specs (8 Tier A / 15 Tier B / 36 Tier C), 147 Python tests (`11,508 LOC`). |
| `2026-12-25` | `feat/repro-mcp-v0.4` (working tree) | `uv run --no-sync python scripts/lint/check_docs_sync.py` + link & cross-doc audit (`P0-01`, `P0-02`) | `PASS` | All 14 governance, contract, guardrail, and ADR files verified (`0` docs-sync issues, `0` broken relative links, 100% tool/rule/layer parity). |
| `2026-12-25` | `feat/repro-mcp-v0.4` (working tree) | `.venv/Scripts/ruff.exe check scripts/lint tests/lint`, `.venv/Scripts/ruff.exe format --check scripts/lint tests/lint`, `.venv/Scripts/pytest.exe -v tests/lint/test_architecture_linter.py`, `.venv/Scripts/python.exe scripts/lint/check_docs_sync.py`, `.venv/Scripts/python.exe -S scripts/lint/check_architecture.py --help` (`P0-03`, `P0-04`) | `PASS` | Ruff lint/format `0` errors (`3 files already formatted`); `130/130` linter & docs-sync pytest tests passed; `check_docs_sync.py` `0` issues; pure-stdlib `-S` execution verified. |
| `2026-12-25` | `feat/repro-mcp-v0.4` (working tree) | `uv lock --check`, `uv run --no-sync ruff format --check .`, `uv run --no-sync ruff check .`, `uv run --no-sync python scripts/lint/check_architecture.py`, `uv run --no-sync python scripts/lint/check_docs_sync.py`, L0/L1/L2/L3 fresh-subprocess isolation & cold-boot checks, `uv run --no-sync pytest -v` (incl. live `manusift-mcp --transport stdio` JSON-RPC smoke test) (`P0-05`–`P0-08`, `P1-01`–`P1-09`) | `PASS` | `uv lock --check` OK (`72` pkgs); Ruff check `0` errors, Ruff format `96` files formatted; `check_architecture.py` `55` files scanned / `0` `MS001`–`MS010` violations; `check_docs_sync.py` `0` issues; L0 stdlib-only / L1 lazy-import / L2 & L3 zero core/heavy/pickle isolation verified; L3 `manusift_mcp` cold-boot `30.1 ms` (`<250 ms` target); `222/222` pytest tests passed across all 5 suites (`primitives`: 22, `core`: 24, `runtime`: 34, `mcp-server`: 12 incl. live `stdio` smoke, `lint`: 130). |
| `2026-12-25` | `feat/repro-mcp-v0.4` (working tree) | `uv lock --check`, `uv run --no-sync ruff format --check .`, `uv run --no-sync ruff check .`, `uv run --no-sync python scripts/lint/check_architecture.py`, `uv run --no-sync python scripts/lint/check_docs_sync.py`, YAML validation (`.github/workflows/ci.yml` & `hygiene.yml`), 14-doc relative-link check, all 5 CI fresh-subprocess isolation checks (`L0`, `L1`, `L2a`, `L2b`, `L3` incl. `sympy`/`pint`/`lxml`), `uv run --no-sync pytest -v` (`P2-01`–`P2-06` + `P2E` Audit & Docs Sync) | `PASS` | `uv lock --check` OK (`82` pkgs); Ruff format `116` files already formatted, Ruff check `0` errors; `check_architecture.py` `67` files scanned / `0` `MS001`–`MS010` violations; `check_docs_sync.py` `0` issues (all 5 workspace members synced, `0` broken relative links across 14 docs); `ci.yml` & `hygiene.yml` valid YAML; all 5 layers isolated in fresh subprocesses (`L0`: 81 stdlib modules, `L1`: 0 eager heavy incl. `sympy`/`pint`/`lxml`, `L2a`/`L2b`: 0 cross-sibling/core/heavy/pickle, `L3` cold-boot `17.9 ms` `<250 ms` target); `361/361` pytest tests passed (`0` skipped, `0` failed) across 6 suites (`primitives`: 22, `core`: 39, `runtime`: 37, `sandbox`: 93, `mcp-server`: 17 incl. live `stdio` smoke & Phase 2 E2E, `lint`: 153). |

---

## 7. Mandatory Agent Update Protocol

Every agent or contributor finishing a unit of work on `feat/repro-mcp-v0.4` **MUST** update this file in the same commit or pull request:
1. Update the **Current Sprint Snapshot** and relevant task row status (`QUEUED` -> `IN_PROGRESS` -> `DONE` or `BLOCKED`).
2. Append one factual row to the **Verification Log** listing the exact commands executed (`ruff`, `check_architecture.py`, `check_docs_sync.py`, fresh-subprocess isolation, `pytest`) and observed counts/exit codes.
3. Never mark a task `DONE` without observed passing command output in the current workspace.
