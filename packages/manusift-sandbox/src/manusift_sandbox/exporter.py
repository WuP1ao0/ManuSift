"""P2-06: Path-Jailed CAS Exporter & RO-Crate 1.1 / IEEE 2791 BCO Packager.

Provides strict path-jailed exporting out of ``CasStore`` (blocking absolute paths,
``..`` traversal, NUL bytes, Windows drive letters, and symlink escapes) and builds
standards-compliant **RO-Crate 1.1 JSON-LD** manifests alongside **IEEE 2791-2020
BioCompute Object (BCO)** skeletons for L5 enclave and peer-review handoff.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from manusift_primitives.cas import (
    CasStore,
    atomic_write_bytes,
    validate_archive_member_path,
)
from manusift_primitives.path_utils import coerce_concrete_path

logger = logging.getLogger("manusift.sandbox.exporter")

RO_CRATE_CONTEXT = "https://w3id.org/ro/crate/1.1/context"
RO_CRATE_SPEC_URI = "https://w3id.org/ro/crate/1.1"
BCO_SPEC_VERSION = "https://w3id.org/ieee/ieee-2791-schema/2791object.json"

SUPPORTED_EXPORT_FORMATS: frozenset[str] = frozenset(
    {"artifact", "lockfile", "container_recipe", "offline_replay_crate", "ro_crate"}
)


class PathJailError(ValueError):
    """Raised when an export destination attempts to escape ``export_root``."""

    def __init__(self, message: str, *, error_code: str = "PATH_TRAVERSAL_BLOCKED") -> None:
        super().__init__(message)
        self.error_code = error_code


def resolve_jailed_export_path(export_root: str | Path, dest_rel_path: str) -> Path:
    """Resolve ``dest_rel_path`` strictly inside ``export_root``, blocking all escapes."""
    root_coerced = coerce_concrete_path(export_root)
    if root_coerced is None:
        raise PathJailError(f"Invalid export_root: {export_root!r}", error_code="INVALID_PATH")
    if root_coerced.is_symlink():
        raise PathJailError(
            f"Symlink export_root rejected: {export_root!r}",
            error_code="PATH_TRAVERSAL_BLOCKED",
        )
    root_resolved = root_coerced.resolve()

    if not isinstance(dest_rel_path, str):
        raise PathJailError(
            f"dest_rel_path must be str, got {type(dest_rel_path).__name__}",
            error_code="PATH_TRAVERSAL_BLOCKED",
        )
    if not dest_rel_path or not dest_rel_path.strip():
        raise PathJailError("Export path cannot be empty", error_code="PATH_TRAVERSAL_BLOCKED")
    if "\x00" in dest_rel_path:
        raise PathJailError(
            f"Export path contains NUL byte: {dest_rel_path!r}",
            error_code="PATH_TRAVERSAL_BLOCKED",
        )

    try:
        rel_posix = validate_archive_member_path(dest_rel_path)
    except ValueError as exc:
        raise PathJailError(str(exc), error_code="PATH_TRAVERSAL_BLOCKED") from exc

    # Walk every segment from root_resolved downward to reject any symlink traversal
    cursor = root_resolved
    for part in rel_posix.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            raise PathJailError(
                f"Symlink component blocked inside export jail: {cursor}",
                error_code="PATH_TRAVERSAL_BLOCKED",
            )

    candidate = cursor.resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as exc:
        raise PathJailError(
            f"Resolved export path escaped jail root: {dest_rel_path!r}",
            error_code="PATH_TRAVERSAL_BLOCKED",
        ) from exc

    if candidate == root_resolved:
        raise PathJailError(
            "Export destination cannot be export_root itself",
            error_code="PATH_TRAVERSAL_BLOCKED",
        )
    return candidate


def build_ro_crate_manifest(
    bundle_meta: dict[str, Any],
    ledger: dict[str, Any],
    artifact_entries: list[dict[str, Any]],
    *,
    env_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a spec-compliant RO-Crate 1.1 JSON-LD manifest with SHA-256 file provenance."""
    bundle_id = str(bundle_meta.get("bundle_id") or ledger.get("bundle_id") or "bndl_unknown")
    title = str(bundle_meta.get("title") or f"ManuSift Reproduction Crate ({bundle_id})")
    pub_date = str(bundle_meta.get("pub_date") or "")
    doi = str(bundle_meta.get("doi") or "")
    license_uri = str(bundle_meta.get("license") or "https://spdx.org/licenses/CC-BY-4.0")

    achieved_tier = str(ledger.get("achieved_tier") or "L0_EPISTEMIC_AUDIT")
    ceiling_tier = str(ledger.get("ceiling_tier") or achieved_tier)
    verdict = str(ledger.get("verdict") or "recorded")

    sorted_entries = sorted(artifact_entries, key=lambda e: str(e.get("rel_path") or ""))
    has_part = [
        {"@id": str(entry["rel_path"])} for entry in sorted_entries if entry.get("rel_path")
    ]

    env_digest = str((env_spec or {}).get("env_digest") or "env_unspecified")
    env_policy = (env_spec or {}).get("time_travel_policy") or {}
    anchor_date = str(env_policy.get("anchor_date") or (env_spec or {}).get("anchor_date") or "")

    descriptor_entity: dict[str, Any] = {
        "@id": "ro-crate-metadata.json",
        "@type": "CreativeWork",
        "conformsTo": {"@id": RO_CRATE_SPEC_URI},
        "about": {"@id": "./"},
    }

    root_dataset: dict[str, Any] = {
        "@id": "./",
        "@type": "Dataset",
        "name": f"Reproduction Bundle: {title}",
        "description": (
            f"Deterministic offline paper-reproduction replay crate for {bundle_id} "
            f"(achieved={achieved_tier}, ceiling={ceiling_tier}, verdict={verdict})."
        ),
        "license": license_uri,
        "hasPart": has_part,
        "mentions": [
            {"@id": "#paper"},
            {"@id": "#environment"},
            {"@id": "#reproduction-action"},
        ],
    }
    if pub_date:
        root_dataset["datePublished"] = pub_date

    paper_entity: dict[str, Any] = {
        "@id": "#paper",
        "@type": "ScholarlyArticle",
        "name": title,
        "identifier": doi or bundle_id,
        "manusift:bundleId": bundle_id,
    }
    if pub_date:
        paper_entity["datePublished"] = pub_date

    env_entity: dict[str, Any] = {
        "@id": "#environment",
        "@type": "SoftwareApplication",
        "name": f"ManuSift Time-Travel Environment ({env_digest})",
        "softwareVersion": "0.4.0",
        "identifier": env_digest,
    }
    if anchor_date:
        env_entity["dateModified"] = anchor_date
    if env_spec:
        env_entity["manusift:activeEcosystems"] = list(env_spec.get("active_ecosystems") or [])

    action_status = (
        "http://schema.org/CompletedActionStatus"
        if verdict not in ("failed", "error")
        else "http://schema.org/FailedActionStatus"
    )
    create_action: dict[str, Any] = {
        "@id": "#reproduction-action",
        "@type": "CreateAction",
        "name": f"Deterministic Reproduction Audit ({bundle_id})",
        "object": {"@id": "#paper"},
        "instrument": {"@id": "#environment"},
        "result": has_part,
        "actionStatus": action_status,
        "additionalProperty": [
            {"@type": "PropertyValue", "name": "achieved_tier", "value": achieved_tier},
            {"@type": "PropertyValue", "name": "ceiling_tier", "value": ceiling_tier},
            {"@type": "PropertyValue", "name": "verdict", "value": verdict},
            {"@type": "PropertyValue", "name": "never_guessed", "value": True},
        ],
    }

    graph: list[dict[str, Any]] = [
        descriptor_entity,
        root_dataset,
        paper_entity,
        env_entity,
        create_action,
    ]

    for entry in sorted_entries:
        rel_path = str(entry.get("rel_path") or "")
        if not rel_path:
            continue
        file_entity: dict[str, Any] = {
            "@id": rel_path,
            "@type": "File",
            "name": Path(rel_path).name,
            "encodingFormat": str(entry.get("mime_type") or "application/octet-stream"),
            "contentSize": str(int(entry.get("bytes", 0))),
            "sha256": str(entry.get("sha256") or ""),
        }
        if entry.get("sha256"):
            file_entity["manusift:casUri"] = f"manusift://cas/{entry['sha256']}"
        graph.append(file_entity)

    return {
        "@context": RO_CRATE_CONTEXT,
        "@graph": graph,
    }


def build_bco_skeleton(
    bundle_meta: dict[str, Any],
    ledger: dict[str, Any],
    env_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build an IEEE 2791-2020 BioCompute Object (BCO) JSON skeleton."""
    bundle_id = str(bundle_meta.get("bundle_id") or ledger.get("bundle_id") or "bndl_unknown")
    title = str(bundle_meta.get("title") or f"ManuSift BCO ({bundle_id})")
    pub_date = str(bundle_meta.get("pub_date") or "1970-01-01")
    license_uri = str(bundle_meta.get("license") or "https://spdx.org/licenses/CC-BY-4.0")

    achieved_tier = str(ledger.get("achieved_tier") or "L0_EPISTEMIC_AUDIT")
    ceiling_tier = str(ledger.get("ceiling_tier") or achieved_tier)
    verdict = str(ledger.get("verdict") or "recorded")
    blockers = list(ledger.get("blockers") or [])
    checks = list(ledger.get("checks") or [])

    env_policy = (env_spec or {}).get("time_travel_policy") or {}
    det_env = dict((env_spec or {}).get("determinism_env") or {})
    ecosystems = list((env_spec or {}).get("active_ecosystems") or [])

    domains: dict[str, Any] = {
        "provenance_domain": {
            "name": title,
            "version": "0.4.0",
            "review": [],
            "derived_from": str(bundle_meta.get("doi") or bundle_meta.get("primary_sha256") or ""),
            "created": f"{pub_date}T00:00:00Z",
            "modified": f"{pub_date}T00:00:00Z",
            "contributors": [
                {
                    "name": "ManuSift Deterministic Reproduction Pipeline",
                    "contribution": ["authoredBy"],
                }
            ],
            "license": license_uri,
        },
        "usability_domain": [
            f"Deterministic paper reproduction record for {bundle_id}.",
            f"Achieved tier: {achieved_tier}; Epistemic ceiling: {ceiling_tier}; Verdict: {verdict}.",
            "Generated with never_guessed=True and zero hidden LLM calls.",
        ],
        "description_domain": {
            "keywords": sorted({"reproducibility", "manusift", achieved_tier.lower(), *ecosystems}),
            "pipeline_steps": [
                {
                    "step_number": idx + 1,
                    "name": str(chk.get("check_id") or f"check_{idx + 1}"),
                    "description": str(chk.get("summary") or chk.get("category") or "verification"),
                    "version": "0.4.0",
                }
                for idx, chk in enumerate(checks)
            ],
        },
        "execution_domain": {
            "script": [
                {
                    "uri": {
                        "uri": str(
                            (env_spec or {}).get("dockerfile_uri") or "manusift://env/Dockerfile"
                        ),
                        "filename": "Dockerfile",
                    }
                }
            ],
            "script_driver": "manusift-sandbox 0.4.0 (--network=none)",
            "software_prerequisites": [
                {
                    "name": eco,
                    "version": str(env_policy.get("anchor_date") or "pinned"),
                    "uri": {"uri": f"manusift://ecosystem/{eco}"},
                }
                for eco in sorted(ecosystems)
            ],
            "external_data_endpoints": [],
            "environment_variables": det_env,
        },
        "io_domain": {
            "input_subdomain": [
                {
                    "uri": {
                        "uri": f"manusift://bundle/{bundle_id}/outline",
                        "filename": str(bundle_meta.get("primary_path") or f"{bundle_id}.pdf"),
                    }
                }
            ],
            "output_subdomain": [
                {
                    "mediatype": "application/json",
                    "uri": {
                        "uri": f"manusift://ledger/{bundle_id}/report",
                        "filename": "ledger.json",
                    },
                }
            ],
        },
        "error_domain": {
            "empirical_error": {
                "achieved_tier": achieved_tier,
                "ceiling_tier": ceiling_tier,
                "verdict": verdict,
                "blocker_count": len(blockers),
            },
            "algorithmic_error": {
                "never_guessed": True,
                "blockers": blockers,
            },
        },
    }

    etag = hashlib.sha256(
        json.dumps(domains, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

    return {
        "object_id": f"manusift://bco/{bundle_id}",
        "spec_version": BCO_SPEC_VERSION,
        "etag": etag,
        **domains,
    }


def _json_bytes(payload: Any) -> bytes:
    return (json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _read_verified_cas_bytes(cas_store: CasStore, sha256_hex: str) -> bytes:
    want = sha256_hex.strip().lower()
    raw = cas_store.get_bytes(want)
    actual = hashlib.sha256(raw).hexdigest()
    if actual != want:
        raise ValueError(f"CAS integrity mismatch for {want}: computed {actual}")
    return raw


def export_cas_bundle(
    cas_store: CasStore,
    export_root: str | Path,
    dest_rel_path: str,
    *,
    export_format: str,
    sha256: str | None = None,
    bundle_meta: dict[str, Any] | None = None,
    ledger: dict[str, Any] | None = None,
    env_spec: dict[str, Any] | None = None,
    extra_blobs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Export verified CAS blobs, lockfiles, recipes, or RO-Crate 1.1 + BCO bundles inside jail."""
    fmt = export_format.strip().lower()
    if fmt not in SUPPORTED_EXPORT_FORMATS:
        raise ValueError(
            f"Unsupported export_format {export_format!r}; "
            f"expected one of {sorted(SUPPORTED_EXPORT_FORMATS)}"
        )

    dest_path = resolve_jailed_export_path(export_root, dest_rel_path)

    if fmt == "artifact":
        if not sha256:
            raise ValueError("export_format='artifact' requires sha256")
        raw = _read_verified_cas_bytes(cas_store, sha256)
        atomic_write_bytes(dest_path, raw)
        digest = hashlib.sha256(raw).hexdigest()
        return {
            "ok": True,
            "exported_path": str(dest_path),
            "sha256": digest,
            "bytes": len(raw),
            "files_written": [dest_path.name],
            "format": fmt,
        }

    if fmt == "lockfile":
        if sha256:
            raw = _read_verified_cas_bytes(cas_store, sha256)
        elif env_spec and env_spec.get("lockfile_sha256"):
            raw = _read_verified_cas_bytes(cas_store, str(env_spec["lockfile_sha256"]))
        elif env_spec and env_spec.get("lockfile_text"):
            raw = str(env_spec["lockfile_text"]).encode("utf-8")
        else:
            raise ValueError(
                "export_format='lockfile' requires sha256 or env_spec with lockfile_sha256/lockfile_text"
            )
        atomic_write_bytes(dest_path, raw)
        digest = hashlib.sha256(raw).hexdigest()
        return {
            "ok": True,
            "exported_path": str(dest_path),
            "sha256": digest,
            "bytes": len(raw),
            "files_written": [dest_path.name],
            "format": fmt,
        }

    if fmt == "container_recipe":
        if sha256:
            raw = _read_verified_cas_bytes(cas_store, sha256)
            atomic_write_bytes(dest_path, raw)
            digest = hashlib.sha256(raw).hexdigest()
            return {
                "ok": True,
                "exported_path": str(dest_path),
                "sha256": digest,
                "bytes": len(raw),
                "files_written": [dest_path.name],
                "format": fmt,
            }
        if not env_spec:
            raise ValueError("export_format='container_recipe' requires sha256 or env_spec")

        written_entries: list[tuple[str, str, int]] = []
        dest_path.mkdir(parents=True, exist_ok=True)
        dockerfile_bytes: bytes | None = None
        if env_spec.get("dockerfile_sha256"):
            dockerfile_bytes = _read_verified_cas_bytes(
                cas_store, str(env_spec["dockerfile_sha256"])
            )
        elif env_spec.get("dockerfile"):
            dockerfile_bytes = str(env_spec["dockerfile"]).encode("utf-8")

        apptainer_bytes: bytes | None = None
        if env_spec.get("apptainer_sha256"):
            apptainer_bytes = _read_verified_cas_bytes(cas_store, str(env_spec["apptainer_sha256"]))
        elif env_spec.get("apptainer_def"):
            apptainer_bytes = str(env_spec["apptainer_def"]).encode("utf-8")

        if dockerfile_bytes is not None:
            df_target = resolve_jailed_export_path(dest_path, "Dockerfile")
            atomic_write_bytes(df_target, dockerfile_bytes)
            written_entries.append(
                ("Dockerfile", hashlib.sha256(dockerfile_bytes).hexdigest(), len(dockerfile_bytes))
            )
        if apptainer_bytes is not None:
            ap_target = resolve_jailed_export_path(dest_path, "Apptainer.def")
            atomic_write_bytes(ap_target, apptainer_bytes)
            written_entries.append(
                (
                    "Apptainer.def",
                    hashlib.sha256(apptainer_bytes).hexdigest(),
                    len(apptainer_bytes),
                )
            )
        if not written_entries:
            raise ValueError("env_spec contained neither Dockerfile nor Apptainer.def content")

        written_entries.sort(key=lambda t: t[0])
        agg_sha = hashlib.sha256(
            "\n".join(f"{name}:{h}" for name, h, _ in written_entries).encode("utf-8")
        ).hexdigest()
        return {
            "ok": True,
            "exported_path": str(dest_path),
            "sha256": agg_sha,
            "bytes": sum(sz for _, _, sz in written_entries),
            "files_written": [name for name, _, _ in written_entries],
            "format": fmt,
        }

    # fmt in ("offline_replay_crate", "ro_crate")
    meta = dict(bundle_meta or {})
    led = dict(ledger or {})
    dest_path.mkdir(parents=True, exist_ok=True)

    artifact_entries: list[dict[str, Any]] = []
    files_written: list[str] = []
    total_bytes = 0

    def _write_crate_file(rel_name: str, data: bytes, mime_type: str) -> None:
        nonlocal total_bytes
        target = resolve_jailed_export_path(dest_path, rel_name)
        atomic_write_bytes(target, data)
        file_sha = hashlib.sha256(data).hexdigest()
        total_bytes += len(data)
        files_written.append(rel_name)
        artifact_entries.append(
            {
                "rel_path": rel_name,
                "sha256": file_sha,
                "bytes": len(data),
                "mime_type": mime_type,
            }
        )

    _write_crate_file("ledger.json", _json_bytes(led), "application/json")

    if env_spec is not None:
        _write_crate_file("env_spec.json", _json_bytes(env_spec), "application/json")
        if env_spec.get("dockerfile_sha256"):
            _write_crate_file(
                "env/Dockerfile",
                _read_verified_cas_bytes(cas_store, str(env_spec["dockerfile_sha256"])),
                "text/plain",
            )
        elif env_spec.get("dockerfile"):
            _write_crate_file(
                "env/Dockerfile",
                str(env_spec["dockerfile"]).encode("utf-8"),
                "text/plain",
            )
        if env_spec.get("apptainer_sha256"):
            _write_crate_file(
                "env/Apptainer.def",
                _read_verified_cas_bytes(cas_store, str(env_spec["apptainer_sha256"])),
                "text/plain",
            )
        elif env_spec.get("apptainer_def"):
            _write_crate_file(
                "env/Apptainer.def",
                str(env_spec["apptainer_def"]).encode("utf-8"),
                "text/plain",
            )
        if env_spec.get("lockfile_sha256"):
            _write_crate_file(
                "env/lockfile.txt",
                _read_verified_cas_bytes(cas_store, str(env_spec["lockfile_sha256"])),
                "text/plain",
            )

    for blob_entry in sorted(extra_blobs or [], key=lambda e: str(e.get("rel_path") or "")):
        rel = str(blob_entry.get("rel_path") or "")
        blob_sha = str(blob_entry.get("sha256") or "")
        mime = str(blob_entry.get("mime_type") or "application/octet-stream")
        if not rel or not blob_sha:
            raise ValueError(f"Each extra_blobs entry requires rel_path and sha256: {blob_entry!r}")
        raw_blob = _read_verified_cas_bytes(cas_store, blob_sha)
        _write_crate_file(rel, raw_blob, mime)

    bco_payload = build_bco_skeleton(meta, led, env_spec=env_spec)
    _write_crate_file("bco.json", _json_bytes(bco_payload), "application/json")

    ro_crate_manifest = build_ro_crate_manifest(meta, led, artifact_entries, env_spec=env_spec)
    manifest_bytes = _json_bytes(ro_crate_manifest)
    manifest_target = resolve_jailed_export_path(dest_path, "ro-crate-metadata.json")
    atomic_write_bytes(manifest_target, manifest_bytes)
    manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()
    total_bytes += len(manifest_bytes)
    files_written.append("ro-crate-metadata.json")

    files_written.sort()
    summary_sha = hashlib.sha256(
        "\n".join(
            [
                *(
                    f"{e['rel_path']}:{e['sha256']}"
                    for e in sorted(artifact_entries, key=lambda x: str(x["rel_path"]))
                ),
                f"ro-crate-metadata.json:{manifest_sha}",
            ]
        ).encode("utf-8")
    ).hexdigest()

    return {
        "ok": True,
        "exported_path": str(dest_path),
        "sha256": summary_sha,
        "manifest_sha256": manifest_sha,
        "bytes": total_bytes,
        "files_written": files_written,
        "format": fmt,
    }


__all__ = [
    "BCO_SPEC_VERSION",
    "RO_CRATE_CONTEXT",
    "RO_CRATE_SPEC_URI",
    "SUPPORTED_EXPORT_FORMATS",
    "PathJailError",
    "build_bco_skeleton",
    "build_ro_crate_manifest",
    "export_cas_bundle",
    "resolve_jailed_export_path",
]
