"""P2-02: 18-Registry Polite-Pool Scholarly Artifact Resolver & FAIR Signposting Parser.

Layer 2b zero-heavy-import resolver supporting deterministic offline classification,
polite-pool token-bucket rate limiting, RFC 8288 FAIR Signposting ``Link`` header
parsing, and fail-closed ``E_POLICY_NDA_REQUIRED`` gating for restricted datasets
(ICPSR microdata, MIMIC/PhysioNet, dbGaP, and "available upon request" statements).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, urlsplit

import httpx
from manusift_primitives.cas import atomic_write_json
from manusift_primitives.coverage import BlockerCertificate, ReproducibilityTier
from manusift_primitives.path_utils import coerce_concrete_path, existing_file_path

logger = logging.getLogger("manusift.sandbox.registries")

REGISTRY_SPECS: dict[str, dict[str, Any]] = {
    "crossref": {
        "id": "crossref",
        "name": "CrossRef REST API",
        "category": "scholarly_metadata",
        "base_url": "https://api.crossref.org",
        "domains": ("api.crossref.org", "doi.org", "dx.doi.org"),
        "rate_limit_rps": 10.0,
        "auth_rate_limit_rps": 50.0,
        "min_interval_s": 0.1,
        "burst": 10.0,
        "concurrency": 4,
        "polite_pool_mailto": True,
        "access_tier": "open",
        "supports_checksums": False,
        "supports_signposting": True,
    },
    "openalex": {
        "id": "openalex",
        "name": "OpenAlex Works API",
        "category": "scholarly_metadata",
        "base_url": "https://api.openalex.org",
        "domains": ("api.openalex.org", "openalex.org"),
        "rate_limit_rps": 10.0,
        "auth_rate_limit_rps": 10.0,
        "min_interval_s": 0.1,
        "burst": 10.0,
        "concurrency": 4,
        "polite_pool_mailto": True,
        "access_tier": "open",
        "supports_checksums": False,
        "supports_signposting": True,
    },
    "semantic_scholar": {
        "id": "semantic_scholar",
        "name": "Semantic Scholar Academic Graph",
        "category": "scholarly_metadata",
        "base_url": "https://api.semanticscholar.org/graph/v1",
        "domains": ("api.semanticscholar.org", "semanticscholar.org", "www.semanticscholar.org"),
        "rate_limit_rps": 1.0,
        "auth_rate_limit_rps": 10.0,
        "min_interval_s": 1.0,
        "burst": 1.0,
        "concurrency": 1,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": False,
        "supports_signposting": False,
    },
    "arxiv": {
        "id": "arxiv",
        "name": "arXiv Preprint & TeX Source Archive",
        "category": "preprint_source",
        "base_url": "https://export.arxiv.org",
        "domains": ("arxiv.org", "export.arxiv.org"),
        "rate_limit_rps": 1.0 / 3.0,
        "auth_rate_limit_rps": 1.0 / 3.0,
        "min_interval_s": 3.0,
        "burst": 1.0,
        "concurrency": 1,
        "polite_pool_mailto": True,
        "access_tier": "open",
        "supports_checksums": False,
        "supports_signposting": True,
    },
    "pubmed_pmc": {
        "id": "pubmed_pmc",
        "name": "NCBI PubMed / PubMed Central",
        "category": "biomedical_literature",
        "base_url": "https://eutils.ncbi.nlm.nih.gov/entrez/eutils",
        "domains": (
            "eutils.ncbi.nlm.nih.gov",
            "pubmed.ncbi.nlm.nih.gov",
            "pmc.ncbi.nlm.nih.gov",
            "www.ncbi.nlm.nih.gov",
            "ncbi.nlm.nih.gov",
        ),
        "rate_limit_rps": 3.0,
        "auth_rate_limit_rps": 10.0,
        "min_interval_s": 1.0 / 3.0,
        "burst": 3.0,
        "concurrency": 2,
        "polite_pool_mailto": True,
        "access_tier": "open",
        "supports_checksums": False,
        "supports_signposting": True,
    },
    "openreview": {
        "id": "openreview",
        "name": "OpenReview Venue API",
        "category": "peer_review",
        "base_url": "https://api2.openreview.net",
        "domains": ("openreview.net", "api.openreview.net", "api2.openreview.net"),
        "rate_limit_rps": 2.0,
        "auth_rate_limit_rps": 5.0,
        "min_interval_s": 0.5,
        "burst": 4.0,
        "concurrency": 2,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": False,
        "supports_signposting": False,
    },
    "zenodo": {
        "id": "zenodo",
        "name": "Zenodo Research Repository",
        "category": "data_code_archive",
        "base_url": "https://zenodo.org/api",
        "domains": ("zenodo.org",),
        "rate_limit_rps": 1.0,
        "auth_rate_limit_rps": 2.0,
        "min_interval_s": 1.0,
        "burst": 60.0,
        "concurrency": 2,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": True,
        "supports_signposting": True,
    },
    "figshare": {
        "id": "figshare",
        "name": "Figshare Data Repository",
        "category": "data_code_archive",
        "base_url": "https://api.figshare.com/v2",
        "domains": ("figshare.com", "api.figshare.com", "ndownloader.figshare.com"),
        "rate_limit_rps": 2.0,
        "auth_rate_limit_rps": 5.0,
        "min_interval_s": 0.5,
        "burst": 4.0,
        "concurrency": 2,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": True,
        "supports_signposting": True,
    },
    "dryad": {
        "id": "dryad",
        "name": "Dryad Digital Repository",
        "category": "data_code_archive",
        "base_url": "https://datadryad.org/api/v2",
        "domains": ("datadryad.org",),
        "rate_limit_rps": 2.0,
        "auth_rate_limit_rps": 5.0,
        "min_interval_s": 0.5,
        "burst": 4.0,
        "concurrency": 2,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": True,
        "supports_signposting": True,
    },
    "harvard_dataverse": {
        "id": "harvard_dataverse",
        "name": "Harvard Dataverse (UNF Fingerprints)",
        "category": "data_code_archive",
        "base_url": "https://dataverse.harvard.edu/api",
        "domains": ("dataverse.harvard.edu",),
        "rate_limit_rps": 2.0,
        "auth_rate_limit_rps": 5.0,
        "min_interval_s": 0.5,
        "burst": 4.0,
        "concurrency": 2,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": True,
        "supports_signposting": True,
    },
    "osf": {
        "id": "osf",
        "name": "Open Science Framework (OSF)",
        "category": "data_code_archive",
        "base_url": "https://api.osf.io/v2",
        "domains": ("osf.io", "api.osf.io", "files.osf.io"),
        "rate_limit_rps": 2.0,
        "auth_rate_limit_rps": 5.0,
        "min_interval_s": 0.5,
        "burst": 4.0,
        "concurrency": 2,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": True,
        "supports_signposting": True,
    },
    "icpsr": {
        "id": "icpsr",
        "name": "ICPSR / openICPSR Social Science Archive",
        "category": "restricted_microdata",
        "base_url": "https://www.icpsr.umich.edu",
        "domains": ("www.icpsr.umich.edu", "icpsr.umich.edu", "www.openicpsr.org", "openicpsr.org"),
        "rate_limit_rps": 1.0,
        "auth_rate_limit_rps": 1.0,
        "min_interval_s": 1.0,
        "burst": 1.0,
        "concurrency": 1,
        "polite_pool_mailto": False,
        "access_tier": "dua_nda_restricted",
        "supports_checksums": False,
        "supports_signposting": False,
    },
    "software_heritage": {
        "id": "software_heritage",
        "name": "Software Heritage Persistent Code Archive",
        "category": "code_archive",
        "base_url": "https://archive.softwareheritage.org/api/1",
        "domains": ("archive.softwareheritage.org",),
        "rate_limit_rps": 1.0,
        "auth_rate_limit_rps": 5.0,
        "min_interval_s": 1.0,
        "burst": 2.0,
        "concurrency": 1,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": True,
        "supports_signposting": True,
    },
    "github": {
        "id": "github",
        "name": "GitHub REST API",
        "category": "code_hosting",
        "base_url": "https://api.github.com",
        "domains": (
            "github.com",
            "api.github.com",
            "raw.githubusercontent.com",
            "codeload.github.com",
            "objects.githubusercontent.com",
            "release-assets.githubusercontent.com",
        ),
        "rate_limit_rps": 60.0 / 3600.0,
        "auth_rate_limit_rps": 5000.0 / 3600.0,
        "min_interval_s": 0.5,
        "burst": 60.0,
        "auth_burst": 5000.0,
        "concurrency": 4,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": True,
        "supports_signposting": False,
    },
    "gitlab": {
        "id": "gitlab",
        "name": "GitLab REST API",
        "category": "code_hosting",
        "base_url": "https://gitlab.com/api/v4",
        "domains": ("gitlab.com",),
        "rate_limit_rps": 5.0,
        "auth_rate_limit_rps": 10.0,
        "min_interval_s": 0.2,
        "burst": 10.0,
        "concurrency": 4,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": True,
        "supports_signposting": False,
    },
    "huggingface": {
        "id": "huggingface",
        "name": "Hugging Face Hub",
        "category": "ml_models_datasets",
        "base_url": "https://huggingface.co/api",
        "domains": (
            "huggingface.co",
            "hf.co",
            "cdn-lfs.huggingface.co",
            "cdn-lfs-us-1.huggingface.co",
        ),
        "rate_limit_rps": 5.0,
        "auth_rate_limit_rps": 10.0,
        "min_interval_s": 0.2,
        "burst": 10.0,
        "concurrency": 4,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": True,
        "supports_signposting": False,
    },
    "geo_sra_ena": {
        "id": "geo_sra_ena",
        "name": "NCBI GEO / SRA & EMBL-EBI ENA",
        "category": "genomics_archive",
        "base_url": "https://www.ebi.ac.uk/ena/portal/api",
        "domains": (
            "www.ncbi.nlm.nih.gov",
            "www.ebi.ac.uk",
            "ebi.ac.uk",
            "ftp.sra.ebi.ac.uk",
            "ftp.ncbi.nlm.nih.gov",
        ),
        "rate_limit_rps": 3.0,
        "auth_rate_limit_rps": 10.0,
        "min_interval_s": 1.0 / 3.0,
        "burst": 3.0,
        "concurrency": 2,
        "polite_pool_mailto": True,
        "access_tier": "open",
        "supports_checksums": True,
        "supports_signposting": False,
    },
    "rcsb_pdb": {
        "id": "rcsb_pdb",
        "name": "RCSB Protein Data Bank",
        "category": "structural_biology",
        "base_url": "https://data.rcsb.org/rest/v1/core/entry",
        "domains": ("rcsb.org", "www.rcsb.org", "data.rcsb.org", "files.rcsb.org"),
        "rate_limit_rps": 5.0,
        "auth_rate_limit_rps": 5.0,
        "min_interval_s": 0.2,
        "burst": 10.0,
        "concurrency": 4,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": True,
        "supports_signposting": False,
    },
    "materials_project": {
        "id": "materials_project",
        "name": "Materials Project API",
        "category": "materials_science",
        "base_url": "https://api.materialsproject.org",
        "domains": (
            "materialsproject.org",
            "next-gen.materialsproject.org",
            "api.materialsproject.org",
        ),
        "rate_limit_rps": 5.0,
        "auth_rate_limit_rps": 10.0,
        "min_interval_s": 0.2,
        "burst": 5.0,
        "concurrency": 2,
        "polite_pool_mailto": False,
        "access_tier": "open",
        "supports_checksums": False,
        "supports_signposting": False,
    },
}

FAIR_SIGNPOSTING_RELS: frozenset[str] = frozenset(
    {"cite-as", "describedby", "item", "license", "author", "collection", "type", "linkset"}
)

_RESTRICTED_REQUEST_RE = re.compile(
    r"(?:available|provided|shared|accessible)\s+(?:up)?on\s+(?:reasonable\s+)?request"
    r"|restricted\s+(?:access|microdata|dataset)"
    r"|data\s+use\s+agreement\s+required"
    r"|nda\s+required",
    re.IGNORECASE,
)
_MIMIC_PHYSIONET_RE = re.compile(
    r"(?:physionet\.org/content/(?:mimic|eicu|hirid)|(?:^|\b)mimic-(?:iii|iv|cxr)\b|10\.13026/)",
    re.IGNORECASE,
)
_DBGAP_RE = re.compile(
    r"(?:dbgap\.ncbi\.nlm\.nih\.gov|\bphs\d{6}(?:\.v\d+\.p\d+)?\b)",
    re.IGNORECASE,
)
_ICPSR_RE = re.compile(
    r"(?:(?:open)?icpsr\.(?:umich\.edu|org)|10\.3886/(?:ICPSR|E)\S+|\bICPSR[\s:-]*(\d{4,7})\b)",
    re.IGNORECASE,
)
_SWHID_RE = re.compile(
    r"\b(swh:1:(?:cnt|dir|rev|rel|snp):[0-9a-f]{40}(?:;[^\s\"'<>]*)?)", re.IGNORECASE
)
_ARXIV_ID_RE = re.compile(
    r"(?:(?:https?://)?(?:export\.)?arxiv\.org/(?:abs|pdf|src|e-print)/"
    r"|10\.48550/arXiv\.|arXiv:\s*)"
    r"((?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?)",
    re.IGNORECASE,
)
_BARE_ARXIV_RE = re.compile(r"^(\d{4}\.\d{4,5}(?:v\d+)?)$")
_PMC_RE = re.compile(
    r"(?:(?:pmc\.ncbi\.nlm\.nih\.gov|ncbi\.nlm\.nih\.gov/pmc)/articles/|\b)(PMC\d{5,9})\b",
    re.IGNORECASE,
)
_PMID_RE = re.compile(
    r"(?:pubmed\.ncbi\.nlm\.nih\.gov/|PMID\s*[:#]\s*)(\d{5,9})\b",
    re.IGNORECASE,
)
_ZENODO_RE = re.compile(
    r"(?:zenodo\.org/records?/|10\.5281/zenodo\.)(\d+)",
    re.IGNORECASE,
)
_FIGSHARE_RE = re.compile(
    r"(?:figshare\.com/(?:articles|ndownloader/files)/[^?\s]*/|10\.6084/m9\.figshare\.)(\d+)",
    re.IGNORECASE,
)
_DRYAD_RE = re.compile(
    r"(?:datadryad\.org/stash/dataset/(?:doi:)?|\b)(10\.5061/dryad\.[^\s?&#]+)",
    re.IGNORECASE,
)
_DATAVERSE_RE = re.compile(
    r"(?:dataverse\.harvard\.edu/[^\s]*persistentId=(?:doi:)?|\b)(10\.7910/DVN/[A-Za-z0-9]+)",
    re.IGNORECASE,
)
_OSF_RE = re.compile(
    r"(?:osf\.io/|10\.17605/OSF\.IO/)([a-z0-9]{5})\b",
    re.IGNORECASE,
)
_OPENALEX_RE = re.compile(
    r"(?:(?:api\.)?openalex\.org/(?:works/)?|\b)(W\d{7,12})\b",
)
_S2_RE = re.compile(
    r"(?:semanticscholar\.org/paper/(?:[^/\s]+/)?([0-9a-f]{40})|CorpusID\s*:\s*(\d+)|S2\s*:\s*([0-9a-f]{40}))",
    re.IGNORECASE,
)
_GEO_SRA_RE = re.compile(
    r"\b((?:GSE|GSM|GPL|GDS|SRR|SRP|SRX|SRS|ERR|DRR|PRJNA|PRJEB|PRJDB)\d{3,10})\b",
    re.IGNORECASE,
)
_PDB_RE = re.compile(
    r"(?:rcsb\.org/structure/|10\.2210/pdb|\bpdb(?:\s*id)?\s*[:#]\s*)([0-9][A-Za-z0-9]{3})\b",
    re.IGNORECASE,
)
_MP_RE = re.compile(
    r"(?:materialsproject\.org/materials/|\b)((?:mp|mvc)-\d{1,7})\b",
    re.IGNORECASE,
)
_DOI_RE = re.compile(
    r"(?:(?:https?://)?(?:dx\.)?doi\.org/|doi\s*:\s*|^)(10\.\d{4,9}/[^\s\"'<>]+)",
    re.IGNORECASE,
)


def _make_nda_blocker(
    ref: str,
    registry: str,
    detail: str,
) -> BlockerCertificate:
    return BlockerCertificate(
        blocker_code="E_POLICY_NDA_REQUIRED",
        owner="policy_gate",
        ceiling_tier=ReproducibilityTier.L2_HERMETIC_BUILD_DRYRUN,
        detail=detail,
        remediation=(
            "Data requires institutional DUA/NDA or credentialed user access. "
            "Do not scrape or bypass access gates; request explicit local user provisioning "
            "or proceed with L2 schema dry-run and L5 enclave handoff."
        ),
        evidence_refs=(ref,),
    )


class TokenBucketGovernor:
    """Deterministic per-registry polite-pool token-bucket rate limiter."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        specs: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._clock: Callable[[], float] = clock if clock is not None else time.monotonic
        self._sleep: Callable[[float], None] = sleep_fn if sleep_fn is not None else time.sleep
        self._specs: dict[str, dict[str, Any]] = specs if specs is not None else REGISTRY_SPECS
        self._lock = threading.Lock()
        self._buckets: dict[str, dict[str, float]] = {}

    def get_policy(self, registry: str, *, authenticated: bool = False) -> dict[str, Any]:
        """Return effective rate-limit policy for ``registry``."""
        spec = self._specs.get(registry)
        if spec is None:
            return {
                "registry": registry,
                "rate_limit_rps": 1.0,
                "min_interval_s": 1.0,
                "burst": 1.0,
                "concurrency": 1,
            }
        rate = float(spec["auth_rate_limit_rps"] if authenticated else spec["rate_limit_rps"])
        burst_key = "auth_burst" if (authenticated and "auth_burst" in spec) else "burst"
        burst = float(spec.get(burst_key, max(1.0, rate)))
        min_interval = float(spec.get("min_interval_s", 1.0 / max(rate, 1e-6)))
        if authenticated and rate > float(spec["rate_limit_rps"]):
            min_interval = min(min_interval, 1.0 / max(rate, 1e-6))
        return {
            "registry": registry,
            "rate_limit_rps": rate,
            "min_interval_s": min_interval,
            "burst": burst,
            "concurrency": int(spec.get("concurrency", 1)),
        }

    def _bucket_for(
        self, registry: str, policy: dict[str, Any], now: float
    ) -> tuple[dict[str, float], float]:
        key = f"{registry}:{policy['rate_limit_rps']:.6f}:{policy['burst']:.3f}"
        state = self._buckets.get(key)
        if state is None:
            state = {
                "tokens": float(policy["burst"]),
                "last_refill": now,
                "last_grant": -1e18,
            }
            self._buckets[key] = state
        elapsed = max(0.0, now - state["last_refill"])
        refilled = min(
            float(policy["burst"]),
            state["tokens"] + elapsed * float(policy["rate_limit_rps"]),
        )
        state["tokens"] = refilled
        state["last_refill"] = now
        return state, refilled

    def check_wait_seconds(
        self,
        registry: str,
        *,
        authenticated: bool = False,
        tokens: float = 1.0,
    ) -> float:
        """Compute required wait seconds without consuming a token."""
        if tokens <= 0:
            raise ValueError(f"tokens must be positive, got {tokens}")
        policy = self.get_policy(registry, authenticated=authenticated)
        with self._lock:
            now = self._clock()
            state, avail = self._bucket_for(registry, policy, now)
            token_wait = (
                0.0 if avail >= tokens else (tokens - avail) / max(policy["rate_limit_rps"], 1e-9)
            )
            spacing_wait = 0.0
            if state["last_grant"] > -1e17:
                since_grant = now - state["last_grant"]
                if since_grant < policy["min_interval_s"]:
                    spacing_wait = policy["min_interval_s"] - since_grant
            return max(0.0, token_wait, spacing_wait)

    def acquire(
        self,
        registry: str,
        *,
        authenticated: bool = False,
        tokens: float = 1.0,
        block: bool = False,
    ) -> dict[str, Any]:
        """Attempt to acquire a polite-pool token for ``registry``."""
        if tokens <= 0:
            raise ValueError(f"tokens must be positive, got {tokens}")
        policy = self.get_policy(registry, authenticated=authenticated)
        with self._lock:
            now = self._clock()
            state, avail = self._bucket_for(registry, policy, now)
            token_wait = (
                0.0 if avail >= tokens else (tokens - avail) / max(policy["rate_limit_rps"], 1e-9)
            )
            spacing_wait = 0.0
            if state["last_grant"] > -1e17:
                since_grant = now - state["last_grant"]
                if since_grant < policy["min_interval_s"]:
                    spacing_wait = policy["min_interval_s"] - since_grant
            wait_s = max(0.0, token_wait, spacing_wait)

            if wait_s > 0.0 and not block:
                return {
                    "allowed": False,
                    "wait_seconds": round(wait_s, 6),
                    "remaining_tokens": round(avail, 6),
                    "registry": registry,
                    "concurrency": policy["concurrency"],
                }

            if wait_s > 0.0 and block:
                self._sleep(wait_s)
                now = self._clock()
                state, avail = self._bucket_for(registry, policy, now)

            state["tokens"] = max(0.0, avail - tokens)
            state["last_grant"] = now
            return {
                "allowed": True,
                "wait_seconds": round(wait_s, 6),
                "remaining_tokens": round(state["tokens"], 6),
                "registry": registry,
                "concurrency": policy["concurrency"],
            }

    def polite_headers(
        self,
        registry: str,
        *,
        mailto: str | None = None,
        api_key: str | None = None,
    ) -> dict[str, str]:
        """Build polite-pool HTTP headers for ``registry``."""
        contact = f"; mailto:{mailto.strip()}" if mailto and mailto.strip() else ""
        headers: dict[str, str] = {
            "User-Agent": f"ManuSift/0.4.0 (https://github.com/ManuSift{contact})",
            "Accept": "application/json",
        }
        if api_key and api_key.strip():
            key = api_key.strip()
            if registry == "github":
                headers["Authorization"] = f"Bearer {key}"
            elif registry == "semantic_scholar":
                headers["x-api-key"] = key
            elif registry == "materials_project":
                headers["X-API-KEY"] = key
            elif registry in ("gitlab", "zenodo", "huggingface"):
                headers["Authorization"] = f"Bearer {key}"
        return headers


def parse_fair_signposting_links(link_header: str) -> list[dict[str, str]]:
    """Parse an RFC 8288 HTTP ``Link`` header into FAIR Signposting link records."""
    if not isinstance(link_header, str) or not link_header.strip():
        return []

    entries: list[str] = []
    buf: list[str] = []
    in_angles = False
    in_quotes = False
    escaped = False
    for ch in link_header:
        if escaped:
            buf.append(ch)
            escaped = False
            continue
        if ch == "\\" and in_quotes:
            buf.append(ch)
            escaped = True
            continue
        if ch == '"' and not in_angles:
            in_quotes = not in_quotes
            buf.append(ch)
            continue
        if ch == "<" and not in_quotes:
            in_angles = True
            buf.append(ch)
            continue
        if ch == ">" and not in_quotes:
            in_angles = False
            buf.append(ch)
            continue
        if ch == "," and not in_angles and not in_quotes:
            item = "".join(buf).strip()
            if item:
                entries.append(item)
            buf = []
            continue
        buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        entries.append(tail)

    parsed: list[dict[str, str]] = []
    for raw_entry in entries:
        if not raw_entry.startswith("<") or ">" not in raw_entry:
            continue
        end_idx = raw_entry.index(">")
        href = raw_entry[1:end_idx].strip()
        if not href:
            continue
        rest = raw_entry[end_idx + 1 :].strip()
        params: dict[str, str] = {}
        for part in rest.split(";"):
            seg = part.strip()
            if not seg or "=" not in seg:
                continue
            k, v = seg.split("=", 1)
            key = k.strip().lower()
            val = v.strip()
            if len(val) >= 2 and val[0] == '"' and val[-1] == '"':
                val = val[1:-1].replace('\\"', '"')
            params[key] = val

        rel_tokens = params.get("rel", "").split()
        if not rel_tokens:
            record: dict[str, str] = {"href": href, "rel": ""}
            for pkey, pval in sorted(params.items()):
                if pkey != "rel":
                    record[pkey] = pval
            parsed.append(record)
            continue

        for rel_val in rel_tokens:
            rel_low = rel_val.lower()
            record = {
                "href": href,
                "rel": rel_low,
                "fair_signposting": "true" if rel_low in FAIR_SIGNPOSTING_RELS else "false",
            }
            for pkey, pval in sorted(params.items()):
                if pkey != "rel":
                    record[pkey] = pval
            parsed.append(record)

    return parsed


def _classify_code_host_url(raw: str) -> dict[str, Any] | None:
    if not raw.lower().startswith(("http://", "https://")):
        return None
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    segs = [s for s in parts.path.split("/") if s]

    if host in ("github.com", "www.github.com") and len(segs) >= 2:
        owner, repo = segs[0], segs[1].removesuffix(".git")
        canonical = f"{owner}/{repo}"
        return {
            "raw_ref": raw,
            "registry": "github",
            "canonical_id": canonical,
            "api_url": f"https://api.github.com/repos/{owner}/{repo}",
            "access_tier": "open",
            "kind": "code_repo",
            "error_code": None,
            "blocker_certificate": None,
        }
    if host in ("gitlab.com", "www.gitlab.com") and len(segs) >= 2:
        clean_segs = []
        for seg in segs:
            if seg == "-":
                break
            clean_segs.append(seg)
        if len(clean_segs) >= 2:
            clean_segs[-1] = clean_segs[-1].removesuffix(".git")
            canonical = "/".join(clean_segs)
            encoded = quote(canonical, safe="")
            return {
                "raw_ref": raw,
                "registry": "gitlab",
                "canonical_id": canonical,
                "api_url": f"https://gitlab.com/api/v4/projects/{encoded}",
                "access_tier": "open",
                "kind": "code_repo",
                "error_code": None,
                "blocker_certificate": None,
            }
    if host in ("huggingface.co", "www.huggingface.co", "hf.co") and len(segs) >= 2:
        if segs[0] in ("datasets", "spaces") and len(segs) >= 3:
            subkind = segs[0]
            canonical = f"{segs[1]}/{segs[2]}"
            api_url = f"https://huggingface.co/api/{subkind}/{canonical}"
            kind = "dataset" if subkind == "datasets" else "space"
        else:
            canonical = f"{segs[0]}/{segs[1]}"
            api_url = f"https://huggingface.co/api/models/{canonical}"
            kind = "model_weights"
        return {
            "raw_ref": raw,
            "registry": "huggingface",
            "canonical_id": canonical,
            "api_url": api_url,
            "access_tier": "open",
            "kind": kind,
            "error_code": None,
            "blocker_certificate": None,
        }
    if host in ("openreview.net", "api.openreview.net", "api2.openreview.net"):
        qs = parse_qs(parts.query)
        note_id = (qs.get("id") or [None])[0]
        if note_id:
            return {
                "raw_ref": raw,
                "registry": "openreview",
                "canonical_id": note_id,
                "api_url": f"https://api2.openreview.net/notes?id={quote(note_id, safe='')}",
                "access_tier": "open",
                "kind": "manuscript",
                "error_code": None,
                "blocker_certificate": None,
            }
    return None


def classify_artifact_ref(ref: str) -> dict[str, Any]:
    """Deterministically classify a URL, DOI, accession, or statement into a registry spec."""
    raw = str(ref or "").strip()
    if not raw:
        return {
            "raw_ref": raw,
            "registry": "unknown",
            "canonical_id": "",
            "api_url": None,
            "access_tier": "unknown",
            "kind": "unknown",
            "error_code": None,
            "blocker_certificate": None,
        }

    # 1. Hard restricted / NDA / DUA gates (NEVER scrape or bypass!)
    if _RESTRICTED_REQUEST_RE.search(raw):
        blocker = _make_nda_blocker(
            raw,
            "restricted_request",
            f"Data statement indicates non-public request-only or restricted access: {raw!r}",
        )
        return {
            "raw_ref": raw,
            "registry": "restricted_request",
            "canonical_id": "request_only",
            "api_url": None,
            "access_tier": "dua_nda_restricted",
            "kind": "restricted_dataset",
            "error_code": "E_POLICY_NDA_REQUIRED",
            "blocker_certificate": blocker.to_dict(),
        }

    if _ICPSR_RE.search(raw):
        m_icpsr = _ICPSR_RE.search(raw)
        study_num = m_icpsr.group(1) if m_icpsr and m_icpsr.lastindex and m_icpsr.group(1) else None
        if study_num is None:
            digits = re.search(r"(\d{4,7})", raw)
            study_num = digits.group(1) if digits else raw
        canonical = f"ICPSR-{study_num}" if study_num.isdigit() else study_num
        blocker = _make_nda_blocker(
            raw,
            "icpsr",
            f"ICPSR / openICPSR dataset {canonical} requires explicit DUA/account provisioning.",
        )
        return {
            "raw_ref": raw,
            "registry": "icpsr",
            "canonical_id": canonical,
            "api_url": None,
            "access_tier": "dua_nda_restricted",
            "kind": "restricted_dataset",
            "error_code": "E_POLICY_NDA_REQUIRED",
            "blocker_certificate": blocker.to_dict(),
        }

    if _MIMIC_PHYSIONET_RE.search(raw):
        blocker = _make_nda_blocker(
            raw,
            "physionet_mimic",
            f"PhysioNet / MIMIC clinical dataset requires credentialed DUA/CITI training: {raw!r}",
        )
        return {
            "raw_ref": raw,
            "registry": "physionet_mimic",
            "canonical_id": raw,
            "api_url": None,
            "access_tier": "dua_nda_restricted",
            "kind": "restricted_clinical_dataset",
            "error_code": "E_POLICY_NDA_REQUIRED",
            "blocker_certificate": blocker.to_dict(),
        }

    if _DBGAP_RE.search(raw):
        m_db = re.search(r"(phs\d{6}(?:\.v\d+\.p\d+)?)", raw, re.IGNORECASE)
        cid = m_db.group(1) if m_db else raw
        blocker = _make_nda_blocker(
            raw,
            "dbgap",
            f"NCBI dbGaP controlled-access study {cid} requires authorized access request.",
        )
        return {
            "raw_ref": raw,
            "registry": "dbgap",
            "canonical_id": cid,
            "api_url": None,
            "access_tier": "dua_nda_restricted",
            "kind": "restricted_genomics_dataset",
            "error_code": "E_POLICY_NDA_REQUIRED",
            "blocker_certificate": blocker.to_dict(),
        }

    # 2. Persistent code / archive / repository identifiers
    m_swh = _SWHID_RE.search(raw)
    if m_swh:
        swhid = m_swh.group(1)
        return {
            "raw_ref": raw,
            "registry": "software_heritage",
            "canonical_id": swhid,
            "api_url": f"https://archive.softwareheritage.org/api/1/resolve/{quote(swhid, safe=':;')}/",
            "access_tier": "open",
            "kind": "code_archive",
            "error_code": None,
            "blocker_certificate": None,
        }

    code_host = _classify_code_host_url(raw)
    if code_host is not None:
        return code_host

    m_arxiv = _ARXIV_ID_RE.search(raw) or _BARE_ARXIV_RE.match(raw)
    if m_arxiv:
        aid = m_arxiv.group(1).removesuffix(".pdf")
        return {
            "raw_ref": raw,
            "registry": "arxiv",
            "canonical_id": aid,
            "api_url": f"https://export.arxiv.org/api/query?id_list={quote(aid, safe='')}",
            "source_url": f"https://export.arxiv.org/e-print/{aid}",
            "access_tier": "open",
            "kind": "preprint",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_pmc = _PMC_RE.search(raw)
    if m_pmc:
        pmcid = m_pmc.group(1).upper()
        return {
            "raw_ref": raw,
            "registry": "pubmed_pmc",
            "canonical_id": pmcid,
            "api_url": f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id={pmcid}&retmode=xml",
            "access_tier": "open",
            "kind": "manuscript",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_pmid = _PMID_RE.search(raw)
    if m_pmid:
        pmid = m_pmid.group(1)
        return {
            "raw_ref": raw,
            "registry": "pubmed_pmc",
            "canonical_id": f"PMID:{pmid}",
            "api_url": f"https://eutils.ncbi.nlm.nih.gov/entrez/eutils/esummary.fcgi?db=pubmed&id={pmid}&retmode=json",
            "access_tier": "open",
            "kind": "manuscript",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_zen = _ZENODO_RE.search(raw)
    if m_zen:
        rec = m_zen.group(1)
        return {
            "raw_ref": raw,
            "registry": "zenodo",
            "canonical_id": f"zenodo:{rec}",
            "api_url": f"https://zenodo.org/api/records/{rec}",
            "access_tier": "open",
            "kind": "data_code_archive",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_fig = _FIGSHARE_RE.search(raw)
    if m_fig:
        aid = m_fig.group(1)
        return {
            "raw_ref": raw,
            "registry": "figshare",
            "canonical_id": f"figshare:{aid}",
            "api_url": f"https://api.figshare.com/v2/articles/{aid}",
            "access_tier": "open",
            "kind": "data_code_archive",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_dryad = _DRYAD_RE.search(raw)
    if m_dryad:
        doi = m_dryad.group(1).rstrip(".,;)")
        return {
            "raw_ref": raw,
            "registry": "dryad",
            "canonical_id": doi,
            "api_url": f"https://datadryad.org/api/v2/datasets/{quote(f'doi:{doi}', safe='')}",
            "access_tier": "open",
            "kind": "dataset",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_dv = _DATAVERSE_RE.search(raw)
    if m_dv:
        doi = m_dv.group(1).rstrip(".,;)")
        return {
            "raw_ref": raw,
            "registry": "harvard_dataverse",
            "canonical_id": doi,
            "api_url": (
                "https://dataverse.harvard.edu/api/datasets/:persistentId/"
                f"?persistentId={quote(f'doi:{doi}', safe='')}"
            ),
            "access_tier": "open",
            "kind": "dataset",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_osf = _OSF_RE.search(raw)
    if m_osf:
        nid = m_osf.group(1).lower()
        return {
            "raw_ref": raw,
            "registry": "osf",
            "canonical_id": nid,
            "api_url": f"https://api.osf.io/v2/nodes/{nid}/",
            "access_tier": "open",
            "kind": "data_code_archive",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_geo = _GEO_SRA_RE.search(raw)
    if m_geo:
        acc = m_geo.group(1).upper()
        api_url = (
            f"https://www.ebi.ac.uk/ena/portal/api/filereport?accession={acc}&result=read_run&format=json"
            if acc.startswith(("SRR", "SRP", "SRX", "SRS", "ERR", "DRR", "PRJ"))
            else f"https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc={acc}&targ=self&form=text&view=brief"
        )
        return {
            "raw_ref": raw,
            "registry": "geo_sra_ena",
            "canonical_id": acc,
            "api_url": api_url,
            "access_tier": "open",
            "kind": "genomics_dataset",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_pdb = _PDB_RE.search(raw)
    if m_pdb:
        pdb_id = m_pdb.group(1).upper()
        return {
            "raw_ref": raw,
            "registry": "rcsb_pdb",
            "canonical_id": pdb_id,
            "api_url": f"https://data.rcsb.org/rest/v1/core/entry/{pdb_id}",
            "access_tier": "open",
            "kind": "structure_dataset",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_mp = _MP_RE.search(raw)
    if m_mp:
        mp_id = m_mp.group(1).lower()
        return {
            "raw_ref": raw,
            "registry": "materials_project",
            "canonical_id": mp_id,
            "api_url": f"https://api.materialsproject.org/materials/summary/{mp_id}/",
            "access_tier": "open",
            "kind": "materials_dataset",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_oa = _OPENALEX_RE.search(raw)
    if m_oa:
        wid = m_oa.group(1)
        return {
            "raw_ref": raw,
            "registry": "openalex",
            "canonical_id": wid,
            "api_url": f"https://api.openalex.org/works/{wid}",
            "access_tier": "open",
            "kind": "scholarly_metadata",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_s2 = _S2_RE.search(raw)
    if m_s2:
        cid = (
            f"CorpusID:{m_s2.group(2)}" if m_s2.group(2) else (m_s2.group(1) or m_s2.group(3) or "")
        )
        return {
            "raw_ref": raw,
            "registry": "semantic_scholar",
            "canonical_id": cid,
            "api_url": f"https://api.semanticscholar.org/graph/v1/paper/{cid}",
            "access_tier": "open",
            "kind": "scholarly_metadata",
            "error_code": None,
            "blocker_certificate": None,
        }

    m_doi = _DOI_RE.search(raw)
    if m_doi:
        doi = m_doi.group(1).rstrip(".,;)")
        return {
            "raw_ref": raw,
            "registry": "crossref",
            "canonical_id": doi,
            "api_url": f"https://api.crossref.org/works/{quote(doi, safe='')}",
            "access_tier": "open",
            "kind": "scholarly_metadata",
            "error_code": None,
            "blocker_certificate": None,
        }

    return {
        "raw_ref": raw,
        "registry": "unknown",
        "canonical_id": raw,
        "api_url": None,
        "access_tier": "unknown",
        "kind": "unknown",
        "error_code": None,
        "blocker_certificate": None,
    }


def _extract_registry_metadata(registry: str, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {"license": None, "checksums": [], "unf": None, "files": [], "title": None}

    title: str | None = None
    license_id: str | None = None
    unf: str | None = None
    checksums: list[dict[str, str]] = []
    files: list[dict[str, Any]] = []

    if registry == "zenodo":
        meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        title = meta.get("title")
        lic = meta.get("license")
        if isinstance(lic, dict):
            license_id = str(lic.get("id") or "") or None
        elif isinstance(lic, str):
            license_id = lic
        for fitem in payload.get("files") or []:
            if isinstance(fitem, dict):
                cs = str(fitem.get("checksum") or "")
                fname = str(fitem.get("key") or fitem.get("filename") or "")
                if cs:
                    checksums.append({"file": fname, "checksum": cs})
                files.append(
                    {
                        "name": fname,
                        "size": fitem.get("size"),
                        "checksum": cs or None,
                    }
                )
    elif registry == "harvard_dataverse":
        data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        latest = data.get("latestVersion") if isinstance(data.get("latestVersion"), dict) else {}
        unf = latest.get("UNF") or data.get("UNF")
        lic = latest.get("license")
        if isinstance(lic, dict):
            license_id = str(lic.get("name") or lic.get("uri") or "") or None
        elif isinstance(lic, str):
            license_id = lic
        for fitem in latest.get("files") or []:
            if isinstance(fitem, dict):
                df = fitem.get("dataFile") if isinstance(fitem.get("dataFile"), dict) else fitem
                fname = str(df.get("filename") or fitem.get("label") or "")
                cs_obj = df.get("checksum") if isinstance(df.get("checksum"), dict) else {}
                cs_val = cs_obj.get("value") or df.get("md5")
                cs_type = cs_obj.get("type") or ("md5" if df.get("md5") else "unknown")
                file_unf = df.get("unf")
                if cs_val:
                    checksums.append({"file": fname, "checksum": f"{cs_type}:{cs_val}"})
                if file_unf:
                    checksums.append({"file": fname, "checksum": str(file_unf)})
                files.append(
                    {
                        "name": fname,
                        "size": df.get("filesize"),
                        "checksum": f"{cs_type}:{cs_val}" if cs_val else None,
                        "unf": file_unf,
                    }
                )
    elif registry == "crossref":
        msg = payload.get("message") if isinstance(payload.get("message"), dict) else payload
        titles = msg.get("title")
        if isinstance(titles, list) and titles:
            title = str(titles[0])
        elif isinstance(titles, str):
            title = titles
        lics = msg.get("license")
        if isinstance(lics, list) and lics and isinstance(lics[0], dict):
            license_id = str(lics[0].get("URL") or "") or None
    elif registry == "github":
        title = payload.get("full_name") or payload.get("name")
        lic = payload.get("license")
        if isinstance(lic, dict):
            license_id = lic.get("spdx_id") or lic.get("key")
    else:
        raw_title = payload.get("title") or payload.get("name")
        if isinstance(raw_title, str):
            title = raw_title
        raw_lic = payload.get("license")
        if isinstance(raw_lic, dict):
            license_id = str(raw_lic.get("id") or raw_lic.get("name") or "") or None
        elif isinstance(raw_lic, str):
            license_id = raw_lic

    return {
        "title": title,
        "license": license_id,
        "unf": unf,
        "checksums": checksums,
        "files": files,
    }


def resolve_registry_artifact(
    ref: str,
    *,
    allow_network: bool = False,
    mailto: str | None = None,
    cache_dir: Path | None = None,
    http_client: Any = None,
    governor: TokenBucketGovernor | None = None,
    api_key: str | None = None,
    timeout_s: float = 15.0,
) -> dict[str, Any]:
    """Resolve an artifact reference offline or via polite-pool scholarly API."""
    classified = classify_artifact_ref(ref)

    # Hard fail-closed gate for restricted datasets (NEVER fetch or scrape!)
    if classified["access_tier"] == "dua_nda_restricted":
        return {
            **classified,
            "ok": False,
            "status": "blocked",
            "resolved": False,
            "network_used": False,
            "cache_hit": False,
            "never_guessed": True,
            "metadata": {},
            "signposting_links": [],
        }

    cache_file: Path | None = None
    if cache_dir is not None:
        safe_cache = coerce_concrete_path(cache_dir)
        if safe_cache is not None:
            cache_key = hashlib.sha256(
                f"{classified['registry']}:{classified['canonical_id']}:{classified['api_url']}".encode()
            ).hexdigest()
            cache_file = safe_cache / f"reg_{cache_key[:24]}.json"
            existing_cache = existing_file_path(cache_file)
            if existing_cache is not None:
                cached = json.loads(existing_cache.read_text(encoding="utf-8"))
                if isinstance(cached, dict):
                    cached["cache_hit"] = True
                    return cached

    api_url = classified.get("api_url")
    if not allow_network or not api_url:
        return {
            **classified,
            "ok": True,
            "status": "ok",
            "resolved": bool(api_url),
            "network_used": False,
            "cache_hit": False,
            "never_guessed": True,
            "metadata": {},
            "signposting_links": [],
        }

    gov = governor if governor is not None else TokenBucketGovernor()
    registry = str(classified["registry"])
    authenticated = bool(api_key and api_key.strip())
    grant = gov.acquire(registry, authenticated=authenticated, block=False)
    if not grant["allowed"]:
        return {
            **classified,
            "ok": False,
            "status": "blocked",
            "resolved": False,
            "network_used": False,
            "cache_hit": False,
            "never_guessed": True,
            "error_code": "E_RESOLVE_RATE_LIMITED",
            "retry_after_s": grant["wait_seconds"],
            "retryable": True,
            "metadata": {},
            "signposting_links": [],
        }

    headers = gov.polite_headers(registry, mailto=mailto, api_key=api_key)
    own_client = http_client is None
    client = httpx.Client(timeout=timeout_s, follow_redirects=True) if own_client else http_client
    try:
        resp = client.get(api_url, headers=headers)
    finally:
        if own_client:
            client.close()

    link_header = resp.headers.get("Link") or resp.headers.get("link") or ""
    signposting = parse_fair_signposting_links(link_header)

    if resp.status_code == 429:
        retry_raw = resp.headers.get("Retry-After", "60")
        try:
            retry_after = float(retry_raw)
        except ValueError:
            retry_after = 60.0
        return {
            **classified,
            "ok": False,
            "status": "error",
            "resolved": False,
            "network_used": True,
            "cache_hit": False,
            "http_status": resp.status_code,
            "error_code": "E_RESOLVE_RATE_LIMITED",
            "retry_after_s": retry_after,
            "retryable": True,
            "never_guessed": True,
            "metadata": {},
            "signposting_links": signposting,
        }

    if resp.status_code == 404:
        return {
            **classified,
            "ok": False,
            "status": "error",
            "resolved": False,
            "network_used": True,
            "cache_hit": False,
            "http_status": resp.status_code,
            "error_code": "E_RESOLVE_ARTIFACT_MISSING",
            "retryable": False,
            "never_guessed": True,
            "metadata": {},
            "signposting_links": signposting,
        }

    if resp.status_code >= 400:
        return {
            **classified,
            "ok": False,
            "status": "error",
            "resolved": False,
            "network_used": True,
            "cache_hit": False,
            "http_status": resp.status_code,
            "error_code": "E_RESOLVE_HTTP_ERROR",
            "retryable": resp.status_code >= 500,
            "never_guessed": True,
            "metadata": {},
            "signposting_links": signposting,
        }

    content_type = resp.headers.get("content-type", "")
    parsed_body: Any = None
    if "json" in content_type.lower() or resp.text.lstrip().startswith(("{", "[")):
        try:
            parsed_body = resp.json()
        except ValueError:
            parsed_body = {"raw_text": resp.text[:2048]}
    else:
        parsed_body = {"raw_text": resp.text[:2048]}

    extracted = _extract_registry_metadata(registry, parsed_body)
    result: dict[str, Any] = {
        **classified,
        "ok": True,
        "status": "ok",
        "resolved": True,
        "network_used": True,
        "cache_hit": False,
        "http_status": resp.status_code,
        "never_guessed": True,
        "metadata": extracted,
        "signposting_links": signposting,
        "etag": resp.headers.get("ETag") or resp.headers.get("etag"),
    }
    if cache_file is not None:
        atomic_write_json(cache_file, result)
    return result


__all__ = [
    "FAIR_SIGNPOSTING_RELS",
    "REGISTRY_SPECS",
    "TokenBucketGovernor",
    "classify_artifact_ref",
    "parse_fair_signposting_links",
    "resolve_registry_artifact",
]
