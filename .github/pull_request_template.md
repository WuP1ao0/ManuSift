## Summary

<!-- Briefly describe what changed and why. -->

## Related Issue / ADR

- Issue: #
- ADR: <!-- e.g., docs/adr/0001-...md or N/A -->

## Layer(s) Touched

- [ ] `packages/manusift-primitives` (pure stdlib primitives — zero third-party deps)
- [ ] `packages/manusift-core` (deterministic forensic kernel)
- [ ] `packages/manusift-runtime` (isolated worker supervisor & lifecycle)
- [ ] `apps/mcp-server` (MCP stdio transport & tool surface)
- [ ] `docs/` (architecture, roadmap, progress, contract, guardrails, ADRs)
- [ ] `.github/` / `scripts/lint/` (CI workflows, templates, static linters)

## Architectural & 7-Gate Checklist

- [ ] **Zero Hidden LLM (`MS006`)**: No LLM/VLM SDK imports or hidden model inference inside ManuSift packages.
- [ ] **Fail-Closed Integrity (`never_guessed=True`)**: Missing or ambiguous evidence fails closed without silent fabrication or CWD fallback (`MS001`).
- [ ] **Architecture Guardrails (`MS001`–`MS010`)**: `scripts/lint/check_architecture.py` passes cleanly; zero heavy imports in `primitives`, `runtime`, or `mcp-server`.
- [ ] **7-Gate Zero-Decision Filter**: Any new tool, detector, or scope expansion passes all 7 gates (deterministic, zero hidden LLM, fail-closed, acyclic layer fit, anchored evidence contract, minimal non-duplicated surface, cross-platform verifiable).
- [ ] **Progress Tracking**: `docs/PROGRESS.md` updated if milestone or completion status changed.
- [ ] **ADR Governance**: New ADR (`docs/adr/NNNN-slug.md`) added and indexed in `docs/adr/README.md` if an architectural decision changed.

## Exact Verification Commands Run

```bash
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync python scripts/lint/check_architecture.py
uv run --no-sync python scripts/lint/check_docs_sync.py
uv run --no-sync pytest -v
```

<!-- Paste concise command results or note any targeted test runs below. -->
