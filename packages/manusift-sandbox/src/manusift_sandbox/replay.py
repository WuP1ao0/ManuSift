"""P3-04 Core: 100% Air-Gapped Cryptographic RO-Crate 1.1 & IEEE 2791 BCO Replay Verifier.

Performs strictly offline integrity verification of exported reproduction crates with
ZERO network imports or calls:
- Strict path-jail enforcement rejecting ``..``, absolute paths, drive letters, NUL bytes,
  and escaping symlinks for every referenced file.
- Full RO-Crate 1.1 JSON-LD structure validation (``@context``, descriptor ``about: ./``,
  root ``./`` ``Dataset``, and ``CreateAction`` execution/verification receipt).
- Streaming SHA-256 recomputation of every ``File`` entity (plus optional ``manifest.json``
  / ``receipt.json`` entries) reporting ``verified_files[]``, ``missing_files[]``,
  ``tampered_files[]``, and ``path_escape_attempts[]``.
- Optional IEEE 2791-2020 BioCompute Object (``bco.json``) domain & ETag validation.
- Deterministic host-path-independent ``replay_digest = sha256(canonical_audit_json)``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from pathlib import Path
from typing import Any

from manusift_primitives.cas import validate_archive_member_path
from manusift_primitives.path_utils import existing_dir_path, existing_file_path

from .exporter import BCO_SPEC_VERSION, RO_CRATE_CONTEXT, RO_CRATE_SPEC_URI, PathJailError

logger = logging.getLogger("manusift.sandbox.replay")

_READ_CHUNK_SIZE = 1 << 16
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_URL_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")

REQUIRED_BCO_DOMAINS: tuple[str, ...] = (
    "provenance_domain",
    "usability_domain",
    "execution_domain",
    "io_domain",
    "error_domain",
)


def compute_file_sha256(file_path: Path) -> tuple[str, int]:
    """Stream-hash a regular file into ``(sha256_hex, byte_size)``."""
    hasher = hashlib.sha256()
    total_bytes = 0
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(_READ_CHUNK_SIZE), b""):
            hasher.update(chunk)
            total_bytes += len(chunk)
    return hasher.hexdigest(), total_bytes


def resolve_crate_member_path(crate_root: Path, rel_ref: str) -> tuple[Path, str]:
    """Resolve ``rel_ref`` strictly inside ``crate_root`` and return ``(resolved_path, posix_rel)``."""
    if not isinstance(rel_ref, str) or not rel_ref.strip():
        raise PathJailError(
            f"Crate file reference cannot be empty: {rel_ref!r}",
            error_code="PATH_TRAVERSAL_BLOCKED",
        )
    if "\x00" in rel_ref:
        raise PathJailError(
            f"Crate file reference contains NUL byte: {rel_ref!r}",
            error_code="PATH_TRAVERSAL_BLOCKED",
        )
    if _URL_SCHEME_RE.match(rel_ref.strip()):
        raise PathJailError(
            f"External URL reference rejected in air-gapped crate: {rel_ref!r}",
            error_code="PATH_TRAVERSAL_BLOCKED",
        )

    try:
        rel_posix = validate_archive_member_path(rel_ref)
    except ValueError as exc:
        raise PathJailError(str(exc), error_code="PATH_TRAVERSAL_BLOCKED") from exc

    root_resolved = crate_root.resolve()
    cursor = root_resolved
    for part in rel_posix.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise PathJailError(
                f"Symlink component blocked inside replay crate: {rel_ref!r}",
                error_code="PATH_TRAVERSAL_BLOCKED",
            )

    candidate = cursor.resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise PathJailError(
            f"Resolved crate member escaped crate root: {rel_ref!r}",
            error_code="PATH_TRAVERSAL_BLOCKED",
        ) from exc

    if candidate == root_resolved:
        raise PathJailError(
            f"Crate file reference resolves to crate root itself: {rel_ref!r}",
            error_code="PATH_TRAVERSAL_BLOCKED",
        )
    return candidate, rel_posix.as_posix()


def _entity_has_type(entity: dict[str, Any], target_type: str) -> bool:
    raw_type = entity.get("@type")
    if isinstance(raw_type, str):
        return raw_type == target_type
    if isinstance(raw_type, list):
        return target_type in raw_type
    return False


def _context_has_ro_crate_1_1(context: Any) -> bool:
    if isinstance(context, str):
        return context.strip() == RO_CRATE_CONTEXT
    if isinstance(context, list):
        return any(isinstance(item, str) and item.strip() == RO_CRATE_CONTEXT for item in context)
    return False


def _ref_points_to(field_val: Any, target_id: str) -> bool:
    if isinstance(field_val, dict):
        return field_val.get("@id") == target_id
    if isinstance(field_val, list):
        return any(isinstance(item, dict) and item.get("@id") == target_id for item in field_val)
    return False


def validate_ro_crate_structure(manifest: dict[str, Any]) -> dict[str, Any]:
    """Validate RO-Crate 1.1 JSON-LD structure and extract provenance metadata."""
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return {
            "valid": False,
            "context_valid": False,
            "descriptor_valid": False,
            "root_dataset_valid": False,
            "has_create_action": False,
            "bundle_id": None,
            "achieved_tier": None,
            "ceiling_tier": None,
            "verdict": None,
            "errors": ["ro-crate-metadata.json must be a JSON object"],
        }

    context_valid = _context_has_ro_crate_1_1(manifest.get("@context"))
    if not context_valid:
        errors.append(f"@context must include {RO_CRATE_CONTEXT!r}")

    graph = manifest.get("@graph")
    if not isinstance(graph, list) or not graph:
        errors.append("@graph must be a non-empty JSON array of entities")
        return {
            "valid": False,
            "context_valid": context_valid,
            "descriptor_valid": False,
            "root_dataset_valid": False,
            "has_create_action": False,
            "bundle_id": None,
            "achieved_tier": None,
            "ceiling_tier": None,
            "verdict": None,
            "errors": errors,
        }

    entities = [item for item in graph if isinstance(item, dict)]
    if len(entities) != len(graph):
        errors.append("@graph contains non-object entries")

    by_id: dict[str, dict[str, Any]] = {}
    for entity in entities:
        eid = entity.get("@id")
        if isinstance(eid, str) and eid:
            by_id[eid] = entity

    descriptor = by_id.get("ro-crate-metadata.json")
    descriptor_valid = (
        descriptor is not None
        and _entity_has_type(descriptor, "CreativeWork")
        and _ref_points_to(descriptor.get("about"), "./")
    )
    if not descriptor_valid:
        errors.append(
            "Missing or invalid 'ro-crate-metadata.json' CreativeWork descriptor with about={'@id': './'}"
        )
    elif descriptor is not None and not _ref_points_to(
        descriptor.get("conformsTo"), RO_CRATE_SPEC_URI
    ):
        errors.append(f"Descriptor conformsTo must reference {RO_CRATE_SPEC_URI!r}")
        descriptor_valid = False

    root_dataset = by_id.get("./")
    root_dataset_valid = root_dataset is not None and _entity_has_type(root_dataset, "Dataset")
    if not root_dataset_valid:
        errors.append("Missing or invalid root './' Dataset entity in @graph")

    create_actions = [e for e in entities if _entity_has_type(e, "CreateAction")]
    has_create_action = len(create_actions) > 0
    if not has_create_action:
        errors.append("Missing CreateAction execution/verification receipt entity in @graph")

    bundle_id: str | None = None
    paper_entity = by_id.get("#paper")
    if paper_entity is not None and paper_entity.get("manusift:bundleId"):
        bundle_id = str(paper_entity["manusift:bundleId"])

    achieved_tier: str | None = None
    ceiling_tier: str | None = None
    verdict: str | None = None
    if create_actions:
        props = create_actions[0].get("additionalProperty")
        if isinstance(props, list):
            for prop in props:
                if not isinstance(prop, dict):
                    continue
                pname = prop.get("name")
                pval = prop.get("value")
                if pname == "achieved_tier" and pval is not None:
                    achieved_tier = str(pval)
                elif pname == "ceiling_tier" and pval is not None:
                    ceiling_tier = str(pval)
                elif pname == "verdict" and pval is not None:
                    verdict = str(pval)

    return {
        "valid": len(errors) == 0,
        "context_valid": context_valid,
        "descriptor_valid": descriptor_valid,
        "root_dataset_valid": root_dataset_valid,
        "has_create_action": has_create_action,
        "bundle_id": bundle_id,
        "achieved_tier": achieved_tier,
        "ceiling_tier": ceiling_tier,
        "verdict": verdict,
        "errors": errors,
    }


def validate_bco_document(bco: dict[str, Any]) -> dict[str, Any]:
    """Validate an IEEE 2791-2020 BioCompute Object (``bco.json``) document."""
    errors: list[str] = []
    missing_domains: list[str] = []

    if not isinstance(bco, dict):
        return {
            "present": True,
            "valid": False,
            "object_id": None,
            "spec_version": None,
            "etag": None,
            "etag_verified": False,
            "missing_domains": list(REQUIRED_BCO_DOMAINS),
            "errors": ["bco.json must be a JSON object"],
        }

    object_id = bco.get("object_id")
    if not isinstance(object_id, str) or not object_id.strip():
        errors.append("Missing or empty BCO 'object_id'")

    spec_version = bco.get("spec_version")
    if not isinstance(spec_version, str) or not spec_version.strip():
        errors.append("Missing or empty BCO 'spec_version'")
    elif "2791" not in spec_version and spec_version != BCO_SPEC_VERSION:
        errors.append(f"Unexpected BCO spec_version {spec_version!r}; expected IEEE 2791 URI")

    for domain_key in REQUIRED_BCO_DOMAINS:
        if domain_key not in bco or bco[domain_key] is None:
            missing_domains.append(domain_key)
            errors.append(f"Missing required IEEE 2791 domain {domain_key!r}")
            continue
        val = bco[domain_key]
        if domain_key == "usability_domain":
            if not isinstance(val, list) or not val or not all(isinstance(x, str) for x in val):
                errors.append("BCO 'usability_domain' must be a non-empty list of strings")
        elif not isinstance(val, dict) or not val:
            errors.append(f"BCO {domain_key!r} must be a non-empty JSON object")

    etag = bco.get("etag")
    etag_verified = False
    if etag is not None:
        if not isinstance(etag, str) or not _SHA256_HEX_RE.match(etag.strip().lower()):
            errors.append(f"BCO 'etag' is not a valid 64-hex SHA-256 digest: {etag!r}")
        else:
            domains_only = {
                k: v for k, v in bco.items() if k not in ("object_id", "spec_version", "etag")
            }
            computed_etag = hashlib.sha256(
                json.dumps(
                    domains_only, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                ).encode("utf-8")
            ).hexdigest()
            etag_verified = computed_etag == etag.strip().lower()

    return {
        "present": True,
        "valid": len(errors) == 0,
        "object_id": str(object_id) if isinstance(object_id, str) else None,
        "spec_version": str(spec_version) if isinstance(spec_version, str) else None,
        "etag": str(etag) if isinstance(etag, str) else None,
        "etag_verified": etag_verified,
        "missing_domains": missing_domains,
        "errors": errors,
    }


def _extract_auxiliary_manifest_entries(
    payload: dict[str, Any],
    source_name: str,
) -> list[tuple[str, str | None, int | None, str]]:
    """Extract ``(rel_path, expected_sha256, expected_bytes, source)`` from manifest/receipt JSON."""
    extracted: list[tuple[str, str | None, int | None, str]] = []

    for list_key in ("files", "artifacts", "entries"):
        container = payload.get(list_key)
        if isinstance(container, list):
            for item in container:
                if not isinstance(item, dict):
                    continue
                rel = item.get("rel_path") or item.get("path") or item.get("@id")
                if not isinstance(rel, str):
                    continue
                sha = item.get("sha256")
                size_raw = item.get("bytes", item.get("contentSize"))
                size_val = (
                    int(size_raw)
                    if isinstance(size_raw, (int, str)) and str(size_raw).isdigit()
                    else None
                )
                extracted.append(
                    (rel, str(sha) if sha is not None else None, size_val, source_name)
                )
        elif isinstance(container, dict):
            for rel_key, val in sorted(container.items()):
                if isinstance(val, str):
                    extracted.append((str(rel_key), val, None, source_name))
                elif isinstance(val, dict):
                    sha = val.get("sha256")
                    size_raw = val.get("bytes", val.get("contentSize"))
                    size_val = (
                        int(size_raw)
                        if isinstance(size_raw, (int, str)) and str(size_raw).isdigit()
                        else None
                    )
                    extracted.append(
                        (
                            str(val.get("rel_path") or rel_key),
                            str(sha) if sha is not None else None,
                            size_val,
                            source_name,
                        )
                    )
    return extracted


def _compute_replay_digest(canonical_body: dict[str, Any]) -> str:
    encoded = json.dumps(
        canonical_body, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _invalid_crate_response(
    crate_label: str,
    errors: list[str],
    *,
    manifest_sha256: str | None = None,
    ro_crate: dict[str, Any] | None = None,
) -> dict[str, Any]:
    ro_crate_block = ro_crate or {
        "valid": False,
        "context_valid": False,
        "descriptor_valid": False,
        "root_dataset_valid": False,
        "has_create_action": False,
        "bundle_id": None,
        "achieved_tier": None,
        "ceiling_tier": None,
        "verdict": None,
        "errors": list(errors),
    }
    bco_block: dict[str, Any] = {
        "present": False,
        "valid": None,
        "object_id": None,
        "spec_version": None,
        "etag": None,
        "etag_verified": False,
        "missing_domains": [],
        "errors": [],
    }
    canonical = {
        "status": "invalid_crate",
        "manifest_sha256": manifest_sha256,
        "ro_crate": ro_crate_block,
        "bco": bco_block,
        "verified_files": [],
        "missing_files": [],
        "tampered_files": [],
        "path_escape_attempts": [],
        "extra_files": [],
        "errors": errors,
    }
    return {
        "ok": False,
        "status": "invalid_crate",
        "air_gapped": True,
        "never_guessed": True,
        "crate_dir": crate_label,
        "replay_digest": _compute_replay_digest(canonical),
        "manifest_sha256": manifest_sha256,
        "ro_crate": ro_crate_block,
        "bco": bco_block,
        "verified_files": [],
        "missing_files": [],
        "tampered_files": [],
        "path_escape_attempts": [],
        "extra_files": [],
        "counts": {
            "verified": 0,
            "missing": 0,
            "tampered": 0,
            "path_escapes": 0,
            "extra": 0,
        },
        "errors": errors,
    }


def verify_offline_replay_crate(
    crate_dir: str | Path,
    *,
    verify_bco: bool = True,
    strict_extra_files: bool = False,
) -> dict[str, Any]:
    """Cryptographically verify an exported RO-Crate 1.1 / IEEE 2791 BCO bundle 100% offline."""
    valid_dir = existing_dir_path(crate_dir)
    if valid_dir is None:
        return _invalid_crate_response(
            str(crate_dir),
            [f"Crate directory does not exist or is not a valid directory: {crate_dir!r}"],
        )
    if valid_dir.is_symlink():
        return _invalid_crate_response(
            str(valid_dir),
            [f"Symlink crate_dir rejected for air-gapped replay: {crate_dir!r}"],
        )

    crate_root = valid_dir.resolve()
    metadata_candidate = crate_root / "ro-crate-metadata.json"
    if metadata_candidate.is_symlink():
        return _invalid_crate_response(
            str(crate_root),
            ["Symlink ro-crate-metadata.json rejected inside replay crate"],
        )

    metadata_file = existing_file_path(metadata_candidate)
    if metadata_file is None:
        return _invalid_crate_response(
            str(crate_root),
            ["Missing required 'ro-crate-metadata.json' in crate root"],
        )

    manifest_sha256, _ = compute_file_sha256(metadata_file)
    try:
        manifest = json.loads(metadata_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return _invalid_crate_response(
            str(crate_root),
            [f"Malformed ro-crate-metadata.json: {exc}"],
            manifest_sha256=manifest_sha256,
        )

    ro_crate_report = validate_ro_crate_structure(manifest)
    if not ro_crate_report["valid"]:
        return _invalid_crate_response(
            str(crate_root),
            list(ro_crate_report["errors"]),
            manifest_sha256=manifest_sha256,
            ro_crate=ro_crate_report,
        )

    verified_files: list[dict[str, Any]] = []
    missing_files: list[dict[str, Any]] = []
    tampered_files: list[dict[str, Any]] = []
    path_escape_attempts: list[dict[str, Any]] = []
    all_errors: list[str] = []

    checked_file_records: dict[str, str] = {}  # posix_rel -> actual_sha256
    referenced_rel_paths: set[str] = {"ro-crate-metadata.json"}
    seen_targets: set[tuple[str, str, str | None]] = set()

    def _verify_one_entry(
        raw_ref: str,
        expected_sha: str | None,
        expected_bytes: int | None,
        source_label: str,
    ) -> None:
        dedup_key = (source_label, raw_ref, expected_sha)
        if dedup_key in seen_targets:
            return
        seen_targets.add(dedup_key)

        try:
            resolved_path, posix_rel = resolve_crate_member_path(crate_root, raw_ref)
        except PathJailError as exc:
            path_escape_attempts.append(
                {
                    "ref": raw_ref,
                    "source": source_label,
                    "error_code": exc.error_code,
                    "reason": str(exc),
                }
            )
            return

        referenced_rel_paths.add(posix_rel)
        existing = existing_file_path(resolved_path)
        if existing is None:
            missing_files.append(
                {
                    "rel_path": posix_rel,
                    "expected_sha256": expected_sha,
                    "source": source_label,
                }
            )
            return

        actual_sha, actual_bytes = compute_file_sha256(existing)
        norm_expected = expected_sha.strip().lower() if isinstance(expected_sha, str) else ""
        if not _SHA256_HEX_RE.match(norm_expected):
            tampered_files.append(
                {
                    "rel_path": posix_rel,
                    "expected_sha256": expected_sha,
                    "actual_sha256": actual_sha,
                    "expected_bytes": expected_bytes,
                    "actual_bytes": actual_bytes,
                    "reason": "missing_or_invalid_recorded_sha256",
                    "source": source_label,
                }
            )
            return

        sha_mismatch = actual_sha != norm_expected
        size_mismatch = expected_bytes is not None and actual_bytes != expected_bytes
        if sha_mismatch or size_mismatch:
            reason = (
                "sha256_and_size_mismatch"
                if (sha_mismatch and size_mismatch)
                else ("sha256_mismatch" if sha_mismatch else "content_size_mismatch")
            )
            tampered_files.append(
                {
                    "rel_path": posix_rel,
                    "expected_sha256": norm_expected,
                    "actual_sha256": actual_sha,
                    "expected_bytes": expected_bytes,
                    "actual_bytes": actual_bytes,
                    "reason": reason,
                    "source": source_label,
                }
            )
            return

        if posix_rel not in checked_file_records:
            checked_file_records[posix_rel] = actual_sha
            verified_files.append(
                {
                    "rel_path": posix_rel,
                    "sha256": actual_sha,
                    "bytes": actual_bytes,
                    "source": source_label,
                }
            )

    graph = manifest.get("@graph") or []
    file_entities = [
        entity for entity in graph if isinstance(entity, dict) and _entity_has_type(entity, "File")
    ]
    file_entities.sort(key=lambda e: str(e.get("@id") or ""))

    file_entity_ids: set[str] = set()
    for entity in file_entities:
        raw_id = str(entity.get("@id") or "")
        file_entity_ids.add(raw_id)
        expected_sha = entity.get("sha256")
        raw_size = entity.get("contentSize")
        expected_bytes: int | None = None
        if isinstance(raw_size, int):
            expected_bytes = raw_size
        elif isinstance(raw_size, str) and raw_size.strip().isdigit():
            expected_bytes = int(raw_size.strip())
        _verify_one_entry(
            raw_id,
            str(expected_sha) if expected_sha is not None else None,
            expected_bytes,
            "ro-crate-metadata.json",
        )

    # Also check root Dataset hasPart references for undeclared escapes or missing files
    root_dataset = next(
        (e for e in graph if isinstance(e, dict) and e.get("@id") == "./"),
        None,
    )
    if root_dataset is not None and isinstance(root_dataset.get("hasPart"), list):
        part_refs = sorted(
            str(item["@id"])
            for item in root_dataset["hasPart"]
            if isinstance(item, dict) and isinstance(item.get("@id"), str)
        )
        for part_id in part_refs:
            if part_id.startswith("#") or part_id in file_entity_ids:
                continue
            try:
                part_path, part_posix = resolve_crate_member_path(crate_root, part_id)
            except PathJailError as exc:
                path_escape_attempts.append(
                    {
                        "ref": part_id,
                        "source": "ro-crate-metadata.json:hasPart",
                        "error_code": exc.error_code,
                        "reason": str(exc),
                    }
                )
                continue
            referenced_rel_paths.add(part_posix)
            if existing_file_path(part_path) is None and existing_dir_path(part_path) is None:
                missing_files.append(
                    {
                        "rel_path": part_posix,
                        "expected_sha256": None,
                        "source": "ro-crate-metadata.json:hasPart",
                    }
                )

    # Verify auxiliary manifest.json / receipt.json if present inside crate_root
    for aux_name in ("manifest.json", "receipt.json"):
        aux_candidate = crate_root / aux_name
        if aux_candidate.is_symlink():
            path_escape_attempts.append(
                {
                    "ref": aux_name,
                    "source": aux_name,
                    "error_code": "PATH_TRAVERSAL_BLOCKED",
                    "reason": f"Symlink {aux_name} rejected inside replay crate",
                }
            )
            continue
        aux_file = existing_file_path(aux_candidate)
        if aux_file is None:
            continue
        referenced_rel_paths.add(aux_name)
        try:
            aux_data = json.loads(aux_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            all_errors.append(f"Malformed {aux_name}: {exc}")
            continue
        if isinstance(aux_data, dict):
            for rel_ref, exp_sha, exp_bytes, src_lbl in _extract_auxiliary_manifest_entries(
                aux_data, aux_name
            ):
                _verify_one_entry(rel_ref, exp_sha, exp_bytes, src_lbl)

    # Walk crate_root deterministically (MS007) to catch escaping symlinks & extra files
    extra_files: list[str] = []
    for entry in sorted(crate_root.rglob("*")):
        rel_posix = entry.relative_to(crate_root).as_posix()
        if entry.is_symlink():
            path_escape_attempts.append(
                {
                    "ref": rel_posix,
                    "source": "filesystem_walk",
                    "error_code": "PATH_TRAVERSAL_BLOCKED",
                    "reason": f"Symlink entry disallowed in air-gapped replay crate: {rel_posix!r}",
                }
            )
            continue
        if existing_file_path(entry) is not None and rel_posix not in referenced_rel_paths:
            extra_files.append(rel_posix)

    # Optional IEEE 2791-2020 BCO validation
    bco_report: dict[str, Any] = {
        "present": False,
        "valid": None,
        "object_id": None,
        "spec_version": None,
        "etag": None,
        "etag_verified": False,
        "missing_domains": [],
        "errors": [],
    }
    if verify_bco:
        bco_candidate = crate_root / "bco.json"
        if bco_candidate.is_symlink():
            path_escape_attempts.append(
                {
                    "ref": "bco.json",
                    "source": "bco.json",
                    "error_code": "PATH_TRAVERSAL_BLOCKED",
                    "reason": "Symlink bco.json rejected inside replay crate",
                }
            )
        else:
            bco_file = existing_file_path(bco_candidate)
            if bco_file is not None:
                try:
                    bco_doc = json.loads(bco_file.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
                    bco_report = {
                        "present": True,
                        "valid": False,
                        "object_id": None,
                        "spec_version": None,
                        "etag": None,
                        "etag_verified": False,
                        "missing_domains": list(REQUIRED_BCO_DOMAINS),
                        "errors": [f"Malformed bco.json: {exc}"],
                    }
                else:
                    bco_report = validate_bco_document(bco_doc)
                if bco_report["valid"] is False:
                    all_errors.extend(bco_report["errors"])

    verified_files.sort(key=lambda item: str(item["rel_path"]))
    missing_files.sort(key=lambda item: (str(item["rel_path"]), str(item["source"])))
    tampered_files.sort(key=lambda item: (str(item["rel_path"]), str(item["source"])))
    path_escape_attempts.sort(key=lambda item: (str(item["ref"]), str(item["source"])))
    extra_files.sort()

    has_integrity_failure = bool(
        missing_files
        or tampered_files
        or path_escape_attempts
        or all_errors
        or (strict_extra_files and extra_files)
        or (verify_bco and bco_report["present"] and bco_report["valid"] is False)
    )
    if strict_extra_files and extra_files:
        all_errors.append(
            f"Unexpected unindexed files found under strict_extra_files=True: {', '.join(extra_files)}"
        )

    status = "tampered_or_incomplete" if has_integrity_failure else "verified_intact"

    canonical_audit = {
        "status": status,
        "manifest_sha256": manifest_sha256,
        "ro_crate": ro_crate_report,
        "bco": bco_report,
        "verified_files": verified_files,
        "missing_files": missing_files,
        "tampered_files": tampered_files,
        "path_escape_attempts": path_escape_attempts,
        "extra_files": extra_files,
        "errors": all_errors,
    }
    replay_digest = _compute_replay_digest(canonical_audit)

    return {
        "ok": status == "verified_intact",
        "status": status,
        "air_gapped": True,
        "never_guessed": True,
        "crate_dir": str(crate_root),
        "replay_digest": replay_digest,
        "manifest_sha256": manifest_sha256,
        "ro_crate": ro_crate_report,
        "bco": bco_report,
        "verified_files": verified_files,
        "missing_files": missing_files,
        "tampered_files": tampered_files,
        "path_escape_attempts": path_escape_attempts,
        "extra_files": extra_files,
        "counts": {
            "verified": len(verified_files),
            "missing": len(missing_files),
            "tampered": len(tampered_files),
            "path_escapes": len(path_escape_attempts),
            "extra": len(extra_files),
        },
        "errors": all_errors,
    }


__all__ = [
    "REQUIRED_BCO_DOMAINS",
    "compute_file_sha256",
    "resolve_crate_member_path",
    "validate_bco_document",
    "validate_ro_crate_structure",
    "verify_offline_replay_crate",
]
