"""Comprehensive tests for P3-03 deterministic wet-lab protocol linter (wetlab_protocol_lint)."""

from __future__ import annotations

import inspect
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from manusift_core import api
from manusift_core.contracts import ParsedDoc, TextBlock
from manusift_core.verify.wetlab_lint import (
    COMMON_REAGENT_MW_G_PER_MOL,
    VERIFIABILITY_CLASS,
    classify_rrid,
    lint_wetlab_protocol,
    lookup_reagent_metadata,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
HEAVY_LIBS = {
    "cv2",
    "scipy",
    "skimage",
    "pymupdf",
    "fitz",
    "openpyxl",
    "pdfplumber",
    "pikepdf",
    "torch",
    "easyocr",
    "numpy",
    "PIL",
    "imagehash",
    "sympy",
    "pint",
    "lxml",
}


def _assert_static_lint_honesty(result: dict[str, Any]) -> None:
    """Every wet-lab lint output MUST carry wetlab_static_lint_only + L5 physical blocker."""
    assert result["adapter"] == "wetlab_protocol_lint"
    assert result["verifiability_class"] == VERIFIABILITY_CLASS == "wetlab_static_lint_only"
    assert result["never_guessed"] is True
    blocker = result["blocker_certificate"]
    assert blocker["blocker_code"] == "WETLAB_PHYSICAL_EXECUTION_REQUIRED"
    assert blocker["ceiling_tier"] == "L1_INTERNAL_CONSISTENCY"
    assert "L5" in blocker["detail"]
    assert result["blockers"] == [blocker]
    assert result["coverage"]["can_claim_verified_match"] is False
    assert result["coverage"]["clearance_withheld"] is True


def test_l1_lazy_import_purity_zero_heavy_libs_including_pint() -> None:
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        [
            str(REPO_ROOT / "packages" / "manusift-primitives" / "src"),
            str(REPO_ROOT / "packages" / "manusift-core" / "src"),
        ]
    )
    code = (
        "import sys, manusift_core, manusift_core.api, manusift_core.verify.wetlab_lint; "
        f"bad = {sorted(HEAVY_LIBS)!r}; "
        "loaded = sorted(set(bad) & set(sys.modules)); "
        "assert not loaded, f'Heavy modules eagerly loaded: {loaded}'; "
        "print('L1_LAZY_OK')"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "L1_LAZY_OK" in proc.stdout

    # Verify exact facade signature on manusift_core.api
    sig = inspect.signature(api.lint_wetlab_protocol)
    assert list(sig.parameters.keys()) == [
        "protocol_source",
        "protocol_format",
        "dilutions",
        "molarity_recipes",
        "allow_network",
    ]


def test_autoprotocol_overflow_missing_incubate_and_rpm_without_rcf(tmp_path: Path) -> None:
    ap_protocol: dict[str, Any] = {
        "title": "Faulty Autoprotocol Assay",
        "refs": {
            "plate96": {"new": "96-flat", "discard": True},
            "plate384": {"new": "384-flat", "discard": True},
            "tube15": {"new": "micro-1.5", "discard": True},
            "tube20": {"new": "micro-2.0", "discard": True},
        },
        "instructions": [
            # Cumulative overflow on plate96/0: 200 + 200 = 400 uL > 360 uL
            {
                "op": "pipette",
                "groups": [
                    {
                        "transfer": [
                            {"from": "tube15/0", "to": "plate96/0", "volume": "200:microliter"},
                            {"from": "tube15/0", "to": "plate96/0", "volume": "200:microliter"},
                        ]
                    }
                ],
            },
            # Single dispense overflow on 384-flat: 150 uL > 120 uL
            {
                "op": "dispense",
                "object": "plate384",
                "reagent": "PBS",
                "columns": [{"column": 0, "volume": "150:microliter"}],
            },
            # Overflow on micro-1.5 (>1500 uL) and micro-2.0 (>2000 uL)
            {
                "op": "pipette",
                "groups": [
                    {
                        "transfer": [
                            {"from": "tube20/0", "to": "tube15/1", "volume": "1600:microliter"},
                            {"from": "tube15/0", "to": "tube20/1", "volume": "2.2:milliliter"},
                        ]
                    }
                ],
            },
            # Missing incubate duration
            {"op": "incubate", "object": "plate96", "where": "warm_37"},
            # Centrifuge in rpm without RCF or rotor radius
            {
                "op": "spin",
                "object": "tube15",
                "acceleration": "12000:rpm",
                "duration": "5:minute",
            },
            # Clean spin with RCF (must NOT trigger WETLAB_RPM_WITHOUT_RCF)
            {
                "op": "spin",
                "object": "tube20",
                "acceleration": "1000:g",
                "duration": "5:minute",
            },
            # Thermocycle step with implausible temperature (>150 C) and missing duration
            {
                "op": "thermocycle",
                "object": "plate96",
                "groups": [
                    {
                        "cycles": 30,
                        "steps": [
                            {"temperature": "185:celsius", "duration": "30:second"},
                            {"temperature": "60:celsius"},
                        ],
                    }
                ],
            },
        ],
    }

    # Test both direct dict and file-path loading via existing_file_path
    ap_file = tmp_path / "assay.json"
    ap_file.write_text(json.dumps(ap_protocol), encoding="utf-8")

    res_dict = api.lint_wetlab_protocol(ap_protocol)
    res_file = api.lint_wetlab_protocol(str(ap_file))

    for res in (res_dict, res_file):
        _assert_static_lint_honesty(res)
        assert res["protocol_format"] == "autoprotocol"
        assert res["status"] == "lint_issues_found"
        codes = [f["code"] for f in res["findings"]]
        assert codes.count("WETLAB_VOLUME_OVERFLOW") == 4
        assert codes.count("WETLAB_MISSING_INCUBATION_PARAM") == 2
        assert codes.count("WETLAB_RPM_WITHOUT_RCF") == 1
        assert codes.count("WETLAB_IMPLAUSIBLE_TEMPERATURE") == 1
        assert res["instrument_bounds"]["well_volumes_ul"]["plate96/0"] == pytest.approx(400.0)

    # Determinism check across repeated runs
    assert json.dumps(res_dict, sort_keys=True) == json.dumps(
        api.lint_wetlab_protocol(ap_protocol), sort_keys=True
    )


def test_labop_jsonld_parsing_and_linting() -> None:
    labop_doc: dict[str, Any] = {
        "@context": {
            "labop": "https://bioprotocols.org/labop#",
            "sbol": "http://sbols.org/v3#",
            "om": "http://www.ontology-of-units-of-measure.org/resource/om-2/",
        },
        "@graph": [
            {
                "@id": "urn:protocol:elisa_1",
                "@type": "labop:Protocol",
                "name": "LabOP ELISA Workflow",
                "description": (
                    "Assay run in biological triplicates (n = 6) with negative controls, "
                    "randomized plate layout, blinded scoring, and IRB approval."
                ),
            },
            {
                "@id": "urn:container:assay_384",
                "@type": "labop:ContainerSpec",
                "name": "assay_384",
                "container_type": "384-flat",
            },
            {
                "@id": "urn:act:transfer1",
                "@type": "labop:CallBehaviorAction",
                "behavior": "https://bioprotocols.org/labop/primitives/Transfer",
                "inputs": [
                    {
                        "name": "amount",
                        "value": {
                            "@type": "om:Measure",
                            "om:hasNumericalValue": 140,
                            "om:hasUnit": "om:microlitre",
                        },
                    },
                    {"name": "destination", "value": "assay_384/A1"},
                ],
            },
            {
                "@id": "urn:act:incubate1",
                "@type": "labop:Activity",
                "primitive": "Incubate",
                "parameters": [{"name": "duration", "value": "30 min"}],
            },
            {
                "@id": "urn:act:spin1",
                "@type": "labop:Primitive",
                "name": "Centrifuge",
                "parameters": [{"name": "speed", "value": "8000 rpm"}],
            },
        ],
    }

    res = api.lint_wetlab_protocol(labop_doc)
    _assert_static_lint_honesty(res)
    assert res["protocol_format"] == "labop"
    assert res["title"] == "LabOP ELISA Workflow"
    codes = {f["code"] for f in res["findings"]}
    assert "WETLAB_VOLUME_OVERFLOW" in codes
    assert "WETLAB_MISSING_INCUBATION_PARAM" in codes
    assert "WETLAB_RPM_WITHOUT_RCF" in codes
    assert res["reporting_checklist"]["present_count"] >= 5


def test_protocols_io_json_steps_materials_reagents_and_embedded_recipe() -> None:
    pio_doc: dict[str, Any] = {
        "protocol": {
            "title": "Immunoblot and Lysis Protocol",
            "guidelines": "Perform n = 4 biological replicates with vehicle controls.",
            "materials": [
                {
                    "name": "Rabbit anti-TP53 antibody",
                    "vendor": "Abcam",
                    "catalog_number": "ab1101",
                    "rrid": "RRID:AB_297667",
                },
                {
                    "name": "Mouse anti-GAPDH monoclonal antibody",
                    "vendor": "Cell Signaling",
                    "catalog_number": "2118",
                },
                {
                    "name": "BGC-823 cell line",
                    "kind": "cell_line",
                },
            ],
            "reagents": [
                {
                    "name": "NaCl",
                    "mass": "5.844 g",
                    "molarity": "100 mM",
                    "volume": "1 L",
                }
            ],
            "steps": [
                {
                    "id": 1,
                    "title": "Clarify lysate",
                    "description": "<p>Centrifuge at 14,000 rpm for 10 min at 4 °C in 1.5 mL microcentrifuge tubes.</p>",
                    "components": [
                        {"type": "amount", "value": 1700, "unit": "uL", "container": "micro-1.5"}
                    ],
                },
                {
                    "id": 2,
                    "title": "Blocking",
                    "description": "<p>Membranes were incubated at 37 °C with 5% milk.</p>",
                },
            ],
        }
    }

    res = api.lint_wetlab_protocol(pio_doc)
    _assert_static_lint_honesty(res)
    assert res["protocol_format"] == "protocols_io"
    codes = {f["code"] for f in res["findings"]}
    assert "WETLAB_RPM_WITHOUT_RCF" in codes
    assert "WETLAB_VOLUME_OVERFLOW" in codes
    assert "WETLAB_MISSING_INCUBATION_PARAM" in codes
    assert "WETLAB_MISSING_RRID" in codes
    assert "WETLAB_ICLAC_MISIDENTIFIED_CELL_LINE" in codes
    assert res["summary"]["molarity_checks_passed"] == 1
    assert res["summary"]["molarity_checks_failed"] == 0
    assert any(r["rrid"] == "RRID:AB_297667" for r in res["reagents_and_rrids"]["rrids"])


def test_prose_and_parsed_doc_regex_extraction_and_false_positive_guards() -> None:
    prose = (
        "BGC-823 cells were cultured in DMEM containing 10 mM HEPES and 150 mM NaCl. "
        "Cells were harvested into 1.5 mL microcentrifuge tubes with 1.0 mL of lysis buffer "
        "and centrifuged at 12,000 rpm for 10 min. "
        "In a parallel tube, lysates were spun at 10,000 rpm (9,400 ×g) for 5 min. "
        "Next, 450 µL of lysate was transferred per well into a 96-well plate. "
        "Samples were incubated at 37 °C. "
        "Control wells were incubated at 37 °C for 30 min with 1:1000 dilution of "
        "anti-ACTB antibody (RRID:AB_476744) and 5 mg BSA. "
        "Extreme thermal test was heated to -240 °C for 2 h."
    )

    res = api.lint_wetlab_protocol(prose)
    _assert_static_lint_honesty(res)
    assert res["protocol_format"] == "prose"

    codes = [f["code"] for f in res["findings"]]
    # Exactly 1 RPM without RCF (the 10,000 rpm with 9,400 xg is clean!)
    assert codes.count("WETLAB_RPM_WITHOUT_RCF") == 1
    # Exactly 1 volume overflow (450 uL in 96-well; 1.0 mL in 1.5 mL tube is NOT an overflow!)
    assert codes.count("WETLAB_VOLUME_OVERFLOW") == 1
    # Exactly 1 missing incubation param ("incubated at 37 °C" lacks duration; second has 30 min!)
    assert codes.count("WETLAB_MISSING_INCUBATION_PARAM") == 1
    # Implausible cryo temperature -240 C (< -200 C)
    assert codes.count("WETLAB_IMPLAUSIBLE_TEMPERATURE") == 1
    # BGC-823 caught by ICLAC register & missing CVCL RRID
    assert "WETLAB_ICLAC_MISIDENTIFIED_CELL_LINE" in codes
    assert any(
        m["mention"] == "BGC-823" and m["kind"] == "cell_line"
        for m in res["reagents_and_rrids"]["missing_rrid_mentions"]
    )
    # anti-ACTB has RRID:AB_476744 nearby, so it must NOT be flagged as missing RRID
    assert not any(
        "anti-actb" in m["mention"].lower()
        for m in res["reagents_and_rrids"]["missing_rrid_mentions"]
    )

    q = res["instrument_bounds"]["parsed_quantities"]
    assert any("10 mM" in c for c in q["concentrations"])
    assert any("450" in v for v in q["volumes"])
    assert any("5 mg" in m for m in q["masses"])
    assert any("1:1000" in d for d in q["dilutions"])

    # Also verify ParsedDoc dict ingestion works identically
    doc = ParsedDoc(
        trace_id="bndl_wetlab_prose",
        source_path="methods.pdf",
        text_blocks=[TextBlock(page=2, bbox=(0.0, 0.0, 500.0, 700.0), text=prose)],
        images=[],
        metadata={"title": "Methods Section"},
    )
    res_doc = api.lint_wetlab_protocol(doc.to_dict())
    _assert_static_lint_honesty(res_doc)
    assert res_doc["protocol_format"] == "prose"
    assert res_doc["title"] == "Methods Section"
    assert res_doc["summary"]["iclac_alerts_count"] >= 1


def test_pint_dilution_conservation_pass_and_fail() -> None:
    res = api.lint_wetlab_protocol(
        "Standard dilution buffer protocol.",
        dilutions=[
            # Exact: 10 mM * 100 uL = 1000 nmol == 100 uM * 10 mL = 1000 nmol
            {"id": "d_molar_ok", "c1": "10 mM", "v1": "100 uL", "c2": "100 uM", "v2": "10 mL"},
            # Within 2% tolerance: 10 mM * 100 uL vs 1.01 mM * 1 mL (rel_err ~ 0.0099)
            {"id": "d_tol_ok", "c1": "10 mM", "v1": "100 uL", "c2": "1.01 mM", "v2": "1 mL"},
            # Mass concentration dilution: 10 mg/mL * 50 uL = 500 ug == 0.5 mg/mL * 1 mL
            {"id": "d_mass_ok", "c1": "10 mg/mL", "v1": "50 uL", "c2": "0.5 mg/mL", "v2": "1 mL"},
            # Fold concentration: 10X * 100 mL == 1X * 1 L
            {"id": "d_fold_ok", "c1": "10X", "v1": "100 mL", "c2": "1X", "v2": "1 L"},
            # Conservation failure: 10 mM * 100 uL = 1 umol != 2 mM * 1 mL = 2 umol
            {"id": "d_bad", "c1": "10 mM", "v1": "100 uL", "c2": "2 mM", "v2": "1 mL"},
            # Dimensional mismatch: molar vs mass/volume
            {"id": "d_unit_err", "c1": "10 mM", "v1": "100 uL", "c2": "1 mg/mL", "v2": "1 mL"},
        ],
    )
    _assert_static_lint_honesty(res)
    assert res["stoichiometry"]["backend"] == "pint"
    assert res["summary"]["dilution_checks_passed"] == 4
    assert res["summary"]["dilution_checks_failed"] == 2

    by_id = {d["id"]: d for d in res["stoichiometry"]["dilutions"]}
    assert by_id["d_molar_ok"]["status"] == "passed"
    assert by_id["d_tol_ok"]["status"] == "passed"
    assert by_id["d_mass_ok"]["status"] == "passed"
    assert by_id["d_fold_ok"]["status"] == "passed"
    assert by_id["d_bad"]["status"] == "failed"
    assert by_id["d_bad"]["rel_error"] == pytest.approx(0.5, rel=1e-3)
    assert by_id["d_unit_err"]["status"] == "unit_error"

    finding_codes = {f["code"] for f in res["findings"]}
    assert "WETLAB_DILUTION_CONSERVATION_ERROR" in finding_codes
    assert "WETLAB_STOICHIOMETRY_UNIT_MISMATCH" in finding_codes


def test_pint_molarity_mass_recipes_pass_fail_and_unknown_reagent_escalation() -> None:
    # Verify required common reagents are present in offline MW table
    for required in (
        "tris",
        "nacl",
        "kcl",
        "sds",
        "edta",
        "hepes",
        "dtt",
        "dmso",
        "glucose",
        "glycerol",
        "sucrose",
        "mgcl2",
        "cacl2",
        "urea",
        "bsa",
    ):
        assert required in COMMON_REAGENT_MW_G_PER_MOL

    res = api.lint_wetlab_protocol(
        "Buffer preparation methods.",
        molarity_recipes=[
            # Pass: 100 mM NaCl in 1 L -> 0.1 * 1 * 58.44 = 5.844 g
            {
                "id": "nacl_ok",
                "reagent": "NaCl",
                "mass": "5.844 g",
                "molarity": "100 mM",
                "volume": "1 L",
            },
            # Pass: 50 mM Tris in 500 mL -> 0.05 * 0.5 * 121.14 = 3.0285 g
            {
                "id": "tris_ok",
                "reagent": "Tris",
                "mass": "3028.5 mg",
                "molarity": "50 mM",
                "volume": "500 mL",
            },
            # Pass: Explicit custom MW (200 g/mol): 10 mM in 250 mL -> 0.5 g
            {
                "id": "custom_ok",
                "reagent": "NovelLigandX",
                "mw_g_per_mol": 200.0,
                "mass": "500 mg",
                "molarity": "10 mM",
                "volume": "250 mL",
            },
            # Fail: 10x error on HEPES (MW=238.30): 100 mM in 100 mL needs 2.383 g, not 23.83 g
            {
                "id": "hepes_bad",
                "reagent": "HEPES",
                "mass": "23.83 g",
                "molarity": "100 mM",
                "volume": "100 mL",
            },
            # Fail-closed unknown reagent without explicit MW -> escalation (never guessed!)
            {
                "id": "mystery_reagent",
                "reagent": "ProprietaryCompoundZ99",
                "mass": "10 mg",
                "molarity": "1 mM",
                "volume": "50 mL",
            },
        ],
    )
    _assert_static_lint_honesty(res)
    assert res["summary"]["molarity_checks_passed"] == 3
    assert res["summary"]["molarity_checks_failed"] == 1

    by_id = {m["id"]: m for m in res["stoichiometry"]["molarity_recipes"]}
    assert by_id["nacl_ok"]["status"] == "passed"
    assert by_id["tris_ok"]["status"] == "passed"
    assert by_id["custom_ok"]["status"] == "passed"
    assert by_id["hepes_bad"]["status"] == "failed"
    assert by_id["hepes_bad"]["expected_mass_g"] == pytest.approx(2.383, rel=1e-3)
    assert by_id["mystery_reagent"]["status"] == "unknown_reagent_mw"

    finding_codes = {f["code"] for f in res["findings"]}
    assert "WETLAB_MOLARITY_MASS_ERROR" in finding_codes
    assert "WETLAB_UNKNOWN_REAGENT_MW" in finding_codes
    assert len(res["escalations"]) == 1
    assert res["escalations"][0]["code"] == "UNDERSPECIFIED_PARAM"


def test_rrid_classification_iclac_detection_and_optional_enrichment_contract() -> None:
    # Validate all 7 required RRID prefixes + invalid cases
    valid_cases = [
        ("RRID:AB_2215690", "AB_", "antibody"),
        ("RRID:CVCL_0030", "CVCL_", "cell_line"),
        ("RRID:Addgene_52961", "Addgene_", "plasmid"),
        ("RRID:IMSR_JAX:000664", "IMSR_", "organism"),
        ("RRID:SCR_002798", "SCR_", "tool_or_software"),
        ("RRID:BDSC_3605", "BDSC_", "organism_drosophila"),
        ("RRID:ZFIN_ZDB-GENO-960809-7", "ZFIN_", "organism_zebrafish"),
    ]
    for tok, exp_prefix, exp_kind in valid_cases:
        info = classify_rrid(tok)
        assert info["valid"] is True
        assert info["prefix"] == exp_prefix
        assert info["resource_kind"] == exp_kind

    assert classify_rrid("RRID:AB_notdigits")["valid"] is False
    assert classify_rrid("RRID:UNKNOWN_999")["valid"] is False

    prose = (
        "SMMC-7721 cells were cultured in RPMI-1640 with 10% FBS. "
        "Reagents included RRID:AB_2215690, RRID:CVCL_0030, RRID:Addgene_52961, "
        "RRID:IMSR_JAX:000664, RRID:SCR_002798, RRID:BDSC_3605, RRID:ZFIN_ZDB-GENO-960809-7, "
        "and malformed RRID:AB_badid."
    )
    res = api.lint_wetlab_protocol(prose)
    _assert_static_lint_honesty(res)
    assert res["summary"]["rrid_count"] == 8
    assert res["summary"]["invalid_rrid_count"] == 1
    assert res["summary"]["iclac_alerts_count"] >= 1
    assert any(
        a["cell_line"] == "SMMC-7721" for a in res["reagents_and_rrids"]["iclac_cell_line_alerts"]
    )
    assert any(f["code"] == "WETLAB_INVALID_RRID_FORMAT" for f in res["findings"])
    assert any(f["code"] == "WETLAB_ICLAC_MISIDENTIFIED_CELL_LINE" for f in res["findings"])
    # Offline-safe by default: zero enrichment lookups performed
    assert res["enrichment"] == {"allow_network": False, "lookups": []}

    # Test lookup_reagent_metadata offline safety (mock client MUST NOT be invoked when allow_network=False)
    calls: list[str] = []

    class _MockResponse:
        def __init__(self, payload: dict[str, Any], status_code: int = 200) -> None:
            self._payload = payload
            self.status_code = status_code

        def json(self) -> dict[str, Any]:
            return self._payload

    class _MockClient:
        def get(self, url: str, timeout: float = 10.0) -> _MockResponse:
            calls.append(url)
            if "scicrunch.org" in url:
                return _MockResponse({"hits": {"total": 1, "hits": [{"_id": "AB_2215690"}]}})
            if "api.cellosaurus.org" in url:
                return _MockResponse(
                    {"Cellosaurus": {"cell-line-list": [{"accession": "CVCL_0030"}]}}
                )
            if "pubchem.ncbi.nlm.nih.gov" in url:
                return _MockResponse(
                    {
                        "PropertyTable": {
                            "Properties": [
                                {"MolecularFormula": "C8H10N4O2", "MolecularWeight": "194.19"}
                            ]
                        }
                    }
                )
            return _MockResponse({}, status_code=404)

    mock_client = _MockClient()

    off_res = lookup_reagent_metadata(
        "RRID:AB_2215690", allow_network=False, http_client=mock_client
    )
    assert off_res["status"] == "offline_skipped"
    assert off_res["network_used"] is False
    assert calls == []

    off_nacl = lookup_reagent_metadata("NaCl", allow_network=False, http_client=mock_client)
    assert off_nacl["status"] == "offline_resolved"
    assert off_nacl["offline_metadata"]["mw_g_per_mol"] == pytest.approx(58.44)
    assert calls == []

    # Now with allow_network=True and injectable mock client
    rrid_net = lookup_reagent_metadata(
        "RRID:AB_2215690", allow_network=True, http_client=mock_client
    )
    cvcl_net = lookup_reagent_metadata(
        "RRID:CVCL_0030", allow_network=True, http_client=mock_client
    )
    pubchem_net = lookup_reagent_metadata("Caffeine", allow_network=True, http_client=mock_client)

    assert rrid_net["status"] == "resolved"
    assert rrid_net["provider"] == "scicrunch_rrid"
    assert cvcl_net["status"] == "resolved"
    assert cvcl_net["provider"] == "cellosaurus"
    assert pubchem_net["status"] == "resolved"
    assert pubchem_net["provider"] == "pubchem_pug_rest"
    assert pubchem_net["extracted"]["mw_g_per_mol"] == pytest.approx(194.19)
    assert len(calls) == 3

    # End-to-end enrichment wiring inside lint_wetlab_protocol with mock client
    enriched = lint_wetlab_protocol(
        "Validated antibody RRID:AB_2215690 and cell line RRID:CVCL_0030.",
        allow_network=True,
        http_client=mock_client,
    )
    assert enriched["enrichment"]["allow_network"] is True
    assert len(enriched["enrichment"]["lookups"]) == 2


def test_arrive_mdar_consort_reporting_checklist_scoring() -> None:
    complete_methods = (
        "Animal experiments were approved by the Institutional Animal Care and Use Committee (IACUC). "
        "Sample size was determined by power calculation (n = 12 mice per group) across three "
        "biological replicates. Animals were randomly assigned to treatment or vehicle control "
        "groups, and outcome assessment was double-blinded. Primary antibodies were verified with "
        "RRID:AB_2215690 (Cat# ab1101) and HeLa cells (RRID:CVCL_0030) were incubated at 37 °C for 24 h "
        "and centrifuged at 300 ×g for 5 min."
    )
    full_res = api.lint_wetlab_protocol(complete_methods)
    _assert_static_lint_honesty(full_res)
    assert full_res["status"] == "static_lint_clean"
    assert full_res["reporting_checklist"]["checklist_score"] == pytest.approx(1.0)
    assert full_res["reporting_checklist"]["missing_items"] == []
    assert full_res["reporting_checklist"]["present_count"] == 7

    sparse_methods = "Samples were incubated at 37 °C for 10 min and measured by absorbance."
    sparse_res = api.lint_wetlab_protocol(sparse_methods)
    _assert_static_lint_honesty(sparse_res)
    assert sparse_res["reporting_checklist"]["checklist_score"] == pytest.approx(0.0)
    assert set(sparse_res["reporting_checklist"]["missing_items"]) == {
        "sample_size",
        "replicates",
        "controls",
        "randomization",
        "blinding",
        "ethics_approval",
        "reagent_catalog_or_rrid",
    }
