/// <reference lib="webworker" />
import { createHighlighterCore } from "shiki/core";
import { createOnigurumaEngine } from "shiki/engine/oniguruma";
import type { HighlighterCore } from "shiki/core";

/**
 * diff 高亮 Worker。在后台线程做分词，避免大 patch 阻塞主线程滚动。
 * 消息契约见 highlightWorkerPool.ts 的 HighlightRequest / HighlightResponse。
 */

const HIGHLIGHT_THEME = "github-light";

const LANG_LOADERS = {
  typescript: () => import("@shikijs/langs/typescript"),
  tsx: () => import("@shikijs/langs/tsx"),
  javascript: () => import("@shikijs/langs/javascript"),
  json: () => import("@shikijs/langs/json"),
  python: () => import("@shikijs/langs/python"),
  markdown: () => import("@shikijs/langs/markdown"),
  css: () => import("@shikijs/langs/css"),
  html: () => import("@shikijs/langs/html"),
  yaml: () => import("@shikijs/langs/yaml"),
} as const;

export type HighlightLang = keyof typeof LANG_LOADERS;

export interface HighlightSpan {
  text: string;
  color?: string;
  italic?: boolean;
  bold?: boolean;
  underline?: boolean;
}

export interface HighlightRequest {
  id: number;
  lang: HighlightLang;
  lines: string[];
}

export interface HighlightResponse {
  id: number;
  spans: HighlightSpan[][] | null;
}

let highlighterPromise: Promise<HighlighterCore | null> | null = null;

function loadHighlighter(): Promise<HighlighterCore | null> {
  if (!highlighterPromise) {
    highlighterPromise = (async () => {
      const [{ default: theme }, langs] = await Promise.all([
        import("@shikijs/themes/github-light"),
        Promise.all(
          Object.values(LANG_LOADERS).map((load) => load()),
        ),
      ]);
      return createHighlighterCore({
        langs,
        themes: [theme],
        engine: createOnigurumaEngine(() => import("shiki/wasm")),
      });
    })().catch(() => null);
  }
  return highlighterPromise;
}

/**
 * 用 getTokenStyleObject 的等价逻辑拆出样式位。
 * fontStyle 是位标记：1=italic 2=bold 4=underline。
 */
function spanFor(token: {
  content: string;
  color?: string;
  fontStyle?: number;
}): HighlightSpan {
  const span: HighlightSpan = { text: token.content };
  if (token.color) {
    span.color = token.color;
  }
  const style = token.fontStyle ?? 0;
  if (style & 1) {
    span.italic = true;
  }
  if (style & 2) {
    span.bold = true;
  }
  if (style & 4) {
    span.underline = true;
  }
  return span;
}

async function highlight(
  request: HighlightRequest,
): Promise<HighlightSpan[][] | null> {
  const highlighter = await loadHighlighter();
  if (!highlighter) {
    return null;
  }
  if (!highlighter.getLoadedLanguages().includes(request.lang)) {
    return null;
  }
  try {
    const result = highlighter.codeToTokens(request.lines.join("\n"), {
      lang: request.lang,
      theme: HIGHLIGHT_THEME,
    });
    if (result.tokens.length !== request.lines.length) {
      return null;
    }
    return result.tokens.map((row, index) => {
      const source = request.lines[index] ?? "";
      if (row.length === 0) {
        return [{ text: source }];
      }
      const text = row.map((token) => token.content).join("");
      if (text !== source) {
        return [{ text: source }];
      }
      return row.map(spanFor);
    });
  } catch {
    return null;
  }
}

self.onmessage = (event: MessageEvent<HighlightRequest>) => {
  const request = event.data;
  void highlight(request).then((spans) => {
    const response: HighlightResponse = { id: request.id, spans };
    self.postMessage(response);
  });
};
