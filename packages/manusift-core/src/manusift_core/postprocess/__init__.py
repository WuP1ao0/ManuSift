"""Post-detector precision layers: calibration, union-find issue aggregation, and evidence extraction."""
from .evidence_coverage import EvidenceCoverage, compute_evidence_coverage
from .finding_aggregation import Issue, aggregate_findings
from .finding_calibration import calibrate_findings, calibration_stats
from .location_enrichment import anchor_tables_to_pdf, enrich_findings_with_locations
from .risk_scoring import (
    CALIBRATED_MEDIUM_WEIGHTS,
    DEFAULT_SUSPECT_RISK_THRESHOLD,
    compute_calibrated_medium_risk,
    compute_calibrated_verdict,
)

__all__ = [
    "CALIBRATED_MEDIUM_WEIGHTS",
    "DEFAULT_SUSPECT_RISK_THRESHOLD",
    "EvidenceCoverage",
    "Issue",
    "aggregate_findings",
    "anchor_tables_to_pdf",
    "calibrate_findings",
    "calibration_stats",
    "compute_calibrated_medium_risk",
    "compute_calibrated_verdict",
    "compute_evidence_coverage",
    "enrich_findings_with_locations",
]
