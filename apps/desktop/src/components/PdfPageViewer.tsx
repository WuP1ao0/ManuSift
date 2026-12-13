/**
 * PdfPageViewer — on-demand PDF page viewer.
 *
 * Renders a single page through
 * `api.renderPage(docHash, page, dpi)` followed by
 * `api.fetchArtifactObjectUrl(resp.artifact.rel_path)` (authenticated blob
 * URL — a bare artifact URL in `<img src>` would 401), with prev/next and
 * direct page-jump navigation, DPI presets (100 / 150 / 220) plus CSS zoom
 * scaling (0.5x–3x), loading/error states, and an SVG bounding-box overlay
 * that understands `normalized`, `image_px`, and `pdf_pt` coordinates.
 *
 * `page` is 0-indexed, matching the backend page numbering used by
 * `renderPage`; the UI displays it 1-indexed.
 */
import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import {
  ChevronLeft,
  ChevronRight,
  FileWarning,
  Loader2,
  Minus,
  Plus,
  RotateCcw,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import type { ManuSiftApiClient } from "../lib/api";
import { localizeFindingTitle } from "../lib/forensicTranslate";
import { getSeverityLabel, getUiCopy } from "../lib/i18n";
import { clampPageIndex, formatPageLabel } from "../lib/pages";
import type { BBox, Severity, UiLanguage } from "../lib/types";

export interface PdfPageViewerProps {
  api: ManuSiftApiClient;
  docHash: string | null;
  pageCount: number;
  /** 0-indexed current page. */
  page: number;
  onPageChange: (page: number) => void;
  highlightBoxes?: Array<{ bbox: BBox; label?: string; severity?: Severity }>;
  language?: UiLanguage;
}

const DPI_PRESETS = [100, 150, 220] as const;
type Dpi = (typeof DPI_PRESETS)[number];

const ZOOM_STEPS = [0.5, 0.75, 1, 1.25, 1.5, 2, 2.5, 3] as const;

function severityColor(severity: Severity | undefined): string {
  switch (severity) {
    case "high":
      return "var(--sev-high)";
    case "medium":
      return "var(--sev-medium)";
    case "low":
    case "info":
    default:
      return "var(--foreground)";
  }
}

function severityDotClass(severity: Severity | undefined): string {
  switch (severity) {
    case "high":
      return "bg-sev-high";
    case "medium":
      return "bg-sev-medium";
    default:
      return "bg-foreground";
  }
}

function severityBadgeVariant(
  severity: Severity | undefined,
): "sevHigh" | "sevMedium" | "sevLow" | "sevInfo" | "outline" {
  switch (severity) {
    case "high":
      return "sevHigh";
    case "medium":
      return "sevMedium";
    case "low":
      return "sevLow";
    case "info":
      return "sevInfo";
    default:
      return "outline";
  }
}

interface ImageSize {
  width: number;
  height: number;
}

interface SvgRect {
  x: number;
  y: number;
  width: number;
  height: number;
}

function clampNumber(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

/**
 * Convert one bbox into the SVG viewBox space, which is rendered-image
 * pixels (`imageSize`) when known, else a 0–100 normalized space, clamped
 * safely inside `[0, unitW] × [0, unitH]`.
 *  - `normalized`: fraction of page width/height.
 *  - `image_px`:   pixels in the rendered page image, used as-is.
 *  - `pdf_pt`:     PyMuPDF PDF points; rendered px = pt × (dpi / 72).
 *
 * Returns `null` for non-finite coordinates, zero-area boxes, missing
 * `imageSize` on pixel/point coordinates, or boxes entirely off-page.
 */
function bboxToSvgRect(
  bbox: BBox,
  imageSize: ImageSize | null,
  dpi: number,
): SvgRect | null {
  if (
    !Number.isFinite(bbox.x0) ||
    !Number.isFinite(bbox.y0) ||
    !Number.isFinite(bbox.x1) ||
    !Number.isFinite(bbox.y1)
  ) {
    return null;
  }

  const unitW = imageSize?.width ?? 100;
  const unitH = imageSize?.height ?? 100;
  if (
    !Number.isFinite(unitW) ||
    !Number.isFinite(unitH) ||
    unitW <= 0 ||
    unitH <= 0
  ) {
    return null;
  }

  if (bbox.coord_space !== "normalized" && imageSize === null) {
    return null;
  }

  const safeDpi = Number.isFinite(dpi) && dpi > 0 ? dpi : 150;
  const ptToPx = safeDpi / 72;

  const convertX = (value: number): number => {
    switch (bbox.coord_space) {
      case "normalized":
        return value * unitW;
      case "pdf_pt":
        return value * ptToPx;
      case "image_px":
        return value;
    }
  };
  const convertY = (value: number): number => {
    switch (bbox.coord_space) {
      case "normalized":
        return value * unitH;
      case "pdf_pt":
        return value * ptToPx;
      case "image_px":
        return value;
    }
  };

  const rawX0 = convertX(bbox.x0);
  const rawX1 = convertX(bbox.x1);
  const rawY0 = convertY(bbox.y0);
  const rawY1 = convertY(bbox.y1);
  if (
    !Number.isFinite(rawX0) ||
    !Number.isFinite(rawX1) ||
    !Number.isFinite(rawY0) ||
    !Number.isFinite(rawY1)
  ) {
    return null;
  }

  const left = Math.min(rawX0, rawX1);
  const right = Math.max(rawX0, rawX1);
  const top = Math.min(rawY0, rawY1);
  const bottom = Math.max(rawY0, rawY1);

  if (right <= left || bottom <= top) {
    return null;
  }
  if (right <= 0 || left >= unitW || bottom <= 0 || top >= unitH) {
    return null;
  }

  const clampedX0 = clampNumber(left, 0, unitW);
  const clampedX1 = clampNumber(right, 0, unitW);
  const clampedY0 = clampNumber(top, 0, unitH);
  const clampedY1 = clampNumber(bottom, 0, unitH);

  const rawW = clampedX1 - clampedX0;
  const rawH = clampedY1 - clampedY0;
  if (rawW <= 0 || rawH <= 0) {
    return null;
  }

  const minDim = imageSize ? Math.max(2, Math.min(unitW, unitH) * 0.002) : 0.5;
  const width = Math.min(unitW, Math.max(rawW, minDim));
  const height = Math.min(unitH, Math.max(rawH, minDim));
  const x = clampNumber(clampedX0, 0, Math.max(0, unitW - width));
  const y = clampNumber(clampedY0, 0, Math.max(0, unitH - height));

  return { x, y, width, height };
}

function estimateLabelWidth(text: string, fontSize: number): number {
  let units = 0;
  for (const ch of text) {
    units += ch.charCodeAt(0) > 0x2e7f ? 1.05 : 0.62;
  }
  return units * fontSize;
}

interface OverlayLabelLayout {
  text: string;
  pillX: number;
  pillY: number;
  pillWidth: number;
  pillHeight: number;
  textX: number;
  textY: number;
  radius: number;
}

function computeOverlayLabelLayout(
  rect: SvgRect,
  rawLabel: string,
  viewWidth: number,
  viewHeight: number,
  fontSize: number,
): OverlayLabelLayout {
  const padX = fontSize * 0.35;
  const padY = fontSize * 0.22;
  const gap = Math.max(1, fontSize * 0.25);
  const pillHeight = fontSize + padY * 2;
  const margin = Math.max(gap, Math.min(viewWidth, viewHeight) * 0.005);
  const maxPillWidth = Math.max(fontSize * 2, viewWidth - margin * 2);
  const maxTextWidth = Math.max(fontSize, maxPillWidth - padX * 2);

  let text = rawLabel.length > 36 ? `${rawLabel.slice(0, 35)}…` : rawLabel;
  while (text.length > 2 && estimateLabelWidth(text, fontSize) > maxTextWidth) {
    text = `${text.slice(0, -2)}…`;
  }

  const pillWidth = Math.min(
    maxPillWidth,
    estimateLabelWidth(text, fontSize) + padX * 2,
  );
  const pillX = clampNumber(
    rect.x,
    margin,
    Math.max(margin, viewWidth - margin - pillWidth),
  );

  const aboveY = rect.y - pillHeight - gap;
  const preferredY = aboveY >= margin ? aboveY : rect.y + gap;
  const pillY = clampNumber(
    preferredY,
    margin,
    Math.max(margin, viewHeight - margin - pillHeight),
  );

  return {
    text,
    pillX,
    pillY,
    pillWidth,
    pillHeight,
    textX: pillX + padX,
    textY: pillY + padY + fontSize * 0.82,
    radius: Math.max(2, fontSize * 0.2),
  };
}

function localizeHighlightLabel(
  rawLabel: string | undefined,
  severity: Severity | undefined,
  index: number,
  language: UiLanguage,
): string {
  const ui = getUiCopy(language);
  const copy = ui.pdfViewer;
  const trimmed = rawLabel?.trim();
  if (!trimmed) {
    return severity
      ? getSeverityLabel(severity, language)
      : copy.regionFallback(index + 1);
  }
  if (trimmed === "Region A") {
    return ui.imageInspector.regionA;
  }
  if (trimmed === "Region B") {
    return ui.imageInspector.regionB;
  }
  const regionNumMatch = /^Region\s+(\d+)$/i.exec(trimmed);
  if (regionNumMatch) {
    return copy.regionFallback(Number.parseInt(regionNumMatch[1], 10));
  }
  if (/^Caption\s+anchor$/i.test(trimmed)) {
    return ui.tableViewer.captionAnchorBadge;
  }
  if (/^Table\s+relation$/i.test(trimmed)) {
    return ui.drawer.modality.table_relation;
  }
  const tablePrefixMatch = /^Table:\s*(.+)$/i.exec(trimmed);
  if (tablePrefixMatch) {
    return `${ui.tableViewer.tableLabel}: ${tablePrefixMatch[1]}`;
  }
  if (/^Text\s+span$/i.test(trimmed)) {
    return ui.drawer.modality.text_span;
  }
  const textPrefixMatch = /^Text:\s*(.+)$/i.exec(trimmed);
  if (textPrefixMatch) {
    return `${ui.drawer.modality.text_span}: ${textPrefixMatch[1]}`;
  }
  return localizeFindingTitle(trimmed, language);
}

export function PdfPageViewer({
  api,
  docHash,
  pageCount,
  page,
  onPageChange,
  highlightBoxes,
  language = "en",
}: PdfPageViewerProps): React.JSX.Element {
  const copy = getUiCopy(language).pdfViewer;
  const hasDoc = docHash !== null && docHash.length > 0;
  const hasPageCount = pageCount > 0;
  const safePage = clampPageIndex(page, hasPageCount ? pageCount : null);

  const [dpi, setDpi] = useState<Dpi>(150);
  const [renderedDpi, setRenderedDpi] = useState<number>(150);
  const [renderedPage, setRenderedPage] = useState<number | null>(null);
  const [zoom, setZoom] = useState<number>(1);
  const [imageUrl, setImageUrl] = useState<string | null>(null);
  const [artifactPath, setArtifactPath] = useState<string | null>(null);
  const [imageSize, setImageSize] = useState<ImageSize | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<{ message: string | null } | null>(null);
  const [retryNonce, setRetryNonce] = useState(0);
  const [pageInput, setPageInput] = useState<string>(String(safePage + 1));

  const requestSeqRef = useRef(0);

  // Keep the jump box in sync when the caller changes the page.
  useEffect(() => {
    setPageInput(String(safePage + 1));
  }, [safePage]);

  // Reset the rendered page whenever the document changes.
  useEffect(() => {
    setImageUrl(null);
    setArtifactPath(null);
    setImageSize(null);
    setRenderedPage(null);
    setError(null);
  }, [docHash]);

  useEffect(() => {
    if (!docHash) {
      setLoading(false);
      return;
    }

    const seq = ++requestSeqRef.current;
    let cancelled = false;

    setLoading(true);
    setError(null);

    api
      .renderPage(docHash, safePage, dpi)
      .then((resp) =>
        api
          .fetchArtifactObjectUrl(resp.artifact.rel_path)
          .then((url) => ({ resp, url })),
      )
      .then(({ resp, url }) => {
        if (cancelled || requestSeqRef.current !== seq) {
          return;
        }
        setImageUrl(url);
        setArtifactPath(resp.artifact.rel_path);
        setRenderedPage(safePage);
        setRenderedDpi(
          typeof resp.dpi === "number" &&
            Number.isFinite(resp.dpi) &&
            resp.dpi > 0
            ? resp.dpi
            : dpi,
        );
        // Artifact dimensions (if the backend reported them) seed the
        // overlay space before the <img> fires onLoad with natural size.
        if (
          typeof resp.artifact.width === "number" &&
          typeof resp.artifact.height === "number" &&
          resp.artifact.width > 0 &&
          resp.artifact.height > 0
        ) {
          setImageSize({
            width: resp.artifact.width,
            height: resp.artifact.height,
          });
        } else {
          setImageSize(null);
        }
      })
      .catch((cause: unknown) => {
        if (cancelled || requestSeqRef.current !== seq) {
          return;
        }
        setImageUrl(null);
        setError({
          message:
            cause instanceof Error && cause.message ? cause.message : null,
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
  }, [api, docHash, safePage, dpi, retryNonce]);

  const canGoPrev = hasDoc && safePage > 0 && !loading;
  const canGoNext =
    hasDoc && !loading && (!hasPageCount || safePage < pageCount - 1);

  const clampTargetPage = (index: number): number =>
    clampPageIndex(index, hasPageCount ? pageCount : null);

  const submitPageJump = (event: FormEvent): void => {
    event.preventDefault();
    const parsed = Number.parseInt(pageInput, 10);
    if (!Number.isFinite(parsed)) {
      setPageInput(String(safePage + 1));
      return;
    }
    const target = clampTargetPage(parsed - 1);
    setPageInput(String(target + 1));
    if (target !== safePage) {
      onPageChange(target);
    }
  };

  const stepZoom = (direction: 1 | -1): void => {
    const currentIndex = ZOOM_STEPS.reduce(
      (best, step, idx) =>
        Math.abs(step - zoom) < Math.abs(ZOOM_STEPS[best] - zoom) ? idx : best,
      0,
    );
    const nextIndex = Math.min(
      ZOOM_STEPS.length - 1,
      Math.max(0, currentIndex + direction),
    );
    setZoom(ZOOM_STEPS[nextIndex]);
  };

  const boxes = highlightBoxes ?? [];
  const viewWidth = imageSize?.width ?? 100;
  const viewHeight = imageSize?.height ?? 100;
  // Project and clamp boxes against the currently rendered page & DPI so
  // switching pages or DPI never misaligns `pdf_pt` overlays, and skip
  // degenerate zero-size / NaN / off-page rects.
  const overlayItems =
    renderedPage === safePage
      ? boxes.flatMap((box, index) => {
          const rect = bboxToSvgRect(box.bbox, imageSize, renderedDpi);
          return rect ? [{ box, index, rect }] : [];
        })
      : [];

  return (
    <TooltipProvider delayDuration={300}>
      <div
        className="flex h-full min-h-0 flex-col overflow-hidden bg-inspector p-3"
        data-testid="pdf-page-viewer"
      >
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden rounded-lg border border-border bg-card shadow-none">
          {/* Toolbar: navigation + DPI + zoom */}
          <div className="flex flex-none flex-wrap items-center gap-1 border-b border-border bg-card px-2.5 py-1.5">
          <div className="inline-flex items-center gap-0.5">
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  disabled={!canGoPrev}
                  onClick={() => onPageChange(clampTargetPage(safePage - 1))}
                  aria-label={copy.prevPage}
                >
                  <ChevronLeft aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent>{copy.prevPage}</TooltipContent>
            </Tooltip>

            <form
              onSubmit={submitPageJump}
              className="inline-flex items-center gap-1"
            >
              <label
                className="text-[11.5px] font-medium text-muted-foreground"
                htmlFor="ms-page-jump"
              >
                {copy.pageLabel}
              </label>
              <Input
                id="ms-page-jump"
                aria-label={copy.pageInputAria}
                className="h-6 w-12 rounded-[5px] px-1 py-0 text-center font-mono text-[11.5px] tabular-nums"
                type="number"
                min={1}
                max={hasPageCount ? pageCount : undefined}
                step={1}
                value={pageInput}
                disabled={!hasDoc}
                onChange={(event) => setPageInput(event.target.value)}
              />
              <span className="font-mono text-[11.5px] whitespace-nowrap text-muted-foreground tabular-nums">
                {hasPageCount ? copy.ofTotal(pageCount) : copy.ofUnknown}
              </span>
              <Button
                type="submit"
                variant="outline"
                size="xs"
                disabled={!hasDoc || loading}
              >
                {copy.go}
              </Button>
            </form>

            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  disabled={!canGoNext}
                  onClick={() => onPageChange(clampTargetPage(safePage + 1))}
                  aria-label={copy.nextPage}
                >
                  <ChevronRight aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent>{copy.nextPage}</TooltipContent>
            </Tooltip>
          </div>

          <Separator
            orientation="vertical"
            className="mx-0.5 data-[orientation=vertical]:h-4"
          />

          <div className="inline-flex items-center gap-1">
            <span className="text-[11.5px] font-medium text-muted-foreground">
              {copy.dpiLabel}
            </span>
            <Select
              value={String(dpi)}
              onValueChange={(val) => {
                const parsed = Number(val) as Dpi;
                if (DPI_PRESETS.includes(parsed)) {
                  setDpi(parsed);
                }
              }}
              disabled={!hasDoc}
            >
              <SelectTrigger
                size="xs"
                aria-label={copy.dpiAria}
                className="w-[66px] font-mono tabular-nums"
              >
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {DPI_PRESETS.map((preset) => (
                  <SelectItem
                    key={preset}
                    value={String(preset)}
                    className="font-mono tabular-nums"
                  >
                    {preset}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <Separator
            orientation="vertical"
            className="mx-0.5 data-[orientation=vertical]:h-4"
          />

          <div className="inline-flex items-center gap-0.5">
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  onClick={() => stepZoom(-1)}
                  disabled={zoom <= ZOOM_STEPS[0]}
                  aria-label={copy.zoomOut}
                >
                  <Minus aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent>{copy.zoomOut}</TooltipContent>
            </Tooltip>

            <span className="min-w-10 text-center font-mono text-[11.5px] font-medium text-foreground tabular-nums">
              {Math.round(zoom * 100)}%
            </span>

            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  onClick={() => stepZoom(1)}
                  disabled={zoom >= ZOOM_STEPS[ZOOM_STEPS.length - 1]}
                  aria-label={copy.zoomIn}
                >
                  <Plus aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent>{copy.zoomIn}</TooltipContent>
            </Tooltip>

            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  onClick={() => setZoom(1)}
                  disabled={zoom === 1}
                >
                  <RotateCcw aria-hidden />
                  {copy.fit}
                </Button>
              </TooltipTrigger>
              <TooltipContent>{copy.resetZoomTooltip}</TooltipContent>
            </Tooltip>
          </div>
        </div>

          {/* Bounded viewport with neutral canvas backing */}
          <div className="min-h-0 flex-1 overflow-auto bg-muted p-4">
          {!hasDoc ? (
            <div className="flex h-full flex-col items-center justify-center gap-2.5 p-6 text-center">
              <FileWarning
                className="size-7 text-muted-foreground/60"
                aria-hidden
              />
              <p className="m-0 text-sm font-semibold text-foreground">
                {copy.noDocumentTitle}
              </p>
              <p className="m-0 max-w-sm text-xs text-muted-foreground">
                {copy.noDocumentHint}
              </p>
            </div>
          ) : error ? (
            <div
              className="flex h-full flex-col items-center justify-center gap-2.5 p-6 text-center"
              role="alert"
            >
              <FileWarning className="size-7 text-sev-high" aria-hidden />
              <p className="m-0 text-sm font-semibold text-foreground">
                {copy.renderErrorTitle(safePage + 1)}
              </p>
              <p className="m-0 max-w-lg font-mono text-xs break-words text-muted-foreground">
                {error.message ?? copy.renderErrorFallback}
              </p>
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() => setRetryNonce((n) => n + 1)}
              >
                <RotateCcw aria-hidden />
                {copy.retryRender}
              </Button>
            </div>
          ) : loading && !imageUrl ? (
            <div
              className="flex h-full flex-col items-center justify-center gap-2.5 p-6 text-center"
              role="status"
              aria-live="polite"
            >
              <Loader2
                className="size-6 animate-spin text-primary"
                aria-hidden
              />
              <p className="m-0 text-xs text-muted-foreground">
                {copy.renderingPage(safePage + 1, dpi)}
              </p>
            </div>
          ) : imageUrl ? (
            <div
              className={cn(
                "relative mx-auto border border-border bg-card shadow-none transition-opacity",
                loading && "opacity-55",
              )}
              style={{ width: `${zoom * 100}%` }}
            >
              <img
                src={imageUrl}
                alt={copy.renderedPageAlt(safePage + 1, dpi)}
                draggable={false}
                onLoad={(event) => {
                  const naturalWidth = event.currentTarget.naturalWidth;
                  const naturalHeight = event.currentTarget.naturalHeight;
                  if (naturalWidth > 0 && naturalHeight > 0) {
                    setImageSize({
                      width: naturalWidth,
                      height: naturalHeight,
                    });
                  }
                }}
                className="block h-auto w-full"
                style={
                  imageSize
                    ? { aspectRatio: `${imageSize.width} / ${imageSize.height}` }
                    : undefined
                }
              />

              {overlayItems.length > 0 ? (
                <svg
                  data-testid="bbox-overlay"
                  viewBox={`0 0 ${viewWidth} ${viewHeight}`}
                  preserveAspectRatio="none"
                  aria-label={copy.highlightedRegionsAria(overlayItems.length)}
                  className="pointer-events-none absolute inset-0 size-full"
                >
                  {overlayItems.map(({ box, index, rect }) => {
                    const color = severityColor(box.severity);
                    const label = localizeHighlightLabel(
                      box.label,
                      box.severity,
                      index,
                      language,
                    );
                    const fontSize = Math.max(
                      6,
                      Math.min(viewWidth, viewHeight) * 0.016,
                    );
                    const labelLayout = computeOverlayLabelLayout(
                      rect,
                      label,
                      viewWidth,
                      viewHeight,
                      fontSize,
                    );
                    return (
                      <g key={index}>
                        <title>{`${label} — ${box.bbox.coord_space} (${box.bbox.x0}, ${box.bbox.y0})–(${box.bbox.x1}, ${box.bbox.y1})`}</title>
                        <rect
                          x={rect.x}
                          y={rect.y}
                          width={rect.width}
                          height={rect.height}
                          fill={color}
                          fillOpacity={0.08}
                          stroke={color}
                          strokeWidth={1.75}
                          vectorEffect="non-scaling-stroke"
                        />
                        <rect
                          x={labelLayout.pillX}
                          y={labelLayout.pillY}
                          width={labelLayout.pillWidth}
                          height={labelLayout.pillHeight}
                          rx={labelLayout.radius}
                          fill="var(--card)"
                          fillOpacity={0.92}
                          stroke={color}
                          strokeWidth={1}
                          vectorEffect="non-scaling-stroke"
                        />
                        <text
                          x={labelLayout.textX}
                          y={labelLayout.textY}
                          fontSize={fontSize}
                          fontWeight={600}
                          fontFamily="var(--ms-font-mono, monospace)"
                          fill={color}
                        >
                          {labelLayout.text}
                        </text>
                      </g>
                    );
                  })}
                </svg>
              ) : null}

              {loading ? (
                <Badge
                  variant="outline"
                  role="status"
                  className="absolute top-2.5 right-2.5 gap-1.5 border-border bg-card/95 py-1 pr-2.5 pl-2 text-[11.5px] font-normal text-muted-foreground shadow-none"
                >
                  <Loader2 className="size-3 animate-spin" aria-hidden />
                  {copy.reRendering}
                </Badge>
              ) : null}
            </div>
          ) : (
            <div
              className="flex h-full flex-col items-center justify-center gap-2.5 p-6 text-center"
              role="status"
              aria-live="polite"
            >
              <Loader2
                className="size-6 animate-spin text-primary"
                aria-hidden
              />
              <p className="m-0 text-xs text-muted-foreground">
                {copy.renderingPage(safePage + 1, dpi)}
              </p>
            </div>
          )}
        </div>

          {/* Footer: artifact provenance + highlight legend */}
          <div className="flex flex-none items-center gap-2.5 overflow-hidden border-t border-border bg-card px-3 py-1.5 text-[11.5px] whitespace-nowrap">
            {hasDoc ? (
              <span className="truncate font-mono text-muted-foreground tabular-nums">
                {artifactPath
                  ? `${formatPageLabel(safePage, language)} · ${artifactPath}`
                  : copy.renderingFooter(safePage + 1, dpi)}
                {imageSize ? ` · ${imageSize.width}×${imageSize.height}px` : ""}
              </span>
            ) : (
              <span className="text-muted-foreground/70">
                {copy.noPageRendered}
              </span>
            )}
            {boxes.length > 0 ? (
              <div className="ml-auto flex shrink-0 flex-wrap items-center gap-1.5">
                {boxes.map((box, index) => {
                  const localizedLabel = localizeHighlightLabel(
                    box.label,
                    box.severity,
                    index,
                    language,
                  );
                  const origSuffix =
                    language === "zh" &&
                    box.label &&
                    localizedLabel !== box.label
                      ? ` (${box.label})`
                      : "";
                  return (
                    <Badge
                      key={index}
                      variant={severityBadgeVariant(box.severity)}
                      className="gap-1.5 px-1.5 py-0 text-[10.5px]"
                      title={`${localizedLabel}${origSuffix} — ${box.bbox.coord_space}: (${box.bbox.x0}, ${box.bbox.y0})–(${box.bbox.x1}, ${box.bbox.y1})`}
                    >
                      <span
                        className={cn(
                          "size-1.5 shrink-0 rounded-full",
                          severityDotClass(box.severity),
                        )}
                        aria-hidden
                      />
                      {localizedLabel}
                    </Badge>
                  );
                })}
              </div>
            ) : hasDoc ? (
              <span className="ml-auto shrink-0 text-muted-foreground/70">
                {copy.noHighlightsEmpty}
              </span>
            ) : null}
          </div>
        </div>
      </div>
    </TooltipProvider>
  );
}
