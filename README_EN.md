<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/manusift-wordmark-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/manusift-wordmark-light.svg" />
  <img alt="ManuSift" src="assets/manusift-wordmark-light.svg" width="340" />
</picture>

<p>
  <strong>Deterministic Paper-Reproduction MCP Server</strong><br />
  Offload 100% mechanical, zero-decision paper-reproduction plumbing from external AI coding harnesses
</p>

<p>
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-0f766e?style=flat-square" /></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" />
  <img alt="MCP Protocol" src="https://img.shields.io/badge/MCP-stdio%20%7C%20Streamable%20HTTP-0f766e?style=flat-square" />
  <img alt="15 Tools · 1,655 Schema Tokens" src="https://img.shields.io/badge/MCP_Tools-15_Tools_%C2%B7_1655_Tokens-17557a?style=flat-square" />
  <img alt="Zero Hidden LLM" src="https://img.shields.io/badge/Zero_Hidden_LLM-CI_Enforced-b45309?style=flat-square" />
  <img alt="Platform: Windows | Linux | macOS" src="https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-475569?style=flat-square" />
</p>

<p>
  <a href="README.md">简体中文</a> · <strong>English</strong>
</p>

<p>
  <a href="#what-it-is">What It Is</a> ·
  <a href="#installation">Installation</a> ·
  <a href="#usage">Usage</a> ·
  <a href="#tools--capabilities">Tools &amp; Capabilities</a> ·
  <a href="#documentation">Documentation</a>
</p>

</div>

---

## What It Is

**ManuSift** is a local-first, **deterministic Model Context Protocol (MCP) server** built for external AI Agent Harnesses (**Claude Code**, **Cursor**, **Codex CLI**, **OpenHands**, **Antigravity**).

Treat ManuSift like **`rustc` + `cargo` + `pytest` + `jq` + `statcheck` combined** — never like another nested LLM agent:

- **All scientific judgment stays in your outer LLM:** Algorithmic reasoning, code synthesis, and experimental trade-offs remain 100% with the outer model; ManuSift enforces **zero hidden LLM calls** in CI (`MS006`).
- **100% mechanical plumbing offloaded deterministically:** Parse-once SQLite WAL + FTS5 + SHA-256 CAS IR (zero `pickle`); source-first arXiv LaTeX, PMC JATS XML, PDF, and scientific-data ingest; static repo & notebook auditing; publication-date time-travel dependency planning/building; `--network=none` sandbox & budget-gated HPC execution; numeric, statistical, symbolic, formal-proof, visual-curve, and wet-lab verification; and RO-Crate 1.1 offline replay packaging.
- **Fail-closed escalation (`never_guessed: true`):** Whenever units, repo branches, conflicting hyperparameters, NDA gates, or compute budgets are ambiguous, ManuSift stops and emits ranked `candidates[]` and exact `SourceAnchor` evidence (`escalations[]`) — plus machine-verifiable `BlockerCertificate` receipts across tiers `L0`–`L5` for irreducible closed-data, privacy, or physical wet-lab walls.
- **Strict token discipline:** Heavy payloads (PDFs, long tables, raw logs, crops) spill to `manusift://` `ResourceLink`s while tool responses stay compact (`content <= 400 tokens`, `structuredContent <= 4 KB`).

| Measured Benchmark (Real arXiv / PMC / GitHub Corpus) | Observed Value |
| :--- | :--- |
| MCP surface | **15 composable tools** (hard ceiling: 15) · **7 `manusift://` resource templates** · **26 pluggable adapters** |
| Tool schema footprint | **1,655 tokens** across all 15 tools |
| Wire token compression vs. bare harness | **91.30%** (Dev) / **92.16%** (Sealed Holdout) |
| L3 MCP control-plane cold boot | **~2 ms** (zero heavy imports; 5-layer subprocess isolation verified) |
| Cross-OS verification & architecture gates | **467/467 `pytest`** (Ubuntu + Windows) · **0 `MS001`–`MS010` violations** |

---

## Installation

### Prerequisites

- **Python 3.11+** (CI-verified on **Python 3.12**)
- **[`uv`](https://docs.astral.sh/uv/)** package manager

### 1. Clone and Sync (Recommended End-User Install)

```bash
git clone https://github.com/WuP1ao0/ManuSift.git
cd ManuSift
uv sync --all-packages
```

> Why `--all-packages`: ManuSift enforces a 4-layer acyclic workspace so the `manusift-mcp` control plane boots in ~2 ms with zero heavy imports, while spawning isolated child workers backed by `manusift-core` on demand. `uv sync --all-packages` installs all 5 runtime layers cleanly without dev/test extras.
>
> For contributors running tests and linters locally, use `uv sync --all-packages --extra dev`.

### 2. Verify Installation

```bash
uv run --no-sync manusift-mcp --help
```

You should see `ManuSift v0.4 Deterministic Paper-Reproduction MCP Server.`

---

## Usage

### 1. Connect an MCP Client (`stdio` — Default)

Replace `/path/to/ManuSift` with your absolute local clone path (`MANUSIFT_WORKSPACE` stores the CAS + SQLite state and defaults to `.manusift_cas`):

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
      "args": [
        "run",
        "--directory",
        "/path/to/ManuSift",
        "--no-sync",
        "manusift-mcp",
        "--transport",
        "stdio"
      ],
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

### 2. Shared Workstation / Remote GPU (Streamable HTTP)

```bash
uv run --no-sync manusift-mcp --transport streamable-http --host 127.0.0.1 --port 18765
```

Common CLI flags: `--workspace <DIR>` (CAS/SQLite directory), `--log-level {DEBUG,INFO,WARNING,ERROR,CRITICAL}` (`stderr` only — never pollutes `stdio` JSON-RPC framing).

### 3. Typical End-to-End Reproduction Loop

Once connected, an outer harness drives ManuSift through a parse-once loop:

1. **Ingest & Query:** `paper_ingest(path="paper.tar.gz")` caches the paper once → `bundle_inspect(bundle_id=...)` / `bundle_query(bundle_id=..., mode="table_slice"|"search"|"crop")` / `claims_extract(bundle_id=...)` retrieve anchored tables, equations, and target claims with `parse_calls = 0`.
2. **Resolve & Fetch External Artifacts:** `artifacts_resolve(bundle_id=...)` checks 18 scientific registries, FAIR Signposting, licenses, and NDA gates → `artifacts_fetch(url_or_ref=...)` streams verified artifacts into CAS.
3. **Audit & Build Environment:** `env_plan(repo_path=..., bundle_id=...)` audits AST imports, hardcoded paths, notebook execution order, and paper-vs-code hyperparameters → `env_build(repo_path=..., pub_date=...)` generates publication-date time-travel lockfiles, container recipes, and SBOMs.
4. **Execute & Diagnose:** `run_execute(command=..., cwd=..., sandbox_mode=...)` runs in a `--network=none` sandbox or budget-gated HPC runner → `job_inspect(job_id=...)` returns compacted logs plus 14-class failure attribution (`job_cancel` cleanly kills process trees).
5. **Verify & Export:** `verify_run(adapter="table_numeric_diff"|"stat_recompute"|"equation_symbolic_dim"|...)` checks objective fidelity → `ledger_report(bundle_id=...)` computes L0–L5 tier, provenance lineage, and `BlockerCertificate` → `cas_export(dest_rel_path=..., export_format="rocrate")` exports an auditable bundle.

### 4. Air-Gapped Offline Replay CLI (L5)

Cryptographically verify an exported **RO-Crate 1.1 / IEEE 2791 BCO** bundle 100% offline (exits `0` iff verified intact, else `2`):

```bash
uv run --no-sync manusift-mcp replay --offline --crate ./exports/study_crate [--output replay_report.json] [--no-verify-bco] [--strict-extra]
```

---

## Tools & Capabilities

All functionality is organized into **15 composable tools** (grouped by workflow stage), **7 `manusift://` resource templates**, and **26 discoverable adapters**.

### 1. The 15 MCP Tools (By Workflow Stage)

#### Ingest & Zero-Reparse Query

| Tool | Key Parameters | Deterministic Offload |
| :--- | :--- | :--- |
| `paper_ingest` | `path`, `jats_path`, `companion_paths`, `figure_mode` | Source-first ingest (arXiv `.tar.gz`/`.tex` LaTeX, PMC/bioRxiv/eLife JATS XML, PDF, companion spreadsheets) into SHA-256 CAS + SQLite WAL + FTS5 with mandatory hidden prompt-injection preflight. |
| `bundle_inspect` | `bundle_id` | Zero-reparse (`parse_calls=0`) manifest, outline, table/figure/equation inventories, extracted artifact links, and coverage/truncation flags. |
| `bundle_query` | `bundle_id`, `mode`, `query`, `table_id`, `page_0idx`, `file_path` | FTS5/regex search, paginated table slices, equation lookup, page/panel crop PNGs, vector curve extraction, and bounded scientific-data previews (`.csv.gz`/`.npy`/`.npz`/`.mat`/`.parquet`/`.h5`). |
| `claims_extract` | `bundle_id`, `table_ids`, `claim_types` | Deterministically extract and anchor `ClaimAndTargetGraph` (target numeric cells with half-ULP precision, equations, figure series, statistical triples, and `SourceAnchor` coordinates). |

#### Artifact Discovery & Hardened Acquisition

| Tool | Key Parameters | Deterministic Offload |
| :--- | :--- | :--- |
| `artifacts_resolve` | `bundle_id`, `urls_or_ids`, `verify_links` | 18-registry polite-pool & FAIR Signposting resolver (GitHub/GitLab/HF/Zenodo/Dataverse/OSF/Dryad/Figshare/DOI/SWHID/GEO/PDB/ICPSR/RRID); checks liveness/licenses and fail-closes NDA/restricted gates. |
| `artifacts_fetch` | `url_or_ref`, `expected_sha256`, `max_bytes_budget`, `allowed_domains` | Domain-allowlisted streaming download into CAS with SSRF IP protection, SHA-256 verification, zip-slip/bomb-safe unpack, and pure-bytes pickle protocol 0–5 opcode scanning (zero `import pickle`). |

#### Static Repo Audit & Time-Travel Environment Build

| Tool | Key Parameters | Deterministic Offload |
| :--- | :--- | :--- |
| `env_plan` | `repo_path`, `bundle_id`, `pub_date`, `paper_params` | Static repo audit (AST import union, hardcoded path/`setwd()` scanner, `.ipynb` out-of-order/hidden-state check, paper-vs-code `SpecVsCodeDiff`), host hardware/CUDA probe, and 7-ecosystem time-travel policy. |
| `env_build` | `repo_path`, `bundle_id`, `pub_date`, `backend`, `execute_solver` | Publication-date time-travel lockfiles, container recipes, and SBOMs (`uv --exclude-newer`, Posit P3M, `pixi`, `renv`, Julia, `elan`/`lake`, Guix/Nix, OCI `Dockerfile`, `Apptainer.def`) returning content-addressed `env_digest`. |

#### Isolated Execution & Job Control

| Tool | Key Parameters | Deterministic Offload |
| :--- | :--- | :--- |
| `run_execute` | `command`, `cwd`, `sandbox_mode`, `smoke_units`, `hpc_spec` | Cross-OS `--network=none` sandbox execution (Podman+gVisor/Docker/bwrap/WSL2/Lima/Apptainer; native Windows forbidden) or budget-gated remote HPC/GPU (`hpc_slurm` / `hpc_ssh_gpu`), with auto-smoke extrapolation and CAS log compaction. |
| `job_inspect` | `job_id`, `stream`, `cursor`, `tail_lines` | Poll job status, CPU/RAM/VRAM telemetry, cursor-paginated log tails, and **14-class deterministic failure classification & retry circuit breaker**. |
| `job_cancel` | `job_id`, `reason` | Cleanly terminate running process trees (Win32 Job Object / POSIX PGID), record partial receipts, and release locks/GPU. |

#### Deterministic Verification, Provenance & Export

| Tool | Key Parameters | Deterministic Offload |
| :--- | :--- | :--- |
| `verify_run` | `adapter`, `bundle_id`, `run_id`, `claim_id`, `params` | Dispatch 12 deterministic verifiers: key-aligned table tolerance diff, pure-stdlib stat recomputation, spreadsheet formula evaluation, SymPy+Pint symbolic/dimensional check, Lean 4/Coq/Isabelle proof check, DTW/RMSE/SSIM curve diff, wet-lab protocol static lint, bio reagent screen, PDF security scan, log diagnosis, and offline replay check. |
| `ledger_report` | `bundle_id`, `claim_id`, `impact_node_id`, `include_graph` | Compute L0–L5 reproducibility tier, `BlockerCertificate` for unreachable tiers, ACM v1.1 badges, gap attribution, and SQLite `ProvenanceGraph` claim lineage / artifact impact queries. |
| `cas_export` | `dest_rel_path`, `export_format`, `bundle_id`, `sha256` | Strict path-jailed export of CAS artifacts, lockfiles, OCI/Apptainer recipes, **RO-Crate 1.1** JSON-LD bundles, and **IEEE 2791 BCO** skeletons. |
| `adapter_catalog` | `kind`, `adapter_id` | Progressive discovery of all 26 registered adapters and on-demand schema inspection without bloating the primary tool surface. |

### 2. The 7 `manusift://` Read-Only Resource Templates

Bulk artifacts, tables, logs, and provenance graphs are fetched on demand via URI handles instead of bloating chat context:

- `manusift://cas/{sha256}` — Read an immutable content-addressed artifact blob by SHA-256
- `manusift://bundle/{bundle_id}/outline` — Read zero-reparse bundle manifest, outline, tables, links, and coverage
- `manusift://bundle/{bundle_id}/table/{table_id}` — Read paginated zero-reparse table rows and headers
- `manusift://run/{run_id}/logs/{stream}` — Read paginated `stdout` / `stderr` / `combined` log window
- `manusift://ledger/{ledger_id}/report` — Read immutable L0–L5 reproducibility ledger receipt JSON
- `manusift://ledger/{ledger_id}/rocrate` — Read live RO-Crate 1.1 JSON-LD provenance manifest
- `manusift://graph/{graph_id}/claims` — Read deterministic SQLite provenance graph snapshot

### 3. The 26 Pluggable Adapters (via `adapter_catalog`)

| Kind | Count | Registered Adapter IDs |
| :--- | :---: | :--- |
| `verifier` | 12 | `table_numeric_diff`, `stat_recompute`, `doc_stats`, `xlsx_eval`, `equation_symbolic_dim`, `formal_proof_check`, `curve_visual_diff`, `wetlab_protocol_lint`, `bio_reagents`, `pdf_security`, `log_diagnose`, `offline_replay` |
| `resolver` | 7 | `arxiv_latex`, `jats_xml_ingest`, `sci_data_reader`, `doi_links`, `cas_hardened_fetcher`, `local_workspace`, `provenance_graph` |
| `runner` | 4 | `local_managed_subprocess`, `airgapped_container_runner`, `hpc_slurm_apptainer`, `hpc_ssh_gpu` |
| `env_builder` | 2 | `python_repo_audit`, `time_travel_uv_pixi` |
| `exporter` | 1 | `cas_rocrate_exporter` |

---

## Documentation

For the 4-layer acyclic package DAG, full wire schemas, `MS001`–`MS010` AST guardrails, and contributor workflow:

| Document | Purpose |
| :--- | :--- |
| [`docs/MCP_CONTRACT.md`](docs/MCP_CONTRACT.md) | Full 15-tool wire schemas, Fail-Closed Escalation spec, 14 failure classes, and offline replay CLI |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | 4-layer acyclic DAG (`L0`/`L1`/`L2a`/`L2b`/`L3`), Canonical IR, sandbox runners, and TCP worker IPC |
| [`docs/GUARDRAILS_AND_CI.md`](docs/GUARDRAILS_AND_CI.md) | Complete `MS001`–`MS010` AST rulebook and dual-OS CI gates |
| [`docs/ROADMAP.md`](docs/ROADMAP.md) & [`docs/PROGRESS.md`](docs/PROGRESS.md) | L0–L5 coverage model, milestones, and verification log |
| [`AGENTS.md`](AGENTS.md) & [`CONTRIBUTING.md`](CONTRIBUTING.md) | Contributor & AI agent handbook, local verification commands, and commit conventions |
| [`docs/adr/README.md`](docs/adr/README.md) | Architectural Decision Records (`ADR-0001`–`ADR-0004`) |

---

## License

Released under the [MIT License](LICENSE).
