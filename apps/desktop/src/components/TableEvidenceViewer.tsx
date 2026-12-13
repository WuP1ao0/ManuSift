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
  ExternalLink,
  FileText,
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
import {
  getDetectorLabel,
  getSeverityLabel,
  getUiCopy,
  type UiCopy,
} from "../lib/i18n";
import {
  localizeFindingDetail,
  localizeFindingTitle,
  localizeLocation,
  localizeTechToken,
} from "../lib/forensicTranslate";
import {
  formatPageLabel,
  isSiPage,
  normalizeFindingPage,
} from "../lib/pages";
import type { ManuSiftApiClient } from "../lib/api";
import type {
  BBox,
  CalibratedFinding,
  DocumentOverview,
  Severity,
  TableRelationEvidence,
  TableSliceResponse,
  TableSummary,
  UiLanguage,
} from "../lib/types";

export interface TableEvidenceViewerProps {
  api: ManuSiftApiClient;
  docHash: string | null;
  overview: DocumentOverview | null;
  activeFinding?: CalibratedFinding | null;
  onJumpToPage?: (page: number) => void;
  language?: UiLanguage;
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

function severityDotClass(severity: Severity): string {
  switch (severity) {
    case "high":
      return "bg-sev-high";
    case "medium":
      return "bg-sev-medium";
    case "low":
      return "bg-sev-low";
    default:
      return "bg-sev-info";
  }
}

const CRITICAL_METRIC_KEYS = new Set(["offset", "ratio", "p_value", "q_bh"]);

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

function formatBBoxCoords(bbox: BBox): string | null {
  if (
    !Number.isFinite(bbox.x0) ||
    !Number.isFinite(bbox.y0) ||
    !Number.isFinite(bbox.x1) ||
    !Number.isFinite(bbox.y1)
  ) {
    return null;
  }
  const fmt = (value: number): string =>
    Number.isInteger(value) ? String(value) : value.toFixed(1);
  return `${bbox.coord_space} (${fmt(bbox.x0)}, ${fmt(bbox.y0)})–(${fmt(bbox.x1)}, ${fmt(bbox.y1)})`;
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

function localizeTableSource(sourceFile: string, lang: UiLanguage): string {
  const trimmed = sourceFile.trim();
  if (lang !== "zh") {
    return trimmed;
  }
  const lower = trimmed.toLowerCase();
  if (lower === "(text-layer extraction)") {
    return "（文本层提取）";
  }
  if (lower === "(pdf table)" || lower === "(pdf extraction)") {
    return "（PDF 表格提取）";
  }
  if (lower === "(document)") {
    return "（全文）";
  }
  return trimmed;
}

function formatTableOptionLabel(
  table: TableSummary,
  copy: UiCopy["tableViewer"],
): string {
  const baseTitle = table.title || table.table_id;
  const isOpaqueId =
    !table.title ||
    normalizeName(table.title) === normalizeName(table.table_id);
  const preview =
    isOpaqueId && table.headers && table.headers.length > 0
      ? ` [${table.headers.slice(0, 4).join(", ")}${table.headers.length > 4 ? ", …" : ""}]`
      : "";
  return `${baseTitle}${preview} — ${copy.optionDimensions(table.row_count, table.col_count)}`;
}

type ColumnSide = "left" | "right" | "both";

export function TableEvidenceViewer({
  api,
  docHash,
  overview,
  activeFinding,
  onJumpToPage,
  language = "en",
}: TableEvidenceViewerProps): React.JSX.Element {
  const copy = getUiCopy(language).tableViewer;
  const [selectedTableId, setSelectedTableId] = useState<string | null>(null);
  const [pagination, setPagination] = useState<{
    docHash: string | null;
    tableId: string | null;
    offset: number;
  }>({ docHash: null, tableId: null, offset: 0 });
  const [slice, setSlice] = useState<TableSliceResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<{ message: string | null } | null>(null);
  const [retryNonce, setRetryNonce] = useState(0);

  const requestSeqRef = useRef(0);

  const tables = useMemo<TableSummary[]>(() => overview?.tables ?? [], [overview]);

  const relation: TableRelationEvidence | null =
    activeFinding && activeFinding.evidence.kind === "table_relation"
      ? activeFinding.evidence
      : null;

  const anchoredPage = useMemo<number | null>(() => {
    if (!relation || !activeFinding || relation.page == null) {
      return null;
    }
    return normalizeFindingPage(relation.page, activeFinding, "single");
  }, [relation, activeFinding]);

  const canJumpToAnchoredPage =
    anchoredPage !== null && !isSiPage(anchoredPage) && Boolean(onJumpToPage);
  const anchoredBBoxCoords =
    relation?.bbox != null ? formatBBoxCoords(relation.bbox) : null;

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
        setError({
          message: cause instanceof Error && cause.message ? cause.message : null,
        });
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
      ? copy.showingRowsEmpty
      : copy.showingRows(
          offset + 1,
          Math.min(offset + Math.max(rows.length, 0), totalRows),
          totalRows,
        );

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
      return "border-b-2 border-b-sev-high bg-muted text-foreground";
    }
    if (side === "right") {
      return "border-b-2 border-b-foreground bg-secondary/70 text-foreground";
    }
    if (side === "both") {
      return "border-b-2 border-b-sev-high bg-muted text-foreground shadow-[inset_0_2px_0_var(--foreground)]";
    }
    return "border-b border-border bg-muted";
  };

  const cellHighlightClass = (side: ColumnSide | null): string => {
    if (side === "left") {
      return "bg-muted font-semibold text-foreground";
    }
    if (side === "right") {
      return "bg-secondary/70 font-semibold text-foreground";
    }
    if (side === "both") {
      return "bg-muted font-semibold text-foreground";
    }
    return "";
  };

  /* ---------------------------------------------------------------- */
  /* Empty states                                                      */
  /* ---------------------------------------------------------------- */

  if (!docHash || !overview) {
    return (
      <div
        className="flex h-full min-h-0 flex-col overflow-hidden bg-inspector p-3 text-foreground"
        data-testid="table-evidence-viewer"
      >
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border border-border bg-card shadow-none">
          <div className="flex flex-none items-center justify-between gap-2 border-b border-border bg-card px-3.5 py-2">
            <span className="text-[13px] font-semibold text-foreground">
              {copy.heading}
            </span>
          </div>
          <div className="flex flex-1 flex-col items-center justify-center gap-2.5 p-6 text-center">
            <Table2 className="size-7 text-muted-foreground/50" aria-hidden />
            <p className="m-0 text-[13px] font-semibold text-foreground">
              {copy.noDocumentTitle}
            </p>
            <p className="m-0 max-w-[360px] text-xs leading-relaxed text-muted-foreground">
              {copy.noDocumentHint}
            </p>
          </div>
        </div>
      </div>
    );
  }

  if (tables.length === 0) {
    return (
      <div
        className="flex h-full min-h-0 flex-col overflow-hidden bg-inspector p-3 text-foreground"
        data-testid="table-evidence-viewer"
      >
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border border-border bg-card shadow-none">
          <div className="flex flex-none items-center justify-between gap-2 border-b border-border bg-card px-3.5 py-2">
            <span className="text-[13px] font-semibold text-foreground">
              {copy.heading}
            </span>
          </div>
          <div className="flex flex-1 flex-col items-center justify-center gap-2.5 p-6 text-center">
            <Table2 className="size-7 text-muted-foreground/50" aria-hidden />
            <p className="m-0 text-[13px] font-semibold text-foreground">
              {copy.noTablesTitle}
            </p>
            <p className="m-0 max-w-[380px] text-xs leading-relaxed text-muted-foreground">
              {copy.noTablesHint(overview.source_filename)}
            </p>
          </div>
        </div>
      </div>
    );
  }

  /* ---------------------------------------------------------------- */
  /* Main view                                                         */
  /* ---------------------------------------------------------------- */

  const rawLeftSide = relation
    ? [relation.left_table, effectiveLeftColumn].filter(Boolean).join(".") || null
    : null;
  const rawRightSide = relation
    ? [relation.right_table, effectiveRightColumn].filter(Boolean).join(".") || null
    : null;
  const localizedLeftTable = relation?.left_table
    ? localizeLocation(relation.left_table, language)
    : null;
  const localizedRightTable = relation?.right_table
    ? localizeLocation(relation.right_table, language)
    : null;
  const leftSideDisplay = relation
    ? [localizedLeftTable, effectiveLeftColumn].filter(Boolean).join(".") ||
      copy.leftBadge
    : null;
  const rightSideDisplay = relation
    ? [localizedRightTable, effectiveRightColumn].filter(Boolean).join(".") ||
      null
    : null;

  const bannerStats: Array<{
    key: string;
    label: string;
    value: string;
    rawValue?: string;
  }> = relation
    ? [
        {
          key: "check",
          label: copy.checkLabel,
          value: relation.check
            ? localizeTechToken(relation.check, language)
            : "—",
          rawValue: relation.check || undefined,
        },
        {
          key: "offset",
          label: copy.offsetLabel,
          value: formatNumber(relation.offset),
        },
        {
          key: "ratio",
          label: copy.ratioLabel,
          value: formatNumber(relation.ratio),
        },
        {
          key: "match_fraction",
          label: copy.matchFractionLabel,
          value: formatNumber(relation.match_fraction),
        },
        {
          key: "p_value",
          label: copy.pValueLabel,
          value: formatPValue(relation.p_value),
        },
        {
          key: "q_bh",
          label: copy.qBhLabel,
          value: formatPValue(relation.q_bh),
        },
        {
          key: "pubpeer_pattern",
          label: copy.patternLabel,
          value: relation.pubpeer_pattern
            ? localizeTechToken(relation.pubpeer_pattern, language)
            : "—",
          rawValue: relation.pubpeer_pattern || undefined,
        },
        ...(relation.sample_size !== null && relation.sample_size !== undefined
          ? [
              {
                key: "sample_size",
                label: copy.sampleSizeLabel,
                value: formatNumber(relation.sample_size),
              },
            ]
          : []),
      ]
    : [];

  return (
    <div
      className="flex h-full min-h-0 flex-col overflow-hidden bg-inspector p-3 text-foreground"
      data-testid="table-evidence-viewer"
    >
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border border-border bg-card shadow-none">
        {/* Pane header */}
        <div className="flex flex-none items-center justify-between gap-2 border-b border-border bg-card px-3.5 py-2">
          <span className="text-[13px] font-semibold text-foreground">
            {copy.heading}
          </span>
          <span className="truncate font-mono text-[11px] text-muted-foreground tabular-nums">
            {copy.tableCountSummary(overview.table_count, overview.source_filename)}
          </span>
        </div>

        {/* Table selector toolbar */}
        <div className="flex flex-none flex-wrap items-center gap-2 border-b border-border bg-card px-3 py-1.5">
          <label
            htmlFor="ms-table-evidence-select"
            className="text-[10.5px] font-semibold uppercase tracking-[0.06em] text-muted-foreground"
          >
            {copy.tableLabel}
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
              <SelectValue placeholder={copy.selectTablePlaceholder} />
            </SelectTrigger>
            <SelectContent className="max-w-[560px]">
              {tables.map((table) => (
                <SelectItem
                  key={table.table_id}
                  value={table.table_id}
                  className="font-mono text-[11.5px] tabular-nums"
                >
                  {formatTableOptionLabel(table, copy)}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>

          {selectedTable ? (
            <>
              <Separator orientation="vertical" className="hidden h-4 sm:block" />
              <span
                className="truncate font-mono text-[11px] text-muted-foreground"
                title={selectedTable.source_file}
              >
                {localizeTableSource(selectedTable.source_file, language)}
              </span>
            </>
          ) : null}

          {relation ? (
            <div className="ml-auto inline-flex flex-wrap items-center gap-1.5">
              {matchedLeftTable ? (
                <button
                  type="button"
                  className={cn(
                    "inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-border bg-muted px-2 py-0.5 font-mono text-[10.5px] font-semibold text-foreground transition-colors hover:bg-accent",
                    selectedTableId === matchedLeftTable.table_id &&
                      "border-foreground bg-selection",
                  )}
                  onClick={() => setSelectedTableId(matchedLeftTable.table_id)}
                  title={copy.jumpToLeftTable(
                    localizeLocation(
                      relation.left_table ?? matchedLeftTable.title,
                      language,
                    ),
                  )}
                >
                  <span
                    className="size-1.5 shrink-0 rounded-full bg-sev-high"
                    aria-hidden
                  />
                  <Link2 className="size-3 shrink-0 text-muted-foreground" aria-hidden />
                  {copy.leftBadge}
                  {effectiveLeftColumn ? `: ${effectiveLeftColumn}` : ""}
                </button>
              ) : (
                <Badge
                  variant="secondary"
                  className="gap-1.5 font-mono text-[10.5px] text-foreground normal-case"
                  title={copy.implicatedLeftColumnTitle(
                    effectiveLeftColumn ?? undefined,
                  )}
                >
                  <span
                    className="size-1.5 shrink-0 rounded-full bg-sev-high"
                    aria-hidden
                  />
                  <Link2 className="size-3 shrink-0 text-muted-foreground" aria-hidden />
                  {copy.leftBadge}
                  {effectiveLeftColumn ? `: ${effectiveLeftColumn}` : ""}
                </Badge>
              )}

              {effectiveRightColumn || matchedRightTable ? (
                matchedRightTable ? (
                  <button
                    type="button"
                    className={cn(
                      "inline-flex cursor-pointer items-center gap-1.5 rounded-full border border-border bg-muted px-2 py-0.5 font-mono text-[10.5px] font-semibold text-foreground transition-colors hover:bg-accent",
                      selectedTableId === matchedRightTable.table_id &&
                        "border-foreground bg-selection",
                    )}
                    onClick={() => setSelectedTableId(matchedRightTable.table_id)}
                    title={copy.jumpToRightTable(
                      localizeLocation(
                        relation.right_table ?? matchedRightTable.title,
                        language,
                      ),
                    )}
                  >
                    <span
                      className="size-1.5 shrink-0 rounded-full bg-foreground"
                      aria-hidden
                    />
                    <Link2 className="size-3 shrink-0 text-muted-foreground" aria-hidden />
                    {copy.rightBadge}
                    {effectiveRightColumn ? `: ${effectiveRightColumn}` : ""}
                  </button>
                ) : (
                  <Badge
                    variant="secondary"
                    className="gap-1.5 font-mono text-[10.5px] text-foreground normal-case"
                    title={copy.comparedRightColumnTitle(
                      effectiveRightColumn ?? undefined,
                    )}
                  >
                    <span
                      className="size-1.5 shrink-0 rounded-full bg-foreground"
                      aria-hidden
                    />
                    <Link2 className="size-3 shrink-0 text-muted-foreground" aria-hidden />
                    {copy.rightBadge}
                    {effectiveRightColumn ? `: ${effectiveRightColumn}` : ""}
                  </Badge>
                )
              ) : null}
            </div>
          ) : null}
        </div>

        {/* Forensic banner for an active table-relation finding */}
        {relation && activeFinding ? (
          <section
            aria-label={copy.relationBannerAria}
            className="flex flex-none flex-col gap-2 border-b border-border bg-muted px-3.5 py-2.5 text-foreground"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={cn(
                  "size-1.5 shrink-0 rounded-full",
                  severityDotClass(activeFinding.severity),
                )}
                aria-hidden
              />
              <Badge variant={severityBadgeVariant(activeFinding.severity)}>
                {getSeverityLabel(activeFinding.severity, language)}
              </Badge>
              <span
                className="text-xs font-semibold text-foreground"
                title={language === "zh" ? activeFinding.title : undefined}
              >
                {localizeFindingTitle(activeFinding.title, language)}
              </span>
              <span
                className="font-mono text-[11px] text-muted-foreground tabular-nums"
                title={language === "zh" ? activeFinding.detector : undefined}
              >
                {getDetectorLabel(activeFinding.detector, language)} ·{" "}
                {activeFinding.finding_id}
              </span>
              {canJumpToAnchoredPage || relation.bbox != null ? (
                <div className="ml-auto inline-flex flex-wrap items-center gap-1.5">
                  {relation.bbox != null ? (
                    <Badge
                      variant="outline"
                      data-testid="table-caption-anchor-badge"
                      className="gap-1 rounded-[5px] border-border bg-muted px-1.5 py-0 text-[10.5px] font-medium text-muted-foreground"
                      title={
                        anchoredBBoxCoords
                          ? `${copy.captionAnchorBadge} · ${anchoredBBoxCoords}`
                          : copy.captionAnchorBadge
                      }
                    >
                      <FileText className="size-3 shrink-0" aria-hidden />
                      {copy.captionAnchorBadge}
                    </Badge>
                  ) : null}
                  {canJumpToAnchoredPage &&
                  onJumpToPage &&
                  anchoredPage !== null ? (
                    <Button
                      type="button"
                      variant="outline"
                      size="xs"
                      data-testid="table-jump-to-page"
                      onClick={() => onJumpToPage(anchoredPage)}
                      title={copy.jumpToPage(
                        formatPageLabel(anchoredPage, language),
                      )}
                    >
                      <ExternalLink className="size-3" aria-hidden />
                      {copy.jumpToPage(formatPageLabel(anchoredPage, language))}
                    </Button>
                  ) : null}
                </div>
              ) : null}
            </div>

            {activeFinding.evidence_summary ? (
              <p
                className="m-0 text-xs leading-relaxed text-foreground-secondary"
                title={
                  language === "zh" ? activeFinding.evidence_summary : undefined
                }
              >
                {localizeFindingDetail(activeFinding.evidence_summary, language)}
              </p>
            ) : null}

            {/* Left vs Right column swatches */}
            {leftSideDisplay || rightSideDisplay ? (
              <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                {leftSideDisplay ? (
                  <span
                    className="inline-flex items-center gap-1.5 rounded-[5px] border border-border bg-card px-2 py-0.5 font-mono text-foreground"
                    title={
                      language === "zh" &&
                      rawLeftSide &&
                      rawLeftSide !== leftSideDisplay
                        ? rawLeftSide
                        : undefined
                    }
                  >
                    <span
                      className="size-1.5 shrink-0 rounded-full bg-sev-high"
                      aria-hidden
                    />
                    <span className="text-[10px] font-semibold uppercase tracking-[0.04em] text-muted-foreground">
                      {copy.leftColumn}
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
                  <span
                    className="inline-flex items-center gap-1.5 rounded-[5px] border border-border bg-card px-2 py-0.5 font-mono text-foreground"
                    title={
                      language === "zh" &&
                      rawRightSide &&
                      rawRightSide !== rightSideDisplay
                        ? rawRightSide
                        : undefined
                    }
                  >
                    <span
                      className="size-1.5 shrink-0 rounded-full bg-foreground"
                      aria-hidden
                    />
                    <span className="text-[10px] font-semibold uppercase tracking-[0.04em] text-muted-foreground">
                      {copy.rightColumn}
                    </span>
                    <span className="break-all font-medium">{rightSideDisplay}</span>
                  </span>
                ) : null}
              </div>
            ) : null}

            {/* Forensic metric badges */}
            <div className="flex flex-wrap items-center gap-1.5">
              {bannerStats.map((stat) => {
                const isCriticalMetric =
                  CRITICAL_METRIC_KEYS.has(stat.key) && stat.value !== "—";
                const valueClass = isCriticalMetric
                  ? activeFinding.severity === "high"
                    ? "text-sev-high"
                    : activeFinding.severity === "medium"
                      ? "text-sev-medium"
                      : "text-foreground"
                  : "text-foreground";
                const tooltip =
                  language === "zh" &&
                  stat.rawValue &&
                  stat.rawValue !== stat.value
                    ? `${stat.label}: ${stat.value} (${stat.rawValue})`
                    : `${stat.label}: ${stat.value}`;
                return (
                  <Badge
                    key={stat.key}
                    variant="outline"
                    className="gap-1.5 rounded-[5px] border-border bg-card px-2 py-0.5 font-mono text-[11px] font-normal tabular-nums"
                    title={tooltip}
                  >
                    <span className="text-[10px] font-medium uppercase tracking-[0.04em] text-muted-foreground">
                      {stat.label}
                    </span>
                    <span className={cn("font-semibold", valueClass)}>
                      {stat.value}
                    </span>
                  </Badge>
                );
              })}
            </div>
          </section>
        ) : null}

        {/* Slice title / provenance strip */}
        {slice ? (
          <div className="flex flex-none flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 border-b border-border bg-muted px-3.5 py-1.5">
            <h3 className="m-0 truncate text-xs font-semibold text-foreground">
              {slice.title || selectedTable?.title || slice.table_id}
            </h3>
            <span className="truncate font-mono text-[11px] text-muted-foreground tabular-nums">
              {localizeTableSource(slice.source_file, language)} · {slice.table_id} · {rangeLabel}
            </span>
          </div>
        ) : null}

        {/* Bounded scroll container so sticky TableHeader works reliably */}
        <div className="min-h-0 flex-1 overflow-auto bg-card">
          {error ? (
            <div className="flex h-full items-center justify-center p-6">
              <div
                role="alert"
                className="flex max-w-md flex-col items-center gap-2 rounded-lg border border-border bg-muted p-4 text-center"
              >
                <div className="inline-flex items-center gap-1.5">
                  <span
                    className="size-1.5 shrink-0 rounded-full bg-sev-high"
                    aria-hidden
                  />
                  <p className="m-0 text-[13px] font-semibold text-foreground">
                    {copy.loadErrorTitle(selectedTable?.title)}
                  </p>
                </div>
                <p className="m-0 break-words font-mono text-xs text-muted-foreground">
                  {error.message || copy.loadErrorFallback}
                </p>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  onClick={() => setRetryNonce((n) => n + 1)}
                >
                  <RotateCcw className="size-3" aria-hidden />
                  {copy.retry}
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
                {copy.loadingTable(selectedTable?.title)}
              </p>
            </div>
          ) : headers.length === 0 && rows.length === 0 ? (
            <div className="flex h-full items-center justify-center p-6">
              <div className="flex max-w-md flex-col items-center gap-1.5 rounded-lg border border-border bg-muted p-4 text-center">
                <p className="m-0 text-[13px] font-semibold text-foreground">
                  {copy.emptyRowsTitle}
                </p>
                <p className="m-0 text-xs text-muted-foreground">
                  {selectedTable
                    ? copy.emptyRowsDetail(
                        selectedTable.title || selectedTable.table_id,
                        selectedTable.col_count,
                      )
                    : copy.noTableSelected}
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
                          "border-r border-border font-mono text-[11px] font-semibold text-foreground/85 last:border-r-0",
                          headerHighlightClass(side),
                        )}
                        title={
                          side === "left"
                            ? copy.implicatedLeftColumnTitle(
                                effectiveLeftColumn ?? header,
                              )
                            : side === "right"
                              ? copy.comparedRightColumnTitle(
                                  effectiveRightColumn ?? header,
                                )
                              : side === "both"
                                ? copy.bothImplicatedColumnsTitle
                                : undefined
                        }
                      >
                        <span className="inline-flex items-center gap-1.5">
                          <span>{header}</span>
                          {side === "left" ? (
                            <Badge
                              variant="outline"
                              className="gap-1 border-border bg-card px-1.5 py-0 text-[9.5px] leading-tight text-foreground"
                            >
                              <span
                                className="size-1.5 shrink-0 rounded-full bg-sev-high"
                                aria-hidden
                              />
                              {copy.leftBadge}
                            </Badge>
                          ) : null}
                          {side === "right" ? (
                            <Badge
                              variant="outline"
                              className="gap-1 border-border bg-card px-1.5 py-0 text-[9.5px] leading-tight text-foreground"
                            >
                              <span
                                className="size-1.5 shrink-0 rounded-full bg-foreground"
                                aria-hidden
                              />
                              {copy.rightBadge}
                            </Badge>
                          ) : null}
                          {side === "both" ? (
                            <Badge
                              variant="outline"
                              className="gap-1 border-border bg-card px-1.5 py-0 text-[9.5px] leading-tight text-foreground"
                            >
                              <span
                                className="size-1.5 shrink-0 rounded-full bg-sev-high"
                                aria-hidden
                              />
                              {copy.bothBadge}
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
                    className="border-0 hover:bg-muted/50"
                  >
                    <TableCell className="w-12 select-none border-r border-b border-border bg-muted/40 text-right font-mono text-[11.5px] text-muted-foreground tabular-nums">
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
        <div className="flex flex-none flex-wrap items-center gap-2 border-t border-border bg-card px-3 py-1.5 text-xs">
          <div className="inline-flex items-center gap-1.5">
            <Button
              type="button"
              variant="outline"
              size="xs"
              disabled={!canGoPrev}
              onClick={() =>
                setOffsetForCurrentTable((current) => Math.max(0, current - PAGE_SIZE))
              }
              aria-label={copy.prevRowsAria}
              title={copy.prevRowsAria}
            >
              <ChevronLeft className="size-3.5" aria-hidden />
              {copy.prev}
            </Button>
            <Button
              type="button"
              variant="outline"
              size="xs"
              disabled={!canGoNext}
              onClick={() =>
                setOffsetForCurrentTable((current) => current + PAGE_SIZE)
              }
              aria-label={copy.nextRowsAria}
              title={copy.nextRowsAria}
            >
              {copy.next}
              <ChevronRight className="size-3.5" aria-hidden />
            </Button>
          </div>

          <Separator orientation="vertical" className="h-4" />

          <span
            className="font-mono text-[11.5px] text-muted-foreground tabular-nums"
            aria-live="polite"
          >
            {rangeLabel} · {copy.rowsPerPage(PAGE_SIZE)}
          </span>

          {loading ? (
            <span className="ml-auto inline-flex items-center gap-1.5 text-[11.5px] text-muted-foreground">
              <Loader2 className="size-3.5 animate-spin text-primary" aria-hidden />
              {copy.loadingInline}
            </span>
          ) : relation ? (
            <div className="ml-auto inline-flex flex-wrap items-center gap-1.5">
              <span className="inline-flex items-center gap-1.5 rounded-[5px] border border-border bg-muted px-1.5 py-0.5 font-mono text-[10.5px] text-foreground">
                <span className="size-1.5 rounded-full bg-sev-high" aria-hidden />
                {copy.leftLegend}
              </span>
              <span className="inline-flex items-center gap-1.5 rounded-[5px] border border-border bg-secondary/70 px-1.5 py-0.5 font-mono text-[10.5px] text-foreground">
                <span className="size-1.5 rounded-full bg-foreground" aria-hidden />
                {copy.rightLegend}
              </span>
            </div>
          ) : null}
        </div>
      </div>
    </div>
  );
}
