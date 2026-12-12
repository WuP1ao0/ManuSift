# ManuSift

ManuSift (`v0.3.0`) is a local desktop workbench built on the two-runtime v2 architecture (replacing the legacy single-process architecture) that screens academic manuscripts for figure, table, statistical, citation, and metadata anomalies. You supply a PDF manuscript and optional companion files in XLSX, XLS, CSV, or PDF format. The screening pipeline runs deterministically on your machine with no external API keys. It calibrates and clusters findings into prioritized issues, and it writes visual and tabular evidence to a local content-addressed store.

Screening outputs flag signals for human expert review. They are not automated proof of research misconduct.

## Architecture

ManuSift splits the workbench into two runtimes that communicate over localhost HTTP and Server-Sent Events.

### Desktop host

The desktop host in `apps/desktop` pairs a Tauri v2 Rust shell with a React 19, TypeScript 5.7, Vite 6, and Tailwind CSS v4 interface built on 15 owned `shadcn/ui` (`new-york-v4`, unified `radix-ui`) hairline primitives in `apps/desktop/src/components/ui/` and `react-resizable-panels` v4. At startup, `apps/desktop/src-tauri/src/sidecar.rs` spawns the Python control plane on an ephemeral loopback port and generates a per-session bearer token. On Windows, the desktop host attaches the Python process tree to a Win32 Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`. When you close the window, Windows terminates all descendant worker processes.

### Python control plane and isolated workers

The control plane in `apps/backend` runs a FastAPI application named `manusift-server`. It owns SQLite job state in `jobs.db`, artifact storage in `cas/`, and 9 read-only forensic tools for triage and evidence inspection (`get_document_overview`, `list_issues`, `inspect_issue`, `list_findings`, `query_table_slice`, `run_targeted_detector`, `render_page_image`, pure-stdlib `verify_stat_recompute`, and `search_document_text`). The control plane forbids imports of `manusift_core`, `cv2`, `scipy`, `skimage`, `pymupdf`, `openpyxl`, `pdfplumber`, `pikepdf`, `torch`, and `easyocr`. It dispatches screening jobs, targeted detector probes, table slices, and PDF page renders to isolated Python worker subprocesses that execute `packages/manusift-core`.

## Workbench highlights

The Phase 6 frontend renders a pure-white Codex-style 3-zone hairline layout with desktop and browser runtime isolation:

- **Dual-runtime TitleBar isolation (`TitleBar.tsx`)**: On desktop (`decorations: false` in `apps/desktop/src-tauri/tauri.conf.json`), renders a single-row 38px fused custom titlebar with a native drag region, double-click maximize/restore, Settings and Sidecar popovers, and custom minimize, maximize, and close buttons. In standalone browser/Web mode (`pnpm run dev`), it automatically omits desktop window buttons and drag regions while preserving full workbench interactivity.
- **Collapsible Left Case Rail (`LeftCaseRail.tsx`)**: Provides a new screening action, persisted case history, and severity/kind-filtered triage issues with risk-score meters.
- **Center Investigation Stream and Floating Composer (`InvestigationStream.tsx`, `WorkbenchComposer.tsx`)**: Supports drag-and-drop immediate offline screening (toggleable ON/OFF in Settings and persisted in `localStorage` under `manusift.settings.v2`), live SSE agent streaming (offline deterministic mode renders Tool Call Traces with zero synthetic thinking blocks; optional `use_llm` mode renders live model reasoning plus tool traces persisted in SQLite `jobs.db`), and zero-reparse targeted detector probes.
- **Docked-Open Resizable Right Evidence Drawer**: Houses four unified forensic inspectors: `ImageForensicsCanvas` (Side-by-Side Sync, Spacebar Blink-Diff, and Pixel `|A-B|` Diff), `PdfPageViewer` (100/150/220 DPI on-demand rendering and SVG bounding-box overlays), `TableEvidenceViewer` (50-row paginated slices and column-relation highlighting), and `StatAndTextInspector`.

## Repository layout

The repository has five top-level directories that hold runtime code, generated contracts, and developer scripts.

| Path | Role |
| --- | --- |
| `packages/manusift-core` | Stateless deterministic forensic library with no FastAPI, UI, or LLM dependencies. It registers 59 built-in detector specifications and runs 51 canonical pipeline detectors split into 33 fast-tier detectors and 18 heavy vision and network detectors, covering image and panel forensics, PDF structural checks (hidden prompt injection, white-box occlusion, clipped XObjects, vector curve duplication), Excel XML formula forensics, biomedical reagent screening (ICLAC misidentified cell lines and nucleotide sequences), and clinical statistical checks (Carlisle Table 1, GRIM, DEBIT, GRIMMER, statcheck). |
| `apps/backend` | The `manusift-server` control plane, SQLite job store, content-addressed artifact store, isolated worker supervisor, and 9 read-only forensic tools (including full-text search via `search_document_text` and pure-stdlib `t`/`F`/`chi2`/`r`/`z`/GRIM recomputation via `verify_stat_recompute`). |
| `apps/desktop` | Tauri v2 desktop host in `src-tauri/` (Win32 Job Object 0-orphan sidecar supervisor) and React 19, Tailwind CSS v4, `shadcn/ui` hairline workbench frontend in `src/` with 4 forensic inspectors. |
| `contracts` | Single-source OpenAPI 3.1 schema at `openapi.json` with 31 schemas across 18 routes, generated Rust structs at `generated/rust/contracts.rs`, and generated TypeScript definitions at `generated/ts/api.d.ts`. |
| `scripts` | Contract generator `codegen_contracts.py`, Windows desktop launcher `launch_desktop.ps1`, and legacy comparison script `parity_gate.py`. |

Run this command from the repository root to verify the detector and forensic tool counts (expected output: `59 51 33 18 9`):

```powershell
uv run --no-sync python -c "from manusift_core.engine import FAST_TIER_DETECTORS, HEAVY_VISION_DETECTORS, BUILTIN_PIPELINE_DETECTORS, list_registered_detectors; from manusift_server.agent_primitives import AGENT_TOOL_SPECS; print(len(list_registered_detectors()), len(BUILTIN_PIPELINE_DETECTORS), len(FAST_TIER_DETECTORS), len(HEAVY_VISION_DETECTORS), len(AGENT_TOOL_SPECS))"
```

## Prerequisites

Install these tools before you set up the workspace:

- Python 3.12 and `uv`. Package manifests require Python 3.11 or newer, and the workspace lockfile and lint configuration target Python 3.12.
- Node.js 22 and `pnpm`.
- Rust toolchain with `rustc` and `cargo` for Rust edition 2021.
- Platform build tools for Tauri v2. On Windows, install Microsoft Edge WebView2 and the Visual Studio C++ Build Tools.

## Install dependencies

Run these two steps from the repository root to create the Python virtual environment and install desktop packages.

1. Sync all Python workspace members with development and network extras:

```powershell
uv sync --all-packages --extra dev --extra network
```

Pass `--all-packages` because the `dev` and `network` extras live in `packages/manusift-core/pyproject.toml` and `apps/backend/pyproject.toml` rather than the root `pyproject.toml`.

2. Install the desktop frontend dependencies:

```powershell
cd apps/desktop
pnpm install
```

## Run the desktop workbench

Choose one of the commands below to launch ManuSift locally.

From `apps/desktop`, start Tauri in development mode:

```powershell
pnpm run tauri:dev
```

This command runs `apps/desktop/scripts/run-tauri.mjs`, which adds `~/.cargo/bin` to `PATH` and starts or reuses Vite on `http://127.0.0.1:1420`. Tauri then opens the workbench window and launches the Python control plane sidecar.

On Windows PowerShell from the repository root, you can start development mode with the launcher script:

```powershell
.\scripts\launch_desktop.ps1
```

To build and launch the standalone Windows release executable at `apps\desktop\src-tauri\target\release\manusift-desktop.exe`, pass `-Mode release`:

```powershell
.\scripts\launch_desktop.ps1 -Mode release
```

You can also develop the React frontend in a browser without Tauri. First, start the control plane from the repository root:

```powershell
uv run --no-sync manusift-server --host 127.0.0.1 --port 18765
```

Next, run `pnpm run dev` inside `apps/desktop`. Browser mode automatically hides Tauri desktop window controls and drag regions while preserving full workbench interactivity. When pointing `pnpm run dev` at a custom standalone `manusift-server` port or bearer token, set `VITE_API_BASE` (default `http://127.0.0.1:18765`) and `VITE_AUTH_TOKEN` (default empty string) before starting Vite.

## Configure optional LLM synthesis

By default, agent triage runs deterministically offline from calibrated screening signals and requires no API key. If you want LLM narrative synthesis when a query enables `use_llm`, set these environment variables before you start ManuSift:

| Variable | Default | Purpose |
| --- | --- | --- |
| `MANUSIFT_LLM_API_KEY` | Unset | API key for an OpenAI-compatible chat completions endpoint. The control plane falls back to `OPENAI_API_KEY` when this variable is unset. |
| `MANUSIFT_LLM_BASE_URL` | `https://api.openai.com/v1` | Base URL for the chat completions endpoint. |
| `MANUSIFT_LLM_MODEL` | `gpt-4o-mini` | Model identifier sent to the chat completions endpoint. |

The desktop host and control plane also accept these optional runtime environment variables:

| Variable | Default | Purpose |
| --- | --- | --- |
| `MANUSIFT_PYTHON` | `.venv` Python executable | Explicit Python executable path that the desktop host launches. |
| `MANUSIFT_V2_WORKSPACE` | `.manusift_cas` in the repository root | Directory that stores `cas/` artifacts and `jobs.db`. |
| `MANUSIFT_CONTROL_PORT` | `18765` | Loopback port for standalone `manusift-server` runs. |
| `MANUSIFT_AUTH_TOKEN` | Unset in standalone mode | Bearer token checked on API requests. The desktop host generates a random token per session. |
| `MANUSIFT_MAX_WORKERS` | `2` | Maximum number of concurrent isolated worker processes. |

## Run verification checks

Run these checks after you change Python, Rust, TypeScript, or FastAPI schema code.

1. Run the Python test suite from the repository root with `.venv` active:

```powershell
pytest -v
```

Without an active virtual environment, run `uv run --no-sync pytest -v`. The suite contains 28 tests across three files: `packages/manusift-core/tests/test_core_kernel.py` (2 tests generating synthetic PDF and Excel fixtures and enforcing AST boundary purity), `packages/manusift-core/tests/test_phase5_forensics.py` (24 tests covering Phase 5 forensic detectors and agent primitives), and `apps/backend/tests/test_control_plane.py` (2 control-plane integration tests covering offline deterministic triage, fault recovery, and local mocked-LLM SSE persistence; expects local sample PDFs under the gitignored `spikes/` and `legacy/` folders).

2. Run the 3 Rust sidecar lifecycle tests from `apps/desktop/src-tauri`:

```powershell
cargo test
```

3. Typecheck and build the desktop frontend from `apps/desktop`:

```powershell
pnpm run check && pnpm run build
```

4. Regenerate the OpenAPI schema (31 schemas across 18 routes), Rust structs, and TypeScript definitions from the repository root whenever FastAPI models or routes change:

```powershell
python scripts/codegen_contracts.py --sync-desktop
```

Without an active virtual environment, run `uv run --no-sync python scripts/codegen_contracts.py --sync-desktop`.
