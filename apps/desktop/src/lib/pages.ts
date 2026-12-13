/**
 * Centralized 0-indexed PDF page normalization and formatting utilities.
 *
 * Backend `POST /api/v1/docs/{doc_hash}/pages/{page}/render` strictly expects
 * 0-indexed `page` (`0..page_count - 1`), while companion SI PDFs encode pages
 * starting at `1000` (`1000 + si_page_idx`).
 *
 * Most detectors emit 0-indexed page integers (`image_dup`, `image_forensics`,
 * `page_raster_dup`, `image_noise_inconsistency`, `text_patterns`, `forest_plot`),
 * with two known 1-indexed cases in backend outputs that we normalize cleanly here:
 *  1. `panel_dup` emits 1-indexed `page_a` / `page_b` (matching its location
 *     `"Page 3/panel 0 ↔ Page 4/panel 0"`).
 *  2. Legacy regex fallbacks in `normalize_finding` can copy the 1-indexed `N`
 *     from a capitalized `"Page N"` location string (e.g. `"Page 1 / image 0 ->
 *     Page 1 / image 1"` -> `page: 1` on a 1-page PDF).
 */
import type { CalibratedFinding, UiLanguage } from "./types";

export const SI_PAGE_BASE = 1000;

export function isSiPage(page: number): boolean {
  return page >= SI_PAGE_BASE;
}

export function formatPageLabel(page: number, lang: UiLanguage = "en"): string {
  if (isSiPage(page)) {
    const siPageNumber = page - 999;
    return lang === "zh"
      ? `补充材料第 ${siPageNumber} 页`
      : `SI Page ${siPageNumber}`;
  }
  const pageNumber = Math.max(0, page) + 1;
  return lang === "zh" ? `第 ${pageNumber} 页` : `Page ${pageNumber}`;
}

export function clampPageIndex(page: number, pageCount?: number | null): number {
  const safe = Number.isFinite(page) ? Math.trunc(page) : 0;
  if (isSiPage(safe)) {
    return safe;
  }
  const minClamped = Math.max(0, safe);
  if (typeof pageCount === "number" && pageCount > 0) {
    return Math.min(pageCount - 1, minClamped);
  }
  return minClamped;
}

function extractCapitalizedPageNumbers(location: string): number[] {
  const matches: number[] = [];
  const regex = /\bPage\s+(\d+)\b/g;
  let m: RegExpExecArray | null = regex.exec(location);
  while (m !== null) {
    const parsed = Number.parseInt(m[1], 10);
    if (Number.isFinite(parsed) && parsed >= 1) {
      matches.push(parsed);
    }
    m = regex.exec(location);
  }
  return matches;
}

/**
 * Normalize a raw page integer carried on a finding's evidence payload to the
 * 0-indexed page number expected by `POST /api/v1/docs/{doc_hash}/pages/{page}/render`
 * (leaving companion SI page offsets `>= 1000` untouched).
 */
export function normalizeFindingPage(
  rawPage: number | null | undefined,
  finding: Pick<CalibratedFinding, "detector" | "location">,
  side: "single" | "a" | "b" = "single",
): number | null {
  if (rawPage === null || rawPage === undefined || !Number.isFinite(rawPage)) {
    return null;
  }
  const page = Math.trunc(rawPage);
  if (page < 0) {
    return null;
  }
  if (isSiPage(page)) {
    return page;
  }

  // `panel_dup` always emits 1-indexed page numbers (`page_idx + 1`).
  if (finding.detector === "panel_dup") {
    return Math.max(0, page - 1);
  }

  // Capitalized `"Page N"` in backend locations is strictly 1-indexed (`page_idx + 1`).
  // When a fallback regex copied `N` directly into `evidence.page`, `page === N`
  // instead of `N - 1`. Normalize back to 0-indexed `N - 1`.
  const loc = finding.location || "";
  if (page >= 1 && loc) {
    const capPages = extractCapitalizedPageNumbers(loc);
    if (side === "single") {
      if (capPages.length > 0 && capPages[0] === page) {
        return page - 1;
      }
    } else if (side === "a") {
      if (capPages.length >= 1 && capPages[0] === page) {
        return page - 1;
      }
    } else if (side === "b") {
      if (capPages.length >= 2 && capPages[1] === page) {
        return page - 1;
      }
    }
  }

  return page;
}

/**
 * Fallback parser for `finding.location` when structured evidence omits `page`.
 * Capitalized `"Page N"` is 1-indexed (`N - 1`); lowercase `"page N"` is 0-indexed.
 */
export function parseLocationFallbackPage(location: string | null | undefined): number | null {
  if (!location) {
    return null;
  }
  const capMatch = /\bPage\s+(\d+)\b/.exec(location);
  if (capMatch) {
    const parsed = Number.parseInt(capMatch[1], 10);
    if (Number.isFinite(parsed) && parsed >= 1) {
      return parsed - 1;
    }
  }
  const lowerMatch = /\bpage\s+(\d+)\b/.exec(location);
  if (lowerMatch) {
    const parsed = Number.parseInt(lowerMatch[1], 10);
    if (Number.isFinite(parsed) && parsed >= 0) {
      return parsed;
    }
  }
  return null;
}

/**
 * Extract the primary 0-indexed page for any finding (or `null` if page-less).
 */
export function extractPrimaryFindingPage(
  finding: CalibratedFinding | null,
): number | null {
  if (!finding) {
    return null;
  }
  const ev = finding.evidence;
  switch (ev.kind) {
    case "image_pair": {
      const pa = normalizeFindingPage(ev.page_a, finding, "a");
      if (pa !== null) {
        return pa;
      }
      return normalizeFindingPage(ev.page_b, finding, "b");
    }
    case "image_region":
    case "stat_check":
    case "text_span": {
      const normalized = normalizeFindingPage(ev.page, finding, "single");
      return normalized !== null
        ? normalized
        : parseLocationFallbackPage(finding.location);
    }
    case "generic": {
      const raw = ev.summary_kv?.page;
      if (typeof raw === "number" && Number.isInteger(raw) && raw >= 0) {
        return normalizeFindingPage(raw, finding, "single");
      }
      return parseLocationFallbackPage(finding.location);
    }
    case "table_relation":
    case "metadata":
      return parseLocationFallbackPage(finding.location);
  }
}
