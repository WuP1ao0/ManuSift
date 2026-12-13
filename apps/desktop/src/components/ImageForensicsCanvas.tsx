import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  Columns2,
  Crosshair,
  ExternalLink,
  Eye,
  EyeOff,
  FlipHorizontal2,
  FlipVertical2,
  Layers,
  Pause,
  Play,
  RefreshCw,
  RotateCcw,
  RotateCw,
  Sliders,
  Sparkles,
  ZoomIn,
  ZoomOut,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Separator } from "@/components/ui/separator";
import { Switch } from "@/components/ui/switch";
import {
  Tooltip,
  TooltipContent,
  TooltipProvider,
  TooltipTrigger,
} from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import type { ManuSiftApiClient } from "../lib/api";
import {
  localizeEvidenceKind,
  localizeFindingDetail,
  localizeFindingTitle,
  localizeLocation,
  localizeTechToken,
} from "../lib/forensicTranslate";
import {
  getDetectorLabel,
  getSeverityLabel,
  getUiCopy,
} from "../lib/i18n";
import { formatPageLabel, normalizeFindingPage } from "../lib/pages";
import type {
  ArtifactRef,
  BBox,
  CalibratedFinding,
  ImagePairEvidence,
  ImageRegionEvidence,
  Severity,
  UiLanguage,
} from "../lib/types";

export interface ImageForensicsCanvasProps {
  api: ManuSiftApiClient;
  finding: CalibratedFinding;
  onJumpToPage?: (page: number) => void;
  language?: UiLanguage;
}

type PairMode = "side_by_side" | "blink_diff" | "abs_diff" | "overlay";
type TransformB = "none" | "flip_h" | "flip_v" | "rot_180";

interface CameraState {
  zoom: number;
  panX: number;
  panY: number;
}

interface LoadedImageState {
  status: "empty" | "loading" | "loaded" | "error";
  image: HTMLImageElement | null;
  pixelBuffer: {
    width: number;
    height: number;
    data: Uint8ClampedArray;
  } | null;
  error: string | null;
  errorRelPath?: string | null;
}

interface DiffComputation {
  canvas: HTMLCanvasElement;
  width: number;
  height: number;
  diffData: Uint8ClampedArray;
  meanAbsDiff: number;
  identicalPct: number;
  psnrDb: number | null;
  resampledBFrom: { width: number; height: number } | null;
}

interface HoverSample {
  normX: number;
  normY: number;
  pxA: number | null;
  pyA: number | null;
  rgbA: [number, number, number] | null;
  pxB: number | null;
  pyB: number | null;
  rgbB: [number, number, number] | null;
  diffVal: number | null;
}

const MIN_ZOOM = 0.5;
const MAX_ZOOM = 8.0;
const DEFAULT_CAMERA: CameraState = { zoom: 1, panX: 0, panY: 0 };
const MAX_OFFSCREEN_DIM = 1400;

function clamp(value: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, value));
}

function formatMetricLabel(key: string, language: UiLanguage): string {
  const known = getUiCopy(language).imageInspector.metricLabels as Readonly<
    Record<string, string>
  >;
  if (known[key]) {
    return known[key];
  }
  return localizeTechToken(key, language);
}

function formatMetricValue(key: string, value: number): string {
  if (!Number.isFinite(value)) {
    return "—";
  }
  if (key.endsWith("_count") || Number.isInteger(value)) {
    return String(Math.round(value));
  }
  if (Math.abs(value) >= 100) {
    return value.toFixed(1);
  }
  if (Math.abs(value) >= 1) {
    return value.toFixed(2);
  }
  return value.toFixed(4);
}

function buildPixelBuffer(
  img: HTMLImageElement,
): { width: number; height: number; data: Uint8ClampedArray } | null {
  const natW = img.naturalWidth;
  const natH = img.naturalHeight;
  if (natW <= 0 || natH <= 0) {
    return null;
  }
  const scale = Math.min(1, MAX_OFFSCREEN_DIM / Math.max(natW, natH));
  const width = Math.max(1, Math.round(natW * scale));
  const height = Math.max(1, Math.round(natH * scale));
  const off = document.createElement("canvas");
  off.width = width;
  off.height = height;
  const ctx = off.getContext("2d", { willReadFrequently: true });
  if (!ctx) {
    return null;
  }
  ctx.drawImage(img, 0, 0, width, height);
  try {
    const imgData = ctx.getImageData(0, 0, width, height);
    return { width, height, data: imgData.data };
  } catch {
    return null;
  }
}

function sampleBufferRgb(
  buffer: { width: number; height: number; data: Uint8ClampedArray } | null,
  normX: number,
  normY: number,
): [number, number, number] | null {
  if (!buffer) {
    return null;
  }
  if (normX < 0 || normX > 1 || normY < 0 || normY > 1) {
    return null;
  }
  const x = clamp(Math.floor(normX * buffer.width), 0, buffer.width - 1);
  const y = clamp(Math.floor(normY * buffer.height), 0, buffer.height - 1);
  const idx = (y * buffer.width + x) * 4;
  return [buffer.data[idx], buffer.data[idx + 1], buffer.data[idx + 2]];
}

function rgbToLuma(rgb: [number, number, number]): number {
  return Math.round(0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]);
}

function useLoadedArtifactImage(
  api: ManuSiftApiClient,
  artifact: ArtifactRef | null | undefined,
  retryNonce: number,
): LoadedImageState {
  const relPath = artifact?.rel_path ?? null;
  const [state, setState] = useState<LoadedImageState>(() => ({
    status: relPath ? "loading" : "empty",
    image: null,
    pixelBuffer: null,
    error: null,
  }));

  useEffect(() => {
    if (!relPath) {
      setState({ status: "empty", image: null, pixelBuffer: null, error: null });
      return;
    }

    let cancelled = false;
    setState({ status: "loading", image: null, pixelBuffer: null, error: null });

    api
      .fetchArtifactObjectUrl(relPath)
      .then(
        (objectUrl) =>
          new Promise<HTMLImageElement>((resolve, reject) => {
            const img = new Image();
            img.crossOrigin = "anonymous";
            img.decoding = "async";
            img.onload = () => {
              img.onload = null;
              img.onerror = null;
              resolve(img);
            };
            img.onerror = () => {
              img.onload = null;
              img.onerror = null;
              reject({ __decodeRelPath: relPath });
            };
            img.src = objectUrl;
          }),
      )
      .then((img) => {
        if (cancelled) {
          return;
        }
        const pixelBuffer = buildPixelBuffer(img);
        setState({
          status: "loaded",
          image: img,
          pixelBuffer,
          error: null,
          errorRelPath: null,
        });
      })
      .catch((cause: unknown) => {
        if (cancelled) {
          return;
        }
        const isDecodeSentinel =
          typeof cause === "object" &&
          cause !== null &&
          "__decodeRelPath" in cause &&
          typeof (cause as { __decodeRelPath?: unknown }).__decodeRelPath ===
            "string";
        const message =
          !isDecodeSentinel && cause instanceof Error && cause.message
            ? cause.message
            : null;
        setState({
          status: "error",
          image: null,
          pixelBuffer: null,
          error: message,
          errorRelPath: isDecodeSentinel
            ? (cause as { __decodeRelPath: string }).__decodeRelPath
            : null,
        });
      });

    return () => {
      cancelled = true;
    };
  }, [api, relPath, retryNonce]);

  return state;
}

function useElementSize(
  ref: React.RefObject<HTMLDivElement | null>,
): { width: number; height: number } {
  const [size, setSize] = useState({ width: 0, height: 0 });

  useEffect(() => {
    const el = ref.current;
    if (!el) {
      return;
    }
    const update = (): void => {
      const rect = el.getBoundingClientRect();
      setSize((prev) =>
        Math.abs(prev.width - rect.width) < 0.5 &&
        Math.abs(prev.height - rect.height) < 0.5
          ? prev
          : { width: rect.width, height: rect.height },
      );
    };
    update();
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", update);
      return () => window.removeEventListener("resize", update);
    }
    const ro = new ResizeObserver(() => update());
    ro.observe(el);
    return () => ro.disconnect();
  }, [ref]);

  return size;
}

function computeDrawRect(
  viewW: number,
  viewH: number,
  imgW: number,
  imgH: number,
  camera: CameraState,
): { dx: number; dy: number; drawW: number; drawH: number; scale: number } {
  const pad = 20;
  const availW = Math.max(16, viewW - pad * 2);
  const availH = Math.max(16, viewH - pad * 2);
  const baseScale = Math.min(availW / Math.max(1, imgW), availH / Math.max(1, imgH));
  const scale = baseScale * camera.zoom;
  const drawW = imgW * scale;
  const drawH = imgH * scale;
  const cx = viewW / 2 + camera.panX;
  const cy = viewH / 2 + camera.panY;
  return {
    dx: cx - drawW / 2,
    dy: cy - drawH / 2,
    drawW,
    drawH,
    scale,
  };
}

function drawCheckerboard(
  ctx: CanvasRenderingContext2D,
  width: number,
  height: number,
): void {
  const tile = 16;
  ctx.fillStyle = "#171717";
  ctx.fillRect(0, 0, width, height);
  ctx.fillStyle = "#262626";
  for (let y = 0; y < height; y += tile) {
    for (let x = ((y / tile) % 2) * tile; x < width; x += tile * 2) {
      ctx.fillRect(x, y, tile, tile);
    }
  }
}

function drawTransformedImage(
  ctx: CanvasRenderingContext2D,
  source: CanvasImageSource,
  dx: number,
  dy: number,
  drawW: number,
  drawH: number,
  transform: TransformB,
): void {
  ctx.save();
  const cx = dx + drawW / 2;
  const cy = dy + drawH / 2;
  ctx.translate(cx, cy);
  if (transform === "flip_h") {
    ctx.scale(-1, 1);
  } else if (transform === "flip_v") {
    ctx.scale(1, -1);
  } else if (transform === "rot_180") {
    ctx.rotate(Math.PI);
  }
  ctx.drawImage(source, -drawW / 2, -drawH / 2, drawW, drawH);
  ctx.restore();
}

function drawBBoxOverlay(
  ctx: CanvasRenderingContext2D,
  bbox: BBox,
  imgW: number,
  imgH: number,
  rect: { dx: number; dy: number; drawW: number; drawH: number },
  label: string,
  color: string,
): void {
  let x = 0;
  let y = 0;
  let w = 0;
  let h = 0;
  if (bbox.coord_space === "normalized") {
    x = rect.dx + bbox.x0 * rect.drawW;
    y = rect.dy + bbox.y0 * rect.drawH;
    w = (bbox.x1 - bbox.x0) * rect.drawW;
    h = (bbox.y1 - bbox.y0) * rect.drawH;
  } else {
    const sx = rect.drawW / Math.max(1, imgW);
    const sy = rect.drawH / Math.max(1, imgH);
    x = rect.dx + bbox.x0 * sx;
    y = rect.dy + bbox.y0 * sy;
    w = (bbox.x1 - bbox.x0) * sx;
    h = (bbox.y1 - bbox.y0) * sy;
  }
  if (w <= 0 || h <= 0) {
    return;
  }

  ctx.save();
  ctx.fillStyle =
    color === "#fbbf24"
      ? "rgba(251, 191, 36, 0.12)"
      : "rgba(248, 113, 113, 0.12)";
  ctx.fillRect(x, y, w, h);

  // Neutral charcoal outer halo for legibility over bright paper scans
  ctx.lineWidth = 3.5;
  ctx.strokeStyle = "rgba(23, 23, 23, 0.88)";
  ctx.strokeRect(x, y, w, h);

  ctx.lineWidth = 1.75;
  ctx.strokeStyle = color;
  ctx.setLineDash([6, 3]);
  ctx.strokeRect(x, y, w, h);
  ctx.setLineDash([]);

  // Corner pill label
  ctx.font = '600 11px "JetBrains Mono", Consolas, monospace';
  const textW = ctx.measureText(label).width;
  const pillW = textW + 10;
  const pillH = 18;
  const pillY = Math.max(4, y - pillH - 2);
  ctx.fillStyle = "rgba(23, 23, 23, 0.92)";
  ctx.fillRect(x, pillY, pillW, pillH);
  ctx.strokeStyle = color;
  ctx.lineWidth = 1;
  ctx.strokeRect(x, pillY, pillW, pillH);
  ctx.fillStyle = "#f5f5f5";
  ctx.fillText(label, x + 5, pillY + 13);
  ctx.restore();
}

function drawCrosshair(
  ctx: CanvasRenderingContext2D,
  normX: number,
  normY: number,
  rect: { dx: number; dy: number; drawW: number; drawH: number },
  viewW: number,
  viewH: number,
): void {
  const px = rect.dx + normX * rect.drawW;
  const py = rect.dy + normY * rect.drawH;
  if (px < 0 || px > viewW || py < 0 || py > viewH) {
    return;
  }
  ctx.save();
  ctx.strokeStyle = "rgba(245, 245, 245, 0.72)";
  ctx.lineWidth = 1;
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(px, 0);
  ctx.lineTo(px, viewH);
  ctx.moveTo(0, py);
  ctx.lineTo(viewW, py);
  ctx.stroke();
  ctx.setLineDash([]);

  ctx.beginPath();
  ctx.arc(px, py, 5, 0, Math.PI * 2);
  ctx.strokeStyle = "#ffffff";
  ctx.lineWidth = 2;
  ctx.stroke();
  ctx.strokeStyle = "#a3a3a3";
  ctx.lineWidth = 1;
  ctx.stroke();
  ctx.restore();
}

function mapFalseColor(v: number): [number, number, number] {
  // Smooth forensic magma-inspired ramp (0=black -> indigo -> crimson -> amber -> white)
  const t = clamp(v / 255, 0, 1);
  if (t < 0.25) {
    const k = t / 0.25;
    return [Math.round(35 * k), Math.round(12 * k), Math.round(95 * k)];
  }
  if (t < 0.55) {
    const k = (t - 0.25) / 0.3;
    return [
      Math.round(35 + 185 * k),
      Math.round(12 + 28 * k),
      Math.round(95 - 25 * k),
    ];
  }
  if (t < 0.82) {
    const k = (t - 0.55) / 0.27;
    return [
      Math.round(220 + 35 * k),
      Math.round(40 + 150 * k),
      Math.round(70 - 50 * k),
    ];
  }
  const k = (t - 0.82) / 0.18;
  return [255, Math.round(190 + 65 * k), Math.round(20 + 235 * k)];
}

function computePixelAbsDiff(
  imgA: HTMLImageElement,
  imgB: HTMLImageElement,
  options: {
    transformB: TransformB;
    gain: number;
    grayscale: boolean;
    brightness: number;
    contrast: number;
    falseColor: boolean;
  },
): DiffComputation | null {
  if (
    imgA.naturalWidth <= 0 ||
    imgA.naturalHeight <= 0 ||
    imgB.naturalWidth <= 0 ||
    imgB.naturalHeight <= 0
  ) {
    return null;
  }
  const scale = Math.min(
    1,
    MAX_OFFSCREEN_DIM / Math.max(imgA.naturalWidth, imgA.naturalHeight),
  );
  const width = Math.max(1, Math.round(imgA.naturalWidth * scale));
  const height = Math.max(1, Math.round(imgA.naturalHeight * scale));
  const resampledBFrom =
    imgA.naturalWidth !== imgB.naturalWidth ||
    imgA.naturalHeight !== imgB.naturalHeight
      ? { width: imgB.naturalWidth, height: imgB.naturalHeight }
      : null;

  const offA = document.createElement("canvas");
  offA.width = width;
  offA.height = height;
  const ctxA = offA.getContext("2d", { willReadFrequently: true });

  const offB = document.createElement("canvas");
  offB.width = width;
  offB.height = height;
  const ctxB = offB.getContext("2d", { willReadFrequently: true });

  const outCanvas = document.createElement("canvas");
  outCanvas.width = width;
  outCanvas.height = height;
  const ctxOut = outCanvas.getContext("2d");

  if (!ctxA || !ctxB || !ctxOut) {
    return null;
  }

  ctxA.drawImage(imgA, 0, 0, width, height);
  drawTransformedImage(ctxB, imgB, 0, 0, width, height, options.transformB);

  let dataA: Uint8ClampedArray;
  let dataB: Uint8ClampedArray;
  try {
    dataA = ctxA.getImageData(0, 0, width, height).data;
    dataB = ctxB.getImageData(0, 0, width, height).data;
  } catch {
    return null;
  }

  const outImgData = ctxOut.createImageData(width, height);
  const out = outImgData.data;
  const diffData = new Uint8ClampedArray(width * height);

  const { gain, grayscale, brightness, contrast, falseColor } = options;
  const bFactor = brightness / 100;
  const cFactor = contrast / 100;
  const applyBC = brightness !== 100 || contrast !== 100;

  const totalPixels = width * height;
  let sumAbs = 0;
  let sumSq = 0;
  let identicalCount = 0;

  for (let p = 0; p < totalPixels; p++) {
    const i = p * 4;
    const rA = dataA[i];
    const gA = dataA[i + 1];
    const bA = dataA[i + 2];
    const rB = dataB[i];
    const gB = dataB[i + 1];
    const bB = dataB[i + 2];

    const dr = Math.abs(rA - rB);
    const dg = Math.abs(gA - gB);
    const db = Math.abs(bA - bB);
    const meanD = (dr + dg + db) / 3;
    sumAbs += meanD;
    sumSq += (dr * dr + dg * dg + db * db) / 3;
    if (meanD <= 2) {
      identicalCount += 1;
    }
    diffData[p] = Math.round(meanD);

    const adjust = (v: number): number => {
      const gained = v * gain;
      if (!applyBC) {
        return clamp(Math.round(gained), 0, 255);
      }
      return clamp(
        Math.round(((gained - 128) * cFactor + 128) * bFactor),
        0,
        255,
      );
    };

    if (falseColor) {
      const lumD = grayscale
        ? Math.abs(
            0.299 * rA + 0.587 * gA + 0.114 * bA -
              (0.299 * rB + 0.587 * gB + 0.114 * bB),
          )
        : meanD;
      const mapped = mapFalseColor(adjust(lumD));
      out[i] = mapped[0];
      out[i + 1] = mapped[1];
      out[i + 2] = mapped[2];
    } else if (grayscale) {
      const lA = 0.299 * rA + 0.587 * gA + 0.114 * bA;
      const lB = 0.299 * rB + 0.587 * gB + 0.114 * bB;
      const v = adjust(Math.abs(lA - lB));
      out[i] = v;
      out[i + 1] = v;
      out[i + 2] = v;
    } else {
      out[i] = adjust(dr);
      out[i + 1] = adjust(dg);
      out[i + 2] = adjust(db);
    }
    out[i + 3] = 255;
  }

  ctxOut.putImageData(outImgData, 0, 0);

  const mse = sumSq / Math.max(1, totalPixels);
  const psnrDb = mse > 1e-9 ? 10 * Math.log10((255 * 255) / mse) : null;

  return {
    canvas: outCanvas,
    width,
    height,
    diffData,
    meanAbsDiff: sumAbs / Math.max(1, totalPixels),
    identicalPct: (identicalCount / Math.max(1, totalPixels)) * 100,
    psnrDb,
    resampledBFrom,
  };
}

function buildFilterString(opts: {
  grayscale: boolean;
  brightness: number;
  contrast: number;
  invert?: boolean;
}): string {
  const parts: string[] = [];
  if (opts.grayscale) {
    parts.push("grayscale(100%)");
  }
  if (opts.brightness !== 100) {
    parts.push(`brightness(${opts.brightness}%)`);
  }
  if (opts.contrast !== 100) {
    parts.push(`contrast(${opts.contrast}%)`);
  }
  if (opts.invert) {
    parts.push("invert(100%)");
  }
  return parts.length > 0 ? parts.join(" ") : "none";
}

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
    case "info":
      return "sevInfo";
  }
}

function CalibrationPill({
  original,
  finalSeverity,
  language,
}: {
  original: Severity | null | undefined;
  finalSeverity: Severity;
  language: UiLanguage;
}): React.JSX.Element {
  const copy = getUiCopy(language).imageInspector;
  const finalLabel = getSeverityLabel(finalSeverity, language);
  if (!original) {
    return (
      <Badge variant={severityBadgeVariant(finalSeverity)}>
        {finalLabel}
      </Badge>
    );
  }
  const originalLabel = getSeverityLabel(original, language);
  const changed = original !== finalSeverity;
  const label = changed
    ? copy.calibratedFromTo(originalLabel, finalLabel)
    : copy.calibrationConfirmed(finalLabel);

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span
          className="inline-flex items-center gap-1.5 rounded-full border border-border bg-muted px-2 py-0.5 text-[11px]"
          title={label}
        >
          <span
            className={cn(
              "font-mono font-semibold uppercase text-muted-foreground",
              changed && "line-through",
            )}
          >
            {originalLabel}
          </span>
          <span className="text-muted-foreground/70" aria-hidden>
            →
          </span>
          <Badge variant={severityBadgeVariant(finalSeverity)}>
            {finalLabel}
          </Badge>
        </span>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

function TelemetryChip({
  label,
  value,
  mono = true,
}: {
  label: string;
  value: string;
  mono?: boolean;
}): React.JSX.Element {
  return (
    <span className="inline-flex items-center gap-1.5 rounded-[5px] border border-border bg-muted px-2 py-0.5 text-[11.5px] leading-tight">
      <span className="font-medium text-muted-foreground">{label}</span>
      <span
        className={cn(
          "font-semibold text-foreground",
          mono && "font-mono tabular-nums",
        )}
      >
        {value}
      </span>
    </span>
  );
}

interface InteractiveViewportProps {
  label: string;
  accentDotClass: string;
  imageState: LoadedImageState;
  camera: CameraState;
  onCameraChange: React.Dispatch<React.SetStateAction<CameraState>>;
  hoverNorm: { x: number; y: number } | null;
  onHoverNormChange: (pos: { x: number; y: number } | null) => void;
  showCoords: boolean;
  showAnnotations: boolean;
  bboxes?: { bbox: BBox; label: string; color: string }[];
  filterCss: string;
  transform?: TransformB;
  overlayImage?: HTMLImageElement | null;
  overlayOpacity?: number;
  customSourceCanvas?: HTMLCanvasElement | null;
  cornerBadge?: { text: string; className: string; dotClassName?: string };
  onRetry?: () => void;
  height?: number;
  language: UiLanguage;
}

function InteractiveViewport({
  label,
  accentDotClass,
  imageState,
  camera,
  onCameraChange,
  hoverNorm,
  onHoverNormChange,
  showCoords,
  showAnnotations,
  bboxes,
  filterCss,
  transform = "none",
  overlayImage = null,
  overlayOpacity = 0.55,
  customSourceCanvas = null,
  cornerBadge,
  onRetry,
  height = 360,
  language,
}: InteractiveViewportProps): React.JSX.Element {
  const copy = getUiCopy(language).imageInspector;
  const containerRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const dragRef = useRef<{
    pointerId: number;
    startX: number;
    startY: number;
    originPanX: number;
    originPanY: number;
  } | null>(null);
  const [dragging, setDragging] = useState(false);

  const size = useElementSize(containerRef);
  const activeSource: CanvasImageSource | null =
    customSourceCanvas ?? imageState.image;
  const sourceW = customSourceCanvas
    ? customSourceCanvas.width
    : (imageState.image?.naturalWidth ?? 0);
  const sourceH = customSourceCanvas
    ? customSourceCanvas.height
    : (imageState.image?.naturalHeight ?? 0);

  // Non-passive wheel listener so zooming never scrolls the parent workbench pane
  useEffect(() => {
    const el = containerRef.current;
    if (!el) {
      return;
    }
    const handleWheel = (event: WheelEvent): void => {
      if (!activeSource) {
        return;
      }
      event.preventDefault();
      const rect = el.getBoundingClientRect();
      const px = event.clientX - rect.left;
      const py = event.clientY - rect.top;
      const factor = event.deltaY < 0 ? 1.16 : 1 / 1.16;

      onCameraChange((prev) => {
        const nextZoom = clamp(prev.zoom * factor, MIN_ZOOM, MAX_ZOOM);
        if (Math.abs(nextZoom - prev.zoom) < 1e-4) {
          return prev;
        }
        const ratio = nextZoom / prev.zoom;
        const relX = px - rect.width / 2;
        const relY = py - rect.height / 2;
        return {
          zoom: nextZoom,
          panX: relX - (relX - prev.panX) * ratio,
          panY: relY - (relY - prev.panY) * ratio,
        };
      });
    };
    el.addEventListener("wheel", handleWheel, { passive: false });
    return () => el.removeEventListener("wheel", handleWheel);
  }, [activeSource, onCameraChange]);

  // Draw canvas whenever size, image, camera, filters, hover, or annotations change
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || size.width <= 0 || size.height <= 0) {
      return;
    }
    const dpr = window.devicePixelRatio || 1;
    const pixelW = Math.max(1, Math.round(size.width * dpr));
    const pixelH = Math.max(1, Math.round(size.height * dpr));
    if (canvas.width !== pixelW || canvas.height !== pixelH) {
      canvas.width = pixelW;
      canvas.height = pixelH;
    }
    const ctx = canvas.getContext("2d");
    if (!ctx) {
      return;
    }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    drawCheckerboard(ctx, size.width, size.height);

    if (!activeSource || sourceW <= 0 || sourceH <= 0) {
      return;
    }

    const drawRect = computeDrawRect(
      size.width,
      size.height,
      sourceW,
      sourceH,
      camera,
    );

    // Crisp nearest-neighbor pixels when inspecting closely at >= 3x zoom
    ctx.imageSmoothingEnabled = camera.zoom < 3;
    ctx.imageSmoothingQuality = "high";

    ctx.save();
    ctx.filter = filterCss;
    drawTransformedImage(
      ctx,
      activeSource,
      drawRect.dx,
      drawRect.dy,
      drawRect.drawW,
      drawRect.drawH,
      transform,
    );
    ctx.restore();

    if (overlayImage && overlayOpacity > 0) {
      ctx.save();
      ctx.globalAlpha = clamp(overlayOpacity, 0, 1);
      ctx.drawImage(
        overlayImage,
        drawRect.dx,
        drawRect.dy,
        drawRect.drawW,
        drawRect.drawH,
      );
      ctx.restore();
    }

    // Subtle crisp border around rendered image bounds
    ctx.save();
    ctx.strokeStyle = "rgba(255, 255, 255, 0.18)";
    ctx.lineWidth = 1;
    ctx.strokeRect(drawRect.dx, drawRect.dy, drawRect.drawW, drawRect.drawH);
    ctx.restore();

    if (showAnnotations && bboxes && bboxes.length > 0) {
      for (const item of bboxes) {
        drawBBoxOverlay(
          ctx,
          item.bbox,
          sourceW,
          sourceH,
          drawRect,
          item.label,
          item.color,
        );
      }
    }

    if (showCoords && hoverNorm) {
      drawCrosshair(
        ctx,
        hoverNorm.x,
        hoverNorm.y,
        drawRect,
        size.width,
        size.height,
      );
    }
  }, [
    activeSource,
    bboxes,
    camera,
    filterCss,
    hoverNorm,
    overlayImage,
    overlayOpacity,
    showAnnotations,
    showCoords,
    size.height,
    size.width,
    sourceH,
    sourceW,
    transform,
  ]);

  const handlePointerDown = (event: React.PointerEvent<HTMLDivElement>): void => {
    if (!activeSource || event.button !== 0) {
      return;
    }
    event.currentTarget.setPointerCapture(event.pointerId);
    dragRef.current = {
      pointerId: event.pointerId,
      startX: event.clientX,
      startY: event.clientY,
      originPanX: camera.panX,
      originPanY: camera.panY,
    };
    setDragging(true);
  };

  const handlePointerMove = (event: React.PointerEvent<HTMLDivElement>): void => {
    const el = containerRef.current;
    if (!el || !activeSource || sourceW <= 0 || sourceH <= 0) {
      return;
    }
    if (dragRef.current && dragRef.current.pointerId === event.pointerId) {
      const dx = event.clientX - dragRef.current.startX;
      const dy = event.clientY - dragRef.current.startY;
      const originPanX = dragRef.current.originPanX;
      const originPanY = dragRef.current.originPanY;
      onCameraChange((prev) => ({
        ...prev,
        panX: originPanX + dx,
        panY: originPanY + dy,
      }));
      return;
    }
    if (!showCoords) {
      return;
    }
    const rect = el.getBoundingClientRect();
    const px = event.clientX - rect.left;
    const py = event.clientY - rect.top;
    const drawRect = computeDrawRect(
      rect.width,
      rect.height,
      sourceW,
      sourceH,
      camera,
    );
    const normX = (px - drawRect.dx) / Math.max(1, drawRect.drawW);
    const normY = (py - drawRect.dy) / Math.max(1, drawRect.drawH);
    if (normX >= 0 && normX <= 1 && normY >= 0 && normY <= 1) {
      onHoverNormChange({ x: normX, y: normY });
    } else {
      onHoverNormChange(null);
    }
  };

  const handlePointerUp = (event: React.PointerEvent<HTMLDivElement>): void => {
    if (dragRef.current && dragRef.current.pointerId === event.pointerId) {
      if (event.currentTarget.hasPointerCapture(event.pointerId)) {
        event.currentTarget.releasePointerCapture(event.pointerId);
      }
      dragRef.current = null;
      setDragging(false);
    }
  };

  const handlePointerLeave = (): void => {
    if (!dragRef.current) {
      onHoverNormChange(null);
    }
  };

  return (
    <div className="flex min-w-0 flex-col overflow-hidden rounded-md border border-border bg-darkroom-bg">
      <div className="flex items-center justify-between gap-2 border-b border-border bg-muted px-2.5 py-1.5 text-xs">
        <span className="inline-flex min-w-0 items-center gap-1.5 truncate font-semibold text-foreground">
          <span
            className={cn("size-1.5 shrink-0 rounded-full", accentDotClass)}
            aria-hidden
          />
          <span className="truncate">{label}</span>
        </span>
        {sourceW > 0 && sourceH > 0 ? (
          <span className="shrink-0 font-mono text-[11px] text-muted-foreground tabular-nums">
            {sourceW}×{sourceH}px
          </span>
        ) : null}
      </div>

      <div
        ref={containerRef}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
        onPointerLeave={handlePointerLeave}
        className={cn(
          "relative w-full touch-none select-none bg-darkroom-bg",
          activeSource
            ? dragging
              ? "cursor-grabbing"
              : "cursor-grab"
            : "cursor-default",
        )}
        style={{ height }}
      >
        <canvas ref={canvasRef} className="block size-full" />

        {cornerBadge ? (
          <div
            className={cn(
              "pointer-events-none absolute top-2.5 left-2.5 inline-flex items-center gap-1.5 rounded-full px-2.5 py-0.5 font-mono text-[11px] font-semibold tracking-[0.04em] tabular-nums",
              cornerBadge.className,
            )}
          >
            {cornerBadge.dotClassName ? (
              <span
                className={cn(
                  "size-1.5 shrink-0 rounded-full",
                  cornerBadge.dotClassName,
                )}
                aria-hidden
              />
            ) : null}
            <span>{cornerBadge.text}</span>
          </div>
        ) : null}

        {!customSourceCanvas && imageState.status === "loading" ? (
          <div className="absolute inset-0 flex items-center justify-center gap-2 bg-darkroom-bg/85 text-xs text-darkroom-foreground">
            <RefreshCw className="size-3.5 animate-spin text-darkroom-muted" aria-hidden />
            <span>{copy.loadingArtifact}</span>
          </div>
        ) : null}

        {!customSourceCanvas && imageState.status === "empty" ? (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-1.5 bg-darkroom-bg/92 p-4 text-center text-darkroom-foreground">
            <AlertTriangle className="size-5 text-[#f87171]" aria-hidden />
            <div className="text-[13px] font-semibold">
              {copy.artifactUnavailableTitle}
            </div>
            <div className="max-w-[280px] text-xs text-darkroom-muted">
              {copy.artifactUnavailableHint}
            </div>
          </div>
        ) : null}

        {!customSourceCanvas && imageState.status === "error" ? (
          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2 bg-darkroom-bg/92 p-4 text-center text-darkroom-foreground">
            <AlertTriangle className="size-5 text-[#f87171]" aria-hidden />
            <div className="text-[13px] font-semibold">
              {copy.artifactLoadFailedTitle}
            </div>
            <div className="max-w-[320px] font-mono text-[11.5px] break-words text-darkroom-muted">
              {imageState.error
                ? imageState.error
                : imageState.errorRelPath
                  ? `${copy.artifactLoadFailedFallback} (${imageState.errorRelPath})`
                  : copy.artifactLoadFailedFallback}
            </div>
            {onRetry ? (
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={onRetry}
              >
                <RefreshCw aria-hidden />
                {copy.retry}
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* ImagePairView                                                      */
/* ------------------------------------------------------------------ */

function ImagePairView({
  api,
  finding,
  evidence,
  onJumpToPage,
  language,
}: {
  api: ManuSiftApiClient;
  finding: CalibratedFinding;
  evidence: ImagePairEvidence;
  onJumpToPage?: (page: number) => void;
  language: UiLanguage;
}): React.JSX.Element {
  const copy = getUiCopy(language).imageInspector;
  const [mode, setMode] = useState<PairMode>("side_by_side");
  const [camera, setCamera] = useState<CameraState>(DEFAULT_CAMERA);
  const [showCoords, setShowCoords] = useState<boolean>(true);
  const [showAnnotations, setShowAnnotations] = useState<boolean>(true);
  const [hoverNorm, setHoverNorm] = useState<{ x: number; y: number } | null>(
    null,
  );
  const [retryNonce, setRetryNonce] = useState(0);

  // Blink-Diff state
  const [blinkPlaying, setBlinkPlaying] = useState<boolean>(true);
  const [blinkIntervalMs, setBlinkIntervalMs] = useState<number>(500);
  const [blinkFrame, setBlinkFrame] = useState<"A" | "B">("A");
  const [spaceHeld, setSpaceHeld] = useState<boolean>(false);

  // Abs-Diff & Enhancement state
  const [diffGain, setDiffGain] = useState<number>(3);
  const [grayscale, setGrayscale] = useState<boolean>(false);
  const [brightness, setBrightness] = useState<number>(100);
  const [contrast, setContrast] = useState<number>(100);
  const [falseColor, setFalseColor] = useState<boolean>(false);
  const [transformB, setTransformB] = useState<TransformB>("none");
  const [showFilters, setShowFilters] = useState<boolean>(false);

  // Reset per-finding interactive state cleanly
  useEffect(() => {
    setMode("side_by_side");
    setCamera(DEFAULT_CAMERA);
    setHoverNorm(null);
    setBlinkPlaying(true);
    setBlinkFrame("A");
    setSpaceHeld(false);
    setTransformB("none");
    setDiffGain(3);
    setGrayscale(false);
    setBrightness(100);
    setContrast(100);
    setFalseColor(false);
  }, [finding.finding_id]);

  const leftState = useLoadedArtifactImage(
    api,
    evidence.left_artifact,
    retryNonce,
  );
  const rightState = useLoadedArtifactImage(
    api,
    evidence.right_artifact,
    retryNonce,
  );
  const overlayState = useLoadedArtifactImage(
    api,
    evidence.overlay_artifact,
    retryNonce,
  );

  const bothLoaded =
    leftState.status === "loaded" &&
    rightState.status === "loaded" &&
    leftState.image !== null &&
    rightState.image !== null;

  // Blink interval timer
  useEffect(() => {
    if (mode !== "blink_diff" || !blinkPlaying || spaceHeld || !bothLoaded) {
      return;
    }
    const id = window.setInterval(() => {
      setBlinkFrame((prev) => (prev === "A" ? "B" : "A"));
    }, blinkIntervalMs);
    return () => window.clearInterval(id);
  }, [mode, blinkPlaying, spaceHeld, blinkIntervalMs, bothLoaded]);

  // Hold Spacebar in Blink-Diff to flip between A and B while ignoring form controls
  useEffect(() => {
    if (mode !== "blink_diff") {
      setSpaceHeld(false);
      return;
    }
    const isInteractiveTarget = (target: EventTarget | null): boolean => {
      if (!(target instanceof HTMLElement)) {
        return false;
      }
      const tag = target.tagName;
      if (
        tag === "INPUT" ||
        tag === "TEXTAREA" ||
        tag === "SELECT" ||
        tag === "BUTTON" ||
        target.isContentEditable
      ) {
        return true;
      }
      return Boolean(
        target.closest(
          "input, textarea, select, button, [contenteditable='true'], [contenteditable=''], [role='button'], [role='textbox'], [role='switch'], [role='tab'], [role='slider']",
        ),
      );
    };

    const onKeyDown = (event: KeyboardEvent): void => {
      if (event.code !== "Space" || isInteractiveTarget(event.target)) {
        return;
      }
      event.preventDefault();
      if (!event.repeat) {
        setSpaceHeld(true);
      }
    };
    const onKeyUp = (event: KeyboardEvent): void => {
      if (event.code !== "Space") {
        return;
      }
      setSpaceHeld(false);
    };
    const onBlur = (): void => setSpaceHeld(false);

    window.addEventListener("keydown", onKeyDown);
    window.addEventListener("keyup", onKeyUp);
    window.addEventListener("blur", onBlur);
    return () => {
      window.removeEventListener("keydown", onKeyDown);
      window.removeEventListener("keyup", onKeyUp);
      window.removeEventListener("blur", onBlur);
    };
  }, [mode]);

  const diffComputation = useMemo<DiffComputation | null>(() => {
    if (mode !== "abs_diff" || !leftState.image || !rightState.image) {
      return null;
    }
    return computePixelAbsDiff(leftState.image, rightState.image, {
      transformB,
      gain: diffGain,
      grayscale,
      brightness,
      contrast,
      falseColor,
    });
  }, [
    mode,
    leftState.image,
    rightState.image,
    transformB,
    diffGain,
    grayscale,
    brightness,
    contrast,
    falseColor,
  ]);

  const activeBlinkFrame: "A" | "B" = spaceHeld
    ? blinkFrame === "A"
      ? "B"
      : "A"
    : blinkFrame;

  const filterCss = useMemo(
    () =>
      mode === "abs_diff"
        ? "none"
        : buildFilterString({ grayscale, brightness, contrast }),
    [mode, grayscale, brightness, contrast],
  );

  const hoverSample = useMemo<HoverSample | null>(() => {
    if (!showCoords || !hoverNorm) {
      return null;
    }
    const imgA = leftState.image;
    const imgB = rightState.image;
    const pxA = imgA
      ? clamp(Math.floor(hoverNorm.x * imgA.naturalWidth), 0, imgA.naturalWidth - 1)
      : null;
    const pyA = imgA
      ? clamp(Math.floor(hoverNorm.y * imgA.naturalHeight), 0, imgA.naturalHeight - 1)
      : null;
    const bNormX =
      transformB === "flip_h" || transformB === "rot_180"
        ? 1 - hoverNorm.x
        : hoverNorm.x;
    const bNormY =
      transformB === "flip_v" || transformB === "rot_180"
        ? 1 - hoverNorm.y
        : hoverNorm.y;
    const pxB = imgB
      ? clamp(Math.floor(bNormX * imgB.naturalWidth), 0, imgB.naturalWidth - 1)
      : null;
    const pyB = imgB
      ? clamp(Math.floor(bNormY * imgB.naturalHeight), 0, imgB.naturalHeight - 1)
      : null;
    const rgbA = sampleBufferRgb(leftState.pixelBuffer, hoverNorm.x, hoverNorm.y);
    const rgbB = sampleBufferRgb(rightState.pixelBuffer, bNormX, bNormY);

    let diffVal: number | null = null;
    if (diffComputation) {
      const dx = clamp(
        Math.floor(hoverNorm.x * diffComputation.width),
        0,
        diffComputation.width - 1,
      );
      const dy = clamp(
        Math.floor(hoverNorm.y * diffComputation.height),
        0,
        diffComputation.height - 1,
      );
      diffVal = diffComputation.diffData[dy * diffComputation.width + dx];
    } else if (rgbA && rgbB) {
      diffVal = Math.round(
        (Math.abs(rgbA[0] - rgbB[0]) +
          Math.abs(rgbA[1] - rgbB[1]) +
          Math.abs(rgbA[2] - rgbB[2])) /
          3,
      );
    }

    return {
      normX: hoverNorm.x,
      normY: hoverNorm.y,
      pxA,
      pyA,
      rgbA,
      pxB,
      pyB,
      rgbB,
      diffVal,
    };
  }, [
    showCoords,
    hoverNorm,
    transformB,
    leftState.image,
    leftState.pixelBuffer,
    rightState.image,
    rightState.pixelBuffer,
    diffComputation,
  ]);

  const zoomStep = useCallback((multiplier: number) => {
    setCamera((prev) => ({
      ...prev,
      zoom: clamp(prev.zoom * multiplier, MIN_ZOOM, MAX_ZOOM),
    }));
  }, []);

  const resetView = useCallback(() => {
    setCamera(DEFAULT_CAMERA);
  }, []);

  const resetEnhancements = useCallback(() => {
    setDiffGain(3);
    setGrayscale(false);
    setBrightness(100);
    setContrast(100);
    setFalseColor(false);
    setTransformB("none");
  }, []);

  const pageA = normalizeFindingPage(evidence.page_a, finding, "a");
  const pageB = normalizeFindingPage(evidence.page_b, finding, "b");
  const pageALabel = pageA != null ? formatPageLabel(pageA, language) : null;
  const pageBLabel = pageB != null ? formatPageLabel(pageB, language) : null;

  const panelALabel =
    pageALabel != null
      ? `${copy.panelA} · ${pageALabel}${
          evidence.image_index_a != null
            ? ` · ${copy.imgPrefix(evidence.image_index_a)}`
            : ""
        }`
      : `${copy.panelA}${
          evidence.image_index_a != null
            ? ` · ${copy.imgPrefix(evidence.image_index_a)}`
            : ""
        }`;

  const panelBLabel =
    pageBLabel != null
      ? `${copy.panelB} · ${pageBLabel}${
          evidence.image_index_b != null
            ? ` · ${copy.imgPrefix(evidence.image_index_b)}`
            : ""
        }`
      : `${copy.panelB}${
          evidence.image_index_b != null
            ? ` · ${copy.imgPrefix(evidence.image_index_b)}`
            : ""
        }`;

  const bboxesA = useMemo(
    () =>
      evidence.bbox_a
        ? [{ bbox: evidence.bbox_a, label: copy.regionA, color: "#f87171" }]
        : [],
    [evidence.bbox_a, copy.regionA],
  );
  const bboxesB = useMemo(
    () =>
      evidence.bbox_b
        ? [{ bbox: evidence.bbox_b, label: copy.regionB, color: "#fbbf24" }]
        : [],
    [evidence.bbox_b, copy.regionB],
  );

  const detectorLabel = getDetectorLabel(finding.detector, language);
  const localizedTitle = localizeFindingTitle(finding.title, language);
  const localizedDetail = finding.evidence_summary
    ? localizeFindingDetail(finding.evidence_summary, language)
    : "";
  const localizedLocation = finding.location
    ? localizeLocation(finding.location, language)
    : "";

  const hasAnyArtifact =
    Boolean(evidence.left_artifact) ||
    Boolean(evidence.right_artifact) ||
    Boolean(evidence.overlay_artifact);

  return (
    <Card className="gap-3 border-border bg-card p-3.5 shadow-none">
      <div className="flex flex-wrap items-start justify-between gap-2.5 border-b border-border pb-2.5">
        <div className="flex min-w-[260px] flex-1 flex-col gap-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <CalibrationPill
              original={finding.original_severity}
              finalSeverity={finding.severity}
              language={language}
            />
            <Tooltip>
              <TooltipTrigger asChild>
                <Badge
                  variant="secondary"
                  className="font-medium"
                  title={finding.detector}
                >
                  {detectorLabel}
                </Badge>
              </TooltipTrigger>
              <TooltipContent className="font-mono text-[11px]">
                {finding.detector}
              </TooltipContent>
            </Tooltip>
            <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
              {finding.finding_id}
            </span>
          </div>
          <h3
            className="m-0 font-serif text-[15.5px] leading-snug font-semibold text-foreground"
            title={
              language === "zh" && localizedTitle !== finding.title
                ? finding.title
                : undefined
            }
          >
            {localizedTitle}
          </h3>
          {localizedDetail ? (
            <p
              className="m-0 text-xs leading-relaxed text-muted-foreground"
              title={
                language === "zh" && localizedDetail !== finding.evidence_summary
                  ? finding.evidence_summary
                  : undefined
              }
            >
              {localizedDetail}
            </p>
          ) : null}
        </div>

        {onJumpToPage && (pageA != null || pageB != null) ? (
          <div className="flex flex-none flex-wrap items-center gap-1.5">
            {pageA != null && pageALabel != null ? (
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() => onJumpToPage(pageA)}
                title={copy.jumpToPageTitle(pageALabel)}
              >
                <ExternalLink aria-hidden />
                {copy.jumpToPageA(pageALabel)}
              </Button>
            ) : null}
            {pageB != null && pageBLabel != null ? (
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() => onJumpToPage(pageB)}
                title={copy.jumpToPageTitle(pageBLabel)}
              >
                <ExternalLink aria-hidden />
                {copy.jumpToPageB(pageBLabel)}
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>

      {/* Forensic Telemetry Chips */}
      <div className="flex flex-wrap items-center gap-1.5">
        <TelemetryChip
          label={copy.algorithm}
          value={localizeTechToken(evidence.algorithm, language)}
        />
        {pageALabel != null ? (
          <TelemetryChip
            label={copy.panelA}
            value={`${pageALabel}${
              evidence.image_index_a != null ? ` / #${evidence.image_index_a}` : ""
            }`}
          />
        ) : null}
        {pageBLabel != null ? (
          <TelemetryChip
            label={copy.panelB}
            value={`${pageBLabel}${
              evidence.image_index_b != null ? ` / #${evidence.image_index_b}` : ""
            }`}
          />
        ) : null}
        {evidence.hamming_distance != null ? (
          <TelemetryChip
            label={copy.hamming}
            value={String(evidence.hamming_distance)}
          />
        ) : null}
        {evidence.match_count != null ? (
          <TelemetryChip label={copy.matches} value={String(evidence.match_count)} />
        ) : null}
        {evidence.inlier_count != null ? (
          <TelemetryChip label={copy.inliers} value={String(evidence.inlier_count)} />
        ) : null}
        {evidence.ransac_model ? (
          <TelemetryChip
            label={copy.ransac}
            value={localizeTechToken(evidence.ransac_model, language)}
          />
        ) : null}
      </div>

      {/* Missing-artifact graceful state */}
      {!hasAnyArtifact ? (
        <div className="flex flex-col items-center justify-center gap-2 rounded-md border border-dashed border-input bg-muted/50 px-5 py-7 text-center">
          <AlertTriangle className="size-5 text-sev-medium" aria-hidden />
          <div className="text-[13px] font-semibold text-foreground">
            {copy.missingPairTitle}
          </div>
          <div
            className="max-w-[460px] text-xs text-muted-foreground"
            title={
              language === "zh" &&
              finding.location &&
              localizedLocation !== finding.location
                ? finding.location
                : undefined
            }
          >
            {copy.missingPairHint(
              localizedLocation || copy.missingPairLocationFallback,
            )}
          </div>
        </div>
      ) : (
        <>
          {/* Mode Switcher + Camera Toolbar */}
          <div className="flex flex-wrap items-center justify-between gap-1.5 rounded-md border border-border bg-card px-2 py-1.5">
            {/* 3 Primary Inspection Modes (+ optional backend overlay) */}
            <div
              className="inline-flex flex-wrap items-center gap-0.5 rounded-md border border-border bg-muted p-0.5"
              role="tablist"
              aria-label={copy.inspectionModeAria}
            >
              <Button
                type="button"
                role="tab"
                aria-selected={mode === "side_by_side"}
                variant={mode === "side_by_side" ? "default" : "ghost"}
                size="xs"
                onClick={() => setMode("side_by_side")}
              >
                <Columns2 aria-hidden />
                {copy.modeSideBySide}
              </Button>
              <Button
                type="button"
                role="tab"
                aria-selected={mode === "blink_diff"}
                variant={mode === "blink_diff" ? "default" : "ghost"}
                size="xs"
                onClick={() => setMode("blink_diff")}
              >
                <Layers aria-hidden />
                {copy.modeBlinkDiff}
              </Button>
              <Button
                type="button"
                role="tab"
                aria-selected={mode === "abs_diff"}
                variant={mode === "abs_diff" ? "default" : "ghost"}
                size="xs"
                onClick={() => setMode("abs_diff")}
              >
                <Sparkles aria-hidden />
                {copy.modeAbsDiff}
              </Button>
              {evidence.overlay_artifact ? (
                <Button
                  type="button"
                  role="tab"
                  aria-selected={mode === "overlay"}
                  variant={mode === "overlay" ? "default" : "ghost"}
                  size="xs"
                  onClick={() => setMode("overlay")}
                >
                  {copy.modeOverlay}
                </Button>
              ) : null}
            </div>

            {/* Camera & HUD Controls */}
            <div className="flex flex-wrap items-center gap-1">
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    variant="outline"
                    size="icon-xs"
                    onClick={() => zoomStep(1 / 1.25)}
                    disabled={camera.zoom <= MIN_ZOOM + 0.01}
                    aria-label={copy.zoomOut}
                  >
                    <ZoomOut aria-hidden />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{copy.zoomOut}</TooltipContent>
              </Tooltip>

              <span className="min-w-11 text-center font-mono text-[11.5px] font-semibold text-foreground tabular-nums">
                {camera.zoom.toFixed(2)}×
              </span>

              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    variant="outline"
                    size="icon-xs"
                    onClick={() => zoomStep(1.25)}
                    disabled={camera.zoom >= MAX_ZOOM - 0.01}
                    aria-label={copy.zoomIn}
                  >
                    <ZoomIn aria-hidden />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{copy.zoomIn}</TooltipContent>
              </Tooltip>

              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    onClick={resetView}
                  >
                    <RotateCcw aria-hidden />
                    {copy.resetView}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{copy.resetViewTooltip}</TooltipContent>
              </Tooltip>

              <Separator orientation="vertical" className="mx-0.5 h-4" />

              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    variant={showCoords ? "default" : "outline"}
                    size="xs"
                    aria-pressed={showCoords}
                    onClick={() => setShowCoords((v) => !v)}
                  >
                    <Crosshair aria-hidden />
                    {copy.coords}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{copy.coordsTooltip}</TooltipContent>
              </Tooltip>

              {evidence.bbox_a || evidence.bbox_b ? (
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      type="button"
                      variant={showAnnotations ? "default" : "outline"}
                      size="xs"
                      aria-pressed={showAnnotations}
                      onClick={() => setShowAnnotations((v) => !v)}
                    >
                      {showAnnotations ? <Eye aria-hidden /> : <EyeOff aria-hidden />}
                      {copy.boxes}
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>{copy.boxesTooltip}</TooltipContent>
                </Tooltip>
              ) : null}

              {mode !== "abs_diff" ? (
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      type="button"
                      variant={showFilters ? "default" : "outline"}
                      size="xs"
                      aria-pressed={showFilters}
                      onClick={() => setShowFilters((v) => !v)}
                    >
                      <Sliders aria-hidden />
                      {copy.enhance}
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>{copy.enhanceTooltip}</TooltipContent>
                </Tooltip>
              ) : null}
            </div>
          </div>

          {/* Mode-Specific Control Strip: Blink-Diff */}
          {mode === "blink_diff" ? (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-background px-2.5 py-2 text-xs">
              <div className="flex flex-wrap items-center gap-1.5">
                <Button
                  type="button"
                  variant={blinkPlaying ? "default" : "outline"}
                  size="xs"
                  aria-pressed={blinkPlaying}
                  onClick={() => setBlinkPlaying((p) => !p)}
                  disabled={!bothLoaded}
                >
                  {blinkPlaying ? <Pause aria-hidden /> : <Play aria-hidden />}
                  {blinkPlaying ? copy.pauseBlink : copy.playBlink}
                </Button>
                <div className="inline-flex items-center gap-1">
                  <Button
                    type="button"
                    variant={activeBlinkFrame === "A" ? "default" : "outline"}
                    size="xs"
                    aria-pressed={activeBlinkFrame === "A"}
                    onClick={() => {
                      setBlinkPlaying(false);
                      setBlinkFrame("A");
                    }}
                  >
                    {copy.frameA}
                  </Button>
                  <Button
                    type="button"
                    variant={activeBlinkFrame === "B" ? "default" : "outline"}
                    size="xs"
                    aria-pressed={activeBlinkFrame === "B"}
                    onClick={() => {
                      setBlinkPlaying(false);
                      setBlinkFrame("B");
                    }}
                  >
                    {copy.frameB}
                  </Button>
                </div>
                <label className="ml-1 inline-flex items-center gap-1.5">
                  <span className="text-muted-foreground">{copy.blinkInterval}</span>
                  <input
                    type="range"
                    min={250}
                    max={1200}
                    step={50}
                    value={blinkIntervalMs}
                    onChange={(e) => setBlinkIntervalMs(Number(e.target.value))}
                    className="h-1.5 w-24 cursor-pointer accent-primary"
                    aria-label={copy.blinkIntervalAria}
                  />
                  <span className="min-w-12 font-mono text-[11.5px] text-foreground tabular-nums">
                    {blinkIntervalMs}ms
                  </span>
                </label>
              </div>

              <div className="flex flex-wrap items-center gap-1.5">
                <span className="text-muted-foreground">{copy.alignB}</span>
                <TransformBSelector
                  value={transformB}
                  onChange={setTransformB}
                  language={language}
                />
                <Badge
                  variant={spaceHeld ? "default" : "outline"}
                  className="font-mono text-[10.5px] font-medium"
                >
                  {copy.holdSpaceToFlip}
                </Badge>
              </div>
            </div>
          ) : null}

          {/* Mode-Specific Control Strip: Pixel Abs-Diff / Contrast Boost */}
          {mode === "abs_diff" || showFilters ? (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-background px-2.5 py-2 text-xs">
              <div className="flex flex-wrap items-center gap-x-3 gap-y-1.5">
                {mode === "abs_diff" ? (
                  <label className="inline-flex items-center gap-1.5">
                    <span className="text-muted-foreground">{copy.gain}</span>
                    <input
                      type="range"
                      min={1}
                      max={10}
                      step={0.5}
                      value={diffGain}
                      onChange={(e) => setDiffGain(Number(e.target.value))}
                      className="h-1.5 w-20 cursor-pointer accent-primary"
                      aria-label={copy.gainAria}
                    />
                    <span className="min-w-8 font-mono text-[11.5px] text-foreground tabular-nums">
                      {diffGain.toFixed(1)}×
                    </span>
                  </label>
                ) : null}

                <label className="inline-flex items-center gap-1.5">
                  <span className="text-muted-foreground">{copy.brightness}</span>
                  <input
                    type="range"
                    min={50}
                    max={200}
                    step={5}
                    value={brightness}
                    onChange={(e) => setBrightness(Number(e.target.value))}
                    className="h-1.5 w-20 cursor-pointer accent-primary"
                    aria-label={copy.brightnessAria}
                  />
                  <span className="min-w-9 font-mono text-[11.5px] text-foreground tabular-nums">
                    {brightness}%
                  </span>
                </label>

                <label className="inline-flex items-center gap-1.5">
                  <span className="text-muted-foreground">{copy.contrast}</span>
                  <input
                    type="range"
                    min={50}
                    max={300}
                    step={5}
                    value={contrast}
                    onChange={(e) => setContrast(Number(e.target.value))}
                    className="h-1.5 w-20 cursor-pointer accent-primary"
                    aria-label={copy.contrastAria}
                  />
                  <span className="min-w-9 font-mono text-[11.5px] text-foreground tabular-nums">
                    {contrast}%
                  </span>
                </label>

                <label className="inline-flex cursor-pointer items-center gap-1.5">
                  <Switch
                    size="sm"
                    checked={grayscale}
                    onCheckedChange={setGrayscale}
                    aria-label={copy.grayscale}
                  />
                  <span className="text-foreground">{copy.grayscale}</span>
                </label>

                {mode === "abs_diff" ? (
                  <label className="inline-flex cursor-pointer items-center gap-1.5">
                    <Switch
                      size="sm"
                      checked={falseColor}
                      onCheckedChange={setFalseColor}
                      aria-label={copy.heatmapTint}
                    />
                    <span className="text-foreground">{copy.heatmapTint}</span>
                  </label>
                ) : null}
              </div>

              <div className="flex flex-wrap items-center gap-1.5">
                {mode === "abs_diff" ? (
                  <>
                    <span className="text-muted-foreground">{copy.alignB}</span>
                    <TransformBSelector
                      value={transformB}
                      onChange={setTransformB}
                      language={language}
                    />
                  </>
                ) : null}
                <Button
                  type="button"
                  variant="ghost"
                  size="xs"
                  onClick={resetEnhancements}
                >
                  {copy.resetBoost}
                </Button>
              </div>
            </div>
          ) : null}

          {/* Main Interactive Canvas Stage */}
          {mode === "side_by_side" ? (
            <div className="grid grid-cols-2 gap-2.5">
              <InteractiveViewport
                label={panelALabel}
                accentDotClass="bg-[#f87171]"
                imageState={leftState}
                camera={camera}
                onCameraChange={setCamera}
                hoverNorm={hoverNorm}
                onHoverNormChange={setHoverNorm}
                showCoords={showCoords}
                showAnnotations={showAnnotations}
                bboxes={bboxesA}
                filterCss={filterCss}
                onRetry={() => setRetryNonce((n) => n + 1)}
                height={360}
                language={language}
              />
              <InteractiveViewport
                label={panelBLabel}
                accentDotClass="bg-[#fbbf24]"
                imageState={rightState}
                camera={camera}
                onCameraChange={setCamera}
                hoverNorm={hoverNorm}
                onHoverNormChange={setHoverNorm}
                showCoords={showCoords}
                showAnnotations={showAnnotations}
                bboxes={bboxesB}
                filterCss={filterCss}
                transform={transformB}
                onRetry={() => setRetryNonce((n) => n + 1)}
                height={360}
                language={language}
              />
            </div>
          ) : null}

          {mode === "blink_diff" ? (
            <InteractiveViewport
              label={copy.blinkComparatorShowing(
                activeBlinkFrame === "A" ? panelALabel : panelBLabel,
              )}
              accentDotClass={
                activeBlinkFrame === "A" ? "bg-[#f87171]" : "bg-[#fbbf24]"
              }
              imageState={activeBlinkFrame === "A" ? leftState : rightState}
              camera={camera}
              onCameraChange={setCamera}
              hoverNorm={hoverNorm}
              onHoverNormChange={setHoverNorm}
              showCoords={showCoords}
              showAnnotations={showAnnotations}
              bboxes={activeBlinkFrame === "A" ? bboxesA : bboxesB}
              filterCss={filterCss}
              transform={activeBlinkFrame === "B" ? transformB : "none"}
              cornerBadge={{
                text: copy.frameBadge(
                  activeBlinkFrame,
                  spaceHeld ? "space" : blinkPlaying ? "auto" : "manual",
                ),
                className:
                  "bg-darkroom-surface/92 text-darkroom-foreground border border-darkroom-border",
                dotClassName:
                  activeBlinkFrame === "A" ? "bg-[#f87171]" : "bg-[#fbbf24]",
              }}
              onRetry={() => setRetryNonce((n) => n + 1)}
              height={410}
              language={language}
            />
          ) : null}

          {mode === "abs_diff" ? (
            <div className="flex flex-col gap-2">
              <InteractiveViewport
                label={copy.absDiffLabel(
                  diffGain.toFixed(1),
                  grayscale,
                  falseColor,
                )}
                accentDotClass="bg-foreground-secondary"
                imageState={
                  leftState.status !== "loaded" ? leftState : rightState
                }
                customSourceCanvas={diffComputation?.canvas ?? null}
                camera={camera}
                onCameraChange={setCamera}
                hoverNorm={hoverNorm}
                onHoverNormChange={setHoverNorm}
                showCoords={showCoords}
                showAnnotations={false}
                filterCss="none"
                cornerBadge={
                  diffComputation
                    ? {
                        text: `|A−B| ×${diffGain.toFixed(1)} · MAD ${diffComputation.meanAbsDiff.toFixed(1)}`,
                        className:
                          "bg-darkroom-surface/92 text-darkroom-foreground border border-darkroom-border",
                      }
                    : undefined
                }
                onRetry={() => setRetryNonce((n) => n + 1)}
                height={410}
                language={language}
              />
              {diffComputation ? (
                <div className="flex flex-wrap items-center gap-1.5">
                  <TelemetryChip
                    label={copy.meanAbsDiff}
                    value={`${diffComputation.meanAbsDiff.toFixed(2)} / 255`}
                  />
                  <TelemetryChip
                    label={copy.identicalPixels}
                    value={`${diffComputation.identicalPct.toFixed(1)}%`}
                  />
                  <TelemetryChip
                    label={copy.psnr}
                    value={
                      diffComputation.psnrDb !== null
                        ? `${diffComputation.psnrDb.toFixed(2)} dB`
                        : copy.psnrExact
                    }
                  />
                  <TelemetryChip
                    label={copy.diffGrid}
                    value={`${diffComputation.width}×${diffComputation.height}`}
                  />
                  {diffComputation.resampledBFrom ? (
                    <TelemetryChip
                      label={copy.resampledB}
                      value={`${diffComputation.resampledBFrom.width}×${diffComputation.resampledBFrom.height} → ${diffComputation.width}×${diffComputation.height}`}
                    />
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}

          {mode === "overlay" && evidence.overlay_artifact ? (
            <InteractiveViewport
              label={copy.backendOverlayLabel}
              accentDotClass="bg-foreground-secondary"
              imageState={overlayState}
              camera={camera}
              onCameraChange={setCamera}
              hoverNorm={hoverNorm}
              onHoverNormChange={setHoverNorm}
              showCoords={showCoords}
              showAnnotations={false}
              filterCss={filterCss}
              onRetry={() => setRetryNonce((n) => n + 1)}
              height={410}
              language={language}
            />
          ) : null}

          {/* Live Pixel Coordinate & RGB Telemetry HUD */}
          {showCoords ? (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-muted px-2.5 py-1.5 font-mono text-[11.5px] text-foreground tabular-nums">
              {hoverSample ? (
                <>
                  <span>
                    UV: ({hoverSample.normX.toFixed(3)},{" "}
                    {hoverSample.normY.toFixed(3)})
                  </span>
                  {hoverSample.pxA !== null && hoverSample.pyA !== null ? (
                    <span>
                      A({hoverSample.pxA}, {hoverSample.pyA})
                      {hoverSample.rgbA
                        ? ` RGB(${hoverSample.rgbA.join(",")}) Y=${rgbToLuma(hoverSample.rgbA)}`
                        : ""}
                    </span>
                  ) : null}
                  {hoverSample.pxB !== null && hoverSample.pyB !== null ? (
                    <span>
                      B({hoverSample.pxB}, {hoverSample.pyB})
                      {hoverSample.rgbB
                        ? ` RGB(${hoverSample.rgbB.join(",")}) Y=${rgbToLuma(hoverSample.rgbB)}`
                        : ""}
                    </span>
                  ) : null}
                  {hoverSample.diffVal !== null ? (
                    <span
                      className={cn(
                        "font-bold",
                        hoverSample.diffVal <= 3
                          ? "text-sev-high"
                          : "text-foreground",
                      )}
                    >
                      |Δ|={hoverSample.diffVal}
                    </span>
                  ) : null}
                </>
              ) : (
                <span className="text-muted-foreground">
                  {copy.hoverHintPair(MIN_ZOOM, MAX_ZOOM)}
                </span>
              )}
            </div>
          ) : null}
        </>
      )}
    </Card>
  );
}

function TransformBSelector({
  value,
  onChange,
  language,
}: {
  value: TransformB;
  onChange: (next: TransformB) => void;
  language: UiLanguage;
}): React.JSX.Element {
  const copy = getUiCopy(language).imageInspector;
  return (
    <div className="inline-flex items-center gap-1">
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            type="button"
            variant={value === "none" ? "default" : "outline"}
            size="xs"
            aria-pressed={value === "none"}
            onClick={() => onChange("none")}
            aria-label={copy.orientationOriginal}
          >
            0°
          </Button>
        </TooltipTrigger>
        <TooltipContent>{copy.orientationOriginal}</TooltipContent>
      </Tooltip>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            type="button"
            variant={value === "flip_h" ? "default" : "outline"}
            size="icon-xs"
            aria-pressed={value === "flip_h"}
            onClick={() => onChange(value === "flip_h" ? "none" : "flip_h")}
            aria-label={copy.flipHorizontalTooltip}
          >
            <FlipHorizontal2 aria-hidden />
          </Button>
        </TooltipTrigger>
        <TooltipContent>{copy.flipHorizontalTooltip}</TooltipContent>
      </Tooltip>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            type="button"
            variant={value === "flip_v" ? "default" : "outline"}
            size="icon-xs"
            aria-pressed={value === "flip_v"}
            onClick={() => onChange(value === "flip_v" ? "none" : "flip_v")}
            aria-label={copy.flipVerticalTooltip}
          >
            <FlipVertical2 aria-hidden />
          </Button>
        </TooltipTrigger>
        <TooltipContent>{copy.flipVerticalTooltip}</TooltipContent>
      </Tooltip>
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            type="button"
            variant={value === "rot_180" ? "default" : "outline"}
            size="xs"
            aria-pressed={value === "rot_180"}
            onClick={() => onChange(value === "rot_180" ? "none" : "rot_180")}
            aria-label={copy.rotate180Tooltip}
          >
            <RotateCw aria-hidden />
            180°
          </Button>
        </TooltipTrigger>
        <TooltipContent>{copy.rotate180Tooltip}</TooltipContent>
      </Tooltip>
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* ImageRegionView                                                    */
/* ------------------------------------------------------------------ */

function ImageRegionView({
  api,
  finding,
  evidence,
  onJumpToPage,
  language,
}: {
  api: ManuSiftApiClient;
  finding: CalibratedFinding;
  evidence: ImageRegionEvidence;
  onJumpToPage?: (page: number) => void;
  language: UiLanguage;
}): React.JSX.Element {
  const copy = getUiCopy(language).imageInspector;
  const [camera, setCamera] = useState<CameraState>(DEFAULT_CAMERA);
  const [showCoords, setShowCoords] = useState<boolean>(true);
  const [showRegions, setShowRegions] = useState<boolean>(true);
  const [showHeatmap, setShowHeatmap] = useState<boolean>(true);
  const [heatmapOpacity, setHeatmapOpacity] = useState<number>(0.55);
  const [grayscale, setGrayscale] = useState<boolean>(false);
  const [brightness, setBrightness] = useState<number>(100);
  const [contrast, setContrast] = useState<number>(100);
  const [invert, setInvert] = useState<boolean>(false);
  const [hoverNorm, setHoverNorm] = useState<{ x: number; y: number } | null>(
    null,
  );
  const [retryNonce, setRetryNonce] = useState(0);

  useEffect(() => {
    setCamera(DEFAULT_CAMERA);
    setHoverNorm(null);
    setGrayscale(false);
    setBrightness(100);
    setContrast(100);
    setInvert(false);
    setShowRegions(true);
    setShowHeatmap(true);
    setHeatmapOpacity(0.55);
  }, [finding.finding_id]);

  const artifactState = useLoadedArtifactImage(
    api,
    evidence.artifact,
    retryNonce,
  );
  const heatmapState = useLoadedArtifactImage(
    api,
    evidence.heatmap_artifact,
    retryNonce,
  );

  const regions = evidence.regions ?? [];
  const metricEntries = Object.entries(evidence.metrics ?? {});

  const regionBoxes = useMemo(
    () =>
      regions.map((bbox, idx) => ({
        bbox,
        label: `R${idx + 1}`,
        color: "#f87171",
      })),
    [regions],
  );

  const filterCss = useMemo(
    () => buildFilterString({ grayscale, brightness, contrast, invert }),
    [grayscale, brightness, contrast, invert],
  );

  const hoverReadout = useMemo(() => {
    if (!showCoords || !hoverNorm || !artifactState.image) {
      return null;
    }
    const img = artifactState.image;
    const px = clamp(
      Math.floor(hoverNorm.x * img.naturalWidth),
      0,
      img.naturalWidth - 1,
    );
    const py = clamp(
      Math.floor(hoverNorm.y * img.naturalHeight),
      0,
      img.naturalHeight - 1,
    );
    const rgb = sampleBufferRgb(
      artifactState.pixelBuffer,
      hoverNorm.x,
      hoverNorm.y,
    );
    return { px, py, rgb };
  }, [showCoords, hoverNorm, artifactState.image, artifactState.pixelBuffer]);

  const zoomStep = useCallback((multiplier: number) => {
    setCamera((prev) => ({
      ...prev,
      zoom: clamp(prev.zoom * multiplier, MIN_ZOOM, MAX_ZOOM),
    }));
  }, []);

  const normalizedPage = normalizeFindingPage(evidence.page, finding, "single");
  const normalizedPageLabel =
    normalizedPage != null ? formatPageLabel(normalizedPage, language) : null;
  const localizedSubKind = localizeTechToken(evidence.sub_kind, language);
  const detectorLabel = getDetectorLabel(finding.detector, language);
  const localizedTitle = localizeFindingTitle(finding.title, language);
  const localizedDetail = finding.evidence_summary
    ? localizeFindingDetail(finding.evidence_summary, language)
    : "";
  const localizedLocation = finding.location
    ? localizeLocation(finding.location, language)
    : "";

  const titleLabel =
    normalizedPageLabel != null
      ? `${localizedSubKind} · ${normalizedPageLabel}${
          evidence.image_index != null
            ? ` · ${copy.imgPrefix(evidence.image_index)}`
            : ""
        }`
      : localizedSubKind;

  return (
    <Card className="gap-3 border-border bg-card p-3.5 shadow-none">
      <div className="flex flex-wrap items-start justify-between gap-2.5 border-b border-border pb-2.5">
        <div className="flex min-w-[260px] flex-1 flex-col gap-1">
          <div className="flex flex-wrap items-center gap-1.5">
            <CalibrationPill
              original={finding.original_severity}
              finalSeverity={finding.severity}
              language={language}
            />
            <Tooltip>
              <TooltipTrigger asChild>
                <Badge
                  variant="secondary"
                  className="font-medium"
                  title={finding.detector}
                >
                  {detectorLabel}
                </Badge>
              </TooltipTrigger>
              <TooltipContent className="font-mono text-[11px]">
                {finding.detector}
              </TooltipContent>
            </Tooltip>
            <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
              {finding.finding_id}
            </span>
          </div>
          <h3
            className="m-0 font-serif text-[15.5px] leading-snug font-semibold text-foreground"
            title={
              language === "zh" && localizedTitle !== finding.title
                ? finding.title
                : undefined
            }
          >
            {localizedTitle}
          </h3>
          {localizedDetail ? (
            <p
              className="m-0 text-xs leading-relaxed text-muted-foreground"
              title={
                language === "zh" && localizedDetail !== finding.evidence_summary
                  ? finding.evidence_summary
                  : undefined
              }
            >
              {localizedDetail}
            </p>
          ) : null}
        </div>

        {onJumpToPage && normalizedPage != null && normalizedPageLabel != null ? (
          <Button
            type="button"
            variant="outline"
            size="xs"
            className="flex-none"
            onClick={() => onJumpToPage(normalizedPage)}
            title={copy.jumpToPageTitle(normalizedPageLabel)}
          >
            <ExternalLink aria-hidden />
            {copy.jumpToPage(normalizedPageLabel)}
          </Button>
        ) : null}
      </div>

      {/* Forensic Telemetry & Metrics Strip */}
      <div className="flex flex-wrap items-center gap-1.5">
        <TelemetryChip label={copy.analysis} value={localizedSubKind} />
        {normalizedPageLabel != null ? (
          <TelemetryChip
            label={copy.source}
            value={`${normalizedPageLabel}${
              evidence.image_index != null ? ` / #${evidence.image_index}` : ""
            }`}
          />
        ) : null}
        {regions.length > 0 ? (
          <TelemetryChip
            label={copy.flaggedRegions}
            value={String(regions.length)}
          />
        ) : null}
        {metricEntries.map(([key, val]) => (
          <TelemetryChip
            key={key}
            label={formatMetricLabel(key, language)}
            value={formatMetricValue(key, val)}
          />
        ))}
      </div>

      {/* Missing Artifact State */}
      {!evidence.artifact ? (
        <div className="flex flex-col items-center justify-center gap-2 rounded-md border border-dashed border-input bg-muted/50 px-5 py-7 text-center">
          <AlertTriangle className="size-5 text-sev-medium" aria-hidden />
          <div className="text-[13px] font-semibold text-foreground">
            {copy.missingRegionTitle}
          </div>
          <div
            className="max-w-[460px] text-xs text-muted-foreground"
            title={
              language === "zh" &&
              finding.location &&
              localizedLocation !== finding.location
                ? finding.location
                : undefined
            }
          >
            {copy.missingRegionHint(
              localizedLocation || copy.missingRegionLocationFallback,
              Boolean(onJumpToPage && normalizedPage != null),
            )}
          </div>
        </div>
      ) : (
        <>
          {/* Controls Toolbar */}
          <div className="flex flex-wrap items-center justify-between gap-1.5 rounded-md border border-border bg-muted px-2 py-1.5 text-xs">
            <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5">
              <label className="inline-flex items-center gap-1.5">
                <span className="text-muted-foreground">{copy.brightness}</span>
                <input
                  type="range"
                  min={50}
                  max={200}
                  step={5}
                  value={brightness}
                  onChange={(e) => setBrightness(Number(e.target.value))}
                  className="h-1.5 w-20 cursor-pointer accent-primary"
                  aria-label={copy.brightnessAria}
                />
                <span className="min-w-9 font-mono text-[11.5px] text-foreground tabular-nums">
                  {brightness}%
                </span>
              </label>

              <label className="inline-flex items-center gap-1.5">
                <span className="text-muted-foreground">{copy.contrast}</span>
                <input
                  type="range"
                  min={50}
                  max={300}
                  step={5}
                  value={contrast}
                  onChange={(e) => setContrast(Number(e.target.value))}
                  className="h-1.5 w-20 cursor-pointer accent-primary"
                  aria-label={copy.contrastAria}
                />
                <span className="min-w-9 font-mono text-[11.5px] text-foreground tabular-nums">
                  {contrast}%
                </span>
              </label>

              <label className="inline-flex cursor-pointer items-center gap-1.5">
                <Switch
                  size="sm"
                  checked={grayscale}
                  onCheckedChange={setGrayscale}
                  aria-label={copy.grayscale}
                />
                <span className="text-foreground">{copy.grayShort}</span>
              </label>

              <label className="inline-flex cursor-pointer items-center gap-1.5">
                <Switch
                  size="sm"
                  checked={invert}
                  onCheckedChange={setInvert}
                  aria-label={copy.invertAria}
                />
                <span className="text-foreground">{copy.invert}</span>
              </label>

              {evidence.heatmap_artifact ? (
                <div className="inline-flex items-center gap-1.5">
                  <Button
                    type="button"
                    variant={showHeatmap ? "default" : "outline"}
                    size="xs"
                    aria-pressed={showHeatmap}
                    onClick={() => setShowHeatmap((v) => !v)}
                  >
                    {copy.heatmap}
                  </Button>
                  {showHeatmap ? (
                    <input
                      type="range"
                      min={0}
                      max={1}
                      step={0.05}
                      value={heatmapOpacity}
                      onChange={(e) =>
                        setHeatmapOpacity(Number(e.target.value))
                      }
                      className="h-1.5 w-16 cursor-pointer accent-primary"
                      aria-label={copy.heatmapOpacityAria}
                    />
                  ) : null}
                </div>
              ) : null}
            </div>

            <div className="flex flex-wrap items-center gap-1">
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    variant="outline"
                    size="icon-xs"
                    onClick={() => zoomStep(1 / 1.25)}
                    disabled={camera.zoom <= MIN_ZOOM + 0.01}
                    aria-label={copy.zoomOut}
                  >
                    <ZoomOut aria-hidden />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{copy.zoomOut}</TooltipContent>
              </Tooltip>

              <span className="min-w-11 text-center font-mono text-[11.5px] font-semibold text-foreground tabular-nums">
                {camera.zoom.toFixed(2)}×
              </span>

              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    variant="outline"
                    size="icon-xs"
                    onClick={() => zoomStep(1.25)}
                    disabled={camera.zoom >= MAX_ZOOM - 0.01}
                    aria-label={copy.zoomIn}
                  >
                    <ZoomIn aria-hidden />
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{copy.zoomIn}</TooltipContent>
              </Tooltip>

              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    onClick={() => setCamera(DEFAULT_CAMERA)}
                  >
                    <RotateCcw aria-hidden />
                    {copy.resetView}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{copy.resetViewTooltip}</TooltipContent>
              </Tooltip>

              <Separator orientation="vertical" className="mx-0.5 h-4" />

              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    type="button"
                    variant={showCoords ? "default" : "outline"}
                    size="xs"
                    aria-pressed={showCoords}
                    onClick={() => setShowCoords((v) => !v)}
                  >
                    <Crosshair aria-hidden />
                    {copy.coords}
                  </Button>
                </TooltipTrigger>
                <TooltipContent>{copy.coordsTooltip}</TooltipContent>
              </Tooltip>

              {regions.length > 0 ? (
                <Tooltip>
                  <TooltipTrigger asChild>
                    <Button
                      type="button"
                      variant={showRegions ? "default" : "outline"}
                      size="xs"
                      aria-pressed={showRegions}
                      onClick={() => setShowRegions((v) => !v)}
                    >
                      {showRegions ? <Eye aria-hidden /> : <EyeOff aria-hidden />}
                      {copy.regionsButton(regions.length)}
                    </Button>
                  </TooltipTrigger>
                  <TooltipContent>{copy.boxesTooltip}</TooltipContent>
                </Tooltip>
              ) : null}
            </div>
          </div>

          {/* Interactive Single Canvas */}
          <InteractiveViewport
            label={titleLabel}
            accentDotClass="bg-[#f87171]"
            imageState={artifactState}
            camera={camera}
            onCameraChange={setCamera}
            hoverNorm={hoverNorm}
            onHoverNormChange={setHoverNorm}
            showCoords={showCoords}
            showAnnotations={showRegions}
            bboxes={regionBoxes}
            filterCss={filterCss}
            overlayImage={showHeatmap ? heatmapState.image : null}
            overlayOpacity={heatmapOpacity}
            onRetry={() => setRetryNonce((n) => n + 1)}
            height={420}
            language={language}
          />

          {/* Pixel Coordinate HUD */}
          {showCoords ? (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-border bg-muted px-2.5 py-1.5 font-mono text-[11.5px] text-foreground tabular-nums">
              {hoverReadout ? (
                <>
                  <span>
                    {copy.pixelLabel}: ({hoverReadout.px}, {hoverReadout.py})
                  </span>
                  {hoverReadout.rgb ? (
                    <span>
                      RGB({hoverReadout.rgb.join(", ")}) · {copy.lumaLabel}{" "}
                      {rgbToLuma(hoverReadout.rgb)}
                    </span>
                  ) : null}
                </>
              ) : (
                <span className="text-muted-foreground">
                  {copy.hoverHintSingle(MIN_ZOOM, MAX_ZOOM)}
                </span>
              )}
            </div>
          ) : null}
        </>
      )}
    </Card>
  );
}

/* ------------------------------------------------------------------ */
/* Main Exported Component                                            */
/* ------------------------------------------------------------------ */

export function ImageForensicsCanvas({
  api,
  finding,
  onJumpToPage,
  language = "en",
}: ImageForensicsCanvasProps): React.JSX.Element {
  const copy = getUiCopy(language).imageInspector;
  const fallbackDetectorLabel = getDetectorLabel(finding.detector, language);
  const fallbackTitle = localizeFindingTitle(finding.title, language);
  const fallbackDetail = finding.evidence_summary
    ? localizeFindingDetail(finding.evidence_summary, language)
    : "";

  return (
    <TooltipProvider delayDuration={300}>
      {finding.evidence.kind === "image_pair" ? (
        <ImagePairView
          api={api}
          finding={finding}
          evidence={finding.evidence}
          onJumpToPage={onJumpToPage}
          language={language}
        />
      ) : finding.evidence.kind === "image_region" ? (
        <ImageRegionView
          api={api}
          finding={finding}
          evidence={finding.evidence}
          onJumpToPage={onJumpToPage}
          language={language}
        />
      ) : (
        <Card className="gap-2 border-border bg-card p-3.5 shadow-none">
          <div className="flex flex-wrap items-center gap-1.5">
            <CalibrationPill
              original={finding.original_severity}
              finalSeverity={finding.severity}
              language={language}
            />
            <Tooltip>
              <TooltipTrigger asChild>
                <Badge
                  variant="secondary"
                  className="font-medium"
                  title={finding.detector}
                >
                  {fallbackDetectorLabel}
                </Badge>
              </TooltipTrigger>
              <TooltipContent className="font-mono text-[11px]">
                {finding.detector}
              </TooltipContent>
            </Tooltip>
            <span
              className="font-mono text-xs text-muted-foreground"
              title={finding.evidence.kind}
            >
              {localizeEvidenceKind(finding.evidence.kind, language)}
            </span>
          </div>
          <div
            className="text-[13.5px] font-semibold text-foreground"
            title={
              language === "zh" && fallbackTitle !== finding.title
                ? finding.title
                : undefined
            }
          >
            {fallbackTitle}
          </div>
          <p
            className="m-0 text-xs text-muted-foreground"
            title={
              language === "zh" &&
              fallbackDetail &&
              fallbackDetail !== finding.evidence_summary
                ? finding.evidence_summary
                : undefined
            }
          >
            {fallbackDetail || copy.nonVisualFallback}
          </p>
        </Card>
      )}
    </TooltipProvider>
  );
}

export default ImageForensicsCanvas;
