import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import {
  getHighlighterReadyVersion,
  highlightLinesSync,
  isHighlighterReady,
  languageForPath,
  subscribeHighlighterReady,
  type HighlightLanguage,
  type HighlightLine,
} from "./highlight";
import { highlightInWorker } from "./highlightWorkerPool";
import { parseUnifiedPatch, type ParsedPatch, type PatchRow } from "./patch";

export interface HighlightedPatch {
  rows: PatchRow[];
  lines: Map<PatchRow, HighlightLine>;
  ready: boolean;
}

const EMPTY_LINES = new Map<PatchRow, HighlightLine>();

function mapHunkTokens(
  rows: PatchRow[],
  hunkIndex: number,
  oldTokens: HighlightLine[] | null,
  newTokens: HighlightLine[] | null,
  target: Map<PatchRow, HighlightLine>,
) {
  let oldCursor = 0;
  let newCursor = 0;
  for (const row of rows) {
    if (row.type !== "line" || row.hunk !== hunkIndex) {
      continue;
    }
    const content = row.text.slice(1);
    const fallback: HighlightLine = [{ text: content }];
    if (row.sign === "-") {
      target.set(row, oldTokens?.[oldCursor] ?? fallback);
      oldCursor += 1;
    } else if (row.sign === "+") {
      target.set(row, newTokens?.[newCursor] ?? fallback);
      newCursor += 1;
    } else {
      target.set(
        row,
        newTokens?.[newCursor] ?? oldTokens?.[oldCursor] ?? fallback,
      );
      oldCursor += 1;
      newCursor += 1;
    }
  }
}

/**
 * 主线程同步着色。高亮器就绪时可用，渲染前直接算出结果，避免闪烁。
 */
function highlightSync(
  parsed: ParsedPatch,
  lang: HighlightLanguage | null,
): Map<PatchRow, HighlightLine> | null {
  if (!lang || parsed.hunks.length === 0) {
    return null;
  }
  const next = new Map<PatchRow, HighlightLine>();
  for (const hunk of parsed.hunks) {
    const oldTokens = highlightLinesSync(hunk.oldText, lang);
    const newTokens = highlightLinesSync(hunk.newText, lang);
    if (!oldTokens && !newTokens) {
      return null;
    }
    mapHunkTokens(parsed.rows, hunk.index, oldTokens, newTokens, next);
  }
  return next;
}

/**
 * Worker 池着色。大 patch 走后台线程，不阻塞滚动。
 */
async function highlightInPool(
  parsed: ParsedPatch,
  lang: HighlightLanguage | null,
  isCancelled: () => boolean,
): Promise<Map<PatchRow, HighlightLine>> {
  const next = new Map<PatchRow, HighlightLine>();
  if (!lang || parsed.hunks.length === 0) {
    return next;
  }
  for (const hunk of parsed.hunks) {
    const [oldTokens, newTokens] = await Promise.all([
      highlightInWorker(hunk.oldText, lang),
      highlightInWorker(hunk.newText, lang),
    ]);
    if (isCancelled()) {
      return next;
    }
    mapHunkTokens(parsed.rows, hunk.index, oldTokens, newTokens, next);
  }
  return next;
}

export function usePatchHighlight(
  patch: string,
  path: string,
): HighlightedPatch {
  const parsed: ParsedPatch = useMemo(() => parseUnifiedPatch(patch), [patch]);
  const lang = useMemo(() => languageForPath(path), [path]);

  // 高亮器异步加载完成后触发一次重算，让同步着色生效。
  const readyVersion = useSyncExternalStore(
    subscribeHighlighterReady,
    getHighlighterReadyVersion,
    () => 0,
  );

  // 主线程同步结果：高亮器就绪时直接带上着色，渲染不闪。
  const syncLines = useMemo(
    () => (isHighlighterReady() ? highlightSync(parsed, lang) : null),
    [parsed, lang, readyVersion],
  );

  // Worker 结果：大 patch 走后台线程，避免主线程分词卡住滚动。
  const [workerLines, setWorkerLines] = useState<{
    patch: string;
    lines: Map<PatchRow, HighlightLine>;
  }>({ patch: "", lines: EMPTY_LINES });

  useEffect(() => {
    if (syncLines || !lang || parsed.hunks.length === 0) {
      return;
    }
    let cancelled = false;
    void highlightInPool(parsed, lang, () => cancelled).then((lines) => {
      if (!cancelled) {
        setWorkerLines({ patch, lines });
      }
    });
    return () => {
      cancelled = true;
    };
  }, [parsed, lang, patch, syncLines]);

  // 同步结果优先；未就绪时用 Worker 结果；都没有则纯文本。
  const lines =
    syncLines ?? (workerLines.patch === patch ? workerLines.lines : EMPTY_LINES);

  return { rows: parsed.rows, lines, ready: lines.size > 0 };
}
