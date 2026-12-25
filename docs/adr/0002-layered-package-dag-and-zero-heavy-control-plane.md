# ADR-0002: Strict 4-Layer Acyclic Package DAG & Zero-Heavy-Import Control Plane

- **Status:** Accepted *(Updated 2026-12-25 for Phase 2 Layer 2b `packages/manusift-sandbox` & `sympy`/`pint`/`lxml` lazy isolation)*
- **Date:** 2026-12-25
- **Scope:** Workspace package topology (`packages/*`, `apps/*` — 5 members across 4 layers), import boundaries, and worker IPC architecture

---

## Context

An MCP `stdio` server is spawned on demand by external Agent Harnesses (Claude Code, Codex CLI, Cursor) and stays resident for the lifetime of an agent session. In `D:\ManuSift` `v0.3.2`, two architectural issues threatened this runtime profile:

1. **Duplicate Primitives Across Workspace Boundaries:** Defensive path guards (`path_utils.py`, created after commit `36b2daa`) were duplicated between `packages/manusift-core` and `apps/backend`, and pure-stdlib incomplete gamma/beta math (`_reg_gamma_q`, `_reg_inc_beta`) was duplicated between `stats_algo.py` and `agent_primitives.py`, requiring manual parity tests to avoid silent drift.
2. **Eager Heavy Imports & Control-Plane Bloat Risk:** In `v0.3.2`, `manusift_core/__init__.py` imported `engine.py`, whose line 28 eagerly imported `runtime_cache.py` -> `cv2` and `numpy`. Pulling `cv2`, `scipy`, `pymupdf`, `openpyxl`, `skimage`, or `torch` into an MCP control plane destroys `<250ms` cold boot, inflates idle RSS to hundreds of megabytes, risks native C-extension segfaults killing the MCP session, and leaks native C-library stdout warnings onto the MCP `stdio` JSON-RPC stream.

---

## Decision

Enforce a **strict 4-layer acyclic workspace package DAG across 5 workspace members** with an ironclad control-plane vs. isolated-worker import boundary:

1. **Layer 0 — `packages/manusift-primitives` (`manusift_primitives`):**
   - **100% pure Python 3.12 stdlib ONLY** (`0` third-party dependencies, `0` workspace dependencies).
   - Single-source home (`MS009`) for `path_utils.py` (`existing_file_path`, `existing_dir_path`), `table_coords.py` (`resolve_a1_to_table_coord`), `stats_math.py` (`_reg_gamma_q`, `_reg_inc_beta`, statcheck, GRIM, GRIMMER, DEBIT, OR/HR/RR CI), `cas.py` (SHA-256 CAS & traversal guard), `coverage.py` (honest abstention & coverage state primitives), `escalation.py`, and `schemas.py`.
2. **Layer 1 — `packages/manusift-core` (`manusift_core`):**
   - Heavy deterministic ingest (PDF, arXiv `.tar.gz`/`.tex` LaTeX, PMC JATS XML, bounded `sci_data`), claim/table/figure extraction, static `repo_audit`, verifiers (`table_numeric_diff`, `stat_recompute`, `xlsx_eval`, `pdf_security`, `equation_symbolic_dim`, `formal_proof_check`, `curve_visual_diff`), and domain packs (`packs/bio/`).
   - Depends **ONLY** on `manusift_primitives` + scientific/PDF/CV/symbolic/XML libraries. **NEVER** imports `mcp`, `fastapi`, `uvicorn`, `manusift_runtime`, `manusift_sandbox`, or `manusift_mcp`.
   - `manusift_core/__init__.py` and `manusift_core/api.py` MUST NOT eagerly import heavy libraries (`cv2`, `scipy`, `skimage`, `pymupdf`, `fitz`, `openpyxl`, `pdfplumber`, `pikepdf`, `torch`, `easyocr`, `numpy`, `PIL`, `imagehash`, `sympy`, `pint`, `lxml`).
3. **Layer 2a — `packages/manusift-runtime` (`manusift_runtime`):**
   - Control-plane worker supervisor, loopback TCP IPC (`127.0.0.1:0`), WAL SQLite + FTS5 + JSON CAS persistence, CAS log compactor (`<=4KB`), 14-class failure classifier & circuit breaker, and Win32 Job Object (`KILL_ON_JOB_CLOSE`) / POSIX PGID cleanup.
   - Control plane depends **ONLY** on `manusift_primitives` + `pydantic` (+ stdlib) — **ZERO heavy imports**, **ZERO `manusift_sandbox`**, **ZERO `mcp`**.
   - **ONLY** `worker_entry.py` (executed strictly inside isolated child subprocesses) is permitted to import `manusift_core`.
4. **Layer 2b — `packages/manusift-sandbox` (`manusift_sandbox`):**
   - Transport-agnostic Phase 2 acquisition, time-travel environment planning/building, cross-OS `--network=none` sandbox runner + auto-smoke budget extrapolator, and path-jailed RO-Crate 1.1 / IEEE 2791 BCO exporter.
   - Depends **ONLY** on `manusift_primitives`, `pydantic`, and `httpx` (+ stdlib) — **ZERO `manusift_core`**, **ZERO `manusift_runtime`**, **ZERO `mcp`/`fastapi`/`uvicorn`**, **ZERO heavy imports** (incl. `sympy`, `pint`, `lxml`), and **ZERO `pickle`** (uses pure-bytes pickle opcode scanning).
5. **Layer 3 — `apps/mcp-server` (`manusift_mcp`):**
   - Thin MCP protocol shell (`stdio` default + Streamable HTTP), `<250ms` cold boot, `<45MB` RSS, exposing all **15/15 active tools** and **6 active `manusift://` Resource Templates**.
   - Depends **ONLY** on `manusift_primitives`, `manusift_runtime`, `manusift_sandbox`, `mcp`, `pydantic`, and `httpx` — **ZERO heavy imports** and **ZERO `manusift_core` imports**.
   - Zero `print(...)` or `sys.stdout.write(...)` calls (`MS005`); all heavy worker progress streams over loopback TCP (`127.0.0.1:0`) and maps cleanly to MCP `notifications/progress`.

---

## Alternatives Considered

1. **Single Monolithic Python Package (`manusift`) Importing Everything In-Process:**
   - *Rejected:* Fails `<250ms` cold-boot and `<45MB` RSS budgets; a single `pymupdf` or `cv2` segfault/OOM terminates the host MCP server; C-level library chatter corrupts `stdio` JSON-RPC framing.
2. **Two-Package Split (`manusift-core` + `apps/mcp-server`) Without Layer 0 or Layer 2:**
   - *Rejected:* Re-introduces code duplication for `path_utils`, `table_coords`, `cas`, and pure-stdlib `stats_math`, and tangles worker supervision/SQLite persistence directly with MCP wire serialization, making CLI replay (`manusift-mcp replay --offline`) and standalone runtime tests harder to isolate.
3. **Communicating With Worker Subprocesses Over Child `stdout` Pipes:**
   - *Rejected:* Fragile in scientific Python because native extensions (`OpenCV`, `PyMuPDF`, `CUDA`, `R`) write unsuppressed C-level warnings directly to file descriptor `1`, corrupting framed JSON-lines IPC. Ephemeral loopback TCP (`127.0.0.1:0`) plus atomic temp-file writes is completely immune to stdout noise.

---

## Consequences

- **Positive:** Sub-250ms MCP startup and `<45MB` control-plane RSS; pure-stdlib statistical verification (`stat_recompute`) runs in `<1ms` in-process with zero `scipy` tax; complete fault isolation for heavy PDF/CV workers; zero primitive duplication across packages.
- **Negative / Trade-offs:** Oneshot worker subprocesses incur process-spawn latency (~150–300ms) on heavy worker calls until optional warm-worker pooling is enabled in Phase 2; strict import boundaries require developers to keep clean serialization boundaries across `worker_entry.py`.
- **Migration Impact:** Reusable symbols were migrated out of retired legacy `apps/backend` and `manusift_core` into single-source `manusift_primitives` and `manusift_runtime` in Phase 0–1; all active code now obeys the strict 4-layer DAG with zero legacy waivers.

---

## Verification & Enforcement

- **`MS002`** (`scripts/lint/check_architecture.py`): Enforces Layer 0 stdlib purity, zero heavy imports (incl. `sympy`, `pint`, `lxml`) in Layer 2a control plane, Layer 2b `manusift_sandbox`, & Layer 3 `manusift_mcp`, and zero eager heavy imports in `manusift_core/__init__.py`.
- **`MS003`**: Enforces the exact 4-layer acyclic workspace import DAG across all 5 workspace members (`L0`, `L1`, `L2a`, `L2b`, `L3`).
- **`MS005`**: Bans `print(...)` and `sys.stdout.write(...)` in `apps/mcp-server/src`, `packages/manusift-runtime/src`, and `packages/manusift-sandbox/src`.
- **`MS009`**: Bans redefining `existing_file_path`, `existing_dir_path`, `_reg_gamma_q`, `_reg_inc_beta`, or `resolve_a1_to_table_coord` outside `packages/manusift-primitives/src/`.
- **CI Fresh-Subprocess Check:** Spawns clean Python interpreters for all 5 packages (`L0`, `L1`, `L2a`, `L2b`, `L3`) on both `ubuntu-latest` and `windows-latest` to assert zero forbidden heavy/sibling/unsafe modules in `sys.modules` and enforce cold-boot/RSS ceilings.
