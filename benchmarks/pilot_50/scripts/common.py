"""Shared helpers: polite HTTP (retry/backoff/cache), paths, hashing, JSON IO."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent  # benchmarks/pilot_50
DATA = ROOT / "data"
CACHE = DATA / "cache"
MANIFESTS = ROOT / "manifests"
RESULTS = ROOT / "results"
for _p in (CACHE, MANIFESTS, RESULTS, DATA / "raw_pdfs", DATA / "clean_pdfs",
           DATA / "quarantine", DATA / "companions", DATA / "work"):
    _p.mkdir(parents=True, exist_ok=True)

MAILTO = "benchmark@manusift.example"
UA = f"ManuSiftPilot/0.2 (benchmark reconstruction; mailto:{MAILTO})"
HEADERS = {"User-Agent": UA, "Accept": "application/json, application/pdf;q=0.9, */*;q=0.5"}


def http_get(url: str, *, timeout: float = 40.0, retries: int = 4,
             cache_json: bool = False, headers: dict | None = None) -> httpx.Response:
    """GET with exponential backoff; trust_env=False (SOCKS-proxy safe)."""
    key = hashlib.sha1(url.encode()).hexdigest()
    cache_file = CACHE / f"{key}.json"
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            with httpx.Client(headers={**HEADERS, **(headers or {})},
                              timeout=timeout, trust_env=False,
                              follow_redirects=True) as c:
                r = c.get(url)
            if r.status_code == 429 or r.status_code >= 500:
                wait = min(30.0, 1.5 * (2 ** attempt))
                time.sleep(wait)
                last_exc = RuntimeError(f"HTTP {r.status_code} for {url}")
                continue
            if cache_json and r.status_code == 200:
                try:
                    cache_file.write_text(json.dumps(r.json()), encoding="utf-8")
                except Exception:
                    pass
            time.sleep(0.12)  # politeness
            return r
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            time.sleep(min(30.0, 1.5 * (2 ** attempt)))
    raise RuntimeError(f"GET failed after {retries} attempts: {url} ({last_exc})")


def get_json(url: str, **kw) -> dict:
    r = http_get(url, cache_json=True, **kw)
    r.raise_for_status()
    return r.json()


def cache_key(url: str) -> Path:
    return CACHE / f"{hashlib.sha1(url.encode()).hexdigest()}.json"


def load_cache_json(url: str) -> dict | None:
    p = cache_key(url)
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None
    return None


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def slug(doi: str) -> str:
    return hashlib.sha1(doi.lower().encode()).hexdigest()[:12]


def read_json(path: Path, default=None):
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return default


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def doi_of(work: dict) -> str | None:
    d = work.get("doi")
    if not d:
        return None
    return d.removeprefix("https://doi.org/").strip().lower() or None
