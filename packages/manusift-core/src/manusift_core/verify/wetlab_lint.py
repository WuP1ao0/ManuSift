"""Deterministic static pre-execution wet-lab protocol linter (Phase 3 P3-03).

Explicitly scoped as ``VERIFIABILITY_CLASS = "wetlab_static_lint_only"``.
Every result includes an explicit Layer 0 :class:`BlockerCertificate` attesting
that physical wet-lab execution, biological reactivity, and benchtop outcomes
cannot be verified computationally and require L5 cloud-lab or benchtop
replication handoff.

Deterministic checks:
1. Lazy-``pint`` stoichiometry & dilution conservation (``C1*V1 = C2*V2`` and
   ``mass = M * V * MW`` against an offline common-reagent molecular-weight table).
2. Instrument & physical bounds lint (``WETLAB_RPM_WITHOUT_RCF``,
   ``WETLAB_VOLUME_OVERFLOW``, ``WETLAB_MISSING_INCUBATION_PARAM``,
   ``WETLAB_IMPLAUSIBLE_TEMPERATURE``).
3. Reagent, cell-line & RRID validation (SciCrunch RRID prefix classification,
   missing-RRID flagging, offline ICLAC register cross-check via
   ``packs/bio/bio_reagents.py``, plus offline-safe optional enrichment contract
   ``lookup_reagent_metadata``).
4. ARRIVE / MDAR / CONSORT reporting checklist scoring.

STRICT LAZY-IMPORT INVARIANT (MS002): ``pint`` is imported ONLY inside executing
functions, never at module top level.
"""

from __future__ import annotations

import math
import re
from typing import Any

from manusift_primitives.coverage import (
    BlockerCertificate,
    ReproducibilityTier,
    evaluate_coverage,
)
from manusift_primitives.escalation import (
    EscalationCode,
    EscalationEvidence,
    EscalationItem,
)

from ._wetlab_parsers import (
    _detect_protocol_format,
    _load_source,
    _parse_autoprotocol,
    _parse_labop,
    _parse_prose,
    _parse_protocols_io,
)
from ._wetlab_reagents import (
    ALLOWED_ENRICHMENT_HOSTS,
    _check_reagents_rrids_and_iclac,
    classify_rrid,
    lookup_reagent_metadata,
)
from ._wetlab_units import (
    COMMON_REAGENT_MW_G_PER_MOL,
    CONTAINER_WELL_CAPACITY_UL,
    DEFAULT_STOICHIOMETRY_RTOL,
    MAX_BIO_TEMP_C,
    MIN_BIO_TEMP_C,
    _get_pint_ureg,
    _lookup_offline_mw,
    _parse_pint_quantity,
    _parse_temperature_c,
    _parse_volume_ul,
    _ParsedProtocol,
    _ProtocolStep,
    _resolve_container_capacity_ul,
    _split_well_ref,
)

VERIFIABILITY_CLASS = "wetlab_static_lint_only"

WETLAB_PHYSICAL_BLOCKER = BlockerCertificate(
    blocker_code="WETLAB_PHYSICAL_EXECUTION_REQUIRED",
    owner="physical_wetlab",
    ceiling_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
    detail=(
        "Static pre-execution wet-lab protocol lint only "
        "(verifiability_class='wetlab_static_lint_only'). Physical wet-lab execution, "
        "reagent lot reactivity, and benchtop outcomes require L5 cloud-lab or "
        "benchtop replication."
    ),
    remediation=(
        "Resolve static protocol issues, then export an Autoprotocol/LabOP or "
        "RO-Crate 1.1 / IEEE 2791 BCO package for L5 cloud-lab or benchtop handoff."
    ),
    evidence_refs=(VERIFIABILITY_CLASS,),
)

VALID_FORMATS: frozenset[str] = frozenset(
    {"auto", "autoprotocol", "labop", "protocols_io", "prose"}
)

_PROSE_RPM_RE = re.compile(r"(?P<val>\d[\d,]*(?:\.\d+)?)\s*(?:rpm|r\.p\.m\.)\b", re.IGNORECASE)
_PROSE_RCF_RE = re.compile(
    r"(?P<val>\d[\d,]*(?:\.\d+)?)\s*(?:[×x*]\s*g\b|xg\b|rcf\b|g[\s\-]?force\b)"
    r"|\brcf\s*(?:of|=|:)?\s*(?P<val2>\d[\d,]*(?:\.\d+)?)",
    re.IGNORECASE,
)
_PROSE_ROTOR_RADIUS_RE = re.compile(
    r"\b(?:rotor\s+radius|radius\s+of|r\s*=|rotor\s+diameter)\s*"
    r"\d+(?:\.\d+)?\s*(?:mm|cm|m|in)\b",
    re.IGNORECASE,
)
_PROSE_CONC_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*(mM|uM|µM|μM|nM|pM|fM|M|mg/mL|ug/mL|µg/mL|ng/uL|ng/µL)\b"
)
_PROSE_VOL_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*(uL|µL|μL|ul|mL|ml|L)\b"
    r"(?!\s*(?:microcentrifuge|microfuge|eppendorf|conical|centrifuge|falcon|micro|polypropylene|screw[\-\s]?cap|cryo|pcr)?\s*(?:tubes?|vials?|bottles?|flasks?)\b)",
    re.IGNORECASE,
)
_PROSE_MASS_RE = re.compile(
    r"(?<![A-Za-z0-9×x*])(\d+(?:\.\d+)?)\s*(kg|mg|ug|µg|μg|ng|g)\b(?!\s*(?:force|rcf)\b)"
)
_PROSE_DILUTION_RE = re.compile(
    r"\b(?:1\s*:\s*\d[\d,]*(?:\.\d+)?|\d+(?:\.\d+)?[\-\s]?fold\s+dilut(?:ion|ed)|serial\s+dilutions?)\b",
    re.IGNORECASE,
)
_PROSE_TEMP_RE = re.compile(
    r"(?<![A-Za-z0-9])([-−–]?\d+(?:\.\d+)?)\s*"
    r"(?:°\s*([CF])|([CF])\b(?=\s*(?:for|in|with|under|at|to|overnight|and|,|\.|;|\)|$))|(kelvin)\b)"
)
_PROSE_NAMED_TEMP_RE = re.compile(
    r"\b(?:room\s+temperature|ambient\s+temperature|on\s+ice|ice[\-\s]cold|RT)\b",
    re.IGNORECASE,
)
_PROSE_DURATION_RE = re.compile(
    r"\b(?:(\d+(?:\.\d+)?)\s*(?:seconds?|secs?|s|minutes?|mins?|min|hours?|hrs?|hr|h|days?|d)\b|overnight)\b",
    re.IGNORECASE,
)
_PROSE_INCUBATE_CUE_RE = re.compile(
    r"\b(?:incubat(?:e|ed|ing)|incubation\s+(?:at|for)|thermocycl(?:e|ed|ing)|"
    r"anneal(?:ed|ing)\s+(?:at|for)|denatur(?:e|ed|ing)\s+(?:at|for))\b",
    re.IGNORECASE,
)
_PROSE_CONTAINER_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("384-flat", re.compile(r"\b384[\-\s]?(?:well|flat)\b", re.IGNORECASE)),
    ("96-flat", re.compile(r"\b96[\-\s]?(?:well|flat|pcr)\b", re.IGNORECASE)),
    (
        "micro-1.5",
        re.compile(
            r"\b(?:micro[\-\s]?1\.5|1\.5[\-\s]?m[lL]\s+(?:microcentrifuge|eppendorf|micro)?\s*tubes?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "micro-2.0",
        re.compile(
            r"\b(?:micro[\-\s]?2(?:\.0)?|2(?:\.0)?[\-\s]?m[lL]\s+(?:microcentrifuge|eppendorf|micro)?\s*tubes?)\b",
            re.IGNORECASE,
        ),
    ),
)

_CHECKLIST_SPECS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "sample_size",
        re.compile(
            r"\bn\s*=\s*\d+|\bsample\s+size\b|\bpower\s+(?:calculation|analysis)\b|"
            r"\b\d+\s+(?:mice|rats|animals|patients|subjects|samples|donors|wells)\s+per\s+group\b|"
            r"\bcohort\s+of\s+\d+\b",
            re.IGNORECASE,
        ),
    ),
    (
        "replicates",
        re.compile(
            r"\b(?:biological|technical)\s+replicates?\b|\bin\s+(?:duplicate|triplicate|quadruplicate)\b|"
            r"\b(?:triplicates?|duplicates?|independent\s+experiments?)\b|\breplicates?\b",
            re.IGNORECASE,
        ),
    ),
    (
        "controls",
        re.compile(
            r"\b(?:positive|negative|vehicle|mock|sham|untreated|isotype|loading|no[\-\s]template|"
            r"NTC|blank|internal|matched|placebo)\s+controls?\b|"
            r"\bcontrol\s+(?:group|groups|arm|arms|well|wells|sample|samples|reaction|reactions)\b|"
            r"\bscrambled\s+(?:siRNA|shRNA|control)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "randomization",
        re.compile(
            r"\brandomi[sz](?:ed|ation|ing)\b|"
            r"\brandomly\s+(?:assigned|allocated|selected|divided|grouped|distributed)\b|"
            r"\b(?:block|stratified)\s+random",
            re.IGNORECASE,
        ),
    ),
    (
        "blinding",
        re.compile(
            r"\bblind(?:ed|ing)\b|\b(?:double|single)[\-\s]blind(?:ed)?\b|"
            r"\bmasked\s+(?:to|assessment|investigator|evaluator|observer)\b|"
            r"\bunaware\s+of\s+(?:group|treatment|allocation)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "ethics_approval",
        re.compile(
            r"\b(?:IACUC|IRB)\b|\bethic(?:s|al)\s+(?:committee|approval|board|review)\b|"
            r"\binstitutional\s+(?:animal\s+care|review\s+board)\b|"
            r"\binformed\s+consent\b|\bDeclaration\s+of\s+Helsinki\b|\banimal\s+welfare\b",
            re.IGNORECASE,
        ),
    ),
    (
        "reagent_catalog_or_rrid",
        re.compile(
            r"\bRRID\s*:\s*[A-Za-z0-9_:\-]+\b|"
            r"\bcat(?:alog)?\.?\s*(?:no\.?|#|number)?\s*[:=]?\s*[A-Za-z0-9\-]{3,}\b|"
            r"\bSKU\s*[:=#]?\s*[A-Za-z0-9\-]{3,}\b|\bAddgene\s*#?\s*\d+\b|"
            r"\bATCC\s+[A-Z]{2,}[\-\s]?[0-9]+\b",
            re.IGNORECASE,
        ),
    ),
)

_SEVERITY_ORDER: dict[str, int] = {"high": 0, "medium": 1, "low": 2, "info": 3}


# ---------------------------------------------------------------------------
# Check 1: Pint Stoichiometry & Dilution Conservation
# ---------------------------------------------------------------------------


def _check_dilutions(
    dilutions: list[dict[str, Any]],
    ureg: Any | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    results: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []

    for idx, spec in enumerate(dilutions):
        label = str(spec.get("id") or spec.get("label") or spec.get("reagent") or f"dilution_{idx}")
        anchor = str(spec.get("anchor") or f"dilutions[{idx}]")
        rtol = float(spec.get("rtol", DEFAULT_STOICHIOMETRY_RTOL))

        if ureg is None:
            results.append(
                {
                    "id": label,
                    "anchor": anchor,
                    "status": "unverifiable_missing_dep",
                    "detail": "pint is not installed",
                }
            )
            continue

        try:
            q_c1 = _parse_pint_quantity(ureg, spec.get("c1"))
            q_v1 = _parse_pint_quantity(ureg, spec.get("v1"))
            q_c2 = _parse_pint_quantity(ureg, spec.get("c2"))
            q_v2 = _parse_pint_quantity(ureg, spec.get("v2"))
        except Exception as exc:  # noqa: BLE001
            findings.append(
                {
                    "code": "WETLAB_STOICHIOMETRY_UNIT_MISMATCH",
                    "severity": "high",
                    "anchor": anchor,
                    "message": f"Unable to parse dilution quantities for {label!r}: {exc}",
                    "details": {"id": label, "spec": dict(spec)},
                }
            )
            results.append(
                {"id": label, "anchor": anchor, "status": "unit_error", "error": str(exc)}
            )
            continue

        if (
            q_v1.dimensionality != ureg.liter.dimensionality
            or q_v2.dimensionality != ureg.liter.dimensionality
        ):
            msg = (
                f"Dilution {label!r} v1/v2 must have volume dimensionality "
                f"(got {q_v1.dimensionality} and {q_v2.dimensionality})."
            )
            findings.append(
                {
                    "code": "WETLAB_STOICHIOMETRY_UNIT_MISMATCH",
                    "severity": "high",
                    "anchor": anchor,
                    "message": msg,
                    "details": {"id": label},
                }
            )
            results.append({"id": label, "anchor": anchor, "status": "unit_error", "error": msg})
            continue

        n1 = q_c1 * q_v1
        n2 = q_c2 * q_v2
        if n1.dimensionality != n2.dimensionality:
            msg = (
                f"Dilution {label!r} has incompatible C*V dimensions: "
                f"{n1.dimensionality} vs {n2.dimensionality}."
            )
            findings.append(
                {
                    "code": "WETLAB_STOICHIOMETRY_UNIT_MISMATCH",
                    "severity": "high",
                    "anchor": anchor,
                    "message": msg,
                    "details": {"id": label},
                }
            )
            results.append({"id": label, "anchor": anchor, "status": "unit_error", "error": msg})
            continue

        n1_base = n1.to_base_units()
        n2_base = n2.to(n1_base.units)
        v1_mag = float(n1_base.magnitude)
        v2_mag = float(n2_base.magnitude)

        if v1_mag <= 0.0 or v2_mag <= 0.0 or not (math.isfinite(v1_mag) and math.isfinite(v2_mag)):
            msg = f"Dilution {label!r} requires positive finite quantities."
            findings.append(
                {
                    "code": "WETLAB_DILUTION_CONSERVATION_ERROR",
                    "severity": "high",
                    "anchor": anchor,
                    "message": msg,
                    "details": {"id": label},
                }
            )
            results.append({"id": label, "anchor": anchor, "status": "failed", "error": msg})
            continue

        rel_err = abs(v1_mag - v2_mag) / max(abs(v1_mag), abs(v2_mag), 1e-18)
        expected_c2 = (n1 / q_v2).to(q_c2.units)
        passed = rel_err <= rtol
        rec = {
            "id": label,
            "anchor": anchor,
            "status": "passed" if passed else "failed",
            "c1_v1": f"{n1.to_compact():.6g}",
            "c2_v2": f"{n2.to_compact():.6g}",
            "expected_c2": f"{expected_c2:.6g}",
            "rel_error": round(rel_err, 6),
            "rtol": rtol,
        }
        results.append(rec)
        if not passed:
            findings.append(
                {
                    "code": "WETLAB_DILUTION_CONSERVATION_ERROR",
                    "severity": "high",
                    "anchor": anchor,
                    "message": (
                        f"Dilution conservation violation for {label!r}: C1*V1 ({rec['c1_v1']}) != "
                        f"C2*V2 ({rec['c2_v2']}), rel_err={rel_err:.4f} > rtol={rtol}. "
                        f"Expected C2 ≈ {rec['expected_c2']}."
                    ),
                    "details": rec,
                }
            )

    return results, findings


def _check_molarity_recipes(
    recipes: list[dict[str, Any]],
    ureg: Any | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[EscalationItem]]:
    results: list[dict[str, Any]] = []
    findings: list[dict[str, Any]] = []
    escalations: list[EscalationItem] = []

    for idx, spec in enumerate(recipes):
        reagent_name = str(spec.get("reagent") or "").strip()
        label = str(spec.get("id") or reagent_name or f"recipe_{idx}")
        anchor = str(spec.get("anchor") or f"molarity_recipes[{idx}]")
        rtol = float(spec.get("rtol", DEFAULT_STOICHIOMETRY_RTOL))

        if ureg is None:
            results.append(
                {
                    "id": label,
                    "anchor": anchor,
                    "status": "unverifiable_missing_dep",
                    "detail": "pint is not installed",
                }
            )
            continue

        raw_mw = spec.get("mw_g_per_mol")
        if raw_mw is not None:
            mw: float | None = float(raw_mw)
            mw_source = "explicit"
        else:
            mw = _lookup_offline_mw(reagent_name)
            mw_source = "offline_table"

        if mw is None or mw <= 0.0:
            msg = (
                f"Molecular weight unknown for reagent {reagent_name or label!r}; "
                "refusing to guess MW (fail-closed)."
            )
            findings.append(
                {
                    "code": "WETLAB_UNKNOWN_REAGENT_MW",
                    "severity": "medium",
                    "anchor": anchor,
                    "message": msg,
                    "details": {"id": label, "reagent": reagent_name},
                }
            )
            escalations.append(
                EscalationItem(
                    code=EscalationCode.UNDERSPECIFIED_PARAM,
                    question=f"Provide explicit mw_g_per_mol for reagent {reagent_name or label!r}.",
                    blocking=False,
                    evidence=(EscalationEvidence(source=anchor, excerpt=msg),),
                    remediation="Supply mw_g_per_mol in molarity_recipes or enable allow_network=True for PubChem lookup.",
                )
            )
            results.append(
                {
                    "id": label,
                    "anchor": anchor,
                    "status": "unknown_reagent_mw",
                    "reagent": reagent_name,
                }
            )
            continue

        try:
            q_mass = _parse_pint_quantity(ureg, spec.get("mass"))
            q_mol = _parse_pint_quantity(ureg, spec.get("molarity") or spec.get("concentration"))
            q_vol = _parse_pint_quantity(ureg, spec.get("volume"))
            observed_g = float(q_mass.to("gram").magnitude)
            moles = (q_mol * q_vol).to("mol")
            expected_g = float((moles * ureg.Quantity(mw, "gram / mol")).to("gram").magnitude)
        except Exception as exc:  # noqa: BLE001
            findings.append(
                {
                    "code": "WETLAB_STOICHIOMETRY_UNIT_MISMATCH",
                    "severity": "high",
                    "anchor": anchor,
                    "message": f"Invalid molarity recipe units for {label!r}: {exc}",
                    "details": {"id": label},
                }
            )
            results.append(
                {"id": label, "anchor": anchor, "status": "unit_error", "error": str(exc)}
            )
            continue

        if observed_g <= 0.0 or expected_g <= 0.0:
            msg = f"Molarity recipe {label!r} requires positive mass, molarity, and volume."
            findings.append(
                {
                    "code": "WETLAB_MOLARITY_MASS_ERROR",
                    "severity": "high",
                    "anchor": anchor,
                    "message": msg,
                    "details": {"id": label},
                }
            )
            results.append({"id": label, "anchor": anchor, "status": "failed", "error": msg})
            continue

        rel_err = abs(observed_g - expected_g) / max(abs(observed_g), abs(expected_g), 1e-18)
        passed = rel_err <= rtol
        rec = {
            "id": label,
            "reagent": reagent_name or None,
            "anchor": anchor,
            "status": "passed" if passed else "failed",
            "mw_g_per_mol": mw,
            "mw_source": mw_source,
            "observed_mass_g": round(observed_g, 6),
            "expected_mass_g": round(expected_g, 6),
            "rel_error": round(rel_err, 6),
            "rtol": rtol,
        }
        results.append(rec)
        if not passed:
            findings.append(
                {
                    "code": "WETLAB_MOLARITY_MASS_ERROR",
                    "severity": "high",
                    "anchor": anchor,
                    "message": (
                        f"Molarity-mass mismatch for {label!r} (MW={mw} g/mol): "
                        f"reported {observed_g:.4g} g != expected M*V*MW = {expected_g:.4g} g "
                        f"(rel_err={rel_err:.4f} > rtol={rtol})."
                    ),
                    "details": rec,
                }
            )

    return results, findings, escalations


# ---------------------------------------------------------------------------
# Check 2: Instrument & Physical Bounds Lint
# ---------------------------------------------------------------------------


def _check_prose_step_bounds(
    step: _ProtocolStep,
    findings: list[dict[str, Any]],
    quantities: dict[str, list[str]],
) -> None:
    text = step.text
    if not text:
        return

    for m in _PROSE_CONC_RE.finditer(text):
        quantities["concentrations"].append(f"{m.group(1)} {m.group(2)}")
    for m in _PROSE_VOL_RE.finditer(text):
        quantities["volumes"].append(f"{m.group(1)} {m.group(2)}")
    for m in _PROSE_MASS_RE.finditer(text):
        quantities["masses"].append(f"{m.group(1)} {m.group(2)}")
    for m in _PROSE_DILUTION_RE.finditer(text):
        quantities["dilutions"].append(m.group(0).strip())
    for m in _PROSE_DURATION_RE.finditer(text):
        quantities["durations"].append(m.group(0).strip())

    rpm_match = _PROSE_RPM_RE.search(text)
    if (
        rpm_match is not None
        and _PROSE_RCF_RE.search(text) is None
        and _PROSE_ROTOR_RADIUS_RE.search(text) is None
    ):
        rpm_val = float(rpm_match.group("val").replace(",", ""))
        findings.append(
            {
                "code": "WETLAB_RPM_WITHOUT_RCF",
                "severity": "high",
                "anchor": step.anchor,
                "message": (
                    f"Centrifuge speed reported as {rpm_val:g} rpm without RCF (×g) "
                    "or rotor radius; force is rotor-dependent and non-reproducible."
                ),
                "details": {"rpm": rpm_val, "excerpt": text[:200]},
            }
        )

    for c_type, c_pat in _PROSE_CONTAINER_PATTERNS:
        if c_pat.search(text) is None:
            continue
        cap_ul = CONTAINER_WELL_CAPACITY_UL[c_type]
        for v_match in _PROSE_VOL_RE.finditer(text):
            vol_ul = _parse_volume_ul(f"{v_match.group(1)} {v_match.group(2)}")
            if vol_ul is not None and vol_ul > cap_ul:
                findings.append(
                    {
                        "code": "WETLAB_VOLUME_OVERFLOW",
                        "severity": "high",
                        "anchor": step.anchor,
                        "message": f"Volume {vol_ul:g} uL exceeds {c_type} capacity ({cap_ul:g} uL).",
                        "details": {
                            "container_type": c_type,
                            "volume_ul": vol_ul,
                            "max_capacity_ul": cap_ul,
                            "excerpt": text[:200],
                        },
                    }
                )

    found_temp_c: list[float] = []
    for t_match in _PROSE_TEMP_RE.finditer(text):
        unit_char = t_match.group(2) or t_match.group(3) or t_match.group(4)
        temp_c = _parse_temperature_c(f"{t_match.group(1)} {unit_char}")
        if temp_c is not None:
            found_temp_c.append(temp_c)
            quantities["temperatures"].append(f"{temp_c:g} C")
            if temp_c < MIN_BIO_TEMP_C or temp_c > MAX_BIO_TEMP_C:
                findings.append(
                    {
                        "code": "WETLAB_IMPLAUSIBLE_TEMPERATURE",
                        "severity": "high",
                        "anchor": step.anchor,
                        "message": (
                            f"Physically implausible aqueous bio temperature {temp_c:g} °C "
                            f"(expected [{MIN_BIO_TEMP_C:g}, {MAX_BIO_TEMP_C:g}] °C)."
                        ),
                        "details": {
                            "temperature_c": round(temp_c, 3),
                            "min_c": MIN_BIO_TEMP_C,
                            "max_c": MAX_BIO_TEMP_C,
                            "excerpt": text[:200],
                        },
                    }
                )

    if _PROSE_INCUBATE_CUE_RE.search(text) is not None:
        has_temp = bool(found_temp_c) or (_PROSE_NAMED_TEMP_RE.search(text) is not None)
        has_dur = _PROSE_DURATION_RE.search(text) is not None
        missing: list[str] = []
        if not has_temp:
            missing.append("temperature")
        if not has_dur:
            missing.append("duration")
        if missing:
            findings.append(
                {
                    "code": "WETLAB_MISSING_INCUBATION_PARAM",
                    "severity": "medium",
                    "anchor": step.anchor,
                    "message": (
                        f"Incubation/thermocycle step missing required parameter(s): "
                        f"{', '.join(missing)}."
                    ),
                    "details": {"missing_params": missing, "excerpt": text[:200]},
                }
            )


def _check_instrument_bounds(
    parsed: _ParsedProtocol,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    well_volumes: dict[str, float] = {}
    overflowed_wells: set[tuple[str, str]] = set()
    quantities: dict[str, list[str]] = {
        "concentrations": [],
        "volumes": [],
        "masses": [],
        "dilutions": [],
        "temperatures": [],
        "durations": [],
    }

    def _record_volume_addition(
        container_name: str,
        well: str,
        vol_ul: float | None,
        anchor: str,
        *,
        source_ref: str = "",
    ) -> None:
        if vol_ul is None:
            return
        if source_ref:
            src_c, src_w = _split_well_ref(source_ref)
            src_key = f"{src_c}/{src_w}"
            if src_key in well_volumes:
                well_volumes[src_key] = max(0.0, well_volumes[src_key] - vol_ul)

        key = f"{container_name}/{well}"
        new_vol = well_volumes.get(key, 0.0) + vol_ul
        well_volumes[key] = new_vol

        spec = parsed.containers.get(container_name)
        cap_ul: float | None = spec.max_well_volume_ul if spec is not None else None
        ctype = spec.container_type if spec is not None else ""
        if cap_ul is None:
            ctype, cap_ul = _resolve_container_capacity_ul(container_name)

        if cap_ul is not None and (vol_ul > cap_ul or new_vol > cap_ul):
            dedup_key = (anchor, key)
            if dedup_key not in overflowed_wells:
                overflowed_wells.add(dedup_key)
                findings.append(
                    {
                        "code": "WETLAB_VOLUME_OVERFLOW",
                        "severity": "high",
                        "anchor": anchor,
                        "message": (
                            f"Well {key!r} ({ctype}) reaches {new_vol:g} uL, exceeding "
                            f"container capacity ({cap_ul:g} uL)."
                        ),
                        "details": {
                            "container": container_name,
                            "container_type": ctype,
                            "well": well,
                            "transfer_volume_ul": vol_ul,
                            "cumulative_volume_ul": new_vol,
                            "max_capacity_ul": cap_ul,
                        },
                    }
                )

    def _check_temp_bounds(temp_c: float | None, anchor: str) -> None:
        if temp_c is None:
            return
        if temp_c < MIN_BIO_TEMP_C or temp_c > MAX_BIO_TEMP_C:
            findings.append(
                {
                    "code": "WETLAB_IMPLAUSIBLE_TEMPERATURE",
                    "severity": "high",
                    "anchor": anchor,
                    "message": (
                        f"Physically implausible aqueous bio temperature {temp_c:g} °C "
                        f"(expected [{MIN_BIO_TEMP_C:g}, {MAX_BIO_TEMP_C:g}] °C)."
                    ),
                    "details": {
                        "temperature_c": round(temp_c, 3),
                        "min_c": MIN_BIO_TEMP_C,
                        "max_c": MAX_BIO_TEMP_C,
                    },
                }
            )

    for step in parsed.steps:
        p = step.params
        if step.op == "pipette":
            for tr in p.get("transfers") or ():
                dst_c, dst_w = _split_well_ref(str(tr.get("to") or ""))
                _record_volume_addition(
                    dst_c,
                    dst_w,
                    tr.get("volume_ul"),
                    str(tr.get("anchor") or step.anchor),
                    source_ref=str(tr.get("from") or ""),
                )

        elif step.op == "dispense":
            for disp in p.get("dispenses") or ():
                _record_volume_addition(
                    str(disp.get("container") or ""),
                    str(disp.get("well") or "0"),
                    disp.get("volume_ul"),
                    str(disp.get("anchor") or step.anchor),
                )

        elif step.op == "incubate":
            missing: list[str] = []
            if p.get("temperature_c") is None:
                missing.append("temperature")
            if p.get("duration_s") is None:
                missing.append("duration")
            if missing:
                findings.append(
                    {
                        "code": "WETLAB_MISSING_INCUBATION_PARAM",
                        "severity": "medium",
                        "anchor": step.anchor,
                        "message": f"Incubation step missing required parameter(s): {', '.join(missing)}.",
                        "details": {"missing_params": missing, "object": p.get("object")},
                    }
                )
            _check_temp_bounds(p.get("temperature_c"), step.anchor)

        elif step.op == "thermocycle":
            tc_steps = p.get("steps") or []
            if not tc_steps:
                findings.append(
                    {
                        "code": "WETLAB_MISSING_INCUBATION_PARAM",
                        "severity": "medium",
                        "anchor": step.anchor,
                        "message": "Thermocycle step defines no temperature/duration sub-steps.",
                        "details": {"missing_params": ["temperature", "duration"]},
                    }
                )
            for sub in tc_steps:
                sub_missing: list[str] = []
                if sub.get("temperature_c") is None:
                    sub_missing.append("temperature")
                if sub.get("duration_s") is None:
                    sub_missing.append("duration")
                if sub_missing:
                    findings.append(
                        {
                            "code": "WETLAB_MISSING_INCUBATION_PARAM",
                            "severity": "medium",
                            "anchor": str(sub.get("anchor") or step.anchor),
                            "message": (
                                f"Thermocycle sub-step missing required parameter(s): "
                                f"{', '.join(sub_missing)}."
                            ),
                            "details": {"missing_params": sub_missing},
                        }
                    )
                _check_temp_bounds(sub.get("temperature_c"), str(sub.get("anchor") or step.anchor))
            if p.get("volume_ul") is not None and p.get("object"):
                _record_volume_addition(str(p["object"]), "0", p["volume_ul"], step.anchor)

        elif step.op == "spin":
            if (
                p.get("rpm") is not None
                and p.get("rcf_g") is None
                and p.get("rotor_radius") is None
            ):
                findings.append(
                    {
                        "code": "WETLAB_RPM_WITHOUT_RCF",
                        "severity": "high",
                        "anchor": step.anchor,
                        "message": f"Spin step specifies {p['rpm']:g} rpm without RCF (×g) or rotor radius.",
                        "details": {"rpm": p["rpm"], "object": p.get("object")},
                    }
                )
            _check_temp_bounds(p.get("temperature_c"), step.anchor)

        elif step.op == "protocols_io_step":
            for tr in p.get("transfers") or ():
                dst_c, dst_w = _split_well_ref(str(tr.get("to") or ""))
                _record_volume_addition(
                    dst_c, dst_w, tr.get("volume_ul"), str(tr.get("anchor") or step.anchor)
                )
            if (
                p.get("rpm") is not None
                and p.get("rcf_g") is None
                and p.get("rotor_radius") is None
            ):
                findings.append(
                    {
                        "code": "WETLAB_RPM_WITHOUT_RCF",
                        "severity": "high",
                        "anchor": step.anchor,
                        "message": f"Spin component specifies {p['rpm']:g} rpm without RCF (×g) or rotor radius.",
                        "details": {"rpm": p["rpm"]},
                    }
                )
            _check_temp_bounds(p.get("temperature_c"), step.anchor)
            _check_prose_step_bounds(step, findings, quantities)

        elif step.op == "prose_sentence":
            _check_prose_step_bounds(step, findings, quantities)

    summary = {
        "containers": [
            {
                "name": c.name,
                "container_type": c.container_type,
                "max_well_volume_ul": c.max_well_volume_ul,
                "anchor": c.anchor,
            }
            for c in sorted(parsed.containers.values(), key=lambda x: x.name)
        ],
        "well_volumes_ul": {k: round(v, 3) for k, v in sorted(well_volumes.items())},
        "rpm_without_rcf_count": sum(1 for f in findings if f["code"] == "WETLAB_RPM_WITHOUT_RCF"),
        "volume_overflow_count": sum(1 for f in findings if f["code"] == "WETLAB_VOLUME_OVERFLOW"),
        "missing_incubation_param_count": sum(
            1 for f in findings if f["code"] == "WETLAB_MISSING_INCUBATION_PARAM"
        ),
        "implausible_temperature_count": sum(
            1 for f in findings if f["code"] == "WETLAB_IMPLAUSIBLE_TEMPERATURE"
        ),
        "parsed_quantities": quantities,
    }
    return findings, summary


# ---------------------------------------------------------------------------
# Check 4: ARRIVE / MDAR / CONSORT Reporting Checklist
# ---------------------------------------------------------------------------


def _evaluate_reporting_checklist(
    parsed: _ParsedProtocol,
    rrid_records: list[dict[str, Any]],
) -> dict[str, Any]:
    text = parsed.full_text
    items: dict[str, dict[str, Any]] = {}
    present_items: list[str] = []
    missing_items: list[str] = []

    has_structured_catalog_or_rrid = any(r["valid"] for r in rrid_records) or any(
        bool(rg.catalog or rg.rrid) for rg in parsed.reagents
    )

    for key, pattern in _CHECKLIST_SPECS:
        matches = [m.group(0).strip() for m in pattern.finditer(text)]
        dedup_ev = list(dict.fromkeys(matches))[:5]
        present = bool(dedup_ev)
        if key == "reagent_catalog_or_rrid" and has_structured_catalog_or_rrid:
            present = True
            if not dedup_ev:
                dedup_ev = ["structured_reagent_catalog_or_rrid"]
        items[key] = {"present": present, "evidence": dedup_ev}
        if present:
            present_items.append(key)
        else:
            missing_items.append(key)

    total = len(_CHECKLIST_SPECS)
    score = round(len(present_items) / total, 4) if total else 0.0
    return {
        "frameworks": ["ARRIVE", "MDAR", "CONSORT"],
        "checklist_score": score,
        "present_count": len(present_items),
        "total_items": total,
        "present_items": present_items,
        "missing_items": missing_items,
        "items": items,
    }


# ---------------------------------------------------------------------------
# Public Entrypoint
# ---------------------------------------------------------------------------


def lint_wetlab_protocol(
    protocol_source: str | dict[str, Any],
    *,
    protocol_format: str = "auto",
    dilutions: list[dict[str, Any]] | None = None,
    molarity_recipes: list[dict[str, Any]] | None = None,
    allow_network: bool = False,
    http_client: Any | None = None,
) -> dict[str, Any]:
    """Deterministically lint a wet-lab protocol without executing physical biology.

    Always returns ``verifiability_class = "wetlab_static_lint_only"`` alongside
    an explicit :class:`BlockerCertificate` noting physical wet-lab replication
    requires L5 cloud-lab or benchtop execution.
    """
    fmt = protocol_format.strip().lower()
    if fmt not in VALID_FORMATS:
        raise ValueError(
            f"Unsupported protocol_format {protocol_format!r}; "
            f"expected one of {sorted(VALID_FORMATS)}"
        )

    loaded, source_path = _load_source(protocol_source)
    detected_format = _detect_protocol_format(loaded) if fmt == "auto" else fmt

    if detected_format == "autoprotocol":
        if not isinstance(loaded, dict):
            raise ValueError("Autoprotocol input must be a JSON object or path to JSON file")
        parsed = _parse_autoprotocol(loaded)
    elif detected_format == "labop":
        if not isinstance(loaded, dict):
            raise ValueError("LabOP input must be a JSON-LD object or path to JSON-LD file")
        parsed = _parse_labop(loaded)
    elif detected_format == "protocols_io":
        if not isinstance(loaded, dict):
            raise ValueError("Protocols.io input must be a JSON object or path to JSON file")
        parsed = _parse_protocols_io(loaded)
    else:
        parsed = _parse_prose(loaded)

    all_dilutions = [*parsed.extracted_dilutions, *(dilutions or ())]
    all_recipes = [*parsed.extracted_recipes, *(molarity_recipes or ())]

    ureg = _get_pint_ureg() if (all_dilutions or all_recipes) else None
    stoich_backend = (
        "pint"
        if ureg is not None
        else ("not_needed" if not (all_dilutions or all_recipes) else "missing_optional_dep")
    )

    dil_results, dil_findings = _check_dilutions(all_dilutions, ureg)
    mol_results, mol_findings, escalations = _check_molarity_recipes(all_recipes, ureg)
    bounds_findings, bounds_summary = _check_instrument_bounds(parsed)
    reagent_findings, reagent_summary = _check_reagents_rrids_and_iclac(parsed)
    checklist = _evaluate_reporting_checklist(parsed, reagent_summary["rrids"])

    enrichment_lookups: list[dict[str, Any]] = []
    if allow_network:
        for rrid_rec in reagent_summary["rrids"]:
            if rrid_rec["valid"]:
                enrichment_lookups.append(
                    lookup_reagent_metadata(
                        rrid_rec["rrid"],
                        kind="auto",
                        allow_network=True,
                        http_client=http_client,
                    )
                )
        for mol_rec in mol_results:
            if mol_rec.get("status") == "unknown_reagent_mw" and mol_rec.get("reagent"):
                enrichment_lookups.append(
                    lookup_reagent_metadata(
                        str(mol_rec["reagent"]),
                        kind="pubchem",
                        allow_network=True,
                        http_client=http_client,
                    )
                )

    findings = [*dil_findings, *mol_findings, *bounds_findings, *reagent_findings]
    findings.sort(
        key=lambda f: (
            _SEVERITY_ORDER.get(str(f.get("severity", "info")), 9),
            str(f.get("code", "")),
            str(f.get("anchor", "")),
            str(f.get("message", "")),
        )
    )

    high_count = sum(1 for f in findings if f.get("severity") == "high")
    med_count = sum(1 for f in findings if f.get("severity") == "medium")
    low_count = sum(1 for f in findings if f.get("severity") == "low")

    if findings:
        status = "lint_issues_found"
    elif escalations:
        status = "needs_clarification"
    else:
        status = "static_lint_clean"

    checked_modalities = [
        "wetlab_static_lint",
        "instrument_physical_bounds",
        "reagent_rrid_iclac",
        "reporting_checklist",
    ]
    if all_dilutions or all_recipes:
        checked_modalities.append("stoichiometry_pint")

    coverage = evaluate_coverage(
        checked_modalities=checked_modalities,
        requested_tier=ReproducibilityTier.L5_EXTERNAL_HANDOFF,
        achieved_tier=ReproducibilityTier.L1_INTERNAL_CONSISTENCY,
        blockers=(WETLAB_PHYSICAL_BLOCKER,),
        checks_executed=len(checked_modalities),
    )

    return {
        "adapter": "wetlab_protocol_lint",
        "verifiability_class": VERIFIABILITY_CLASS,
        "status": status,
        "never_guessed": True,
        "protocol_format": parsed.protocol_format,
        "title": parsed.title,
        "source_path": source_path,
        "blocker_certificate": WETLAB_PHYSICAL_BLOCKER.to_dict(),
        "blockers": [WETLAB_PHYSICAL_BLOCKER.to_dict()],
        "summary": {
            "steps_parsed": len(parsed.steps),
            "containers_parsed": len(parsed.containers),
            "reagents_parsed": len(parsed.reagents),
            "finding_count": len(findings),
            "high_severity_count": high_count,
            "medium_severity_count": med_count,
            "low_severity_count": low_count,
            "dilution_checks_passed": sum(1 for r in dil_results if r["status"] == "passed"),
            "dilution_checks_failed": sum(
                1 for r in dil_results if r["status"] in ("failed", "unit_error")
            ),
            "molarity_checks_passed": sum(1 for r in mol_results if r["status"] == "passed"),
            "molarity_checks_failed": sum(
                1 for r in mol_results if r["status"] in ("failed", "unit_error")
            ),
            "rrid_count": len(reagent_summary["rrids"]),
            "invalid_rrid_count": sum(1 for r in reagent_summary["rrids"] if not r["valid"]),
            "missing_rrid_count": len(reagent_summary["missing_rrid_mentions"]),
            "iclac_alerts_count": len(reagent_summary["iclac_cell_line_alerts"]),
            "checklist_score": checklist["checklist_score"],
            "checklist_missing_count": len(checklist["missing_items"]),
            "escalation_count": len(escalations),
        },
        "findings": findings,
        "stoichiometry": {
            "backend": stoich_backend,
            "dilutions": dil_results,
            "molarity_recipes": mol_results,
        },
        "instrument_bounds": bounds_summary,
        "reagents_and_rrids": reagent_summary,
        "reporting_checklist": checklist,
        "enrichment": {
            "allow_network": allow_network,
            "lookups": enrichment_lookups,
        },
        "escalations": [esc.to_dict() for esc in escalations],
        "coverage": coverage.to_dict(),
    }


__all__ = [
    "ALLOWED_ENRICHMENT_HOSTS",
    "COMMON_REAGENT_MW_G_PER_MOL",
    "CONTAINER_WELL_CAPACITY_UL",
    "VERIFIABILITY_CLASS",
    "WETLAB_PHYSICAL_BLOCKER",
    "classify_rrid",
    "lint_wetlab_protocol",
    "lookup_reagent_metadata",
]
