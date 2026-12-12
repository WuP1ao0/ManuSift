import type { WorkbenchSettings } from "./types";

export const WORKBENCH_SETTINGS_KEY = "manusift.settings.v2";

export const DEFAULT_WORKBENCH_SETTINGS: WorkbenchSettings = {
  autoScreenOnDrop: true,
  defaultTier: "full",
  useLlmDefault: false,
  evidenceDrawerWidth: 540,
};

const MIN_EVIDENCE_DRAWER_WIDTH = 360;
const MAX_EVIDENCE_DRAWER_WIDTH = 960;

function clampDrawerWidth(value: unknown): number {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    return DEFAULT_WORKBENCH_SETTINGS.evidenceDrawerWidth;
  }
  return Math.min(
    MAX_EVIDENCE_DRAWER_WIDTH,
    Math.max(MIN_EVIDENCE_DRAWER_WIDTH, Math.round(value)),
  );
}

export function loadWorkbenchSettings(): WorkbenchSettings {
  if (typeof window === "undefined") {
    return { ...DEFAULT_WORKBENCH_SETTINGS };
  }
  try {
    const raw = window.localStorage.getItem(WORKBENCH_SETTINGS_KEY);
    if (!raw) {
      return { ...DEFAULT_WORKBENCH_SETTINGS };
    }
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { ...DEFAULT_WORKBENCH_SETTINGS };
    }
    const record = parsed as Record<string, unknown>;
    return {
      autoScreenOnDrop:
        typeof record.autoScreenOnDrop === "boolean"
          ? record.autoScreenOnDrop
          : DEFAULT_WORKBENCH_SETTINGS.autoScreenOnDrop,
      defaultTier:
        record.defaultTier === "fast" || record.defaultTier === "full"
          ? record.defaultTier
          : DEFAULT_WORKBENCH_SETTINGS.defaultTier,
      useLlmDefault:
        typeof record.useLlmDefault === "boolean"
          ? record.useLlmDefault
          : DEFAULT_WORKBENCH_SETTINGS.useLlmDefault,
      evidenceDrawerWidth: clampDrawerWidth(record.evidenceDrawerWidth),
    };
  } catch {
    return { ...DEFAULT_WORKBENCH_SETTINGS };
  }
}

export function saveWorkbenchSettings(settings: WorkbenchSettings): void {
  if (typeof window === "undefined") {
    return;
  }
  try {
    const normalized: WorkbenchSettings = {
      autoScreenOnDrop: Boolean(settings.autoScreenOnDrop),
      defaultTier: settings.defaultTier === "fast" ? "fast" : "full",
      useLlmDefault: Boolean(settings.useLlmDefault),
      evidenceDrawerWidth: clampDrawerWidth(settings.evidenceDrawerWidth),
    };
    window.localStorage.setItem(
      WORKBENCH_SETTINGS_KEY,
      JSON.stringify(normalized),
    );
  } catch {
  }
}
