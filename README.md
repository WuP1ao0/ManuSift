<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/manusift-wordmark-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/manusift-wordmark-light.svg" />
  <img alt="ManuSift" src="assets/manusift-wordmark-light.svg" width="340" />
</picture>

<p>
  <strong>Local-first academic-integrity forensic workbench for scientific manuscripts.</strong><br />
  59 deterministic offline detectors · 3-level live .py action traces · bilingual zh/en Tauri desktop &amp; web UI
</p>

<p>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-0f766e?style=flat-square" /></a>
  <a href="https://github.com/WuP1ao0/ManuSift/releases/tag/v0.3.2"><img alt="Release: v0.3.2" src="https://img.shields.io/badge/Release-v0.3.2-17557a?style=flat-square" /></a>
  <img alt="Tauri v2" src="https://img.shields.io/badge/Tauri-v2-24C8DB?style=flat-square&logo=tauri&logoColor=white" />
  <img alt="React 19" src="https://img.shields.io/badge/React-19-149ECA?style=flat-square&logo=react&logoColor=white" />
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white" />
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?style=flat-square&logo=fastapi&logoColor=white" />
  <img alt="Tailwind CSS v4" src="https://img.shields.io/badge/Tailwind_CSS-v4-06B6D4?style=flat-square&logo=tailwindcss&logoColor=white" />
  <img alt="Platform: Windows | Web" src="https://img.shields.io/badge/Platform-Windows%20%7C%20Web-475569?style=flat-square" />
</p>

[Highlights](#workbench-highlights) · [Architecture](#architecture) · [Layout](#repository-layout) · [Install](#install-dependencies) · [Run](#run-the-desktop-workbench) · [LLM Config](#configure-optional-llm-synthesis) · [Verification](#run-verification-checks)

</div>

---

ManuSift (`v0.3.2`) is a local-first desktop and web workbench built on a two-runtime architecture that screens academic manuscripts for figure, table, statistical, citation, biomedical reagent, and PDF structural anomalies. You supply a PDF manuscript and optional companion files in XLSX, XLS, CSV, or PDF format. The screening pipeline runs deterministically on your machine with no external API keys, calibrates and clusters findings into prioritized issues, and stores visual and tabular evidence in a local content-addressed store.

Screening outputs flag signals for human expert review. They are not automated proof of research misconduct.

## Workbench highlights

The frontend renders an Orca-inspired pure-achromatic white/gray 3-zone hairline layout with desktop and browser runtime isolation, live Python detector traces, honest evidence-coverage reporting, spatial anchoring, and full bilingual localization:

- **Orca Pure-Achromatic White/Gray UI & Dual-Runtime TitleBar Isolation (`TitleBar.tsx`)**: Uses a restrained monochrome white/gray palette with hairline borders across all 3 zones. On desktop (`decorations: false` in `apps/desktop/src-tauri/tauri.conf.json`), renders a single-row 38px fused custom titlebar with a native drag region, double-click maximize/restore, Settings and Sidecar popovers, and custom minimize, maximize, and close buttons. In standalone browser/Web mode (`pnpm run dev`), it automatically omits desktop window buttons and drag regions while preserving full workbench interactivity.
- **Full `zh`/`en` Localization with Presentation-Layer Forensic Translation (`i18n.ts`, `forensicTranslate.ts`)**: Settings popover language toggle persisted in `localStorage` across both Tauri desktop and standalone browser sessions, translating UI chrome as well as issue summaries, evidence labels, and forensic rationales at the presentation layer without mutating raw backend artifacts.
- **Honest `EvidenceCoverage` & `clearance_withheld` Abstention Display (`LeftCaseRail.tsx`, `InvestigationStream.tsx`)**: Surfaces per-modality evidence coverage (`EvidenceCoverage`) alongside explicit `clearance_withheld` abstention notices whenever scanned PDFs, unreadable tables, or skipped heavy checks prevent an honest clean bill of health.
- **On-Demand Enrichment Actions (`EnrichmentActionsBar.tsx`)**: Triggers three opt-in post-screening endpoints directly from the workbench: Stage-2 VLM image verification (`POST /api/v1/jobs/{job_id}/vlm-verify`), cross-paper pHash image matching (`POST /api/v1/docs/{doc_hash}/cross-paper-check`), and citation integrity lookup (`POST /api/v1/docs/{doc_hash}/citation-check`).
- **3-Level Collapsible `.py` Screening Action Tree (`ActionTraceTree.tsx`)**: Renders a borderless 3-level action trace organizing all 59 detector specs across 6 domain categories with category icons, streams live `detector_started` pre-events into a `requestAnimationFrame`-batched 4-row running tail, auto-collapses after run completion with focus rescue, and supports clickable finding jumps alongside clean and skipped execution details.
- **Chronological Interleaved Agent Timeline (`InvestigationStream.tsx`, `WorkbenchComposer.tsx`)**: Supports drag-and-drop immediate offline screening (toggleable ON/OFF in Settings and persisted in `localStorage` under `manusift.settings.v2`), zero-reparse targeted detector probes, and live SSE agent streaming. Offline deterministic mode emits Tool Call Traces with zero synthetic reasoning blocks; optional `use_llm` mode renders live model reasoning and tool traces interleaved chronologically and persisted in SQLite `jobs.db`.
- **Collapsible Left Case Rail & Spatial-Anchored Evidence Drawer (`LeftCaseRail.tsx`, `PdfPageViewer.tsx`, `TableEvidenceViewer.tsx`)**: Pairs persisted case history and severity/kind-filtered triage issues with four docked-open forensic inspectors: `ImageForensicsCanvas` (Side-by-Side Sync, Spacebar Blink-Diff, and Pixel `|A-B|` Diff), `PdfPageViewer` (100/150/220 DPI on-demand rendering with SVG image and table bounding-box anchoring), `TableEvidenceViewer` (50-row paginated slices, column-relation highlighting, and spatial table-to-PDF jumps), and `StatAndTextInspector`.

## Architecture

ManuSift splits the workbench into two runtimes that communicate over localhost HTTP and Server-Sent Events.

### Desktop host

The desktop host in `apps/desktop` pairs a Tauri v2 Rust shell with a React 19, TypeScript 5.7, Vite 6, and Tailwind CSS v4 interface built on 15 owned `shadcn/ui` (`new-york-v4`, unified `radix-ui`) hairline primitives in `apps/desktop/src/components/ui/` and `react-resizable-panels` v4. At startup, `apps/desktop/src-tauri/src/sidecar.rs` spawns the Python control plane on an ephemeral loopback port and generates a per-session bearer token. On Windows, the desktop host attaches the Python process tree to a Win32 Job Object with `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`. When you close the window, Windows terminates all descendant worker processes.

### Python control plane and isolated workers

The control plane in `apps/backend` runs a FastAPI application named `manusift-server`. It owns SQLite job state in `jobs.db`, artifact storage in `cas/`, 9 read-only forensic tools for triage and evidence inspection (`get_document_overview`, `list_issues`, `inspect_issue`, `list_findings`, `query_table_slice`, `run_targeted_detector`, `render_page_image`, pure-stdlib `verify_stat_recompute`, and `search_document_text`), and 3 opt-in on-demand enrichment endpoints (`vlm-verify`, `cross-paper-check`, and `citation-check`). The control plane forbids imports of `manusift_core`, `cv2`, `scipy`, `skimage`, `pymupdf`, `openpyxl`, `pdfplumber`, `pikepdf`, `torch`, and `easyocr`. It dispatches screening jobs, targeted detector probes, table slices, and PDF page renders to isolated Python worker subprocesses that execute `packages/manusift-core`.

## Repository layout

The repository has five top-level directories that hold runtime code, generated contracts, and developer scripts.

| Path | Role |
| --- | --- |
| `packages/manusift-core` | Stateless deterministic forensic library with no FastAPI, UI, or LLM dependencies. It registers 59 built-in detector specifications and runs 51 canonical pipeline detectors split into 33 fast-tier detectors and 18 heavy vision and network detectors, covering image and panel forensics, PDF structural checks (hidden prompt injection, white-box occlusion, clipped XObjects, vector curve duplication), Excel XML formula forensics, biomedical reagent screening (ICLAC misidentified cell lines and nucleotide sequences), and clinical statistical checks (Carlisle Table 1, GRIM, DEBIT, GRIMMER, statcheck). |
| `apps/backend` | The `manusift-server` control plane, SQLite job store, content-addressed artifact store, isolated worker supervisor, 9 read-only forensic tools (including full-text search via `search_document_text` and pure-stdlib `t`/`F`/`chi2`/`r`/`z`/GRIM recomputation via `verify_stat_recompute`), and 3 on-demand endpoints (`vlm-verify`, `cross-paper-check`, `citation-check`). |
| `apps/desktop` | Tauri v2 desktop host in `src-tauri/` (Win32 Job Object 0-orphan sidecar supervisor) and React 19, Tailwind CSS v4, `shadcn/ui` Orca pure-achromatic hairline workbench frontend in `src/` with live `.py` action traces, full `zh/en` localization, honest coverage display, spatial anchoring, and 4 forensic inspectors. |
| `contracts` | Single-source OpenAPI 3.1 schema at `openapi.json` with 44 schemas across 21 routes, generated Rust structs at `generated/rust/contracts.rs`, and generated TypeScript definitions at `generated/ts/api.d.ts`. |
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

Without an active virtual environment, run `uv run --no-sync pytest -v`. The suite contains 94 tests across ten files in `packages/manusift-core/tests/` and `apps/backend/tests/`, covering the deterministic core kernel and AST boundary purity, Phase 5 forensic detectors and agent primitives, Phase 7 action-stream specs and ordering, honest `EvidenceCoverage` and spatial anchoring, Excel FP/crash/budget hardening, speed and calibration regressions, P0/P1/P2 upgrades, control-plane integration, and Stage-2 VLM and online enrichment endpoints.

2. Run the 3 Rust sidecar lifecycle tests from `apps/desktop/src-tauri`:

```powershell
cargo test
```

3. Typecheck and build the desktop frontend from `apps/desktop`:

```powershell
pnpm run check && pnpm run build
```

4. Regenerate the OpenAPI schema (44 schemas across 21 routes), Rust structs, and TypeScript definitions from the repository root whenever FastAPI models or routes change:

```powershell
python scripts/codegen_contracts.py --sync-desktop
```

Without an active virtual environment, run `uv run --no-sync python scripts/codegen_contracts.py --sync-desktop`.
