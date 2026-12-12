/**
 * Tauri v2 IPC bridge + browser fallback.
 *
 * Inside the desktop app this wraps the Rust commands registered by the
 * Tauri host (`get_backend_info`, `restart_backend`, `pick_pdf_file`,
 * `pick_companion_files`) via `@tauri-apps/api/core` `invoke`.
 *
 * Outside Tauri (plain `pnpm dev` in a browser) every function falls back
 * smoothly: connection info is synthesised from
 * `import.meta.env.VITE_API_BASE || "http://127.0.0.1:18765"` and
 * `VITE_AUTH_TOKEN || ""`, and the native file pickers return
 * `null` / `[]` (a browser cannot hand us a local filesystem path).
 */
import { invoke } from "@tauri-apps/api/core";
import type { BackendConnectionInfo } from "./types";

const DEFAULT_BROWSER_BASE_URL = "http://127.0.0.1:18765";

/** True when running inside the Tauri v2 WebView (never throws). */
export function isTauriRuntime(): boolean {
  return (
    typeof window !== "undefined" && "__TAURI_INTERNALS__" in window
  );
}

function stripTrailingSlash(url: string): string {
  return url.replace(/\/+$/, "");
}

function browserConnectionInfo(): BackendConnectionInfo {
  const baseUrl =
    import.meta.env.VITE_API_BASE || DEFAULT_BROWSER_BASE_URL;
  return {
    base_url: stripTrailingSlash(baseUrl),
    auth_token: import.meta.env.VITE_AUTH_TOKEN || "",
    cas_root: "",
    pid: 0,
    boot_ms: 0,
    ready: false,
    mode: "browser",
  };
}

/**
 * Normalise whatever the Rust host returned. The Rust
 * `BackendConnectionInfo` carries no `mode` (it is implied by the fact
 * that we received it over IPC), and fields may be null before the
 * sidecar reports ready — coerce everything to the TS contract.
 */
function normaliseTauriInfo(raw: unknown): BackendConnectionInfo {
  const info = (raw ?? {}) as Partial<BackendConnectionInfo>;
  return {
    base_url: stripTrailingSlash(info.base_url ?? DEFAULT_BROWSER_BASE_URL),
    auth_token: info.auth_token ?? "",
    cas_root: info.cas_root ?? "",
    pid: info.pid ?? 0,
    boot_ms: info.boot_ms ?? 0,
    ready: Boolean(info.ready),
    mode: "tauri",
  };
}

/** Backend connection info from the Tauri host, or the browser fallback. */
export async function getBackendInfo(): Promise<BackendConnectionInfo> {
  if (!isTauriRuntime()) {
    return browserConnectionInfo();
  }
  const raw: unknown = await invoke("get_backend_info");
  return normaliseTauriInfo(raw);
}

/** Alias kept for call-site readability. */
export const getBackendConnectionInfo = getBackendInfo;

/**
 * Ask the Rust host to restart the Python sidecar and return the fresh
 * connection info. In the browser there is no host to restart anything,
 * so this simply resolves the synthesised browser info again.
 */
export async function restartBackend(): Promise<BackendConnectionInfo> {
  if (!isTauriRuntime()) {
    return browserConnectionInfo();
  }
  const raw: unknown = await invoke("restart_backend");
  return normaliseTauriInfo(raw);
}

/** Native PDF picker. Resolves `null` when cancelled or outside Tauri. */
export async function pickPdfFile(): Promise<string | null> {
  if (!isTauriRuntime()) {
    return null;
  }
  const picked: unknown = await invoke("pick_pdf_file");
  return typeof picked === "string" && picked.length > 0 ? picked : null;
}

/** Native companion-files picker (xlsx/xls/csv/pdf). `[]` if cancelled/browser. */
export async function pickCompanionFiles(): Promise<string[]> {
  if (!isTauriRuntime()) {
    return [];
  }
  const picked: unknown = await invoke("pick_companion_files");
  if (!Array.isArray(picked)) {
    return [];
  }
  return picked.filter(
    (entry): entry is string => typeof entry === "string" && entry.length > 0,
  );
}
