/**
 * TableEvidenceViewer — paginated Source Data / PDF table viewer.
 *
 * Data comes from `api.getTableSlice(docHash, tableId, { offset, limit })`
 * (50 rows per page). When the active finding carries `table_relation`
 * evidence, the matching table is auto-selected and the implicated
 * `left_column` / `right_column` are highlighted with distinct accents,
 * alongside a compact forensic summary banner (check, offset, ratio,
 * match_fraction, p_value, q_bh, pubpeer_pattern).
 */
import { useEffect, useMemo, useRef, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Link2,
  Loader2,
  RotateCcw,
  Table2,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { cn } from "@/lib/utils";
import type { ManuSiftApiClient } from "../lib/api";
import type {
  CalibratedFinding,
  DocumentOverview,
  Severity,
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

function severityBadgeVariant(
  severity: Severity,
): "sevHigh" | "sevMedium" | "sevLow" | "sevInfo" {
  switch (severity) {
    case "high":
      return "sevHigh";
    case "medium":
      return "sevMedium";
    case "low":
      return "sevLow";
    default:
      return "sevInfo";
  }
}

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
      ? "Rows 0–0 of 0"
      : `Rows ${offset + 1}–${Math.min(offset + Math.max(rows.length, 0), totalRows)} of ${totalRows}`;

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

  const headerHighlightClass = (side: ColumnSide | null): string => {
    if (side === "left") {
      return "bg-sev-high-bg text-sev-high shadow-[inset_0_-2px_0_var(--sev-high)]";
    }
    if (side === "right") {
      return "bg-sev-low-bg text-sev-low shadow-[inset_0_-2px_0_var(--sev-low)]";
    }
    if (side === "both") {
      return "bg-sev-high-bg text-sev-high shadow-[inset_0_-2px_0_var(--sev-high),inset_0_2px_0_var(--sev-low)]";
    }
    return "";
  };

  const cellHighlightClass = (side: ColumnSide | null): string => {
    if (side === "left") {
      return "bg-sev-high-bg/70 font-semibold text-foreground shadow-[inset_0_-1px_0_var(--sev-high-border)]";
    }
    if (side === "right") {
      return "bg-sev-low-bg/80 font-semibold text-foreground shadow-[inset_0_-1px_0_var(--sev-low-border)]";
    }
    if (side === "both") {
      return "bg-sev-high-bg/70 font-semibold text-foreground shadow-[inset_0_-2px_0_var(--sev-high),inset_0_2px_0_var(--sev-low)]";
    }
    return "";
  };

  /* ---------------------------------------------------------------- */
  /* Empty states                                                      */
  /* ---------------------------------------------------------------- */

  if (!docHash || !overview) {
    return (
      <div
        className="flex h-full min-h-0 flex-col overflow-hidden bg-background text-foreground"
        data-testid="table-evidence-viewer"
      >
        <div className="flex flex-none items-center justify-between gap-2 border-b border-border bg-background px-3.5 py-2">
          <span className="text-[13px] font-semibold text-foreground">
            Source Data Tables
          </span>
        </div>
        <div className="flex flex-1 flex-col items-center justify-center gap-2.5 p-6 text-center">
          <Table2 className="size-7 text-muted-foreground/50" aria-hidden />
          <p className="m-0 text-[13px] font-semibold text-foreground">
            No document loaded
          </p>
          <p className="m-0 max-w-[360px] text-xs leading-relaxed text-muted-foreground">
            Select a PDF and run screening first — extracted source-data
            tables will appear here, page by page.
          </p>
        </div>
      </div>
    );
  }

  if (tables.length === 0) {
    return (
      <div
        className="flex h-full min-h-0 flex-col overflow-hidden bg-background text-foreground"
        data-testid="table-evidence-viewer"
      >
        <div className="flex flex-none items-center justify-between gap-2 border-b border-border bg-background px-3.5 py-2">
          <span className="text-[13px] font-semibold text-foreground">
            Source Data Tables
          </span>
        </div>
        <div className="flex flex-1 flex-col items-center justify-center gap-2.5 p-6 text-center">
          <Table2 className="size-7 text-muted-foreground/50" aria-hidden />
          <p className="m-0 text-[13px] font-semibold text-foreground">
            No tables found
          </p>
          <p className="m-0 max-w-[380px] text-xs leading-relaxed text-muted-foreground">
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

  const leftSideDisplay = relation
    ? [relation.left_table, effectiveLeftColumn].filter(Boolean).join(".") || "left"
    : null;
  const rightSideDisplay = relation
    ? [relation.right_table, effectiveRightColumn].filter(Boolean).join(".") || null
    : null;

  const bannerStats: Array<{ label: string; value: string }> = relation
    ? [
        { label: "check", value: relation.check || "—" },
        { label: "offset", value: formatNumber(relation.offset) },
        { label: "ratio", value: formatNumber(relation.ratio) },
        { label: "match_fraction", value: formatNumber(relation.match_fraction) },
        { label: "p_value", value: formatPValue(relation.p_value) },
        { label: "q_bh", value: formatPValue(relation.q_bh) },
        { label: "pubpeer_pattern", value: relation.pubpeer_pattern || "—" },
        ...(relation.sample_size !== null && relation.sample_size !== undefined
          ? [{ label: "sample_size", value: formatNumber(relation.sample_size) }]
          : []),
      ]
    : [];

  return (
    <div
      className="flex h-full min-h-0 flex-col overflow-hidden bg-background text-foreground"
      data-testid="table-evidence-viewer"
    >
      {/* Pane header */}
      <div className="flex flex-none items-center justify-between gap-2 border-b border-border bg-background px-3.5 py-2">
        <span className="text-[13px] font-semibold text-foreground">
          Source Data Tables
        </span>
        <span className="truncate font-mono text-[11px] text-muted-foreground tabular-nums">
          {overview.table_count} table{overview.table_count === 1 ? "" : "s"} ·{" "}
          {overview.source_filename}
        </span>
      </div>

      {/* Table selector toolbar */}
      <div className="flex flex-none flex-wrap items-center gap-2 border-b border-border bg-background px-3 py-1.5">
        <label
          htmlFor="ms-table-evidence-select"
          className="text-[10.5px] font-semibold uppercase tracking-[0.06em] text-muted-foreground"
        >
          Table
        </label>
        <Select
          value={selectedTableId ?? ""}
          onValueChange={(value) => setSelectedTableId(value || null)}
          disabled={loading && !slice}
        >
          <SelectTrigger
            id="ms-table-evidence-select"
            size="xs"
            className="min-w-[200px] max-w-[440px] flex-1 font-mono text-[11.5px] tabular-nums"
          >
            <SelectValue placeholder="Select a table…" />
          </SelectTrigger>
          <SelectContent className="max-w-[560px]">
            {tables.map((table) => (
              <SelectItem
                key={table.table_id}
                value={table.table_id}
                className="font-mono text-[11.5px] tabular-nums"
              >
                {formatTableOptionLabel(table)}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>

        {selectedTable ? (
          <>
            <Separator orientation="vertical" className="hidden h-4 sm:block" />
            <span className="truncate font-mono text-[11px] text-muted-foreground">
              {selectedTable.source_file}
            </span>
          </>
        ) : null}

        {relation ? (
          <div className="ml-auto inline-flex flex-wrap items-center gap-1.5">
            {matchedLeftTable ? (
              <button
                type="button"
                className={cn(
                  "inline-flex cursor-pointer items-center gap-1 rounded-full border border-sev-high-border bg-sev-high-bg px-2 py-0.5 font-mono text-[10.5px] font-semibold text-sev-high transition-colors hover:bg-[#fee4e2]",
                  selectedTableId === matchedLeftTable.table_id &&
                    "ring-1 ring-sev-high ring-offset-1",
                )}
                onClick={() => setSelectedTableId(matchedLeftTable.table_id)}
                title={`Jump to left table (${relation.left_table ?? matchedLeftTable.title})`}
              >
                <Link2 className="size-3 shrink-0" aria-hidden />
                left{effectiveLeftColumn ? `: ${effectiveLeftColumn}` : ""}
              </button>
            ) : (
              <Badge
                variant="sevHigh"
                className="font-mono text-[10.5px] normal-case"
                title="Left (implicated) column"
              >
                <Link2 className="size-3 shrink-0" aria-hidden />
                left{effectiveLeftColumn ? `: ${effectiveLeftColumn}` : ""}
              </Badge>
            )}

            {effectiveRightColumn || matchedRightTable ? (
              matchedRightTable ? (
                <button
                  type="button"
                  className={cn(
                    "inline-flex cursor-pointer items-center gap-1 rounded-full border border-sev-low-border bg-sev-low-bg px-2 py-0.5 font-mono text-[10.5px] font-semibold text-sev-low transition-colors hover:bg-[#dceef8]",
                    selectedTableId === matchedRightTable.table_id &&
                      "ring-1 ring-sev-low ring-offset-1",
                  )}
                  onClick={() => setSelectedTableId(matchedRightTable.table_id)}
                  title={`Jump to right table (${relation.right_table ?? matchedRightTable.title})`}
                >
                  <Link2 className="size-3 shrink-0" aria-hidden />
                  right{effectiveRightColumn ? `: ${effectiveRightColumn}` : ""}
                </button>
              ) : (
                <Badge
                  variant="sevLow"
                  className="font-mono text-[10.5px] normal-case"
                  title="Right (compared) column"
                >
                  <Link2 className="size-3 shrink-0" aria-hidden />
                  right{effectiveRightColumn ? `: ${effectiveRightColumn}` : ""}
                </Badge>
              )
            ) : null}
          </div>
        ) : null}
      </div>

      {/* Forensic banner for an active table-relation finding */}
      {relation && activeFinding ? (
        <section
          aria-label="Table relation evidence"
          className="flex flex-none flex-col gap-2 border-b border-border bg-background px-3.5 py-2.5"
        >
          <div className="flex flex-wrap items-center gap-2">
            <Badge variant={severityBadgeVariant(activeFinding.severity)}>
              {activeFinding.severity}
            </Badge>
            <span className="text-xs font-semibold text-foreground">
              {activeFinding.title}
            </span>
            <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
              {activeFinding.detector} · {activeFinding.finding_id}
            </span>
          </div>

          {activeFinding.evidence_summary ? (
            <p className="m-0 text-xs leading-relaxed text-muted-foreground">
              {activeFinding.evidence_summary}
            </p>
          ) : null}

          {/* Left vs Right column swatches */}
          {leftSideDisplay || rightSideDisplay ? (
            <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
              {leftSideDisplay ? (
                <span className="inline-flex items-center gap-1.5 rounded-[5px] border border-sev-high-border bg-background px-2 py-0.5 font-mono text-foreground">
                  <span
                    className="size-2 shrink-0 rounded-[2px] bg-sev-high"
                    aria-hidden
                  />
                  <span className="text-[10px] font-semibold uppercase tracking-[0.04em] text-sev-high">
                    Left
                  </span>
                  <span className="break-all font-medium">{leftSideDisplay}</span>
                </span>
              ) : null}
              {leftSideDisplay && rightSideDisplay ? (
                <span className="font-mono text-muted-foreground" aria-hidden>
                  →
                </span>
              ) : null}
              {rightSideDisplay ? (
                <span className="inline-flex items-center gap-1.5 rounded-[5px] border border-sev-low-border bg-background px-2 py-0.5 font-mono text-foreground">
                  <span
                    className="size-2 shrink-0 rounded-[2px] bg-sev-low"
                    aria-hidden
                  />
                  <span className="text-[10px] font-semibold uppercase tracking-[0.04em] text-sev-low">
                    Right
                  </span>
                  <span className="break-all font-medium">{rightSideDisplay}</span>
                </span>
              ) : null}
            </div>
          ) : null}

          {/* Forensic metric badges */}
          <div className="flex flex-wrap items-center gap-1.5">
            {bannerStats.map((stat) => (
              <Badge
                key={stat.label}
                variant="outline"
                className="gap-1.5 rounded-[5px] border-border bg-background px-2 py-0.5 font-mono text-[11px] font-normal tabular-nums"
                title={`${stat.label}: ${stat.value}`}
              >
                <span className="text-[10px] font-medium uppercase tracking-[0.04em] text-muted-foreground">
                  {stat.label}
                </span>
                <span className="font-semibold text-foreground">{stat.value}</span>
              </Badge>
            ))}
          </div>
        </section>
      ) : null}

      {/* Slice title / provenance strip */}
      {slice ? (
        <div className="flex flex-none flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 border-b border-border bg-muted/40 px-3.5 py-1.5">
          <h3 className="m-0 truncate text-xs font-semibold text-foreground">
            {slice.title || selectedTable?.title || slice.table_id}
          </h3>
          <span className="truncate font-mono text-[11px] text-muted-foreground tabular-nums">
            {slice.source_file} · {slice.table_id} · {rangeLabel}
          </span>
        </div>
      ) : null}

      {/* Bounded scroll container so sticky TableHeader works reliably */}
      <div className="min-h-0 flex-1 overflow-auto bg-background">
        {error ? (
          <div className="flex h-full items-center justify-center p-6">
            <div
              role="alert"
              className="flex max-w-md flex-col items-center gap-2 rounded-lg border border-sev-high-border bg-background p-4 text-center"
            >
              <p className="m-0 text-[13px] font-semibold text-foreground">
                Couldn’t load {selectedTable?.title || "this table"}
              </p>
              <p className="m-0 break-words font-mono text-xs text-muted-foreground">
                {error}
              </p>
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() => setRetryNonce((n) => n + 1)}
              >
                <RotateCcw className="size-3" aria-hidden />
                Retry
              </Button>
            </div>
          </div>
        ) : loading && !slice ? (
          <div
            className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center"
            role="status"
            aria-live="polite"
          >
            <Loader2 className="size-5 animate-spin text-primary" aria-hidden />
            <p className="m-0 text-xs text-muted-foreground">
              Loading {selectedTable?.title || "table"}…
            </p>
          </div>
        ) : headers.length === 0 && rows.length === 0 ? (
          <div className="flex h-full items-center justify-center p-6">
            <div className="flex max-w-md flex-col items-center gap-1.5 rounded-lg border border-border bg-background p-4 text-center">
              <p className="m-0 text-[13px] font-semibold text-foreground">
                This table has no rows
              </p>
              <p className="m-0 text-xs text-muted-foreground">
                {selectedTable
                  ? `${selectedTable.title || selectedTable.table_id} reported 0 rows × ${selectedTable.col_count} columns.`
                  : "No table is selected."}
              </p>
            </div>
          </div>
        ) : (
          <Table
            data-testid="table-evidence-grid"
            className={cn(
              "w-full border-separate border-spacing-0 text-xs transition-opacity",
              loading && "opacity-55",
            )}
          >
            <TableHeader className="sticky top-0 z-10 bg-muted">
              <TableRow className="border-0 hover:bg-transparent">
                <TableHead className="w-12 border-r border-b border-border bg-muted text-right font-mono text-[11px] font-semibold text-muted-foreground tabular-nums">
                  #
                </TableHead>
                {headers.map((header, index) => {
                  const side = columnSideFor(header);
                  return (
                    <TableHead
                      key={`${header}-${index}`}
                      className={cn(
                        "border-r border-b border-border bg-muted font-mono text-[11px] font-semibold text-foreground/85 last:border-r-0",
                        headerHighlightClass(side),
                      )}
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
                      <span className="inline-flex items-center gap-1.5">
                        <span>{header}</span>
                        {side === "left" ? (
                          <Badge
                            variant="sevHigh"
                            className="px-1.5 py-0 text-[9.5px] leading-tight"
                          >
                            left
                          </Badge>
                        ) : null}
                        {side === "right" ? (
                          <Badge
                            variant="sevLow"
                            className="px-1.5 py-0 text-[9.5px] leading-tight"
                          >
                            right
                          </Badge>
                        ) : null}
                        {side === "both" ? (
                          <Badge
                            variant="sevHigh"
                            className="px-1.5 py-0 text-[9.5px] leading-tight"
                          >
                            left + right
                          </Badge>
                        ) : null}
                      </span>
                    </TableHead>
                  );
                })}
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((row, rowIndex) => (
                <TableRow
                  key={offset + rowIndex}
                  className="border-0 hover:bg-muted/40"
                >
                  <TableCell className="w-12 select-none border-r border-b border-border bg-muted/25 text-right font-mono text-[11.5px] text-muted-foreground tabular-nums">
                    {offset + rowIndex + 1}
                  </TableCell>
                  {Array.from(
                    { length: Math.max(headers.length, row.length) },
                    (_, colIndex) => {
                      const value = row[colIndex] ?? "";
                      const header = headers[colIndex] ?? "";
                      const side = header ? columnSideFor(header) : null;
                      return (
                        <TableCell
                          key={colIndex}
                          className={cn(
                            "border-r border-b border-border font-mono text-[12px] text-foreground tabular-nums last:border-r-0",
                            cellHighlightClass(side),
                          )}
                        >
                          {value === "" ? (
                            <span className="text-muted-foreground/60">—</span>
                          ) : (
                            value
                          )}
                        </TableCell>
                      );
                    },
                  )}
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </div>

      {/* Pagination footer */}
      <div className="flex flex-none flex-wrap items-center gap-2 border-t border-border bg-background px-3 py-1.5 text-xs">
        <div className="inline-flex items-center gap-1.5">
          <Button
            type="button"
            variant="outline"
            size="xs"
            disabled={!canGoPrev}
            onClick={() =>
              setOffsetForCurrentTable((current) => Math.max(0, current - PAGE_SIZE))
            }
            aria-label="Previous rows"
            title="Previous rows"
          >
            <ChevronLeft className="size-3.5" aria-hidden />
            Prev
          </Button>
          <Button
            type="button"
            variant="outline"
            size="xs"
            disabled={!canGoNext}
            onClick={() =>
              setOffsetForCurrentTable((current) => current + PAGE_SIZE)
            }
            aria-label="Next rows"
            title="Next rows"
          >
            Next
            <ChevronRight className="size-3.5" aria-hidden />
          </Button>
        </div>

        <Separator orientation="vertical" className="h-4" />

        <span
          className="font-mono text-[11.5px] text-muted-foreground tabular-nums"
          aria-live="polite"
        >
          {rangeLabel} · {PAGE_SIZE} per page
        </span>

        {loading ? (
          <span className="ml-auto inline-flex items-center gap-1.5 text-[11.5px] text-muted-foreground">
            <Loader2 className="size-3.5 animate-spin text-primary" aria-hidden />
            Loading…
          </span>
        ) : relation ? (
          <div className="ml-auto inline-flex flex-wrap items-center gap-1.5">
            <span className="inline-flex items-center gap-1.5 rounded-[5px] border border-sev-high-border bg-background px-1.5 py-0.5 font-mono text-[10.5px] text-sev-high">
              <span className="size-2 rounded-[2px] bg-sev-high" aria-hidden />
              left column
            </span>
            <span className="inline-flex items-center gap-1.5 rounded-[5px] border border-sev-low-border bg-background px-1.5 py-0.5 font-mono text-[10.5px] text-sev-low">
              <span className="size-2 rounded-[2px] bg-sev-low" aria-hidden />
              right column
            </span>
          </div>
        ) : null}
      </div>
    </div>
  );
}
