# ManuSift v0.4 — Continuous 24h Eval & Optimization Loop SOP

> **Operational Status:** Active runbook for scheduled autonomous optimization ticks on `feat/repro-mcp-v0.4`  
> **Gate Controller:** [`scripts/eval/check_loop_gate.py`](../scripts/eval/check_loop_gate.py) (pure stdlib)  
> **Benchmark Scorer:** [`scripts/eval/run_benchmark.py`](../scripts/eval/run_benchmark.py)  
> **Persistent State:** `experiments/loop_state.json` · **Audit Ledger:** `experiments/ledger.jsonl`

---

## 1. Model Routing & Isolation Policy

| Role | Harness / Agent | Model | Workspace | Responsibility |
| :--- | :--- | :--- | :--- | :--- |
| **A/B Prototypers** | `opencode` | `opencode/hy4-flash-free` | 2-step Orca worktree creation (see §3 step 5) | Fast parallel exploration of 2–3 competing fix strategies against the #1 real failure cluster. |
| **Production Engineer** | `antigravity` | `gemini-helium` | Dedicated clean child worktree | Minimal, clean, architecture-compliant production implementation of the winning prototype. |
| **Independent QA / Gatekeeper** | `antigravity` | `gemini-4-neon` | Read-only review + clean verification | Independent acceptance audit (zero regressions, sealed holdout integrity, `MS001`–`MS010` compliance). |

---

## 2. Orca Automation Precheck

Every scheduled tick MUST run the pure-stdlib precheck first:

```powershell
python scripts/eval/check_loop_gate.py --check --json
```

Exit `0` (`{"ready": true, "reason": "ok", ...}`) allows the tick to proceed. Exit `1` skips the tick cleanly without mutating the repository when any precondition fails (`loop_disabled`, `paused_for_human`, `max_cycles_reached`, `plateau_limit_reached`, `lock_active`, or `dirty_git_tree`).

---

## 3. Exact 7-Step Optimization Cycle

1. **Acquire Lock:** Run `python scripts/eval/check_loop_gate.py --acquire-lock --owner <run_id>`. Locks older than `stale_after_s` (default `2400` seconds) or owned by a dead PID (cross-platform Windows + POSIX liveness check) are automatically reclaimed after a crash.
2. **Run Dev Benchmark:** Execute `uv run --no-sync python scripts/eval/run_benchmark.py --split dev --json`. Verify `gates_ok == true` and capture exact `composite_score` and ranked `top_failure_clusters[]`.
3. **Select #1 Failure Cluster:** Pick the single highest recoverable-point cluster from `top_failure_clusters[]` on Dev. Never peek at sealed Holdout per-paper details.
4. **Targeted Research:** Inspect the exact implicated module/parser/schema and run targeted upstream/documentation checks when needed (zero speculative rewrites).
5. **Parallel Prototypes & Keep-or-Revert Ratchet:** Launch 2–3 parallel `opencode/hy4-flash-free` prototypes in isolated child worktrees using the required 2-step Orca worktree creation pattern for OpenCode model selection:
   1. `orca worktree create --environment local --name <name> --parent-worktree active --base-branch feat/repro-mcp-v0.4 --json`
   2. `orca orchestration worker-start --environment local --worktree "id:<worktreeId>" --agent opencode --model opencode/hy4-flash-free ...`
   Score each on `--split dev`. Keep only a strict gain (`new_dev_score > best_dev_score` and `gates_ok == true`); otherwise revert and increment `consecutive_no_gain`.
6. **Helium Polish + Neon Accept:** Have `gemini-helium` land the clean production change (tests + docs sync + Ruff + `MS001`–`MS010`). Every `holdout_every_k` (default `3`) accepted cycles, run `uv run --no-sync python scripts/eval/run_benchmark.py --split holdout --summary-only --json` to detect overfitting. Have `gemini-4-neon` independently verify and approve.
7. **Publish, Auto-PR, Auto-Merge & Release Lock:** Update `experiments/loop_state.json` and append one JSON line to `experiments/ledger.jsonl`. Push branch, open PR automatically, wait for dual-OS CI (`ubuntu-latest` + `windows-latest`) gates green, auto-merge to `feat/repro-mcp-v0.4`, and **always** run `python scripts/eval/check_loop_gate.py --release-lock` in a `finally` path.

---

## 4. Sealed Holdout Hygiene

- Raw Holdout artifacts live strictly in gitignored `evals/.sealed_holdout/`.
- Holdout evaluations ALWAYS use `--summary-only` (aggregate numeric scores only — never per-paper error messages, IDs, or raw text snippets).
- If `holdout_score` drops more than `2.0` points below `best_holdout_score` while `dev_score` rises, flag potential overfitting and pause for human review.

---

## 5. Hard Human-Decision Pause Triggers

Immediately set `"paused_for_human": true` with an explicit `"pause_reason"` in `experiments/loop_state.json` (and stop the cycle) if ANY of the following occur:

1. A proposed fix requires a **breaking MCP wire schema change**.
2. A proposed fix would exceed the **15-tool hard ceiling** (`tool_count > 15`).
3. A proposed fix attempts to **relax or bypass `MS001`–`MS010`** architecture guardrails.
4. A proposed step requires **real cloud GPU spend** or external paid API credentials.
5. **`consecutive_no_gain >= plateau_limit`** (default `4` consecutive cycles without Dev improvement).
