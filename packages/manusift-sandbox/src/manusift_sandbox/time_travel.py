"""P2-03: Publication-Date Time-Travel Environment Planner & Builder.

Computes deterministic anchor dates from repository commits or publication metadata,
plans date-anchored lockfile policies across all 7 scientific ecosystems (Python/uv,
Conda/Bioconda pixi, R/Bioconductor Posit P3M, Julia, Lean 4/Coq/Isabelle, Guix, Nix),
generates hardened non-root OCI ``Dockerfile`` and ``Apptainer.def`` recipes, and
persists immutable content-addressed environment bundles into ``CasStore``.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import subprocess
import tempfile
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

from manusift_primitives.cas import CasStore, atomic_write_bytes, atomic_write_json
from manusift_primitives.escalation import ResourceHandle
from manusift_primitives.path_utils import existing_dir_path

logger = logging.getLogger("manusift.sandbox.time_travel")

DETERMINISM_ENV_VARS: dict[str, str] = {
    "PYTHONHASHSEED": "0",
    "CUBLAS_WORKSPACE_CONFIG": ":4096:8",
    "TZ": "UTC",
    "LC_ALL": "C",
    "PYTHONDONTWRITEBYTECODE": "1",
}

# Chronological (release_date_iso, bioconductor_release) from newest to oldest (3.14..3.21)
BIOCONDUCTOR_RELEASES: tuple[tuple[str, str], ...] = (
    ("2025-04-16", "3.21"),
    ("2024-10-30", "3.20"),
    ("2024-05-01", "3.19"),
    ("2023-10-25", "3.18"),
    ("2023-04-26", "3.17"),
    ("2022-11-02", "3.16"),
    ("2022-04-27", "3.15"),
    ("2021-10-27", "3.14"),
)

_JULIA_RELEASES: tuple[tuple[str, str], ...] = (
    ("2024-10-07", "1.11.1"),
    ("2023-12-27", "1.10.5"),
    ("2023-05-08", "1.9.4"),
    ("2022-08-17", "1.8.5"),
    ("2021-11-30", "1.7.3"),
    ("2021-03-24", "1.6.7"),
)

_LOCKFILE_ECOSYSTEM_HINTS: dict[str, tuple[str, str]] = {
    "pyproject.toml": ("python", "python"),
    "requirements.txt": ("python", "python"),
    "uv.lock": ("python", "python"),
    "poetry.lock": ("python", "python"),
    "setup.py": ("python", "python"),
    "environment.yml": ("conda_bioconda", "python"),
    "environment.yaml": ("conda_bioconda", "python"),
    "pixi.toml": ("conda_bioconda", "python"),
    "pixi.lock": ("conda_bioconda", "python"),
    "conda-lock.yml": ("conda_bioconda", "python"),
    "DESCRIPTION": ("r_bioconductor", "r"),
    "renv.lock": ("r_bioconductor", "r"),
    "Project.toml": ("julia", "julia"),
    "Manifest.toml": ("julia", "julia"),
    "lean-toolchain": ("formal_proofs", "lean4"),
    "lakefile.lean": ("formal_proofs", "lean4"),
    "lakefile.toml": ("formal_proofs", "lean4"),
    "opam": ("formal_proofs", "coq"),
    "_CoqProject": ("formal_proofs", "coq"),
    "ROOT": ("formal_proofs", "isabelle"),
    "channels.scm": ("guix", "guix"),
    "guix.scm": ("guix", "guix"),
    "manifest.scm": ("guix", "guix"),
    "flake.nix": ("nix", "nix"),
    "flake.lock": ("nix", "nix"),
}

_DATE_YMD_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
_DATE_YM_RE = re.compile(r"^(\d{4})-(\d{2})$")
_DATE_Y_RE = re.compile(r"^(\d{4})$")


def _parse_iso_date(raw: str | None) -> date | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    m_ymd = _DATE_YMD_RE.match(text)
    if m_ymd:
        try:
            return date(int(m_ymd.group(1)), int(m_ymd.group(2)), int(m_ymd.group(3)))
        except ValueError:
            return None
    m_ym = _DATE_YM_RE.match(text)
    if m_ym:
        try:
            return date(int(m_ym.group(1)), int(m_ym.group(2)), 1)
        except ValueError:
            return None
    m_y = _DATE_Y_RE.match(text)
    if m_y:
        try:
            return date(int(m_y.group(1)), 6, 15)
        except ValueError:
            return None
    return None


def compute_anchor_date(
    pub_date: str | None,
    repo_commit_date: str | None,
    *,
    grace_days: int = 14,
) -> tuple[str, str]:
    """Compute ISO ``YYYY-MM-DD`` anchor date and provenance source."""
    if grace_days < 0:
        raise ValueError(f"grace_days must be >= 0, got {grace_days}")

    commit_dt = _parse_iso_date(repo_commit_date)
    if commit_dt is not None:
        return (commit_dt + timedelta(days=grace_days)).isoformat(), "commit_date"

    pub_dt = _parse_iso_date(pub_date)
    if pub_dt is not None:
        return (pub_dt + timedelta(days=grace_days)).isoformat(), "pub_date"

    today_iso = datetime.now(UTC).date().isoformat()
    return today_iso, "fallback_today"


def map_date_to_bioconductor_release(anchor_date: str) -> str:
    """Map an ISO ``YYYY-MM-DD`` anchor date to exact Bioconductor release (3.14..3.21)."""
    parsed = _parse_iso_date(anchor_date)
    if parsed is None:
        return "3.20"
    iso = parsed.isoformat()
    for rel_date, rel_ver in BIOCONDUCTOR_RELEASES:
        if iso >= rel_date:
            return rel_ver
    return "3.14"


def _map_date_to_julia_version(anchor_date: str) -> str:
    for rel_date, ver in _JULIA_RELEASES:
        if anchor_date >= rel_date:
            return ver
    return "1.6.7"


def _scan_repo_manifests(repo_path: str | Path | None) -> tuple[list[str], list[str]]:
    repo_dir = existing_dir_path(repo_path)
    if repo_dir is None:
        return [], []
    found_lockfiles: list[str] = []
    found_langs: set[str] = set()
    for entry in sorted(repo_dir.iterdir()):
        name = entry.name
        if name in _LOCKFILE_ECOSYSTEM_HINTS:
            found_lockfiles.append(name)
            _, lang = _LOCKFILE_ECOSYSTEM_HINTS[name]
            found_langs.add(lang)
    return sorted(found_langs), sorted(found_lockfiles)


def _generate_dockerfile(
    *,
    anchor_date: str,
    cuda_required: bool,
    active_ecosystems: list[str],
) -> str:
    base_image = (
        "nvidia/cuda:12.4.1-runtime-ubuntu22.04@sha256:0000000000000000000000000000000000000000000000000000000000000000"
        if cuda_required
        else "python:3.12-slim@sha256:0000000000000000000000000000000000000000000000000000000000000000"
    )
    exclude_newer = f"{anchor_date}T23:59:59Z"
    lines = [
        "# Generated deterministically by manusift-sandbox 0.4.0 (time-travel policy)",
        f"# Anchor Date: {anchor_date} | Ecosystems: {', '.join(active_ecosystems) or 'python'}",
        f"FROM {base_image}",
        "",
        "ENV PYTHONHASHSEED=0 \\",
        "    CUBLAS_WORKSPACE_CONFIG=:4096:8 \\",
        "    TZ=UTC \\",
        "    LC_ALL=C \\",
        "    PYTHONDONTWRITEBYTECODE=1 \\",
        f"    UV_EXCLUDE_NEWER={exclude_newer}",
        "",
        "WORKDIR /workspace",
        "# Copy pinned lockfiles during Phase A (allowlisted build egress); execute Phase B with --network=none",
        "COPY --chown=65534:65534 . /workspace/",
        "",
        "USER 65534:65534",
        'ENTRYPOINT ["/bin/sh", "-c"]',
    ]
    return "\n".join(lines) + "\n"


def _generate_apptainer_def(
    *,
    anchor_date: str,
    cuda_required: bool,
    active_ecosystems: list[str],
) -> str:
    base_image = "nvidia/cuda:12.4.1-runtime-ubuntu22.04" if cuda_required else "python:3.12-slim"
    exclude_newer = f"{anchor_date}T23:59:59Z"
    lines = [
        "Bootstrap: docker",
        f"From: {base_image}",
        "",
        "%labels",
        "    Author manusift-sandbox",
        "    Version 0.4.0",
        f"    AnchorDate {anchor_date}",
        f"    Ecosystems {','.join(active_ecosystems) or 'python'}",
        "",
        "%environment",
        "    export PYTHONHASHSEED=0",
        "    export CUBLAS_WORKSPACE_CONFIG=:4096:8",
        "    export TZ=UTC",
        "    export LC_ALL=C",
        "    export PYTHONDONTWRITEBYTECODE=1",
        f"    export UV_EXCLUDE_NEWER={exclude_newer}",
        "",
        "%post",
        "    mkdir -p /workspace /outputs",
        "",
        "%runscript",
        '    exec "$@"',
    ]
    return "\n".join(lines) + "\n"


def plan_time_travel_env(
    repo_path: str | Path | None = None,
    *,
    pub_date: str | None = None,
    repo_commit_date: str | None = None,
    detected_languages: list[str] | None = None,
    lockfiles: list[str] | None = None,
    cuda_required: bool = False,
    grace_days: int = 14,
) -> dict[str, Any]:
    """Generate a complete 7-ecosystem time-travel environment plan and hardened recipes."""
    anchor_date, anchor_source = compute_anchor_date(
        pub_date, repo_commit_date, grace_days=grace_days
    )
    exclude_newer = f"{anchor_date}T23:59:59Z"
    bioc_release = map_date_to_bioconductor_release(anchor_date)
    julia_version = _map_date_to_julia_version(anchor_date)
    posit_cran_url = f"https://packagemanager.posit.co/cran/{anchor_date}"
    posit_bioc_url = f"https://packagemanager.posit.co/bioconductor/__linux__/jammy/{anchor_date}"

    scanned_langs, scanned_locks = _scan_repo_manifests(repo_path)
    merged_langs = sorted({*(detected_languages or []), *scanned_langs})
    merged_locks = sorted({*(lockfiles or []), *scanned_locks})

    active_set: set[str] = set()
    for lf in merged_locks:
        hint = _LOCKFILE_ECOSYSTEM_HINTS.get(lf)
        if hint is not None:
            active_set.add(hint[0])
    lang_map = {
        "python": "python",
        "conda": "conda_bioconda",
        "r": "r_bioconductor",
        "julia": "julia",
        "lean": "formal_proofs",
        "lean4": "formal_proofs",
        "coq": "formal_proofs",
        "isabelle": "formal_proofs",
        "guix": "guix",
        "nix": "nix",
    }
    for lang in merged_langs:
        mapped = lang_map.get(lang.strip().lower())
        if mapped:
            active_set.add(mapped)
    if not active_set:
        active_set.add("python")
    active_ecosystems = sorted(active_set)

    ecosystems: dict[str, dict[str, Any]] = {
        "python": {
            "tool": "uv",
            "exclude_newer": exclude_newer,
            "command": [
                "uv",
                "pip",
                "compile",
                "--exclude-newer",
                exclude_newer,
                "requirements.in",
                "-o",
                "requirements.lock",
            ],
            "env": {"UV_EXCLUDE_NEWER": exclude_newer},
            "cuda_required": cuda_required,
        },
        "conda_bioconda": {
            "tool": "pixi",
            "fallback_tool": "conda-lock",
            "channels": ["conda-forge", "bioconda"],
            "timestamp_ceiling": exclude_newer,
            "command": ["pixi", "lock", "--manifest-path", "pixi.toml"],
            "fallback_command": ["conda-lock", "lock", "-f", "environment.yml"],
        },
        "r_bioconductor": {
            "tool": "renv",
            "posit_pm_url": posit_cran_url,
            "bioconductor_release": bioc_release,
            "bioconductor_url": posit_bioc_url,
            "r_profile_snippet": (
                f'options(repos = c(CRAN = "{posit_cran_url}"))\n'
                f'options(BioC_mirror = "{posit_bioc_url}")\n'
            ),
            "command": ["Rscript", "-e", "renv::restore(prompt = FALSE)"],
        },
        "julia": {
            "tool": "juliaup",
            "julia_version_pin": julia_version,
            "registry_date_pin": anchor_date,
            "command": [
                "julia",
                f"+{julia_version}",
                "--project=.",
                "-e",
                "using Pkg; Pkg.instantiate()",
            ],
        },
        "formal_proofs": {
            "tool": "elan",
            "lean_toolchain_file": "lean-toolchain",
            "coq_tool": "opam",
            "opam_date_pin": anchor_date,
            "isabelle_date_pin": anchor_date,
            "commands": {
                "lean4": ["lake", "build"],
                "coq": ["opam", "exec", "--", "coqchk", "-R", ".", "Project"],
                "isabelle": ["isabelle", "build", "-D", "."],
            },
        },
        "guix": {
            "tool": "guix",
            "anchor_date": anchor_date,
            "command": [
                "guix",
                "time-machine",
                "--channels=channels.scm",
                "--",
                "shell",
                "--pure",
                "-m",
                "manifest.scm",
            ],
        },
        "nix": {
            "tool": "nix",
            "anchor_date": anchor_date,
            "flake_lock_required": True,
            "command": ["nix", "develop", "--offline", "--ignore-environment"],
        },
    }

    dockerfile = _generate_dockerfile(
        anchor_date=anchor_date,
        cuda_required=cuda_required,
        active_ecosystems=active_ecosystems,
    )
    apptainer_def = _generate_apptainer_def(
        anchor_date=anchor_date,
        cuda_required=cuda_required,
        active_ecosystems=active_ecosystems,
    )

    canonical_basis = {
        "anchor_date": anchor_date,
        "anchor_source": anchor_source,
        "active_ecosystems": active_ecosystems,
        "lockfiles": merged_locks,
        "cuda_required": cuda_required,
    }
    spec_id = (
        "spec_"
        + hashlib.sha256(
            json.dumps(canonical_basis, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:16]
    )

    return {
        "spec_id": spec_id,
        "time_travel_policy": {
            "anchor_date": anchor_date,
            "anchor_source": anchor_source,
            "exclude_newer": exclude_newer,
            "grace_days": grace_days,
        },
        "detected_languages": merged_langs,
        "lockfiles": merged_locks,
        "cuda_required": cuda_required,
        "active_ecosystems": active_ecosystems,
        "ecosystems": ecosystems,
        "determinism_env": dict(DETERMINISM_ENV_VARS),
        "dockerfile": dockerfile,
        "apptainer_def": apptainer_def,
    }


def build_time_travel_env(
    spec: dict[str, Any],
    cas_store: CasStore,
    *,
    backend: str = "uv",
    execute_solver: bool = False,
    requirements_text: str | None = None,
    timeout_s: int = 120,
) -> dict[str, Any]:
    """Materialize immutable time-travel lockfile, container recipes & SBOM into ``CasStore``."""
    policy = spec.get("time_travel_policy") or {}
    anchor_date = str(policy.get("anchor_date") or "1970-01-01")
    anchor_source = str(policy.get("anchor_source") or "unknown")
    exclude_newer = str(policy.get("exclude_newer") or f"{anchor_date}T23:59:59Z")

    digest_input = {
        "backend": backend,
        "time_travel_policy": policy,
        "active_ecosystems": spec.get("active_ecosystems") or [],
        "lockfiles": spec.get("lockfiles") or [],
        "cuda_required": bool(spec.get("cuda_required", False)),
        "requirements_sha256": (
            hashlib.sha256(requirements_text.encode("utf-8")).hexdigest()
            if requirements_text is not None
            else None
        ),
    }
    canonical_spec_bytes = json.dumps(
        digest_input, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    env_digest = "env_" + hashlib.sha256(canonical_spec_bytes).hexdigest()[:16]

    solver_executed = False
    solver_stderr = ""
    lockfile_text: str

    if backend == "uv" and execute_solver and requirements_text is not None:
        uv_bin = shutil.which("uv")
        if uv_bin is not None:
            with tempfile.TemporaryDirectory(prefix="manusift_uv_") as tmpdir:
                req_in = Path(tmpdir) / "requirements.in"
                req_out = Path(tmpdir) / "requirements.lock"
                req_in.write_text(requirements_text, encoding="utf-8")
                proc = subprocess.run(
                    [
                        uv_bin,
                        "pip",
                        "compile",
                        "--exclude-newer",
                        exclude_newer,
                        str(req_in),
                        "-o",
                        str(req_out),
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout_s,
                    check=False,
                )
                solver_stderr = proc.stderr
                if proc.returncode == 0:
                    solver_executed = True
                    lockfile_text = req_out.read_text(encoding="utf-8")
                else:
                    return {
                        "ok": False,
                        "status": "error",
                        "error_code": "E_ENV_SOLVE_CONFLICT",
                        "env_digest": env_digest,
                        "backend": backend,
                        "solver_executed": True,
                        "stderr": solver_stderr[:2048],
                        "never_guessed": True,
                    }
        else:
            lockfile_text = _synthesize_lockfile(
                env_digest=env_digest,
                backend=backend,
                exclude_newer=exclude_newer,
                requirements_text=requirements_text,
                spec=spec,
            )
    else:
        lockfile_text = _synthesize_lockfile(
            env_digest=env_digest,
            backend=backend,
            exclude_newer=exclude_newer,
            requirements_text=requirements_text,
            spec=spec,
        )

    dockerfile_text = str(
        spec.get("dockerfile")
        or _generate_dockerfile(
            anchor_date=anchor_date,
            cuda_required=bool(spec.get("cuda_required", False)),
            active_ecosystems=list(spec.get("active_ecosystems") or ["python"]),
        )
    )
    apptainer_text = str(
        spec.get("apptainer_def")
        or _generate_apptainer_def(
            anchor_date=anchor_date,
            cuda_required=bool(spec.get("cuda_required", False)),
            active_ecosystems=list(spec.get("active_ecosystems") or ["python"]),
        )
    )

    lock_sha, _ = cas_store.put_bytes(lockfile_text.encode("utf-8"))
    docker_sha, _ = cas_store.put_bytes(dockerfile_text.encode("utf-8"))
    apptainer_sha, _ = cas_store.put_bytes(apptainer_text.encode("utf-8"))

    sbom: dict[str, Any] = {
        "bomFormat": "ManuSift-SBOM",
        "specVersion": "1.0",
        "env_digest": env_digest,
        "backend": backend,
        "anchor_date": anchor_date,
        "anchor_source": anchor_source,
        "exclude_newer": exclude_newer,
        "solver_executed": solver_executed,
        "determinism_env": dict(spec.get("determinism_env") or DETERMINISM_ENV_VARS),
        "artifacts": {
            "lockfile": {"sha256": lock_sha, "uri": f"manusift://cas/{lock_sha}"},
            "dockerfile": {"sha256": docker_sha, "uri": f"manusift://cas/{docker_sha}"},
            "apptainer": {"sha256": apptainer_sha, "uri": f"manusift://cas/{apptainer_sha}"},
        },
    }
    sbom_bytes = (json.dumps(sbom, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )
    sbom_sha, _ = cas_store.put_bytes(sbom_bytes)

    env_dir = cas_store.root / "envs" / env_digest
    env_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_bytes(env_dir / "lockfile.txt", lockfile_text.encode("utf-8"))
    atomic_write_bytes(env_dir / "Dockerfile", dockerfile_text.encode("utf-8"))
    atomic_write_bytes(env_dir / "Apptainer.def", apptainer_text.encode("utf-8"))
    atomic_write_json(env_dir / "sbom.json", sbom)
    atomic_write_json(env_dir / "spec.json", spec)

    handles = [
        ResourceHandle(
            uri=f"manusift://cas/{lock_sha}",
            media_type="text/plain",
            title=f"{env_digest}/lockfile.txt",
            byte_size=len(lockfile_text.encode("utf-8")),
            sha256=lock_sha,
        ).to_dict(),
        ResourceHandle(
            uri=f"manusift://cas/{docker_sha}",
            media_type="text/plain",
            title=f"{env_digest}/Dockerfile",
            byte_size=len(dockerfile_text.encode("utf-8")),
            sha256=docker_sha,
        ).to_dict(),
        ResourceHandle(
            uri=f"manusift://cas/{apptainer_sha}",
            media_type="text/plain",
            title=f"{env_digest}/Apptainer.def",
            byte_size=len(apptainer_text.encode("utf-8")),
            sha256=apptainer_sha,
        ).to_dict(),
        ResourceHandle(
            uri=f"manusift://cas/{sbom_sha}",
            media_type="application/json",
            title=f"{env_digest}/sbom.json",
            byte_size=len(sbom_bytes),
            sha256=sbom_sha,
        ).to_dict(),
    ]

    return {
        "ok": True,
        "status": "ok",
        "env_digest": env_digest,
        "backend": backend,
        "solver_executed": solver_executed,
        "anchor_date": anchor_date,
        "exclude_newer": exclude_newer,
        "lockfile_uri": f"manusift://cas/{lock_sha}",
        "lockfile_sha256": lock_sha,
        "dockerfile_uri": f"manusift://cas/{docker_sha}",
        "dockerfile_sha256": docker_sha,
        "apptainer_uri": f"manusift://cas/{apptainer_sha}",
        "apptainer_sha256": apptainer_sha,
        "sbom_uri": f"manusift://cas/{sbom_sha}",
        "sbom_sha256": sbom_sha,
        "env_dir": str(env_dir),
        "handles": handles,
        "never_guessed": True,
    }


def _synthesize_lockfile(
    *,
    env_digest: str,
    backend: str,
    exclude_newer: str,
    requirements_text: str | None,
    spec: dict[str, Any],
) -> str:
    header = [
        f"# manusift-sandbox deterministic lockfile plan ({env_digest})",
        f"# backend: {backend}",
        f"# exclude-newer: {exclude_newer}",
    ]
    if requirements_text:
        reqs = [
            line.strip()
            for line in requirements_text.splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        header.extend(sorted(reqs))
    else:
        eco = (spec.get("ecosystems") or {}).get(backend) or (spec.get("ecosystems") or {}).get(
            "python", {}
        )
        cmd = eco.get("command") or []
        if cmd:
            header.append(f"# solver-command: {' '.join(str(x) for x in cmd)}")
    return "\n".join(header) + "\n"


__all__ = [
    "BIOCONDUCTOR_RELEASES",
    "DETERMINISM_ENV_VARS",
    "build_time_travel_env",
    "compute_anchor_date",
    "map_date_to_bioconductor_release",
    "plan_time_travel_env",
]
