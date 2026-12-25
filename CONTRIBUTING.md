# Contributing to ManuSift v0.4

Thank you for contributing to **ManuSift v0.4 — Deterministic Paper-Reproduction MCP Server**. ManuSift is an enterprise-grade, deterministic scientific reproducibility runtime designed to integrate cleanly with external AI Agent Harnesses (Claude Code, Codex CLI, Cursor, OpenHands, Antigravity) over the Model Context Protocol (MCP).

Because ManuSift acts as a **zero-decision, fail-closed compiler/verifier layer**, architectural discipline and cross-platform determinism are enforced automatically in CI. Please read this guide alongside [`AGENTS.md`](AGENTS.md) and [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) before opening a pull request.

---

## 1. Prerequisites

| Tool | Required Version | Purpose |
| :--- | :--- | :--- |
| **Python** | `3.12+` (manifests allow `>=3.11`; CI & Ruff target `py312`) | Workspace runtime & type annotations (`from __future__ import annotations`) |
| **`uv`** | Latest stable (`>=0.5`) | Unified multi-package workspace lockfile, sync, and command execution |
| **Git** | `2.40+` | Branching, worktrees, and conventional commit history |
| **Optional (Phase 2 Sandbox)** | Linux Rootless Podman/gVisor, Windows WSL2 + Podman/Docker, or macOS Lima | Required only when running Phase 2 `--network=none` container execution tests |

---

## 2. Local Workspace Setup

Clone the repository and sync all Python workspace members (`packages/*` and `apps/*`) with development extras:

```powershell
# Windows PowerShell / Linux / macOS
git clone https://github.com/WuP1ao0/ManuSift.git
cd ManuSift
git checkout feat/repro-mcp-v0.4

uv sync --all-packages --extra dev
```

Pass `--all-packages` so `uv` resolves extras declared inside member manifests (`packages/manusift-primitives`, `packages/manusift-core`, `packages/manusift-runtime`, and `apps/mcp-server`) rather than only the root workspace `pyproject.toml`.

Verify your environment immediately:

```powershell
uv lock --check
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync python scripts/lint/check_architecture.py
uv run --no-sync python scripts/lint/check_docs_sync.py
uv run --no-sync pytest -v
```

---

## 3. Architecture & Scope Rules

Before writing code, verify your change conforms to three core invariants:

1. **Strict 4-Layer Acyclic Package DAG** ([`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`ADR-0002`](docs/adr/0002-layered-package-dag-and-zero-heavy-control-plane.md)):
   - **Layer 0 (`packages/manusift-primitives`)**: Pure Python 3.12 stdlib ONLY. Zero third-party dependencies, zero workspace dependencies.
   - **Layer 1 (`packages/manusift-core`)**: Heavy deterministic ingest, extraction, repo auditing, and verification. Depends only on `manusift_primitives` + scientific/PDF/CV libraries. Never imports `mcp`, `fastapi`, `uvicorn`, `manusift_runtime`, or `manusift_mcp`. No eager heavy imports in `manusift_core/__init__.py`.
   - **Layer 2 (`packages/manusift-runtime`)**: Control-plane worker supervisor & persistent WAL SQLite + FTS5 + JSON CAS IR. Control plane has **ZERO heavy imports**; ONLY `worker_entry.py` (inside isolated worker subprocesses) may import `manusift_core`.
   - **Layer 3 (`apps/mcp-server`)**: Thin MCP shell (`stdio` + Streamable HTTP), `<250ms` cold boot, `<45MB` RSS, ZERO heavy imports, ZERO `manusift_core` imports. Hard ceiling of **15 tools** (12 MVP v1 + 3 Phase 2/3).
2. **7-Gate Zero-Decision Filter & Zero Hidden LLMs** ([`docs/AGENT_GUIDELINES.md`](docs/AGENT_GUIDELINES.md), [`ADR-0004`](docs/adr/0004-zero-hidden-llm-and-fail-closed-escalation.md)):
   - Never introduce `openai`, `anthropic`, `litellm`, `langchain`, `google.genai`, or `ollama` (`MS006`).
   - On ambiguity, never silently guess — emit a typed Fail-Closed Escalation response with `never_guessed: true`.
3. **10 Automated Architecture Rules (`MS001`–`MS010`)** ([`docs/GUARDRAILS_AND_CI.md`](docs/GUARDRAILS_AND_CI.md)):
   - All `src/*.py` modules must obey path safety (`MS001`), zero heavy control-plane imports (`MS002`), DAG purity (`MS003`), no `pickle`/unsafe YAML (`MS004`), `stdio` purity (`MS005`), no hidden LLMs (`MS006`), `sorted(...)` directory traversal (`MS007`), explicit UTF-8 `encoding=` & `pymupdf` instead of `fitz` (`MS008`), single-source primitive definitions (`MS009`), and `from __future__ import annotations` + `<=1500` LOC module cap (`MS010`).

---

## 4. Branching & Conventional Commits

### Branch Naming
Create focused feature branches off `feat/repro-mcp-v0.4` (or `main` once v0.4 merges):
- `feat/<scope>-<short-topic>` (e.g., `feat/primitives-extract-stats-math`)
- `fix/<scope>-<short-topic>` (e.g., `fix/runtime-win32-job-reap`)
- `refactor/<scope>-<short-topic>`
- `docs/<scope>-<short-topic>`
- `ci/<scope>-<short-topic>`

### Conventional Commit Format
Follow [Conventional Commits 1.0.0](https://www.conventionalcommits.org/):

```text
<type>(<scope>): <imperative lowercase summary>

[optional body explaining WHY, postmortem link, or invariants preserved]
```

Allowed types: `feat`, `fix`, `refactor`, `perf`, `test`, `docs`, `ci`, `chore`, `build`.
Recommended scopes: `primitives`, `core`, `runtime`, `mcp`, `integrity`, `sandbox`, `lint`, `ci`, `docs`, `adr`.

Examples:
- `feat(primitives): extract pure-stdlib stats_math and coverage state machine`
- `fix(runtime): enforce sorted CAS manifest hashing across Windows and Linux`
- `docs(adr): add ADR-0005 for remote Slurm+Apptainer execution runner`

---

## 5. Architectural Decision Record (ADR) Policy

You **MUST** add a new numbered ADR under [`docs/adr/`](docs/adr/README.md) (and register it in `docs/adr/README.md`) whenever a PR introduces any of the following:
- A new workspace package under `packages/` or application under `apps/`.
- A new MCP tool (must respect the **15-tool hard ceiling** and pass all 7 Zero-Decision Gates).
- A breaking change to the Canonical IR schema (`ir_schema_version`), SQLite storage layout, or Escalation Contract envelope.
- A new architecture lint rule (`MS011+`) or a permanent modification/exception to `MS001`–`MS010`.
- A new execution sandbox backend or network egress security boundary.

Use the standard ADR template defined in [`docs/adr/README.md`](docs/adr/README.md) (Status, Date, Context, Decision, Alternatives Considered, Consequences, Verification/Enforcement).

---

## 6. Pre-PR Verification Checklist

Every pull request must satisfy **all** items below before requesting review:

- [ ] **Ruff clean:** `uv run --no-sync ruff check .` exits `0`.
- [ ] **Formatting clean:** `uv run --no-sync ruff format --check .` exits `0` (line length `100`, target `py312`).
- [ ] **Architecture linter (`MS001`–`MS010`) clean:** `uv run --no-sync python scripts/lint/check_architecture.py` exits `0`.
- [ ] **Docs-sync check clean:** `uv run --no-sync python scripts/lint/check_docs_sync.py` exits `0`.
- [ ] **Control-plane isolation verified in fresh subprocess:** importing `manusift_primitives`, `manusift_runtime` (control plane), or `manusift_mcp` loads zero forbidden heavy modules (`cv2`, `scipy`, `skimage`, `pymupdf`, `fitz`, `openpyxl`, `pdfplumber`, `pikepdf`, `torch`, `easyocr`, `numpy`, `PIL`, `imagehash`).
- [ ] **Tests pass locally with no network dependency by default:** `uv run --no-sync pytest -v` exits `0`.
- [ ] **No unguarded regressions:** Bug fixes include a deterministic regression test (synthetic fixture, no external network calls or gitignored private PDFs required).
- [ ] **`docs/PROGRESS.md` updated:** Milestone status and Verification Log reflect the delivered work.
- [ ] **ADR added (if architectural):** Indexed in `docs/adr/README.md`.

---

## 7. CI Matrix Expectations

GitHub Actions (`.github/workflows/ci.yml`) runs every PR on a **cross-platform matrix**:
- **`ubuntu-latest`** (Python 3.12)
- **`windows-latest`** (Python 3.12)

Both platforms execute:
1. Static lint & formatting (`ruff check`, `ruff format --check`).
2. AST architecture enforcement (`scripts/lint/check_architecture.py` covering `MS001`–`MS010`).
3. Documentation & workspace manifest sync (`scripts/lint/check_docs_sync.py`).
4. Fresh-subprocess zero-heavy-import & cold-boot checks.
5. Full unit and integration `pytest` suite across all active workspace packages.

Because Windows uses `cp1252`/locale defaults and `\` separators while Linux uses UTF-8 and `/`, always pass explicit `encoding="utf-8"` (`MS008`), use `pathlib.Path` guarded by `manusift_primitives.path_utils` (`MS001`), and wrap filesystem enumeration in `sorted(...)` (`MS007`).

---

## 8. Security & Responsible Disclosure

ManuSift ingests **untrusted academic manuscripts, spreadsheets, archives, and third-party research code**. Security vulnerabilities — including path traversal / zip-slip, unsafe deserialization (`MS004`), indirect prompt-injection bypasses in `pdf_hidden_prompt_injection`, sandbox escape, or network egress leaks during `--network=none` execution — are treated as top-severity defects.

- **Do NOT open public GitHub issues for unpatched security vulnerabilities.**
- Report security findings privately to the repository maintainers via GitHub Security Advisories (`Security -> Advisories -> Report a vulnerability`) with:
  1. Affected package/layer (`primitives`, `core`, `runtime`, `mcp-server`, or `sandbox`),
  2. Minimal deterministic reproduction payload or test case,
  3. Observed vs. expected fail-closed behavior.
- All fixes for security defects must land with an automated regression test and, where applicable, a new AST guardrail rule in `scripts/lint/check_architecture.py`.
