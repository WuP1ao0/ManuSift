import type {
  AgentQueryRequest,
  AgentQueryResponse,
  AgentStreamEvent,
  AgentToolSpec,
  AgentTurnRecord,
  BackendConnectionInfo,
  CancelResponse,
  CitationCheckRequest,
  CitationCheckResponse,
  CrossPaperCheckRequest,
  CrossPaperCheckResponse,
  DocumentOverview,
  HealthResponse,
  JobCreatedResponse,
  JobProgressEvent,
  JobSummary,
  PageRenderResponse,
  ProbeRequest,
  ProbeResult,
  ScreenRequest,
  ScreenResult,
  TableSliceResponse,
  VlmVerifyRequest,
  VlmVerifyResponse,
} from "./types";

export class ApiError extends Error {
  readonly status: number;
  readonly statusText: string;
  readonly body: string;

  constructor(status: number, statusText: string, body: string) {
    super(`ManuSift API error ${status} ${statusText}: ${body}`.trim());
    this.name = "ApiError";
    this.status = status;
    this.statusText = statusText;
    this.body = body;
  }
}

export interface ManuSiftApiClientOptions {
  baseUrl: string;
  authToken?: string;
  fetchFn?: typeof fetch;
}

export type JobEventHandler = (event: JobProgressEvent) => void;
export type AgentStreamEventHandler = (event: AgentStreamEvent) => void;

function stripTrailingSlash(url: string): string {
  return url.replace(/\/+$/, "");
}

function segment(value: string): string {
  return encodeURIComponent(value);
}

function relPathSegments(relPath: string): string {
  return relPath
    .replace(/^\/+/, "")
    .split("/")
    .filter((part) => part.length > 0)
    .map(encodeURIComponent)
    .join("/");
}

function isAbortError(error: unknown): boolean {
  return (
    error instanceof DOMException &&
    (error.name === "AbortError" || error.name === "TimeoutError")
  );
}

export class ManuSiftApiClient {
  readonly baseUrl: string;
  readonly authToken: string;
  private readonly fetchFn: typeof fetch;
  private readonly artifactCache = new Map<string, string>();
  private readonly artifactInflight = new Map<string, Promise<string>>();
  private cacheEpoch = 0;

  constructor(options: ManuSiftApiClientOptions | BackendConnectionInfo) {
    if ("base_url" in options) {
      this.baseUrl = stripTrailingSlash(options.base_url);
      this.authToken = options.auth_token ?? "";
    } else {
      this.baseUrl = stripTrailingSlash(options.baseUrl);
      this.authToken = options.authToken ?? "";
    }
    const rawFetch = "fetchFn" in options && options.fetchFn ? options.fetchFn : undefined;
    this.fetchFn = rawFetch
      ? rawFetch
      : (input: RequestInfo | URL, init?: RequestInit) => globalThis.fetch(input, init);
  }

  static fromConnectionInfo(
    info: BackendConnectionInfo,
  ): ManuSiftApiClient {
    return new ManuSiftApiClient(info);
  }

  static fromBackendInfo(info: BackendConnectionInfo): ManuSiftApiClient {
    return new ManuSiftApiClient(info);
  }

  private url(path: string): string {
    return `${this.baseUrl}${path.startsWith("/") ? path : `/${path}`}`;
  }

  private headers(extra?: HeadersInit): Headers {
    const headers = new Headers(extra);
    if (this.authToken) {
      headers.set("Authorization", `Bearer ${this.authToken}`);
    }
    return headers;
  }

  private async assertOk(
    response: Response,
    allowedStatuses?: readonly number[],
  ): Promise<Response> {
    const ok = allowedStatuses
      ? allowedStatuses.includes(response.status)
      : response.ok;
    if (ok) {
      return response;
    }
    const body = await response.text().catch(() => "");
    throw new ApiError(response.status, response.statusText, body);
  }

  private async requestJson<T>(
    path: string,
    init: RequestInit = {},
    allowedStatuses?: readonly number[],
  ): Promise<T> {
    const response = await this.fetchFn(this.url(path), {
      ...init,
      headers: this.headers(init.headers),
    });
    await this.assertOk(response, allowedStatuses);
    return (await response.json()) as T;
  }

  private getJson<T>(path: string): Promise<T> {
    return this.requestJson<T>(path, { method: "GET" });
  }

  private postJson<Req, Res>(
    path: string,
    body: Req,
    options: { signal?: AbortSignal; allowedStatuses?: readonly number[] } = {},
  ): Promise<Res> {
    return this.requestJson<Res>(
      path,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
        signal: options.signal,
      },
      options.allowedStatuses,
    );
  }

  health(): Promise<HealthResponse> {
    return this.getJson<HealthResponse>("/health");
  }

  getHealth(): Promise<HealthResponse> {
    return this.health();
  }

  listDetectors(): Promise<string[]> {
    return this.getJson<string[]>("/api/v1/detectors");
  }

  submitScreen(request: ScreenRequest): Promise<JobCreatedResponse> {
    return this.postJson<ScreenRequest, JobCreatedResponse>(
      "/api/v1/jobs/screen",
      request,
    );
  }

  createScreenJob(request: ScreenRequest): Promise<JobCreatedResponse> {
    return this.submitScreen(request);
  }

  listJobs(limit?: number): Promise<JobSummary[]> {
    const query =
      limit === undefined ? "" : `?limit=${encodeURIComponent(limit)}`;
    return this.getJson<JobSummary[]>(`/api/v1/jobs${query}`);
  }

  getJob(jobId: string): Promise<JobSummary> {
    return this.getJson<JobSummary>(`/api/v1/jobs/${segment(jobId)}`);
  }

  private async readSseStream<T>(
    response: Response,
    onEvent: (event: T) => void,
    signal?: AbortSignal,
  ): Promise<void> {
    if (!response.body) {
      throw new ApiError(
        response.status,
        response.statusText,
        "SSE response has no body stream",
      );
    }

    const reader = response.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buffer = "";

    const dispatchLine = (rawLine: string): void => {
      const line = rawLine.replace(/\r$/, "");
      if (!line.startsWith("data:")) {
        return;
      }
      const payload = line.slice("data:".length).trim();
      if (!payload || payload === "[DONE]") {
        return;
      }
      try {
        onEvent(JSON.parse(payload) as T);
      } catch {
      }
    };

    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) {
          break;
        }
        buffer += decoder.decode(value, { stream: true });
        let newline = buffer.indexOf("\n");
        while (newline >= 0) {
          dispatchLine(buffer.slice(0, newline));
          buffer = buffer.slice(newline + 1);
          newline = buffer.indexOf("\n");
        }
      }
      buffer += decoder.decode();
      if (buffer.length > 0) {
        dispatchLine(buffer);
      }
    } catch (error) {
      if (isAbortError(error) || signal?.aborted) {
        return;
      }
      throw error;
    } finally {
      if (signal?.aborted) {
        void reader.cancel().catch(() => {});
      }
      reader.releaseLock();
    }
  }

  /**
   * Stream `JobProgressEvent`s for a job over SSE.
   *
   * Implemented with `fetch` + `ReadableStream` (NOT `EventSource`) so the
   * `Authorization: Bearer` header is sent. Resolves when the stream ends
   * or when `signal` aborts (an abort is a clean, silent return, which
   * suits React effect cleanups); throws `ApiError` on non-2xx and a
   * network error if the stream itself fails.
   */
  async subscribeJobEvents(
    jobId: string,
    onEvent: JobEventHandler,
    signal?: AbortSignal,
  ): Promise<void> {
    let response: Response;
    try {
      response = await this.fetchFn(
        this.url(`/api/v1/jobs/${segment(jobId)}/events`),
        {
          method: "GET",
          headers: this.headers({ Accept: "text/event-stream" }),
          signal,
        },
      );
    } catch (error) {
      if (isAbortError(error) || signal?.aborted) {
        return;
      }
      throw error;
    }
    await this.assertOk(response);
    await this.readSseStream<JobProgressEvent>(response, onEvent, signal);
  }

  cancelJob(jobId: string): Promise<CancelResponse> {
    return this.requestJson<CancelResponse>(
      `/api/v1/jobs/${segment(jobId)}/cancel`,
      { method: "POST" },
    );
  }

  /**
   * Final screening result. Note the backend answers `202` while the job
   * is still running and `500`/`409` for failed/cancelled jobs — those
   * surface as `ApiError` with the corresponding `status`.
   */
  getJobResult(jobId: string): Promise<ScreenResult> {
    return this.requestJson<ScreenResult>(
      `/api/v1/jobs/${segment(jobId)}/result`,
      { method: "GET" },
      [200],
    );
  }

  getDocumentOverview(docHash: string): Promise<DocumentOverview> {
    return this.getJson<DocumentOverview>(
      `/api/v1/docs/${segment(docHash)}/overview`,
    );
  }

  getDocOverview(docHash: string): Promise<DocumentOverview> {
    return this.getDocumentOverview(docHash);
  }

  probeDocument(
    docHash: string,
    request: ProbeRequest,
  ): Promise<ProbeResult> {
    return this.postJson<ProbeRequest, ProbeResult>(
      `/api/v1/docs/${segment(docHash)}/probe`,
      request,
    );
  }

  /**
   * Run Stage-2 VLM visual adjudication on medium-tier image findings for a
   * completed screening job. Note the backend returns `202` if the job result
   * is not yet ready — `[200]` ensures that surfaces as `ApiError(202, ...)`.
   */
  vlmVerifyJob(
    jobId: string,
    req: Partial<VlmVerifyRequest> = {},
    signal?: AbortSignal,
  ): Promise<VlmVerifyResponse> {
    return this.postJson<Partial<VlmVerifyRequest>, VlmVerifyResponse>(
      `/api/v1/jobs/${segment(jobId)}/vlm-verify`,
      req,
      { signal, allowedStatuses: [200] },
    );
  }

  /**
   * Run on-demand cross-paper 64-bit DCT pHash reuse lookup against the local
   * SQLite index (and optionally index this document's images).
   */
  crossPaperCheck(
    docHash: string,
    req: Partial<CrossPaperCheckRequest> = {},
    signal?: AbortSignal,
  ): Promise<CrossPaperCheckResponse> {
    return this.postJson<Partial<CrossPaperCheckRequest>, CrossPaperCheckResponse>(
      `/api/v1/docs/${segment(docHash)}/cross-paper-check`,
      req,
      { signal },
    );
  }

  /**
   * Run on-demand retracted-citation check for DOIs cited in the cached text
   * blocks (local Retraction Watch index + opt-in Crossref lookup).
   */
  citationCheck(
    docHash: string,
    req: Partial<CitationCheckRequest> = {},
    signal?: AbortSignal,
  ): Promise<CitationCheckResponse> {
    return this.postJson<Partial<CitationCheckRequest>, CitationCheckResponse>(
      `/api/v1/docs/${segment(docHash)}/citation-check`,
      req,
      { signal },
    );
  }

  getTableSlice(
    docHash: string,
    tableId: string,
    options: { offset?: number; limit?: number } = {},
  ): Promise<TableSliceResponse> {
    const params = new URLSearchParams();
    if (options.offset !== undefined) {
      params.set("offset", String(options.offset));
    }
    if (options.limit !== undefined) {
      params.set("limit", String(options.limit));
    }
    const query = params.toString();
    return this.getJson<TableSliceResponse>(
      `/api/v1/docs/${segment(docHash)}/tables/${segment(tableId)}${query ? `?${query}` : ""}`,
    );
  }

  renderPage(
    docHash: string,
    page: number,
    dpi?: number,
  ): Promise<PageRenderResponse> {
    const query =
      dpi === undefined ? "" : `?dpi=${encodeURIComponent(dpi)}`;
    return this.requestJson<PageRenderResponse>(
      `/api/v1/docs/${segment(docHash)}/pages/${encodeURIComponent(page)}/render${query}`,
      { method: "POST" },
    );
  }

  renderPdfPage(
    docHash: string,
    page: number,
    dpi?: number,
  ): Promise<PageRenderResponse> {
    return this.renderPage(docHash, page, dpi);
  }

  /**
   * Fetch an artifact binary with Bearer auth and return a cached
   * `blob:` object URL suitable for `<img src>` / `<canvas>`.
   * Repeated calls for the same `relPath` reuse the cached URL;
   * call `revokeAll()` on unmount / job switch to release them.
   */
  async fetchArtifactObjectUrl(relPath: string): Promise<string> {
    const key = relPath.replace(/^\/+/, "");
    const cached = this.artifactCache.get(key);
    if (cached) {
      return cached;
    }
    const inflight = this.artifactInflight.get(key);
    if (inflight) {
      return inflight;
    }
    const epoch = this.cacheEpoch;
    const request = (async (): Promise<string> => {
      const response = await this.fetchFn(
        this.url(`/api/v1/artifacts/${relPathSegments(key)}`),
        { method: "GET", headers: this.headers() },
      );
      await this.assertOk(response);
      const blob = await response.blob();
      if (this.cacheEpoch !== epoch) {
        throw new DOMException("Artifact request superseded by cache revocation", "AbortError");
      }
      const objectUrl = URL.createObjectURL(blob);
      this.artifactCache.set(key, objectUrl);
      return objectUrl;
    })();
    this.artifactInflight.set(key, request);
    try {
      return await request;
    } finally {
      if (this.artifactInflight.get(key) === request) {
        this.artifactInflight.delete(key);
      }
    }
  }

  revokeArtifactObjectUrl(relPath: string): void {
    const key = relPath.replace(/^\/+/, "");
    const cached = this.artifactCache.get(key);
    if (cached) {
      URL.revokeObjectURL(cached);
      this.artifactCache.delete(key);
    }
  }

  revokeAll(): void {
    this.cacheEpoch += 1;
    for (const objectUrl of this.artifactCache.values()) {
      URL.revokeObjectURL(objectUrl);
    }
    this.artifactCache.clear();
    this.artifactInflight.clear();
  }

  listAgentTools(): Promise<AgentToolSpec[]> {
    return this.getJson<AgentToolSpec[]>("/api/v1/agent/tools");
  }

  agentQuery(request: AgentQueryRequest): Promise<AgentQueryResponse> {
    return this.postJson<AgentQueryRequest, AgentQueryResponse>(
      "/api/v1/agent/query",
      request,
    );
  }

  queryAgent(request: AgentQueryRequest): Promise<AgentQueryResponse> {
    return this.agentQuery(request);
  }

  listJobTurns(jobId: string): Promise<AgentTurnRecord[]> {
    return this.getJson<AgentTurnRecord[]>(
      `/api/v1/jobs/${segment(jobId)}/turns`,
    );
  }

  cancelAgentTurn(
    turnId: string,
  ): Promise<{ turn_id: string; cancelled: boolean }> {
    return this.requestJson<{ turn_id: string; cancelled: boolean }>(
      `/api/v1/agent/turns/${segment(turnId)}/cancel`,
      { method: "POST" },
    );
  }

  /**
   * Stream live `AgentStreamEvent`s from `POST /api/v1/agent/stream` over SSE.
   *
   * Uses `fetch` + `ReadableStream` with Bearer auth and chunk-boundary-safe
   * line framing. Returns cleanly on `AbortError` / `signal?.aborted`; throws
   * `ApiError` on non-2xx responses.
   */
  async streamAgentQuery(
    request: AgentQueryRequest,
    onEvent: AgentStreamEventHandler,
    signal?: AbortSignal,
  ): Promise<void> {
    let response: Response;
    try {
      response = await this.fetchFn(this.url("/api/v1/agent/stream"), {
        method: "POST",
        headers: this.headers({
          "Content-Type": "application/json",
          Accept: "text/event-stream",
        }),
        body: JSON.stringify(request),
        signal,
      });
    } catch (error) {
      if (isAbortError(error) || signal?.aborted) {
        return;
      }
      throw error;
    }
    await this.assertOk(response);
    await this.readSseStream<AgentStreamEvent>(response, onEvent, signal);
  }
}
