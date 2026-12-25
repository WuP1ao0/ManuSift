"""Unit-parsing, container-capacity, reagent-MW, and protocol IR helpers for wet-lab lint.

STRICT LAZY-IMPORT INVARIANT (MS002): ``pint`` is imported ONLY inside
:func:`_get_pint_ureg`, never at module top level.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from ..contracts import ParsedDoc

MIN_BIO_TEMP_C = -200.0
MAX_BIO_TEMP_C = 150.0
DEFAULT_STOICHIOMETRY_RTOL = 0.02

# Physical well/tube working capacities in microliters (uL)
CONTAINER_WELL_CAPACITY_UL: dict[str, float] = {
    "96-flat": 360.0,
    "96-flat-clear": 360.0,
    "96-flat-uv": 360.0,
    "96-v": 360.0,
    "96-u": 360.0,
    "96-pcr": 360.0,
    "96-well": 360.0,
    "384-flat": 120.0,
    "384-flat-clear": 120.0,
    "384-pcr": 120.0,
    "384-echo": 120.0,
    "384-well": 120.0,
    "micro-1.5": 1500.0,
    "micro-2.0": 2000.0,
    "96-deep": 2000.0,
    "15ml-conical": 15000.0,
    "50ml-conical": 50000.0,
}

# Autoprotocol named incubation locations mapped to nominal temperature in Celsius
AUTOPROTOCOL_WHERE_TEMP_C: dict[str, float] = {
    "ambient": 22.0,
    "warm_30": 30.0,
    "warm_35": 35.0,
    "warm_37": 37.0,
    "warm_42": 42.0,
    "cold_4": 4.0,
    "cold_20": -20.0,
    "cold_80": -80.0,
    "cold_196": -196.0,
}

# Offline curated molecular weights (g/mol) for common wet-lab reagents
COMMON_REAGENT_MW_G_PER_MOL: dict[str, float] = {
    "tris": 121.14,
    "tris base": 121.14,
    "trizma": 121.14,
    "tris-hcl": 157.60,
    "tris hcl": 157.60,
    "nacl": 58.44,
    "sodium chloride": 58.44,
    "kcl": 74.55,
    "potassium chloride": 74.55,
    "sds": 288.38,
    "sodium dodecyl sulfate": 288.38,
    "edta": 292.24,
    "na2edta": 336.21,
    "edta disodium": 336.21,
    "edta disodium dihydrate": 372.24,
    "hepes": 238.30,
    "dtt": 154.25,
    "dithiothreitol": 154.25,
    "dmso": 78.13,
    "dimethyl sulfoxide": 78.13,
    "glucose": 180.16,
    "d-glucose": 180.16,
    "dextrose": 180.16,
    "glycerol": 92.09,
    "sucrose": 342.30,
    "mgcl2": 95.21,
    "magnesium chloride": 95.21,
    "mgcl2 hexahydrate": 203.30,
    "cacl2": 110.98,
    "calcium chloride": 110.98,
    "cacl2 dihydrate": 147.01,
    "urea": 60.06,
    "bsa": 66430.0,
    "bovine serum albumin": 66430.0,
    "naoh": 40.00,
    "hcl": 36.46,
    "nahco3": 84.01,
    "na2hpo4": 141.96,
    "kh2po4": 136.09,
    "nh4cl": 53.49,
    "mes": 195.24,
    "mops": 209.26,
    "imidazole": 68.08,
    "glycine": 75.07,
    "egta": 380.35,
    "iptg": 238.30,
    "ampicillin": 349.41,
    "kanamycin": 484.50,
    "triton x-100": 647.0,
    "sodium acetate": 82.03,
    "naoac": 82.03,
    "ethanol": 46.07,
    "methanol": 32.04,
}

RRID_TOKEN_RE = re.compile(r"\bRRID\s*:\s*([A-Za-z0-9_:\-]+)\b")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


@dataclass(frozen=True)
class _ContainerSpec:
    name: str
    container_type: str
    max_well_volume_ul: float | None
    anchor: str


@dataclass(frozen=True)
class _ProtocolStep:
    step_id: str
    anchor: str
    op: str
    text: str
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class _ReagentMention:
    name: str
    kind: str
    rrid: str | None
    catalog: str | None
    vendor: str | None
    anchor: str


@dataclass
class _ParsedProtocol:
    protocol_format: str
    title: str
    containers: dict[str, _ContainerSpec] = field(default_factory=dict)
    steps: list[_ProtocolStep] = field(default_factory=list)
    reagents: list[_ReagentMention] = field(default_factory=list)
    extracted_dilutions: list[dict[str, Any]] = field(default_factory=list)
    extracted_recipes: list[dict[str, Any]] = field(default_factory=list)
    text_fragments: list[str] = field(default_factory=list)
    parsed_doc: ParsedDoc | None = None

    @property
    def full_text(self) -> str:
        return "\n".join(frag for frag in self.text_fragments if frag and frag.strip())


@lru_cache(maxsize=1)
def _get_pint_ureg() -> Any | None:
    """Lazily instantiate a Pint UnitRegistry inside function scope."""
    try:
        import pint

        return pint.UnitRegistry()
    except ImportError:
        return None


def _normalize_unit_string(raw: str, *, is_temperature: bool = False) -> str:
    """Normalize Autoprotocol/LabOP/prose unit strings into Pint-compatible syntax."""
    s = str(raw or "").strip()
    s = s.replace("µ", "u").replace("μ", "u").replace("−", "-").replace("–", "-")
    if ":" in s and not s.lower().startswith("rrid:"):
        parts = s.split(":", 1)
        if re.fullmatch(r"[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", parts[0].strip()):
            s = f"{parts[0].strip()} {parts[1].strip()}"
    s = re.sub(r"\bom:([A-Za-z_]+)", r"\1", s)
    s = s.replace("microlitre", "microliter").replace("millilitre", "milliliter")
    s = s.replace("litre", "liter")
    s = s.replace("°C", "degC").replace("℃", "degC").replace("°F", "degF").replace("℉", "degF")
    s = re.sub(r"\bcelsius\b", "degC", s, flags=re.IGNORECASE)
    s = re.sub(r"\bfahrenheit\b", "degF", s, flags=re.IGNORECASE)
    if is_temperature:
        s = re.sub(r"(\d)\s*C\b", r"\1 degC", s)
        s = re.sub(r"(\d)\s*F\b", r"\1 degF", s)
    m_fold = re.fullmatch(r"([+-]?\d+(?:\.\d+)?)\s*[xX]", s)
    if m_fold is not None:
        s = f"{m_fold.group(1)} dimensionless"
    return s


def _coerce_quantity_str(val: Any) -> str | None:
    """Convert raw string, numeric+unit dict, or om:Measure dict into a quantity string."""
    if val is None:
        return None
    if isinstance(val, str):
        stripped = val.strip()
        return stripped if stripped else None
    if isinstance(val, Mapping):
        if "om:hasNumericalValue" in val:
            num = val.get("om:hasNumericalValue")
            unit = val.get("om:hasUnit") or ""
            return f"{num} {unit}".strip()
        if "value" in val:
            inner_val = val.get("value")
            unit = val.get("unit") or val.get("units") or ""
            if isinstance(inner_val, Mapping):
                return _coerce_quantity_str(inner_val)
            if inner_val is None:
                return None
            return f"{inner_val} {unit}".strip() if unit else str(inner_val).strip()
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return str(val)
    return None


def _parse_pint_quantity(ureg: Any, raw: Any, *, is_temperature: bool = False) -> Any:
    raw_str = _coerce_quantity_str(raw)
    if not raw_str:
        raise ValueError("Empty quantity")
    norm = _normalize_unit_string(raw_str, is_temperature=is_temperature)
    if is_temperature:
        m_temp = re.fullmatch(
            r"([+-]?\d+(?:\.\d+)?)\s*(degC|degF|kelvin|K)",
            norm,
            re.IGNORECASE,
        )
        if m_temp is not None:
            mag = float(m_temp.group(1))
            u_tok = m_temp.group(2)
            u_norm = (
                "degC"
                if u_tok.lower() == "degc"
                else ("degF" if u_tok.lower() == "degf" else "kelvin")
            )
            return ureg.Quantity(mag, u_norm)
    return ureg.Quantity(norm)


def _parse_volume_ul(raw: Any) -> float | None:
    """Parse a volume quantity into microliters (uL) using pure regex or lazy Pint."""
    raw_str = _coerce_quantity_str(raw)
    if not raw_str:
        return None
    norm = _normalize_unit_string(raw_str)
    m = re.fullmatch(
        r"([+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*"
        r"(nanoliter|nl|microliter|microliters|ul|milliliter|milliliters|ml|liter|liters|l)",
        norm,
        re.IGNORECASE,
    )
    if m is not None:
        val = float(m.group(1))
        unit = m.group(2).lower()
        scale = {
            "nanoliter": 1e-3,
            "nl": 1e-3,
            "microliter": 1.0,
            "microliters": 1.0,
            "ul": 1.0,
            "milliliter": 1e3,
            "milliliters": 1e3,
            "ml": 1e3,
            "liter": 1e6,
            "liters": 1e6,
            "l": 1e6,
        }[unit]
        return val * scale

    ureg = _get_pint_ureg()
    if ureg is None:
        return None
    try:
        q = _parse_pint_quantity(ureg, raw_str)
        return float(q.to("microliter").magnitude)
    except Exception:  # noqa: BLE001
        return None


def _parse_temperature_c(raw: Any) -> float | None:
    """Parse a temperature quantity into degrees Celsius."""
    raw_str = _coerce_quantity_str(raw)
    if not raw_str:
        return None
    low = raw_str.strip().lower()
    if low in AUTOPROTOCOL_WHERE_TEMP_C:
        return AUTOPROTOCOL_WHERE_TEMP_C[low]
    if low in ("rt", "room temperature", "room temp", "ambient"):
        return 22.0
    if low in ("on ice", "ice", "ice-cold"):
        return 4.0

    norm = _normalize_unit_string(raw_str, is_temperature=True)
    m = re.fullmatch(
        r"([+-]?\d+(?:\.\d+)?)\s*(degC|degF|kelvin|K)",
        norm,
        re.IGNORECASE,
    )
    if m is not None:
        val = float(m.group(1))
        unit = m.group(2).lower()
        if unit == "degc":
            return val
        if unit == "degf":
            return (val - 32.0) * 5.0 / 9.0
        return val - 273.15

    ureg = _get_pint_ureg()
    if ureg is None:
        return None
    try:
        q = _parse_pint_quantity(ureg, raw_str, is_temperature=True)
        return float(q.to("degC").magnitude)
    except Exception:  # noqa: BLE001
        return None


def _parse_duration_s(raw: Any) -> float | None:
    """Parse a duration quantity into seconds."""
    raw_str = _coerce_quantity_str(raw)
    if not raw_str:
        return None
    if raw_str.strip().lower() == "overnight":
        return 16.0 * 3600.0
    norm = _normalize_unit_string(raw_str)
    m = re.fullmatch(
        r"([+-]?\d+(?:\.\d+)?)\s*"
        r"(ms|millisecond|milliseconds|s|sec|secs|second|seconds|"
        r"min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)",
        norm,
        re.IGNORECASE,
    )
    if m is not None:
        val = float(m.group(1))
        unit = m.group(2).lower()
        factors = {
            "ms": 1e-3,
            "millisecond": 1e-3,
            "milliseconds": 1e-3,
            "s": 1.0,
            "sec": 1.0,
            "secs": 1.0,
            "second": 1.0,
            "seconds": 1.0,
            "min": 60.0,
            "mins": 60.0,
            "minute": 60.0,
            "minutes": 60.0,
            "h": 3600.0,
            "hr": 3600.0,
            "hrs": 3600.0,
            "hour": 3600.0,
            "hours": 3600.0,
            "d": 86400.0,
            "day": 86400.0,
            "days": 86400.0,
        }
        return val * factors[unit]
    return None


def _parse_spin_speed(raw: Any) -> tuple[float | None, float | None]:
    """Return ``(rpm, rcf_g)`` from a spin acceleration/speed specification."""
    raw_str = _coerce_quantity_str(raw)
    if not raw_str:
        return None, None
    s = raw_str.strip().replace(",", "")
    rpm: float | None = None
    rcf: float | None = None

    m_rpm = re.search(r"(\d+(?:\.\d+)?)\s*:?\s*(?:rpm|r\.p\.m\.)\b", s, re.IGNORECASE)
    if m_rpm is not None:
        rpm = float(m_rpm.group(1))

    m_rcf = re.search(
        r"(\d+(?:\.\d+)?)\s*(?::\s*g\b|[×x*]\s*g\b|xg\b|:?\s*rcf\b|\s+g\b)",
        s,
        re.IGNORECASE,
    )
    if m_rcf is not None:
        rcf = float(m_rcf.group(1))

    return rpm, rcf


def _resolve_container_capacity_ul(container_type: str | None) -> tuple[str, float | None]:
    """Normalize a container type string and return ``(canonical_type, max_well_ul)``."""
    raw = str(container_type or "").strip().lower()
    if not raw:
        return "", None
    if raw in CONTAINER_WELL_CAPACITY_UL:
        return raw, CONTAINER_WELL_CAPACITY_UL[raw]
    if "deep" in raw and "96" in raw:
        return "96-deep", CONTAINER_WELL_CAPACITY_UL["96-deep"]
    if "384" in raw:
        return "384-flat", CONTAINER_WELL_CAPACITY_UL["384-flat"]
    if "96" in raw:
        return "96-flat", CONTAINER_WELL_CAPACITY_UL["96-flat"]
    if "1.5" in raw and ("micro" in raw or "tube" in raw or "ml" in raw or "eppendorf" in raw):
        return "micro-1.5", CONTAINER_WELL_CAPACITY_UL["micro-1.5"]
    if ("2.0" in raw or "2ml" in raw or "2-ml" in raw or "2 ml" in raw) and (
        "micro" in raw or "tube" in raw or "ml" in raw or "eppendorf" in raw
    ):
        return "micro-2.0", CONTAINER_WELL_CAPACITY_UL["micro-2.0"]
    if "50ml" in raw or "50-ml" in raw or "50 ml" in raw or "falcon-50" in raw:
        return "50ml-conical", CONTAINER_WELL_CAPACITY_UL["50ml-conical"]
    if "15ml" in raw or "15-ml" in raw or "15 ml" in raw or "falcon-15" in raw:
        return "15ml-conical", CONTAINER_WELL_CAPACITY_UL["15ml-conical"]
    return raw, None


def _lookup_offline_mw(reagent: str | None) -> float | None:
    if not reagent:
        return None
    norm = re.sub(r"\s+", " ", reagent.strip().lower())
    if norm in COMMON_REAGENT_MW_G_PER_MOL:
        return COMMON_REAGENT_MW_G_PER_MOL[norm]
    return COMMON_REAGENT_MW_G_PER_MOL.get(norm.replace("-", " "))


def _strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", _HTML_TAG_RE.sub(" ", text)).strip()


def _split_well_ref(ref: str) -> tuple[str, str]:
    """Split ``'assay_plate/0'`` or ``'assay_plate:A1'`` into ``(container, well)``."""
    s = str(ref or "").strip()
    if "/" in s:
        c, w = s.split("/", 1)
        return c.strip(), w.strip()
    if ":" in s:
        c, w = s.split(":", 1)
        return c.strip(), w.strip()
    return s, "0"


def _local_ld_name(raw_type: Any) -> str:
    """Strip JSON-LD URI or namespace prefix (e.g. ``labop:Protocol`` -> ``Protocol``)."""
    if isinstance(raw_type, list) and raw_type:
        raw_type = raw_type[0]
    s = str(raw_type or "").strip()
    if "#" in s:
        s = s.rsplit("#", 1)[-1]
    if "/" in s:
        s = s.rsplit("/", 1)[-1]
    if ":" in s:
        s = s.rsplit(":", 1)[-1]
    return s


def _classify_reagent_kind(name: str, explicit_kind: str = "") -> str:
    low_kind = explicit_kind.strip().lower()
    if low_kind in ("antibody", "ab", "primary_antibody", "secondary_antibody"):
        return "antibody"
    if low_kind in ("cell_line", "cell", "cells", "cell-line"):
        return "cell_line"
    if low_kind in ("plasmid", "vector"):
        return "plasmid"

    low = name.strip().lower()
    if re.search(r"\b(?:anti-|antibody|antibodies|mab|igg|polyclonal|monoclonal)\b", low):
        return "antibody"
    if re.search(r"\b(?:cell\s+line|cells)\b", low):
        return "cell_line"
    if re.search(r"\b(?:plasmid|addgene|vector)\b", low):
        return "plasmid"
    return low_kind or "reagent"
