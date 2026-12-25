# ManuSift v0.4 — AI Agent Operational Guidelines & SOP

> **Audience:** Autonomous coding agents (Claude Code, Codex CLI, Cursor, OpenHands, Antigravity) and human engineers implementing or reviewing changes in `D:\ManuSift`.  
> **Companion Docs:** [`AGENTS.md`](../AGENTS.md) · [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) · [`docs/MCP_CONTRACT.md`](MCP_CONTRACT.md) · [`docs/GUARDRAILS_AND_CI.md`](GUARDRAILS_AND_CI.md)

---

## 1. Mandatory Pre-Flight Protocol

Before making any edit in `D:\ManuSift`:
1. Read [`AGENTS.md`](../AGENTS.md) -> [`docs/PROGRESS.md`](PROGRESS.md) -> [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) in that exact order.
2. Confirm branch and working tree cleanliness (`git status -sb`).
3. Verify which layer your change touches using the **Code Placement Decision Table** below. If a proposed feature blurs two layers, split it along the Layer 0–3 DAG before writing code.

---

## 2. Exact Code Placement Decision Table

| If You Are Implementing... | Target Layer & Package | Exact Module Area | Allowed Workspace Imports | Strictly Forbidden |
| :--- | :--- | :--- | :--- | :--- |
| Path guards (`existing_file_path`, `existing_dir_path`), stderr tail anchoring, A1 coordinate math, pure-stdlib stats (`_reg_gamma_q`, `_reg_inc_beta`, statcheck, GRIM/GRIMMER/DEBIT/OR-CI), SHA-256 CAS helpers, honest coverage/abstention state | **L0:** `packages/manusift-primitives` | `src/manusift_primitives/{path_utils,table_coords,stats_math,cas,coverage}.py` | **None (`{}`)** | **ANY** third-party library (`MS002`) or workspace package (`MS003`) |
| PDF/XLSX/CSV/LaTeX/JATS ingest, table/equation/figure/curve extraction, static `repo_audit` (AST imports, hardcoded paths, `.ipynb` state), deterministic verifiers (`table_numeric_diff`, `xlsx_eval`, `pdf_security`), domain packs (`packs/bio/`) | **L1:** `packages/manusift-core` | `src/manusift_core/{ingest,extract,audit,verify,packs}/` | `manusift_primitives` | `mcp`, `fastapi`, `uvicorn`, `manusift_runtime`, `manusift_mcp`, LLM SDKs (`MS006`), eager heavy imports in `__init__.py` (`MS002`) |
| Optional external domain/forensic plugins *(note: the 36 legacy forensic-only v0.3.2 detectors were directly retired in v0.4.0)* | **Optional External Plugin** | Registered via `entry_points("manusift_core.detectors")` | `manusift_primitives`, `manusift_core` | Never hard-wired into default `apps/mcp-server` or `manusift-core` mandatory deps |
| Worker pool supervision, loopback TCP IPC (`127.0.0.1:0`), SQLite WAL + FTS5 + JSON CAS persistence, CAS log compactor (`<=4KB`), 14-class failure classifier & circuit breaker, Win32 Job Object / cgroups cleanup | **L2:** `packages/manusift-runtime` | `src/manusift_runtime/` *(control plane)* | `manusift_primitives` *(+ `pydantic` + stdlib ONLY)* | Heavy libs (`MS002`), `manusift_core` (except inside `worker_entry.py`!), `print`/`sys.stdout.write` (`MS005`), `pickle` (`MS004`), LLM SDKs (`MS006`) |
| Isolated child worker entrypoint invoking heavy `manusift_core` functions | **L2 (Worker Bridge):** `packages/manusift-runtime` | `src/manusift_runtime/worker_entry.py` **ONLY** | `manusift_primitives`, `manusift_core` | Writing uncaptured chatter to `stdout`, `pickle`, LLM SDKs |
| MCP tool registration (12 MVP v1 / 15-tool ceiling), `manusift://` Resource Templates, `stdio` / Streamable HTTP transport, dual-channel formatting, Escalation envelope | **L3:** `apps/mcp-server` | `src/manusift_mcp/` | `manusift_primitives`, `manusift_runtime` | `manusift_core`, ALL heavy libs (`MS002`), `print`/`sys.stdout.write` (`MS005`), `fastapi`/`uvicorn` (unless optional HTTP mount isolated), LLM SDKs (`MS006`) |
| Publication-date time-travel env builders (`uv --exclude-newer`, P3M, `pixi`, `renv`, `elan`, Guix/Nix) & `--network=none` sandboxes (Podman+gVisor, WSL2, Lima, Slurm+Apptainer) | **Phase 2 Package:** `packages/manusift-sandbox` | `src/manusift_sandbox/` | `manusift_primitives`, `manusift_runtime` (interfaces) | Running untrusted paper code natively on Windows host, LLM SDKs |

---

## 3. The 7-Gate Zero-Decision Filter (Engineering Admission Gate)

Every proposed MCP tool, adapter, or runtime capability MUST pass **all 7 gates** before implementation. Failing any gate means the behavior belongs in the external Agent Harness, or must be split so only its deterministic core resides in ManuSift.

| Gate | Name | Concrete Pass Test | Concrete Fail Example (Reject / Move to Harness) |
| :---: | :--- | :--- | :--- |
| **G1** | **Functional Determinism** | Calling the function twice on identical `(artifact_hash, params, host_state)` yields byte-identical structured JSON (fixed-weight deterministic local perceptual models allowed ONLY with confidence score + bbox). | Calling a stochastic generative model or heuristic web scraper whose output drifts across runs. |
| **G2** | **Objective Verifiability** | Correctness is testable via formal AST, exit code, SHA-256, mathematical/statistical identity, or explicit tolerance math. | Asking MCP to judge whether a methodological deviation is "scientifically reasonable." |
| **G3** | **Zero Generative LLM Calls** | Zero imports or network calls to `openai`, `anthropic`, `litellm`, `langchain`, `google.genai`, `ollama` (`MS006`). | Adding a "smart PDF summarizer" or "auto-fix error helper" LLM call inside an MCP tool. |
| **G4** | **No Silent Guessing (Fail-Closed)** | When multiple interpretations exist, stops and emits `escalations[]` with `never_guessed: true`, `candidates[]`, `evidence[]`, and `next_override_param`. | Silently multiplying `84.2` by `0.01`, guessing `lr=1e-4` over `3e-4`, or picking `main` over `camera-ready` branch without caller consent. |
| **G5** | **Provenance Grounding** | Every extracted metric, path hazard, dependency, or error binds to `SourceAnchor` (`file:line`, `page:bbox`, `table:row:col`, `cell_a1`, `sha256`). | Returning unanchored prose summaries without source coordinates or blob hashes. |
| **G6** | **Strict Token Compression** | `content <= 400 tokens`, `structuredContent <= 4 KB`, bulk payloads (>50 rows, full PDFs, full logs, PNGs) spilled to CAS `manusift://` `ResourceLink`s. | Returning a 40 KB raw `pip install` log or 500-row CSV table directly inside the MCP JSON response. |
| **G7** | **Idempotency & CAS Caching** | Pure reads are idempotent; heavy ops memoize via content hash in `ir.sqlite` (`op_cache`) so repeated reads run at `parse_calls = 0`. | Re-parsing the entire PDF from disk every time `bundle_query` or `verify_run` runs. |

> **Deterministic Local Perceptual Models vs. Generative LLMs:** Fixed-weight, deterministic local layout/table/OCR models (e.g., Docling TableFormer, local OpenCV panel/bar segmentation) pass G1–G3 **ONLY IF** inference is deterministic, zero external LLM API is invoked, and every output carries both a numeric confidence score and an exact `page:bbox` crop `ResourceLink` so low-confidence items escalate to the outer harness's vision model.

---

## 4. Fail-Closed Escalation Contract Rules (`never_guessed: true`)

Whenever deterministic processing encounters any of the **6 Ambiguity Frontiers**, STOP guessing and return `status: "escalate"` or `"partial_with_escalations"` with `never_guessed: true`:

1. **E1 — Ambiguous Table Units / Uncertainty Type:** Unclear `%` vs. `[0, 1]`, `(x10^-3)` footnote scaling, or `±` without specifying SD vs. SEM vs. 95% CI -> emit `AMBIGUOUS_TABLE_UNIT` / `AMBIGUOUS_UNCERTAINTY_TYPE` with bbox crop `ResourceLink`.
2. **E2 — Competing Artifact Revisions:** Multiple arXiv versions (`v1` vs. `v3`), git branches (`main` vs. `camera-ready`), or forks -> emit `MULTIPLE_ARTIFACT_REVISIONS` / `AMBIGUOUS_ARTIFACT_SOURCE` with commit dates and overlap metrics.
3. **E3 — Conflicting / Missing Hyperparameters:** Main text, Appendix table, and repo YAML disagree -> emit `CONFLICTING_HYPERPARAM_SPEC` / `UNDERSPECIFIED_PARAM` with exact evidence tuples (`pdf:p5:sec4.1`, `repo:configs/base.yaml:L12`).
4. **E4 — Unresolved Hardcoded Paths or Gated Data:** `setwd("C:/Users/...")` with 0 or `>=2` archive matches, or `request_only` / NDA-gated dataset -> emit `UNRESOLVED_DATA_PATH` / `EXTERNAL_DATA_BLOCKED`.
5. **E5 — Hardware / OS / CUDA ABI Conflict:** Legacy wheel incompatible with host CUDA driver/Python/VRAM -> emit `HARDWARE_OR_ABI_INCOMPATIBLE` / `COMPUTE_BUDGET_EXCEEDED` with exact solver conflict edges.
6. **E6 — Borderline Stochastic Variance:** Reproduced metric shifts outside half-ULP yet preserves baseline ranking -> emit `BORDERLINE_VARIANCE_DRIFT` with exact delta, `z`-score, and pairwise rank checks (never force a misleading binary pass/fail).

**Audit Trail Requirement:** Every `escalations[]` item MUST include a `next_override_param` patch carrying `decision_log_id`. When the outer harness passes that `decision_log_id` back to resume execution, persist it verbatim in `ExecutionRun` and surface it in `ledger_report`.

---

## 5. Forbidden Anti-Patterns: Concrete Bad vs. Good Snippets (`MS001`–`MS010`)

### `MS001` — Path Safety
```python
# BAD: Path("") silently becomes Path("."), and .exists() returns True (36b2daa crash!)
from pathlib import Path


def load_image(raw_path: str | None) -> bytes | None:
    p = Path(raw_path or "")
    if p.exists():
        return p.read_bytes()
    return None
```
```python
# GOOD: Use single-source defensive path guard from Layer 0
from __future__ import annotations

from manusift_primitives.path_utils import existing_file_path


def load_image(raw_path: str | None) -> bytes | None:
    p = existing_file_path(raw_path)
    return p.read_bytes() if p is not None else None
```

### `MS002` — Zero Heavy Imports & Lazy Core `__init__.py`
```python
# BAD (in apps/mcp-server or packages/manusift-runtime control plane or manusift_core/__init__.py):
import cv2
import pymupdf
from manusift_core.runtime_cache import DocRuntimeCache  # Eagerly pulls cv2/numpy (engine.py:28!)
```
```python
# GOOD: Control plane delegates heavy work to isolated worker_entry.py via runtime supervisor;
# manusift_core keeps heavy imports lazily inside worker-executed functions.
from __future__ import annotations

from manusift_runtime.worker_manager import WorkerManager


async def render_page(manager: WorkerManager, bundle_id: str, page_0idx: int) -> dict[str, object]:
    return await manager.run_oneshot(
        "render-page", {"bundle_id": bundle_id, "page_0idx": page_0idx}
    )
```

### `MS003` — Strict Acyclic Layer DAG
```python
# BAD: Layer 1 (manusift_core) importing Layer 3 (mcp) or Layer 3 importing Layer 1 directly
from mcp.server.fastmcp import FastMCP  # FORBIDDEN inside packages/manusift-core!
from manusift_core.ingest.pdf import ingest_pdf  # FORBIDDEN inside apps/mcp-server!
```
```python
# GOOD: Respect strict downward edges: L3 -> {L2, L0}, L2 -> {L0} (worker_entry -> L1), L1 -> {L0}
from __future__ import annotations

from manusift_primitives.cas import ContentAddressedStore
from manusift_runtime.supervisor import RuntimeSupervisor
```

### `MS004` — Unsafe Deserialization Ban
```python
# BAD: Arbitrary code execution hazard on untrusted papers / YAML configs
import pickle
import yaml

doc = pickle.loads(cas_path.read_bytes())
cfg = yaml.load(cfg_text, Loader=yaml.Loader)
```
```python
# GOOD: Versioned JSON + SQLite WAL + SafeLoader only
from __future__ import annotations

import json
import yaml

doc_payload = json.loads(cas_path.read_text(encoding="utf-8"))
cfg = yaml.safe_load(cfg_text)
```

### `MS005` — MCP `stdio` Framing Safety
```python
# BAD (in apps/mcp-server/src or packages/manusift-runtime/src): corrupts MCP JSON-RPC frames!
print(f"Loaded bundle {bundle_id}")
sys.stdout.write("worker ready\n")
```
```python
# GOOD: Log strictly to sys.stderr (or emit structured events over loopback TCP IPC)
from __future__ import annotations

import logging

logger = logging.getLogger("manusift.mcp")
logger.info("Loaded bundle %s", bundle_id)
```

### `MS006` — Zero Hidden LLM Ban
```python
# BAD: Hidden LLM summarization inside MCP (elongates trajectories +13-15%, busts KV cache)
import openai

client = openai.OpenAI()
summary = client.chat.completions.create(model="gpt-4o-mini", messages=[...])
```
```python
# GOOD: Deterministic CAS log compaction + structured 14-class failure diagnosis
from __future__ import annotations

from manusift_runtime.log_compactor import compact_log_tail
from manusift_runtime.failure_classifier import classify_execution_failure

diagnosis = classify_execution_failure(exit_code=exit_code, stderr_tail=compact_log_tail(log_path))
```

### `MS007` — Deterministic Filesystem Traversal
```python
# BAD: OS/filesystem-dependent order causes nondeterministic CAS hashes (3cd78cc)
for entry in workspace_dir.rglob("*.csv"):
    process(entry)
```
```python
# GOOD: Directly wrap every filesystem enumeration in sorted(...)
from __future__ import annotations

for entry in sorted(workspace_dir.rglob("*.csv")):
    process(entry)
```

### `MS008` — Cross-Platform UTF-8 & PyMuPDF Hygiene
```python
# BAD: Crashes on Windows cp1252 with Greek/math symbols (69cba7e) & wrong package name
import importlib.util
import fitz

has_pdf = importlib.util.find_spec("fitz") is not None
text = report_path.read_text()
```
```python
# GOOD: Always specify encoding="utf-8" and use "pymupdf"
from __future__ import annotations

import importlib.util

has_pdf = importlib.util.find_spec("pymupdf") is not None
text = report_path.read_text(encoding="utf-8")
```

### `MS009` — Single-Source Anti-Duplication
```python
# BAD: Re-implementing path or statistical math helpers outside manusift-primitives
def existing_file_path(raw: str | None): ...
def _reg_gamma_q(a: float, x: float) -> float: ...
```
```python
# GOOD: Import from Layer 0 single source of truth
from __future__ import annotations

from manusift_primitives.path_utils import existing_file_path
from manusift_primitives.stats_math import _reg_gamma_q, _reg_inc_beta
from manusift_primitives.table_coords import resolve_a1_to_table_coord
```

### `MS010` — Module Hygiene & Anti-God-File Gate
```python
# BAD: Missing future annotations and piling 2,000+ lines of unrelated logic into one module
def parse_and_eval_and_calibrate_everything(doc): ...
```
```python
# GOOD: Start every non-empty src/*.py with future annotations; split cohesive modules (<=1500 LOC, target <=600 LOC)
from __future__ import annotations
```

---

## 6. Step-by-Step SOP Runbooks

### Runbook A: Adding or Modifying an MCP Tool (`apps/mcp-server`)

1. **Check the 15-Tool Hard Ceiling:** Verify the tool is one of the 12 MVP v1 or 3 planned Phase 2/3 tools in [`docs/MCP_CONTRACT.md`](MCP_CONTRACT.md). If not, implement it as a pluggable adapter discoverable via `adapter_catalog` (or author an ADR first).
2. **Pass the 7-Gate Filter:** Confirm G1–G7 pass with zero hidden LLMs and fail-closed `escalations[]` for every ambiguous edge case.
3. **Define Pydantic Input & `outputSchema` Models:** Include `schema_version`, `status`, `run_id`, `never_guessed: Literal[True] = True`, `provenance`, `payload`, `handles`, `escalations`, and `budget_telemetry`.
4. **Set Explicit `ToolAnnotations`:** Accurately declare `readOnlyHint`, `idempotentHint`, `openWorldHint`, and `destructiveHint`.
5. **Enforce Dual-Channel Token Caps:** Format `content` to `<= 400 tokens`, enforce `structuredContent <= 4 KB`, and spill any payload >50 rows or binary data to CAS `manusift://` `ResourceLink`s.
6. **Keep Control Plane Pure:** Never import `manusift_core` or heavy libraries in `apps/mcp-server`; dispatch heavy tasks through `packages/manusift-runtime` -> `worker_entry.py`.
7. **Write Offline Tests:** Add contract validation tests, `never_guessed=True` escalation tests, and fresh-subprocess zero-heavy-import tests.

### Runbook B: Adding a Deterministic Verifier or Domain Adapter (`packages/manusift-core`)

1. **Select Layer & Package:** Core cross-domain verifiers live under `packages/manusift-core/src/manusift_core/verify/`; domain packs live under `packs/<domain>/`; optional external domain/forensic plugins register via `entry_points("manusift_core.detectors")` (legacy 36 forensic-only v0.3.2 detectors were directly retired in v0.4.0).
2. **Emit Canonical `VerificationRecord`:** Return typed status (`reproduced_exact`, `reproduced_within_tol`, `directionally_consistent`, `discrepant`, `failed_to_execute`, `unverifiable_missing_artifact`, `unverifiable_out_of_scope`), explicit `tolerance_spec` (including half-ULP `0.5 * 10^(-d)` where applicable), `metrics`, and `evidence_uris`.
3. **Propagate Honest Coverage:** If any input is truncated, missing, or low-confidence, surface exact `truncation_reasons` and never emit a false clean pass.
4. **Register in `adapter_catalog`:** Expose concise metadata (`adapter_id`, `kind`, `version`, `capabilities`, `param_schema`) so harnesses discover it lazily without upfront schema bloat.
5. **Test With Synthetic Fixtures:** Write deterministic offline unit tests (no network calls, no private PDFs) validating both exact pass, tolerance boundary, and fail-closed escalation paths.

---

## 7. Pre-Commit Self-Verification Checklist

Run every command below and confirm exit code `0` before finishing:

```powershell
uv lock --check
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync python scripts/lint/check_architecture.py
uv run --no-sync python scripts/lint/check_docs_sync.py
uv run --no-sync pytest -v
```

Finally, update [`docs/PROGRESS.md`](PROGRESS.md) with your task status and factual Verification Log row.
