/**
 * PdfPageViewer — on-demand PDF page viewer.
 *
 * Renders a single page through
 * `api.renderPage(docHash, page, dpi)` followed by
 * `api.fetchArtifactObjectUrl(resp.artifact.rel_path)` (authenticated blob
 * URL — a bare artifact URL in `<img src>` would 401), with prev/next and
 * direct page-jump navigation, DPI presets (100 / 150 / 220) plus CSS zoom
 * scaling, loading/error states, and an SVG bounding-box overlay that
 * understands `normalized`, `image_px`, and `pdf_pt` coordinates.
 *
 * `page` is 0-indexed, matching the backend page numbering used by
 * `renderPage`; the UI displays it 1-indexed.
 */
import { useEffect, useRef, useState } from "react";
import type { CSSProperties, FormEvent } from "react";
import {
  ChevronLeft,
  ChevronRight,
  FileWarning,
  Loader2,
  Minus,
  Plus,
  RotateCcw,
} from "lucide-react";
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

const ZOOM_STEPS = [0.5, 0.75, 1, 1.25, 1.5, 2] as const;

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
  padding: 16,
  background: "var(--ms-surface-2)",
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
  fontSize: 11.5,
  overflow: "hidden",
  whiteSpace: "nowrap",
};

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
      return "var(--ms-accent)";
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
      .then((resp) => api.fetchArtifactObjectUrl(resp.artifact.rel_path).then((url) => ({ resp, url })))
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
          setImageSize({ width: resp.artifact.width, height: resp.artifact.height });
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

  const dpiButtonStyle = (active: boolean): CSSProperties => ({
    font: "inherit",
    fontSize: 12,
    fontWeight: 600,
    padding: "4px 9px",
    cursor: "pointer",
    border: "none",
    color: active ? "var(--ms-accent-ink)" : "var(--ms-ink-2)",
    background: active ? "var(--ms-accent)" : "transparent",
  });

  const smallBtnStyle: CSSProperties = {
    padding: "5px 8px",
    fontSize: 12.5,
  };

  return (
    <div style={rootStyle} data-testid="pdf-page-viewer">
      {/* Toolbar: navigation + DPI + zoom */}
      <div style={toolbarStyle}>
        <button
          type="button"
          className="ms-btn ms-btn--ghost"
          style={smallBtnStyle}
          disabled={!canGoPrev}
          onClick={() => onPageChange(clampTargetPage(safePage - 1))}
          aria-label="Previous page"
          title="Previous page"
        >
          <ChevronLeft size={16} aria-hidden />
        </button>

        <form
          onSubmit={submitPageJump}
          style={{ display: "inline-flex", alignItems: "center", gap: 5 }}
        >
          <label className="ms-faint" htmlFor="ms-page-jump" style={{ fontSize: 12 }}>
            Page
          </label>
          <input
            id="ms-page-jump"
            className="ms-input ms-mono"
            style={{ width: 58, padding: "5px 7px", fontSize: 12.5, textAlign: "center" }}
            type="number"
            min={1}
            max={hasPageCount ? pageCount : undefined}
            step={1}
            value={pageInput}
            disabled={!hasDoc}
            onChange={(event) => setPageInput(event.target.value)}
          />
          <span className="ms-muted ms-mono" style={{ fontSize: 12.5, whiteSpace: "nowrap" }}>
            / {hasPageCount ? pageCount : "—"}
          </span>
          <button
            type="submit"
            className="ms-btn ms-btn--ghost"
            style={smallBtnStyle}
            disabled={!hasDoc || loading}
          >
            Go
          </button>
        </form>

        <button
          type="button"
          className="ms-btn ms-btn--ghost"
          style={smallBtnStyle}
          disabled={!canGoNext}
          onClick={() => onPageChange(clampTargetPage(safePage + 1))}
          aria-label="Next page"
          title="Next page"
        >
          <ChevronRight size={16} aria-hidden />
        </button>

        <span
          aria-hidden
          style={{ width: 1, height: 20, background: "var(--ms-border)", margin: "0 2px" }}
        />

        <span className="ms-faint" style={{ fontSize: 12 }}>
          DPI
        </span>
        <div
          role="group"
          aria-label="Render DPI"
          style={{
            display: "inline-flex",
            border: "1px solid var(--ms-border-strong)",
            borderRadius: "var(--ms-radius-sm)",
            overflow: "hidden",
          }}
        >
          {DPI_PRESETS.map((preset) => (
            <button
              key={preset}
              type="button"
              style={dpiButtonStyle(dpi === preset)}
              aria-pressed={dpi === preset}
              disabled={!hasDoc}
              onClick={() => setDpi(preset)}
              title={`Render at ${preset} DPI`}
            >
              {preset}
            </button>
          ))}
        </div>

        <span
          aria-hidden
          style={{ width: 1, height: 20, background: "var(--ms-border)", margin: "0 2px" }}
        />

        <button
          type="button"
          className="ms-btn ms-btn--ghost"
          style={smallBtnStyle}
          onClick={() => stepZoom(-1)}
          disabled={zoom <= ZOOM_STEPS[0]}
          aria-label="Zoom out"
          title="Zoom out"
        >
          <Minus size={14} aria-hidden />
        </button>
        <span className="ms-mono" style={{ fontSize: 12.5, minWidth: 44, textAlign: "center" }}>
          {Math.round(zoom * 100)}%
        </span>
        <button
          type="button"
          className="ms-btn ms-btn--ghost"
          style={smallBtnStyle}
          onClick={() => stepZoom(1)}
          disabled={zoom >= ZOOM_STEPS[ZOOM_STEPS.length - 1]}
          aria-label="Zoom in"
          title="Zoom in"
        >
          <Plus size={14} aria-hidden />
        </button>
        <button
          type="button"
          className="ms-btn ms-btn--ghost"
          style={smallBtnStyle}
          onClick={() => setZoom(1)}
          disabled={zoom === 1}
          title="Reset zoom to 100%"
        >
          <RotateCcw size={13} aria-hidden />
          Fit
        </button>
      </div>

      {/* Body */}
      <div style={scrollStyle}>
        {!hasDoc ? (
          <div style={centerStyle}>
            <FileWarning size={30} aria-hidden style={{ color: "var(--ms-faint)" }} />
            <p style={{ margin: 0, fontWeight: 600 }}>No document loaded</p>
            <p className="ms-muted" style={{ margin: 0, maxWidth: 380, fontSize: 13 }}>
              Select a PDF and run screening first — rendered pages will
              appear here on demand, page by page.
            </p>
          </div>
        ) : error ? (
          <div style={centerStyle} role="alert">
            <FileWarning size={30} aria-hidden style={{ color: "var(--sev-high)" }} />
            <p style={{ margin: 0, fontWeight: 600 }}>
              Couldn’t render page {safePage + 1}
            </p>
            <p
              className="ms-mono ms-muted"
              style={{ margin: 0, maxWidth: 520, fontSize: 12, wordBreak: "break-word" }}
            >
              {error}
            </p>
            <button
              type="button"
              className="ms-btn"
              onClick={() => setRetryNonce((n) => n + 1)}
            >
              <RotateCcw size={14} aria-hidden />
              Retry render
            </button>
          </div>
        ) : loading && !imageUrl ? (
          <div style={centerStyle} role="status" aria-live="polite">
            <Loader2 size={28} aria-hidden style={{ color: "var(--ms-accent)" }} />
            <p className="ms-muted" style={{ margin: 0, fontSize: 13 }}>
              Rendering page {safePage + 1} at {dpi} DPI…
            </p>
          </div>
        ) : imageUrl ? (
          <div
            style={{
              position: "relative",
              width: `${zoom * 100}%`,
              margin: "0 auto",
              background: "var(--ms-surface)",
              border: "1px solid var(--ms-border)",
              boxShadow: "var(--ms-shadow)",
              opacity: loading ? 0.55 : 1,
            }}
          >
            <img
              src={imageUrl}
              alt={`PDF page ${safePage + 1} rendered at ${dpi} DPI`}
              draggable={false}
              onLoad={(event) => {
                const naturalWidth = event.currentTarget.naturalWidth;
                const naturalHeight = event.currentTarget.naturalHeight;
                if (naturalWidth > 0 && naturalHeight > 0) {
                  setImageSize({ width: naturalWidth, height: naturalHeight });
                }
              }}
              style={{
                display: "block",
                width: "100%",
                height: "auto",
                ...(imageSize
                  ? { aspectRatio: `${imageSize.width} / ${imageSize.height}` }
                  : {}),
              }}
            />

            {visibleBoxes.length > 0 ? (
              <svg
                data-testid="bbox-overlay"
                viewBox={`0 0 ${viewWidth} ${viewHeight}`}
                preserveAspectRatio="none"
                aria-label={`${visibleBoxes.length} highlighted region(s)`}
                style={{
                  position: "absolute",
                  inset: 0,
                  width: "100%",
                  height: "100%",
                  pointerEvents: "none",
                }}
              >
                {visibleBoxes.map((box, index) => {
                  const rect = toViewBoxRect(box.bbox, imageSize, dpi);
                  const color = severityColor(box.severity);
                  const label = box.label ?? box.severity ?? `region ${index + 1}`;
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
              <div
                role="status"
                style={{
                  position: "absolute",
                  top: 10,
                  right: 10,
                  display: "inline-flex",
                  alignItems: "center",
                  gap: 6,
                  padding: "4px 10px",
                  borderRadius: 999,
                  background: "var(--ms-surface)",
                  border: "1px solid var(--ms-border)",
                  fontSize: 12,
                  color: "var(--ms-muted)",
                }}
              >
                <Loader2 size={13} aria-hidden />
                Re-rendering…
              </div>
            ) : null}
          </div>
        ) : (
          <div style={centerStyle} role="status" aria-live="polite">
            <Loader2 size={28} aria-hidden style={{ color: "var(--ms-accent)" }} />
            <p className="ms-muted" style={{ margin: 0, fontSize: 13 }}>
              Rendering page {safePage + 1} at {dpi} DPI…
            </p>
          </div>
        )}
      </div>

      {/* Footer: artifact provenance + highlight legend */}
      <div style={footerStyle}>
        {hasDoc ? (
          <span className="ms-mono ms-muted" style={{ overflow: "hidden", textOverflow: "ellipsis" }}>
            {artifactPath ?? `rendering page ${safePage + 1} @ ${dpi} dpi…`}
            {imageSize ? ` · ${imageSize.width}×${imageSize.height}px` : ""}
          </span>
        ) : (
          <span className="ms-faint">No page rendered</span>
        )}
        {boxes.length > 0 ? (
          <span style={{ marginLeft: "auto", display: "inline-flex", gap: 6, flexWrap: "wrap" }}>
            {boxes.map((box, index) => (
              <span
                key={index}
                className="ms-badge"
                style={{
                  color: severityColor(box.severity),
                  borderColor: severityColor(box.severity),
                  fontSize: 10.5,
                }}
                title={`${box.bbox.coord_space}: (${box.bbox.x0}, ${box.bbox.y0})–(${box.bbox.x1}, ${box.bbox.y1})`}
              >
                {box.label ?? box.severity ?? `region ${index + 1}`}
              </span>
            ))}
          </span>
        ) : null}
      </div>
    </div>
  );
}
