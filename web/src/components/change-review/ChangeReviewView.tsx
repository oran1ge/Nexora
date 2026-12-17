import {
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  CircleAlert,
  FileDiff as FileDiffIcon,
  GitBranch,
  Info,
  LoaderCircle,
  RefreshCw,
  RotateCcw,
  WrapText,
} from "lucide-react";
import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  getBranchChanges,
  getBranchFileDiff,
  getTurnFileDiff,
  getWorkingTreeChanges,
  getWorkingTreeFileDiff,
} from "../../api";
import type {
  BranchChanges,
  ChangedFile,
  FileDiff,
  TurnFileChanges,
} from "../../types";
import { cx, errorMessage, isAbortError } from "../../utils";
import { fileTotals } from "../FileChangesCard";
import { FileWorkspaceTab } from "../FileWorkspaceTab";
import { ChangeDiffPane } from "./ChangeDiffPane";
import { ChangeFileTree, flatFileOrder } from "./ChangeFileTree";

export type ChangeScope = "turn" | "working" | "branch";

export interface TurnChangeSelection {
  sessionId: string;
  summary: TurnFileChanges;
  path?: string;
}

const SCOPE_LABELS: Record<ChangeScope, string> = {
  turn: "本轮",
  working: "未提交",
  branch: "分支",
};

const SCOPE_DESCRIPTIONS: Record<ChangeScope, string> = {
  turn: "当前对话运行产生的文件变更。",
  working: "显示工作区相对 HEAD 的净差异，包含未忽略的新文件。",
  branch: "当前分支相对基线的已提交变更。",
};

const LARGE_DIFF_THRESHOLD = 20;

const WORD_WRAP_STORAGE_KEY = "nexora.change-review.word-wrap";

function readWordWrap(): boolean {
  try {
    return window.localStorage.getItem(WORD_WRAP_STORAGE_KEY) === "true";
  } catch {
    return false;
  }
}

type SummaryLoadState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "ready"; summary: BranchChanges }
  | { status: "error"; message: string };

type FileLoadState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "ready"; diff: FileDiff }
  | { status: "error"; message: string };

function formatCount(value: number): string {
  return value.toLocaleString("en-US");
}

interface ScopeTotals {
  files: number;
  additions: number;
  deletions: number;
}

function scopeTotals(
  files: ChangedFile[],
  totals: { files: number; additions: number; deletions: number } | undefined,
): ScopeTotals {
  if (totals) {
    return {
      files: totals.files,
      additions: totals.additions,
      deletions: totals.deletions,
    };
  }
  const local = fileTotals(files);
  return {
    files: local.count,
    additions: local.additions,
    deletions: local.deletions,
  };
}

export interface ChangeReviewViewProps {
  projectId: string;
  projectName: string;
  turn: TurnChangeSelection | null;
  initialScope?: ChangeScope;
  initialPath?: string;
  onClose: () => void;
}

export function ChangeReviewView({
  projectId,
  projectName,
  turn,
  initialScope,
  initialPath,
  onClose,
}: ChangeReviewViewProps) {
  const defaultScope: ChangeScope =
    initialScope === "working" || initialScope === "branch" ? initialScope : turn ? "turn" : "branch";
  const [activeScope, setActiveScope] = useState<ChangeScope>(defaultScope);
  const [summaryState, setSummaryState] = useState<SummaryLoadState>({
    status: "idle",
  });
  const [summaryVersion, setSummaryVersion] = useState(0);
  const [selectedPath, setSelectedPath] = useState<string | null>(
    initialPath ?? (defaultScope === "turn" ? turn?.path ?? null : null),
  );
  const [filter, setFilter] = useState("");
  const [fileState, setFileState] = useState<FileLoadState>({
    status: "idle",
  });
  const [previewingFile, setPreviewingFile] = useState(false);
  const [selectionRemoved, setSelectionRemoved] = useState(false);
  const [wordWrap, setWordWrap] = useState(readWordWrap);
  const summaryControllerRef = useRef<AbortController | null>(null);
  const fileControllerRef = useRef<AbortController | null>(null);
  const rootRef = useRef<HTMLElement>(null);
  useEffect(() => {
    rootRef.current?.focus({ preventScroll: true });
  }, []);
  const turnIdentity =
    activeScope === "turn" && turn
      ? `${turn.sessionId}:${turn.summary.job_id}`
      : "";

  // turn 对象引用会随后台轮询刷新，但内容（sessionId + job_id）不变。
  // 用 ref 读取，让 loadFileDiff 的引用保持稳定，避免滚动时被重载打断。
  const turnRef = useRef(turn);
  turnRef.current = turn;

  const loadGitSummary = useCallback(
    async (
      scope: "working" | "branch",
      { reloadSelectedFile = true }: { reloadSelectedFile?: boolean } = {},
    ) => {
      summaryControllerRef.current?.abort();
      const controller = new AbortController();
      summaryControllerRef.current = controller;
      setSelectionRemoved(false);
      setSummaryState({ status: "loading" });
      try {
        const summary =
          scope === "working"
            ? await getWorkingTreeChanges(projectId, controller.signal)
            : await getBranchChanges(projectId, controller.signal);
        if (controller.signal.aborted) {
          return null;
        }
        setSummaryState({ status: "ready", summary });
        if (reloadSelectedFile) {
          setSummaryVersion((value) => value + 1);
        }
        setSelectedPath((current) => {
          const keeps = current
            ? summary.files.some((file) => file.path === current)
            : false;
          if (current && !keeps) {
            setPreviewingFile(false);
            setSelectionRemoved(true);
          }
          return keeps ? current : summary.files[0]?.path ?? null;
        });
        return summary;
      } catch (requestError) {
        if (controller.signal.aborted || isAbortError(requestError)) {
          return null;
        }
        setSummaryState({
          status: "error",
          message: errorMessage(requestError),
        });
        return null;
      }
    },
    [projectId],
  );

  const loadFileDiff = useCallback(
    async (scope: ChangeScope, path: string) => {
      fileControllerRef.current?.abort();
      const controller = new AbortController();
      fileControllerRef.current = controller;
      setFileState({ status: "loading" });
      try {
        if (scope === "working") {
          const diff = await getWorkingTreeFileDiff(
            projectId,
            path,
            controller.signal,
          );
          if (!controller.signal.aborted) {
            setFileState({ status: "ready", diff });
          }
          return;
        }
        if (scope === "turn") {
          const currentTurn = turnRef.current;
          if (!currentTurn) {
            setFileState({ status: "idle" });
            return;
          }
          const diff = await getTurnFileDiff(
            currentTurn.sessionId,
            currentTurn.summary.job_id,
            path,
            controller.signal,
          );
          if (!controller.signal.aborted) {
            setFileState({ status: "ready", diff });
          }
          return;
        }
        const revision =
          summaryState.status === "ready" ? summaryState.summary.revision : null;
        if (!revision) {
          setFileState({ status: "idle" });
          return;
        }
        const diff = await getBranchFileDiff(
          projectId,
          path,
          revision,
          controller.signal,
        );
        if (!controller.signal.aborted) {
          setFileState({ status: "ready", diff });
        }
      } catch (requestError) {
        if (controller.signal.aborted || isAbortError(requestError)) {
          return;
        }
        if (
          scope === "branch" &&
          requestError instanceof Error &&
          "status" in requestError &&
          (requestError as { status?: unknown }).status === 409
        ) {
          const summary = await loadGitSummary("branch", {
            reloadSelectedFile: false,
          });
          if (
            controller.signal.aborted ||
            !summary?.available ||
            !summary.revision ||
            !summary.files.some((file) => file.path === path)
          ) {
            return;
          }
          try {
            const diff = await getBranchFileDiff(
              projectId,
              path,
              summary.revision,
              controller.signal,
            );
            if (!controller.signal.aborted) {
              setFileState({ status: "ready", diff });
            }
          } catch (retryError) {
            if (!controller.signal.aborted && !isAbortError(retryError)) {
              setFileState({
                status: "error",
                message: errorMessage(retryError),
              });
            }
          }
          return;
        }
        setFileState({ status: "error", message: errorMessage(requestError) });
      }
    },
    [projectId, turnIdentity, summaryState, loadGitSummary],
  );

  useEffect(() => {
    fileControllerRef.current?.abort();
    setFileState({ status: "idle" });
    setPreviewingFile(false);
    if (activeScope === "turn") {
      summaryControllerRef.current?.abort();
      setSummaryState({ status: "idle" });
      const files = turn?.summary.files ?? [];
      setSelectedPath((current) => {
        if (current && files.some((file) => file.path === current)) {
          return current;
        }
        return turn?.path && files.some((file) => file.path === turn.path)
          ? turn.path
          : files[0]?.path ?? null;
      });
    } else {
      void loadGitSummary(activeScope);
    }
    return () => {
      summaryControllerRef.current?.abort();
    };
  }, [activeScope, projectId, turnIdentity, loadGitSummary]);

  useEffect(() => {
    if (!selectedPath) {
      setFileState({ status: "idle" });
      return;
    }
    if (activeScope !== "turn" && summaryState.status !== "ready") {
      setFileState({ status: "idle" });
      return;
    }
    void loadFileDiff(activeScope, selectedPath);
    return () => {
      fileControllerRef.current?.abort();
    };
  }, [
    activeScope,
    projectId,
    selectedPath,
    summaryState.status,
    summaryVersion,
    turnIdentity,
    loadFileDiff,
  ]);

  useEffect(
    () => () => {
      summaryControllerRef.current?.abort();
      fileControllerRef.current?.abort();
    },
    [],
  );

  const files: ChangedFile[] =
    activeScope === "turn"
      ? turn?.summary.files ?? []
      : summaryState.status === "ready"
        ? summaryState.summary.files
        : [];
  const truncated =
    activeScope === "turn"
      ? turn?.summary.truncated
      : summaryState.status === "ready"
        ? summaryState.summary.truncated
        : false;
  const totals = scopeTotals(
    files,
    activeScope === "turn"
      ? turn?.summary.totals
      : summaryState.status === "ready"
        ? summaryState.summary.totals
        : undefined,
  );
  const order = useMemo(() => flatFileOrder(files), [files]);
  const currentFile = files.find((file) => file.path === selectedPath) ?? null;
  const currentIndex = selectedPath ? order.indexOf(selectedPath) : -1;
  const summaryBusy =
    activeScope !== "turn" &&
    (summaryState.status === "loading" || summaryState.status === "idle");
  const branchPair =
    activeScope === "branch" && summaryState.status === "ready"
      ? {
          branch: summaryState.summary.branch,
          base: summaryState.summary.base,
        }
      : null;

  const selectFile = useCallback((path: string) => {
    setSelectedPath((current) => {
      if (path === current) {
        return current;
      }
      fileControllerRef.current?.abort();
      setFileState({ status: "loading" });
      setSelectionRemoved(false);
      return path;
    });
  }, []);

  const stepFile = useCallback(
    (delta: number) => {
      if (order.length === 0) {
        return;
      }
      const base = currentIndex < 0 ? 0 : currentIndex;
      const next = Math.min(Math.max(base + delta, 0), order.length - 1);
      if (order[next] && order[next] !== selectedPath) {
        selectFile(order[next]);
      }
    },
    [order, currentIndex, selectedPath, selectFile],
  );

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null;
      if (
        !target ||
        target.isContentEditable ||
        target.tagName === "INPUT" ||
        target.tagName === "TEXTAREA" ||
        target.tagName === "SELECT" ||
        event.metaKey ||
        event.ctrlKey ||
        event.altKey ||
        event.isComposing
      ) {
        return;
      }
      if (event.key === "j") {
        event.preventDefault();
        stepFile(1);
      } else if (event.key === "k") {
        event.preventDefault();
        stepFile(-1);
      }
    }
    const node = rootRef.current;
    node?.addEventListener("keydown", handleKeyDown);
    return () => node?.removeEventListener("keydown", handleKeyDown);
  }, [stepFile]);

  function changeScope(scope: ChangeScope) {
    if (scope === activeScope) {
      return;
    }
    summaryControllerRef.current?.abort();
    fileControllerRef.current?.abort();
    setActiveScope(scope);
    setSummaryState({ status: "idle" });
    setSelectedPath(null);
    setPreviewingFile(false);
    setSelectionRemoved(false);
    setFileState({ status: "idle" });
    setFilter("");
  }

  function refreshSummary() {
    if (activeScope === "turn") {
      return;
    }
    fileControllerRef.current?.abort();
    void loadGitSummary(activeScope);
  }

  function toggleWordWrap() {
    setWordWrap((current) => {
      const next = !current;
      try {
        window.localStorage.setItem(WORD_WRAP_STORAGE_KEY, String(next));
      } catch {
        // 无痕模式下写入失败不影响本次切换。
      }
      return next;
    });
  }

  const showLargeNotice = files.length > LARGE_DIFF_THRESHOLD;

  return (
    <main
      ref={rootRef}
      className="cr-view"
      aria-label="变更审查"
      tabIndex={-1}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || event.defaultPrevented) return;
        event.preventDefault();
        event.stopPropagation();
        if (previewingFile) setPreviewingFile(false);
        else onClose();
      }}
    >
      <FileWorkspaceTab icon={FileDiffIcon} title="变更" closeLabel="关闭变更审查" onClose={onClose} />

      <div className="cr-toolbar">
        <div className="cr-toolbar__left">
          <label className="cr-scope-select">
            <span className="cr-visually-hidden">变更范围</span>
            <select
              value={activeScope}
              onChange={(event) =>
                changeScope(event.currentTarget.value as ChangeScope)
              }
            >
              <option value="turn" disabled={!turn}>
                {SCOPE_LABELS.turn}
              </option>
              <option value="working">{SCOPE_LABELS.working}</option>
              <option value="branch">{SCOPE_LABELS.branch}</option>
            </select>
          </label>
          <span className="cr-totals" title={truncated ? "已列出文件合计" : undefined}>
            <span className="cr-totals__add">+{formatCount(totals.additions)}</span>
            <span className="cr-totals__del">−{formatCount(totals.deletions)}</span>
          </span>
          {branchPair?.branch && branchPair.base ? (
            <span className="cr-branch-pair">
              <GitBranch size={13} aria-hidden="true" />
              <span>{projectName ? `${projectName} · ` : ""}{branchPair.branch}</span>
              <ArrowRight size={12} aria-hidden="true" />
              <span>{branchPair.base}</span>
            </span>
          ) : null}
        </div>
        <div className="cr-toolbar__right">
          <button
            type="button"
            className={cx("cr-icon-button", wordWrap && "is-active")}
            aria-label={wordWrap ? "关闭自动换行" : "开启自动换行"}
            title={wordWrap ? "关闭自动换行" : "开启自动换行"}
            aria-pressed={wordWrap}
            onClick={toggleWordWrap}
          >
            <WrapText size={14} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="cr-icon-button"
            aria-label={`刷新${SCOPE_LABELS[activeScope]}变更`}
            title={`刷新${SCOPE_LABELS[activeScope]}变更`}
            onClick={refreshSummary}
            disabled={activeScope === "turn" || summaryBusy}
          >
            <RefreshCw
              className={cx(summaryBusy && "cr-spinner")}
              size={14}
              aria-hidden="true"
            />
          </button>
        </div>
      </div>

      <div className="cr-notice-row">
        {showLargeNotice ? (
          <p className="cr-notice">
            <Info size={14} aria-hidden="true" />
            此差异较大，每次仅显示一个文件
          </p>
        ) : (
          <span className="cr-notice cr-notice--quiet">{SCOPE_DESCRIPTIONS[activeScope]}</span>
        )}
        <span className="cr-stepper">
          <button
            type="button"
            className="cr-icon-button"
            aria-label="上一个文件"
            title="上一个文件 (k)"
            onClick={() => stepFile(-1)}
            disabled={currentIndex <= 0}
          >
            <ChevronLeft size={15} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="cr-icon-button"
            aria-label="下一个文件"
            title="下一个文件 (j)"
            onClick={() => stepFile(1)}
            disabled={currentIndex < 0 || currentIndex >= order.length - 1}
          >
            <ChevronRight size={15} aria-hidden="true" />
          </button>
        </span>
      </div>

      {activeScope !== "turn" && summaryState.status !== "ready" ? (
        <div className="cr-state" role="status">
          {summaryState.status === "error" ? (
            <>
              <CircleAlert size={17} aria-hidden="true" />
              <span>{summaryState.message}</span>
              <button type="button" className="cr-text-button" onClick={refreshSummary}>
                <RotateCcw size={13} aria-hidden="true" />
                重试
              </button>
            </>
          ) : (
            <>
              <LoaderCircle className="cr-spinner" size={17} aria-hidden="true" />
              正在读取{SCOPE_LABELS[activeScope]}变更
            </>
          )}
        </div>
      ) : activeScope !== "turn" &&
        summaryState.status === "ready" &&
        !summaryState.summary.available ? (
        <div className="cr-state">
          <GitBranch size={17} aria-hidden="true" />
          <span>
            {summaryState.summary.reason ||
              `${SCOPE_LABELS[activeScope]}变更当前不可用。`}
          </span>
        </div>
      ) : files.length === 0 ? (
        <div className="cr-state cr-state--empty">
          <FileDiffIcon size={20} aria-hidden="true" />
          <strong>没有文件变更</strong>
          <span>
            {activeScope === "turn"
              ? "本轮对话没有产生可显示的文件改动。"
              : activeScope === "working"
                ? "当前工作区与 HEAD 一致。"
                : "当前分支没有相对基线的已提交变更。"}
          </span>
        </div>
      ) : (
        <div className="cr-body">
          <section className="cr-body__diff" aria-label="文件差异">
            <ChangeDiffPane
              projectId={projectId}
              file={currentFile}
              diff={fileState.status === "ready" ? fileState.diff : null}
              scopeLabel={SCOPE_LABELS[activeScope]}
              loading={fileState.status === "loading"}
              error={fileState.status === "error" ? fileState.message : null}
              onRetry={() => {
                if (selectedPath) {
                  void loadFileDiff(activeScope, selectedPath);
                }
              }}
              previewing={previewingFile}
              onPreviewChange={setPreviewingFile}
              wordWrap={wordWrap}
            />
          </section>
          <section className="cr-body__tree" aria-label="变更文件">
            <ChangeFileTree
              files={files}
              selectedPath={selectedPath}
              onSelect={selectFile}
              filter={filter}
              onFilterChange={setFilter}
              truncated={truncated}
            />
          </section>
        </div>
      )}

      {selectionRemoved ? (
        <p className="cr-selection-note" role="status">
          原先选中的文件已移出当前变更列表。
        </p>
      ) : null}
    </main>
  );
}
