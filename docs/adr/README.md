# Architectural Decision Records (ADRs)

This directory records the binding architectural decisions governing **ManuSift v0.4 — Deterministic Paper-Reproduction MCP Server** (`feat/repro-mcp-v0.4`).

Every major structural decision — new workspace packages, MCP tool surface changes, Canonical IR persistence changes, security/sandbox boundaries, or `MS001`–`MS010` lint rule changes — MUST be documented as a numbered ADR here and indexed in the table below (enforced by `scripts/lint/check_docs_sync.py`).

---

## ADR Index

| ID | Title | Status | Date | Enforced By |
| :---: | :--- | :---: | :---: | :--- |
| [ADR-0001](0001-reposition-to-reproduction-mcp.md) | Reposition ManuSift to a Deterministic Paper-Reproduction MCP Server | `Accepted` | `2026-12-25` | `check_docs_sync.py`, `MCP_CONTRACT.md` (12 MVP v1 / 15-tool ceiling), `entry_points` plugin decoupling |
| [ADR-0002](0002-layered-package-dag-and-zero-heavy-control-plane.md) | Strict 4-Layer Acyclic Package DAG & Zero-Heavy-Import Control Plane | `Accepted` | `2026-12-25` | `MS002`, `MS003`, `MS005`, `MS009`, fresh-subprocess purity & `<250ms` boot CI check |
| [ADR-0003](0003-retire-pickle-ir-for-sqlite-fts-json-cas.md) | Retire `parsed_doc.pkl` for Schema-Versioned SQLite WAL + FTS5 + JSON CAS | `Accepted` | `2026-12-25` | `MS004` (hard ban on `pickle`/`shelve`/`marshal`/unsafe YAML), `ir_schema_version` tests |
| [ADR-0004](0004-zero-hidden-llm-and-fail-closed-escalation.md) | Zero Hidden LLMs Inside MCP & Fail-Closed Escalation Contract | `Accepted` | `2026-12-25` | `MS006` (hard ban on LLM SDKs), `never_guessed: true` Pydantic schema tests, 7-Gate Filter |

---

## Lifecycle Statuses

- **`Proposed`:** Open for architecture review in a PR; not yet merged.
- **`Accepted`:** Binding architectural decision enforced by CI and code review.
- **`Deprecated`:** No longer recommended for new work; migration in progress.
- **`Superseded by ADR-XXXX`:** Replaced by a newer numbered ADR (historical ADRs are never deleted).

---

## Standard ADR Template

```markdown
# ADR-XXXX: <Concise Decision Title>

- **Status:** Proposed | Accepted | Deprecated | Superseded by ADR-YYYY
- **Date:** YYYY-MM-DD
- **Scope:** <Affected packages, apps, or contracts>

## Context
<Factual problem statement, real codebase/empirical evidence, and constraints.>

## Decision
<Clear, unambiguous architectural rule or design choice.>

## Alternatives Considered
<At least two rejected options and why they failed engineering or empirical criteria.>

## Consequences
- **Positive:** ...
- **Negative / Trade-offs:** ...
- **Migration Impact:** ...

## Verification & Enforcement
<Exact AST rules (MS001-MS010), CI jobs, and tests that make this decision permanent.>
```
