"""Reagent, cell-line, RRID validation, ICLAC cross-check, and optional enrichment contract.

Pure stdlib + Layer 1 ``packs/bio/bio_reagents.py`` (zero eager heavy imports).
Offline-safe by default: ``lookup_reagent_metadata(..., allow_network=False)``
never opens network connections or invokes ``http_client``.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from typing import Any

from ..contracts import ParsedDoc, TextBlock
from ._wetlab_units import RRID_TOKEN_RE, _lookup_offline_mw, _ParsedProtocol

ALLOWED_ENRICHMENT_HOSTS: frozenset[str] = frozenset(
    {
        "scicrunch.org",
        "api.cellosaurus.org",
        "pubchem.ncbi.nlm.nih.gov",
    }
)

_RRID_PREFIX_SPECS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("AB_", "antibody", re.compile(r"^AB_\d+$")),
    ("CVCL_", "cell_line", re.compile(r"^CVCL_[A-Za-z0-9]{4,}$")),
    ("Addgene_", "plasmid", re.compile(r"^Addgene_\d+$")),
    ("IMSR_", "organism", re.compile(r"^IMSR_[A-Za-z0-9_:\-]{2,}$")),
    ("SCR_", "tool_or_software", re.compile(r"^SCR_\d+$")),
    ("BDSC_", "organism_drosophila", re.compile(r"^BDSC_\d+$")),
    ("ZFIN_", "organism_zebrafish", re.compile(r"^ZFIN_[A-Za-z0-9_\-]{3,}$")),
)

_ANTIBODY_MENTION_RE = re.compile(
    r"\b(?:anti-[A-Za-z0-9\-/]+(?:\s+(?:primary|secondary|monoclonal|polyclonal)?\s*(?:antibody|antibodies|mAb|IgG))?"
    r"|(?:primary|secondary|monoclonal|polyclonal|rabbit|mouse|goat|rat)\s+(?:anti-[A-Za-z0-9\-/]+\s+)?(?:antibody|antibodies|mAb))\b",
    re.IGNORECASE,
)
_CELL_LINE_MENTION_RE = re.compile(r"\b([A-Z][A-Za-z0-9\-]{1,14})\s+(?:cell\s+lines?|cells)\b")
_CELL_LINE_NON_NAMES: frozenset[str] = frozenset(
    {
        "human",
        "mouse",
        "murine",
        "rat",
        "primary",
        "cultured",
        "live",
        "dead",
        "viable",
        "control",
        "treated",
        "untreated",
        "infected",
        "transfected",
        "harvested",
        "pelleted",
        "adherent",
        "suspension",
        "single",
        "whole",
        "stem",
        "cancer",
        "tumor",
        "tumour",
        "immune",
        "blood",
        "red",
        "white",
        "all",
        "the",
        "these",
        "those",
        "each",
        "both",
        "total",
        "intact",
        "fixed",
        "stained",
        "sorted",
        "lysed",
        "seeded",
        "plated",
        "washed",
        "resuspended",
        "mammalian",
        "bacterial",
        "yeast",
        "insect",
        "host",
        "target",
        "donor",
        "recipient",
        "progenitor",
        "epithelial",
        "endothelial",
        "glial",
        "neural",
        "cardiac",
        "hepatic",
        "renal",
        "nk",
        "cd4",
        "cd8",
    }
)


def classify_rrid(raw_rrid: str) -> dict[str, Any]:
    """Classify and validate an ``RRID:`` identifier against SciCrunch prefix rules."""
    cleaned = re.sub(r"\s+", "", raw_rrid.strip())
    body = cleaned.split(":", 1)[1] if cleaned.upper().startswith("RRID:") else cleaned
    canonical = f"RRID:{body}"

    for prefix, resource_kind, pat in _RRID_PREFIX_SPECS:
        if body.startswith(prefix):
            is_valid = pat.fullmatch(body) is not None
            return {
                "rrid": canonical,
                "prefix": prefix,
                "resource_kind": resource_kind,
                "valid": is_valid,
                "reason": (
                    None if is_valid else f"Identifier body {body!r} fails {prefix} format rule."
                ),
            }

    return {
        "rrid": canonical,
        "prefix": None,
        "resource_kind": "unknown",
        "valid": False,
        "reason": f"Unrecognized RRID prefix in {canonical!r}.",
    }


def _check_reagents_rrids_and_iclac(
    parsed: _ParsedProtocol,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    from ..packs.bio.bio_reagents import screen_bio_reagents

    findings: list[dict[str, Any]] = []
    full_text = parsed.full_text

    seen_rrids: dict[str, dict[str, Any]] = {}
    for m in RRID_TOKEN_RE.finditer(full_text):
        info = classify_rrid(f"RRID:{m.group(1)}")
        seen_rrids.setdefault(info["rrid"], info)
    for reag in parsed.reagents:
        if reag.rrid:
            info = classify_rrid(reag.rrid)
            seen_rrids.setdefault(info["rrid"], info)

    rrid_records = [seen_rrids[k] for k in sorted(seen_rrids)]
    for rec in rrid_records:
        if not rec["valid"]:
            findings.append(
                {
                    "code": "WETLAB_INVALID_RRID_FORMAT",
                    "severity": "medium",
                    "anchor": rec["rrid"],
                    "message": f"Invalid RRID format: {rec['rrid']} ({rec['reason']})",
                    "details": rec,
                }
            )

    if parsed.parsed_doc is not None:
        bio_doc = parsed.parsed_doc
    else:
        extra_cell_lines = [
            f"Cell line {r.name} cells cultured in medium."
            for r in parsed.reagents
            if r.kind == "cell_line"
        ]
        bio_text = "\n".join([full_text, *extra_cell_lines]).strip()
        bio_doc = ParsedDoc(
            trace_id="wetlab_lint",
            source_path=parsed.title,
            text_blocks=(
                [TextBlock(page=0, bbox=(0.0, 0.0, 0.0, 0.0), text=bio_text)] if bio_text else []
            ),
            images=[],
            metadata={},
        )

    bio_report = screen_bio_reagents(bio_doc)
    iclac_alerts: list[dict[str, Any]] = list(bio_report.get("cell_line_alerts") or ())
    nucleotide_alerts: list[dict[str, Any]] = list(bio_report.get("nucleotide_alerts") or ())

    for alert in iclac_alerts:
        if alert.get("meta_acknowledged"):
            continue
        findings.append(
            {
                "code": "WETLAB_ICLAC_MISIDENTIFIED_CELL_LINE",
                "severity": str(alert.get("severity") or "high"),
                "anchor": str(alert.get("location") or "protocol"),
                "message": (
                    f"ICLAC misidentified cell line {alert['cell_line']!r}: claimed "
                    f"{alert['claimed_origin']!r}, true origin is {alert['true_origin']!r}."
                ),
                "details": alert,
            }
        )

    missing_rrids: list[dict[str, Any]] = []
    seen_missing_keys: set[tuple[str, str]] = set()

    for reag in parsed.reagents:
        if reag.kind not in ("antibody", "cell_line"):
            continue
        expected_prefix = "AB_" if reag.kind == "antibody" else "CVCL_"
        has_valid = bool(
            reag.rrid
            and classify_rrid(reag.rrid)["valid"]
            and classify_rrid(reag.rrid)["prefix"] == expected_prefix
        )
        if not has_valid:
            mkey = (reag.kind, reag.name.lower())
            if mkey not in seen_missing_keys:
                seen_missing_keys.add(mkey)
                item = {
                    "kind": reag.kind,
                    "mention": reag.name,
                    "expected_rrid_prefix": f"RRID:{expected_prefix}",
                    "anchor": reag.anchor,
                }
                missing_rrids.append(item)
                findings.append(
                    {
                        "code": "WETLAB_MISSING_RRID",
                        "severity": "medium",
                        "anchor": reag.anchor,
                        "message": (
                            f"{reag.kind.replace('_', ' ').title()} {reag.name!r} lacks a valid "
                            f"{item['expected_rrid_prefix']}... identifier."
                        ),
                        "details": item,
                    }
                )

    for step in parsed.steps:
        if step.op not in ("prose_sentence", "protocols_io_step"):
            continue
        txt = step.text
        for m_ab in _ANTIBODY_MENTION_RE.finditer(txt):
            mention = m_ab.group(0).strip()
            win = txt[max(0, m_ab.start() - 120) : min(len(txt), m_ab.end() + 160)]
            if not any(
                classify_rrid(f"RRID:{rm.group(1)}")["prefix"] == "AB_"
                and classify_rrid(f"RRID:{rm.group(1)}")["valid"]
                for rm in RRID_TOKEN_RE.finditer(win)
            ):
                mkey = ("antibody", mention.lower())
                if mkey not in seen_missing_keys:
                    seen_missing_keys.add(mkey)
                    item = {
                        "kind": "antibody",
                        "mention": mention,
                        "expected_rrid_prefix": "RRID:AB_",
                        "anchor": step.anchor,
                    }
                    missing_rrids.append(item)
                    findings.append(
                        {
                            "code": "WETLAB_MISSING_RRID",
                            "severity": "medium",
                            "anchor": step.anchor,
                            "message": (
                                f"Antibody mention {mention!r} lacks an RRID:AB_... identifier."
                            ),
                            "details": item,
                        }
                    )

        for m_cl in _CELL_LINE_MENTION_RE.finditer(txt):
            cand = m_cl.group(1).strip()
            if cand.lower() in _CELL_LINE_NON_NAMES or len(cand) < 2:
                continue
            win = txt[max(0, m_cl.start() - 120) : min(len(txt), m_cl.end() + 160)]
            if not any(
                classify_rrid(f"RRID:{rm.group(1)}")["prefix"] == "CVCL_"
                and classify_rrid(f"RRID:{rm.group(1)}")["valid"]
                for rm in RRID_TOKEN_RE.finditer(win)
            ):
                mkey = ("cell_line", cand.lower())
                if mkey not in seen_missing_keys:
                    seen_missing_keys.add(mkey)
                    item = {
                        "kind": "cell_line",
                        "mention": cand,
                        "expected_rrid_prefix": "RRID:CVCL_",
                        "anchor": step.anchor,
                    }
                    missing_rrids.append(item)
                    findings.append(
                        {
                            "code": "WETLAB_MISSING_RRID",
                            "severity": "medium",
                            "anchor": step.anchor,
                            "message": (
                                f"Cell line mention {cand!r} lacks an RRID:CVCL_... identifier."
                            ),
                            "details": item,
                        }
                    )

    return findings, {
        "rrids": rrid_records,
        "missing_rrid_mentions": missing_rrids,
        "iclac_cell_line_alerts": iclac_alerts,
        "nucleotide_alerts": nucleotide_alerts,
    }


def _build_enrichment_endpoint(identifier: str, kind: str) -> tuple[str, str]:
    """Return ``(provider, https_endpoint_url)`` for SciCrunch / Cellosaurus / PubChem."""
    ident = identifier.strip()
    eff_kind = kind.strip().lower()
    if eff_kind == "auto":
        upper = ident.upper()
        if upper.startswith(("RRID:CVCL_", "CVCL_")):
            eff_kind = "cellosaurus"
        elif upper.startswith("RRID:"):
            eff_kind = "rrid"
        else:
            eff_kind = "pubchem"

    if eff_kind == "cellosaurus":
        cvcl = ident.split(":", 1)[1] if ":" in ident else ident
        encoded = urllib.parse.quote(cvcl, safe="_-")
        return ("cellosaurus", f"https://api.cellosaurus.org/cell-line/{encoded}?format=json")
    if eff_kind == "rrid":
        canonical = ident if ident.upper().startswith("RRID:") else f"RRID:{ident}"
        encoded = urllib.parse.quote(canonical, safe=":_-")
        return ("scicrunch_rrid", f"https://scicrunch.org/resolver/{encoded}.json")
    if eff_kind == "pubchem":
        encoded = urllib.parse.quote(ident, safe="")
        return (
            "pubchem_pug_rest",
            "https://pubchem.ncbi.nlm.nih.gov/rest/pug/compound/name/"
            f"{encoded}/property/MolecularFormula,MolecularWeight,CanonicalSMILES/JSON",
        )
    raise ValueError(
        f"Unsupported enrichment kind {kind!r}; expected auto, rrid, cellosaurus, or pubchem"
    )


def _invoke_enrichment_client(
    url: str,
    *,
    http_client: Any | None,
    timeout_s: float,
) -> tuple[int, dict[str, Any]]:
    parsed_url = urllib.parse.urlparse(url)
    if parsed_url.scheme != "https" or parsed_url.hostname not in ALLOWED_ENRICHMENT_HOSTS:
        raise ValueError(f"Blocked non-allowlisted enrichment URL: {url!r}")

    if http_client is not None:
        if hasattr(http_client, "get") and callable(http_client.get):
            resp = http_client.get(url, timeout=timeout_s)
        elif callable(http_client):
            resp = http_client(url)
        else:
            raise TypeError("http_client must expose .get(url, timeout=...) or be callable")

        if isinstance(resp, Mapping):
            return 200, dict(resp)
        status_code = int(getattr(resp, "status_code", 200))
        if hasattr(resp, "json") and callable(resp.json):
            data = resp.json()
            return status_code, dict(data) if isinstance(data, Mapping) else {"data": data}
        text_body = str(getattr(resp, "text", ""))
        return status_code, json.loads(text_body) if text_body else {}

    req = urllib.request.Request(  # noqa: S310 - allowlisted HTTPS host verified above
        url,
        headers={
            "Accept": "application/json",
            "User-Agent": "ManuSift/0.4 (wetlab_protocol_lint)",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 - allowlisted HTTPS host
        status_code = int(getattr(resp, "status", 200))
        body = resp.read().decode("utf-8", errors="replace")
        return status_code, json.loads(body) if body else {}


def lookup_reagent_metadata(
    identifier: str,
    *,
    kind: str = "auto",
    allow_network: bool = False,
    http_client: Any | None = None,
    timeout_s: float = 10.0,
) -> dict[str, Any]:
    """Optional external reagent enrichment (SciCrunch RRID / Cellosaurus / PubChem).

    Strictly offline-safe by default (``allow_network=False`` makes zero network
    or client calls and returns offline metadata when available).
    """
    provider, endpoint_url = _build_enrichment_endpoint(identifier, kind)
    offline_mw = _lookup_offline_mw(identifier)
    offline_info: dict[str, Any] = {}
    if offline_mw is not None:
        offline_info["mw_g_per_mol"] = offline_mw
    if identifier.strip().upper().startswith("RRID:"):
        offline_info["rrid_classification"] = classify_rrid(identifier)

    if not allow_network:
        return {
            "identifier": identifier,
            "provider": provider,
            "endpoint_url": endpoint_url,
            "status": "offline_resolved" if offline_mw is not None else "offline_skipped",
            "network_used": False,
            "offline_metadata": offline_info,
            "remote_metadata": None,
        }

    try:
        status_code, payload = _invoke_enrichment_client(
            endpoint_url, http_client=http_client, timeout_s=timeout_s
        )
    except (OSError, ValueError, TypeError, json.JSONDecodeError, urllib.error.URLError) as exc:
        return {
            "identifier": identifier,
            "provider": provider,
            "endpoint_url": endpoint_url,
            "status": "lookup_error",
            "network_used": True,
            "error": str(exc),
            "offline_metadata": offline_info,
            "remote_metadata": None,
        }

    extracted: dict[str, Any] = {}
    if provider == "pubchem_pug_rest":
        props = (payload.get("PropertyTable") or {}).get("Properties") or []
        if isinstance(props, list) and props and isinstance(props[0], Mapping):
            mw_raw = props[0].get("MolecularWeight")
            if mw_raw is not None:
                extracted["mw_g_per_mol"] = float(mw_raw)
            if props[0].get("MolecularFormula"):
                extracted["molecular_formula"] = str(props[0]["MolecularFormula"])

    return {
        "identifier": identifier,
        "provider": provider,
        "endpoint_url": endpoint_url,
        "status": "resolved" if 200 <= status_code < 300 else "http_error",
        "http_status": status_code,
        "network_used": True,
        "offline_metadata": offline_info,
        "remote_metadata": payload,
        "extracted": extracted,
    }
