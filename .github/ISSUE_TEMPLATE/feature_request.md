---
name: Feature Request
about: Propose a deterministic detector, MCP capability, runtime improvement, or guardrail enhancement.
title: "[Feature]: "
labels: ["enhancement"]
---

## Problem Statement

<!-- What concrete forensic, reproducibility, or developer-ergonomics problem does this solve? -->

## Proposed Solution

<!-- Describe the proposed behavior, API/MCP contract changes, and failure modes. -->

## Affected Layer(s)

- [ ] `packages/manusift-primitives`
- [ ] `packages/manusift-core`
- [ ] `packages/manusift-runtime`
- [ ] `apps/mcp-server`
- [ ] `docs/` / `.github/` / `scripts/lint/`

## 7-Gate Zero-Decision Filter Pre-Check

Before implementation, confirm that this proposal satisfies all 7 ManuSift architectural gates:

- [ ] **Gate 1 — Deterministic & Reproducible**: Same input bytes produce identical, sorted, reproducible findings across runs and platforms.
- [ ] **Gate 2 — Zero Hidden LLM (`MS006`)**: Requires zero LLM/VLM SDKs or hidden inference calls inside ManuSift; any semantic reasoning remains strictly in the external MCP host agent.
- [ ] **Gate 3 — Fail-Closed (`never_guessed=True`)**: Ambiguous, unreadable, or missing inputs return explicit structured uncertainty/errors rather than guessed values or CWD fallbacks.
- [ ] **Gate 4 — Strict Layer DAG & Cold-Boot Budget (`MS002`/`MS003`)**: Respects `primitives -> core <- worker_entry <- runtime <- mcp-server` and keeps `mcp-server` cold-boot `< 250 ms` with zero heavy imports.
- [ ] **Gate 5 — Anchored Evidence Contract**: Outputs structured, machine-verifiable evidence anchors (page/bbox/table coord/hash/artifact path) instead of opaque prose.
- [ ] **Gate 6 — Minimal Non-Duplicated Surface (`MS009`)**: Reuses single-source primitives and avoids duplicating existing tools, helpers, or configuration knobs.
- [ ] **Gate 7 — Cross-Platform Verifiable (`MS007`/`MS008`)**: Can be verified offline in CI on both `ubuntu-latest` and `windows-latest` with synthetic fixtures and UTF-8 hygiene.

## Alternatives Considered

<!-- Briefly list simpler alternatives or explain why an ADR may be required. -->
