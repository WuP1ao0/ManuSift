# ManuSift v0.4 — Automated Guardrails, Postmortems & CI Enforcement

> **Principle:** Every production crash, cross-platform drift, or architectural regression in ManuSift's history is converted into a permanent, zero-exception automated AST rule in `scripts/lint/check_architecture.py` and gated on both `ubuntu-latest` and `windows-latest` in CI. Tribal knowledge does not scale across human and AI contributors; compiler-grade static checks do.

---

## 1. Master Summary of the 10 Architecture Rules (`MS001`–`MS010`)

| Rule ID | Name | Primary Enforcement Scope | Historical Postmortem / Empirical Origin | Escape Hatch? |
| :---: | :--- | :--- | :--- | :--- |
| **`MS001`** | Path Safety | All `packages/` & `apps/` except `manusift_primitives/path_utils.py` | Commit `36b2daa`: `Path("")` -> `Path(".")` -> `PermissionError: [Errno 13] Permission denied: '.'` on `ExtractedImage(image_path=None)` | `# manusift: allow-exists: <reason>` (only for verified safe non-empty paths) |
| **`MS002`** | Zero Heavy Imports & Stdlib Purity | L0 `manusift-primitives`, L1 `manusift_core/__init__.py`, L2a `manusift-runtime` control plane, L2b `manusift-sandbox`, L3 `apps/mcp-server` | `engine.py:28` eager `runtime_cache` -> `cv2`/`numpy` import tax; `<250ms` MCP boot & `<45MB` RSS requirement | None (only `worker_entry.py` in L2a may import `manusift_core`) |
| **`MS003`** | Strict Acyclic Layer DAG | All `packages/*/src` and `apps/*/src` | Prevents circular coupling and protocol/compute entanglement across all 5 workspace members (`L0`/`L1`/`L2a`/`L2b`/`L3`) | None |
| **`MS004`** | Unsafe Deserialization Ban | All `packages/` & `apps/` | Legacy `parsed_doc.pkl` arbitrary-code-execution risk on untrusted manuscripts + brittle schema coupling | None (hard security ban) |
| **`MS005`** | MCP `stdio` Framing Safety | `apps/mcp-server/src`, `packages/manusift-runtime/src`, `packages/manusift-sandbox/src` | Stray C/Python stdout bytes corrupt JSON-RPC framing over `stdio` | `# manusift: allow-stdout` ONLY on runtime CLI entrypoints (`cli.py`, `__main__.py`); **NEVER** in `apps/mcp-server/src` or `packages/manusift-sandbox/src` |
| **`MS006`** | Zero Hidden LLM Ban | All `packages/` & `apps/` | JetBrains *The Complexity Trap* (`arXiv:2508.21433`: `+13%–15%` trajectory elongation & `+7.2%` non-cacheable overhead) + legacy `apps/backend` internal LLM loop | None (hard architectural ban) |
| **`MS007`** | Deterministic Filesystem Traversal | All `packages/*/src` and `apps/*/src` | Commit `3cd78cc` (`image_dup` nondeterministic `set` iteration) & commit `e16c108` (unordered completion drift) | None (wrap directly in `sorted(...)`) |
| **`MS008`** | Cross-Platform UTF-8 & PyMuPDF Hygiene | All `packages/*/src` and `apps/*/src` | Commit `69cba7e` (Windows vs. Ubuntu CI path/encoding drift) & `figure_table_ocr.py:30` / `figure_stat_text.py:65` `find_spec("fitz")` mismatch | None |
| **`MS009`** | Single-Source Anti-Duplication | All `packages/` & `apps/` outside `packages/manusift-primitives/src/` | Duplicate `path_utils.py` (core vs. backend) & duplicate `_reg_gamma_q`/`_reg_inc_beta` math (`stats_algo.py` vs. `agent_primitives.py`) | None (re-export shims only; never redefine) |
| **`MS010`** | Module Hygiene & Anti-God-File Gate | All non-empty `src/*.py` modules | Historical god-files: `xlsx_formula_forensics.py` (2,269 LOC), `stat_consistency.py` (2,050 LOC), `agent_primitives.py` (1,625 LOC) | Configurable via `--max-lines` during incremental migration (default `1500`) |

---

## 2. Detailed Rulebook & Historical Postmortem Traceability

### `MS001` — Path Safety Guardrail
- **Postmortem (`36b2daa`):** On Windows, passing an empty string or `None` coerced to `""` into `Path("")` silently evaluates to `Path(".")` (current working directory). Calling `.exists()` returned `True`, causing downstream readers to open `.` as an image/PDF and crash with `PermissionError: [Errno 13] Permission denied: '.'` whenever `ExtractedImage(image_path=None)` appeared in a manuscript. Commit `36b2daa` fixed 46 files and introduced defensive `path_utils.py` plus AST tests.
- **Automated AST Check:**
  - Bans `Path("")`, `Path(".")`, `Path("..")`, bare `Path()`, and Windows drive-relative literals (`Path("C:")`, `Path("C:.")`).
  - Bans direct `.exists()`, `os.path.exists()`, `os.path.isfile()`, and `os.path.isdir()` calls anywhere outside `packages/manusift-primitives/src/manusift_primitives/path_utils.py`.
- **Remediation:** Always call `existing_file_path(raw)` or `existing_dir_path(raw)` imported from `manusift_primitives.path_utils`. Use `# manusift: allow-exists: <reason>` ONLY when checking creation targets (e.g., atomic lock/output path checks on a known validated path).

### `MS002` — Zero Heavy Imports & Stdlib Purity
- **Postmortem (`engine.py:28` & Control-Plane Isolation):** In v0.3.2, `manusift_core/__init__.py` imported `engine.py`, which eagerly imported `runtime_cache.py` at line 28, pulling `cv2` and `numpy` on every lightweight import. For an MCP `stdio` server launched per harness session, eager heavy imports blow past the `<250ms` cold-boot and `<45MB` RSS budgets and expose the host session to native C-extension segfaults.
- **Forbidden Heavy Module Set:** `cv2`, `scipy`, `skimage`, `pymupdf`, `fitz`, `openpyxl`, `pdfplumber`, `pikepdf`, `torch`, `easyocr`, `numpy`, `PIL`, `imagehash`, `sympy`, `pint`, `lxml`, `fastapi`, `uvicorn`.
- **Automated AST Check:**
  1. `packages/manusift-primitives/src/` MUST import **Python 3.12 stdlib ONLY** (0 third-party imports, 0 workspace imports).
  2. `packages/manusift-runtime/src/` (all modules **except** `worker_entry.py`), `packages/manusift-sandbox/src/`, and `apps/mcp-server/src/` MUST have **ZERO** imports of `manusift_core` and **ZERO** imports from the Forbidden Heavy Module Set.
  3. `packages/manusift-core/src/manusift_core/__init__.py` MUST have **ZERO** top-level eager imports from the Forbidden Heavy Module Set (heavy libraries — including `sympy`, `pint`, and `lxml` — must be imported lazily inside executing worker functions/submodules).

### `MS003` — Strict Acyclic Layer DAG
- **Rationale:** Prevents upward dependency leaks, protocol-to-compute coupling, and circular workspace imports across the 5 workspace members and 4 layers defined in [`ADR-0002`](adr/0002-layered-package-dag-and-zero-heavy-control-plane.md).
- **Automated AST Check:** Enforces exact directed workspace import edges:
  - `manusift_primitives` -> `{}`
  - `manusift_core` -> `{manusift_primitives}` (and NEVER `mcp`, `fastapi`, `uvicorn`, `manusift_runtime`, `manusift_sandbox`, `manusift_mcp`)
  - `manusift_runtime` -> `{manusift_primitives}` (EXCEPT `worker_entry.py` -> `{manusift_primitives, manusift_core}`; NEVER `manusift_sandbox`, `manusift_mcp`)
  - `manusift_sandbox` -> `{manusift_primitives}` (and NEVER `manusift_core`, `manusift_runtime`, `manusift_mcp`, `mcp`, `fastapi`, `uvicorn`)
  - `manusift_mcp` (`apps/mcp-server`) -> `{manusift_primitives, manusift_runtime, manusift_sandbox}` (NEVER `manusift_core`)

### `MS004` — Unsafe Deserialization Ban
- **Postmortem (`parsed_doc.pkl`):** v0.3.2 persisted `ParsedDoc` to `cas/docs/{doc_hash}/parsed_doc.pkl` via Python `pickle`. Loading untrusted or tampered cache/bundle files executes arbitrary Python bytecode and breaks silently across Python/dataclass version upgrades ([`ADR-0003`](adr/0003-retire-pickle-ir-for-sqlite-fts-json-cas.md)).
- **Automated AST Check:**
  - Bans importing or calling `pickle`, `cPickle`, `_pickle`, `shelve`, and `marshal`.
  - Bans `yaml.load(...)` unless `Loader=yaml.SafeLoader` or `Loader=yaml.CSafeLoader` is explicitly passed; bans `yaml.unsafe_load(...)` and `yaml.full_load(...)`.
- **Remediation:** Persist Canonical IR in SQLite WAL + FTS5 + versioned JSON (and Parquet/Arrow in Phase 2); use `yaml.safe_load(...)` for YAML configs.

### `MS005` — MCP `stdio` Framing Safety
- **Postmortem (JSON-RPC Stream Corruption):** Over MCP `stdio` transport, any stray byte written to `stdout` (`print(...)`, `sys.stdout.write(...)`, C library debug banners) immediately corrupts JSON-RPC framing and terminates the client connection.
- **Automated AST Check:** Bans `print(...)` and `sys.stdout.write(...)` in `apps/mcp-server/src`, `packages/manusift-runtime/src`, and `packages/manusift-sandbox/src`.
- **Allowed Escape Hatch:** `# manusift: allow-stdout` is permitted **ONLY** on explicit runtime CLI entrypoint files (`cli.py`, `__main__.py`) and is **NEVER** permitted anywhere inside `apps/mcp-server/src` or `packages/manusift-sandbox/src`. Use `logging` configured to `sys.stderr` or loopback TCP event channels instead.

### `MS006` — Zero Hidden LLM Ban
- **Postmortem (JetBrains `arXiv:2508.21433` & Legacy `apps/backend` LLM Loop):** Empirical evaluation on SWE-agent/OpenHands proved that nesting a hidden LLM for observation summarization lengthens trajectories by **+13%–15%** (masking crisp failure signals) and adds **+7.2%** non-cacheable cost while invalidating the outer harness's prompt KV cache. Legacy v0.3.2 `apps/backend` embedded an internal OpenAI chat loop (`_run_llm_stream`) and VLM judge (`vlm_verifier.py`), which is architecturally incompatible with v0.4 ([`ADR-0004`](adr/0004-zero-hidden-llm-and-fail-closed-escalation.md)).
- **Automated AST Check:** Bans importing `openai`, `anthropic`, `litellm`, `langchain`, `google.genai`, and `ollama` anywhere across `packages/` and `apps/`.
- **Remediation:** Keep all reasoning, summarization, and code-patching decisions in the external Agent Harness; emit deterministic `escalations[]` with `never_guessed: true` when judgment is required.

### `MS007` — Deterministic Filesystem Traversal
- **Postmortem (`3cd78cc` & `e16c108`):** Commit `3cd78cc` fixed nondeterministic iteration order in `image_dup` caused by iterating unsorted sets/paths; commit `e16c108` surfaced unordered parallel completion drift in CI. Filesystem entry order varies across NTFS, ext4, APFS, and container overlayfs, silently breaking deterministic CAS hashing and regression diffs.
- **Automated AST Check:** Flags bare `os.listdir(...)`, `.iterdir()`, `.glob(...)`, and `.rglob(...)` calls unless directly wrapped in `sorted(...)`.
- **Remediation:** Always write `sorted(root.iterdir())`, `sorted(root.glob("*.csv"))`, or `sorted(os.listdir(dirpath))`.

### `MS008` — Cross-Platform UTF-8 & PyMuPDF Hygiene
- **Postmortem (`69cba7e`, `figure_table_ocr.py:30`, `figure_stat_text.py:65`):**
  - Commit `69cba7e` resolved Windows (`cp1252`/locale default) vs. Ubuntu (`utf-8`) CI drift where unparameterized file reads/writes crashed on scientific Unicode symbols (`±`, `χ²`, `μ`, Greek letters, en-dashes).
  - `figure_table_ocr.py:30` and `figure_stat_text.py:65` probed `importlib.util.find_spec("fitz")` instead of `"pymupdf"`, creating silent no-op drift against modern PyMuPDF packaging.
- **Automated AST Check:**
  - Requires explicit `encoding=` keyword argument on `.read_text(...)`, `.write_text(...)`, and text-mode `open(...)` calls (binary modes `"rb"`, `"wb"`, `"ab"` are exempt).
  - Bans `import fitz`, `from fitz import ...`, and `find_spec("fitz")`; mandates `pymupdf`.

### `MS009` — Single-Source Anti-Duplication
- **Postmortem (Core vs. Backend Drift):** In v0.3.2, `path_utils.py` was duplicated between `packages/manusift-core` and `apps/backend` (kept aligned only by manual parity tests), and regularized incomplete gamma/beta functions (`_reg_gamma_q`, `_reg_inc_beta`) were duplicated between `stats_algo.py` and `agent_primitives.py`.
- **Automated AST Check:** Bans defining (`def`) any of the canonical primitive symbols — `existing_file_path`, `existing_dir_path`, `_reg_gamma_q`, `_reg_inc_beta`, or `resolve_a1_to_table_coord` — anywhere outside `packages/manusift-primitives/src/`.
- **Remediation:** Define once in `packages/manusift-primitives/src/manusift_primitives/` and import (or re-export via thin compatibility shim) everywhere else.

### `MS010` — Module Hygiene & Anti-God-File Gate
- **Postmortem (Monolithic Maintenance Drag):** v0.3.2 accumulated three oversized modules — `xlsx_formula_forensics.py` (**2,269 LOC**), `stat_consistency.py` (**2,050 LOC**), and `agent_primitives.py` (**1,625 LOC**) — that bundled unrelated parsing, evaluation, and forensic heuristics, slowing AI/human navigation and complicating package extraction.
- **Automated AST Check:**
  - Requires `from __future__ import annotations` at the top of every non-empty `src/*.py` file (consistent Python 3.12 postponed typing & zero runtime import cycles).
  - Enforces a hard module line cap of **`1500` lines** (configurable via `--max-lines` for controlled migration baselines; new modules MUST stay well under `1500` LOC, targeting `<=600` LOC).

---

## 3. Complete CI Pipeline & Local Gate Suite

All pull requests and pushes to `feat/repro-mcp-v0.4` / `main` run `.github/workflows/ci.yml` across a **dual-OS matrix**:
- **`ubuntu-latest`** (Python 3.12)
- **`windows-latest`** (Python 3.12)

### Required CI Jobs & Exact Commands

| Gate | Command | What It Enforces |
| :--- | :--- | :--- |
| **1. Ruff Static Lint & Format** | `uv run --no-sync ruff check .` & `uv run --no-sync ruff format --check .` | Python 3.12 syntax, import sorting, dead code, 100-char line length, Markdown code-block formatting. |
| **2. Architecture AST Linter (`MS001`–`MS010`)** | `uv run --no-sync python scripts/lint/check_architecture.py` | All 10 architectural invariants across every `packages/` and `apps/` source file. |
| **3. Docs, ADR & Lockfile Sync** | `uv run --no-sync python scripts/lint/check_docs_sync.py` & `uv lock --check` | Verifies workspace members (`pyproject.toml`), layer documentation (`docs/ARCHITECTURE.md`), ADR index (`docs/adr/README.md`), and `uv.lock` remain synchronized. |
| **4. Fresh-Subprocess Layer Isolation (L0, L1, L2a, L2b, L3)** | Fresh Python subprocess importing `manusift_primitives`, `manusift_core` + `manusift_core.api`, `manusift_runtime`, `manusift_sandbox`, and `manusift_mcp` | Asserts L0 stdlib-only purity, L1 zero eager heavy/framework imports (incl. `sympy`, `pint`, `lxml`), L2a/L2b/L3 zero `manusift_core`/heavy/`pickle` imports & L2a/L2b sibling isolation, `<250ms` local cold-boot target (`<1000ms` CI ceiling), and `<45MB` RSS. |
| **5. Automated Test Suite** | `uv run --no-sync pytest -v` | Unit, AST guardrail, path-safety, worker-IPC fault-injection, live MCP `stdio` JSON-RPC framing smoke, and E2E workflow tests — 100% offline using synthetic fixtures (zero network calls, zero dependency on gitignored PDFs). |

---

## 4. Escape-Hatch & Baseline Governance

1. **Zero Escape Hatches for Hard Security/Architecture Bans:** `MS002` (heavy imports), `MS003` (layer DAG), `MS004` (unsafe deserialization), `MS006` (hidden LLMs), `MS007` (sorted traversal), `MS008` (UTF-8 / `pymupdf`), and `MS009` (single-source primitives) allow **no inline suppression comments**.
2. **Scoped Escape Hatches:**
   - `MS001`: `# manusift: allow-exists: <explicit justification>` only when checking known validated output/lock paths where `existing_file_path` semantics do not apply.
   - `MS005`: `# manusift: allow-stdout` ONLY in runtime CLI entrypoint modules (`cli.py` / `__main__.py`), **never** inside `apps/mcp-server/src` or `packages/manusift-sandbox/src`.
3. **Zero Active Legacy Waivers (v0.4.0):** Legacy `apps/backend` and the monolithic v0.3.2 god-files (`xlsx_formula_forensics.py`, `stat_consistency.py`, `agent_primitives.py`) were directly retired in v0.4.0. Any temporary waiver required by a future migration MUST be explicitly enumerated in `scripts/lint/check_architecture.py` (never hidden via wildcard disables) and burned down as tracked in [`docs/PROGRESS.md`](PROGRESS.md).
