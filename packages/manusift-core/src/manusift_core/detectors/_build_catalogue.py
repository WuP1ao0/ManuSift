"""Generate ``manusift_core/detectors/CATALOGUE.md`` from the live
detector registry.

Usage:
    .venv/Scripts/python.exe packages/manusift-core/src/manusift_core/detectors/_build_catalogue.py

Output:
    packages/manusift-core/src/manusift_core/detectors/CATALOGUE.md
"""
from __future__ import annotations

import re
from pathlib import Path

from manusift_core.detectors import _DETECTOR_SPECS, iter_registered_detectors


def _first_line(doc: str | None) -> str:
    """Collapse the first paragraph of a docstring into a clean single line."""
    if not doc:
        return "(no docstring)"
    s = doc.strip()
    if not s:
        return "(empty docstring)"
    first_para = re.split(r"\r?\n\s*\r?\n", s, maxsplit=1)[0]
    collapsed = " ".join(part.strip() for part in first_para.splitlines() if part.strip())
    return collapsed or "(empty docstring)"


def main() -> int:
    lines: list[str] = []
    lines.append("# Detector Catalogue")
    lines.append("")
    lines.append(
        "Generated from the live `manusift_core.detectors` registry (`_DETECTOR_SPECS`)."
    )
    lines.append("")
    lines.append(
        "Each detector exposes a `Finding` with a "
        "deterministic `detector` id. "
        "Findings roll up to calibrated issues and per-detector report sections."
    )
    lines.append("")
    lines.append("## Index")
    lines.append("")
    spec_by_name = {spec.detector_name: spec for spec in _DETECTOR_SPECS}
    detectors = list(iter_registered_detectors())
    for d in sorted(detectors, key=lambda x: x.name):
        lines.append(f"- [`{d.name}`](#{d.name.replace('_', '-')})")
    lines.append("")
    lines.append("## Detectors")
    lines.append("")
    for d in sorted(detectors, key=lambda x: x.name):
        lines.append(f"### `{d.name}`")
        lines.append("")
        spec = spec_by_name.get(d.name)
        summary = (spec.description if spec and spec.description else _first_line(d.__doc__))
        lines.append(f"> {summary}")
        lines.append("")
        # Pull the category / severity if available
        cat = getattr(d, "category", None)
        if cat:
            lines.append(f"- **category**: `{cat}`")
        sev = getattr(d, "default_severity", None)
        if sev:
            lines.append(f"- **default_severity**: `{sev}`")
        if spec and spec.requires:
            req_str = ", ".join(f"`{r}`" for r in spec.requires)
            lines.append(f"- **requires**: {req_str}")
        lines.append("")
    out_path = Path(__file__).parent / "CATALOGUE.md"
    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"wrote {out_path} ({len(detectors)} detectors)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())