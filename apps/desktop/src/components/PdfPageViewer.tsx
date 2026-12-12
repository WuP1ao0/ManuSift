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
import { clampPageIndex } from "../lib/pages";
import type { BBox, Severity } from "../lib/types";

export interface PdfPageViewerProps {
  api: ManuSiftApiClient;
  docHash: string | null;
  pageCount: number;
  /** 0-indexed current page. */
  page: number;
  onPageChange: (page: number) => void;
  highlightBoxes?: Array<{ bbox: BBox; label?: string; severity?: Severity }>;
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
      return "var(--sev-low)";
    case "info":
      return "var(--sev-info)";
    default:
      return "var(--primary)";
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

/**
 * Convert one bbox into the SVG viewBox space, which is rendered-image
 * pixels (`imageSize`) when known, else a 0–100 normalized space.
 *  - `normalized`: fraction of page width/height.
 *  - `image_px`:   pixels in the rendered page image, used as-is.
 *  - `pdf_pt`:     PDF points; rendered px = pt × dpi / 72.
 */
function toViewBoxRect(
  bbox: BBox,
  imageSize: ImageSize | null,
  dpi: number,
): { x: number; y: number; width: number; height: number } {
  const unitW = imageSize?.width ?? 100;
  const unitH = imageSize?.height ?? 100;
  const ptToPx = dpi / 72;

  const convertX = (value: number): number => {
    switch (bbox.coord_space) {
      case "normalized":
        return value * unitW;
      case "pdf_pt":
        return imageSize ? value * ptToPx : value;
      case "image_px":
        return value;
    }
  };
  const convertY = (value: number): number => {
    switch (bbox.coord_space) {
      case "normalized":
        return value * unitH;
      case "pdf_pt":
        return imageSize ? value * ptToPx : value;
      case "image_px":
        return value;
    }
  };

  const x0 = convertX(bbox.x0);
  const x1 = convertX(bbox.x1);
  const y0 = convertY(bbox.y0);
  const y1 = convertY(bbox.y1);
  return {
    x: Math.min(x0, x1),
    y: Math.min(y0, y1),
    width: Math.abs(x1 - x0),
    height: Math.abs(y1 - y0),
  };
}

export function PdfPageViewer({
  api,
  docHash,
  pageCount,
  page,
  onPageChange,
  highlightBoxes,
}: PdfPageViewerProps): React.JSX.Element {
  const hasDoc = docHash !== null && docHash.length > 0;
  const hasPageCount = pageCount > 0;
  const safePage = clampPageIndex(page, hasPageCount ? pageCount : null);

  const [dpi, setDpi] = useState<Dpi>(150);
  const [zoom, setZoom] = useState<number>(1);
  const [imageUrl, setImageUrl] = useState<string | null>(null);
  const [artifactPath, setArtifactPath] = useState<string | null>(null);
  const [imageSize, setImageSize] = useState<ImageSize | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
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
        setError(
          cause instanceof Error
            ? cause.message
            : "Failed to render this page.",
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
  // Before the natural size is known, only normalized boxes map reliably
  // into the 0–100 fallback space; pixel/point boxes would be misplaced.
  const visibleBoxes = boxes.filter(
    (box) => imageSize !== null || box.bbox.coord_space === "normalized",
  );

  return (
    <TooltipProvider delayDuration={300}>
      <div
        className="flex h-full min-h-0 flex-col overflow-hidden bg-background"
        data-testid="pdf-page-viewer"
      >
        {/* Toolbar: navigation + DPI + zoom */}
        <div className="flex flex-none flex-wrap items-center gap-1.5 border-b border-border bg-background px-3 py-2">
          <div className="inline-flex items-center gap-1">
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  disabled={!canGoPrev}
                  onClick={() => onPageChange(clampTargetPage(safePage - 1))}
                  aria-label="Previous page"
                >
                  <ChevronLeft aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Previous page</TooltipContent>
            </Tooltip>

            <form
              onSubmit={submitPageJump}
              className="inline-flex items-center gap-1"
            >
              <label
                className="text-[11.5px] font-medium text-muted-foreground"
                htmlFor="ms-page-jump"
              >
                Page
              </label>
              <Input
                id="ms-page-jump"
                className="h-6 w-14 rounded-[5px] px-1.5 py-0 text-center font-mono text-[11.5px] tabular-nums"
                type="number"
                min={1}
                max={hasPageCount ? pageCount : undefined}
                step={1}
                value={pageInput}
                disabled={!hasDoc}
                onChange={(event) => setPageInput(event.target.value)}
              />
              <span className="font-mono text-[11.5px] whitespace-nowrap text-muted-foreground tabular-nums">
                / {hasPageCount ? pageCount : "—"}
              </span>
              <Button
                type="submit"
                variant="outline"
                size="xs"
                disabled={!hasDoc || loading}
              >
                Go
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
                  aria-label="Next page"
                >
                  <ChevronRight aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Next page</TooltipContent>
            </Tooltip>
          </div>

          <Separator orientation="vertical" className="mx-0.5 h-4" />

          <div className="inline-flex items-center gap-1.5">
            <span className="text-[11.5px] font-medium text-muted-foreground">
              DPI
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
                aria-label="Render DPI"
                className="w-[74px] font-mono tabular-nums"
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

          <Separator orientation="vertical" className="mx-0.5 h-4" />

          <div className="inline-flex items-center gap-1">
            <Tooltip>
              <TooltipTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  size="icon-xs"
                  onClick={() => stepZoom(-1)}
                  disabled={zoom <= ZOOM_STEPS[0]}
                  aria-label="Zoom out"
                >
                  <Minus aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Zoom out</TooltipContent>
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
                  aria-label="Zoom in"
                >
                  <Plus aria-hidden />
                </Button>
              </TooltipTrigger>
              <TooltipContent>Zoom in</TooltipContent>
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
                  Fit
                </Button>
              </TooltipTrigger>
              <TooltipContent>Reset zoom to 100%</TooltipContent>
            </Tooltip>
          </div>
        </div>

        {/* Bounded viewport with neutral canvas backing */}
        <div className="min-h-0 flex-1 overflow-auto bg-muted/60 p-4">
          {!hasDoc ? (
            <div className="flex h-full flex-col items-center justify-center gap-2.5 p-6 text-center">
              <FileWarning
                className="size-7 text-muted-foreground/60"
                aria-hidden
              />
              <p className="m-0 text-sm font-semibold text-foreground">
                No document loaded
              </p>
              <p className="m-0 max-w-sm text-xs text-muted-foreground">
                Select a PDF and run screening first — rendered pages will
                appear here on demand, page by page.
              </p>
            </div>
          ) : error ? (
            <div
              className="flex h-full flex-col items-center justify-center gap-2.5 p-6 text-center"
              role="alert"
            >
              <FileWarning className="size-7 text-sev-high" aria-hidden />
              <p className="m-0 text-sm font-semibold text-foreground">
                Couldn’t render page {safePage + 1}
              </p>
              <p className="m-0 max-w-lg font-mono text-xs break-words text-muted-foreground">
                {error}
              </p>
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() => setRetryNonce((n) => n + 1)}
              >
                <RotateCcw aria-hidden />
                Retry render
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
                Rendering page {safePage + 1} at {dpi} DPI…
              </p>
            </div>
          ) : imageUrl ? (
            <div
              className={cn(
                "relative mx-auto border border-border bg-background shadow-[0_1px_2px_rgb(17_24_39/0.06)] transition-opacity",
                loading && "opacity-55",
              )}
              style={{ width: `${zoom * 100}%` }}
            >
              <img
                src={imageUrl}
                alt={`PDF page ${safePage + 1} rendered at ${dpi} DPI`}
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

              {visibleBoxes.length > 0 ? (
                <svg
                  data-testid="bbox-overlay"
                  viewBox={`0 0 ${viewWidth} ${viewHeight}`}
                  preserveAspectRatio="none"
                  aria-label={`${visibleBoxes.length} highlighted region(s)`}
                  className="pointer-events-none absolute inset-0 size-full"
                >
                  {visibleBoxes.map((box, index) => {
                    const rect = toViewBoxRect(box.bbox, imageSize, dpi);
                    const color = severityColor(box.severity);
                    const label =
                      box.label ?? box.severity ?? `region ${index + 1}`;
                    const strokeWidth = Math.max(1.5, viewWidth * 0.0025);
                    const fontSize = Math.max(6, viewWidth * 0.016);
                    // Keep the label inside the page: place it just inside
                    // the top edge when the box starts at the very top.
                    const labelY =
                      rect.y - fontSize * 0.35 > fontSize
                        ? rect.y - fontSize * 0.35
                        : rect.y + fontSize * 1.15;
                    return (
                      <g key={index}>
                        <title>{`${label} — ${box.bbox.coord_space} (${box.bbox.x0}, ${box.bbox.y0})–(${box.bbox.x1}, ${box.bbox.y1})`}</title>
                        <rect
                          x={rect.x}
                          y={rect.y}
                          width={rect.width}
                          height={rect.height}
                          fill={color}
                          fillOpacity={0.12}
                          stroke={color}
                          strokeWidth={strokeWidth}
                          vectorEffect="non-scaling-stroke"
                        />
                        <text
                          x={rect.x + strokeWidth * 2}
                          y={labelY}
                          fontSize={fontSize}
                          fontFamily="var(--ms-font-mono, monospace)"
                          fill={color}
                        >
                          {label}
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
                  className="absolute top-2.5 right-2.5 gap-1.5 bg-background/95 py-1 pr-2.5 pl-2 text-[11.5px] font-normal text-muted-foreground shadow-xs"
                >
                  <Loader2 className="size-3 animate-spin" aria-hidden />
                  Re-rendering…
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
                Rendering page {safePage + 1} at {dpi} DPI…
              </p>
            </div>
          )}
        </div>

        {/* Footer: artifact provenance + highlight legend */}
        <div className="flex flex-none items-center gap-2.5 overflow-hidden border-t border-border bg-background px-3 py-1.5 text-[11.5px] whitespace-nowrap">
          {hasDoc ? (
            <span className="truncate font-mono text-muted-foreground tabular-nums">
              {artifactPath ?? `rendering page ${safePage + 1} @ ${dpi} dpi…`}
              {imageSize ? ` · ${imageSize.width}×${imageSize.height}px` : ""}
            </span>
          ) : (
            <span className="text-muted-foreground/70">No page rendered</span>
          )}
          {boxes.length > 0 ? (
            <div className="ml-auto flex shrink-0 flex-wrap items-center gap-1.5">
              {boxes.map((box, index) => (
                <Badge
                  key={index}
                  variant={severityBadgeVariant(box.severity)}
                  className="px-1.5 py-0 text-[10.5px]"
                  title={`${box.bbox.coord_space}: (${box.bbox.x0}, ${box.bbox.y0})–(${box.bbox.x1}, ${box.bbox.y1})`}
                >
                  {box.label ?? box.severity ?? `region ${index + 1}`}
                </Badge>
              ))}
            </div>
          ) : null}
        </div>
      </div>
    </TooltipProvider>
  );
}
