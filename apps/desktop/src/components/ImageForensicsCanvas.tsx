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
import type { ManuSiftApiClient } from "../lib/api";
import { formatPageLabel, normalizeFindingPage } from "../lib/pages";
import type {
  ArtifactRef,
  BBox,
  CalibratedFinding,
  ImagePairEvidence,
  ImageRegionEvidence,
  Severity,
} from "../lib/types";

export interface ImageForensicsCanvasProps {
  api: ManuSiftApiClient;
  finding: CalibratedFinding;
  onJumpToPage?: (page: number) => void;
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

function formatMetricLabel(key: string): string {
  const known: Record<string, string> = {
    ela_global_std: "ELA Global Std",
    ela_max_local_std: "ELA Max Local Std",
    ghost_strength: "JPEG Ghost Strength",
    anomalous_block_count: "Anomalous Blocks",
    risk_score: "Risk Score",
    threshold: "Threshold",
  };
  if (known[key]) {
    return known[key];
  }
  return key
    .replace(/_/g, " ")
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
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
              reject(new Error(`Failed to decode image artifact (${relPath})`));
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
        });
      })
      .catch((cause: unknown) => {
        if (cancelled) {
          return;
        }
        const message =
          cause instanceof Error ? cause.message : "Failed to load artifact";
        setState({
          status: "error",
          image: null,
          pixelBuffer: null,
          error: message,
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
  ctx.fillStyle = "#161a24";
  ctx.fillRect(0, 0, width, height);
  ctx.fillStyle = "#1c2230";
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
  ctx.fillStyle = "rgba(225, 29, 72, 0.14)";
  ctx.fillRect(x, y, w, h);

  // Dark outer halo for legibility over bright paper scans
  ctx.lineWidth = 3.5;
  ctx.strokeStyle = "rgba(15, 23, 42, 0.85)";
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
  ctx.fillStyle = "rgba(15, 23, 42, 0.88)";
  ctx.fillRect(x, pillY, pillW, pillH);
  ctx.strokeStyle = color;
  ctx.lineWidth = 1;
  ctx.strokeRect(x, pillY, pillW, pillH);
  ctx.fillStyle = "#f8fafc";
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
  ctx.strokeStyle = "rgba(56, 189, 248, 0.85)";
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
  ctx.strokeStyle = "#0284c7";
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

function CalibrationPill({
  original,
  finalSeverity,
}: {
  original: Severity | null | undefined;
  finalSeverity: Severity;
}): React.JSX.Element {
  if (!original) {
    return (
      <span className="ms-badge" data-severity={finalSeverity}>
        {finalSeverity}
      </span>
    );
  }
  const changed = original !== finalSeverity;
  return (
    <span
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 6,
        padding: "2px 8px",
        borderRadius: 999,
        border: "1px solid var(--ms-border)",
        background: "var(--ms-surface-2)",
        fontSize: 11.5,
      }}
      title={
        changed
          ? `Calibrated from ${original} to ${finalSeverity}`
          : `Calibration confirmed ${finalSeverity}`
      }
    >
      <span
        className="ms-mono"
        style={{
          textTransform: "uppercase",
          fontWeight: 600,
          color: "var(--ms-muted)",
          textDecoration: changed ? "line-through" : "none",
        }}
      >
        {original}
      </span>
      <span style={{ color: "var(--ms-faint)" }}>→</span>
      <span className="ms-badge" data-severity={finalSeverity}>
        {finalSeverity}
      </span>
    </span>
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
    <span
      style={{
        display: "inline-flex",
        alignItems: "center",
        gap: 5,
        padding: "3px 8px",
        borderRadius: "var(--ms-radius-sm)",
        border: "1px solid var(--ms-border)",
        background: "var(--ms-bg-raised)",
        fontSize: 12,
        lineHeight: 1.3,
      }}
    >
      <span style={{ color: "var(--ms-muted)", fontWeight: 500 }}>{label}</span>
      <span
        className={mono ? "ms-mono" : undefined}
        style={{ color: "var(--ms-ink)", fontWeight: 600 }}
      >
        {value}
      </span>
    </span>
  );
}

interface InteractiveViewportProps {
  label: string;
  accentColor: string;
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
  cornerBadge?: { text: string; bg: string; color: string };
  onRetry?: () => void;
  height?: number;
}

function InteractiveViewport({
  label,
  accentColor,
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
}: InteractiveViewportProps): React.JSX.Element {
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
    <div
      style={{
        display: "flex",
        flexDirection: "column",
        minWidth: 0,
        border: "1px solid var(--ms-border)",
        borderRadius: "var(--ms-radius-sm)",
        overflow: "hidden",
        background: "#161a24",
      }}
    >
      <div
        style={{
          display: "flex",
          alignItems: "center",
          justifyContent: "space-between",
          gap: 8,
          padding: "5px 10px",
          background: "var(--ms-surface-2)",
          borderBottom: "1px solid var(--ms-border)",
          fontSize: 12,
        }}
      >
        <span
          style={{
            display: "inline-flex",
            alignItems: "center",
            gap: 6,
            fontWeight: 600,
            color: "var(--ms-ink)",
            minWidth: 0,
            overflow: "hidden",
            textOverflow: "ellipsis",
            whiteSpace: "nowrap",
          }}
        >
          <span
            style={{
              width: 8,
              height: 8,
              borderRadius: "50%",
              background: accentColor,
              flex: "none",
            }}
          />
          {label}
        </span>
        {sourceW > 0 && sourceH > 0 ? (
          <span className="ms-mono ms-muted" style={{ fontSize: 11 }}>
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
        style={{
          position: "relative",
          width: "100%",
          height,
          cursor: activeSource ? (dragging ? "grabbing" : "grab") : "default",
          touchAction: "none",
          userSelect: "none",
        }}
      >
        <canvas
          ref={canvasRef}
          style={{
            display: "block",
            width: "100%",
            height: "100%",
          }}
        />

        {cornerBadge ? (
          <div
            className="ms-mono"
            style={{
              position: "absolute",
              top: 10,
              left: 10,
              padding: "3px 9px",
              borderRadius: 999,
              fontSize: 11.5,
              fontWeight: 700,
              letterSpacing: "0.04em",
              background: cornerBadge.bg,
              color: cornerBadge.color,
              boxShadow: "0 2px 8px rgba(0, 0, 0, 0.35)",
              pointerEvents: "none",
            }}
          >
            {cornerBadge.text}
          </div>
        ) : null}

        {!customSourceCanvas && imageState.status === "loading" ? (
          <div
            style={{
              position: "absolute",
              inset: 0,
              display: "flex",
              alignItems: "center",
              justifyContent: "center",
              background: "rgba(18, 22, 31, 0.72)",
              color: "#e2e8f0",
              fontSize: 12.5,
              gap: 8,
            }}
          >
            <RefreshCw size={15} />
            <span>Loading authenticated CAS artifact…</span>
          </div>
        ) : null}

        {!customSourceCanvas && imageState.status === "empty" ? (
          <div
            style={{
              position: "absolute",
              inset: 0,
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              justifyContent: "center",
              padding: 18,
              textAlign: "center",
              color: "#cbd5e1",
              gap: 6,
            }}
          >
            <AlertTriangle size={20} color="#f59e0b" />
            <div style={{ fontWeight: 600, fontSize: 13 }}>
              Artifact image unavailable
            </div>
            <div style={{ fontSize: 12, color: "#94a3b8", maxWidth: 280 }}>
              No extracted CAS raster was attached for this panel. Use the page
              jump control to inspect the rendered PDF page directly.
            </div>
          </div>
        ) : null}

        {!customSourceCanvas && imageState.status === "error" ? (
          <div
            style={{
              position: "absolute",
              inset: 0,
              display: "flex",
              flexDirection: "column",
              alignItems: "center",
              justifyContent: "center",
              padding: 18,
              textAlign: "center",
              color: "#fecaca",
              gap: 8,
              background: "rgba(30, 15, 18, 0.8)",
            }}
          >
            <AlertTriangle size={20} />
            <div style={{ fontWeight: 600, fontSize: 13 }}>
              Failed to load image artifact
            </div>
            <div
              className="ms-mono"
              style={{ fontSize: 11.5, color: "#fda4af", maxWidth: 320 }}
            >
              {imageState.error}
            </div>
            {onRetry ? (
              <button
                type="button"
                className="ms-btn"
                style={{ padding: "4px 10px", fontSize: 12 }}
                onClick={onRetry}
              >
                <RefreshCw size={13} />
                Retry
              </button>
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
}: {
  api: ManuSiftApiClient;
  finding: CalibratedFinding;
  evidence: ImagePairEvidence;
  onJumpToPage?: (page: number) => void;
}): React.JSX.Element {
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

  // Hold Spacebar in Blink-Diff to flip between A and B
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
          "input, textarea, select, button, [contenteditable='true'], [role='button'], [role='textbox']",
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

  const panelALabel =
    pageA != null
      ? `Panel A · ${formatPageLabel(pageA)}${
          evidence.image_index_a != null ? ` · Img #${evidence.image_index_a}` : ""
        }`
      : `Panel A${
          evidence.image_index_a != null ? ` · Img #${evidence.image_index_a}` : ""
        }`;

  const panelBLabel =
    pageB != null
      ? `Panel B · ${formatPageLabel(pageB)}${
          evidence.image_index_b != null ? ` · Img #${evidence.image_index_b}` : ""
        }`
      : `Panel B${
          evidence.image_index_b != null ? ` · Img #${evidence.image_index_b}` : ""
        }`;

  const bboxesA = useMemo(
    () =>
      evidence.bbox_a
        ? [{ bbox: evidence.bbox_a, label: "Region A", color: "#38bdf8" }]
        : [],
    [evidence.bbox_a],
  );
  const bboxesB = useMemo(
    () =>
      evidence.bbox_b
        ? [{ bbox: evidence.bbox_b, label: "Region B", color: "#fb7185" }]
        : [],
    [evidence.bbox_b],
  );

  const hasAnyArtifact =
    Boolean(evidence.left_artifact) ||
    Boolean(evidence.right_artifact) ||
    Boolean(evidence.overlay_artifact);

  return (
    <div
      className="ms-card"
      data-elevation="raised"
      style={{ display: "flex", flexDirection: "column", gap: 12 }}
    >
      {/* Header: Title, Severity Calibration, Page Jump Actions */}
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "flex-start",
          justifyContent: "space-between",
          gap: 10,
          borderBottom: "1px solid var(--ms-border)",
          paddingBottom: 10,
        }}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 260, flex: 1 }}>
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
            <CalibrationPill
              original={finding.original_severity}
              finalSeverity={finding.severity}
            />
            <span className="ms-badge ms-mono">{finding.detector}</span>
            <span className="ms-mono ms-faint" style={{ fontSize: 11.5 }}>
              {finding.finding_id}
            </span>
          </div>
          <h3
            className="ms-serif"
            style={{ margin: 0, fontSize: 16.5, fontWeight: 650, color: "var(--ms-ink)" }}
          >
            {finding.title}
          </h3>
          {finding.evidence_summary ? (
            <p style={{ margin: 0, fontSize: 12.5, color: "var(--ms-ink-2)" }}>
              {finding.evidence_summary}
            </p>
          ) : null}
        </div>

        <div style={{ display: "flex", flexWrap: "wrap", gap: 6, flex: "none" }}>
          {onJumpToPage && pageA != null ? (
            <button
              type="button"
              className="ms-btn"
              style={{ padding: "5px 10px", fontSize: 12 }}
              onClick={() => onJumpToPage(pageA)}
              title={`Jump to ${formatPageLabel(pageA)}`}
            >
              <ExternalLink size={13} />
              Jump to Page A ({formatPageLabel(pageA)})
            </button>
          ) : null}
          {onJumpToPage && pageB != null ? (
            <button
              type="button"
              className="ms-btn"
              style={{ padding: "5px 10px", fontSize: 12 }}
              onClick={() => onJumpToPage(pageB)}
              title={`Jump to ${formatPageLabel(pageB)}`}
            >
              <ExternalLink size={13} />
              Jump to Page B ({formatPageLabel(pageB)})
            </button>
          ) : null}
        </div>
      </div>

      {/* Forensic Telemetry Chips */}
      <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
        <TelemetryChip label="Algorithm" value={evidence.algorithm} />
        {pageA != null ? (
          <TelemetryChip
            label="Panel A"
            value={`${formatPageLabel(pageA)}${
              evidence.image_index_a != null ? ` / #${evidence.image_index_a}` : ""
            }`}
          />
        ) : null}
        {pageB != null ? (
          <TelemetryChip
            label="Panel B"
            value={`${formatPageLabel(pageB)}${
              evidence.image_index_b != null ? ` / #${evidence.image_index_b}` : ""
            }`}
          />
        ) : null}
        {evidence.hamming_distance != null ? (
          <TelemetryChip
            label="Hamming"
            value={String(evidence.hamming_distance)}
          />
        ) : null}
        {evidence.match_count != null ? (
          <TelemetryChip label="Matches" value={String(evidence.match_count)} />
        ) : null}
        {evidence.inlier_count != null ? (
          <TelemetryChip label="Inliers" value={String(evidence.inlier_count)} />
        ) : null}
        {evidence.ransac_model ? (
          <TelemetryChip label="RANSAC" value={evidence.ransac_model} />
        ) : null}
      </div>

      {/* Missing-artifact graceful state */}
      {!hasAnyArtifact ? (
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            gap: 8,
            padding: "28px 20px",
            borderRadius: "var(--ms-radius-sm)",
            border: "1px dashed var(--ms-border-strong)",
            background: "var(--ms-surface-2)",
            textAlign: "center",
          }}
        >
          <AlertTriangle size={22} color="var(--sev-medium)" />
          <div style={{ fontWeight: 600, color: "var(--ms-ink)" }}>
            Extracted image pair artifacts not attached
          </div>
          <div style={{ fontSize: 12.5, color: "var(--ms-muted)", maxWidth: 460 }}>
            This finding references{" "}
            <span className="ms-mono">{finding.location || "image pair"}</span>{" "}
            without cached CAS raster blobs. Use the page jump buttons above to
            inspect the source PDF pages directly.
          </div>
        </div>
      ) : (
        <>
          {/* Mode Switcher + Camera Toolbar */}
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
              padding: "7px 10px",
              borderRadius: "var(--ms-radius-sm)",
              border: "1px solid var(--ms-border)",
              background: "var(--ms-surface-2)",
            }}
          >
            {/* 3 Primary Inspection Modes (+ optional backend overlay) */}
            <div style={{ display: "flex", flexWrap: "wrap", gap: 4 }} role="tablist" aria-label="Inspection mode">
              <button
                type="button"
                role="tab"
                aria-selected={mode === "side_by_side"}
                className={`ms-btn ${mode === "side_by_side" ? "ms-btn--primary" : ""}`}
                style={{ padding: "5px 10px", fontSize: 12 }}
                onClick={() => setMode("side_by_side")}
              >
                <Columns2 size={14} />
                Side-by-Side Sync
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={mode === "blink_diff"}
                className={`ms-btn ${mode === "blink_diff" ? "ms-btn--primary" : ""}`}
                style={{ padding: "5px 10px", fontSize: 12 }}
                onClick={() => setMode("blink_diff")}
              >
                <Layers size={14} />
                Blink-Diff
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={mode === "abs_diff"}
                className={`ms-btn ${mode === "abs_diff" ? "ms-btn--primary" : ""}`}
                style={{ padding: "5px 10px", fontSize: 12 }}
                onClick={() => setMode("abs_diff")}
              >
                <Sparkles size={14} />
                Pixel |A−B| Diff
              </button>
              {evidence.overlay_artifact ? (
                <button
                  type="button"
                  role="tab"
                  aria-selected={mode === "overlay"}
                  className={`ms-btn ${mode === "overlay" ? "ms-btn--primary" : ""}`}
                  style={{ padding: "5px 10px", fontSize: 12 }}
                  onClick={() => setMode("overlay")}
                >
                  Match Overlay
                </button>
              ) : null}
            </div>

            {/* Camera & HUD Controls */}
            <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 4 }}>
              <button
                type="button"
                className="ms-btn"
                style={{ padding: "4px 8px", fontSize: 12 }}
                onClick={() => zoomStep(1 / 1.25)}
                disabled={camera.zoom <= MIN_ZOOM + 0.01}
                title="Zoom out"
                aria-label="Zoom out"
              >
                <ZoomOut size={14} />
              </button>
              <span
                className="ms-mono"
                style={{
                  minWidth: 48,
                  textAlign: "center",
                  fontSize: 12,
                  fontWeight: 600,
                }}
              >
                {camera.zoom.toFixed(2)}×
              </span>
              <button
                type="button"
                className="ms-btn"
                style={{ padding: "4px 8px", fontSize: 12 }}
                onClick={() => zoomStep(1.25)}
                disabled={camera.zoom >= MAX_ZOOM - 0.01}
                title="Zoom in"
                aria-label="Zoom in"
              >
                <ZoomIn size={14} />
              </button>
              <button
                type="button"
                className="ms-btn"
                style={{ padding: "4px 9px", fontSize: 12 }}
                onClick={resetView}
                title="Reset zoom and pan"
              >
                <RotateCcw size={13} />
                Reset View
              </button>
              <button
                type="button"
                className={`ms-btn ${showCoords ? "ms-btn--primary" : ""}`}
                style={{ padding: "4px 9px", fontSize: 12 }}
                onClick={() => setShowCoords((v) => !v)}
                title="Toggle pixel coordinate & RGB readout"
              >
                <Crosshair size={13} />
                Coords
              </button>
              {evidence.bbox_a || evidence.bbox_b ? (
                <button
                  type="button"
                  className={`ms-btn ${showAnnotations ? "ms-btn--primary" : ""}`}
                  style={{ padding: "4px 9px", fontSize: 12 }}
                  onClick={() => setShowAnnotations((v) => !v)}
                  title="Toggle bounding boxes"
                >
                  {showAnnotations ? <Eye size={13} /> : <EyeOff size={13} />}
                  Boxes
                </button>
              ) : null}
              {mode !== "abs_diff" ? (
                <button
                  type="button"
                  className={`ms-btn ${showFilters ? "ms-btn--primary" : ""}`}
                  style={{ padding: "4px 9px", fontSize: 12 }}
                  onClick={() => setShowFilters((v) => !v)}
                  title="Toggle contrast/brightness/grayscale boost"
                >
                  <Sliders size={13} />
                  Enhance
                </button>
              ) : null}
            </div>
          </div>

          {/* Mode-Specific Control Strip: Blink-Diff */}
          {mode === "blink_diff" ? (
            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 10,
                padding: "8px 12px",
                borderRadius: "var(--ms-radius-sm)",
                border: "1px solid var(--ms-border)",
                background: "var(--ms-bg-raised)",
                fontSize: 12,
              }}
            >
              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
                <button
                  type="button"
                  className={`ms-btn ${blinkPlaying ? "ms-btn--primary" : ""}`}
                  style={{ padding: "4px 10px", fontSize: 12 }}
                  onClick={() => setBlinkPlaying((p) => !p)}
                  disabled={!bothLoaded}
                >
                  {blinkPlaying ? <Pause size={13} /> : <Play size={13} />}
                  {blinkPlaying ? "Pause Blink" : "Play Blink"}
                </button>
                <div style={{ display: "inline-flex", gap: 4 }}>
                  <button
                    type="button"
                    className={`ms-btn ${activeBlinkFrame === "A" ? "ms-btn--primary" : ""}`}
                    style={{ padding: "4px 10px", fontSize: 12 }}
                    onClick={() => {
                      setBlinkPlaying(false);
                      setBlinkFrame("A");
                    }}
                  >
                    Frame A
                  </button>
                  <button
                    type="button"
                    className={`ms-btn ${activeBlinkFrame === "B" ? "ms-btn--primary" : ""}`}
                    style={{ padding: "4px 10px", fontSize: 12 }}
                    onClick={() => {
                      setBlinkPlaying(false);
                      setBlinkFrame("B");
                    }}
                  >
                    Frame B
                  </button>
                </div>
                <label
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 6,
                    marginLeft: 6,
                  }}
                >
                  <span className="ms-muted">Interval</span>
                  <input
                    type="range"
                    min={250}
                    max={1200}
                    step={50}
                    value={blinkIntervalMs}
                    onChange={(e) => setBlinkIntervalMs(Number(e.target.value))}
                    style={{ width: 110 }}
                    aria-label="Blink interval in milliseconds"
                  />
                  <span className="ms-mono" style={{ minWidth: 52 }}>
                    {blinkIntervalMs}ms
                  </span>
                </label>
              </div>

              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
                <span className="ms-muted">Align B:</span>
                <TransformBSelector
                  value={transformB}
                  onChange={setTransformB}
                />
                <span
                  className="ms-mono"
                  style={{
                    padding: "2px 7px",
                    borderRadius: "var(--ms-radius-sm)",
                    border: "1px solid var(--ms-border)",
                    background: spaceHeld
                      ? "var(--ms-accent)"
                      : "var(--ms-surface-2)",
                    color: spaceHeld ? "var(--ms-accent-ink)" : "var(--ms-muted)",
                    fontSize: 11,
                  }}
                >
                  Hold Space to flip
                </span>
              </div>
            </div>
          ) : null}

          {/* Mode-Specific Control Strip: Pixel Abs-Diff / Contrast Boost */}
          {mode === "abs_diff" || showFilters ? (
            <div
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 10,
                padding: "8px 12px",
                borderRadius: "var(--ms-radius-sm)",
                border: "1px solid var(--ms-border)",
                background: "var(--ms-bg-raised)",
                fontSize: 12,
              }}
            >
              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 12 }}>
                {mode === "abs_diff" ? (
                  <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                    <span className="ms-muted">Gain</span>
                    <input
                      type="range"
                      min={1}
                      max={10}
                      step={0.5}
                      value={diffGain}
                      onChange={(e) => setDiffGain(Number(e.target.value))}
                      style={{ width: 96 }}
                      aria-label="Pixel difference gain"
                    />
                    <span className="ms-mono" style={{ minWidth: 34 }}>
                      {diffGain.toFixed(1)}×
                    </span>
                  </label>
                ) : null}

                <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <span className="ms-muted">Brightness</span>
                  <input
                    type="range"
                    min={50}
                    max={200}
                    step={5}
                    value={brightness}
                    onChange={(e) => setBrightness(Number(e.target.value))}
                    style={{ width: 88 }}
                    aria-label="Brightness boost"
                  />
                  <span className="ms-mono" style={{ minWidth: 38 }}>
                    {brightness}%
                  </span>
                </label>

                <label style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <span className="ms-muted">Contrast</span>
                  <input
                    type="range"
                    min={50}
                    max={300}
                    step={5}
                    value={contrast}
                    onChange={(e) => setContrast(Number(e.target.value))}
                    style={{ width: 88 }}
                    aria-label="Contrast boost"
                  />
                  <span className="ms-mono" style={{ minWidth: 38 }}>
                    {contrast}%
                  </span>
                </label>

                <label
                  style={{
                    display: "inline-flex",
                    alignItems: "center",
                    gap: 5,
                    cursor: "pointer",
                  }}
                >
                  <input
                    type="checkbox"
                    checked={grayscale}
                    onChange={(e) => setGrayscale(e.target.checked)}
                  />
                  <span>Grayscale</span>
                </label>

                {mode === "abs_diff" ? (
                  <label
                    style={{
                      display: "inline-flex",
                      alignItems: "center",
                      gap: 5,
                      cursor: "pointer",
                    }}
                  >
                    <input
                      type="checkbox"
                      checked={falseColor}
                      onChange={(e) => setFalseColor(e.target.checked)}
                    />
                    <span>Heatmap Tint</span>
                  </label>
                ) : null}
              </div>

              <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 6 }}>
                {mode === "abs_diff" ? (
                  <>
                    <span className="ms-muted">Align B:</span>
                    <TransformBSelector
                      value={transformB}
                      onChange={setTransformB}
                    />
                  </>
                ) : null}
                <button
                  type="button"
                  className="ms-btn ms-btn--ghost"
                  style={{ padding: "3px 8px", fontSize: 11.5 }}
                  onClick={resetEnhancements}
                >
                  Reset Boost
                </button>
              </div>
            </div>
          ) : null}

          {/* Main Interactive Canvas Stage */}
          {mode === "side_by_side" ? (
            <div
              style={{
                display: "grid",
                gridTemplateColumns: "repeat(2, minmax(0, 1fr))",
                gap: 10,
              }}
            >
              <InteractiveViewport
                label={panelALabel}
                accentColor="#38bdf8"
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
              />
              <InteractiveViewport
                label={panelBLabel}
                accentColor="#fb7185"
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
              />
            </div>
          ) : null}

          {mode === "blink_diff" ? (
            <InteractiveViewport
              label={
                activeBlinkFrame === "A"
                  ? `Blink Comparator — Showing ${panelALabel}`
                  : `Blink Comparator — Showing ${panelBLabel}`
              }
              accentColor={activeBlinkFrame === "A" ? "#38bdf8" : "#fb7185"}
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
                text: `FRAME ${activeBlinkFrame}${
                  spaceHeld ? " (SPACE)" : blinkPlaying ? " · AUTO" : " · MANUAL"
                }`,
                bg:
                  activeBlinkFrame === "A"
                    ? "rgba(23, 85, 122, 0.92)"
                    : "rgba(180, 35, 24, 0.92)",
                color: "#ffffff",
              }}
              onRetry={() => setRetryNonce((n) => n + 1)}
              height={410}
            />
          ) : null}

          {mode === "abs_diff" ? (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              <InteractiveViewport
                label={`Pixel Abs-Diff |A − B| × ${diffGain.toFixed(1)}${
                  grayscale ? " (Grayscale)" : ""
                }${falseColor ? " (Heatmap)" : ""}`}
                accentColor="#f59e0b"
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
                        bg: "rgba(15, 23, 42, 0.9)",
                        color: "#fbbf24",
                      }
                    : undefined
                }
                onRetry={() => setRetryNonce((n) => n + 1)}
                height={410}
              />
              {diffComputation ? (
                <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
                  <TelemetryChip
                    label="Mean |A−B|"
                    value={`${diffComputation.meanAbsDiff.toFixed(2)} / 255`}
                  />
                  <TelemetryChip
                    label="Identical Pixels (Δ≤2)"
                    value={`${diffComputation.identicalPct.toFixed(1)}%`}
                  />
                  <TelemetryChip
                    label="PSNR"
                    value={
                      diffComputation.psnrDb !== null
                        ? `${diffComputation.psnrDb.toFixed(2)} dB`
                        : "∞ dB (exact)"
                    }
                  />
                  <TelemetryChip
                    label="Diff Grid"
                    value={`${diffComputation.width}×${diffComputation.height}`}
                  />
                  {diffComputation.resampledBFrom ? (
                    <TelemetryChip
                      label="Resampled B"
                      value={`${diffComputation.resampledBFrom.width}×${diffComputation.resampledBFrom.height} → ${diffComputation.width}×${diffComputation.height}`}
                    />
                  ) : null}
                </div>
              ) : null}
            </div>
          ) : null}

          {mode === "overlay" && evidence.overlay_artifact ? (
            <InteractiveViewport
              label="Backend Match Overlay Artifact"
              accentColor="#a855f7"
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
            />
          ) : null}

          {/* Live Pixel Coordinate & RGB Telemetry HUD */}
          {showCoords ? (
            <div
              className="ms-mono"
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 10,
                padding: "6px 10px",
                borderRadius: "var(--ms-radius-sm)",
                border: "1px solid var(--ms-border)",
                background: "var(--ms-surface-2)",
                fontSize: 11.5,
                color: "var(--ms-ink-2)",
              }}
            >
              {hoverSample ? (
                <>
                  <span>
                    UV: ({hoverSample.normX.toFixed(3)}, {hoverSample.normY.toFixed(3)})
                  </span>
                  {hoverSample.pxA !== null && hoverSample.pyA !== null ? (
                    <span>
                      A({hoverSample.pxA}, {hoverSample.pyA})
                      {hoverSample.rgbA
                        ? ` rgb(${hoverSample.rgbA.join(",")}) Y=${rgbToLuma(hoverSample.rgbA)}`
                        : ""}
                    </span>
                  ) : null}
                  {hoverSample.pxB !== null && hoverSample.pyB !== null ? (
                    <span>
                      B({hoverSample.pxB}, {hoverSample.pyB})
                      {hoverSample.rgbB
                        ? ` rgb(${hoverSample.rgbB.join(",")}) Y=${rgbToLuma(hoverSample.rgbB)}`
                        : ""}
                    </span>
                  ) : null}
                  {hoverSample.diffVal !== null ? (
                    <span
                      style={{
                        fontWeight: 700,
                        color:
                          hoverSample.diffVal <= 3
                            ? "var(--sev-high)"
                            : "var(--ms-ink)",
                      }}
                    >
                      |Δ|={hoverSample.diffVal}
                    </span>
                  ) : null}
                </>
              ) : (
                <span className="ms-muted">
                  Hover over canvas for synced pixel coordinates &amp; RGB
                  readout · Scroll to zoom ({MIN_ZOOM}×–{MAX_ZOOM}×) · Drag to
                  pan
                </span>
              )}
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}

function TransformBSelector({
  value,
  onChange,
}: {
  value: TransformB;
  onChange: (next: TransformB) => void;
}): React.JSX.Element {
  return (
    <div style={{ display: "inline-flex", gap: 3 }}>
      <button
        type="button"
        className={`ms-btn ${value === "none" ? "ms-btn--primary" : ""}`}
        style={{ padding: "3px 7px", fontSize: 11.5 }}
        onClick={() => onChange("none")}
        title="Original orientation"
      >
        0°
      </button>
      <button
        type="button"
        className={`ms-btn ${value === "flip_h" ? "ms-btn--primary" : ""}`}
        style={{ padding: "3px 7px", fontSize: 11.5 }}
        onClick={() => onChange(value === "flip_h" ? "none" : "flip_h")}
        title="Flip Panel B horizontally"
        aria-label="Flip Panel B horizontally"
      >
        <FlipHorizontal2 size={13} />
      </button>
      <button
        type="button"
        className={`ms-btn ${value === "flip_v" ? "ms-btn--primary" : ""}`}
        style={{ padding: "3px 7px", fontSize: 11.5 }}
        onClick={() => onChange(value === "flip_v" ? "none" : "flip_v")}
        title="Flip Panel B vertically"
        aria-label="Flip Panel B vertically"
      >
        <FlipVertical2 size={13} />
      </button>
      <button
        type="button"
        className={`ms-btn ${value === "rot_180" ? "ms-btn--primary" : ""}`}
        style={{ padding: "3px 7px", fontSize: 11.5 }}
        onClick={() => onChange(value === "rot_180" ? "none" : "rot_180")}
        title="Rotate Panel B 180°"
        aria-label="Rotate Panel B 180 degrees"
      >
        <RotateCw size={13} />
        180°
      </button>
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
}: {
  api: ManuSiftApiClient;
  finding: CalibratedFinding;
  evidence: ImageRegionEvidence;
  onJumpToPage?: (page: number) => void;
}): React.JSX.Element {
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
        color: "#f43f5e",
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

  const titleLabel =
    normalizedPage != null
      ? `${evidence.sub_kind} · ${formatPageLabel(normalizedPage)}${
          evidence.image_index != null ? ` · Img #${evidence.image_index}` : ""
        }`
      : evidence.sub_kind;

  return (
    <div
      className="ms-card"
      data-elevation="raised"
      style={{ display: "flex", flexDirection: "column", gap: 12 }}
    >
      {/* Header */}
      <div
        style={{
          display: "flex",
          flexWrap: "wrap",
          alignItems: "flex-start",
          justifyContent: "space-between",
          gap: 10,
          borderBottom: "1px solid var(--ms-border)",
          paddingBottom: 10,
        }}
      >
        <div style={{ display: "flex", flexDirection: "column", gap: 4, minWidth: 260, flex: 1 }}>
          <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
            <CalibrationPill
              original={finding.original_severity}
              finalSeverity={finding.severity}
            />
            <span className="ms-badge ms-mono">{finding.detector}</span>
            <span className="ms-mono ms-faint" style={{ fontSize: 11.5 }}>
              {finding.finding_id}
            </span>
          </div>
          <h3
            className="ms-serif"
            style={{ margin: 0, fontSize: 16.5, fontWeight: 650, color: "var(--ms-ink)" }}
          >
            {finding.title}
          </h3>
          {finding.evidence_summary ? (
            <p style={{ margin: 0, fontSize: 12.5, color: "var(--ms-ink-2)" }}>
              {finding.evidence_summary}
            </p>
          ) : null}
        </div>

        {onJumpToPage && normalizedPage != null ? (
          <button
            type="button"
            className="ms-btn"
            style={{ padding: "5px 10px", fontSize: 12, flex: "none" }}
            onClick={() => onJumpToPage(normalizedPage)}
          >
            <ExternalLink size={13} />
            Jump to {formatPageLabel(normalizedPage)}
          </button>
        ) : null}
      </div>

      {/* Forensic Telemetry & Metrics Strip */}
      <div style={{ display: "flex", flexWrap: "wrap", gap: 6 }}>
        <TelemetryChip label="Analysis" value={evidence.sub_kind} />
        {normalizedPage != null ? (
          <TelemetryChip
            label="Source"
            value={`${formatPageLabel(normalizedPage)}${
              evidence.image_index != null ? ` / #${evidence.image_index}` : ""
            }`}
          />
        ) : null}
        {regions.length > 0 ? (
          <TelemetryChip label="Flagged Regions" value={String(regions.length)} />
        ) : null}
        {metricEntries.map(([key, val]) => (
          <TelemetryChip
            key={key}
            label={formatMetricLabel(key)}
            value={formatMetricValue(key, val)}
          />
        ))}
      </div>

      {/* Missing Artifact State */}
      {!evidence.artifact ? (
        <div
          style={{
            display: "flex",
            flexDirection: "column",
            alignItems: "center",
            justifyContent: "center",
            gap: 8,
            padding: "28px 20px",
            borderRadius: "var(--ms-radius-sm)",
            border: "1px dashed var(--ms-border-strong)",
            background: "var(--ms-surface-2)",
            textAlign: "center",
          }}
        >
          <AlertTriangle size={22} color="var(--sev-medium)" />
          <div style={{ fontWeight: 600, color: "var(--ms-ink)" }}>
            Extracted figure artifact not attached
          </div>
          <div style={{ fontSize: 12.5, color: "var(--ms-muted)", maxWidth: 460 }}>
            Forensic metrics above were computed for{" "}
            <span className="ms-mono">{finding.location || "this figure"}</span>.
            {onJumpToPage && normalizedPage != null
              ? " Use Jump to Page to inspect the rendered PDF page."
              : ""}
          </div>
        </div>
      ) : (
        <>
          {/* Controls Toolbar */}
          <div
            style={{
              display: "flex",
              flexWrap: "wrap",
              alignItems: "center",
              justifyContent: "space-between",
              gap: 8,
              padding: "7px 10px",
              borderRadius: "var(--ms-radius-sm)",
              border: "1px solid var(--ms-border)",
              background: "var(--ms-surface-2)",
              fontSize: 12,
            }}
          >
            <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 8 }}>
              <label style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                <span className="ms-muted">Brightness</span>
                <input
                  type="range"
                  min={50}
                  max={200}
                  step={5}
                  value={brightness}
                  onChange={(e) => setBrightness(Number(e.target.value))}
                  style={{ width: 80 }}
                />
                <span className="ms-mono" style={{ minWidth: 36 }}>
                  {brightness}%
                </span>
              </label>

              <label style={{ display: "inline-flex", alignItems: "center", gap: 5 }}>
                <span className="ms-muted">Contrast</span>
                <input
                  type="range"
                  min={50}
                  max={300}
                  step={5}
                  value={contrast}
                  onChange={(e) => setContrast(Number(e.target.value))}
                  style={{ width: 80 }}
                />
                <span className="ms-mono" style={{ minWidth: 36 }}>
                  {contrast}%
                </span>
              </label>

              <label style={{ display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={grayscale}
                  onChange={(e) => setGrayscale(e.target.checked)}
                />
                <span>Gray</span>
              </label>

              <label style={{ display: "inline-flex", alignItems: "center", gap: 4, cursor: "pointer" }}>
                <input
                  type="checkbox"
                  checked={invert}
                  onChange={(e) => setInvert(e.target.checked)}
                />
                <span>Invert</span>
              </label>

              {evidence.heatmap_artifact ? (
                <div style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                  <button
                    type="button"
                    className={`ms-btn ${showHeatmap ? "ms-btn--primary" : ""}`}
                    style={{ padding: "3px 8px", fontSize: 11.5 }}
                    onClick={() => setShowHeatmap((v) => !v)}
                  >
                    Heatmap
                  </button>
                  {showHeatmap ? (
                    <input
                      type="range"
                      min={0}
                      max={1}
                      step={0.05}
                      value={heatmapOpacity}
                      onChange={(e) => setHeatmapOpacity(Number(e.target.value))}
                      style={{ width: 72 }}
                      aria-label="Heatmap overlay opacity"
                    />
                  ) : null}
                </div>
              ) : null}
            </div>

            <div style={{ display: "flex", flexWrap: "wrap", alignItems: "center", gap: 4 }}>
              <button
                type="button"
                className="ms-btn"
                style={{ padding: "4px 8px", fontSize: 12 }}
                onClick={() => zoomStep(1 / 1.25)}
                disabled={camera.zoom <= MIN_ZOOM + 0.01}
                aria-label="Zoom out"
              >
                <ZoomOut size={14} />
              </button>
              <span className="ms-mono" style={{ minWidth: 46, textAlign: "center", fontWeight: 600 }}>
                {camera.zoom.toFixed(2)}×
              </span>
              <button
                type="button"
                className="ms-btn"
                style={{ padding: "4px 8px", fontSize: 12 }}
                onClick={() => zoomStep(1.25)}
                disabled={camera.zoom >= MAX_ZOOM - 0.01}
                aria-label="Zoom in"
              >
                <ZoomIn size={14} />
              </button>
              <button
                type="button"
                className="ms-btn"
                style={{ padding: "4px 8px", fontSize: 12 }}
                onClick={() => setCamera(DEFAULT_CAMERA)}
              >
                <RotateCcw size={13} />
                Reset View
              </button>
              <button
                type="button"
                className={`ms-btn ${showCoords ? "ms-btn--primary" : ""}`}
                style={{ padding: "4px 8px", fontSize: 12 }}
                onClick={() => setShowCoords((v) => !v)}
              >
                <Crosshair size={13} />
                Coords
              </button>
              {regions.length > 0 ? (
                <button
                  type="button"
                  className={`ms-btn ${showRegions ? "ms-btn--primary" : ""}`}
                  style={{ padding: "4px 8px", fontSize: 12 }}
                  onClick={() => setShowRegions((v) => !v)}
                >
                  {showRegions ? <Eye size={13} /> : <EyeOff size={13} />}
                  Regions ({regions.length})
                </button>
              ) : null}
            </div>
          </div>

          {/* Interactive Single Canvas */}
          <InteractiveViewport
            label={titleLabel}
            accentColor="#f43f5e"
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
          />

          {/* Pixel Coordinate HUD */}
          {showCoords ? (
            <div
              className="ms-mono"
              style={{
                display: "flex",
                flexWrap: "wrap",
                alignItems: "center",
                justifyContent: "space-between",
                gap: 10,
                padding: "6px 10px",
                borderRadius: "var(--ms-radius-sm)",
                border: "1px solid var(--ms-border)",
                background: "var(--ms-surface-2)",
                fontSize: 11.5,
                color: "var(--ms-ink-2)",
              }}
            >
              {hoverReadout ? (
                <>
                  <span>
                    Pixel: ({hoverReadout.px}, {hoverReadout.py})
                  </span>
                  {hoverReadout.rgb ? (
                    <span>
                      RGB({hoverReadout.rgb.join(", ")}) · Luma{" "}
                      {rgbToLuma(hoverReadout.rgb)}
                    </span>
                  ) : null}
                </>
              ) : (
                <span className="ms-muted">
                  Hover over image for pixel coordinates &amp; RGB · Scroll to
                  zoom ({MIN_ZOOM}×–{MAX_ZOOM}×) · Drag to pan
                </span>
              )}
            </div>
          ) : null}
        </>
      )}
    </div>
  );
}

/* ------------------------------------------------------------------ */
/* Main Exported Component                                            */
/* ------------------------------------------------------------------ */

export function ImageForensicsCanvas({
  api,
  finding,
  onJumpToPage,
}: ImageForensicsCanvasProps): React.JSX.Element {
  if (finding.evidence.kind === "image_pair") {
    return (
      <ImagePairView
        api={api}
        finding={finding}
        evidence={finding.evidence}
        onJumpToPage={onJumpToPage}
      />
    );
  }

  if (finding.evidence.kind === "image_region") {
    return (
      <ImageRegionView
        api={api}
        finding={finding}
        evidence={finding.evidence}
        onJumpToPage={onJumpToPage}
      />
    );
  }

  return (
    <div
      className="ms-card"
      data-elevation="raised"
      style={{ display: "flex", flexDirection: "column", gap: 8 }}
    >
      <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
        <CalibrationPill
          original={finding.original_severity}
          finalSeverity={finding.severity}
        />
        <span className="ms-badge ms-mono">{finding.detector}</span>
        <span className="ms-mono ms-muted" style={{ fontSize: 12 }}>
          evidence.kind = {finding.evidence.kind}
        </span>
      </div>
      <div style={{ fontWeight: 600 }}>{finding.title}</div>
      <p className="ms-muted" style={{ margin: 0, fontSize: 13 }}>
        {finding.evidence_summary ||
          "This finding does not carry visual image-forensics artifacts."}
      </p>
    </div>
  );
}

export default ImageForensicsCanvas;
