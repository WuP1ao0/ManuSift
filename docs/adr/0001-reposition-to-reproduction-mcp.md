# ADR-0001: Reposition ManuSift to a Deterministic Paper-Reproduction MCP Server

- **Status:** Accepted
- **Date:** 2026-12-25
- **Scope:** Repository positioning, product surface, MCP tool ceiling, and detector plugin architecture

---

## Context

Through `v0.3.2` (baseline commit `3e81edf`), ManuSift was structured as a local-first academic-integrity desktop workbench (`apps/desktop` Tauri v2 + React 19 UI at ~30,358 LOC, `apps/backend` FastAPI REST/SSE control plane at 5,848 LOC, and `packages/manusift-core` with 59 forensic detectors at 51,431 LOC).

A comprehensive cross-domain empirical investigation and codebase audit (`run_0dc7c2d4bffa`) established two decisive realities:

1. **Where AI Agent Harnesses Actually Fail in Science:** Across **PaperBench** (`arXiv:2504.01848`), **CORE-Bench** (`arXiv:2409.11363`), **ScienceAgentBench** (`arXiv:2410.05080`), **The Complexity Trap** (`arXiv:2508.21433`), **AEA Data Editor** (2023–2025), **Samuel & Mietchen** (2024), and **Trisovic et al.** (2022), **50%–85%** of paper-reproduction failures and **60%–85%** of token waste stem from pure mechanical friction: raw PDF/table misreading, link rot, unpinned dependencies (`41.65%` `ModuleNotFoundError`), hardcoded paths (`setwd()`/`FileNotFoundError`), verbose log bloat (`~84%` of turn tokens), and silent semantic failures (`58%–60%` of ScienceAgentBench errors).
2. **ManuSift's Existing Systems Engineering Is Already Ideal for MCP:** `D:\ManuSift` already solves the hardest engineering problems of a local scientific MCP server — zero-heavy-import control-plane isolation, stdout-immune loopback TCP worker IPC (`127.0.0.1:0`), SHA-256 CAS, zero-reparse caching, bi-directional Excel A1 coordinates, pure-stdlib statistical recomputation, honest coverage/abstention semantics, and an `entry_points("manusift_core.detectors")` plugin registry. Meanwhile, maintaining ~30k LOC of forensic desktop UI and Rust/TypeScript OpenAPI codegen created severe velocity drag, and 36 of the 59 detectors are forensic-only misconduct heuristics rather than reproduction primitives.

---

## Decision

1. **Reposition Product Identity to ManuSift v0.4 — Deterministic Paper-Reproduction MCP Server:**
   - Primary runtime target becomes a thin, headless Model Context Protocol server (`apps/mcp-server`, `stdio` default + optional `Streamable HTTP`) serving external Agent Harnesses (Claude Code, Codex CLI, Cursor, OpenHands, Antigravity).
   - Operational target is **Ceiling-Bounded 100% Coverage** across six tiers (**L0–L5**): reach every paper's objective epistemic ceiling $L_{\max}(P)$ deterministically and emit a machine-verifiable `BlockerCertificate` for any of the 5 irreducible hard walls.
2. **Enforce a 12-Tool MVP v1 Surface & Hard 15-Tool Ceiling:**
   - **MVP v1 (12 composable tools):** `paper_ingest`, `bundle_inspect`, `bundle_query`, `claims_extract`, `artifacts_resolve`, `env_plan`, `run_execute`, `job_inspect`, `job_cancel`, `verify_run`, `ledger_report`, `adapter_catalog`.
   - **Planned Phase 2/3 (+3 tools -> 15-tool hard ceiling, ~2.6k total schema tokens):** `artifacts_fetch`, `env_build`, `cas_export`.
   - All domain specialization (6 scientific domains + optional forensics) lives behind pluggable adapters discovered lazily via `adapter_catalog`.
3. **Classify and Refactor the 59 v0.3.2 Detector Specs Without Discarding Proven Assets:**
   - **Tier A (8 specs — Direct Reuse):** Core statistical verifiers (`stat_grim`, `stat_pvalue`, `stat_percent`, `stat_clinical_integrity`, `stat_sprite`, `stat_corr_psd`) and biomedical reagent pack (`bio_misidentified_cell_lines`, `bio_nucleotide_reagent_screen`).
   - **Tier B (15 specs — Refactor/Repurpose):** Repurpose `source_data_consistency` into key-aligned `table_numeric_diff`, extract OOXML parser/`_SimpleExcelEvaluator`, promote `pdf_hidden_prompt_injection` to mandatory `paper_ingest` security preflight, and convert panel/curve/DAS extractors into structured IR extractors.
   - **Tier C (36 specs — Directly Retired in v0.4.0; `entry_points` Preserved for Future Plugins):** Directly retire and delete the 36 forensic-only misconduct detectors (copy-move, ELA, pHash, AI-figure, paper-mill, tortured phrases, Empirical-Bayes calibration) from the v0.4.0 workspace to shed `imagehash`/`scikit-image` from default installs, while retaining `entry_points("manusift_core.detectors")` metadata discovery in `adapter_catalog` for optional future third-party/domain plugins.
4. **Directly Retire & Delete `apps/desktop`, Legacy `contracts/`, `benchmarks/`, and Legacy `apps/backend`:**
   - Directly delete `apps/desktop` (~30k LOC), generated OpenAPI Rust/TS `contracts/`, and forensic `benchmarks/` from the v0.4.0 workspace (salvaging `sidecar.rs`'s Win32 Job Object `KILL_ON_JOB_CLOSE` pattern into Layer 2 runtime).
   - Migrate reusable control-plane modules out of `apps/backend` into `packages/manusift-primitives`, `packages/manusift-runtime`, and `apps/mcp-server`, permanently delete legacy `apps/backend`, and strip all legacy internal LLM/VLM loops (`MS006`).

---

## Alternatives Considered

1. **Keep ManuSift as an End-to-End Desktop Forensic Workbench and Bolt on an MCP Endpoint:**
   - *Rejected:* Maintains ~30k LOC of Tauri/React/OpenAPI drag, keeps heavy vision dependencies (`scikit-image`, `imagehash`) in default installs, and muddies positioning between misconduct detection and paper reproduction.
2. **Greenfield Rewrite in a Separate Repository:**
   - *Rejected:* Discards 51k LOC of battle-tested PDF/table/XLSX ingestion, pure-stdlib statistical math, A1 spatial anchoring, defensive path guardrails (`36b2daa`), loopback TCP worker isolation, and 147 regression tests.
3. **Expose 50+ Fine-Grained Domain-Specific MCP Tools (e.g., `check_r_env`, `diff_latex_table`, `check_lean4`):**
   - *Rejected:* Triggers Anthropic's 150k-token MCP schema-bloat paradox and degrades LLM tool selection across Claude Code and Cursor. Coarse composable lifecycle tools + `adapter_catalog` progressive discovery keeps total tool definitions under ~2.6k tokens.

---

## Consequences

- **Positive:** Immediate 60%–85% token reduction for external coding harnesses; universal cross-harness portability over `stdio`/Streamable HTTP; lightweight default dependency footprint (no `imagehash`/`scikit-image`/Tauri/FastAPI drag); preserves `entry_points("manusift_core.detectors")` plugin extensibility for future domain packs.
- **Negative / Trade-offs:** No bundled GUI or forensic-misconduct detector pack in v0.4.0 core (CLI/MCP-first; optional lightweight CAS web viewer deferred to Phase 3).
- **Migration Impact:** Executed across Phase 0 (`manusift-primitives` extraction, governance, CI, deletion of `apps/desktop`, `contracts/`, `benchmarks/`) and Phase 1 (`manusift-core` refactor, `manusift-runtime`, `apps/mcp-server` 12 MVP v1 tools, direct retirement of legacy `apps/backend` and 36 forensic-only detectors), unlocking Phase 2 (`+3` tools, time-travel & sandbox) -> Phase 3 (HPC/RO-Crate).

---

## Verification & Enforcement

- Tool count ceiling (12 MVP v1, 15 hard max) and wire envelopes are governed by [`docs/MCP_CONTRACT.md`](../MCP_CONTRACT.md) and tested in `apps/mcp-server` schema tests.
- Workspace and documentation alignment are verified in CI via `scripts/lint/check_docs_sync.py`.
- Plugin decoupling is verified via `importlib.metadata.entry_points(group="manusift_core.detectors")` integration tests.
