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
  AlertCircle,
  BookOpen,
  FileSearch2,
  FileUp,
  Info,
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
  clampPageIndex,
  extractPrimaryFindingPage,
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
  HealthResponse,
  JobProgressEvent,
  JobSummary,
  LiveAgentTurn,
  ScreenResult,
  Severity,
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

function clampEvidenceDrawerWidth(width: number, viewportWidth?: number): number {
  const vw =
    typeof viewportWidth === "number" && Number.isFinite(viewportWidth)
      ? viewportWidth
      : typeof window !== "undefined"
        ? window.innerWidth
        : 1440;
  const maxWidth = Math.max(MIN_DRAWER_WIDTH, Math.min(MAX_DRAWER_WIDTH, vw - 460));
  const safe = Number.isFinite(width) ? Math.round(width) : MIN_DRAWER_WIDTH;
  return Math.min(maxWidth, Math.max(MIN_DRAWER_WIDTH, safe));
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

function extractPageHighlightBoxes(
  finding: CalibratedFinding | null,
  page: number,
): Array<{ bbox: BBox; label?: string; severity?: Severity }> {
  if (!finding) {
    return [];
  }
  const isPageSpace = (bbox: BBox): boolean =>
    bbox.coord_space === "pdf_pt" || bbox.coord_space === "normalized";

  const boxes: Array<{ bbox: BBox; label?: string; severity?: Severity }> = [];
  const ev = finding.evidence;
  if (ev.kind === "image_pair") {
    const pageA = normalizeFindingPage(ev.page_a, finding, "a");
    const pageB = normalizeFindingPage(ev.page_b, finding, "b");
    if (pageA === page && ev.bbox_a && isPageSpace(ev.bbox_a)) {
      boxes.push({
        bbox: ev.bbox_a,
        label: "Region A",
        severity: finding.severity,
      });
    }
    if (pageB === page && ev.bbox_b && isPageSpace(ev.bbox_b)) {
      boxes.push({
        bbox: ev.bbox_b,
        label: "Region B",
        severity: finding.severity,
      });
    }
  } else if (ev.kind === "image_region" && ev.regions) {
    const evPage = normalizeFindingPage(ev.page, finding, "single");
    if (evPage === page) {
      ev.regions.forEach((bbox, idx) => {
        if (isPageSpace(bbox)) {
          boxes.push({
            bbox,
            label: `Region ${idx + 1}`,
            severity: finding.severity,
          });
        }
      });
    }
  } else if (ev.kind === "text_span" && ev.bbox && isPageSpace(ev.bbox)) {
    const evPage = normalizeFindingPage(ev.page, finding, "single");
    if (evPage === page) {
      boxes.push({
        bbox: ev.bbox,
        label: ev.phrase ? `Text: ${ev.phrase.slice(0, 24)}` : "Text span",
        severity: finding.severity,
      });
    }
  }
  return boxes;
}

function modalityLabel(finding: CalibratedFinding | null): string | null {
  if (!finding) {
    return null;
  }
  switch (finding.evidence.kind) {
    case "image_pair":
      return "Image Pair";
    case "image_region":
      return "Image Region";
    case "table_relation":
      return "Table Relation";
    case "stat_check":
      return "Stat Check";
    case "text_span":
      return "Text Span";
    case "metadata":
      return "Metadata";
    case "generic":
      return "Evidence";
  }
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
    clampEvidenceDrawerWidth(settings.evidenceDrawerWidth),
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

  const [jobs, setJobs] = useState<JobSummary[]>([]);
  const [jobsLoading, setJobsLoading] = useState(false);
  const [activeJobId, setActiveJobId] = useState<string | null>(null);
  const [activeResult, setActiveResult] = useState<ScreenResult | null>(null);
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
  const bootSeqRef = useRef(0);
  const loadSeqRef = useRef(0);
  const jobsSeqRef = useRef(0);
  const agentTurnSeqRef = useRef(0);
  const activeDocHashRef = useRef<string | null>(null);
  const lastLoadedDocHashRef = useRef<string | null>(null);
  const activeJobIdRef = useRef<string | null>(null);
  const liveTurnIdRef = useRef<string | null>(null);
  const settingsRef = useRef<WorkbenchSettings>(settings);
  const isRunningRef = useRef<boolean>(isRunning);
  const pdfPathRef = useRef<string>(pdfPath);
  const companionPathsRef = useRef<string[]>(companionPaths);
  const drawerWidthRef = useRef<number>(evidenceDrawerWidth);
  const evidencePanelRef = useRef<PanelImperativeHandle | null>(null);

  const activeDocHash = activeResult?.doc_hash ?? overview?.doc_hash ?? null;
  activeDocHashRef.current = activeDocHash;
  activeJobIdRef.current = activeResult?.job_id ?? activeJobId;
  settingsRef.current = settings;
  isRunningRef.current = isRunning;
  pdfPathRef.current = pdfPath;
  companionPathsRef.current = companionPaths;
  drawerWidthRef.current = evidenceDrawerWidth;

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
          );
        }
        settingsRef.current = next;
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
        const clamped = clampEvidenceDrawerWidth(patch.evidenceDrawerWidth);
        drawerWidthRef.current = clamped;
        setEvidenceDrawerWidth(clamped);
      }
    },
    [],
  );

  const abortActiveStream = useCallback((): void => {
    if (sseAbortRef.current) {
      sseAbortRef.current.abort();
      sseAbortRef.current = null;
    }
  }, []);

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
      setEvidenceDrawerWidth((prev) =>
        clampEvidenceDrawerWidth(prev, window.innerWidth),
      );
    };
    window.addEventListener("resize", onResize);
    return () => {
      window.removeEventListener("resize", onResize);
    };
  }, []);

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
          setBanner({
            kind: "warning",
            message: `Loaded screening findings, but document overview failed: ${errorMessage(overviewRes.reason, "unavailable")}`,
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
        setBanner({
          kind: "error",
          message: `Failed to load result for job ${jobId}: ${errorMessage(cause, "unknown error")}`,
        });
      } finally {
        if (loadSeqRef.current === seq) {
          setLoadingJobResult(false);
        }
      }
    },
    [abortActiveAgentStream, refreshHealth, refreshJobs],
  );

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

      let terminalSeen = false;

      try {
        await client.subscribeJobEvents(
          jobId,
          (event) => {
            if (controller.signal.aborted) {
              return;
            }
            setProgressEvent(event);

            if (event.event_type === "job_done") {
              terminalSeen = true;
              isRunningRef.current = false;
              setIsRunning(false);
              setRunningJobId(null);
              void loadCompletedJob(client, jobId, docHash);
            } else if (event.event_type === "job_failed") {
              terminalSeen = true;
              isRunningRef.current = false;
              setIsRunning(false);
              setRunningJobId(null);
              setBanner({
                kind: "error",
                message: event.message || `Screening job ${jobId} failed.`,
              });
              void refreshJobs(client);
              void refreshHealth(client);
            } else if (event.event_type === "job_cancelled") {
              terminalSeen = true;
              isRunningRef.current = false;
              setIsRunning(false);
              setRunningJobId(null);
              setBanner({
                kind: "warning",
                message: event.message || `Screening job ${jobId} was cancelled.`,
              });
              void refreshJobs(client);
              void refreshHealth(client);
            }
          },
          controller.signal,
        );

        if (!controller.signal.aborted && !terminalSeen) {
          try {
            const summary = await client.getJob(jobId);
            if (controller.signal.aborted) {
              return;
            }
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
                message: summary.error || `Screening job ${jobId} failed.`,
              });
              void refreshJobs(client);
            } else if (summary.status === "cancelled") {
              isRunningRef.current = false;
              setIsRunning(false);
              setRunningJobId(null);
              setBanner({
                kind: "warning",
                message: `Screening job ${jobId} was cancelled.`,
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
          isRunningRef.current = false;
          setIsRunning(false);
          setRunningJobId(null);
          setBanner({
            kind: "error",
            message: `Event stream error for job ${jobId}: ${errorMessage(cause, "connection lost")}`,
          });
          void refreshJobs(client);
        }
      } finally {
        if (sseAbortRef.current === controller) {
          sseAbortRef.current = null;
        }
      }
    },
    [abortActiveStream, loadCompletedJob, refreshHealth, refreshJobs],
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
        setBanner({
          kind: "info",
          message: isTauri
            ? "Restarting local ManuSift sidecar…"
            : "Reconnecting to ManuSift backend…",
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
        setBanner({
          kind: "error",
          message: `Could not resolve backend connection: ${errorMessage(cause, "host bridge error")}`,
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
      setBanner({
        kind: "error",
        message: `Backend at ${info.base_url} did not respond to /health (${errorMessage(lastHealthError, "unreachable")}).`,
      });
    },
    [abortActiveAgentStream, abortActiveStream, isTauri],
  );

  useEffect(() => {
    void bootstrapBackend(false);
    return () => {
      bootAbortRef.current?.abort();
      sseAbortRef.current?.abort();
      agentAbortRef.current?.abort();
      apiRef.current?.revokeAll();
    };
  }, [bootstrapBackend]);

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
    () => extractPageHighlightBoxes(activeFinding, currentPage),
    [activeFinding, currentPage],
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
        setBanner({
          kind: "error",
          message: `Failed to submit screening job: ${errorMessage(cause, "request rejected")}`,
        });
      }
    },
    [abortActiveAgentStream, abortActiveStream, refreshJobs, subscribeToJob],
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
    try {
      const resp = await client.cancelJob(targetJobId);
      setBanner({
        kind: "warning",
        message: resp.cancelled
          ? `Cancelled job ${targetJobId} (${Math.round(resp.cancel_ms)} ms).`
          : `Cancel requested for job ${targetJobId}.`,
      });
      void refreshJobs(client);
      void refreshHealth(client);
    } catch (cause) {
      setBanner({
        kind: "error",
        message: `Cancel request failed: ${errorMessage(cause, "unknown error")}`,
      });
    }
  }, [abortActiveStream, activeJobId, refreshHealth, refreshJobs, runningJobId]);

  const handleDroppedPaths = useCallback(
    (rawPaths: string[]): void => {
      const cleaned = dedupeStrings(rawPaths);
      if (cleaned.length === 0) {
        return;
      }

      const droppedPdfs = cleaned.filter(isPdfPath);
      const droppedSheets = cleaned.filter(isCompanionSpreadsheetPath);

      if (droppedPdfs.length === 0 && droppedSheets.length === 0) {
        setBanner({
          kind: "warning",
          message:
            "Unsupported file type dropped. Drop a .pdf manuscript and/or .xlsx, .xls, or .csv Source Data files.",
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
          message: `Attached ${droppedSheets.length} Source Data file${droppedSheets.length === 1 ? "" : "s"}. Drop or browse a PDF manuscript to start screening.`,
        });
        return;
      }

      const currentSettings = settingsRef.current;
      if (currentSettings.autoScreenOnDrop) {
        if (isRunningRef.current) {
          setBanner({
            kind: "info",
            message:
              "A screening job is already running — dropped file(s) were staged in the composer for your next run.",
          });
          return;
        }
        if (!apiRef.current) {
          setBanner({
            kind: "info",
            message:
              "Attached dropped file(s). Waiting for the local backend to finish connecting.",
          });
          return;
        }
        setTier(currentSettings.defaultTier);
        void startScreenWith(nextPdfPath, nextCompanions, currentSettings.defaultTier);
      } else {
        setBanner({
          kind: "info",
          message:
            "Attached dropped file(s). Auto-screen on drop is off in Settings — click Screen when ready.",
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
      setBanner({
        kind: "info",
        message:
          "Browser mode cannot open a native file path dialog — paste a local PDF path directly into the composer Path input.",
      });
      return;
    }
    try {
      const picked = await pickPdfFile();
      if (picked) {
        setPdfPath(picked);
      }
    } catch (cause) {
      setBanner({
        kind: "error",
        message: `PDF picker failed: ${errorMessage(cause, "unable to open file dialog")}`,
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
      setBanner({
        kind: "error",
        message: `Companion file picker failed: ${errorMessage(cause, "unable to open file dialog")}`,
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
      setBanner({
        kind: "info",
        message:
          "A screening job is currently running. Cancel it first or drop files to stage your next screening.",
      });
      return;
    }
    loadSeqRef.current += 1;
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
  }, [abortActiveAgentStream]);

  const handleSelectHistoryJob = useCallback(
    (job: JobSummary): void => {
      const client = apiRef.current;
      if (!client) {
        return;
      }
      if (job.status === "done") {
        setBanner(null);
        setPdfPath(job.pdf_path);
        void loadCompletedJob(client, job.job_id, job.doc_hash);
        return;
      }
      if (job.status === "running" || job.status === "queued") {
        setBanner({
          kind: "info",
          message: `Attached live progress stream to running job ${job.job_id}.`,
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
          message: `Job ${job.job_id} (${basename(job.pdf_path)}) failed: ${job.error || "no error details recorded."}`,
        });
        return;
      }
      setBanner({
        kind: "warning",
        message: `Job ${job.job_id} (${basename(job.pdf_path)}) was cancelled and has no screening result.`,
      });
    },
    [abortActiveAgentStream, loadCompletedJob, subscribeToJob],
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
          setLiveTurn((prev) => {
            if (!prev) {
              return prev;
            }
            return {
              ...prev,
              mode: "llm_assisted",
              thinking_started_at: prev.thinking_started_at ?? Date.now(),
              thinking_text: prev.thinking_text + delta,
            };
          });
          return;
        }

        if (ev.event_type === "tool_call_started") {
          const callId = ev.call_id ?? `call_${Date.now()}`;
          const toolName = ev.tool ?? "tool";
          const args = ev.arguments ?? {};
          setLiveTurn((prev) => {
            if (!prev) {
              return prev;
            }
            const thinkingFinishedAt =
              prev.thinking_started_at !== null && prev.thinking_finished_at === null
                ? Date.now()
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
            return {
              ...prev,
              thinking_finished_at: thinkingFinishedAt,
              tool_calls: nextCalls,
            };
          });
          return;
        }

        if (ev.event_type === "tool_call_finished") {
          const stepRefs = ev.referenced_finding_ids ?? [];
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

            return {
              ...prev,
              tool_calls: updatedCalls,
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
          setLiveTurn((prev) => {
            if (!prev) {
              return prev;
            }
            const thinkingFinishedAt =
              prev.thinking_started_at !== null && prev.thinking_finished_at === null
                ? Date.now()
                : prev.thinking_finished_at;
            return {
              ...prev,
              thinking_finished_at: thinkingFinishedAt,
              answer: prev.answer + delta,
            };
          });
          return;
        }

        if (ev.event_type === "turn_done") {
          terminalSeen = true;
          serverTurnId = ev.turn_id || serverTurnId;
          const finalRefs = ev.referenced_finding_ids ?? [];
          setLiveTurn((prev) => {
            if (!prev) {
              return prev;
            }
            const thinkingFinishedAt =
              prev.thinking_started_at !== null && prev.thinking_finished_at === null
                ? Date.now()
                : prev.thinking_finished_at;
            return {
              ...prev,
              turn_id: ev.turn_id || prev.turn_id,
              status: "done",
              thinking_finished_at: thinkingFinishedAt,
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
          const errText = ev.error || "Forensic agent turn failed.";
          setLiveTurn((prev) => {
            if (!prev) {
              return prev;
            }
            const thinkingFinishedAt =
              prev.thinking_started_at !== null && prev.thinking_finished_at === null
                ? Date.now()
                : prev.thinking_finished_at;
            return {
              ...prev,
              turn_id: ev.turn_id || prev.turn_id,
              status: "failed",
              error: errText,
              thinking_finished_at: thinkingFinishedAt,
            };
          });
          setBanner({ kind: "error", message: errText });
          return;
        }

        if (ev.event_type === "turn_cancelled") {
          terminalSeen = true;
          serverTurnId = ev.turn_id || serverTurnId;
          setLiveTurn((prev) => {
            if (!prev) {
              return prev;
            }
            const thinkingFinishedAt =
              prev.thinking_started_at !== null && prev.thinking_finished_at === null
                ? Date.now()
                : prev.thinking_finished_at;
            return {
              ...prev,
              turn_id: ev.turn_id || prev.turn_id,
              status: "cancelled",
              thinking_finished_at: thinkingFinishedAt,
            };
          });
          setBanner({
            kind: "info",
            message: "Forensic agent query cancelled.",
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
            setLiveTurn((prev) =>
              prev && prev.status === "running"
                ? {
                    ...prev,
                    status: "done",
                    thinking_finished_at:
                      prev.thinking_started_at !== null &&
                      prev.thinking_finished_at === null
                        ? Date.now()
                        : prev.thinking_finished_at,
                  }
                : prev,
            );
          }
          await syncPersistedTurns();
        }
      } catch (cause) {
        if (!controller.signal.aborted && agentTurnSeqRef.current === seq) {
          const msg = errorMessage(cause, "connection lost");
          setLiveTurn((prev) =>
            prev
              ? {
                  ...prev,
                  status: "failed",
                  error: msg,
                }
              : prev,
          );
          setBanner({
            kind: "error",
            message: `Forensic agent stream error: ${msg}`,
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
    setLiveTurn((prev) =>
      prev && prev.status === "running"
        ? {
            ...prev,
            status: "cancelled",
            thinking_finished_at:
              prev.thinking_started_at !== null && prev.thinking_finished_at === null
                ? Date.now()
                : prev.thinking_finished_at,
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
        setBanner({
          kind: "info",
          message: `Finding ${findingId} is not in the current screening result (it may have come from a targeted probe).`,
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
        setBanner({
          kind: "info",
          message: `That evidence points to supplementary material (${formatPageLabel(page)}), which is outside the main PDF page range.`,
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
        void handleAsk(
          `Verify the statistical check for "${finding.title}" (${finding.finding_id}).`,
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
      drawerWidthRef.current = clampEvidenceDrawerWidth(
        panelSize.inPixels,
        window.innerWidth,
      );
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
        const clamped = clampEvidenceDrawerWidth(measured, window.innerWidth);
        drawerWidthRef.current = clamped;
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

  const activeModality = modalityLabel(activeFinding);

  const renderEvidenceTab = (): React.JSX.Element => {
    if (!api) {
      return (
        <div className="min-h-0 flex-1 overflow-y-auto p-3.5">
          <Card className="items-center gap-2 p-7 text-center">
            <Loader2
              className="size-6 animate-spin text-primary"
              aria-hidden
            />
            <p className="m-0 text-[13.5px] font-semibold text-foreground">
              Initializing ManuSift Workbench…
            </p>
            <p className="m-0 text-xs text-muted-foreground">
              Connecting to the local forensic sidecar.
            </p>
          </Card>
        </div>
      );
    }

    if (loadingJobResult) {
      return (
        <div className="min-h-0 flex-1 overflow-y-auto p-3.5">
          <Card className="items-center gap-2 p-7 text-center">
            <Loader2
              className="size-6 animate-spin text-primary"
              aria-hidden
            />
            <p className="m-0 text-[13.5px] font-semibold text-foreground">
              Loading screening evidence…
            </p>
            <p className="m-0 text-xs text-muted-foreground">
              Fetching calibrated findings and document overview.
            </p>
          </Card>
        </div>
      );
    }

    if (activeFinding) {
      const kind = activeFinding.evidence.kind;
      if (kind === "image_pair" || kind === "image_region") {
        return (
          <div className="min-h-0 flex-1 overflow-y-auto p-3.5">
            <ImageForensicsCanvas
              api={api}
              finding={activeFinding}
              onJumpToPage={handleJumpToPage}
            />
          </div>
        );
      }
      if (kind === "table_relation") {
        return (
          <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
            <TableEvidenceViewer
              api={api}
              docHash={activeDocHash}
              overview={overview}
              activeFinding={activeFinding}
            />
          </div>
        );
      }
      return (
        <div className="min-h-0 flex-1 overflow-y-auto p-3.5">
          <StatAndTextInspector
            finding={activeFinding}
            onJumpToPage={handleJumpToPage}
            onVerifyStat={handleVerifyStat}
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
        <div className="min-h-0 flex-1 overflow-y-auto p-3.5">
          <Card className="gap-3.5 p-4">
            <div className="flex flex-wrap items-center gap-2.5">
              <VerdictIcon
                className={cn("size-5 shrink-0", verdictIconClass)}
                aria-hidden
              />
              <div className="min-w-0 flex-1">
                <h2
                  className="m-0 truncate font-serif text-base font-semibold text-foreground"
                  title={overview?.source_filename || "Screened Document"}
                >
                  {overview?.source_filename || "Screened Document"}
                </h2>
                <div className="font-mono text-[11px] text-muted-foreground tabular-nums">
                  job {activeResult.job_id} · doc {activeResult.doc_hash.slice(0, 14)}…
                </div>
              </div>
              <Badge
                variant={verdictBadgeVariant}
                className="font-mono text-[11px] tabular-nums"
              >
                {activeResult.verdict.toUpperCase()} · {activeResult.score.toFixed(3)}
              </Badge>
            </div>

            <div className="grid grid-cols-2 gap-2">
              <div className="rounded-md border border-border bg-muted/40 px-2.5 py-2">
                <div className="text-[10.5px] font-medium tracking-wider text-muted-foreground uppercase">
                  Pages
                </div>
                <div className="font-mono text-[17px] font-bold text-foreground tabular-nums">
                  {overview?.page_count ?? "—"}
                </div>
              </div>
              <div className="rounded-md border border-border bg-muted/40 px-2.5 py-2">
                <div className="text-[10.5px] font-medium tracking-wider text-muted-foreground uppercase">
                  Images
                </div>
                <div className="font-mono text-[17px] font-bold text-foreground tabular-nums">
                  {overview?.image_count ?? "—"}
                </div>
              </div>
              <div className="rounded-md border border-border bg-muted/40 px-2.5 py-2">
                <div className="text-[10.5px] font-medium tracking-wider text-muted-foreground uppercase">
                  Tables
                </div>
                <div className="font-mono text-[17px] font-bold text-foreground tabular-nums">
                  {overview?.table_count ?? "—"}
                </div>
              </div>
              <div className="rounded-md border border-border bg-muted/40 px-2.5 py-2">
                <div className="text-[10.5px] font-medium tracking-wider text-muted-foreground uppercase">
                  Findings
                </div>
                <div className="font-mono text-[17px] font-bold text-foreground tabular-nums">
                  {activeResult.finding_count}
                </div>
              </div>
            </div>

            <p className="m-0 text-xs leading-relaxed text-muted-foreground">
              {activeResult.finding_count > 0
                ? "Select any triage issue or finding chip from the left rail or investigation stream to inspect pixel-diff canvases, statistical checks, or tabular relations."
                : "No forensic anomalies were flagged. You can inspect rendered PDF pages, browse extracted Source Data tables, or run a targeted 0-reparse detector probe from the composer."}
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
                Browse PDF Pages
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setEvidenceTab("tables")}
                disabled={!overview || overview.table_count === 0}
              >
                <Table2 className="size-3.5" aria-hidden />
                Source Data Tables
              </Button>
            </div>
          </Card>
        </div>
      );
    }

    return (
      <div className="min-h-0 flex-1 overflow-y-auto p-3.5">
        <Card className="gap-3 p-4">
          <div className="flex items-start gap-2.5">
            <div className="flex size-8 shrink-0 items-center justify-center rounded-md border border-sev-low-border bg-sev-low-bg text-primary">
              <FileSearch2 className="size-4" aria-hidden />
            </div>
            <div className="min-w-0">
              <h2 className="m-0 font-serif text-base font-semibold text-foreground">
                Evidence Inspector
              </h2>
              <p className="mt-0.5 mb-0 text-xs leading-relaxed text-muted-foreground">
                Docked forensic viewers stay synchronized with your active case and investigation stream.
              </p>
            </div>
          </div>

          <div className="flex flex-col gap-2 text-xs">
            <div className="rounded-md border border-border bg-background px-3 py-2.5">
              <div className="font-semibold text-foreground">Image Forensics</div>
              <p className="mt-0.5 mb-0 text-muted-foreground">
                Side-by-side crops, pixel-diff heatmaps, and panel duplication overlays.
              </p>
            </div>
            <div className="rounded-md border border-border bg-background px-3 py-2.5">
              <div className="font-semibold text-foreground">
                Statistical &amp; Text Checks
              </div>
              <p className="mt-0.5 mb-0 text-muted-foreground">
                GRIM / p-value recomputations, tortured phrases, and PDF metadata audits.
              </p>
            </div>
            <div className="rounded-md border border-border bg-background px-3 py-2.5">
              <div className="font-semibold text-foreground">
                PDF Pages &amp; Source Data Tables
              </div>
              <p className="mt-0.5 mb-0 text-muted-foreground">
                Page-level bounding boxes and extracted spreadsheet / table inspection.
              </p>
            </div>
          </div>
        </Card>
      </div>
    );
  };

  const bannerToneClass =
    banner?.kind === "error"
      ? "border-sev-high-border bg-sev-high-bg text-sev-high"
      : banner?.kind === "warning"
        ? "border-sev-medium-border bg-sev-medium-bg text-sev-medium"
        : "border-sev-low-border bg-sev-low-bg text-sev-low";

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
          evidenceOpen={evidenceOpen}
          onToggleEvidence={() => setEvidenceOpen((prev) => !prev)}
          activeFilename={activeFilename}
          activeVerdict={activeResult?.verdict ?? null}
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
            className={cn(
              "flex flex-none items-center justify-between gap-2.5 border-b px-3.5 py-2 text-xs font-medium",
              bannerToneClass,
            )}
            role={banner.kind === "error" ? "alert" : "status"}
          >
            <span className="inline-flex min-w-0 items-center gap-2">
              {banner.kind === "info" ? (
                <Info className="size-3.5 shrink-0" aria-hidden />
              ) : (
                <AlertCircle className="size-3.5 shrink-0" aria-hidden />
              )}
              <span className="break-words">{banner.message}</span>
            </span>
            <Button
              type="button"
              variant="ghost"
              size="icon-xs"
              className="shrink-0 text-current hover:bg-black/5 hover:text-current"
              aria-label="Dismiss notification"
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
              minSize={320}
              groupResizeBehavior="preserve-relative-size"
              className="flex min-h-0 min-w-0 flex-col overflow-hidden bg-background"
            >
              <main
                className="relative flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden bg-background"
                aria-label="Forensic Investigation Workspace"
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
                />

                {!isTauri && showManualCompanion ? (
                  <form
                    onSubmit={handleAddManualCompanion}
                    className="mx-auto mb-1 flex w-[calc(100%-40px)] max-w-[780px] flex-none items-center gap-2 rounded-lg border border-border bg-secondary px-2.5 py-1.5"
                  >
                    <label
                      htmlFor="ms-manual-companion"
                      className="shrink-0 text-xs font-semibold whitespace-nowrap text-muted-foreground"
                    >
                      Source Data path:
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
                      Add
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="xs"
                      onClick={() => setShowManualCompanion(false)}
                    >
                      Done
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
                />
              </main>
            </ResizablePanel>

            {evidenceOpen ? (
              <>
                <ResizableHandle
                  withHandle
                  data-testid="evidence-splitter"
                  aria-label="Resize evidence drawer"
                />

                <ResizablePanel
                  id="evidence"
                  panelRef={evidencePanelRef}
                  defaultSize={evidenceDrawerWidth}
                  minSize={MIN_DRAWER_WIDTH}
                  maxSize="65%"
                  groupResizeBehavior="preserve-pixel-size"
                  onResize={handleEvidencePanelResize}
                  className="flex min-h-0 min-w-0 flex-col overflow-hidden bg-background"
                >
                  <aside
                    className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-background"
                    data-testid="evidence-drawer"
                    aria-label="Evidence Drawer"
                  >
                    <Tabs
                      value={evidenceTab}
                      onValueChange={handleEvidenceTabChange}
                      className="flex h-full min-h-0 flex-1 flex-col overflow-hidden"
                    >
                      <TabsList
                        variant="line"
                        aria-label="Evidence views"
                        className="h-9 w-full shrink-0 justify-start gap-0.5 overflow-x-auto overflow-y-hidden border-b border-border bg-background px-2 [scrollbar-width:none] [&::-webkit-scrollbar]:hidden"
                      >
                        <TabsTrigger
                          value="evidence"
                          className="shrink-0 gap-1.5 px-2.5 text-xs"
                        >
                          <Layers className="size-3.5 shrink-0" aria-hidden />
                          Evidence Inspector
                          {activeModality ? (
                            <Badge
                              variant="sevInfo"
                              className="h-4 px-1.5 py-0 text-[10px] leading-none font-medium tracking-normal normal-case"
                            >
                              {activeModality}
                            </Badge>
                          ) : null}
                        </TabsTrigger>

                        <TabsTrigger
                          value="pdf"
                          className="shrink-0 gap-1.5 px-2.5 text-xs"
                        >
                          <BookOpen className="size-3.5 shrink-0" aria-hidden />
                          PDF Pages
                          {overview && overview.page_count > 0 ? (
                            <Badge
                              variant="sevInfo"
                              className="h-4 px-1.5 py-0 font-mono text-[10px] leading-none font-medium tracking-normal normal-case tabular-nums"
                            >
                              p.{currentPage + 1}/{overview.page_count}
                            </Badge>
                          ) : null}
                        </TabsTrigger>

                        <TabsTrigger
                          value="tables"
                          className="shrink-0 gap-1.5 px-2.5 text-xs"
                        >
                          <Table2 className="size-3.5 shrink-0" aria-hidden />
                          Source Data Tables
                          {overview ? (
                            <Badge
                              variant="sevInfo"
                              className="h-4 px-1.5 py-0 font-mono text-[10px] leading-none font-medium tracking-normal normal-case tabular-nums"
                            >
                              {overview.table_count}
                            </Badge>
                          ) : null}
                        </TabsTrigger>
                      </TabsList>

                      <TabsContent
                        value="evidence"
                        className="flex min-h-0 flex-1 flex-col overflow-hidden data-[state=inactive]:hidden"
                      >
                        {renderEvidenceTab()}
                      </TabsContent>

                      <TabsContent
                        value="pdf"
                        className="flex min-h-0 flex-1 flex-col overflow-hidden data-[state=inactive]:hidden"
                      >
                        {api ? (
                          <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
                            <PdfPageViewer
                              api={api}
                              docHash={activeDocHash}
                              pageCount={overview?.page_count ?? 0}
                              page={currentPage}
                              onPageChange={setCurrentPage}
                              highlightBoxes={pageHighlightBoxes}
                            />
                          </div>
                        ) : (
                          <div className="min-h-0 flex-1 overflow-y-auto p-3.5">
                            <p className="m-0 text-xs text-muted-foreground">
                              Connecting to backend…
                            </p>
                          </div>
                        )}
                      </TabsContent>

                      <TabsContent
                        value="tables"
                        className="flex min-h-0 flex-1 flex-col overflow-hidden data-[state=inactive]:hidden"
                      >
                        {api ? (
                          <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
                            <TableEvidenceViewer
                              api={api}
                              docHash={activeDocHash}
                              overview={overview}
                              activeFinding={activeFinding}
                            />
                          </div>
                        ) : (
                          <div className="min-h-0 flex-1 overflow-y-auto p-3.5">
                            <p className="m-0 text-xs text-muted-foreground">
                              Connecting to backend…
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
            className="pointer-events-none fixed inset-0 z-50 flex items-center justify-center border-2 border-dashed border-primary bg-background/88 p-6 backdrop-blur-xs"
            data-testid="drop-overlay"
            aria-live="polite"
          >
            <div className="flex max-w-[460px] min-w-[320px] flex-col items-center justify-center gap-2.5 rounded-xl border border-primary/40 bg-background px-8 py-7 text-center shadow-lg">
              <div className="flex size-11 items-center justify-center rounded-xl border border-sev-low-border bg-sev-low-bg text-primary">
                <FileUp className="size-5" aria-hidden />
              </div>
              <div className="text-[15px] font-semibold text-foreground">
                {settings.autoScreenOnDrop
                  ? "Drop to start offline screening immediately"
                  : "Drop to attach files to composer"}
              </div>
              <div className="text-xs text-muted-foreground">
                {dragHoverPaths.length === 1
                  ? basename(dragHoverPaths[0])
                  : `${dragHoverPaths.length} file${dragHoverPaths.length === 1 ? "" : "s"} ready (.pdf / .xlsx / .xls / .csv)`}
              </div>
              <Badge
                variant={settings.autoScreenOnDrop ? "sevLow" : "secondary"}
                className="mt-0.5 text-[10.5px] font-medium tracking-normal normal-case"
              >
                Auto-screen on drop: {settings.autoScreenOnDrop ? "ON" : "OFF"}
              </Badge>
            </div>
          </div>
        ) : null}
      </div>
    </TooltipProvider>
  );
}
