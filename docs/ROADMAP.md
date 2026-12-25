# ManuSift v0.4 — Cross-Domain Roadmap & Prioritization

> **Strategic Thesis:** Literal 100% end-to-end re-execution of every published paper across every scientific discipline is physically, legally, and informationally impossible. **Ceiling-Bounded 100% Coverage** is completely achievable — and by eliminating the **50%–85% mechanical friction** dominating paper reproduction, ManuSift v0.4 cuts external agent token waste by **60%–85%** while deterministically certifying every paper up to its true epistemic ceiling.

---

## 1. Ceiling-Bounded 100% Reproducibility Coverage & The 5 Hard Walls

### 1.1 The Five Irreducible Hard Walls

Empirical cross-disciplinary audits prove five boundaries that neither code nor frontier AI agents can bypass:

1. **Information Opacity Wall:** Undisclosed datasets, closed model weights/drifting APIs, and underspecified prose (Raff 2019: human ML experts reproduce at most **63.5%** from paper prose alone; Gabelica et al. 2022: **93%** of *"data available upon request"* statements yield no data; Errington et al. 2021 RP:CB: only **2.1%** [4/193] of preclinical cancer experiments had public raw data).
2. **Legal, Ethical & Privacy Wall:** Restricted administrative/financial microdata (2025 *AER* data-using papers: **66.0%** restricted) and IRB/HIPAA/GDPR clinical Individual Participant Data (Naudet et al. *BMJ* 2018: only **46%** usable IPD obtained even under mandatory sharing journals).
3. **Compute & Economic Wall:** Multi-million-dollar foundation-model pretraining ($>10^{24}$ FLOPs) and exascale CFD/molecular-dynamics clusters unavailable locally.
4. **Physical, Wet-Lab & Clinical Reality Wall:** Living biological systems, batch-to-batch reagent drift, and tacit bench craft (RP:CB: **0%** of 193 cancer biology experiments had complete executable protocols without author contact; Bandrowski et al.: only **10%–30%** of antibodies are uniquely identifiable without RRIDs).
5. **Commercial EDA, Foundry PDK & Hardware Wall:** NDA-locked foundry PDKs (<28nm), proprietary solver licenses (Stata, VASP, MATLAB, Cadence, Synopsys, Ansys), and the physical robotics Sim-to-Real gap.

### 1.2 Operational Definition of "100% Cross-Domain Coverage"

Every scientific paper $P$ in any discipline has an objective, deterministically computable **Epistemic Ceiling** $L_{\max}(P) \in \{L0, L1, L2, L3, L4, L5\}$. ManuSift defines cross-domain completeness as:

$$\text{Ceiling-Bounded Coverage}(P) \;=\; \mathbb{I}\!\left[\,L_{\text{achieved}}(P) = L_{\max}(P)\,\right] \;+\; \text{BlockerCertificate}\!\left(L_{\max}(P) \to L_5\right)$$

Whenever a paper cannot reach $L_5$, ManuSift deterministically reaches $L_{\max}(P)$ and emits a machine-verifiable **`BlockerCertificate`** detailing the exact irreducible wall, eliminating blind agent retries, $2.59+ runaway error loops (CORE-Bench), and hallucinated completion claims.

---

## 2. The 6-Tier Reproducibility Coverage Model (`L0` -> `L5`)

| Level | Name | Applicable Papers | Deterministic Verification Performed by ManuSift | Primary Output | Achievable Coverage |
| :---: | :--- | :--- | :--- | :--- | :---: |
| **L0** | **Epistemic Audit & Feasibility Triage** | **100% of all papers** in every discipline | Source-first ingest (PDF/LaTeX/JATS), claim/table/equation/URL/RRID extraction, archive recovery (DOI/Zenodo/SWHID), hardware/license/NDA gate detection, exact $L_{\max}(P)$ computation | `PaperBundle` + `BlockerCertificate` | **100%** |
| **L1** | **Internal Math, Stat & Forensic Consistency** | **All quantitative, empirical & theoretical papers** (zero code/data required) | Pure-stdlib `stat_recompute` (`t`/`F`/`chi2`/`z`/`r`/OR/HR/CI/GRIM/GRIMMER/DEBIT/SPRITE/Carlisle), `xlsx_eval`, SymPy/Pint algebra & units, `bio_reagents` (ICLAC/primers/RRID), figure-table parity, `pdf_security` | `VerificationLedger` (L1 static checks) | **95%–100%** of quantitative papers |
| **L2** | **Artifact Provenance, Hermetic Build & Schema Dry-Run** | All papers with code, workflows, RTL, or formal proofs (even with NDA-gated data) | Pinned fetch (DOI/SWHID), static `repo_audit` (AST imports, hardcoded paths/`setwd()`, `.ipynb` order), publication-date time-travel lockfile solve (`uv --exclude-newer`, Posit P3M, `pixi`, `renv`, `elan`, Guix/Nix), synthetic-schema dry-run | `ArtifactAndEnvSpec` + `env_digest` (ACM *Available + Functional*) | **85%–95%** of code-bearing papers |
| **L3** | **Proxy, Downscaled & Sub-Component Reproduction** | Compute-constrained ML/HPC/CFD or weights-only papers | Bounded smoke run (1-epoch/small-grid), public-checkpoint evaluation, subset tables, analytical limiting cases, explicit compute extrapolation bounds | Scoped `VerificationLedger` (with extrapolation receipt) | **75%–90%** of compute-bounded papers |
| **L4** | **Full Computational / Formal Reproduction** | Open-code, open-data, bounded-compute papers & mechanized proofs | Air-gapped (`--network=none`) full re-execution or kernel proof check (Lean 4/Coq/Isabelle zero `sorry`/custom axioms), verified under domain-calibrated tolerances (half-ULP, multi-seed CI, DFT $\Delta$-gauge, curve DTW/RMSE, ranking monotonicity) | Full `VerificationLedger` (ACM *Results Reproduced*) | **85%–95%** where $L_{\max} \ge L4$ |
| **L5** | **Enclave, Cloud-Lab & Physical Handoff** | Restricted econ/clinical microdata, wet-lab biology, fabricated silicon, physical robotics | Standards-compliant packaging for third-party attestation/execution: **RO-Crate 1.1**, **IEEE 2791 BCO** (CASCAD/FSRDC, Vivli/YODA, Autoprotocol/LabOP, SkyWater/OpenROAD) | Offline replay crate / enclave attestation bundle | **100%** handoff-ready |

---

## 3. Six Scientific Domain Toolchains & Calibrated Verification Standards

| Scientific Domain | Primary Artifacts & Standards | Mechanical Runtime Toolchains | Calibrated Verification Criteria |
| :--- | :--- | :--- | :--- |
| **1. CS / AI / ML / Systems** | Git, PyTorch/JAX/C++/Rust, HuggingFace weights/datasets, CUDA | `uv --exclude-newer`, Rootless Podman+gVisor, Windows WSL2, Slurm+Apptainer | Multi-seed mean ± SD/CI bands, deterministic eval exact-match, pairwise method ranking monotonicity |
| **2. Mathematics / TCS / Formal Methods** | arXiv `.tex`, Lean 4 / Coq (Rocq) / Isabelle, CAS notebooks | `elan`/`lake build`, `coqchk`, Isabelle, SymPy, SageMath, Z3 | Kernel zero `sorry`/`Admitted` & axiom audit; symbolic simplification + randomized counterexample fuzzing for informal proofs |
| **3. Physics / Astronomy / Chemistry / Materials** | LAMMPS/GROMACS/QE/OpenFOAM decks, FITS/HDF5/CIF/NetCDF | Apptainer, REANA, AiiDA, Pint, Astropy, Materials Project API | DFT $\Delta$-gauge, ensemble error-bar overlap, dimensional/conservation laws, curve/spectrum RMSE & DTW |
| **4. Biomedicine / Bioinformatics / Clinical / Wet-Lab** | GEO/SRA/PDB, Nextflow/Snakemake, R/Bioconductor, Protocols.io, Autoprotocol | BioContainers/Bioconda, Posit P3M, `lifelines`, ICLAC/RRID (`packs/bio`) | Pipeline DAG parity & rank overlap; exact clinical HR/OR/KM/Carlisle recomputation; wet-lab stoichiometric/RRID static lint |
| **5. Economics / Social Sciences / Psychology** | openICPSR, Harvard Dataverse (UNF fingerprints), OSF, Stata `.do`/R | Posit P3M CRAN snapshots, AST `setwd()` virtualization, BYO-Stata container mount | Half-ULP exact table matching (coefficients, SEs, $N$, significance stars); synthetic-schema dry-run for NDA microdata |
| **6. Engineering / Hardware / EDA / Robotics** | Verilog/SystemVerilog/SPICE/FEM, SkyWater `sky130`, ROS 2 MCAP/MuJoCo | Verilator, OpenROAD, ngspice, FEniCS, MuJoCo | Cycle-accurate waveform testbench pass, SPICE/FEM convergence bounds, sim trajectory/success rate (explicit Sim-to-Real ceiling tag) |

---

## 4. ROI-Scored Module Prioritization Matrix (`M01`–`M15`)

Modules are ranked using the empirical ROI formula:

$$\text{ROI Score} = \frac{0.30 \cdot A + 0.30 \cdot B + 0.40 \cdot C}{0.5 + 0.15 \cdot D}$$

where **(A)** Cross-Domain Universality, **(B)** Token/Turn Savings, **(C)** Failure-Rate Reduction, and **(D)** Engineering Complexity are each scored `1`–`5`.

| Rank | ID | Mechanical MCP Module | A | B | C | D | ROI Score | Target Tier / Phase | Existing `D:\ManuSift` Synergy |
| :-: | :---: | :--- | :-: | :-: | :-: | :-: | :-: | :--- | :--- |
| **1** | **M01** | **CAS-Backed Log Compactor & Telemetry Runner** *(loopback TCP IPC, NaN/OOM/stall watchdogs, artifact diff, step-hash cache)* | 5 | 5 | 5 | 2.0 | **6.25** | Tier 0 — **Phase 1** | `worker_manager.py`, `cas.py`, `runtime_cache.py` |
| **2** | **M05** | **14-Class Failure Classifier, Trace Slicer & Retry Circuit Breaker** | 5 | 4 | 4 | 1.5 | **5.93** | Tier 0 — **Phase 1** | `path_utils.format_worker_stderr_tail` |
| **3** | **M03** | **Deterministic Result Harvester, Key-Aligned Table Differ & Stat Verifier** | 5 | 4 | 5 | 2.0 | **5.88** | Tier 0 — **Phase 1** | **Very High** (`stats_algo`, `stat_*`, `source_data_consistency`, `xlsx_eval`) |
| **4** | **M04** | **Static Repo, Notebook & Portability Auditor (`repo_audit`)** *(AST import union, hardcoded paths/`setwd()`, `.ipynb` order, CLI/config index)* | 5 | 4 | 5 | 2.0 | **5.88** | Tier 0 — **Phase 1** | Extends `folder_scanner.py` |
| **5** | **M02** | **Structured PDF / LaTeX / Table / Claim Extractor** | 5 | 5 | 4 | 2.0 | **5.75** | Tier 0 — **Phase 1/2** | **Very High** (`ingest/pdf`, `pdf_tables`, `xlsx`, `table_coords`) |
| **6** | **M06** | **Artifact Discovery, Link Harvester & Availability Fast-Fail** | 5 | 4 | 4 | 2.0 | **5.38** | Tier 1 — **Phase 1/2** | `data_availability_concern`, `supplementary`, `online_enrichment` |
| **7** | **M09** | **Host Hardware Probe & Env Preflight Compatibility Checker** | 4 | 4 | 5 | 2.5 | **5.03** | Tier 1 — **Phase 1** | New pure-Python probe inside `env_plan` |
| **8** | **M08** | **Immutable Reproducibility Receipt & Replay Bundler** | 5 | 3 | 3 | 1.5 | **4.97** | Tier 1 — **Phase 1/3** | `contracts.py`, `evidence_coverage.py` |
| **9** | **M07** | **Resumable Data Fetcher, Path Mounter & Schema/Leakage Guard** | 5 | 4 | 4 | 2.5 | **4.91** | Tier 1 — **Phase 2** | `cas.py`, `path_utils.py`, `normalize.py` |
| **10** | **M10** | **Paper-to-Code Spec Reconciler (`SpecVsCodeDiff`)** | 4 | 4 | 4 | 3.0 | **4.21** | Tier 1 — **Phase 1/2** | Bridges M02 + M04 |
| **11** | **M11** | **Isolated Multi-Ecosystem Time-Travel Env Provisioner** *(`uv --exclude-newer`, P3M, `pixi`, `renv`, `elan`, Guix/Nix, OCI/SIF)* | 4 | 5 | 5 | 4.5 | **4.00** | Tier 2 — **Phase 2** | New `packages/manusift-sandbox` |
| **12** | **M12** | **Auto-Smoke-Test & Compute Budget Extrapolator** | 3 | 4 | 4 | 3.0 | **3.89** | Tier 2 — **Phase 2** | Extends M01 + M04 |
| **13** | **M13** | **Deterministic Visual / Figure Diff & Chart Digitizer** | 4 | 3 | 3 | 3.5 | **3.22** | Tier 2 — **Phase 2** | **High** (`panel_segmentation`, `pdf_vector_curve`, `chart_data_extract`) |
| **14** | **M14** | **Known-API-Breakage Static Rulebook** *(NumPy 2.0, PyTorch 2.6 `weights_only`, R 4.x)* | 3 | 3 | 3 | 3.0 | **3.16** | Tier 2 — **Phase 2/3** | Curated lookup inside failure classifier |
| **15** | **M15** | **Multi-Language Binary/Container Builder (C++/CUDA/Fortran)** | 2 | 4 | 4 | 5.0 | **2.72** | Tier 3 — **Phase 3** | Delegated to container templates + Harness |

---

## 5. Multi-Phase Delivery Milestones & Exit Criteria

### Phase 0 — Foundation, Governance & Boundary Hygiene (Week 1)
- **Deliverables:** Enterprise governance docs (`AGENTS.md`, `CONTRIBUTING.md`, `docs/*`, `ADR-0001`–`0004`); 10-rule AST linter (`scripts/lint/check_architecture.py`) & docs-sync check (`scripts/lint/check_docs_sync.py`); cross-platform CI matrix (`ubuntu-latest` + `windows-latest`); extract pure-stdlib Layer 0 `packages/manusift-primitives` (`path_utils`, `table_coords`, `stats_math`, `cas`, `coverage`, `escalation`, `schemas`); eliminate eager `cv2` import in `manusift_core/__init__.py` (`engine.py:28`); add `figure_mode="reproduction"` in `ingest/pdf.py`; directly retire and delete `apps/desktop`, OpenAPI `contracts/`, and `benchmarks/` from the v0.4 workspace.
- **Exit Criteria:** `ruff`, `check_architecture.py` (`MS001`–`MS010`), `check_docs_sync.py`, fresh-subprocess L0 purity check, and all existing regression tests pass on both Ubuntu and Windows.

### Phase 1 — MVP v1 Spine: 12 Composable MCP Tools & Safe IR (Weeks 2–4)
- **Deliverables:**
  - Layer 2 `packages/manusift-runtime`: SQLite WAL + FTS5 + JSON CAS IR (retiring `parsed_doc.pkl`, `MS004`), stdout-immune loopback TCP worker supervisor, Win32 Job Object / cgroups cleanup, CAS log compactor (`<=4KB`), 14-class failure classifier & `repeat_count >= 2` circuit breaker (**M01, M05**).
  - Layer 3 `apps/mcp-server`: Thin MCP server (`stdio` + Streamable HTTP, `<250ms` boot, `<45MB` RSS) shipping all **12 MVP v1 tools** (`paper_ingest`, `bundle_inspect`, `bundle_query`, `claims_extract`, `artifacts_resolve`, `env_plan`, `run_execute`, `job_inspect`, `job_cancel`, `verify_run`, `ledger_report`, `adapter_catalog`) + `manusift://` Resource Templates + Fail-Closed Escalation (`never_guessed: true`).
  - Core MVP v1 extraction & verification upgrades (**M02, M03, M04, M06, M08, M09, M10**): static `repo_audit` + host hardware/CUDA probe, key-aligned half-ULP `table_numeric_diff`, pure-stdlib `stat_recompute`, `xlsx_eval`, `bio_reagents`, mandatory `pdf_hidden_prompt_injection` preflight.
  - Directly retire and remove legacy `apps/backend` and the 36 Tier C forensic-only v0.3.2 detector specs (shedding `imagehash`/`scikit-image` from default installs), while preserving `entry_points("manusift_core.detectors")` metadata discovery in `adapter_catalog` for optional future domain plugins.
- **Exit Criteria:** Plug-and-play operation with Claude Code, Codex CLI, and Cursor; **L0–L1 100% coverage**; `parse_calls = 0` on repeat queries; `<250ms` boot & `<45MB` RSS verified in CI; **60%–85%** token reduction on end-to-end paper inspection and log telemetry benchmarks.

### Phase 2 — Time-Travel Environments, Air-Gapped Sandbox & Source-First LaTeX/JATS (Weeks 5–8)
- **Deliverables:**
  - Activate the final **+3 MCP tools** reaching the exact **15-tool hard ceiling** (`artifacts_fetch`, `env_build`, `cas_export`).
  - Source-first Tier-0 ingestion: arXiv `.tar.gz` LaTeX (`LaTeXML`/`TexSoup`), PMC JATS XML (`lxml`), IBM Docling CPU default, Parquet/HDF5/NPZ/RDS readers, SymPy+Pint `equation_symbolic_dim`, axis-calibrated vector/raster `curve_visual_diff` (**M02, M13**).
  - 18-registry polite-pool resolver & allowlisted CAS fetcher with zip-slip/bomb & `picklescan` guards (**M06, M07**).
  - `packages/manusift-sandbox`: date-anchored time-travel builders (`uv --exclude-newer`, Posit P3M, `pixi`, `renv`, `elan`/`lake`, Guix/Nix) and `--network=none` sandboxes (Linux Podman+gVisor, Windows WSL2, macOS Lima) + `formal_proof_check` (Lean 4/Coq/Isabelle) + auto-smoke-test compute extrapolation (**M11, M12**).
- **Exit Criteria:** End-to-end **L2–L4** deterministic computational & formal reproduction verified across Python, R, and Lean 4 fixtures under `--network=none`.

### Phase 3 — Provenance Graph, Remote HPC/GPU & L5 Handoff (Weeks 9–12+)
- **Deliverables:** Complete `Claim -> Target -> Execution -> Verification` provenance graph queries; Slurm + Apptainer `.sif` and SSH GPU remote offload backends; `wetlab_protocol_lint` (Autoprotocol/LabOP + SciCrunch RRID/Cellosaurus/PubChem); offline air-gapped **RO-Crate 1.1 / IEEE 2791 BCO** replay verification (`manusift-mcp replay --offline`); optional lightweight read-only CAS web viewer.
- **Exit Criteria:** Ceiling-Bounded 100% Coverage (`L0`–`L5`) closed end-to-end with offline cryptographic replay receipts.

---

## 6. Explicit Anti-Scope (What ManuSift v0.4 Will NEVER Build)

- **No internal generative LLM loops, summarizers, or auto-fix sub-agents** (`MS006`, [`ADR-0004`](adr/0004-zero-hidden-llm-and-fail-closed-escalation.md)).
- **No autonomous source-code rewriting or algorithmic porting** (irreducibly cognitive work belonging to the external Agent Harness).
- **No silent heuristic guessing** on ambiguous units, competing git branches, conflicting hyperparameters, or borderline stochastic drift (`never_guessed: true`).
- **No unconstrained web browsing, account creation, CAPTCHA solving, or paywall/NDA bypass** (strictly polite scholarly APIs and explicit `E_POLICY_NDA_REQUIRED` / `BlockerCertificate` reporting).
- **No tool-surface sprawl beyond the 15-tool hard ceiling** (all domain expansion uses pluggable adapters via `adapter_catalog`).
- **No native host execution of untrusted third-party research code on Windows** (must route to WSL2 Linux container sandbox).
