<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/manusift-wordmark-dark.svg" />
  <source media="(prefers-color-scheme: light)" srcset="assets/manusift-wordmark-light.svg" />
  <img alt="ManuSift" src="assets/manusift-wordmark-light.svg" width="340" />
</picture>

<p>
  <strong>确定性论文复现 MCP Server</strong><br />
  为 AI Coding Agent 卸下论文复现中零决策、纯机械的解析、审计、执行与校验工作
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
  <strong>简体中文</strong> · <a href="README_EN.md">English</a>
</p>

<p>
  <a href="#这是什么">这是什么</a> ·
  <a href="#如何安装">如何安装</a> ·
  <a href="#怎么使用">怎么使用</a> ·
  <a href="#提供了什么工具">提供了什么工具</a> ·
  <a href="#深入文档">深入文档</a>
</p>

</div>

---

## 这是什么

**ManuSift** 是一个本地优先的 **确定性论文复现 MCP Server（Model Context Protocol）**，专为外部 AI Agent Harness（**Claude Code**、**Cursor**、**Codex CLI**、**OpenHands**、**Antigravity** 等）设计。

把 ManuSift 当作 **`rustc` + `cargo` + `pytest` + `jq` + `statcheck` 的组合编译器工具链**，而不是再套一层嵌套大模型 Agent：

- **科学判断留在外部模型**：算法理解、代码改写、实验权衡 100% 交由你的外部大模型决定；ManuSift 内部 **零隐藏 LLM 调用**（CI 强制拦截 `MS006`）。
- **机械脏活 100% 确定性卸载**：一次解析、零重复解析（SQLite WAL + FTS5 + SHA-256 CAS，零 `pickle`）；覆盖 arXiv LaTeX / PMC JATS XML / PDF / 科学数据解析、静态仓库与 Notebook 审计、按发表日期锁定的时光机依赖求解、无网沙箱 / HPC 遥测执行、数值/统计/符号/形式化/曲线/湿实验校验，以及 RO-Crate 1.1 离线回放打包。
- **遇歧义绝不瞎猜（Fail-Closed）**：单位、分支、超参冲突或受限数据/预算门禁触发时立即返回带 `never_guessed: true` 与候选证据的结构化上报（`escalations[]`），对客观不可达的闭源/湿实验/隐私墙输出可机验的 `BlockerCertificate`（`L0`–`L5` 分级）。
- **极致上下文压缩**：大文件（PDF、超长表、日志、图像）全部落在 `manusift://` 资源链接中，MCP 控制面仅返回紧凑双通道摘要（`content <= 400 tokens`，`structuredContent <= 4 KB`）。

| 实测指标（真实 arXiv / PMC / GitHub 语料） | 实测结果 |
| :--- | :--- |
| MCP 工具面规模 | **15 个组合工具**（硬上限 15）· **7 个 `manusift://` 资源模板** · **26 个可插拔适配器** |
| 工具 Schema 上下文占用 | **1,655 tokens**（全部 15 个工具） |
| 真实论文复现 Wire Token 压缩率 | **91.30%**（Dev）/ **92.16%**（Sealed Holdout 盲测，对比裸跑） |
| L3 MCP 控制面冷启动耗时 | **~2 ms**（零重型科学库热导入，隔离验证覆盖全部 5 层包） |
| 双平台回归与架构门禁 | **467/467 `pytest`**（Ubuntu + Windows）· **`MS001`–`MS010` 0 违规** |

---

## 如何安装

### 环境要求

- **Python 3.11+**（推荐并由双平台 CI 验证：**Python 3.12**）
- **[`uv`](https://docs.astral.sh/uv/)** 包管理器

### 1. 克隆并安装（推荐用户方式）

```bash
git clone https://github.com/WuP1ao0/ManuSift.git
cd ManuSift
uv sync --all-packages
```

> 为什么需要 `--all-packages`：ManuSift 采用严格 4 层隔离架构，MCP 协议壳（`manusift-mcp`）保持极速零重依赖启动，而重量级解析与验证由同工作区的隔离工作进程（`manusift-core`）按需执行。实测 `uv sync --all-packages` 仅安装全部 5 层运行所需依赖（不含测试工具），即可完整支持所有 15 个工具。
>
> 如果你需要参与开发或本地运行测试与 lint，可改为：`uv sync --all-packages --extra dev`。

### 2. 验证安装

```bash
uv run --no-sync manusift-mcp --help
```

看到 `ManuSift v0.4 Deterministic Paper-Reproduction MCP Server.` 即表示安装就绪。

---

## 怎么使用

### 1. 接入主流 AI Coding Harness（默认 `stdio` 模式）

将 `/path/to/ManuSift` 替换为你本地克隆仓库的绝对路径（`MANUSIFT_WORKSPACE` 用于存放 CAS 缓存与 SQLite 索引，缺省为 `.manusift_cas`）：

#### Claude Code（`.mcp.json`）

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

#### Cursor（`.cursor/mcp.json`）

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

#### Codex CLI（`~/.codex/config.toml`）

```toml
[mcp_servers.manusift]
command = "uv"
args = ["run", "--directory", "/path/to/ManuSift", "--no-sync", "manusift-mcp"]

[mcp_servers.manusift.env]
MANUSIFT_WORKSPACE = "/path/to/ManuSift/.manusift_repro"
```

### 2. 共享工作站 / 远程 GPU（Streamable HTTP 模式）

```bash
uv run --no-sync manusift-mcp --transport streamable-http --host 127.0.0.1 --port 18765
```

常用 CLI 参数：`--workspace <DIR>`（指定 CAS/SQLite 目录）、`--log-level {DEBUG,INFO,WARNING,ERROR,CRITICAL}`（仅写 `stderr`，绝不污染 `stdio` JSON-RPC 帧）。

### 3. 典型论文复现调用链路

接入后，外部 Agent 通常按以下零重复解析闭环调用 ManuSift：

1. **摄取与检索**：`paper_ingest(path="paper.tar.gz")` 一次解析入库 → `bundle_inspect(bundle_id=...)` / `bundle_query(bundle_id=..., mode="table_slice"|"search"|"crop")` / `claims_extract(bundle_id=...)` 按需读取表格、公式与目标断言。
2. **获取关联制品**：`artifacts_resolve(bundle_id=...)` 识别 18 个学术仓库/DOI/SWHID 与 NDA 门禁 → `artifacts_fetch(url_or_ref=...)` 校验 SHA-256 与安全解包入 CAS。
3. **审计与构建环境**：`env_plan(repo_path=..., bundle_id=...)` 静态扫描 AST 依赖、硬编码路径与 Notebook 隐藏状态 → `env_build(repo_path=..., pub_date=...)` 按论文发表日期生成时光机锁文件与容器配方。
4. **隔离执行与诊断**：`run_execute(command=..., cwd=..., sandbox_mode=...)` 在 `--network=none` 沙箱或预算受控 HPC 上运行 → `job_inspect(job_id=...)` 拉取压缩日志与 14 类故障归因（需要中止时调用 `job_cancel`）。
5. **验证与归档**：`verify_run(adapter="table_numeric_diff"|"stat_recompute"|"equation_symbolic_dim"|...)` 执行确定性核验 → `ledger_report(bundle_id=...)` 生成 L0–L5 复现等级、血缘图与 `BlockerCertificate` → `cas_export(dest_rel_path=..., export_format="rocrate")` 导出可审计包。

### 4. 离线气隙回放校验 CLI

针对 `cas_export` 导出的 **RO-Crate 1.1 / IEEE 2791 BCO** 复现包，可在完全断网环境下执行密码学完整性校验（校验完整返回退出码 `0`，篡改或缺失返回 `2`）：

```bash
uv run --no-sync manusift-mcp replay --offline --crate ./exports/study_crate [--output replay_report.json] [--no-verify-bco] [--strict-extra]
```

---

## 提供了什么工具

所有能力严格收敛在 **15 个组合工具**（按复现工作流组织）、**7 个 `manusift://` 资源模板** 与 **26 个按需发现的可插拔适配器** 中。

### 一、15 个 MCP 工具（按使用阶段）

#### 1. 论文摄取与零重解析查询

| 工具名 | 关键参数 | 确定性卸载能力 |
| :--- | :--- | :--- |
| `paper_ingest` | `path`, `jats_path`, `companion_paths`, `figure_mode` | 源码优先解析（arXiv `.tar.gz`/`.tex` LaTeX、PMC/bioRxiv/eLife JATS XML、PDF 及随附表格），写入 SHA-256 CAS + SQLite WAL + FTS5，并强制执行隐藏 Prompt 注入安检。 |
| `bundle_inspect` | `bundle_id` | 零重复解析（`parse_calls=0`）读取论文大纲、元数据、表/图/公式清单、提取的外部制品链接与覆盖度标记。 |
| `bundle_query` | `bundle_id`, `mode`, `query`, `table_id`, `page_0idx`, `file_path` | FTS5/正则检索、分页表格切片、公式查询、PDF 页面/子图裁剪 PNG、矢量曲线提取，以及有界科学数据预览（`.csv.gz`/`.npy`/`.npz`/`.mat`/`.parquet`/`.h5`）。 |
| `claims_extract` | `bundle_id`, `table_ids`, `claim_types` | 确定性提取带精确坐标（`SourceAnchor`）的 `ClaimAndTargetGraph`：目标数值单元格（含半 ULP 精度）、公式、图表序列与统计量三元组。 |

#### 2. 外部代码与数据解析、安全抓取

| 工具名 | 关键参数 | 确定性卸载能力 |
| :--- | :--- | :--- |
| `artifacts_resolve` | `bundle_id`, `urls_or_ids`, `verify_links` | 跨 18 个学术注册表与 FAIR Signposting（GitHub/GitLab/HF/Zenodo/Dataverse/OSF/Dryad/Figshare/DOI/SWHID/GEO/PDB/ICPSR/RRID）解析链接活性、许可证，并拦截 NDA/受限数据门禁。 |
| `artifacts_fetch` | `url_or_ref`, `expected_sha256`, `max_bytes_budget`, `allowed_domains` | 白名单域名流式下载入 CAS，内置 SSRF IP 防护、SHA-256 校验、防 zip-slip/压缩炸弹解包及纯字节 pickle opcode 扫描（零 `import pickle`）。 |

#### 3. 仓库静态审计与时光机环境构建

| 工具名 | 关键参数 | 确定性卸载能力 |
| :--- | :--- | :--- |
| `env_plan` | `repo_path`, `bundle_id`, `pub_date`, `paper_params` | 静态仓库审计（AST 依赖并集、硬编码路径/`setwd()` 检测、`.ipynb` 乱序执行与隐藏状态审计、论文超参 vs 代码对比）、宿主机硬件/CUDA 探测与 7 生态发表日期时光机方案规划。 |
| `env_build` | `repo_path`, `bundle_id`, `pub_date`, `backend`, `execute_solver` | 按发表日期生成时光机锁文件、容器配方与 SBOM（`uv --exclude-newer`、Posit P3M、`pixi`、`renv`、Julia、`elan`/`lake`、Guix/Nix、OCI `Dockerfile`、`Apptainer.def`），输出内容寻址 `env_digest`。 |

#### 4. 隔离执行与作业控制

| 工具名 | 关键参数 | 确定性卸载能力 |
| :--- | :--- | :--- |
| `run_execute` | `command`, `cwd`, `sandbox_mode`, `smoke_units`, `hpc_spec` | 在跨平台 `--network=none` 沙箱（Podman+gVisor/Docker/bwrap/WSL2/Lima/Apptainer，禁止原生 Windows 裸跑）或带预算硬审批的远程 HPC/GPU（Slurm+Apptainer / SSH GPU）上执行任务，支持冒烟外推预算估算与 CAS 日志压缩。 |
| `job_inspect` | `job_id`, `stream`, `cursor`, `tail_lines` | 查询作业进度、CPU/RAM/VRAM 遥测、分页日志尾，并输出 **14 类确定性故障分类与重试熔断器** 诊断。 |
| `job_cancel` | `job_id`, `reason` | 干净终止整棵子进程树（Win32 Job Object / POSIX PGID），回收局部回执并释放锁与 GPU。 |

#### 5. 确定性多学科验证、溯源报告与导出

| 工具名 | 关键参数 | 确定性卸载能力 |
| :--- | :--- | :--- |
| `verify_run` | `adapter`, `bundle_id`, `run_id`, `claim_id`, `params` | 调度 12 类确定性验证器：键对齐表格容差比对、纯标准库统计重算、表格公式求值、SymPy+Pint 方程与量纲核验、Lean 4/Coq/Isabelle 形式化证明检查、曲线 DTW/RMSE/SSIM 比对、湿实验协议静态 Lint、生物试剂/细胞系核验、PDF 安检、日志诊断与离线回放核验。 |
| `ledger_report` | `bundle_id`, `claim_id`, `impact_node_id`, `include_graph` | 计算 L0–L5 复现等级、不可达项 `BlockerCertificate`、ACM v1.1 徽章、缺口归因，并支持 SQLite `ProvenanceGraph` 的断言血缘与制品影响面追踪。 |
| `cas_export` | `dest_rel_path`, `export_format`, `bundle_id`, `sha256` | 严格路径越狱防护（Path-Jailed）导出 CAS 制品、锁文件、容器配方、**RO-Crate 1.1** JSON-LD 复现包及 **IEEE 2791 BCO** 骨架。 |
| `adapter_catalog` | `kind`, `adapter_id` | 渐进式发现全部 26 个已注册适配器及其按需参数 Schema，避免主工具面膨胀。 |

### 二、7 个 `manusift://` 只读资源模板

大体积正文、表格、日志与血缘图均通过以下 URI 按需拉取，不直接撑爆对话上下文：

- `manusift://cas/{sha256}` — 按 SHA-256 读取不可变内容寻址制品
- `manusift://bundle/{bundle_id}/outline` — 零重解析读取论文清单、大纲、表格索引、链接与覆盖度
- `manusift://bundle/{bundle_id}/table/{table_id}` — 分页读取指定表格的表头与数据行
- `manusift://run/{run_id}/logs/{stream}` — 分页读取 `stdout` / `stderr` / `combined` 日志窗口
- `manusift://ledger/{ledger_id}/report` — 读取不可变 L0–L5 复现账本回执 JSON
- `manusift://ledger/{ledger_id}/rocrate` — 读取实时生成的 RO-Crate 1.1 JSON-LD 溯源清单
- `manusift://graph/{graph_id}/claims` — 读取确定性 SQLite 断言血缘图快照

### 三、26 个可插拔适配器（通过 `adapter_catalog` 发现）

| 类别（`kind`） | 数量 | 已注册适配器 ID |
| :--- | :---: | :--- |
| `verifier` | 12 | `table_numeric_diff`, `stat_recompute`, `doc_stats`, `xlsx_eval`, `equation_symbolic_dim`, `formal_proof_check`, `curve_visual_diff`, `wetlab_protocol_lint`, `bio_reagents`, `pdf_security`, `log_diagnose`, `offline_replay` |
| `resolver` | 7 | `arxiv_latex`, `jats_xml_ingest`, `sci_data_reader`, `doi_links`, `cas_hardened_fetcher`, `local_workspace`, `provenance_graph` |
| `runner` | 4 | `local_managed_subprocess`, `airgapped_container_runner`, `hpc_slurm_apptainer`, `hpc_ssh_gpu` |
| `env_builder` | 2 | `python_repo_audit`, `time_travel_uv_pixi` |
| `exporter` | 1 | `cas_rocrate_exporter` |

---

## 深入文档

如需了解 4 层无环包架构、完整 MCP 线协议契约、10 条 AST 架构门禁（`MS001`–`MS010`）及持续评测闭环规范，请查阅：

| 文档 | 内容 |
| :--- | :--- |
| [`docs/MCP_CONTRACT.md`](docs/MCP_CONTRACT.md) | 15 工具完整输入输出契约、Fail-Closed 上报结构、14 类故障码与离线回放规范 |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | 4 层无环依赖 DAG（`L0`/`L1`/`L2a`/`L2b`/`L3`）、Canonical IR 与 TCP Worker 隔离机制 |
| [`docs/GUARDRAILS_AND_CI.md`](docs/GUARDRAILS_AND_CI.md) | `MS001`–`MS010` AST 架构规则与双平台 CI 门禁说明 |
| [`docs/ROADMAP.md`](docs/ROADMAP.md) & [`docs/PROGRESS.md`](docs/PROGRESS.md) | L0–L5 覆盖模型、里程碑进展与实测验证日志 |
| [`AGENTS.md`](AGENTS.md) & [`CONTRIBUTING.md`](CONTRIBUTING.md) | 面向贡献者与 AI Agent 的工程规范、验证命令与提交约定 |
| [`docs/adr/README.md`](docs/adr/README.md) | 架构决策记录（`ADR-0001`–`ADR-0004`） |

---

## License

基于 [MIT License](LICENSE) 开源发布。
