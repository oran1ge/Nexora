import type { HighlighterCore, ThemedToken } from "shiki/core";
import { getTokenStyleObject } from "shiki/core";

/**
 * 只引入实际会用到的语言与主题，避免 shiki 默认入口把全部语言打进产物。
 * 语言与主题都走动态 import，让高亮相关代码成为独立异步 chunk，
 * 不进入首屏主包。
 */
const HIGHLIGHT_LANGS = {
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

export type HighlightLanguage = keyof typeof HIGHLIGHT_LANGS;

const HIGHLIGHT_THEME = "github-light";

const MAX_HIGHLIGHT_CHARS = 120_000;

const EXTENSION_LANGS: Record<string, string> = {
  ts: "typescript",
  tsx: "tsx",
  mts: "typescript",
  cts: "typescript",
  js: "javascript",
  jsx: "tsx",
  mjs: "javascript",
  cjs: "javascript",
  json: "json",
  jsonc: "json",
  py: "python",
  pyi: "python",
  md: "markdown",
  markdown: "markdown",
  mdx: "markdown",
  css: "css",
  scss: "css",
  less: "css",
  html: "html",
  htm: "html",
  vue: "html",
  svelte: "html",
  yaml: "yaml",
  yml: "yaml",
};

const FILENAME_LANGS: Record<string, string> = {
  dockerfile: "yaml",
  makefile: "yaml",
};

export interface HighlightSpan {
  text: string;
  color?: string;
  italic?: boolean;
  bold?: boolean;
  underline?: boolean;
}

export type HighlightLine = HighlightSpan[];

let highlighterPromise: Promise<HighlighterCore | null> | null = null;
let loadedHighlighter: HighlighterCore | null = null;

export function languageForPath(path: string): HighlightLanguage | null {
  const name = path.split("/").at(-1) ?? path;
  const lower = name.toLocaleLowerCase();
  const byName = FILENAME_LANGS[lower];
  if (byName) {
    return byName as HighlightLanguage;
  }
  const dot = lower.lastIndexOf(".");
  if (dot <= 0 || dot === lower.length - 1) {
    return null;
  }
  const mapped = EXTENSION_LANGS[lower.slice(dot + 1)];
  return mapped ? (mapped as HighlightLanguage) : null;
}

async function loadHighlighter(): Promise<HighlighterCore | null> {
  if (!highlighterPromise) {
    highlighterPromise = (async () => {
      const [{ createHighlighterCore }, { createOnigurumaEngine }, { default: theme }] =
        await Promise.all([
          import("shiki/core"),
          import("shiki/engine/oniguruma"),
          import("@shikijs/themes/github-light"),
        ]);
      const langs = await Promise.all(
        Object.values(HIGHLIGHT_LANGS).map((load) => load()),
      );
      return createHighlighterCore({
        langs,
        themes: [theme],
        engine: createOnigurumaEngine(() => import("shiki/wasm")),
      });
    })()
      .then((instance) => {
        loadedHighlighter = instance;
        readyVersion += 1;
        for (const listener of readyListeners) {
          listener();
        }
        return instance;
      })
      .catch(() => null);
  }
  return highlighterPromise;
}

/**
 * 预热高亮器。变更视图挂载时调用一次，让后续切换文件时能尽快拿到结果，
 * 缩短「先纯文本、后着色」的窗口。
 */
export function preloadHighlighter(): void {
  void loadHighlighter();
}

/**
 * 高亮器是否已就绪。就绪后 highlightLines 可以同步完成，
 * 渲染时不会出现「先纯文本再变色」。
 */
export function isHighlighterReady(): boolean {
  return loadedHighlighter !== null;
}

let readyVersion = 0;
const readyListeners = new Set<() => void>();

/**
 * 订阅高亮器就绪事件。高亮器异步加载完成后会通知一次，
 * 让已挂载的组件重新同步计算着色结果。
 */
export function subscribeHighlighterReady(listener: () => void): () => void {
  readyListeners.add(listener);
  return () => {
    readyListeners.delete(listener);
  };
}

export function getHighlighterReadyVersion(): number {
  return readyVersion;
}

function spanFor(token: ThemedToken): HighlightSpan {
  const style = getTokenStyleObject(token);
  const span: HighlightSpan = { text: token.content };
  if (style.color) {
    span.color = style.color;
  }
  if (style["font-style"] === "italic") {
    span.italic = true;
  }
  if (style["font-weight"] === "bold") {
    span.bold = true;
  }
  if (style["text-decoration"] === "underline") {
    span.underline = true;
  }
  return span;
}

function plainLine(text: string): HighlightLine {
  return [{ text }];
}

/**
 * 高亮一段连续文本，返回与输入行一一对应的 token 行。
 * 失败、超限或语言未知时返回 null，由调用方回退纯文本。
 */
function tokenize(
  highlighter: HighlighterCore,
  lines: string[],
  lang: HighlightLanguage,
): HighlightLine[] | null {
  try {
    const result = highlighter.codeToTokens(lines.join("\n"), {
      lang,
      theme: HIGHLIGHT_THEME,
    });
    if (result.tokens.length !== lines.length) {
      return null;
    }
    return result.tokens.map((row, index) => {
      const source = lines[index] ?? "";
      if (row.length === 0) {
        return plainLine(source);
      }
      const text = row.map((token) => token.content).join("");
      if (text !== source) {
        return plainLine(source);
      }
      return row.map(spanFor);
    });
  } catch {
    return null;
  }
}

/**
 * 同步高亮。仅在高亮器已就绪时可用，用于渲染前直接算出着色结果，
 * 避免「先纯文本、后变色」的闪烁。
 */
export function highlightLinesSync(
  lines: string[],
  lang: HighlightLanguage | null,
): HighlightLine[] | null {
  if (!lang || lines.length === 0 || !loadedHighlighter) {
    return null;
  }
  const total = lines.reduce((sum, line) => sum + line.length + 1, 0);
  if (total > MAX_HIGHLIGHT_CHARS) {
    return null;
  }
  if (!loadedHighlighter.getLoadedLanguages().includes(lang)) {
    return null;
  }
  return tokenize(loadedHighlighter, lines, lang);
}

export async function highlightLines(
  lines: string[],
  lang: HighlightLanguage | null,
): Promise<HighlightLine[] | null> {
  if (!lang || lines.length === 0) {
    return null;
  }
  const total = lines.reduce((sum, line) => sum + line.length + 1, 0);
  if (total > MAX_HIGHLIGHT_CHARS) {
    return null;
  }
  const highlighter = await loadHighlighter();
  if (!highlighter || !highlighter.getLoadedLanguages().includes(lang)) {
    return null;
  }
  return tokenize(highlighter, lines, lang);
}

export function plainHighlightLines(lines: string[]): HighlightLine[] {
  return lines.map(plainLine);
}
