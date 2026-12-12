/**
 * TableEvidenceViewer — paginated Source Data / PDF table viewer.
 *
 * Data comes from `api.getTableSlice(docHash, tableId, { offset, limit })`
 * (50 rows per page). When the active finding carries `table_relation`
 * evidence, the matching table is auto-selected and the implicated
 * `left_column` / `right_column` are highlighted with distinct accents,
 * alongside a forensic summary banner (check, offset, ratio,
 * match_fraction, p_value, q_bh, pubpeer_pattern).
 */
import { useEffect, useMemo, useRef, useState } from "react";
import type { CSSProperties } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Link2,
  Loader2,
  RotateCcw,
  Table2,
} from "lucide-react";
import type { ManuSiftApiClient } from "../lib/api";
import type {
  CalibratedFinding,
  DocumentOverview,
  TableRelationEvidence,
  TableSliceResponse,
  TableSummary,
} from "../lib/types";

export interface TableEvidenceViewerProps {
  api: ManuSiftApiClient;
  docHash: string | null;
  overview: DocumentOverview | null;
  activeFinding?: CalibratedFinding | null;
}

const PAGE_SIZE = 50;

const rootStyle: CSSProperties = {
  display: "flex",
  flexDirection: "column",
  minHeight: 0,
  height: "100%",
  overflow: "hidden",
};

const toolbarStyle: CSSProperties = {
  display: "flex",
  alignItems: "center",
  gap: 8,
  flexWrap: "wrap",
  padding: "8px 12px",
  borderBottom: "1px solid var(--ms-border)",
  background: "var(--ms-bg-raised)",
  flex: "none",
};

const scrollStyle: CSSProperties = {
  flex: 1,
  minHeight: 0,
  overflow: "auto",
  padding: 14,
  display: "flex",
  flexDirection: "column",
  gap: 12,
};

const centerStyle: CSSProperties = {
  display: "flex",
  flexDirection: "column",
  alignItems: "center",
  justifyContent: "center",
  gap: 10,
  height: "100%",
  textAlign: "center",
  padding: 24,
};

const footerStyle: CSSProperties = {
  display: "flex",
  alignItems: "center",
  gap: 10,
  padding: "6px 12px",
  borderTop: "1px solid var(--ms-border)",
  background: "var(--ms-bg-raised)",
  flex: "none",
  fontSize: 12,
  flexWrap: "wrap",
};

const sectionLabelStyle: CSSProperties = {
  fontSize: 11,
  fontWeight: 650,
  letterSpacing: "0.06em",
  textTransform: "uppercase",
  color: "var(--ms-muted)",
};

function formatNumber(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  return value.toLocaleString(undefined, { maximumFractionDigits: 4 });
}

function formatPValue(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  if (value !== 0 && Math.abs(value) < 0.001) {
    return value.toExponential(2);
  }
  return value.toLocaleString(undefined, { maximumFractionDigits: 4 });
}

/** Lowercase, trimmed, whitespace-collapsed form for name comparisons. */
function normalizeName(value: string | null | undefined): string {
  return (value ?? "").trim().toLowerCase().replace(/\s+/g, " ");
}

/**
 * Does a `left_table` / `right_table` evidence reference match a table by
 * its id, title, or source file?
 */
function tableMatchesName(evidenceRef: string | null | undefined, table: TableSummary): boolean {
  const ref = normalizeName(evidenceRef);
  if (!ref) {
    return false;
  }
  const candidates = [table.table_id, table.title, table.source_file];
  return candidates.some((candidate) => {
    const name = normalizeName(candidate);
    if (!name) {
      return false;
    }
    return name === ref || (ref.length >= 3 && name.includes(ref)) || (name.length >= 3 && ref.includes(name));
  });
}

function tableHasHeader(table: TableSummary, columnName: string | null | undefined): boolean {
  const target = normalizeName(columnName);
  if (!target || !table.headers || table.headers.length === 0) {
    return false;
  }
  return table.headers.some((h) => normalizeName(h) === target);
}

/**
 * Extract single-column header name from backend location strings such as:
 * `"Fig.1 in Fig1a, column 4 ('Treat_B')"` when `left_column` / `right_column` are null.
 */
function parseColumnFromLocation(location: string | null | undefined): string | null {
  if (!location) {
    return null;
  }
  const quoted = /\bcolumn\s+\d+\s*\(\s*['"]([^'"]+)['"]\s*\)/i.exec(location);
  if (quoted && quoted[1].trim()) {
    return quoted[1].trim();
  }
  return null;
}

/**
 * Heuristic score bonus matching table ref / location hints (e.g. `"Table.1 in page_2"`
 * -> PDF table `pdf1-t0`, vs `"Fig.1 in Fig1a"` -> companion Excel table) when
 * `DocumentOverview.tables` carries opaque hash `table_id`s.
 */
function tableRefKindScore(refOrLocation: string | null | undefined, table: TableSummary): number {
  const text = normalizeName(refOrLocation);
  if (!text) {
    return 0;
  }
  const isPdfTable = table.table_id.toLowerCase().startsWith("pdf");
  const hintsPdf = /\bpage_\d+\b|\btable\.\d+\b|\bpdf\b/.test(text);
  const hintsCompanion = /\bfig\.\d+\b|\bfig\d+[a-z]?\b|\bsheet\b|\bxlsx\b|\bcsv\b/.test(text);
  if (hintsPdf && !hintsCompanion) {
    return isPdfTable ? 2 : -1;
  }
  if (hintsCompanion && !hintsPdf) {
    return !isPdfTable ? 2 : -1;
  }
  return 0;
}

function findBestTable(
  tables: TableSummary[],
  opts: {
    tableRef?: string | null;
    locationHint?: string | null;
    requiredCols?: Array<string | null | undefined>;
    excludeTableId?: string | null;
  },
): TableSummary | null {
  if (tables.length === 0) {
    return null;
  }
  const cols = (opts.requiredCols ?? []).filter(
    (c): c is string => Boolean(c && c.trim().length > 0),
  );
  let best: TableSummary | null = null;
  let bestScore = 0;

  for (const table of tables) {
    let score = 0;
    if (opts.tableRef && tableMatchesName(opts.tableRef, table)) {
      score += 100;
    }
    let matchedCols = 0;
    for (const col of cols) {
      if (tableHasHeader(table, col)) {
        matchedCols += 1;
      }
    }
    if (cols.length > 0) {
      if (matchedCols === cols.length) {
        score += 40 + matchedCols * 10;
      } else if (matchedCols > 0) {
        score += matchedCols * 10;
      }
    }
    if (score > 0) {
      score += tableRefKindScore(opts.tableRef ?? opts.locationHint, table);
      if (opts.excludeTableId && table.table_id === opts.excludeTableId) {
        score -= 5;
      }
      if (score > bestScore) {
        bestScore = score;
        best = table;
      }
    }
  }
  return best;
}

function formatTableOptionLabel(table: TableSummary): string {
  const baseTitle = table.title || table.table_id;
  const isOpaqueId =
    !table.title ||
    normalizeName(table.title) === normalizeName(table.table_id);
  const preview =
    isOpaqueId && table.headers && table.headers.length > 0
      ? ` [${table.headers.slice(0, 4).join(", ")}${table.headers.length > 4 ? ", …" : ""}]`
      : "";
  return `${baseTitle}${preview} — ${table.row_count} rows × ${table.col_count} cols`;
}

type ColumnSide = "left" | "right" | "both";

const leftColumnStyle: CSSProperties = {
  background: "var(--sev-high-bg)",
  boxShadow: "inset 0 -3px 0 var(--sev-high)",
  fontWeight: 600,
};

const rightColumnStyle: CSSProperties = {
  background: "var(--sev-low-bg)",
  boxShadow: "inset 0 -3px 0 var(--sev-low)",
  fontWeight: 600,
};

export function TableEvidenceViewer({
  api,
  docHash,
  overview,
  activeFinding,
}: TableEvidenceViewerProps): React.JSX.Element {
  const [selectedTableId, setSelectedTableId] = useState<string | null>(null);
  const [pagination, setPagination] = useState<{
    docHash: string | null;
    tableId: string | null;
    offset: number;
  }>({ docHash: null, tableId: null, offset: 0 });
  const [slice, setSlice] = useState<TableSliceResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [retryNonce, setRetryNonce] = useState(0);

  const requestSeqRef = useRef(0);

  const tables = useMemo<TableSummary[]>(() => overview?.tables ?? [], [overview]);

  const relation: TableRelationEvidence | null =
    activeFinding && activeFinding.evidence.kind === "table_relation"
      ? activeFinding.evidence
      : null;

  const fallbackCol = useMemo(
    () =>
      relation && !relation.left_column && !relation.right_column
        ? parseColumnFromLocation(activeFinding?.location)
        : null,
    [relation, activeFinding?.location],
  );
  const effectiveLeftColumn = relation?.left_column ?? fallbackCol;
  const effectiveRightColumn = relation?.right_column ?? null;

  // Resolve implicated left/right tables against DocumentOverview.tables using
  // both table metadata AND column headers (essential when backend table_ids are
  // content hashes or when within-table findings omit left_table / right_table).
  const { matchedLeftTable, matchedRightTable } = useMemo<{
    matchedLeftTable: TableSummary | null;
    matchedRightTable: TableSummary | null;
  }>(() => {
    if (!relation || tables.length === 0) {
      return { matchedLeftTable: null, matchedRightTable: null };
    }
    const leftRef = relation.left_table;
    const rightRef = relation.right_table;
    const isCrossTable =
      Boolean(leftRef) &&
      Boolean(rightRef) &&
      normalizeName(leftRef) !== normalizeName(rightRef);

    if (!isCrossTable) {
      const sameTable = findBestTable(tables, {
        tableRef: leftRef ?? rightRef,
        locationHint: activeFinding?.location,
        requiredCols: [effectiveLeftColumn, effectiveRightColumn],
      });
      return {
        matchedLeftTable: sameTable,
        matchedRightTable: sameTable,
      };
    }

    const leftMatch = findBestTable(tables, {
      tableRef: leftRef,
      requiredCols: [effectiveLeftColumn],
    });
    const rightMatch = findBestTable(tables, {
      tableRef: rightRef,
      requiredCols: [effectiveRightColumn],
      excludeTableId: leftMatch?.table_id ?? null,
    });
    return {
      matchedLeftTable: leftMatch,
      matchedRightTable: rightMatch,
    };
  }, [
    relation,
    tables,
    activeFinding?.location,
    effectiveLeftColumn,
    effectiveRightColumn,
  ]);

  // Auto-select the table implicated by a table-relation finding
  // (left side preferred, right side as fallback) whenever the active
  // finding changes. Manual selection afterwards is left alone.
  const activeFindingId = activeFinding?.finding_id ?? null;
  useEffect(() => {
    const match = matchedLeftTable ?? matchedRightTable;
    if (match) {
      setSelectedTableId(match.table_id);
    }
  }, [activeFindingId, matchedLeftTable, matchedRightTable]);

  // Keep the selection valid for the current document: default to the
  // first table, drop selections that no longer exist.
  useEffect(() => {
    if (tables.length === 0) {
      setSelectedTableId(null);
      return;
    }
    if (!selectedTableId || !tables.some((table) => table.table_id === selectedTableId)) {
      const preferred = matchedLeftTable ?? matchedRightTable ?? tables[0];
      setSelectedTableId(preferred.table_id);
    }
  }, [tables, selectedTableId, matchedLeftTable, matchedRightTable]);

  // Effective offset resets synchronously to 0 on any document or table switch,
  // avoiding a wasted slice request at the previous table's offset.
  const offset =
    pagination.docHash === docHash && pagination.tableId === selectedTableId
      ? pagination.offset
      : 0;

  const setOffsetForCurrentTable = (updater: (current: number) => number): void => {
    setPagination((prev) => {
      const base =
        prev.docHash === docHash && prev.tableId === selectedTableId
          ? prev.offset
          : 0;
      return {
        docHash,
        tableId: selectedTableId,
        offset: Math.max(0, updater(base)),
      };
    });
  };

  useEffect(() => {
    if (!docHash || !selectedTableId) {
      setSlice(null);
      setLoading(false);
      setError(null);
      return;
    }

    const seq = ++requestSeqRef.current;
    let cancelled = false;

    setLoading(true);
    setError(null);

    api
      .getTableSlice(docHash, selectedTableId, { offset, limit: PAGE_SIZE })
      .then((resp) => {
        if (cancelled || requestSeqRef.current !== seq) {
          return;
        }
        setSlice(resp);
      })
      .catch((cause: unknown) => {
        if (cancelled || requestSeqRef.current !== seq) {
          return;
        }
        setSlice(null);
        setError(
          cause instanceof Error ? cause.message : "Failed to load this table slice.",
        );
      })
      .finally(() => {
        if (!cancelled && requestSeqRef.current === seq) {
          setLoading(false);
        }
      });

    return () => {
      cancelled = true;
    };
  }, [api, docHash, selectedTableId, offset, retryNonce]);

  const selectedTable = tables.find((table) => table.table_id === selectedTableId) ?? null;
  const headers = slice?.headers ?? selectedTable?.headers ?? [];
  const rows = slice?.rows ?? [];
  const totalRows = slice?.total_rows ?? selectedTable?.row_count ?? 0;

  const rangeLabel =
    totalRows === 0
      ? "rows 0–0 of 0"
      : `rows ${offset + 1}–${Math.min(offset + Math.max(rows.length, 0), totalRows)} of ${totalRows}`;

  const canGoPrev = offset > 0 && !loading;
  const canGoNext = !loading && offset + PAGE_SIZE < totalRows;

  /**
   * Which side(s) of the relation apply to the currently selected table?
   * Uses the resolved left/right tables (matched by metadata + headers),
   * falling back to header-name matching only if neither side resolved.
   */
  const columnSideFor = (header: string): ColumnSide | null => {
    if (!relation || !selectedTable) {
      return null;
    }
    const isLeftTable =
      matchedLeftTable !== null
        ? matchedLeftTable.table_id === selectedTable.table_id
        : tableMatchesName(relation.left_table, selectedTable);
    const isRightTable =
      matchedRightTable !== null
        ? matchedRightTable.table_id === selectedTable.table_id
        : tableMatchesName(relation.right_table, selectedTable);
    const unresolvedBoth = !matchedLeftTable && !matchedRightTable && !isLeftTable && !isRightTable;
    const applyLeft = isLeftTable || unresolvedBoth;
    const applyRight = isRightTable || unresolvedBoth;
    const name = normalizeName(header);
    const matchesLeft =
      applyLeft && !!effectiveLeftColumn && name === normalizeName(effectiveLeftColumn);
    const matchesRight =
      applyRight && !!effectiveRightColumn && name === normalizeName(effectiveRightColumn);
    if (matchesLeft && matchesRight) {
      return "both";
    }
    if (matchesLeft) {
      return "left";
    }
    if (matchesRight) {
      return "right";
    }
    return null;
  };

  const cellStyleFor = (header: string): CSSProperties | undefined => {
    const side = columnSideFor(header);
    if (side === "left") {
      return leftColumnStyle;
    }
    if (side === "right") {
      return rightColumnStyle;
    }
    if (side === "both") {
      return {
        background: "var(--sev-high-bg)",
        boxShadow: "inset 0 -3px 0 var(--sev-high), inset 0 3px 0 var(--sev-low)",
        fontWeight: 600,
      };
    }
    return undefined;
  };

  const headerStyleFor = (header: string): CSSProperties | undefined =>
    cellStyleFor(header);

  /* ---------------------------------------------------------------- */
  /* Empty states                                                      */
  /* ---------------------------------------------------------------- */

  if (!docHash || !overview) {
    return (
      <div style={rootStyle} data-testid="table-evidence-viewer">
        <div className="ms-pane-header">
          <span>Source Data Tables</span>
        </div>
        <div style={centerStyle}>
          <Table2 size={30} aria-hidden style={{ color: "var(--ms-faint)" }} />
          <p style={{ margin: 0, fontWeight: 600 }}>No document loaded</p>
          <p className="ms-muted" style={{ margin: 0, maxWidth: 380, fontSize: 13 }}>
            Select a PDF and run screening first — extracted source-data
            tables will appear here, page by page.
          </p>
        </div>
      </div>
    );
  }

  if (tables.length === 0) {
    return (
      <div style={rootStyle} data-testid="table-evidence-viewer">
        <div className="ms-pane-header">
          <span>Source Data Tables</span>
        </div>
        <div style={centerStyle}>
          <Table2 size={30} aria-hidden style={{ color: "var(--ms-faint)" }} />
          <p style={{ margin: 0, fontWeight: 600 }}>No tables found</p>
          <p className="ms-muted" style={{ margin: 0, maxWidth: 380, fontSize: 13 }}>
            This paper has no extracted tables
            {overview.source_filename ? ` (${overview.source_filename})` : ""}.
            Table-relation checks have nothing to inspect in the PDF or its
            companion source-data files.
          </p>
        </div>
      </div>
    );
  }

  /* ---------------------------------------------------------------- */
  /* Main view                                                         */
  /* ---------------------------------------------------------------- */

  const relationLine = relation
    ? [
        relation.left_table || relation.left_column
          ? `${relation.left_table ?? "?"}${relation.left_column ? `.${relation.left_column}` : ""}`
          : null,
        relation.right_table || relation.right_column
          ? `${relation.right_table ?? "?"}${relation.right_column ? `.${relation.right_column}` : ""}`
          : null,
      ]
        .filter(Boolean)
        .join("  →  ")
    : "";

  const bannerStats: Array<{ label: string; value: string }> = relation
    ? [
        { label: "check", value: relation.check || "—" },
        { label: "offset", value: formatNumber(relation.offset) },
        { label: "ratio", value: formatNumber(relation.ratio) },
        { label: "match_fraction", value: formatNumber(relation.match_fraction) },
        { label: "p_value", value: formatPValue(relation.p_value) },
        { label: "q_bh", value: formatPValue(relation.q_bh) },
        { label: "pubpeer_pattern", value: relation.pubpeer_pattern || "—" },
      ]
    : [];

  return (
    <div style={rootStyle} data-testid="table-evidence-viewer">
      <div className="ms-pane-header">
        <span>Source Data Tables</span>
        <span className="ms-faint ms-mono" style={{ fontSize: 11.5, fontWeight: 400 }}>
          {overview.table_count} table{overview.table_count === 1 ? "" : "s"} ·{" "}
          {overview.source_filename}
        </span>
      </div>

      {/* Table selector */}
      <div style={toolbarStyle}>
        <label style={sectionLabelStyle} htmlFor="ms-table-evidence-select">
          Table
        </label>
        <select
          id="ms-table-evidence-select"
          className="ms-input"
          style={{ width: "auto", flex: "1 1 220px", padding: "5px 8px", fontSize: 12.5 }}
          value={selectedTableId ?? ""}
          disabled={loading && !slice}
          onChange={(event) => setSelectedTableId(event.target.value || null)}
        >
          {tables.map((table) => (
            <option key={table.table_id} value={table.table_id}>
              {formatTableOptionLabel(table)}
            </option>
          ))}
        </select>
        {selectedTable ? (
          <span className="ms-mono ms-faint" style={{ fontSize: 11.5 }}>
            {selectedTable.source_file}
          </span>
        ) : null}
        {relation ? (
          <span style={{ display: "inline-flex", gap: 6, marginLeft: "auto", flexWrap: "wrap" }}>
            {matchedLeftTable ? (
              <button
                type="button"
                className="ms-badge ms-badge--high"
                style={{
                  cursor: "pointer",
                  font: "inherit",
                  outline:
                    selectedTableId === matchedLeftTable.table_id
                      ? "2px solid var(--sev-high)"
                      : "none",
                }}
                onClick={() => setSelectedTableId(matchedLeftTable.table_id)}
                title={`Jump to left table (${relation.left_table ?? matchedLeftTable.title})`}
              >
                <Link2 size={11} aria-hidden />
                left{effectiveLeftColumn ? `: ${effectiveLeftColumn}` : ""}
              </button>
            ) : (
              <span className="ms-badge ms-badge--high" title="Left (implicated) column">
                <Link2 size={11} aria-hidden />
                left{effectiveLeftColumn ? `: ${effectiveLeftColumn}` : ""}
              </span>
            )}
            {effectiveRightColumn || matchedRightTable ? (
              matchedRightTable ? (
                <button
                  type="button"
                  className="ms-badge ms-badge--low"
                  style={{
                    cursor: "pointer",
                    font: "inherit",
                    outline:
                      selectedTableId === matchedRightTable.table_id
                        ? "2px solid var(--sev-low)"
                        : "none",
                  }}
                  onClick={() => setSelectedTableId(matchedRightTable.table_id)}
                  title={`Jump to right table (${relation.right_table ?? matchedRightTable.title})`}
                >
                  <Link2 size={11} aria-hidden />
                  right{effectiveRightColumn ? `: ${effectiveRightColumn}` : ""}
                </button>
              ) : (
                <span className="ms-badge ms-badge--low" title="Right (compared) column">
                  <Link2 size={11} aria-hidden />
                  right{effectiveRightColumn ? `: ${effectiveRightColumn}` : ""}
                </span>
              )
            ) : null}
          </span>
        ) : null}
      </div>

      <div style={scrollStyle}>
        {/* Forensic banner for an active table-relation finding */}
        {relation && activeFinding ? (
          <section
            className="ms-card"
            aria-label="Table relation evidence"
            style={{
              borderColor: "var(--sev-high-border)",
              background: "var(--sev-high-bg)",
              padding: 11,
            }}
          >
            <div style={{ display: "flex", alignItems: "center", gap: 7, flexWrap: "wrap" }}>
              <span className={`ms-badge ms-badge--${activeFinding.severity}`}>
                {activeFinding.severity}
              </span>
              <span style={{ fontWeight: 600, fontSize: 13, color: "var(--sev-high)" }}>
                {activeFinding.title}
              </span>
              <span className="ms-mono ms-faint" style={{ fontSize: 11 }}>
                {activeFinding.detector} · {activeFinding.finding_id}
              </span>
            </div>
            {activeFinding.evidence_summary ? (
              <p className="ms-muted" style={{ margin: "6px 0 0", fontSize: 12.5 }}>
                {activeFinding.evidence_summary}
              </p>
            ) : null}
            {relationLine ? (
              <p
                className="ms-mono"
                style={{ margin: "6px 0 0", fontSize: 12, color: "var(--sev-high)", wordBreak: "break-word" }}
              >
                {relationLine}
              </p>
            ) : null}
            <dl
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(auto-fit, minmax(118px, 1fr))",
                gap: 8,
                margin: "10px 0 0",
              }}
            >
              {bannerStats.map((stat) => (
                <div key={stat.label}>
                  <dt className="ms-mono ms-faint" style={{ fontSize: 10.5, textTransform: "uppercase", letterSpacing: "0.04em" }}>
                    {stat.label}
                  </dt>
                  <dd
                    className="ms-mono"
                    style={{ margin: "2px 0 0", fontSize: 12.5, fontWeight: 600, wordBreak: "break-word" }}
                    title={stat.value}
                  >
                    {stat.value}
                  </dd>
                </div>
              ))}
              {relation.sample_size !== null && relation.sample_size !== undefined ? (
                <div>
                  <dt className="ms-mono ms-faint" style={{ fontSize: 10.5, textTransform: "uppercase", letterSpacing: "0.04em" }}>
                    sample_size
                  </dt>
                  <dd className="ms-mono" style={{ margin: "2px 0 0", fontSize: 12.5, fontWeight: 600 }}>
                    {formatNumber(relation.sample_size)}
                  </dd>
                </div>
              ) : null}
            </dl>
          </section>
        ) : null}

        {/* Slice title / provenance */}
        {slice ? (
          <div>
            <h3 style={{ margin: 0, fontSize: 14, fontWeight: 650 }}>
              {slice.title || selectedTable?.title || slice.table_id}
            </h3>
            <p className="ms-mono ms-faint" style={{ margin: "3px 0 0", fontSize: 11.5 }}>
              {slice.source_file} · {slice.table_id} · {rangeLabel}
            </p>
          </div>
        ) : null}

        {/* Body: loading / error / table */}
        {error ? (
          <div className="ms-card" style={{ textAlign: "center" }} role="alert">
            <p style={{ margin: "4px 0", fontWeight: 600 }}>
              Couldn’t load {selectedTable?.title || "this table"}
            </p>
            <p className="ms-mono ms-muted" style={{ margin: "0 0 10px", fontSize: 12, wordBreak: "break-word" }}>
              {error}
            </p>
            <button
              type="button"
              className="ms-btn"
              onClick={() => setRetryNonce((n) => n + 1)}
            >
              <RotateCcw size={14} aria-hidden />
              Retry
            </button>
          </div>
        ) : loading && !slice ? (
          <div style={{ ...centerStyle, height: "auto" }} role="status" aria-live="polite">
            <Loader2 size={26} aria-hidden style={{ color: "var(--ms-accent)" }} />
            <p className="ms-muted" style={{ margin: 0, fontSize: 13 }}>
              Loading {selectedTable?.title || "table"}…
            </p>
          </div>
        ) : headers.length === 0 && rows.length === 0 ? (
          <div className="ms-card" style={{ textAlign: "center" }}>
            <p style={{ margin: "4px 0", fontWeight: 600 }}>This table has no rows</p>
            <p className="ms-muted" style={{ margin: 0, fontSize: 13 }}>
              {selectedTable
                ? `${selectedTable.title || selectedTable.table_id} reported 0 rows × ${selectedTable.col_count} columns.`
                : "No table is selected."}
            </p>
          </div>
        ) : (
          <div
            style={{
              overflowX: "auto",
              border: "1px solid var(--ms-border)",
              borderRadius: "var(--ms-radius)",
              background: "var(--ms-surface)",
              opacity: loading ? 0.55 : 1,
            }}
          >
            <table className="ms-table" data-testid="table-evidence-grid">
              <thead>
                <tr>
                  <th className="ms-num" style={{ width: 52 }}>
                    #
                  </th>
                  {headers.map((header, index) => {
                    const side = columnSideFor(header);
                    return (
                      <th
                        key={`${header}-${index}`}
                        style={headerStyleFor(header)}
                        title={
                          side === "left"
                            ? `Implicated left column (${effectiveLeftColumn ?? header})`
                            : side === "right"
                              ? `Compared right column (${effectiveRightColumn ?? header})`
                              : side === "both"
                                ? "Both implicated columns"
                                : undefined
                        }
                      >
                        {header}
                        {side === "left" ? (
                          <span className="ms-badge ms-badge--high" style={{ marginLeft: 6, fontSize: 10 }}>
                            left
                          </span>
                        ) : null}
                        {side === "right" ? (
                          <span className="ms-badge ms-badge--low" style={{ marginLeft: 6, fontSize: 10 }}>
                            right
                          </span>
                        ) : null}
                        {side === "both" ? (
                          <span className="ms-badge ms-badge--high" style={{ marginLeft: 6, fontSize: 10 }}>
                            left + right
                          </span>
                        ) : null}
                      </th>
                    );
                  })}
                </tr>
              </thead>
              <tbody>
                {rows.map((row, rowIndex) => (
                  <tr key={offset + rowIndex}>
                    <td className="ms-num ms-faint">{offset + rowIndex + 1}</td>
                    {Array.from({ length: Math.max(headers.length, row.length) }, (_, colIndex) => {
                      const value = row[colIndex] ?? "";
                      const header = headers[colIndex] ?? "";
                      return (
                        <td key={colIndex} style={header ? cellStyleFor(header) : undefined}>
                          {value === "" ? <span className="ms-faint">—</span> : value}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Pagination footer */}
      <div style={footerStyle}>
        <button
          type="button"
          className="ms-btn ms-btn--ghost"
          style={{ padding: "5px 8px", fontSize: 12.5 }}
          disabled={!canGoPrev}
          onClick={() => setOffsetForCurrentTable((current) => Math.max(0, current - PAGE_SIZE))}
          aria-label="Previous rows"
          title="Previous rows"
        >
          <ChevronLeft size={15} aria-hidden />
          Prev
        </button>
        <span className="ms-mono" aria-live="polite">
          {rangeLabel} · {PAGE_SIZE} per page
        </span>
        <button
          type="button"
          className="ms-btn ms-btn--ghost"
          style={{ padding: "5px 8px", fontSize: 12.5 }}
          disabled={!canGoNext}
          onClick={() => setOffsetForCurrentTable((current) => current + PAGE_SIZE)}
          aria-label="Next rows"
          title="Next rows"
        >
          Next
          <ChevronRight size={15} aria-hidden />
        </button>
        {loading ? (
          <span className="ms-muted" style={{ display: "inline-flex", alignItems: "center", gap: 5, marginLeft: "auto" }}>
            <Loader2 size={13} aria-hidden />
            Loading…
          </span>
        ) : relation ? (
          <span style={{ marginLeft: "auto", display: "inline-flex", gap: 6, flexWrap: "wrap" }}>
            <span className="ms-badge ms-badge--high">left column</span>
            <span className="ms-badge ms-badge--low">right column</span>
          </span>
        ) : null}
      </div>
    </div>
  );
}
