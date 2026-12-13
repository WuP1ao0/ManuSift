import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent } from "react";
import type {
  Layout,
  LayoutChangedMeta,
  PanelImperativeHandle,
  PanelSize,
} from "react-resizable-panels";
import { getCurrentWindow } from "@tauri-apps/api/window";
import {
  BookOpen,
  FileSearch2,
  FileUp,
  Layers,
  Loader2,
  Plus,
  ShieldAlert,
  ShieldCheck,
  ShieldQuestion,
  Table2,
  X,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
} from "@/components/ui/resizable";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { TooltipProvider } from "@/components/ui/tooltip";
import { cn } from "@/lib/utils";
import { ImageForensicsCanvas } from "./components/ImageForensicsCanvas";
import { InvestigationStream } from "./components/InvestigationStream";
import { LeftCaseRail } from "./components/LeftCaseRail";
import { PdfPageViewer } from "./components/PdfPageViewer";
import { StatAndTextInspector } from "./components/StatAndTextInspector";
import { TableEvidenceViewer } from "./components/TableEvidenceViewer";
import { TitleBar } from "./components/TitleBar";
import { WorkbenchComposer } from "./components/WorkbenchComposer";
import { ApiError, ManuSiftApiClient } from "./lib/api";
import {
  localizeEvidenceKind,
  localizeFindingTitle,
} from "./lib/forensicTranslate";
import { formatPageBadge, getUiCopy, getVerdictLabel } from "./lib/i18n";
import {
  clampPageIndex,
  extractPrimaryFindingPage as extractBasePrimaryFindingPage,
  formatPageLabel,
  isSiPage,
  normalizeFindingPage,
} from "./lib/pages";
import { loadWorkbenchSettings, saveWorkbenchSettings } from "./lib/settings";
import {
  getBackendInfo,
  isTauriRuntime,
  pickCompanionFiles,
  pickPdfFile,
  restartBackend,
} from "./lib/tauri";
import type {
  AgentStreamEvent,
  AgentTurnRecord,
  AggregatedIssue,
  BackendConnectionInfo,
  BBox,
  CalibratedFinding,
  DocumentOverview,
  EvidenceCoverageSummary,
  HealthResponse,
  JobProgressEvent,
  JobSummary,
  LiveAgentTurn,
  LiveScreeningStep,
  LiveTimelineNode,
  ScreenResult,
  Severity,
  UiLanguage,
  WorkbenchSettings,
} from "./lib/types";

type EvidenceTab = "evidence" | "pdf" | "tables";
type BannerKind = "error" | "warning" | "info";

interface StatusBanner {
  kind: BannerKind;
  message: string;
}

const SEVERITY_RANK: Record<Severity, number> = {
  high: 0,
  medium: 1,
  low: 2,
  info: 3,
};

const HEALTH_RETRY_DELAYS_MS = [350, 700, 1100, 1600, 2200, 3000] as const;
const LEFT_RAIL_WIDTH = 256;
const RESIZABLE_HANDLE_WIDTH = 1;
const MIN_CENTER_WIDTH = 320;
const MIN_DRAWER_WIDTH = 360;
const MAX_DRAWER_WIDTH = 920;

function errorMessage(cause: unknown, fallback: string): string {
  if (cause instanceof ApiError) {
    return cause.body ? `${cause.status} ${cause.statusText}: ${cause.body}` : cause.message;
  }
  if (cause instanceof Error && cause.message) {
    return cause.message;
  }
  return fallback;
}

function basename(path: string): string {
  const parts = path.split(/[\\/]/).filter((part) => part.length > 0);
  return parts.length > 0 ? parts[parts.length - 1] : path;
}

function dedupeStrings(items: readonly string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const item of items) {
    const trimmed = item.trim();
    if (trimmed && !seen.has(trimmed)) {
      seen.add(trimmed);
      out.push(trimmed);
    }
  }
  return out;
}

function clampEvidenceDrawerWidth(
  width: number,
  viewportWidth?: number,
  isLeftRailOpen = true,
): number {
  const vw =
    typeof viewportWidth === "number" && Number.isFinite(viewportWidth)
      ? viewportWidth
      : typeof window !== "undefined"
        ? window.innerWidth
        : 1440;
  const groupWidth = Math.max(
    0,
    vw - (isLeftRailOpen ? LEFT_RAIL_WIDTH : 0) - RESIZABLE_HANDLE_WIDTH,
  );
  const maxByCenter = groupWidth - MIN_CENTER_WIDTH;
  const maxByPercent = Math.floor(groupWidth * 0.65);
  const availableMax = Math.max(
    0,
    Math.min(MAX_DRAWER_WIDTH, maxByCenter, maxByPercent),
  );
  const minWidth = Math.min(MIN_DRAWER_WIDTH, availableMax);
  const safe = Number.isFinite(width) ? Math.round(width) : MIN_DRAWER_WIDTH;
  return Math.min(availableMax, Math.max(minWidth, safe));
}

function sleepAbortable(ms: number, signal: AbortSignal): Promise<void> {
  if (signal.aborted) {
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    const timer = window.setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = (): void => {
      window.clearTimeout(timer);
      resolve();
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

function pickInitialSelection(result: ScreenResult): {
  issueId: string | null;
  findingId: string | null;
} {
  const findingsById = new Map<string, CalibratedFinding>();
  for (const finding of result.findings) {
    findingsById.set(finding.finding_id, finding);
  }

  if (result.issues.length > 0) {
    const rankedIssues = [...result.issues].sort(
      (a, b) =>
        SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity] ||
        b.member_count - a.member_count ||
        a.title.localeCompare(b.title),
    );
    const topIssue = rankedIssues[0];
    const firstMemberId =
      topIssue.finding_ids.find((id) => findingsById.has(id)) ?? null;
    return {
      issueId: topIssue.issue_id,
      findingId: firstMemberId,
    };
  }

  if (result.findings.length > 0) {
    const rankedFindings = [...result.findings].sort(
      (a, b) =>
        SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity] ||
        a.title.localeCompare(b.title),
    );
    return {
      issueId: null,
      findingId: rankedFindings[0].finding_id,
    };
  }

  return { issueId: null, findingId: null };
}

function extractPrimaryFindingPage(
  finding: CalibratedFinding | null,
): number | null {
  if (!finding) {
    return null;
  }
  const ev = finding.evidence;
  if (ev.kind === "table_relation") {
    return ev.page != null
      ? normalizeFindingPage(ev.page, finding, "single")
      : null;
  }
  return extractBasePrimaryFindingPage(finding);
}

function extractPageHighlightBoxes(
  finding: CalibratedFinding | null,
  page: number,
  lang: UiLanguage,
  overview: DocumentOverview | null,
): Array<{ bbox: BBox; label?: string; severity?: Severity }> {
  if (!finding) {
    return [];
  }
  const ui = getUiCopy(lang);
  const isPageSpace = (bbox: BBox): boolean =>
    bbox.coord_space === "pdf_pt" || bbox.coord_space === "normalized";

  const overviewImageBboxMap = new Map<string, BBox>();
  if (overview?.images) {
    for (const img of overview.images) {
      if (img.bbox != null && isPageSpace(img.bbox)) {
        overviewImageBboxMap.set(`${img.page}:${img.index}`, img.bbox);
      }
    }
  }

  const boxes: Array<{ bbox: BBox; label?: string; severity?: Severity }> = [];
  const ev = finding.evidence;
  if (ev.kind === "image_pair") {
    const pageA = normalizeFindingPage(ev.page_a, finding, "a");
    const pageB = normalizeFindingPage(ev.page_b, finding, "b");
    if (pageA === page) {
      const bboxA =
        ev.bbox_a && isPageSpace(ev.bbox_a)
          ? ev.bbox_a
          : ev.image_index_a != null
            ? overviewImageBboxMap.get(`${pageA}:${ev.image_index_a}`)
            : undefined;
      if (bboxA && isPageSpace(bboxA)) {
        boxes.push({
          bbox: bboxA,
          label: ui.imageInspector.regionA,
          severity: finding.severity,
        });
      }
    }
    if (pageB === page) {
      const bboxB =
        ev.bbox_b && isPageSpace(ev.bbox_b)
          ? ev.bbox_b
          : ev.image_index_b != null
            ? overviewImageBboxMap.get(`${pageB}:${ev.image_index_b}`)
            : undefined;
      if (bboxB && isPageSpace(bboxB)) {
        boxes.push({
          bbox: bboxB,
          label: ui.imageInspector.regionB,
          severity: finding.severity,
        });
      }
    }
  } else if (ev.kind === "image_region") {
    const evPage = normalizeFindingPage(ev.page, finding, "single");
    if (evPage === page) {
      let addedPageSpaceRegion = false;
      if (ev.regions && ev.regions.length > 0) {
        ev.regions.forEach((bbox, idx) => {
          if (isPageSpace(bbox)) {
            addedPageSpaceRegion = true;
            boxes.push({
              bbox,
              label: ui.pdfViewer.regionFallback(idx + 1),
              severity: finding.severity,
            });
          }
        });
      }
      if (!addedPageSpaceRegion && ev.image_index != null) {
        const fallbackBbox = overviewImageBboxMap.get(
          `${evPage}:${ev.image_index}`,
        );
        if (fallbackBbox && isPageSpace(fallbackBbox)) {
          boxes.push({
            bbox: fallbackBbox,
            label: localizeFindingTitle(finding.title, lang),
            severity: finding.severity,
          });
        }
      }
    }
  } else if (ev.kind === "text_span" && ev.bbox && isPageSpace(ev.bbox)) {
    const evPage = normalizeFindingPage(ev.page, finding, "single");
    if (evPage === page) {
      boxes.push({
        bbox: ev.bbox,
        label: ev.phrase
          ? `${ui.drawer.modality.text_span}: ${ev.phrase.slice(0, 24)}`
          : ui.drawer.modality.text_span,
        severity: finding.severity,
      });
    }
  } else if (ev.kind === "table_relation" && ev.bbox != null && isPageSpace(ev.bbox)) {
    const evPage = normalizeFindingPage(ev.page, finding, "single");
    if (evPage === page) {
      boxes.push({
        bbox: ev.bbox,
        label: localizeFindingTitle(finding.title, lang),
        severity: finding.severity,
      });
    }
  }
  return boxes;
}

function closeStreamingReasoningNodes(
  timeline: readonly LiveTimelineNode[] | undefined,
  now: number,
): LiveTimelineNode[] {
  if (!timeline || timeline.length === 0) {
    return [];
  }
  let changed = false;
  const next = timeline.map((node) => {
    if (node.kind === "reasoning" && node.isStreaming) {
      changed = true;
      return {
        ...node,
        isStreaming: false,
        finished_at: node.finished_at ?? now,
      };
    }
    return node;
  });
  return changed ? next : [...timeline];
}

function modalityLabel(
  finding: CalibratedFinding | null,
  lang: UiLanguage,
): string | null {
  if (!finding) {
    return null;
  }
  return localizeEvidenceKind(finding.evidence.kind, lang);
}

function isPdfPath(path: string): boolean {
  return path.trim().toLowerCase().endsWith(".pdf");
}

function isCompanionSpreadsheetPath(path: string): boolean {
  const lower = path.trim().toLowerCase();
  return lower.endsWith(".xlsx") || lower.endsWith(".xls") || lower.endsWith(".csv");
}

export default function App(): React.JSX.Element {
  const isTauri = useMemo(() => isTauriRuntime(), []);

  const [settings, setSettings] = useState<WorkbenchSettings>(() =>
    loadWorkbenchSettings(),
  );

  const [isMaximized, setIsMaximized] = useState(false);
  const [leftRailOpen, setLeftRailOpen] = useState(true);
  const [evidenceOpen, setEvidenceOpen] = useState(true);
  const [evidenceDrawerWidth, setEvidenceDrawerWidth] = useState<number>(() =>
    clampEvidenceDrawerWidth(settings.evidenceDrawerWidth, undefined, true),
  );
  const [liveEvidenceDrawerWidth, setLiveEvidenceDrawerWidth] = useState<number>(
    () => clampEvidenceDrawerWidth(settings.evidenceDrawerWidth, undefined, true),
  );
  const [dragHoverPaths, setDragHoverPaths] = useState<string[] | null>(null);

  const [backendInfo, setBackendInfo] = useState<BackendConnectionInfo | null>(null);
  const [api, setApi] = useState<ManuSiftApiClient | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [connecting, setConnecting] = useState(true);
  const [detectors, setDetectors] = useState<string[]>([]);

  const [pdfPath, setPdfPath] = useState("");
  const [companionPaths, setCompanionPaths] = useState<string[]>([]);
  const [tier, setTier] = useState<"fast" | "full">(() => settings.defaultTier);
  const [useLlm, setUseLlm] = useState<boolean>(() => settings.useLlmDefault);
  const [showManualCompanion, setShowManualCompanion] = useState(false);
  const [manualCompanionDraft, setManualCompanionDraft] = useState("");

  const [isRunning, setIsRunning] = useState(false);
  const [runningJobId, setRunningJobId] = useState<string | null>(null);
  const [progressEvent, setProgressEvent] = useState<JobProgressEvent | null>(null);
  const [screeningSteps, setScreeningSteps] = useState<LiveScreeningStep[]>([]);
  const [screeningElapsedMs, setScreeningElapsedMs] = useState<number | null>(null);

  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [activeResult, setActiveResult] = useState<ScreenResult | null>(null);
  const [coverageByJobId, setCoverageByJobId] = useState<
    Record<string, EvidenceCoverageSummary | null>
  >({});
  const [overview, setOverview] = useState<DocumentOverview | null>(null);
  const [loadingJobResult, setLoadingJobResult] = useState(false);

  const [turns, setTurns] = useState<AgentTurnRecord[]>([]);
  const [liveTurn, setLiveTurn] = useState<LiveAgentTurn | null>(null);

  const [selectedIssueId, setSelectedIssueId] = useState<string | null>(null);
  const [selectedFindingId, setSelectedFindingId] = useState<string | null>(null);
  const [evidenceTab, setEvidenceTab] = useState<EvidenceTab>("evidence");
  const [currentPage, setCurrentPage] = useState(0);
  const [banner, setBanner] = useState<StatusBanner | null>(null);

  const apiRef = useRef<ManuSiftApiClient | null>(null);
  const sseAbortRef = useRef<AbortController | null>(null);
  const agentAbortRef = useRef<AbortController | null>(null);
  const bootAbortRef = useRef<AbortController | null>(null);
  const pendingProgressRef = useRef<JobProgressEvent[]>([]);
  const progressRafRef = useRef<number | null>(null);
  const screeningStartTsRef = useRef<number | null>(null);
  const stepOrderCounterRef = useRef<number>(0);
  const bootSeqRef = useRef(0);
  const loadSeqRef = useRef(0);
  const coverageFetchedIdsRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    if (!activeResult) {
      return;
    }
    coverageFetchedIdsRef.current.add(activeResult.job_id);
    setCoverageByJobId((prev) => {
      const nextCov = activeResult.evidence_coverage ?? null;
      if (prev[activeResult.job_id] === nextCov) {
        return prev;
      }
      return { ...prev, [activeResult.job_id]: nextCov };
    });
  }, [activeResult]);

  useEffect(() => {
    if (!api || jobs.length === 0) {
      return;
    }
    const pendingCleanJobs = jobs.filter(
      (job) =>
        job.status === "done" &&
        job.verdict === "clean" &&
        !coverageFetchedIdsRef.current.has(job.job_id),
    );
    if (pendingCleanJobs.length === 0) {
      return;
    }
    let cancelled = false;
    for (const job of pendingCleanJobs) {
      coverageFetchedIdsRef.current.add(job.job_id);
      void api
        .getJobResult(job.job_id)
        .then((res) => {
          if (cancelled) {
            return;
          }
          setCoverageByJobId((prev) => ({
            ...prev,
            [job.job_id]: res.evidence_coverage ?? null,
          }));
        })
        .catch(() => {
          coverageFetchedIdsRef.current.delete(job.job_id);
        });
    }
    return () => {
      cancelled = true;
    };
  }, [api, jobs]);
  const jobsSeqRef = useRef(0);
  const agentTurnSeqRef = useRef(0);
  const activeDocHashRef = useRef<string | null>(null);
  const lastLoadedDocHashRef = useRef<string | null>(null);
  const activeJobIdRef = useRef<string | null>(null);
  const liveTurnIdRef = useRef<string | null>(null);
  const settingsRef = useRef<WorkbenchSettings>(settings);
  const langRef = useRef<UiLanguage>(settings.language);
  const isRunningRef = useRef<boolean>(isRunning);
  const pdfPathRef = useRef<string>(pdfPath);
  const companionPathsRef = useRef<string[]>(companionPaths);
  const leftRailOpenRef = useRef<boolean>(leftRailOpen);
  const evidenceOpenRef = useRef<boolean>(evidenceOpen);
  const drawerWidthRef = useRef<number>(liveEvidenceDrawerWidth);
  const evidencePanelRef = useRef<PanelImperativeHandle | null>(null);

  const lang = settings.language;
  const ui = getUiCopy(lang);

  useEffect(() => {
    document.documentElement.lang = lang === "zh" ? "zh-CN" : "en";
    document.title = ui.documentTitle;
  }, [lang, ui.documentTitle]);

  const activeDocHash = activeResult?.doc_hash ?? overview?.doc_hash ?? null;
  activeDocHashRef.current = activeDocHash;
  activeJobIdRef.current = activeResult?.job_id ?? activeJobId;
  settingsRef.current = settings;
  langRef.current = lang;
  isRunningRef.current = isRunning;
  pdfPathRef.current = pdfPath;
  companionPathsRef.current = companionPaths;
  leftRailOpenRef.current = leftRailOpen;
  evidenceOpenRef.current = evidenceOpen;
  drawerWidthRef.current = liveEvidenceDrawerWidth;

  const isAsking = liveTurn?.status === "running";

  const handleUpdateSettings = useCallback(
    (patch: Partial<WorkbenchSettings>): void => {
      setSettings((prev) => {
        const next: WorkbenchSettings = {
          ...prev,
          ...patch,
        };
        if (patch.evidenceDrawerWidth !== undefined) {
          next.evidenceDrawerWidth = clampEvidenceDrawerWidth(
            patch.evidenceDrawerWidth,
            window.innerWidth,
            leftRailOpenRef.current,
          );
        }
        settingsRef.current = next;
        langRef.current = next.language;
        saveWorkbenchSettings(next);
        return next;
      });
      if (patch.defaultTier !== undefined) {
        setTier(patch.defaultTier);
      }
      if (patch.useLlmDefault !== undefined) {
        setUseLlm(patch.useLlmDefault);
      }
      if (patch.evidenceDrawerWidth !== undefined) {
        const clamped = clampEvidenceDrawerWidth(
          patch.evidenceDrawerWidth,
          window.innerWidth,
          leftRailOpenRef.current,
        );
        setEvidenceDrawerWidth(clamped);
        const measured = evidencePanelRef.current?.getSize().inPixels;
        const livePx =
          typeof measured === "number" && Number.isFinite(measured) && measured > 0
            ? Math.round(measured)
            : clamped;
        drawerWidthRef.current = livePx;
        setLiveEvidenceDrawerWidth((prev) => (prev === livePx ? prev : livePx));
      }
    },
    [],
  );

  const cancelPendingProgressFlush = useCallback((): void => {
    pendingProgressRef.current = [];
    if (progressRafRef.current !== null) {
      window.cancelAnimationFrame(progressRafRef.current);
      progressRafRef.current = null;
    }
  }, []);

  const applyScreeningEventBatch = useCallback(
    (
      prev: LiveScreeningStep[],
      batch: JobProgressEvent[],
    ): LiveScreeningStep[] => {
      let next: LiveScreeningStep[] | null = null;
      let indexByDetector: Map<string, number> | null = null;

      const ensureMutable = (): {
        list: LiveScreeningStep[];
        index: Map<string, number>;
      } => {
        if (next === null || indexByDetector === null) {
          next = prev.slice();
          indexByDetector = new Map<string, number>();
          for (let i = 0; i < next.length; i += 1) {
            indexByDetector.set(next[i].detector, i);
          }
        }
        return { list: next, index: indexByDetector };
      };

      for (const ev of batch) {
        if (
          ev.event_type === "job_started" ||
          ev.event_type === "ingest_done" ||
          ev.event_type === "job_done" ||
          ev.event_type === "job_failed" ||
          ev.event_type === "job_cancelled"
        ) {
          continue;
        }

        const detector = (ev.detector || ev.stage || "").trim();
        if (!detector) {
          continue;
        }

        const tier: "fast" | "heavy" | "" =
          ev.tier === "fast" || ev.tier === "heavy" ? ev.tier : "";

        if (ev.event_type === "detector_started") {
          const { list, index } = ensureMutable();
          const existingIdx = index.get(detector);
          if (existingIdx !== undefined) {
            const existing = list[existingIdx];
            list[existingIdx] = {
              ...existing,
              module_file: ev.module_file || existing.module_file,
              category: ev.category || existing.category,
              tier: tier || existing.tier,
              status: "running",
            };
          } else {
            index.set(detector, list.length);
            list.push({
              detector,
              module_file: ev.module_file || `${detector}.py`,
              category: ev.category || "other",
              tier,
              status: "running",
              duration_ms: 0,
              finding_count: 0,
              reason: "",
              order: stepOrderCounterRef.current++,
            });
          }
        } else if (
          ev.event_type === "detector_done" ||
          ev.event_type === "detector_skipped" ||
          ev.event_type === "detector_failed"
        ) {
          const { list, index } = ensureMutable();
          const status: LiveScreeningStep["status"] =
            ev.event_type === "detector_done"
              ? "done"
              : ev.event_type === "detector_skipped"
                ? "skipped"
                : "failed";
          const existingIdx = index.get(detector);
          if (existingIdx !== undefined) {
            const existing = list[existingIdx];
            list[existingIdx] = {
              ...existing,
              module_file: ev.module_file || existing.module_file,
              category: ev.category || existing.category,
              tier: tier || existing.tier,
              status,
              duration_ms: ev.duration_ms ?? 0,
              finding_count: ev.finding_count ?? 0,
              reason: ev.message || "",
            };
          } else {
            index.set(detector, list.length);
            list.push({
              detector,
              module_file: ev.module_file || `${detector}.py`,
              category: ev.category || "other",
              tier,
              status,
              duration_ms: ev.duration_ms ?? 0,
              finding_count: ev.finding_count ?? 0,
              reason: ev.message || "",
              order: stepOrderCounterRef.current++,
            });
          }
        }
      }

      return next ?? prev;
    },
    [],
  );

  const abortActiveStream = useCallback((): void => {
    cancelPendingProgressFlush();
    if (sseAbortRef.current) {
      sseAbortRef.current.abort();
      sseAbortRef.current = null;
    }
  }, [cancelPendingProgressFlush]);

  const abortActiveAgentStream = useCallback((): void => {
    if (agentAbortRef.current) {
      agentAbortRef.current.abort();
      agentAbortRef.current = null;
    }
  }, []);

  useEffect(() => {
    if (!isTauri) {
      setIsMaximized(false);
      return;
    }
    let active = true;
    let unlisten: (() => void) | null = null;
    const win = getCurrentWindow();

    const syncMaximized = async (): Promise<void> => {
      try {
        const maximized = await win.isMaximized();
        if (active) {
          setIsMaximized(maximized);
        }
      } catch {
      }
    };

    void syncMaximized();
    void win
      .onResized(() => {
        void syncMaximized();
      })
      .then((dispose) => {
        if (active) {
          unlisten = dispose;
        } else {
          dispose();
        }
      })
      .catch(() => {
      });

    return () => {
      active = false;
      if (unlisten) {
        unlisten();
      }
    };
  }, [isTauri]);

  useEffect(() => {
    const onResize = (): void => {
      const isRailOpen = leftRailOpenRef.current;
      setEvidenceDrawerWidth((prev) =>
        clampEvidenceDrawerWidth(prev, window.innerWidth, isRailOpen),
      );
      if (evidenceOpenRef.current) {
        const measured = evidencePanelRef.current?.getSize().inPixels;
        if (
          typeof measured === "number" &&
          Number.isFinite(measured) &&
          measured > 0
        ) {
          const actualPx = Math.round(measured);
          drawerWidthRef.current = actualPx;
          setLiveEvidenceDrawerWidth((prev) =>
            prev === actualPx ? prev : actualPx,
          );
          return;
        }
      }
      setLiveEvidenceDrawerWidth((prev) => {
        const clamped = clampEvidenceDrawerWidth(
          prev,
          window.innerWidth,
          isRailOpen,
        );
        drawerWidthRef.current = clamped;
        return prev === clamped ? prev : clamped;
      });
    };
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
    };
  }, []);

  useEffect(() => {
    if (!evidenceOpen) {
      return;
    }
    const measured = evidencePanelRef.current?.getSize().inPixels;
    if (
      typeof measured === "number" &&
      Number.isFinite(measured) &&
      measured > 0
    ) {
      const actualPx = Math.round(measured);
      drawerWidthRef.current = actualPx;
      setLiveEvidenceDrawerWidth((prev) => (prev === actualPx ? prev : actualPx));
      return;
    }
    const clamped = clampEvidenceDrawerWidth(
      evidenceDrawerWidth,
      window.innerWidth,
      leftRailOpen,
    );
    drawerWidthRef.current = clamped;
    setLiveEvidenceDrawerWidth((prev) => (prev === clamped ? prev : clamped));
  }, [evidenceOpen, evidenceDrawerWidth, leftRailOpen]);

  const refreshJobs = useCallback(
    async (client: ManuSiftApiClient): Promise<void> => {
      const seq = ++jobsSeqRef.current;
      setJobsLoading(true);
      try {
        const list = await client.listJobs(30);
        if (jobsSeqRef.current === seq && apiRef.current === client) {
          setJobs(list);
        }
      } catch {
      } finally {
        if (jobsSeqRef.current === seq) {
          setJobsLoading(false);
        }
      }
    },
    [],
  );

  const refreshHealth = useCallback(
    async (client: ManuSiftApiClient): Promise<void> => {
      try {
        const nextHealth = await client.getHealth();
        if (apiRef.current === client) {
          setHealth(nextHealth);
        }
      } catch {
      }
    },
    [],
  );

  const loadCompletedJob = useCallback(
    async (
      client: ManuSiftApiClient,
      jobId: string,
      hintDocHash?: string,
    ): Promise<void> => {
      const seq = ++loadSeqRef.current;
      setLoadingJobResult(true);
      try {
        const result = await client.getJobResult(jobId);
        if (loadSeqRef.current !== seq || apiRef.current !== client) {
          return;
        }
        const docHash = result.doc_hash || hintDocHash || "";

        const [overviewRes, turnsRes] = await Promise.allSettled([
          docHash
            ? client.getDocumentOverview(docHash)
            : Promise.resolve<DocumentOverview | null>(null),
          client.listJobTurns(jobId),
        ]);

        if (loadSeqRef.current !== seq || apiRef.current !== client) {
          return;
        }

        let docOverview: DocumentOverview | null = null;
        if (overviewRes.status === "fulfilled") {
          docOverview = overviewRes.value;
        } else {
          const banners = getUiCopy(langRef.current).banners;
          const reason = errorMessage(overviewRes.reason, banners.unavailable);
          setBanner({
            kind: "warning",
            message: banners.overviewFailed(reason),
          });
        }

        const persistedTurns: AgentTurnRecord[] =
          turnsRes.status === "fulfilled" ? turnsRes.value : [];

        if (
          lastLoadedDocHashRef.current &&
          docHash &&
          lastLoadedDocHashRef.current !== docHash
        ) {
          client.revokeAll();
        }
        if (docHash) {
          lastLoadedDocHashRef.current = docHash;
        }

        abortActiveAgentStream();
        agentTurnSeqRef.current += 1;
        liveTurnIdRef.current = null;
        setLiveTurn(null);

        if (result.steps && result.steps.length > 0) {
          setScreeningSteps(
            result.steps.map((s, idx) => ({
              detector: s.detector,
              module_file: s.module_file || `${s.detector}.py`,
              category: s.category || "other",
              tier: s.tier === "fast" || s.tier === "heavy" ? s.tier : "",
              status: s.status,
              duration_ms: s.duration_ms ?? 0,
              finding_count: s.finding_count ?? 0,
              reason: s.reason ?? "",
              order: idx,
            })),
          );
          stepOrderCounterRef.current = result.steps.length;
        } else {
          setScreeningSteps([]);
          stepOrderCounterRef.current = 0;
        }
        setScreeningElapsedMs(
          Number.isFinite(result.total_ms) ? result.total_ms : null,
        );

        const initial = pickInitialSelection(result);
        const initialFinding = initial.findingId
          ? (result.findings.find((f) => f.finding_id === initial.findingId) ?? null)
          : null;
        const initialPage = extractPrimaryFindingPage(initialFinding);

        setActiveJobId(result.job_id);
        setActiveResult(result);
        setOverview(docOverview);
        setTurns(persistedTurns);
        setSelectedIssueId(initial.issueId);
        setSelectedFindingId(initial.findingId);
        setCurrentPage(
          initialPage !== null && !isSiPage(initialPage)
            ? clampPageIndex(initialPage, docOverview?.page_count)
            : 0,
        );
        setEvidenceTab("evidence");
        void refreshJobs(client);
        void refreshHealth(client);
      } catch (cause) {
        if (loadSeqRef.current !== seq || apiRef.current !== client) {
          return;
        }
        const banners = getUiCopy(langRef.current).banners;
        const reason = errorMessage(cause, banners.unknownError);
        setBanner({
          kind: "error",
          message: banners.loadResultFailed(jobId, reason),
        });
      } finally {
        if (loadSeqRef.current === seq) {
          setLoadingJobResult(false);
        }
      }
    },
    [abortActiveAgentStream, refreshHealth, refreshJobs],
  );

  const handleRefreshActiveJob = useCallback((): void => {
    const client = apiRef.current;
    const targetJobId = activeJobIdRef.current;
    if (!client || !targetJobId) {
      return;
    }
    const seq = ++loadSeqRef.current;
    void (async () => {
      try {
        const refreshed = await client.getJobResult(targetJobId);
        if (
          loadSeqRef.current !== seq ||
          apiRef.current !== client ||
          activeJobIdRef.current !== targetJobId
        ) {
          return;
        }
        const fallbackSelection = pickInitialSelection(refreshed);
        setActiveResult(refreshed);
        setSelectedIssueId((prevIssueId) => {
          if (
            prevIssueId &&
            refreshed.issues.some((issue) => issue.issue_id === prevIssueId)
          ) {
            return prevIssueId;
          }
          return fallbackSelection.issueId;
        });
        setSelectedFindingId((prevFindingId) => {
          if (
            prevFindingId &&
            refreshed.findings.some((f) => f.finding_id === prevFindingId)
          ) {
            return prevFindingId;
          }
          return fallbackSelection.findingId;
        });
        void refreshJobs(client);
      } catch (cause) {
        if (loadSeqRef.current !== seq || apiRef.current !== client) {
          return;
        }
        const banners = getUiCopy(langRef.current).banners;
        const reason = errorMessage(cause, banners.unknownError);
        setBanner({
          kind: "error",
          message: banners.loadResultFailed(targetJobId, reason),
        });
      }
    })();
  }, [refreshJobs]);

  const subscribeToJob = useCallback(
    async (
      client: ManuSiftApiClient,
      jobId: string,
      docHash?: string,
    ): Promise<void> => {
      abortActiveStream();
      const controller = new AbortController();
      sseAbortRef.current = controller;
      isRunningRef.current = true;
      setIsRunning(true);
      setRunningJobId(jobId);

      if (screeningStartTsRef.current === null) {
        screeningStartTsRef.current = performance.now();
      }

      let terminalSeen = false;
      let terminalHandled = false;

      const handleTerminalEvent = (terminalEv: JobProgressEvent): void => {
        if (terminalHandled || controller.signal.aborted) {
          return;
        }
        terminalHandled = true;
        terminalSeen = true;
        isRunningRef.current = false;
        setIsRunning(false);
        setRunningJobId(null);

        if (terminalEv.event_type === "job_done") {
          void loadCompletedJob(client, jobId, docHash);
        } else if (terminalEv.event_type === "job_failed") {
          const banners = getUiCopy(langRef.current).banners;
          setBanner({
            kind: "error",
            message: terminalEv.message || banners.jobFailed(jobId),
          });
          void refreshJobs(client);
          void refreshHealth(client);
        } else if (terminalEv.event_type === "job_cancelled") {
          const banners = getUiCopy(langRef.current).banners;
          setBanner({
            kind: "warning",
            message: terminalEv.message || banners.jobCancelled(jobId),
          });
          void refreshJobs(client);
          void refreshHealth(client);
        }
      };

      const flushProgressBatch = (): void => {
        progressRafRef.current = null;
        if (controller.signal.aborted) {
          pendingProgressRef.current = [];
          return;
        }
        const batch = pendingProgressRef.current.splice(0);
        if (batch.length === 0) {
          return;
        }

        // Inspect batch directly outside React 19 state updater functions.
        const lastEv = batch[batch.length - 1];
        let terminalEv: JobProgressEvent | null = null;
        let doneDurationMs: number | null = null;

        for (const ev of batch) {
          if (
            ev.event_type === "job_started" &&
            screeningStartTsRef.current === null
          ) {
            screeningStartTsRef.current = performance.now();
          }
          if (
            ev.event_type === "job_done" ||
            ev.event_type === "job_failed" ||
            ev.event_type === "job_cancelled"
          ) {
            terminalEv = ev;
            if (
              ev.event_type === "job_done" &&
              typeof ev.duration_ms === "number" &&
              Number.isFinite(ev.duration_ms) &&
              ev.duration_ms > 0
            ) {
              doneDurationMs = ev.duration_ms;
            }
          }
        }

        setProgressEvent(lastEv);

        if (doneDurationMs !== null) {
          setScreeningElapsedMs(doneDurationMs);
        } else if (screeningStartTsRef.current !== null) {
          setScreeningElapsedMs(
            Math.max(0, Math.round(performance.now() - screeningStartTsRef.current)),
          );
        }

        setScreeningSteps((prev) => applyScreeningEventBatch(prev, batch));

        if (terminalEv) {
          handleTerminalEvent(terminalEv);
        }
      };

      try {
        await client.subscribeJobEvents(
          jobId,
          (event) => {
            if (controller.signal.aborted) {
              return;
            }
            pendingProgressRef.current.push(event);
            if (progressRafRef.current === null) {
              progressRafRef.current =
                window.requestAnimationFrame(flushProgressBatch);
            }
          },
          controller.signal,
        );

        if (
          !controller.signal.aborted &&
          (progressRafRef.current !== null ||
            pendingProgressRef.current.length > 0)
        ) {
          if (progressRafRef.current !== null) {
            window.cancelAnimationFrame(progressRafRef.current);
            progressRafRef.current = null;
          }
          flushProgressBatch();
        }

        if (!controller.signal.aborted && !terminalSeen) {
          try {
            const summary = await client.getJob(jobId);
            if (controller.signal.aborted) {
              return;
            }
            const banners = getUiCopy(langRef.current).banners;
            if (summary.status === "done") {
              isRunningRef.current = false;
              setIsRunning(false);
              setRunningJobId(null);
              void loadCompletedJob(client, jobId, summary.doc_hash);
            } else if (summary.status === "failed") {
              isRunningRef.current = false;
              setIsRunning(false);
              setRunningJobId(null);
              setBanner({
                kind: "error",
                message: summary.error || banners.jobFailed(jobId),
              });
              void refreshJobs(client);
            } else if (summary.status === "cancelled") {
              isRunningRef.current = false;
              setIsRunning(false);
              setRunningJobId(null);
              setBanner({
                kind: "warning",
                message: banners.jobCancelled(jobId),
              });
              void refreshJobs(client);
            } else {
              isRunningRef.current = false;
              setIsRunning(false);
              setRunningJobId(null);
              void refreshJobs(client);
            }
          } catch {
            isRunningRef.current = false;
            setIsRunning(false);
            setRunningJobId(null);
          }
        }
      } catch (cause) {
        if (!controller.signal.aborted) {
          cancelPendingProgressFlush();
          isRunningRef.current = false;
          setIsRunning(false);
          setRunningJobId(null);
          const banners = getUiCopy(langRef.current).banners;
          const reason = errorMessage(cause, banners.connectionLost);
          setBanner({
            kind: "error",
            message: banners.jobStreamError(jobId, reason),
          });
          void refreshJobs(client);
        }
      } finally {
        if (sseAbortRef.current === controller) {
          sseAbortRef.current = null;
        }
      }
    },
    [
      abortActiveStream,
      applyScreeningEventBatch,
      cancelPendingProgressFlush,
      loadCompletedJob,
      refreshHealth,
      refreshJobs,
    ],
  );

  const bootstrapBackend = useCallback(
    async (restart: boolean): Promise<void> => {
      const seq = ++bootSeqRef.current;
      if (bootAbortRef.current) {
        bootAbortRef.current.abort();
      }
      const controller = new AbortController();
      bootAbortRef.current = controller;

      setConnecting(true);
      setHealth(null);
      if (restart) {
        abortActiveStream();
        abortActiveAgentStream();
        isRunningRef.current = false;
        setIsRunning(false);
        setRunningJobId(null);
        liveTurnIdRef.current = null;
        setLiveTurn(null);
        const banners = getUiCopy(langRef.current).banners;
        setBanner({
          kind: "info",
          message: isTauri
            ? banners.restartingSidecar
            : banners.reconnectingBackend,
        });
      }

      apiRef.current?.revokeAll();
      lastLoadedDocHashRef.current = null;

      let info: BackendConnectionInfo;
      try {
        info = restart ? await restartBackend() : await getBackendInfo();
      } catch (cause) {
        if (controller.signal.aborted || bootSeqRef.current !== seq) {
          return;
        }
        setConnecting(false);
        const banners = getUiCopy(langRef.current).banners;
        const reason = errorMessage(cause, banners.hostBridgeError);
        setBanner({
          kind: "error",
          message: banners.backendResolveError(reason),
        });
        return;
      }

      if (controller.signal.aborted || bootSeqRef.current !== seq) {
        return;
      }

      const client = ManuSiftApiClient.fromBackendInfo(info);
      apiRef.current = client;
      setBackendInfo(info);
      setApi(client);

      let lastHealthError: unknown = null;
      for (let attempt = 0; attempt <= HEALTH_RETRY_DELAYS_MS.length; attempt++) {
        if (controller.signal.aborted || bootSeqRef.current !== seq) {
          return;
        }
        try {
          const nextHealth = await client.getHealth();
          if (controller.signal.aborted || bootSeqRef.current !== seq) {
            return;
          }
          setHealth(nextHealth);
          setConnecting(false);
          setBanner((prev) => (prev?.kind === "error" || restart ? null : prev));

          const [jobsRes, detectorsRes] = await Promise.allSettled([
            client.listJobs(30),
            client.listDetectors(),
          ]);
          if (controller.signal.aborted || bootSeqRef.current !== seq) {
            return;
          }
          if (jobsRes.status === "fulfilled") {
            setJobs(jobsRes.value);
          }
          if (detectorsRes.status === "fulfilled") {
            setDetectors(detectorsRes.value);
          }
          return;
        } catch (cause) {
          lastHealthError = cause;
          if (attempt < HEALTH_RETRY_DELAYS_MS.length) {
            await sleepAbortable(HEALTH_RETRY_DELAYS_MS[attempt], controller.signal);
          }
        }
      }

      if (controller.signal.aborted || bootSeqRef.current !== seq) {
        return;
      }
      setConnecting(false);
      const banners = getUiCopy(langRef.current).banners;
      const reason = errorMessage(lastHealthError, banners.unreachable);
      setBanner({
        kind: "error",
        message: banners.backendHealthTimeout(info.base_url, reason),
      });
    },
    [abortActiveAgentStream, abortActiveStream, isTauri],
  );

  useEffect(() => {
    void bootstrapBackend(false);
    return () => {
      cancelPendingProgressFlush();
      bootAbortRef.current?.abort();
      sseAbortRef.current?.abort();
      agentAbortRef.current?.abort();
      apiRef.current?.revokeAll();
    };
  }, [bootstrapBackend, cancelPendingProgressFlush]);

  const findingsById = useMemo(() => {
    const map = new Map<string, CalibratedFinding>();
    if (activeResult) {
      for (const finding of activeResult.findings) {
        map.set(finding.finding_id, finding);
      }
    }
    return map;
  }, [activeResult]);

  const selectedIssue = useMemo<AggregatedIssue | null>(() => {
    if (!activeResult || !selectedIssueId) {
      return null;
    }
    return activeResult.issues.find((i) => i.issue_id === selectedIssueId) ?? null;
  }, [activeResult, selectedIssueId]);

  const activeFinding = useMemo<CalibratedFinding | null>(() => {
    if (!selectedFindingId) {
      return null;
    }
    return findingsById.get(selectedFindingId) ?? null;
  }, [findingsById, selectedFindingId]);

  const pageHighlightBoxes = useMemo(
    () => extractPageHighlightBoxes(activeFinding, currentPage, lang, overview),
    [activeFinding, currentPage, lang, overview],
  );

  const activeJobSummary = useMemo<JobSummary | null>(() => {
    const id = runningJobId ?? activeJobId;
    if (!id) {
      return null;
    }
    return jobs.find((j) => j.job_id === id) ?? null;
  }, [activeJobId, jobs, runningJobId]);

  const activeFilename = useMemo<string | null>(() => {
    if (overview?.source_filename) {
      return overview.source_filename;
    }
    if (activeJobSummary?.pdf_path) {
      return basename(activeJobSummary.pdf_path);
    }
    if (pdfPath.trim()) {
      return basename(pdfPath);
    }
    return null;
  }, [activeJobSummary?.pdf_path, overview?.source_filename, pdfPath]);

  const startScreenWith = useCallback(
    async (
      nextPdfPath: string,
      nextCompanions: string[],
      nextTier: "fast" | "full",
    ): Promise<void> => {
      const client = apiRef.current;
      const trimmedPdf = nextPdfPath.trim();
      if (!client || !trimmedPdf || isRunningRef.current) {
        return;
      }

      abortActiveStream();
      abortActiveAgentStream();
      cancelPendingProgressFlush();
      stepOrderCounterRef.current = 0;
      screeningStartTsRef.current = performance.now();
      setScreeningSteps([]);
      setScreeningElapsedMs(null);
      agentTurnSeqRef.current += 1;
      liveTurnIdRef.current = null;
      setLiveTurn(null);
      setBanner(null);
      setProgressEvent(null);
      isRunningRef.current = true;
      setIsRunning(true);

      try {
        const created = await client.submitScreen({
          pdf_path: trimmedPdf,
          companion_paths: nextCompanions,
          tier: nextTier,
          inject_stdout_noise: false,
          inject_delay_ms: 0,
        });
        if (apiRef.current !== client) {
          return;
        }
        setActiveJobId(created.job_id);
        setRunningJobId(created.job_id);
        setTurns([]);
        void refreshJobs(client);
        void subscribeToJob(client, created.job_id, created.doc_hash);
      } catch (cause) {
        if (apiRef.current !== client) {
          return;
        }
        isRunningRef.current = false;
        setIsRunning(false);
        setRunningJobId(null);
        const banners = getUiCopy(langRef.current).banners;
        const reason = errorMessage(cause, banners.requestRejected);
        setBanner({
          kind: "error",
          message: banners.submitJobFailed(reason),
        });
      }
    },
    [
      abortActiveAgentStream,
      abortActiveStream,
      cancelPendingProgressFlush,
      refreshJobs,
      subscribeToJob,
    ],
  );

  const handleStartScreen = useCallback(async (): Promise<void> => {
    await startScreenWith(pdfPathRef.current, companionPathsRef.current, tier);
  }, [startScreenWith, tier]);

  const handleCancelScreen = useCallback(async (): Promise<void> => {
    const client = apiRef.current;
    const targetJobId = runningJobId ?? activeJobId;
    abortActiveStream();
    isRunningRef.current = false;
    setIsRunning(false);
    setRunningJobId(null);

    if (!client || !targetJobId) {
      return;
    }
    const banners = getUiCopy(langRef.current).banners;
    try {
      const resp = await client.cancelJob(targetJobId);
      setBanner({
        kind: "warning",
        message: resp.cancelled
          ? banners.cancelJobConfirmed(targetJobId, resp.cancel_ms)
          : banners.cancelJobRequested(targetJobId),
      });
      void refreshJobs(client);
      void refreshHealth(client);
    } catch (cause) {
      const reason = errorMessage(cause, banners.unknownError);
      setBanner({
        kind: "error",
        message: banners.cancelJobFailed(reason),
      });
    }
  }, [abortActiveStream, activeJobId, refreshHealth, refreshJobs, runningJobId]);

  const handleDroppedPaths = useCallback(
    (rawPaths: string[]): void => {
      const cleaned = dedupeStrings(rawPaths);
      if (cleaned.length === 0) {
        return;
      }

      const banners = getUiCopy(langRef.current).banners;
      const droppedPdfs = cleaned.filter(isPdfPath);
      const droppedSheets = cleaned.filter(isCompanionSpreadsheetPath);

      if (droppedPdfs.length === 0 && droppedSheets.length === 0) {
        setBanner({
          kind: "warning",
          message: banners.unsupportedFileDropped,
        });
        return;
      }

      const currentPdf = pdfPathRef.current.trim();
      const nextPdfPath = droppedPdfs.length > 0 ? droppedPdfs[0] : currentPdf;
      const isReplacingDifferentPdf =
        droppedPdfs.length > 0 &&
        currentPdf.length > 0 &&
        currentPdf !== droppedPdfs[0];

      const baseCompanions = isReplacingDifferentPdf ? [] : companionPathsRef.current;
      const nextCompanions = dedupeStrings([
        ...baseCompanions,
        ...droppedPdfs.slice(1),
        ...droppedSheets,
      ]);

      pdfPathRef.current = nextPdfPath;
      companionPathsRef.current = nextCompanions;
      setPdfPath(nextPdfPath);
      setCompanionPaths(nextCompanions);

      if (!nextPdfPath) {
        setBanner({
          kind: "info",
          message: banners.attachedSourceDataNeedPdf(droppedSheets.length),
        });
        return;
      }

      const currentSettings = settingsRef.current;
      if (currentSettings.autoScreenOnDrop) {
        if (isRunningRef.current) {
          setBanner({
            kind: "info",
            message: banners.dropStagedWhileRunning,
          });
          return;
        }
        if (!apiRef.current) {
          setBanner({
            kind: "info",
            message: banners.dropWaitingBackend,
          });
          return;
        }
        setTier(currentSettings.defaultTier);
        void startScreenWith(nextPdfPath, nextCompanions, currentSettings.defaultTier);
      } else {
        setBanner({
          kind: "info",
          message: banners.dropAttachedAutoOff,
        });
      }
    },
    [startScreenWith],
  );

  useEffect(() => {
    if (!isTauri) {
      return;
    }
    let active = true;
    let unlisten: (() => void) | null = null;

    void getCurrentWindow()
      .onDragDropEvent((event) => {
        if (!active) {
          return;
        }
        const payload = event.payload;
        if (payload.type === "enter") {
          setDragHoverPaths(payload.paths);
        } else if (payload.type === "leave") {
          setDragHoverPaths(null);
        } else if (payload.type === "drop") {
          setDragHoverPaths(null);
          handleDroppedPaths(payload.paths);
        }
      })
      .then((dispose) => {
        if (active) {
          unlisten = dispose;
        } else {
          dispose();
        }
      })
      .catch(() => {
      });

    return () => {
      active = false;
      if (unlisten) {
        unlisten();
      }
    };
  }, [handleDroppedPaths, isTauri]);

  useEffect(() => {
    const onCustomDrop = (event: Event): void => {
      const detail = (event as CustomEvent<{ paths?: unknown }>).detail;
      if (!detail || !Array.isArray(detail.paths)) {
        return;
      }
      const paths = detail.paths.filter(
        (entry): entry is string => typeof entry === "string" && entry.trim().length > 0,
      );
      if (paths.length > 0) {
        handleDroppedPaths(paths);
      }
    };

    window.addEventListener("manusift:drop-paths", onCustomDrop);
    return () => {
      window.removeEventListener("manusift:drop-paths", onCustomDrop);
    };
  }, [handleDroppedPaths]);

  const handlePickPdf = useCallback(async (): Promise<void> => {
    if (!isTauri) {
      const existingInput = document.querySelector<HTMLInputElement>(
        '[data-testid="composer-path-input"]',
      );
      if (existingInput) {
        existingInput.focus();
      } else {
        const toggleBtn = document.querySelector<HTMLButtonElement>(
          '[data-testid="composer-path-toggle"]',
        );
        toggleBtn?.click();
        window.requestAnimationFrame(() => {
          document
            .querySelector<HTMLInputElement>('[data-testid="composer-path-input"]')
            ?.focus();
        });
      }
      const banners = getUiCopy(langRef.current).banners;
      setBanner({
        kind: "info",
        message: banners.browserModeNoNativeDialog,
      });
      return;
    }
    try {
      const picked = await pickPdfFile();
      if (picked) {
        setPdfPath(picked);
      }
    } catch (cause) {
      const banners = getUiCopy(langRef.current).banners;
      const reason = errorMessage(cause, banners.unableToOpenDialog);
      setBanner({
        kind: "error",
        message: banners.pdfPickerFailed(reason),
      });
    }
  }, [isTauri]);

  const handlePickCompanions = useCallback(async (): Promise<void> => {
    if (!isTauri) {
      setShowManualCompanion((prev) => !prev);
      return;
    }
    try {
      const picked = await pickCompanionFiles();
      if (picked.length > 0) {
        setCompanionPaths((prev) => dedupeStrings([...prev, ...picked]));
      }
    } catch (cause) {
      const banners = getUiCopy(langRef.current).banners;
      const reason = errorMessage(cause, banners.unableToOpenDialog);
      setBanner({
        kind: "error",
        message: banners.companionPickerFailed(reason),
      });
    }
  }, [isTauri]);

  const handleAddManualCompanion = (event: FormEvent): void => {
    event.preventDefault();
    const trimmed = manualCompanionDraft.trim();
    if (!trimmed) {
      return;
    }
    setCompanionPaths((prev) => dedupeStrings([...prev, trimmed]));
    setManualCompanionDraft("");
  };

  const handleNewScreening = useCallback((): void => {
    if (isRunningRef.current) {
      const banners = getUiCopy(langRef.current).banners;
      setBanner({
        kind: "info",
        message: banners.cancelBeforeNewScreening,
      });
      return;
    }
    loadSeqRef.current += 1;
    cancelPendingProgressFlush();
    stepOrderCounterRef.current = 0;
    screeningStartTsRef.current = performance.now();
    setScreeningSteps([]);
    setScreeningElapsedMs(null);
    abortActiveAgentStream();
    agentTurnSeqRef.current += 1;
    liveTurnIdRef.current = null;
    setLiveTurn(null);
    setTurns([]);
    setActiveJobId(null);
    setActiveResult(null);
    setOverview(null);
    setSelectedIssueId(null);
    setSelectedFindingId(null);
    setProgressEvent(null);
    setCurrentPage(0);
    setEvidenceTab("evidence");
    setBanner(null);
    setPdfPath("");
    setCompanionPaths([]);
  }, [abortActiveAgentStream, cancelPendingProgressFlush]);

  const handleSelectHistoryJob = useCallback(
    (job: JobSummary): void => {
      const client = apiRef.current;
      if (!client) {
        return;
      }
      const banners = getUiCopy(langRef.current).banners;
      if (job.status === "done") {
        setBanner(null);
        setPdfPath(job.pdf_path);
        void loadCompletedJob(client, job.job_id, job.doc_hash);
        return;
      }
      if (job.status === "running" || job.status === "queued") {
        cancelPendingProgressFlush();
        stepOrderCounterRef.current = 0;
        screeningStartTsRef.current = performance.now();
        setScreeningSteps([]);
        setScreeningElapsedMs(null);
        setBanner({
          kind: "info",
          message: banners.attachedRunningJobStream(job.job_id),
        });
        setPdfPath(job.pdf_path);
        setActiveJobId(job.job_id);
        abortActiveAgentStream();
        liveTurnIdRef.current = null;
        setLiveTurn(null);
        setTurns([]);
        void subscribeToJob(client, job.job_id, job.doc_hash);
        return;
      }
      if (job.status === "failed") {
        setBanner({
          kind: "error",
          message: banners.historicalJobFailed(
            job.job_id,
            basename(job.pdf_path),
            job.error || banners.noErrorDetails,
          ),
        });
        return;
      }
      setBanner({
        kind: "warning",
        message: banners.historicalJobCancelled(job.job_id, basename(job.pdf_path)),
      });
    },
    [
      abortActiveAgentStream,
      cancelPendingProgressFlush,
      loadCompletedJob,
      subscribeToJob,
    ],
  );

  const handleAsk = useCallback(
    async (question: string, overrideIssueId?: string | null): Promise<void> => {
      const client = apiRef.current;
      const jobId = activeResult?.job_id ?? activeJobIdRef.current;
      const trimmed = question.trim();
      if (!client || !jobId || !trimmed) {
        return;
      }

      const effectiveIssueId =
        overrideIssueId !== undefined ? overrideIssueId : selectedIssueId;

      abortActiveAgentStream();
      const seq = ++agentTurnSeqRef.current;
      const controller = new AbortController();
      agentAbortRef.current = controller;

      const pendingId = `pending_${Date.now()}_${seq}`;
      liveTurnIdRef.current = pendingId;
      let serverTurnId: string | null = null;
      let terminalSeen = false;

      setBanner((prev) => (prev?.kind === "error" ? null : prev));
      setLiveTurn({
        turn_id: pendingId,
        job_id: jobId,
        question: trimmed,
        issue_id: effectiveIssueId,
        mode: useLlm ? "llm_assisted" : "deterministic_offline",
        thinking_text: "",
        thinking_started_at: null,
        thinking_finished_at: null,
        tool_calls: [],
        timeline: [],
        answer: "",
        referenced_finding_ids: [],
        status: "running",
        error: null,
        created_at: Date.now(),
      });

      const handleEvent = (ev: AgentStreamEvent): void => {
        if (controller.signal.aborted || agentTurnSeqRef.current !== seq) {
          return;
        }

        if (ev.event_type === "turn_started") {
          serverTurnId = ev.turn_id;
          liveTurnIdRef.current = ev.turn_id;
          setLiveTurn({
            turn_id: ev.turn_id,
            job_id: ev.job_id || jobId,
            question: trimmed,
            issue_id: effectiveIssueId,
            mode: ev.mode,
            thinking_text: "",
            thinking_started_at: null,
            thinking_finished_at: null,
            tool_calls: [],
            timeline: [],
            answer: "",
            referenced_finding_ids: [],
            status: "running",
            error: null,
            created_at: Date.now(),
          });
          return;
        }

        if (ev.event_type === "thinking_delta") {
          if (ev.mode !== "llm_assisted" || !ev.delta) {
            return;
          }
          const delta = ev.delta;
          const roundIdx = ev.round_index ?? 0;
          const now = Date.now();
          setLiveTurn((prev) => {
            if (!prev || prev.mode !== "llm_assisted") {
              return prev;
            }
            const currentTimeline = prev.timeline ?? [];
            const lastNode =
              currentTimeline.length > 0
                ? currentTimeline[currentTimeline.length - 1]
                : null;
            let nextTimeline: LiveTimelineNode[];
            if (
              lastNode &&
              lastNode.kind === "reasoning" &&
              lastNode.round_index === roundIdx &&
              lastNode.isStreaming
            ) {
              nextTimeline = [
                ...currentTimeline.slice(0, -1),
                {
                  ...lastNode,
                  text: lastNode.text + delta,
                },
              ];
            } else {
              const closed = closeStreamingReasoningNodes(currentTimeline, now);
              nextTimeline = [
                ...closed,
                {
                  kind: "reasoning",
                  key: `r-${roundIdx}-${closed.length}`,
                  round_index: roundIdx,
                  text: delta,
                  isStreaming: true,
                  started_at: now,
                  finished_at: null,
                },
              ];
            }
            return {
              ...prev,
              thinking_started_at: prev.thinking_started_at ?? now,
              thinking_text: prev.thinking_text + delta,
              timeline: nextTimeline,
            };
          });
          return;
        }

        if (ev.event_type === "tool_call_started") {
          const callId = ev.call_id ?? `call_${Date.now()}`;
          const toolName = ev.tool || "tool";
          const args = ev.arguments ?? {};
          const roundIdx = ev.round_index ?? 0;
          const now = Date.now();
          setLiveTurn((prev) => {
            if (!prev) {
              return prev;
            }
            const thinkingFinishedAt =
              prev.thinking_started_at !== null && prev.thinking_finished_at === null
                ? now
                : prev.thinking_finished_at;
            const alreadyPresent = prev.tool_calls.some((tc) => tc.call_id === callId);
            const nextCalls = alreadyPresent
              ? prev.tool_calls
              : [
                  ...prev.tool_calls,
                  {
                    call_id: callId,
                    tool: toolName,
                    arguments: args,
                    status: "running" as const,
                    referenced_finding_ids: [],
                  },
                ];
            const closedTimeline = closeStreamingReasoningNodes(prev.timeline, now);
            const timelineHasCall = closedTimeline.some(
              (node) => node.kind === "tool_call" && node.call_id === callId,
            );
            const nextTimeline: LiveTimelineNode[] = timelineHasCall
              ? closedTimeline
              : [
                  ...closedTimeline,
                  {
                    kind: "tool_call",
                    key: callId,
                    round_index: roundIdx,
                    call_id: callId,
                    tool: toolName,
                    arguments: args,
                    status: "running",
                    referenced_finding_ids: [],
                  },
                ];
            return {
              ...prev,
              thinking_finished_at: thinkingFinishedAt,
              tool_calls: nextCalls,
              timeline: nextTimeline,
            };
          });
          return;
        }

        if (ev.event_type === "tool_call_finished") {
          const stepRefs = ev.referenced_finding_ids ?? [];
          const roundIdx = ev.round_index ?? 0;
          setLiveTurn((prev) => {
            if (!prev) {
              return prev;
            }
            let matched = false;
            const updatedCalls = prev.tool_calls.map((tc) => {
              if (!matched && ev.call_id && tc.call_id === ev.call_id) {
                matched = true;
                return {
                  ...tc,
                  status: ev.error ? ("error" as const) : ("done" as const),
                  duration_ms:
                    ev.duration_ms !== null && ev.duration_ms !== undefined
                      ? ev.duration_ms
                      : tc.duration_ms,
                  summary: ev.summary ?? tc.summary,
                  referenced_finding_ids: dedupeStrings([
                    ...tc.referenced_finding_ids,
                    ...stepRefs,
                  ]),
                };
              }
              return tc;
            });

            if (!matched && ev.tool) {
              for (let idx = updatedCalls.length - 1; idx >= 0; idx -= 1) {
                if (
                  updatedCalls[idx].tool === ev.tool &&
                  updatedCalls[idx].status === "running"
                ) {
                  updatedCalls[idx] = {
                    ...updatedCalls[idx],
                    status: ev.error ? "error" : "done",
                    duration_ms:
                      ev.duration_ms !== null && ev.duration_ms !== undefined
                        ? ev.duration_ms
                        : updatedCalls[idx].duration_ms,
                    summary: ev.summary ?? updatedCalls[idx].summary,
                    referenced_finding_ids: dedupeStrings([
                      ...updatedCalls[idx].referenced_finding_ids,
                      ...stepRefs,
                    ]),
                  };
                  matched = true;
                  break;
                }
              }
            }

            if (!matched) {
              updatedCalls.push({
                call_id: ev.call_id ?? `call_${updatedCalls.length + 1}`,
                tool: ev.tool ?? "tool",
                arguments: ev.arguments ?? {},
                status: ev.error ? "error" : "done",
                duration_ms:
                  ev.duration_ms !== null && ev.duration_ms !== undefined
                    ? ev.duration_ms
                    : undefined,
                summary: ev.summary ?? undefined,
                referenced_finding_ids: dedupeStrings(stepRefs),
              });
            }

            let timelineMatched = false;
            const updatedTimeline: LiveTimelineNode[] = (prev.timeline ?? []).map(
              (node) => {
                if (
                  !timelineMatched &&
                  node.kind === "tool_call" &&
                  ev.call_id &&
                  node.call_id === ev.call_id
                ) {
                  timelineMatched = true;
                  return {
                    ...node,
                    status: ev.error ? ("error" as const) : ("done" as const),
                    duration_ms:
                      ev.duration_ms !== null && ev.duration_ms !== undefined
                        ? ev.duration_ms
                        : node.duration_ms,
                    summary: ev.summary ?? node.summary,
                    referenced_finding_ids: dedupeStrings([
                      ...node.referenced_finding_ids,
                      ...stepRefs,
                    ]),
                  };
                }
                return node;
              },
            );

            if (!timelineMatched && ev.tool) {
              for (let idx = updatedTimeline.length - 1; idx >= 0; idx -= 1) {
                const candidate = updatedTimeline[idx];
                if (
                  candidate.kind === "tool_call" &&
                  candidate.tool === ev.tool &&
                  candidate.status === "running"
                ) {
                  updatedTimeline[idx] = {
                    ...candidate,
                    status: ev.error ? "error" : "done",
                    duration_ms:
                      ev.duration_ms !== null && ev.duration_ms !== undefined
                        ? ev.duration_ms
                        : candidate.duration_ms,
                    summary: ev.summary ?? candidate.summary,
                    referenced_finding_ids: dedupeStrings([
                      ...candidate.referenced_finding_ids,
                      ...stepRefs,
                    ]),
                  };
                  timelineMatched = true;
                  break;
                }
              }
            }

            if (!timelineMatched) {
              const fallbackCallId =
                ev.call_id ?? `call_${updatedTimeline.length + 1}`;
              updatedTimeline.push({
                kind: "tool_call",
                key: fallbackCallId,
                round_index: roundIdx,
                call_id: fallbackCallId,
                tool: ev.tool || "tool",
                arguments: ev.arguments ?? {},
                status: ev.error ? "error" : "done",
                duration_ms:
                  ev.duration_ms !== null && ev.duration_ms !== undefined
                    ? ev.duration_ms
                    : undefined,
                summary: ev.summary ?? undefined,
                referenced_finding_ids: dedupeStrings(stepRefs),
              });
            }

            return {
              ...prev,
              tool_calls: updatedCalls,
              timeline: updatedTimeline,
              referenced_finding_ids: dedupeStrings([
                ...prev.referenced_finding_ids,
                ...stepRefs,
              ]),
            };
          });
          return;
        }

        if (ev.event_type === "answer_delta") {
          const delta = ev.delta ?? "";
          const now = Date.now();
          setLiveTurn((prev) => {
            if (!prev) {
              return prev;
            }
            const thinkingFinishedAt =
              prev.thinking_started_at !== null && prev.thinking_finished_at === null
                ? now
                : prev.thinking_finished_at;
            return {
              ...prev,
              thinking_finished_at: thinkingFinishedAt,
              timeline: closeStreamingReasoningNodes(prev.timeline, now),
              answer: prev.answer + delta,
            };
          });
          return;
        }

        if (ev.event_type === "turn_done") {
          terminalSeen = true;
          serverTurnId = ev.turn_id || serverTurnId;
          const finalRefs = ev.referenced_finding_ids ?? [];
          const now = Date.now();
          setLiveTurn((prev) => {
            if (!prev) {
              return prev;
            }
            const thinkingFinishedAt =
              prev.thinking_started_at !== null && prev.thinking_finished_at === null
                ? now
                : prev.thinking_finished_at;
            return {
              ...prev,
              turn_id: ev.turn_id || prev.turn_id,
              status: "done",
              thinking_finished_at: thinkingFinishedAt,
              timeline: closeStreamingReasoningNodes(prev.timeline, now),
              referenced_finding_ids: dedupeStrings([
                ...prev.referenced_finding_ids,
                ...finalRefs,
              ]),
            };
          });
          return;
        }

        if (ev.event_type === "turn_error") {
          terminalSeen = true;
          serverTurnId = ev.turn_id || serverTurnId;
          const errText = ev.error || getUiCopy(langRef.current).stream.turnFailed;
          const now = Date.now();
          setLiveTurn((prev) => {
            if (!prev) {
              return prev;
            }
            const thinkingFinishedAt =
              prev.thinking_started_at !== null && prev.thinking_finished_at === null
                ? now
                : prev.thinking_finished_at;
            return {
              ...prev,
              turn_id: ev.turn_id || prev.turn_id,
              status: "failed",
              error: errText,
              thinking_finished_at: thinkingFinishedAt,
              timeline: closeStreamingReasoningNodes(prev.timeline, now),
            };
          });
          setBanner({ kind: "error", message: errText });
          return;
        }

        if (ev.event_type === "turn_cancelled") {
          terminalSeen = true;
          serverTurnId = ev.turn_id || serverTurnId;
          const banners = getUiCopy(langRef.current).banners;
          const now = Date.now();
          setLiveTurn((prev) => {
            if (!prev) {
              return prev;
            }
            const thinkingFinishedAt =
              prev.thinking_started_at !== null && prev.thinking_finished_at === null
                ? now
                : prev.thinking_finished_at;
            return {
              ...prev,
              turn_id: ev.turn_id || prev.turn_id,
              status: "cancelled",
              thinking_finished_at: thinkingFinishedAt,
              timeline: closeStreamingReasoningNodes(prev.timeline, now),
            };
          });
          setBanner({
            kind: "info",
            message: banners.agentQueryCancelled,
          });
        }
      };

      const syncPersistedTurns = async (): Promise<void> => {
        try {
          const persisted = await client.listJobTurns(jobId);
          if (
            agentTurnSeqRef.current !== seq ||
            apiRef.current !== client ||
            activeJobIdRef.current !== jobId
          ) {
            return;
          }
          setTurns(persisted);
          const resolvedId = serverTurnId ?? liveTurnIdRef.current;
          if (resolvedId && persisted.some((t) => t.turn_id === resolvedId)) {
            setLiveTurn(null);
            liveTurnIdRef.current = null;
          }
        } catch {
        }
      };

      try {
        await client.streamAgentQuery(
          {
            job_id: jobId,
            question: trimmed,
            issue_id: effectiveIssueId ?? undefined,
            use_llm: useLlm,
          },
          handleEvent,
          controller.signal,
        );

        if (!controller.signal.aborted && agentTurnSeqRef.current === seq) {
          if (!terminalSeen) {
            const now = Date.now();
            setLiveTurn((prev) =>
              prev && prev.status === "running"
                ? {
                    ...prev,
                    status: "done",
                    thinking_finished_at:
                      prev.thinking_started_at !== null &&
                      prev.thinking_finished_at === null
                        ? now
                        : prev.thinking_finished_at,
                    timeline: closeStreamingReasoningNodes(prev.timeline, now),
                  }
                : prev,
            );
          }
          await syncPersistedTurns();
        }
      } catch (cause) {
        if (!controller.signal.aborted && agentTurnSeqRef.current === seq) {
          const banners = getUiCopy(langRef.current).banners;
          const msg = errorMessage(cause, banners.connectionLost);
          const now = Date.now();
          setLiveTurn((prev) =>
            prev
              ? {
                  ...prev,
                  status: "failed",
                  error: msg,
                  timeline: closeStreamingReasoningNodes(prev.timeline, now),
                }
              : prev,
          );
          setBanner({
            kind: "error",
            message: banners.agentStreamError(msg),
          });
          await syncPersistedTurns();
        }
      } finally {
        if (agentAbortRef.current === controller) {
          agentAbortRef.current = null;
        }
      }
    },
    [abortActiveAgentStream, activeResult?.job_id, selectedIssueId, useLlm],
  );

  const handleCancelTurn = useCallback(async (): Promise<void> => {
    const client = apiRef.current;
    const turnId = liveTurnIdRef.current;
    const jobId = activeJobIdRef.current;

    abortActiveAgentStream();
    const now = Date.now();
    setLiveTurn((prev) =>
      prev && prev.status === "running"
        ? {
            ...prev,
            status: "cancelled",
            thinking_finished_at:
              prev.thinking_started_at !== null && prev.thinking_finished_at === null
                ? now
                : prev.thinking_finished_at,
            timeline: closeStreamingReasoningNodes(prev.timeline, now),
          }
        : prev,
    );

    if (client && turnId && !turnId.startsWith("pending_")) {
      try {
        await client.cancelAgentTurn(turnId);
      } catch {
      }
      if (jobId) {
        try {
          const persisted = await client.listJobTurns(jobId);
          if (apiRef.current === client && activeJobIdRef.current === jobId) {
            setTurns(persisted);
            if (persisted.some((t) => t.turn_id === turnId)) {
              setLiveTurn(null);
              liveTurnIdRef.current = null;
            }
          }
        } catch {
        }
      }
    }
  }, [abortActiveAgentStream]);

  const syncPageForFinding = useCallback(
    (finding: CalibratedFinding | null): void => {
      const page = extractPrimaryFindingPage(finding);
      if (page === null || isSiPage(page)) {
        return;
      }
      setCurrentPage(clampPageIndex(page, overview?.page_count));
    },
    [overview?.page_count],
  );

  const handleSelectIssue = useCallback(
    (issue: AggregatedIssue): void => {
      setSelectedIssueId(issue.issue_id);
      const firstMember =
        issue.finding_ids
          .map((id) => findingsById.get(id))
          .find((f): f is CalibratedFinding => f !== undefined) ?? null;
      setSelectedFindingId(firstMember?.finding_id ?? null);
      setEvidenceOpen(true);
      setEvidenceTab("evidence");
      syncPageForFinding(firstMember);
    },
    [findingsById, syncPageForFinding],
  );

  const handleSelectFinding = useCallback(
    (finding: CalibratedFinding, parentIssueId?: string): void => {
      setSelectedFindingId(finding.finding_id);
      if (parentIssueId) {
        setSelectedIssueId(parentIssueId);
      } else if (activeResult) {
        const owner = activeResult.issues.find((issue) =>
          issue.finding_ids.includes(finding.finding_id),
        );
        if (owner) {
          setSelectedIssueId(owner.issue_id);
        }
      }
      setEvidenceOpen(true);
      setEvidenceTab("evidence");
      syncPageForFinding(finding);
    },
    [activeResult, syncPageForFinding],
  );

  const handleSelectFindingId = useCallback(
    (findingId: string): void => {
      const match = findingsById.get(findingId);
      if (!match) {
        const banners = getUiCopy(langRef.current).banners;
        setBanner({
          kind: "info",
          message: banners.findingNotInCurrentResult(findingId),
        });
        return;
      }
      handleSelectFinding(match);
    },
    [findingsById, handleSelectFinding],
  );

  const handleAskAboutIssue = useCallback(
    (issue: AggregatedIssue): void => {
      setSelectedIssueId(issue.issue_id);
      if (!selectedFindingId || !issue.finding_ids.includes(selectedFindingId)) {
        const firstMember =
          issue.finding_ids
            .map((id) => findingsById.get(id))
            .find((f): f is CalibratedFinding => f !== undefined) ?? null;
        if (firstMember) {
          setSelectedFindingId(firstMember.finding_id);
          syncPageForFinding(firstMember);
        }
      }
      setEvidenceOpen(true);
      window.requestAnimationFrame(() => {
        document
          .querySelector<HTMLTextAreaElement>('[data-testid="composer-input"]')
          ?.focus();
      });
    },
    [findingsById, selectedFindingId, syncPageForFinding],
  );

  const handleJumpToPage = useCallback(
    (page: number): void => {
      if (isSiPage(page)) {
        const currentLang = langRef.current;
        const banners = getUiCopy(currentLang).banners;
        setBanner({
          kind: "info",
          message: banners.siPageOutsideMainPdf(formatPageLabel(page, currentLang)),
        });
        return;
      }
      setCurrentPage(clampPageIndex(page, overview?.page_count));
      setEvidenceOpen(true);
      setEvidenceTab("pdf");
    },
    [overview?.page_count],
  );

  const handleVerifyStat = useCallback(
    (finding: CalibratedFinding): void => {
      let ownerIssueId: string | null = selectedIssueId;
      if (activeResult) {
        const owner = activeResult.issues.find((issue) =>
          issue.finding_ids.includes(finding.finding_id),
        );
        if (owner) {
          ownerIssueId = owner.issue_id;
          setSelectedIssueId(owner.issue_id);
        }
      }
      if (!isAsking && activeResult?.job_id) {
        const currentLang = langRef.current;
        const banners = getUiCopy(currentLang).banners;
        const localizedTitle = localizeFindingTitle(finding.title, currentLang);
        void handleAsk(
          banners.verifyStatPrompt(`${localizedTitle} (${finding.finding_id})`),
          ownerIssueId,
        );
      } else {
        document
          .querySelector<HTMLTextAreaElement>('[data-testid="composer-input"]')
          ?.focus();
      }
    },
    [activeResult, handleAsk, isAsking, selectedIssueId],
  );

  const handleEvidencePanelResize = useCallback((panelSize: PanelSize): void => {
    if (Number.isFinite(panelSize.inPixels) && panelSize.inPixels > 0) {
      const measured = Math.round(panelSize.inPixels);
      drawerWidthRef.current = measured;
      setLiveEvidenceDrawerWidth((prev) => (prev === measured ? prev : measured));
    }
  }, []);

  const handlePanelLayoutChanged = useCallback(
    (_layout: Layout, meta: LayoutChangedMeta): void => {
      if (!meta.isUserInteraction) {
        return;
      }
      const measured =
        evidencePanelRef.current?.getSize().inPixels ?? drawerWidthRef.current;
      if (Number.isFinite(measured) && measured > 0) {
        const actualPx = Math.round(measured);
        const clamped = clampEvidenceDrawerWidth(
          actualPx,
          window.innerWidth,
          leftRailOpenRef.current,
        );
        drawerWidthRef.current = actualPx;
        setLiveEvidenceDrawerWidth((prev) =>
          prev === actualPx ? prev : actualPx,
        );
        handleUpdateSettings({ evidenceDrawerWidth: clamped });
      }
    },
    [handleUpdateSettings],
  );

  const handleEvidenceTabChange = useCallback((value: string): void => {
    if (value === "evidence" || value === "pdf" || value === "tables") {
      setEvidenceTab(value);
    }
  }, []);

  const activeModality = modalityLabel(activeFinding, lang);

  const renderEvidenceTab = (): React.JSX.Element => {
    if (!api) {
      return (
        <div className="min-h-0 flex-1 overflow-y-auto bg-inspector p-3">
          <Card className="items-center gap-2 p-7 text-center">
            <Loader2
              className="size-6 animate-spin text-foreground"
              aria-hidden
            />
            <p className="m-0 text-[13.5px] font-semibold text-foreground">
              {ui.drawer.initializingTitle}
            </p>
            <p className="m-0 text-xs text-muted-foreground">
              {ui.drawer.initializingSubtitle}
            </p>
          </Card>
        </div>
      );
    }

    if (loadingJobResult) {
      return (
        <div className="min-h-0 flex-1 overflow-y-auto bg-inspector p-3">
          <Card className="items-center gap-2 p-7 text-center">
            <Loader2
              className="size-6 animate-spin text-foreground"
              aria-hidden
            />
            <p className="m-0 text-[13.5px] font-semibold text-foreground">
              {ui.drawer.loadingTitle}
            </p>
            <p className="m-0 text-xs text-muted-foreground">
              {ui.drawer.loadingSubtitle}
            </p>
          </Card>
        </div>
      );
    }

    if (activeFinding) {
      const kind = activeFinding.evidence.kind;
      if (kind === "image_pair" || kind === "image_region") {
        return (
          <div className="min-h-0 flex-1 overflow-y-auto bg-inspector p-3">
            <ImageForensicsCanvas
              api={api}
              finding={activeFinding}
              onJumpToPage={handleJumpToPage}
              language={lang}
            />
          </div>
        );
      }
      if (kind === "table_relation") {
        return (
          <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-inspector">
            <TableEvidenceViewer
              api={api}
              docHash={activeDocHash}
              overview={overview}
              activeFinding={activeFinding}
              onJumpToPage={handleJumpToPage}
              language={lang}
            />
          </div>
        );
      }
      return (
        <div className="min-h-0 flex-1 overflow-y-auto bg-inspector p-3">
          <StatAndTextInspector
            finding={activeFinding}
            onJumpToPage={handleJumpToPage}
            onVerifyStat={handleVerifyStat}
            language={lang}
          />
        </div>
      );
    }

    if (activeResult) {
      const VerdictIcon =
        activeResult.verdict === "clean"
          ? ShieldCheck
          : activeResult.verdict === "flagged"
            ? ShieldAlert
            : ShieldQuestion;
      const verdictIconClass =
        activeResult.verdict === "clean"
          ? "text-verdict-clean"
          : activeResult.verdict === "flagged"
            ? "text-verdict-flagged"
            : "text-verdict-suspect";
      const verdictBadgeVariant =
        activeResult.verdict === "clean"
          ? "verdictClean"
          : activeResult.verdict === "flagged"
            ? "verdictFlagged"
            : "verdictSuspect";

      return (
        <div className="min-h-0 flex-1 overflow-y-auto bg-inspector p-3">
          <Card className="gap-3.5 p-4">
            <div className="flex flex-wrap items-center gap-2.5">
              <VerdictIcon
                className={cn("size-5 shrink-0", verdictIconClass)}
                aria-hidden
              />
              <div className="min-w-0 flex-1">
                <h2
                  className="m-0 truncate font-serif text-base font-semibold text-foreground"
                  title={
                    overview?.source_filename ||
                    ui.drawer.screenedDocumentFallback
                  }
                >
                  {overview?.source_filename ||
                    ui.drawer.screenedDocumentFallback}
                </h2>
                <div className="font-mono text-[11px] text-muted-foreground tabular-nums">
                  {lang === "zh"
                    ? `任务 ${activeResult.job_id} · 文档 ${activeResult.doc_hash.slice(0, 14)}…`
                    : `job ${activeResult.job_id} · doc ${activeResult.doc_hash.slice(0, 14)}…`}
                </div>
              </div>
              <Badge
                variant={verdictBadgeVariant}
                className="font-mono text-[11px] tabular-nums"
              >
                {getVerdictLabel(activeResult.verdict, lang)} ·{" "}
                {activeResult.score.toFixed(3)}
              </Badge>
            </div>

            <div className="grid grid-cols-2 gap-2">
              <div className="rounded-md border border-border bg-muted px-2.5 py-2">
                <div className="text-[10.5px] font-medium tracking-wider text-muted-foreground uppercase">
                  {ui.drawer.metricPages}
                </div>
                <div className="font-mono text-[17px] font-bold text-foreground tabular-nums">
                  {overview?.page_count ?? "—"}
                </div>
              </div>
              <div className="rounded-md border border-border bg-muted px-2.5 py-2">
                <div className="text-[10.5px] font-medium tracking-wider text-muted-foreground uppercase">
                  {ui.drawer.metricImages}
                </div>
                <div className="font-mono text-[17px] font-bold text-foreground tabular-nums">
                  {overview?.image_count ?? "—"}
                </div>
              </div>
              <div className="rounded-md border border-border bg-muted px-2.5 py-2">
                <div className="text-[10.5px] font-medium tracking-wider text-muted-foreground uppercase">
                  {ui.drawer.metricTables}
                </div>
                <div className="font-mono text-[17px] font-bold text-foreground tabular-nums">
                  {overview?.table_count ?? "—"}
                </div>
              </div>
              <div className="rounded-md border border-border bg-muted px-2.5 py-2">
                <div className="text-[10.5px] font-medium tracking-wider text-muted-foreground uppercase">
                  {ui.drawer.metricFindings}
                </div>
                <div className="font-mono text-[17px] font-bold text-foreground tabular-nums">
                  {activeResult.finding_count}
                </div>
              </div>
            </div>

            <p className="m-0 text-xs leading-relaxed text-muted-foreground">
              {activeResult.finding_count > 0
                ? ui.drawer.hasFindingsHint
                : ui.drawer.cleanHint}
            </p>

            <div className="flex flex-wrap gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setEvidenceTab("pdf")}
                disabled={!activeDocHash}
              >
                <BookOpen className="size-3.5" aria-hidden />
                {ui.drawer.browsePdfPages}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setEvidenceTab("tables")}
                disabled={!overview || overview.table_count === 0}
              >
                <Table2 className="size-3.5" aria-hidden />
                {ui.drawer.sourceDataTables}
              </Button>
            </div>
          </Card>
        </div>
      );
    }

    return (
      <div className="min-h-0 flex-1 overflow-y-auto bg-inspector p-3">
        <Card className="gap-3 rounded-lg border border-border bg-card p-4">
          <div className="flex items-start gap-2.5">
            <div className="flex size-8 shrink-0 items-center justify-center rounded-md border border-border bg-muted text-foreground">
              <FileSearch2 className="size-4" aria-hidden />
            </div>
            <div className="min-w-0">
              <h2 className="m-0 font-serif text-base font-semibold text-foreground">
                {ui.drawer.emptyTitle}
              </h2>
              <p className="mt-0.5 mb-0 text-xs leading-relaxed text-muted-foreground">
                {ui.drawer.emptySubtitle}
              </p>
            </div>
          </div>

          <div className="flex flex-col gap-2 text-xs">
            <div className="rounded-md border border-border bg-muted px-3 py-2.5">
              <div className="font-semibold text-foreground">
                {ui.drawer.cardImageTitle}
              </div>
              <p className="mt-0.5 mb-0 text-muted-foreground">
                {ui.drawer.cardImageDesc}
              </p>
            </div>
            <div className="rounded-md border border-border bg-muted px-3 py-2.5">
              <div className="font-semibold text-foreground">
                {ui.drawer.cardStatTitle}
              </div>
              <p className="mt-0.5 mb-0 text-muted-foreground">
                {ui.drawer.cardStatDesc}
              </p>
            </div>
            <div className="rounded-md border border-border bg-muted px-3 py-2.5">
              <div className="font-semibold text-foreground">
                {ui.drawer.cardTableTitle}
              </div>
              <p className="mt-0.5 mb-0 text-muted-foreground">
                {ui.drawer.cardTableDesc}
              </p>
            </div>
          </div>
        </Card>
      </div>
    );
  };

  const bannerDotClass =
    banner?.kind === "error"
      ? "bg-sev-high"
      : banner?.kind === "warning"
        ? "bg-sev-medium"
        : "bg-foreground";

  return (
    <TooltipProvider delayDuration={300}>
      <div
        className={cn(
          "relative flex h-screen w-screen flex-col overflow-hidden bg-background text-foreground",
          isTauri && !isMaximized && "border border-border",
        )}
        data-maximized={isMaximized ? "true" : undefined}
      >
        <TitleBar
          leftRailOpen={leftRailOpen}
          onToggleLeftRail={() => setLeftRailOpen((prev) => !prev)}
          leftRailWidth={LEFT_RAIL_WIDTH}
          evidenceOpen={evidenceOpen}
          onToggleEvidence={() => setEvidenceOpen((prev) => !prev)}
          evidenceDrawerWidth={
            liveEvidenceDrawerWidth > 0
              ? liveEvidenceDrawerWidth + RESIZABLE_HANDLE_WIDTH
              : undefined
          }
          activeFilename={activeFilename}
          activeVerdict={activeResult?.verdict ?? null}
          activeCoverage={activeResult?.evidence_coverage ?? null}
          isRunning={isRunning}
          connecting={connecting}
          backendInfo={backendInfo}
          health={health}
          detectorCount={detectors.length}
          onRestartBackend={() => void bootstrapBackend(true)}
          onReconnectBackend={() => void bootstrapBackend(false)}
          settings={settings}
          onUpdateSettings={handleUpdateSettings}
          isTauri={isTauri}
        />

        {banner ? (
          <div
            className="flex flex-none items-center justify-between gap-2.5 border-b border-border bg-muted px-3.5 py-2 text-xs font-medium text-foreground"
            role={banner.kind === "error" ? "alert" : "status"}
          >
            <span className="inline-flex min-w-0 items-center gap-2">
              <span
                aria-hidden
                className={cn("size-1.5 shrink-0 rounded-full", bannerDotClass)}
              />
              <span className="break-words">{banner.message}</span>
            </span>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              className="shrink-0 text-foreground-secondary hover:bg-accent hover:text-foreground"
              aria-label={ui.banners.dismissNotification}
              onClick={() => setBanner(null)}
            >
              <X className="size-3.5" aria-hidden />
            </Button>
          </div>
        ) : null}

        <div className="flex min-h-0 flex-1 overflow-hidden bg-background">
          {leftRailOpen ? (
            <LeftCaseRail
              jobs={jobs}
              jobsLoading={jobsLoading}
              activeJobId={runningJobId ?? activeJobId}
              activeResult={activeResult}
              coverageByJobId={coverageByJobId}
              selectedIssueId={selectedIssueId}
              selectedFindingId={selectedFindingId}
              onNewScreening={handleNewScreening}
              onSelectJob={handleSelectHistoryJob}
              onRefreshJobs={() => {
                if (api) {
                  void refreshJobs(api);
                }
              }}
              onSelectIssue={handleSelectIssue}
              onSelectFinding={handleSelectFinding}
              onAskAboutIssue={handleAskAboutIssue}
              language={lang}
            />
          ) : null}

          <ResizablePanelGroup
            orientation="horizontal"
            id="manusift-workbench-panels"
            className="min-h-0 min-w-0 flex-1"
            onLayoutChanged={handlePanelLayoutChanged}
          >
            <ResizablePanel
              id="center"
              minSize={MIN_CENTER_WIDTH}
              groupResizeBehavior="preserve-relative-size"
              className="flex min-h-0 min-w-0 flex-col overflow-hidden bg-background"
            >
              <main
                className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background"
                aria-label={
                  lang === "zh"
                    ? "科研诚信取证工作区"
                    : "Forensic Investigation Workspace"
                }
              >
                <InvestigationStream
                  isRunning={isRunning}
                  progressEvent={progressEvent}
                  activeResult={activeResult}
                  overview={overview}
                  loadingJobResult={loadingJobResult}
                  turns={turns}
                  liveTurn={liveTurn}
                  autoScreenOnDrop={settings.autoScreenOnDrop}
                  onCancelScreen={() => void handleCancelScreen()}
                  onPickPdf={() => void handlePickPdf()}
                  onSelectIssue={handleSelectIssue}
                  onSelectFindingId={handleSelectFindingId}
                  onRunQuickPrompt={(prompt) => void handleAsk(prompt)}
                  onCancelTurn={() => void handleCancelTurn()}
                  language={lang}
                  screeningSteps={screeningSteps}
                  screeningElapsedMs={screeningElapsedMs}
                  api={api}
                  onJumpToPage={handleJumpToPage}
                  onRefreshActiveJob={handleRefreshActiveJob}
                />

                {!isTauri && showManualCompanion ? (
                  <form
                    onSubmit={handleAddManualCompanion}
                    className="mx-auto mb-1 flex w-[calc(100%-40px)] max-w-[780px] flex-none items-center gap-2 rounded-lg border border-border bg-muted px-2.5 py-1.5"
                  >
                    <label
                      htmlFor="ms-manual-companion"
                      className="shrink-0 text-xs font-semibold whitespace-nowrap text-muted-foreground"
                    >
                      {ui.composer.sourceDataPathLabel}
                    </label>
                    <Input
                      id="ms-manual-companion"
                      className="h-7 flex-1 font-mono text-xs"
                      type="text"
                      placeholder="D:\papers\source_data.xlsx"
                      value={manualCompanionDraft}
                      disabled={isRunning}
                      onChange={(event) => setManualCompanionDraft(event.target.value)}
                    />
                    <Button
                      type="submit"
                      size="xs"
                      disabled={isRunning || manualCompanionDraft.trim().length === 0}
                    >
                      <Plus className="size-3" aria-hidden />
                      {ui.composer.add}
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="xs"
                      onClick={() => setShowManualCompanion(false)}
                    >
                      {ui.composer.done}
                    </Button>
                  </form>
                ) : null}

                <WorkbenchComposer
                  api={api}
                  isTauri={isTauri}
                  pdfPath={pdfPath}
                  onPdfPathChange={setPdfPath}
                  companionPaths={companionPaths}
                  onCompanionPathsChange={setCompanionPaths}
                  tier={tier}
                  onTierChange={setTier}
                  isRunning={isRunning}
                  onStartScreen={() => void handleStartScreen()}
                  onCancelScreen={() => void handleCancelScreen()}
                  onPickPdf={() => void handlePickPdf()}
                  onPickCompanions={() => void handlePickCompanions()}
                  activeJobId={activeResult?.job_id ?? null}
                  activeDocHash={activeDocHash}
                  selectedIssue={selectedIssue}
                  onClearSelectedIssue={() => setSelectedIssueId(null)}
                  useLlm={useLlm}
                  onUseLlmChange={setUseLlm}
                  isAsking={isAsking}
                  onAsk={(question) => void handleAsk(question)}
                  onCancelTurn={() => void handleCancelTurn()}
                  availableDetectors={detectors}
                  onSelectFindingId={handleSelectFindingId}
                  language={lang}
                />
              </main>
            </ResizablePanel>

            {evidenceOpen ? (
              <>
                <ResizableHandle
                  withHandle
                  data-testid="evidence-splitter"
                  aria-label={ui.drawer.resizeAria}
                />

                <ResizablePanel
                  id="evidence"
                  panelRef={evidencePanelRef}
                  defaultSize={evidenceDrawerWidth}
                  minSize={MIN_DRAWER_WIDTH}
                  maxSize="65%"
                  groupResizeBehavior="preserve-pixel-size"
                  onResize={handleEvidencePanelResize}
                  className="flex min-h-0 min-w-0 flex-col overflow-hidden bg-inspector"
                >
                  <aside
                    className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-inspector"
                    data-testid="evidence-drawer"
                    aria-label={ui.drawer.ariaLabel}
                  >
                    <Tabs
                      value={evidenceTab}
                      onValueChange={handleEvidenceTabChange}
                      className="flex h-full min-h-0 flex-1 flex-col overflow-hidden bg-inspector"
                    >
                      <TabsList
                        variant="line"
                        aria-label={ui.drawer.tabsAria}
                        className="h-9 w-full shrink-0 justify-start gap-0 overflow-x-auto overflow-y-hidden border-b border-border bg-inspector-header px-1.5 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
                      >
                        <TabsTrigger
                          value="evidence"
                          className="shrink-0 gap-1 px-2 text-xs hover:bg-accent/70"
                        >
                          <Layers className="size-3.5 shrink-0" aria-hidden />
                          {ui.drawer.tabEvidence}
                          {activeModality ? (
                            <Badge
                              variant="outline"
                              className="h-4 border-border bg-card px-1 py-0 text-[10px] leading-none font-medium tracking-normal text-foreground-secondary normal-case"
                            >
                              {activeModality}
                            </Badge>
                          ) : null}
                        </TabsTrigger>

                        <TabsTrigger
                          value="pdf"
                          className="shrink-0 gap-1 px-2 text-xs hover:bg-accent/70"
                        >
                          <BookOpen className="size-3.5 shrink-0" aria-hidden />
                          {ui.drawer.tabPdf}
                          {overview && overview.page_count > 0 ? (
                            <Badge
                              variant="outline"
                              className="h-4 border-border bg-card px-1 py-0 font-mono text-[10px] leading-none font-medium tracking-normal text-foreground-secondary normal-case tabular-nums"
                            >
                              {formatPageBadge(currentPage, overview.page_count, lang)}
                            </Badge>
                          ) : null}
                        </TabsTrigger>

                        <TabsTrigger
                          value="tables"
                          className="shrink-0 gap-1 px-2 text-xs hover:bg-accent/70"
                        >
                          <Table2 className="size-3.5 shrink-0" aria-hidden />
                          {ui.drawer.tabTables}
                          {overview ? (
                            <Badge
                              variant="outline"
                              className="h-4 border-border bg-card px-1 py-0 font-mono text-[10px] leading-none font-medium tracking-normal text-foreground-secondary normal-case tabular-nums"
                            >
                              {overview.table_count}
                            </Badge>
                          ) : null}
                        </TabsTrigger>
                      </TabsList>

                      <TabsContent
                        value="evidence"
                        className="flex min-h-0 flex-1 flex-col overflow-hidden bg-inspector data-[state=inactive]:hidden"
                      >
                        {renderEvidenceTab()}
                      </TabsContent>

                      <TabsContent
                        value="pdf"
                        className="flex min-h-0 flex-1 flex-col overflow-hidden bg-inspector data-[state=inactive]:hidden"
                      >
                        {api ? (
                          <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-inspector">
                            <PdfPageViewer
                              api={api}
                              docHash={activeDocHash}
                              pageCount={overview?.page_count ?? 0}
                              page={currentPage}
                              onPageChange={setCurrentPage}
                              highlightBoxes={pageHighlightBoxes}
                              language={lang}
                            />
                          </div>
                        ) : (
                          <div className="min-h-0 flex-1 overflow-y-auto bg-inspector p-3">
                            <p className="m-0 text-xs text-muted-foreground">
                              {ui.drawer.connectingBackend}
                            </p>
                          </div>
                        )}
                      </TabsContent>

                      <TabsContent
                        value="tables"
                        className="flex min-h-0 flex-1 flex-col overflow-hidden bg-inspector data-[state=inactive]:hidden"
                      >
                        {api ? (
                          <div className="flex min-h-0 flex-1 flex-col overflow-hidden bg-inspector">
                            <TableEvidenceViewer
                              api={api}
                              docHash={activeDocHash}
                              overview={overview}
                              activeFinding={activeFinding}
                              onJumpToPage={handleJumpToPage}
                              language={lang}
                            />
                          </div>
                        ) : (
                          <div className="min-h-0 flex-1 overflow-y-auto bg-inspector p-3">
                            <p className="m-0 text-xs text-muted-foreground">
                              {ui.drawer.connectingBackend}
                            </p>
                          </div>
                        )}
                      </TabsContent>
                    </Tabs>
                  </aside>
                </ResizablePanel>
              </>
            ) : null}
          </ResizablePanelGroup>
        </div>

        {dragHoverPaths !== null ? (
          <div
            className="pointer-events-none fixed inset-0 z-50 flex items-center justify-center border-2 border-dashed border-foreground/40 bg-background/90 p-6 backdrop-blur-xs"
            data-testid="drop-overlay"
            aria-live="polite"
          >
            <div className="flex max-w-[460px] min-w-[320px] flex-col items-center justify-center gap-2.5 rounded-xl border border-border bg-card px-8 py-7 text-center shadow-sm">
              <div className="flex size-11 items-center justify-center rounded-xl border border-border bg-muted text-foreground">
                <FileUp className="size-5" aria-hidden />
              </div>
              <div className="text-[15px] font-semibold text-foreground">
                {settings.autoScreenOnDrop
                  ? ui.dropOverlay.titleAutoScreen
                  : ui.dropOverlay.titleAttachOnly}
              </div>
              <div className="text-xs text-muted-foreground">
                {dragHoverPaths.length === 1
                  ? basename(dragHoverPaths[0])
                  : `${dragHoverPaths.length} ${ui.dropOverlay.filesReadySuffix}`}
              </div>
              <Badge
                variant={settings.autoScreenOnDrop ? "outline" : "secondary"}
                className="mt-0.5 text-[10.5px] font-medium tracking-normal normal-case"
              >
                {ui.dropOverlay.autoScreenPrefix}{" "}
                {settings.autoScreenOnDrop
                  ? ui.dropOverlay.on
                  : ui.dropOverlay.off}
              </Badge>
            </div>
          </div>
        ) : null}
      </div>
    </TooltipProvider>
  );
}
