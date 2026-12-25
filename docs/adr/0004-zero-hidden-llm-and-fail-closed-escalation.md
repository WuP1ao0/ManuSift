# ADR-0004: Zero Hidden LLMs Inside MCP & Fail-Closed Escalation Contract

- **Status:** Accepted
- **Date:** 2026-12-25
- **Scope:** All MCP tools (`apps/mcp-server`), runtime services (`packages/manusift-runtime`), and deterministic engines (`packages/manusift-core`)

---

## Context

In `D:\ManuSift` `v0.3.2`, `apps/backend` embedded an optional internal OpenAI-compatible chat completions loop (`_run_llm_stream` in `app.py`) and an internal VLM adjudication service (`vlm_verifier.py`). A common temptation when building domain MCP servers is retaining or expanding such "helper LLMs" inside MCP tools to summarize PDFs, interpret ambiguous tables, condense build logs, or auto-fix broken research scripts.

Empirical research proves that embedding hidden generative LLMs inside a tool server is **architecturally harmful** when serving external frontier Agent Harnesses (Claude Code, Codex CLI, Cursor, OpenHands, Antigravity):

1. **Trajectory Elongation & Non-Cacheable Cost (JetBrains Research, *The Complexity Trap*, `arXiv:2508.21433`):** Inserting a secondary LLM to summarize environment observations caused outer coding agents to take **+13%–15% more turns** (smoothing away crisp failure signals that otherwise trigger immediate pivots) and added up to **7.2%** pure non-cacheable API overhead while breaking the outer harness's KV prompt cache. By contrast, deterministic observation masking/compaction cut cost by **50%–57%** with equal or better solve rates.
2. **Silent Semantic Corruption (ScienceAgentBench, `arXiv:2410.05080`):** **58%–60%** of agent reproduction failures are *silent semantic bugs* (scripts exit `0` while computing wrong metrics or silently faking data). If an internal MCP LLM hallucinates a table unit, silently resolves a conflicting hyperparameter, or rewrites a dependency constraint, the outer harness treats the MCP JSON as deterministic ground truth and builds an invalid reproduction on top of it.
3. **Split-Brain Governance:** The outer harness owns the user's model selection, API credentials, spend cap, and scientific reasoning goal. Hidden MCP LLM calls create opaque shadow spend, non-deterministic tool outputs, and unattributable failures.

---

## Decision

1. **Enforce the Zero Hidden LLM Invariant (`MS006`):**
   - ManuSift v0.4 MUST contain **ZERO generative LLM calls** across all `packages/` and `apps/`.
   - Importing `openai`, `anthropic`, `litellm`, `langchain`, `google.genai`, or `ollama` is strictly banned by AST CI enforcement with zero escape hatches.
   - All tools and adapters MUST pass the **7-Gate Zero-Decision Filter (`G1`–`G7`)**: Functional Determinism, Objective Verifiability, Zero Generative LLM Calls, Fail-Closed Escalation, Exact Provenance Grounding, Strict Token Compression (`<=400 tok` text / `<=4KB` JSON), and Idempotent CAS Caching.
   - *Clarification on local perceptual models:* Fixed-weight, deterministic local layout/table/OCR models (e.g., Docling TableFormer, local OpenCV panel segmentation) are permitted in Layer 1 **only** when inference is deterministic, zero generative LLM API is called, and every output carries both a confidence score and an exact `page:bbox` crop `ResourceLink`.
2. **Mandate the Fail-Closed Escalation Contract (`never_guessed: true`):**
   - Every MCP tool response conforms to the uniform `ManuSiftMcpResponse` envelope (`docs/MCP_CONTRACT.md` §4) containing literal `"never_guessed": true` and `status` in `{"ok", "partial_with_escalations", "escalate", "blocked_external", "failed_deterministic"}`.
   - Whenever deterministic execution hits any of the 6 ambiguity frontiers (ambiguous table units/SD-vs-SEM, multiple git branches/arXiv versions, conflicting/missing hyperparameters, unresolved hardcoded paths or NDA-gated data, hardware/CUDA ABI incompatibility, borderline stochastic variance) or trips the Retry-Loop Circuit Breaker (`repeat_count >= 2` -> `REPEATED_FAILURE_LOOP`), ManuSift MUST STOP guessing and emit typed `escalations[]` containing:
     - `escalation_id`, typed `code`, `severity`, `blocking`,
     - minimal crisp `question`,
     - provenance-linked `candidates[]` and `evidence[]`,
     - `impact_scope`, and
     - exact `next_override_param` (including `decision_log_id`).
   - When the outer harness responds with its choice and `decision_log_id`, `packages/manusift-runtime` binds that decision permanently into `ExecutionRun` and `VerificationLedger`, guaranteeing a 100% auditable separation between deterministic execution and human/LLM judgment.

---

## Alternatives Considered

1. **Keep Optional `use_llm=True` Synthesis Inside `apps/mcp-server`:**
   - *Rejected:* Violates G1/G3, risks accidental double-billing and KV-cache invalidation, adds API-key surface to a local compiler-like tool server, and duplicates capability the outer harness already performs better with full task context.
2. **Best-Effort Heuristic Guessing With Warning Logs:**
   - *Rejected:* Warnings buried in text are routinely missed by agents, silently turning unit blunders (`%` vs. `[0,1]`) or wrong git branches into bogus reproducibility verdicts. Explicit `blocking: true` fail-closed escalations force a clean 1-turn harness decision instead of 15 wasted debugging turns.

---

## Consequences

- **Positive:** 100% deterministic, zero-API-key local operation; maximum prompt-cache efficiency for external harnesses; transparent, auditable provenance separating machine verification from agent judgment; eliminates hidden shadow LLM costs and hallucinated tool ground truth.
- **Negative / Trade-offs:** External harnesses must handle `status: "escalate"` / `"partial_with_escalations"` by supplying `next_override_param` (a single clean follow-up call, already natural for Claude Code, Codex CLI, Cursor, and Antigravity). Legacy `vlm_verifier.py` internal API calls are removed, retaining only deterministic side-by-side diff montage generation returned as `ResourceLink` PNGs for the outer harness's own vision capability.
- **Migration Impact:** Legacy `apps/backend` (including its internal LLM chat and VLM API code) has been permanently retired and deleted in v0.4.0, replaced by deterministic `packages/manusift-runtime` and `apps/mcp-server`.

---

## Verification & Enforcement

- **`MS006`** (`scripts/lint/check_architecture.py`): Hard AST ban on `openai`, `anthropic`, `litellm`, `langchain`, `google.genai`, and `ollama` across all `packages/` and `apps/` with **zero escape hatches**.
- **Contract & Escalation Tests:** Automated `pytest` suite validates `never_guessed is True` on every tool schema, tests fail-closed `escalations[]` emission across ambiguity fixtures (conflicting hyperparameters, unit ambiguity, `REPEATED_FAILURE_LOOP`), and verifies `decision_log_id` roundtrip persistence into `VerificationLedger`.
