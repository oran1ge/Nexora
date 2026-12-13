import type {
  HighlightLang,
  HighlightRequest,
  HighlightResponse,
  HighlightSpan,
} from "./highlight.worker";

/**
 * 高亮 Worker 池。对齐 T3 Code 的 WorkerPoolManager 思路：
 * 池大小按 CPU 核数取 2-6，每个 Worker 同时只跑一个任务，
 * 请求按 id 路由，空闲 30 秒后回收，避免反复创建。
 */

const IDLE_TTL_MS = 30_000;
const MAX_LINE_LENGTH = 1_000;
const MAX_TOTAL_CHARS = 120_000;

export type { HighlightLang, HighlightSpan };

interface QueuedJob {
  id: number;
  lang: HighlightLang;
  lines: string[];
  resolve: (spans: HighlightSpan[][] | null) => void;
}

interface PoolWorker {
  worker: Worker;
  job: QueuedJob | null;
}

function resolvePoolSize(): number {
  const cores =
    typeof navigator === "undefined"
      ? 4
      : Math.max(1, navigator.hardwareConcurrency || 4);
  return Math.max(2, Math.min(6, Math.floor(cores / 2)));
}

let pool: PoolWorker[] | null = null;
let idleTimer: ReturnType<typeof setTimeout> | undefined;
let nextId = 1;
const queue: QueuedJob[] = [];

function createWorker(): PoolWorker {
  const worker = new Worker(new URL("./highlight.worker.ts", import.meta.url), {
    type: "module",
  });
  const entry: PoolWorker = { worker, job: null };
  worker.onmessage = (event: MessageEvent<HighlightResponse>) => {
    if (!entry.job || entry.job.id !== event.data.id) {
      return;
    }
    const { resolve } = entry.job;
    entry.job = null;
    resolve(event.data.spans);
    dispatch();
  };
  worker.onerror = () => {
    // Worker 崩溃：让在途与排队任务全部回退纯文本，界面不会卡住。
    if (entry.job) {
      entry.job.resolve(null);
      entry.job = null;
    }
    for (const job of queue.splice(0, queue.length)) {
      job.resolve(null);
    }
    terminatePool();
  };
  return entry;
}

function ensurePool(): PoolWorker[] {
  if (!pool) {
    pool = Array.from({ length: resolvePoolSize() }, createWorker);
  }
  clearTimeout(idleTimer);
  idleTimer = undefined;
  return pool;
}

function terminatePool() {
  if (!pool) {
    return;
  }
  for (const entry of pool) {
    entry.worker.terminate();
  }
  pool = null;
}

function isIdle(): boolean {
  return Boolean(pool && pool.every((entry) => entry.job === null) && queue.length === 0);
}

function scheduleIdleTermination() {
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => {
    if (isIdle()) {
      terminatePool();
    }
  }, IDLE_TTL_MS);
}

function dispatch() {
  if (!pool) {
    return;
  }
  if (queue.length === 0) {
    if (isIdle()) {
      scheduleIdleTermination();
    }
    return;
  }
  const free = pool.find((entry) => entry.job === null);
  const job = queue.shift();
  if (!free || !job) {
    if (job) {
      queue.unshift(job);
    }
    return;
  }
  free.job = job;
  const request: HighlightRequest = {
    id: job.id,
    lang: job.lang,
    lines: job.lines,
  };
  free.worker.postMessage(request);
}

export function isWorkerPoolSupported(): boolean {
  return typeof Worker !== "undefined";
}

/**
 * 在 Worker 池里高亮一段文本。返回与输入行一一对应的 span 行；
 * Worker 不可用、含超长行或失败时返回 null，由调用方回退纯文本。
 */
export function highlightInWorker(
  lines: string[],
  lang: HighlightLang | null,
): Promise<HighlightSpan[][] | null> {
  if (!lang || lines.length === 0 || !isWorkerPoolSupported()) {
    return Promise.resolve(null);
  }
  // 超长行不 tokenize，避免正则回溯卡住 Worker（对齐 T3 Code 的 tokenizeMaxLineLength）。
  if (lines.some((line) => line.length > MAX_LINE_LENGTH)) {
    return Promise.resolve(null);
  }
  const total = lines.reduce((sum, line) => sum + line.length + 1, 0);
  if (total > MAX_TOTAL_CHARS) {
    return Promise.resolve(null);
  }

  ensurePool();
  return new Promise((resolve) => {
    queue.push({ id: nextId++, lang, lines, resolve });
    dispatch();
  });
}
