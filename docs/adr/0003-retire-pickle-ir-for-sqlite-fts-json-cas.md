# ADR-0003: Retire `parsed_doc.pkl` for Schema-Versioned SQLite WAL + FTS5 + JSON CAS

- **Status:** Accepted
- **Date:** 2026-12-25
- **Scope:** Persistent Canonical IR storage (`packages/manusift-runtime`, `packages/manusift-primitives/cas.py`) and serialization security

---

## Context

In `D:\ManuSift` `v0.3.2`, `apps/backend/src/manusift_server/cas.py` persisted the parsed manuscript intermediate representation (`ParsedDoc`) to `cas/docs/{doc_hash}/parsed_doc.pkl` using Python's `pickle` module.

While convenient for an early single-machine forensic prototype, `pickle` is fundamentally unacceptable for **ManuSift v0.4** as a universal, cross-domain paper-reproduction MCP server:

1. **Arbitrary Code Execution Security Hazard:** Python `pickle.loads()` executes arbitrary bytecode via `__reduce__`. A paper-reproduction MCP server handles untrusted downloaded artifacts, shared CAS caches, exported RO-Crate replay bundles, and multi-agent workspaces; loading any tampered or malicious `.pkl` file achieves immediate host compromise.
2. **Brittle Schema & Python-Version Coupling:** Moving dataclasses across packages (e.g., `manusift_core` -> `manusift_primitives` / `manusift_runtime`), renaming fields, or upgrading Python minor versions breaks existing `.pkl` caches or triggers opaque deserialization crashes.
3. **Zero Queryability Without Full Deserialization:** Answering a narrow agent query (`bundle_query` full-text search, single table slice, or claim lookup) required loading the entire serialized object graph into memory rather than executing indexed sub-5ms queries.
4. **No Multi-Process Concurrency Safety:** Flat `.pkl` files lack transactional ACID indexing across parallel MCP sessions and background workers.

---

## Decision

1. **Permanently Retire `parsed_doc.pkl` and Ban Unsafe Deserialization (`MS004`):**
   - `pickle`, `cPickle`, `_pickle`, `shelve`, `marshal`, `yaml.unsafe_load`, `yaml.full_load`, and `yaml.load(...)` without `SafeLoader`/`CSafeLoader` are strictly banned across all `packages/` and `apps/`.
2. **Adopt Schema-Versioned SQLite WAL + FTS5 + JSON CAS as the Canonical IR Store:**
   - Persist all relational metadata, queryable IR graphs, full-text indices, async job records, idempotency caches (`op_cache`), and polite-pool registry caches (`registry_cache`) in `ir.sqlite` configured with `PRAGMA journal_mode=WAL` and startup crash recovery (`_recover_interrupted_jobs`).
   - Persist full-text document blocks inside an SQLite **FTS5** virtual table (`text_fts`, `tokenize='porter unicode61'`) for sub-5ms zero-reparse search (`parse_calls = 0`).
   - Persist structured IR payloads (`PaperBundle`, `ClaimAndTargetGraph`, `ArtifactAndEnvSpec`, `ExecutionRun`, `VerificationLedger`) as explicit **`ir_schema_version = "1.0.0"`** JSON records alongside immutable SHA-256 content-addressed blobs under `blobs/sha256/{aa}/{bb}/{sha256}` (extending to typed Arrow/Parquet for large tables & digitized curve series and Zstd-compressed logs in Phase 2).
   - All file writes to CAS use atomic temp-file + `os.replace` (`MS001`, `MS008` explicit UTF-8).

---

## Alternatives Considered

1. **Retain `pickle` With HMAC Signatures on Cache Files:**
   - *Rejected:* Still fails schema evolution across package refactors, still cannot be inspected or queried without full deserialization, cannot be safely exchanged in cross-user RO-Crate replay bundles, and leaves an unnecessary RCE gadget surface in the codebase.
2. **Plain Flat JSON Files Without SQLite / FTS5:**
   - *Rejected:* Scales poorly for full-text search, multi-session concurrent reads/writes, job state recovery, and relational provenance queries (`Claim -> Target -> Execution -> Verification`).
3. **External Database Server (PostgreSQL / DuckDB Daemon):**
   - *Rejected:* Violates ManuSift's local-first zero-setup requirement and adds heavy external service dependencies; Python 3.12's built-in `sqlite3` (with JSON1 and FTS5) delivers ACID WAL concurrency with zero third-party dependencies in the control plane (`MS002`).

---

## Consequences

- **Positive:** Completely eliminates `pickle` RCE attack surface; enables safe cross-machine offline RO-Crate replay; unlocks sub-5ms FTS5 full-text search and paginated slices at `parse_calls = 0`; supports clean forward-compatible schema migrations (`ir_schema_version` + `PRAGMA table_info`).
- **Negative / Trade-offs:** Slightly higher implementation effort to define explicit Pydantic/JSON serializers for all five Canonical IR objects compared to `pickle.dumps(obj)`; binary numpy/image intermediates are never persisted in IR (stored strictly as standard PNG/Parquet/CSV blobs in CAS).
- **Migration Impact:** Existing `.manusift_cas/*/parsed_doc.pkl` caches from `v0.3.2` are treated as stale and cleanly regenerated into the new `.manusift_repro/ir.sqlite` + JSON CAS layout on first `paper_ingest`.

---

## Verification & Enforcement

- **`MS004`** (`scripts/lint/check_architecture.py`): Hard AST ban on `pickle`, `cPickle`, `_pickle`, `shelve`, `marshal`, and unsafe `yaml.load` across all `packages/` and `apps/` with **zero escape hatches**.
- **IR Roundtrip & Zero-Reparse Tests:** Automated `pytest` suite verifies deterministic JSON roundtrip for all Canonical IR schemas, `parse_calls == 0` on repeated `bundle_inspect`/`bundle_query` calls, WAL crash recovery, and safe rejection of corrupt/unknown `ir_schema_version` payloads.
