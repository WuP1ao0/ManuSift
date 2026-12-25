# ManuSift v0.4 — AI Agent Engineering Handbook

> **Mission:** Build **ManuSift v0.4**, a **Deterministic Paper-Reproduction MCP Server** that offloads 100% mechanical, zero-decision paper-reproduction plumbing (source-first ingest, structured claim/table extraction, static repo/notebook auditing, isolated execution telemetry, statistical/tolerance verification, and failure classification) from external Agent Harnesses (Claude Code, Codex CLI, Cursor, OpenHands, Antigravity) while keeping all scientific judgment in the outer LLM.

---

## 1. Mandatory Pre-Flight Reading Order

Before editing any file or running any plan, read these three documents in exact order:

1. **`AGENTS.md`** *(this file)* — non-negotiable architectural invariants, layer rules, and verification commands.
2. **[`docs/PROGRESS.md`](docs/PROGRESS.md)** — active branch status (`feat/repro-mcp-v0.4`), completed vs. in-progress vs. queued deliverables, and recent verification logs.
3. **[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)** — strict 4-layer acyclic package DAG, workspace migration map, and Canonical IR boundaries.

For specific workstreams, consult:
- Code placement, Bad-vs-Good patterns, and tool/verifier SOPs: [`docs/AGENT_GUIDELINES.md`](docs/AGENT_GUIDELINES.md)
- MCP wire schemas, 15/15 active composable tools (15-tool ceiling), 7 `manusift://` Resource Templates, `manusift-mcp replay --offline` CLI, Escalation Contract, 14 failure classes: [`docs/MCP_CONTRACT.md`](docs/MCP_CONTRACT.md)
- CI gates, historical postmortems, and `MS001`–`MS010` AST rules: [`docs/GUARDRAILS_AND_CI.md`](docs/GUARDRAILS_AND_CI.md)
- Multi-phase milestones (L0–L5, ROI M01–M15, anti-scope): [`docs/ROADMAP.md`](docs/ROADMAP.md)
- Architectural Decision Records: [`docs/adr/README.md`](docs/adr/README.md)

---

## 2. Strict 4-Layer Acyclic Package DAG (5 Workspace Members)

| Layer | Package / App | Allowed Workspace Imports | Runtime Dependency Policy | Role |
| :---: | :--- | :--- | :--- | :--- |
| **L0** | `packages/manusift-primitives` (`manusift_primitives`) | *None* (`{}`) | **Pure Python 3.12 stdlib ONLY** (0 third-party deps) | Single-source `path_utils`, `table_coords`, `stats_math`, `cas`, `coverage`, `escalation`, `schemas`. |
| **L1** | `packages/manusift-core` (`manusift_core`) | `manusift_primitives` | Scientific / PDF / CV / symbolic libs allowed (incl. lazy `sympy`, `pint`, `lxml`); **NEVER** `mcp`, `fastapi`, `uvicorn`, `manusift_runtime`, `manusift_sandbox`, `manusift_mcp`. `__init__.py` MUST NOT eagerly import heavy libs. | Heavy deterministic ingest (PDF, arXiv `.tar.gz`/`.tex` LaTeX, PMC JATS XML, bounded `sci_data`), extraction, static repo/notebook auditing, verifiers (`table_numeric_diff`, `stat_recompute`, `xlsx_eval`, `pdf_security`, `equation_symbolic_dim`, `formal_proof_check`, `curve_visual_diff`, `wetlab_protocol_lint`), domain packs (`packs/bio/`). Optional external domain plugins extend via `entry_points("manusift_core.detectors")` (legacy 36 forensic-only detectors were directly retired in v0.4.0). |
| **L2a** | `packages/manusift-runtime` (`manusift_runtime`) | `manusift_primitives` *(ONLY `worker_entry.py` may import `manusift_core`)* | Control plane = stdlib + `pydantic` ONLY (**ZERO heavy imports**, **ZERO `manusift_sandbox`**). | Isolated worker pool with stdout-immune loopback TCP IPC (`127.0.0.1:0`), SQLite WAL + FTS5 + JSON CAS IR (no `pickle`), `ProvenanceGraph` SQLite lineage engine, CAS log compactor (`<=4KB`), 14-class failure classifier & circuit breaker, Win32 Job Object / POSIX PGID cleanup, and non-MCP `cli.py` JSON emitter. |
| **L2b** | `packages/manusift-sandbox` (`manusift_sandbox`) | `manusift_primitives` | stdlib + `pydantic` + `httpx` ONLY (**ZERO heavy imports**, **ZERO `manusift_core`/`manusift_runtime`/`mcp`**). | 18-registry polite-pool resolver & FAIR Signposting, SSRF/zip-bomb/pure-bytes-picklescan CAS fetcher, 7-ecosystem date-anchored time-travel env planner/builder (OCI/Apptainer/SBOM), cross-OS `--network=none` sandbox runner (Podman+gVisor/WSL2/Lima/Apptainer; native Windows forbidden) + auto-smoke budget extrapolator, remote Slurm+Apptainer/SSH GPU offload runners with fail-closed `E_POLICY_BUDGET_EXCEEDED` gate (`hpc.py`), path-jailed RO-Crate 1.1 / IEEE 2791 BCO exporter, and air-gapped cryptographic offline replay verifier (`replay.py`). |
| **L3** | `apps/mcp-server` (`manusift_mcp`) | `manusift_primitives`, `manusift_runtime`, `manusift_sandbox` | `mcp`, `pydantic`, `httpx` + stdlib (**ZERO heavy imports**, **ZERO `manusift_core`**). | Thin MCP protocol shell (`stdio` default + Streamable HTTP), `<250ms` cold boot, `<45MB` RSS, **15/15 active tools** (exact 15-tool hard ceiling), **7 active `manusift://` Resource Templates**, and `manusift-mcp replay --offline` air-gapped replay CLI subcommand. |

> **v0.4.0 workspace note:** Legacy `apps/backend`, `apps/desktop`, OpenAPI `contracts/`, `benchmarks/`, and the 36 forensic-only v0.3.2 detectors were directly retired and deleted in v0.4.0. All active code lives strictly within the 5 workspace members across the 4 layers (`L0`, `L1`, `L2a`, `L2b`, `L3`) above.

---

## 3. The 10 Hard Architectural Laws (`MS001`–`MS010`)

Every PR and local commit is gated by `scripts/lint/check_architecture.py`:

| Rule | Invariant | Historical Postmortem / Rationale |
| :---: | :--- | :--- |
| **MS001** | **Path Safety:** Ban `Path("")`/`Path(".")`/`Path("..")`/`Path()`/drive-relative paths and `.exists()`/`os.path.exists`/`isfile`/`isdir` outside `packages/manusift-primitives/src/manusift_primitives/path_utils.py` (escape hatch: `# manusift: allow-exists: <reason>`). | `36b2daa` — `Path("")` -> `Path(".")` -> `PermissionError` crash on `ExtractedImage(image_path=None)`. |
| **MS002** | **Zero Heavy Imports & Stdlib Purity:** L0 = pure stdlib; L2a control plane (except `worker_entry.py`), L2b (`manusift_sandbox`), & L3 (`manusift_mcp`) = zero `manusift_core` and zero heavy libs (`cv2`, `scipy`, `skimage`, `pymupdf`, `fitz`, `openpyxl`, `pdfplumber`, `pikepdf`, `torch`, `easyocr`, `numpy`, `PIL`, `imagehash`, `sympy`, `pint`, `lxml`, `fastapi`, `uvicorn`); `manusift_core/__init__.py` = zero eager heavy imports. | `engine.py:28` eager `runtime_cache` -> `cv2`/`numpy` import tax; keeps MCP `<250ms` boot & `<45MB` RSS. |
| **MS003** | **Strict Acyclic Layer DAG:** `L0 -> {}`, `L1 -> {L0}`, `L2a -> {L0}` (`worker_entry.py -> {L0, L1}`), `L2b -> {L0}` (transport-agnostic; zero `mcp`/`fastapi`/`uvicorn`), `L3 -> {L0, L2a, L2b}`. No upward or sideways violations. | Prevents circular coupling and protocol/compute entanglement. |
| **MS004** | **Unsafe Deserialization Ban:** Ban `pickle`, `cPickle`, `_pickle`, `shelve`, `marshal`, and unsafe `yaml.load` (must use `SafeLoader`/`CSafeLoader`; ban `unsafe_load`/`full_load`). | Retires legacy `parsed_doc.pkl` arbitrary-code-execution risk on untrusted papers. |
| **MS005** | **MCP `stdio` Framing Safety:** Ban `print(...)` and `sys.stdout.write(...)` in `apps/mcp-server/src`, `packages/manusift-runtime/src`, and `packages/manusift-sandbox/src` (`# manusift: allow-stdout` permitted ONLY on runtime CLI entrypoints `cli.py`/`__main__.py`, NEVER in `apps/mcp-server/src` or `packages/manusift-sandbox/src`). | Stray stdout bytes corrupt MCP JSON-RPC framing over `stdio`. |
| **MS006** | **Zero Hidden LLM Ban:** Ban `openai`, `anthropic`, `litellm`, `langchain`, `google.genai`, `ollama` across all `packages/` and `apps/`. | JetBrains `arXiv:2508.21433` (+13%–15% trajectory elongation & +7.2% non-cacheable cost) + legacy `apps/backend` LLM loop removal. |
| **MS007** | **Deterministic Filesystem Traversal:** Flag bare `os.listdir(...)`, `.iterdir()`, `.glob(...)`, `.rglob(...)` unless directly wrapped in `sorted(...)`. | `3cd78cc` (`image_dup` nondeterministic `set` iteration) & `e16c108` (unordered completion drift). |
| **MS008** | **Cross-Platform UTF-8 & PyMuPDF Hygiene:** Require explicit `encoding=` on `.read_text()`, `.write_text()`, and text-mode `open()`; ban `import fitz` / `find_spec("fitz")` (use `pymupdf`). | `69cba7e` (Windows/Ubuntu CI encoding drift) & `figure_table_ocr.py:30` / `figure_stat_text.py:65` `find_spec("fitz")` bug. |
| **MS009** | **Single-Source Anti-Duplication:** Ban defining `existing_file_path`, `existing_dir_path`, `_reg_gamma_q`, `_reg_inc_beta`, or `resolve_a1_to_table_coord` outside `packages/manusift-primitives/src/`. | Eliminates historical core-vs-backend `path_utils.py` & `stats_algo.py`-vs-`agent_primitives.py` math duplication. |
| **MS010** | **Module Hygiene & Anti-God-File Gate:** Require `from __future__ import annotations` in all non-empty `src/*.py` files; cap module length at `1500` lines (`--max-lines`). | Prevents god-files (`xlsx_formula_forensics.py` 2,269 LOC, `stat_consistency.py` 2,050 LOC, `agent_primitives.py` 1,625 LOC). |

---

## 4. The 7-Gate Zero-Decision Filter (Compiler Principle)

Treat ManuSift MCP like `rustc` + `cargo` + `pytest` + `jq` + `statcheck` — **never like a junior researcher**. Every MCP tool or feature MUST pass all 7 gates:

1. **G1 Functional Determinism:** Identical `(artifact_hash, params, host_state)` yields identical output (fixed-weight local perceptual models allowed only with confidence + bbox).
2. **G2 Objective Verifiability:** Correctness is checkable via formal rules, AST, exit code, SHA-256, or arithmetic/statistical identity.
3. **G3 Zero Generative LLM Calls:** Never embed hidden summarization, planning, or code-fixing LLM calls (`MS006`).
4. **G4 Fail-Closed Escalation (`never_guessed=True`):** On ambiguity (units, branches, hyperparam conflicts, paths, ABI, borderline drift), STOP and emit a typed `escalations[]` payload with `candidates[]`, `evidence[]`, and `next_override_param`.
5. **G5 Exact Provenance Anchoring:** Every number, path, dependency, or error binds to exact `SourceAnchor` coordinates (`file:line`, `page:bbox`, `table:row:col`, `A1`, `sha256`).
6. **G6 Strict Token Compression:** Dual-channel output (`content <= 400 tokens`, `structuredContent <= 4 KB`); spill all bulk data (PDFs, tables >50 rows, logs, PNGs) to CAS `manusift://` `ResourceLink`s.
7. **G7 Idempotency & CAS Caching:** Pure reads are idempotent; heavy transforms memoize by input SHA-256 with `parse_calls = 0`.

---

## 5. Exact Local Verification Commands

Run the full quality gate before marking any task complete:

```powershell
# 1. Style, format & static lint (Ruff)
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .

# 2. 10-rule Architecture & Boundary AST Linter (MS001-MS010)
uv run --no-sync python scripts/lint/check_architecture.py

# 3. Documentation & Workspace Sync Guardrail
uv run --no-sync python scripts/lint/check_docs_sync.py

# 4. Lockfile & Fresh-Subprocess Zero-Heavy-Import Isolation Check (L0, L1, L2a, L2b, L3)
uv lock --check
uv run --no-sync python -c "import sys, manusift_primitives; bad={'cv2','scipy','skimage','pymupdf','fitz','openpyxl','pdfplumber','pikepdf','torch','easyocr','numpy','PIL','imagehash','sympy','pint','lxml'}; assert not (bad & set(sys.modules)), bad & set(sys.modules); print('L0 isolation OK')"
uv run --no-sync python -c "import sys, manusift_sandbox; bad={'manusift_core','manusift_runtime','manusift_mcp','mcp','cv2','scipy','skimage','pymupdf','fitz','openpyxl','pdfplumber','pikepdf','torch','easyocr','numpy','PIL','imagehash','sympy','pint','lxml','pickle','_pickle'}; assert not (bad & set(sys.modules)), bad & set(sys.modules); print('L2b isolation OK')"

# 5. Full Test Suite (Windows + Linux cross-platform parity)
uv run --no-sync pytest -v
```

---

## 6. Mandatory `docs/PROGRESS.md` Update Protocol

Every agent completing a milestone, package extraction, tool implementation, or CI guardrail change **MUST** update [`docs/PROGRESS.md`](docs/PROGRESS.md) in the same commit or PR:
1. Update the relevant task row status (`QUEUED` -> `IN_PROGRESS` -> `DONE`) with commit SHA or PR link.
2. Append one factual row to the **Verification Log** recording exact commands executed, test counts, and pass/fail results.
3. Never claim `DONE` without observed passing command output; never leave broken guardrails or unrecorded partial migrations.
