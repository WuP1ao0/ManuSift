<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/manusift-wordmark-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/manusift-wordmark-light.svg" />
  <img alt="ManuSift" src="assets/manusift-wordmark-light.svg" width="340" />
</picture>

<p>
  <strong>Deterministic Paper-Reproduction MCP Server.</strong><br />
  Zero-decision mechanical offload for AI coding harnesses · Parse-once SQLite WAL + FTS5 + CAS IR · 15/15 active tools (15-tool ceiling) · 7 <code>manusift://</code> Resource Templates · Offline Replay CLI
</p>

<p>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-0f766e?style=flat-square" /></a>
  <img alt="Version: v0.4.0-dev" src="https://img.shields.io/badge/Version-v0.4.0--dev-17557a?style=flat-square" />
  <img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white" />
  <img alt="MCP Protocol" src="https://img.shields.io/badge/MCP-stdio%20%7C%20Streamable%20HTTP-0f766e?style=flat-square" />
  <img alt="Zero Hidden LLM" src="https://img.shields.io/badge/Zero_Hidden_LLM-Enforced_by_CI-b45309?style=flat-square" />
  <img alt="Platform: Windows | Linux | macOS" src="https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-475569?style=flat-square" />
</p>

[Why ManuSift v0.4](#why-manusift-v04) · [Architecture](#4-layer-architecture) · [MCP Tools](#mcp-tool-surface-1515-active--15-tool-ceiling) · [Quickstart](#quickstart-mcp-client-configuration) · [Verification](#verification--guardrails) · [Docs](#documentation-index)

</div>

---

**ManuSift v0.4** is a local-first, **deterministic Model Context Protocol (MCP) server** built to serve external AI Agent Harnesses (**Claude Code**, **Codex CLI**, **Cursor**, **OpenHands**, **Antigravity**) during scientific paper reproduction across all disciplines.

Treat ManuSift like **`rustc` + `cargo` + `pytest` + `jq` + `statcheck` combined** — never like another nested LLM agent. External frontier models keep 100% of scientific judgment, algorithmic reasoning, and code synthesis; ManuSift deterministically absorbs the high-entropy mechanical plumbing (lossless ingest, structured claim/table anchoring, static repo/notebook auditing, isolated execution telemetry, CAS log compaction, numerical/statistical diffing, and 14-class failure attribution) with **zero hidden LLM calls** and **fail-closed escalation (`never_guessed: true`)**.

---

## Why ManuSift v0.4

Empirical evaluations across **PaperBench**, **CORE-Bench**, **ScienceAgentBench**, **The Complexity Trap**, **AEA Data Editor**, **Samuel & Mietchen (2024)**, and **Trisovic et al. (2022)** show that **50%–85% of paper-reproduction failures and 60%–85% of agent token waste stem from pure mechanical friction**, not reasoning deficits:

- **Observation & Retry-Loop Tax:** Raw build/install logs, PDF dumps, and stack traces make up **~84%** of coding-agent turn tokens (JetBrains `arXiv:2508.21433`); failed runs on CORE-Bench cost **4.8x** more than successful runs (`$2.59` vs. `$0.54`) because harnesses repeat identical dependency/path errors.
- **Zero Hidden LLM Invariant:** JetBrains empirically demonstrated that nesting a secondary LLM to summarize observations elongates trajectories by **+13%–15%** and adds up to **7.2%** non-cacheable overhead while masking crisp failure signals. ManuSift enforces **zero generative LLM calls** in CI (`MS006`).
- **The Mechanical Hygiene Cliff:** Pre-configured environments nearly triple CORE-Bench accuracy (`21.5% -> 57.8%`, `+36.3 pp`). In the wild, **41.65%** of PubMed Central notebook failures are `ModuleNotFoundError`/`ImportError`, **74%** of Dataverse R scripts fail on first run, and **58%–60%** of ScienceAgentBench failures are silent semantic errors (code exits `0` while computing wrong metrics).
- **Ceiling-Bounded 100% Coverage (`L0`–`L5`):** Literal end-to-end re-execution of every published paper is impossible due to 5 hard walls (closed data/APIs, IRB/NDA privacy gates, exascale compute, physical wet-lab craft, commercial EDA/PDK licenses). ManuSift deterministically reaches every paper's objective epistemic ceiling $L_{\max}(P)$ across six coverage tiers (**L0** Epistemic Audit -> **L1** Internal Math/Stat/Reagent Verification -> **L2** Artifact Provenance & Hermetic Build -> **L3** Proxy/Downscaled Run -> **L4** Full Computational/Formal Reproduction -> **L5** Enclave/Cloud-Lab/RO-Crate Handoff) and emits a machine-verifiable **`BlockerCertificate`** for every irreducible wall.

---

## 4-Layer Architecture

ManuSift v0.4 enforces a **strict 4-layer acyclic package DAG** verified by AST and fresh-subprocess CI checks ([`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), [`ADR-0002`](docs/adr/0002-layered-package-dag-and-zero-heavy-control-plane.md)):

```mermaid
flowchart TB
    Harness["External Agent Harnesses (Claude Code / Codex / Cursor / OpenHands / Antigravity)"]

    subgraph L3["Layer 3: apps/mcp-server (manusift_mcp)"]
        MCP["Thin MCP Shell: stdio + Streamable HTTP + replay --offline CLI | 15/15 Tools & 7 manusift:// Templates | <250ms boot | <45MB RSS | ZERO heavy imports"]
    end

    subgraph L2["Layer 2: Control Plane & Sandbox (ZERO heavy imports)"]
        RT["L2a manusift-runtime: Loopback TCP IPC (127.0.0.1:0) | SQLite WAL + FTS5 + ProvenanceGraph | 14-Class Failure Classifier"]
        WE["L2a Isolated Child Subprocess: worker_entry.py (ONLY bridge allowed to import manusift_core)"]
        SB["L2b manusift-sandbox: 18-Registry Resolver | CAS Fetch | Time-Travel | --network=none & HPC Runners | RO-Crate/BCO Export & Offline Replay"]
    end

    subgraph L1["Layer 1: packages/manusift-core (manusift_core)"]
        CORE["Heavy Deterministic Engine: PDF/LaTeX/JATS/Sci-Data Ingest, Extraction, Repo Audit, Verifiers (SymPy/Pint/Formal/Curve/Stat/Wet-Lab), packs/bio/"]
        PLUG["Optional External Plugins via entry_points(manusift_core.detectors)"]
    end

    subgraph L0["Layer 0: packages/manusift-primitives (manusift_primitives)"]
        PRIM["Pure Python 3.12 Stdlib ONLY (0 third-party deps): path_utils, table_coords, stats_math, cas, coverage"]
    end

    Harness <-->|"JSON-RPC stdio / Streamable HTTP"| MCP
    MCP --> RT
    MCP --> SB
    MCP --> PRIM
    RT --> PRIM
    SB --> PRIM
    RT -->|"127.0.0.1:0 TCP IPC"| WE
    WE --> CORE
    CORE --> PRIM
    PLUG -.->|"entry_points(manusift_core.detectors)"| CORE
```

### Core Engineering Invariants
- **Thin, Fast MCP Control Plane:** `apps/mcp-server` (L3), `packages/manusift-runtime` control plane (L2a, excluding child `worker_entry.py`), and `packages/manusift-sandbox` (L2b) forbid all heavy scientific/PDF/CV/symbolic imports (`cv2`, `scipy`, `skimage`, `pymupdf`, `fitz`, `openpyxl`, `pdfplumber`, `pikepdf`, `torch`, `easyocr`, `numpy`, `PIL`, `imagehash`, `sympy`, `pint`, `lxml`) for **`<250ms` cold boot** and **`<45MB` RSS**.
- **Stdout-Immune Out-of-Band Worker IPC:** Child workers stream progress over ephemeral loopback TCP (`127.0.0.1:0`) and write results atomically, ensuring stray native C/Python logs can **never** corrupt MCP `stdio` JSON-RPC framing (`MS005`).
- **Safe Canonical IR (No `pickle`):** Retires legacy `parsed_doc.pkl` (`MS004`) in favor of schema-versioned **SQLite WAL + FTS5 + JSON CAS** (`parse_calls = 0` on every subsequent query), with pure-bytes pickle opcode scanning in `manusift-sandbox`.
- **Dual-Channel Token Hygiene & Fail-Closed Escalation:** Every tool returns `<= 400 tokens` in `content`, `<= 4 KB` Pydantic-validated JSON in `structuredContent`, `manusift://` `ResourceLink`s for all bulk data, and `never_guessed: true` structured escalations on ambiguity.

---

## MCP Tool Surface (15/15 Active — 15-Tool Ceiling)

All domain diversity lives behind pluggable adapters discovered on demand via `adapter_catalog` (exact **15-tool hard ceiling**, `<4.5k` schema tokens across all 15 tools). Full wire schemas, all **7 active `manusift://` Resource Templates**, and the air-gapped `manusift-mcp replay --offline` CLI are specified in [`docs/MCP_CONTRACT.md`](docs/MCP_CONTRACT.md).

### Phase 1 Spine (Tools #1–#12 — Active)

| # | Tool | Phase | Mode | Deterministic Offload |
| :-: | :--- | :--- | :--- | :--- |
| 1 | `paper_ingest` | Ingest | Sync / Async | Source-first ingest (PDF, arXiv `.tar.gz`/`.tex` LaTeX, PMC/bioRxiv/eLife JATS XML, companion XLSX/CSV/PDF) into SHA-256 CAS + SQLite WAL + FTS5 with mandatory `pdf_hidden_prompt_injection` preflight. |
| 2 | `bundle_inspect` | Ingest | Sync `<20ms` | Zero-reparse (`parse_calls=0`) outline, metadata, table/figure/equation inventories, extracted artifact/DAS links, and coverage/truncation honesty flags. |
| 3 | `bundle_query` | Ingest | Sync / Worker | Zero-reparse FTS5/regex search, paginated table slices, equation AST lookup, page/panel crop PNGs, vector/raster curve series, and bounded `sci_data` inspection (`.csv.gz`/`.npy`/`.npz`/`.mat`/`.parquet`/`.h5`) with `ResourceLink`s when >50 rows or binary. |
| 4 | `claims_extract` | IR | Sync / Worker | Deterministically extract & anchor `ClaimAndTargetGraph` (target table cells w/ half-ULP precision, equations, figure series, stat triples, `SourceAnchor` coordinates). |
| 5 | `artifacts_resolve` | Resolve | Sync / Async | 18-registry polite-pool & FAIR Signposting resolver (GitHub/GitLab/HF/Zenodo/Dataverse/OSF/Dryad/Figshare/DOI/SWHID/GEO/PDB/ICPSR/RRID); classifies licenses, liveness, and blocks NDA/restricted gates (`E_POLICY_NDA_REQUIRED` `BlockerCertificate`). |
| 6 | `env_plan` | Audit / Env | Sync `<500ms` | Static `repo_audit` (AST import union, hardcoded path/`setwd()` scanner, `.ipynb` execution-order/hidden-state check, CLI/config index, paper-vs-code `SpecVsCodeDiff`), host hardware/CUDA & sandbox probe, 7-ecosystem publication-date time-travel policy, and auto-smoke planner. |
| 7 | `run_execute` | Exec | Async Task | Managed, cross-OS `--network=none` sandbox (Podman+gVisor / WSL2 / Lima / Apptainer; native Windows forbidden), or budget-gated remote HPC/GPU (`hpc_slurm` Slurm+Apptainer `.sif` & `hpc_ssh_gpu` with `E_POLICY_BUDGET_EXCEEDED` escalation) execution with stdout-immune loopback TCP IPC, auto-smoke budget extrapolator, CAS log compaction, and retry circuit breaker. |
| 8 | `job_inspect` | Ops | Sync / Poll | Poll job progress, CPU/RAM/VRAM telemetry, **14-class deterministic error diagnosis & retry-loop circuit breaker**, and cursor-paginated log tails. |
| 9 | `job_cancel` | Ops | Sync | Cleanly terminate running process trees (Win32 Job Object `KILL_ON_JOB_CLOSE` / POSIX PGID kill), capture partial receipts, and release locks/GPU. |
| 10 | `verify_run` | Verify | Sync / Async | Dispatch pluggable verifiers: `table_numeric_diff` (key-aligned half-ULP/tolerance diff), pure-stdlib `stat_recompute` (`t`/`F`/`chi2`/`z`/`r`/OR/HR/CI/GRIM/GRIMMER/DEBIT/SPRITE), `doc_stats`, `xlsx_eval`, `bio_reagents`, `pdf_security`, `log_diagnose`, `equation_symbolic_dim` (SymPy+Pint), `formal_proof_check` (Lean 4/Coq/Isabelle), `curve_visual_diff` (DTW/RMSE/Fréchet/SSIM/pHash), and `wetlab_protocol_lint` (`wetlab_static_lint_only`: Autoprotocol/LabOP/Protocols.io/prose, Pint stoichiometry, instrument bounds, RRID/ICLAC, ARRIVE/MDAR/CONSORT). |
| 11 | `ledger_report` | Report | Sync `<50ms` | Deterministically compute L0–L5 level, `BlockerCertificate` for unreachable levels, ACM v1.1 badges, gap attribution (`author_artifact` \| `environment` \| `policy_gate` \| `compute_budget`), SQLite `ProvenanceGraph` claim lineage (`claim_id`) & artifact impact (`impact_node_id`), and immutable receipt (`manusift://graph/{graph_id}/claims`). |
| 12 | `adapter_catalog` | Meta | Sync `<5ms` | Progressive discovery of registered domain adapters (`resolver`, `env_builder`, `runner`, `verifier`, `exporter`, `forensic_detector` — incl. active `wetlab_protocol_lint`, `hpc_slurm_apptainer`, `hpc_ssh_gpu`, `provenance_graph`, `offline_replay`) and on-demand schema inspection without tool-bloat. |

### Phase 2 Expansion (Tools #13–#15 — Active, Exact 15-Tool Hard Ceiling)

| # | Tool | Phase | Deterministic Offload |
| :-: | :--- | :---: | :--- |
| 13 | `artifacts_fetch` | Phase 2 (Active) | Allowlisted HTTPS streaming download into CAS with SSRF IP guard, NDA/ICPSR gate, SHA-256 verification, zip-slip/bomb-safe unpack, and pure-bytes pickle protocol 0..5 opcode scanning. |
| 14 | `env_build` | Phase 2 (Active) | Publication-date time-travel lockfile & recipe builder (`uv --exclude-newer`, Posit P3M, `pixi`, `renv`, Julia, `elan`/`lake`, Guix, Nix, OCI `Dockerfile`, `Apptainer.def`, SBOM) emitting content-addressed `env_digest`. |
| 15 | `cas_export` | Phase 2 (Active) | Strict path-jailed export of CAS artifacts, lockfiles, OCI/Apptainer container recipes, **RO-Crate 1.1** JSON-LD crates, and **IEEE 2791 BCO** skeletons (paired with live `manusift://ledger/{ledger_id}/rocrate`). |

---

## Quickstart & MCP Client Configuration

### 1. Install Workspace Dependencies

Requires **Python 3.12+** and **`uv`**:

```powershell
uv sync --all-packages --extra dev
```

### 2. Run Over `stdio` (Default — Local Harnesses)

#### Claude Code (`.mcp.json`)

```json
{
  "mcpServers": {
    "manusift": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/ManuSift", "--no-sync", "manusift-mcp"],
      "env": {
        "MANUSIFT_WORKSPACE": "/path/to/ManuSift/.manusift_repro"
      }
    }
  }
}
```

#### Cursor (`.cursor/mcp.json`)

```json
{
  "mcpServers": {
    "manusift": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/ManuSift", "--no-sync", "manusift-mcp", "--transport", "stdio"],
      "env": {
        "MANUSIFT_WORKSPACE": "/path/to/ManuSift/.manusift_repro"
      }
    }
  }
}
```

#### Codex CLI (`~/.codex/config.toml`)

```toml
[mcp_servers.manusift]
command = "uv"
args = ["run", "--directory", "/path/to/ManuSift", "--no-sync", "manusift-mcp"]

[mcp_servers.manusift.env]
MANUSIFT_WORKSPACE = "/path/to/ManuSift/.manusift_repro"
```

### 3. Run Over Streamable HTTP (Shared Workstation / Remote GPU)

```powershell
uv run --no-sync manusift-mcp --transport streamable-http --host 127.0.0.1 --port 18765
```

### 4. Air-Gapped Offline RO-Crate / BCO Replay Verification (L5 CLI)

Cryptographically verify an exported RO-Crate 1.1 & IEEE 2791 BCO bundle 100% offline (exits `0` iff `status == "verified_intact"`, else `2`):

```powershell
uv run --no-sync manusift-mcp replay --offline --crate ./exports/study_crate [--output replay_report.json] [--no-verify-bco] [--strict-extra]
```

---

## Verification & Guardrails

ManuSift enforces **10 automated AST architecture rules (`MS001`–`MS010`)**, documentation sync, fresh-subprocess zero-heavy-import checks, and cross-platform (`ubuntu-latest` + `windows-latest`) `pytest` runs:

```powershell
# Ruff lint & format check
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .

# Architecture & Boundary AST Linter (MS001-MS010)
uv run --no-sync python scripts/lint/check_architecture.py

# Documentation & workspace sync check
uv run --no-sync python scripts/lint/check_docs_sync.py

# Lockfile check & full test suite
uv lock --check
uv run --no-sync pytest -v
```

---

## Documentation Index

| Document | Purpose |
| :--- | :--- |
| [`AGENTS.md`](AGENTS.md) | Root AI agent handbook, pre-flight reading order, 10 laws, and verification commands. |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | Setup, branching, conventional commits, ADR policy, CI matrix, and security reporting. |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | 4-layer acyclic DAG across 5 workspace members (`L0`/`L1`/`L2a`/`L2b`/`L3`), Canonical IR, sandbox runner, and worker IPC. |
| [`docs/MCP_CONTRACT.md`](docs/MCP_CONTRACT.md) | 15/15 active composable tool specs (15-tool ceiling), 7 `manusift://` Resource Templates, offline replay CLI, Fail-Closed Escalation schema, 14 failure classes. |
| [`docs/AGENT_GUIDELINES.md`](docs/AGENT_GUIDELINES.md) | Code placement rules, 7-Gate Filter, MS001–MS010 Bad-vs-Good examples, tool/verifier SOPs. |
| [`docs/GUARDRAILS_AND_CI.md`](docs/GUARDRAILS_AND_CI.md) | Complete `MS001`–`MS010` rulebook mapped 1:1 to real historical postmortems & CI gates. |
| [`docs/ROADMAP.md`](docs/ROADMAP.md) | Ceiling-Bounded 100% Coverage (`L0`–`L5`), 6 domain toolchains, ROI `M01`–`M15`, Phase 0–3 milestones. |
| [`docs/PROGRESS.md`](docs/PROGRESS.md) | Living implementation tracker and verification log for `feat/repro-mcp-v0.4`. |
| [`docs/adr/README.md`](docs/adr/README.md) | Architectural Decision Records (`ADR-0001` through `ADR-0004`). |

---

## License

Released under the [MIT License](LICENSE).
