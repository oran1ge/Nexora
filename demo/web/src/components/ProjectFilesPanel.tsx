import {
  ArrowLeft,
  ChevronRight,
  CircleAlert,
  FileText,
  Folder,
  FolderOpen,
  FolderTree,
  LoaderCircle,
  RotateCcw,
} from "lucide-react";
import {
  type KeyboardEvent,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import {
  ApiError,
  getProjectFilePreview,
  getProjectFiles,
} from "../api";
import type { ProjectDirectoryListing, ProjectFileEntry } from "../types";
import { cx, errorMessage, isAbortError } from "../utils";
import { FileWorkspaceTab } from "./FileWorkspaceTab";
import { ProjectFileVersions } from "./ProjectFileVersions";

const SOURCE_ROW_HEIGHT = 20;
const SOURCE_OVERSCAN = 8;

type DirectoryLoadState =
  | { status: "loading" }
  | { status: "ready"; listing: ProjectDirectoryListing }
  | { status: "error"; message: string };

type FilePreviewState =
  | { status: "idle" }
  | { status: "loading" }
  | { status: "ready"; content: string }
  | { status: "error"; message: string; missing: boolean };

function moveTreeFocus(event: KeyboardEvent<HTMLElement>) {
  if (
    event.key !== "ArrowDown" &&
    event.key !== "ArrowUp" &&
    event.key !== "Home" &&
    event.key !== "End"
  ) {
    return;
  }
  const items = Array.from(
    event.currentTarget.querySelectorAll<HTMLElement>(
      "[data-project-tree-item]",
    ),
  );
  if (!items.length) {
    return;
  }
  event.preventDefault();
  const currentIndex = items.indexOf(document.activeElement as HTMLElement);
  let nextIndex = 0;
  if (event.key === "End") {
    nextIndex = items.length - 1;
  } else if (event.key === "ArrowDown") {
    nextIndex = currentIndex < 0 ? 0 : (currentIndex + 1) % items.length;
  } else if (event.key === "ArrowUp") {
    nextIndex =
      currentIndex < 0
        ? items.length - 1
        : (currentIndex - 1 + items.length) % items.length;
  }
  items[nextIndex]?.focus();
}

export function SourceCodeView({
  path,
  content,
}: {
  path: string;
  content: string;
}) {
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(320);
  const lines = useMemo(() => content.split(/\r?\n/), [content]);

  useEffect(() => {
    const node = scrollRef.current;
    if (!node) {
      return;
    }
    setScrollTop(0);
    node.scrollTop = 0;
    const measure = () => setViewportHeight(node.clientHeight || 320);
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(node);
    return () => observer.disconnect();
  }, [content]);

  const start = Math.max(
    0,
    Math.floor(scrollTop / SOURCE_ROW_HEIGHT) - SOURCE_OVERSCAN,
  );
  const visibleCount =
    Math.ceil(viewportHeight / SOURCE_ROW_HEIGHT) + SOURCE_OVERSCAN * 2;
  const end = Math.min(lines.length, start + visibleCount);
  const visibleLines = lines.slice(start, end);

  return (
    <div
      ref={scrollRef}
      className="fc-source"
      role="region"
      aria-label={`${path} 源码，共 ${lines.length} 行`}
      tabIndex={0}
      onScroll={(event) => setScrollTop(event.currentTarget.scrollTop)}
    >
      <div
        className="fc-source__canvas"
        style={{ height: lines.length * SOURCE_ROW_HEIGHT }}
      >
        <div
          className="fc-source__window"
          style={{ transform: `translateY(${start * SOURCE_ROW_HEIGHT}px)` }}
        >
          {visibleLines.map((line, index) => {
            const lineNumber = start + index + 1;
            return (
              <div
                key={lineNumber}
                className="fc-source__line"
                style={{ height: SOURCE_ROW_HEIGHT }}
              >
                <span className="fc-source__number" aria-hidden="true">
                  {lineNumber}
                </span>
                <span className="fc-source__code">{line || "\u00A0"}</span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

export function FileSourceLoader({
  projectId,
  path,
  onDocumentRegistered,
}: {
  projectId: string;
  path: string | null;
  onDocumentRegistered?: () => void;
}) {
  const [attempt, setAttempt] = useState(0);
  const [state, setState] = useState<FilePreviewState>({ status: "idle" });

  useEffect(() => {
    if (!path) {
      setState({ status: "idle" });
      return;
    }
    const controller = new AbortController();
    setState({ status: "loading" });
    void getProjectFilePreview(projectId, path, controller.signal)
      .then((preview) => {
        if (!controller.signal.aborted) {
          setState({ status: "ready", content: preview.content });
        }
      })
      .catch((requestError: unknown) => {
        if (controller.signal.aborted || isAbortError(requestError)) {
          return;
        }
        const missing =
          requestError instanceof ApiError && requestError.status === 404;
        setState({
          status: "error",
          message: missing
            ? "文件已不存在或无法读取"
            : errorMessage(requestError),
          missing,
        });
      });
    return () => controller.abort();
  }, [attempt, path, projectId]);

  if (!path) {
    return (
      <div className="fc-file-state">
        <FileText size={18} aria-hidden="true" />
        <span>从目录选择一个文件查看源码。</span>
      </div>
    );
  }

  if (state.status === "loading" || state.status === "idle") {
    return (
      <div className="fc-file-state" role="status">
        <LoaderCircle className="fc-spinner" size={18} aria-hidden="true" />
        正在读取文件
      </div>
    );
  }

  if (state.status === "error") {
    return (
      <div
        className={cx(
          "fc-file-state",
          "fc-file-state--error",
          state.missing && "fc-file-state--missing",
        )}
        role="alert"
      >
        <CircleAlert size={18} aria-hidden="true" />
        <span>
          {state.message}
          {state.missing ? (
            <small className="fc-file-state__detail">
              此路径可能已删除、移动，或不是可读的 UTF-8 文本文件。
            </small>
          ) : null}
        </span>
        <button type="button" onClick={() => setAttempt((value) => value + 1)}>
          <RotateCcw size={13} aria-hidden="true" />
          重试
        </button>
      </div>
    );
  }

  return (
    <>
      {onDocumentRegistered && /\.(?:md|markdown)$/i.test(path) ? (
        <ProjectFileVersions
          projectId={projectId}
          path={path}
          canRegister={/^\uFEFF?---\r?\n/.test(state.content)}
          onRegistered={onDocumentRegistered}
        />
      ) : null}
      <SourceCodeView path={path} content={state.content} />
    </>
  );
}

export function ProjectFileReferences({
  projectId,
  paths,
  label,
}: {
  projectId?: string;
  paths?: string[];
  label: string;
}) {
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  if (!projectId || !paths?.length) return null;

  return paths.map((path) => {
    const open = selectedPath === path;
    return (
      <div key={path}>
        <button
          type="button"
          className="handoff-artifact"
          aria-expanded={open}
          title={path}
          onClick={() => setSelectedPath(open ? null : path)}
        >
          <FileText size={16} aria-hidden="true" />
          <span><strong>{path}</strong><small>{label}</small></span>
          <ChevronRight size={15} aria-hidden="true" />
        </button>
        {open ? <FileSourceLoader projectId={projectId} path={path} /> : null}
      </div>
    );
  });
}

export function ProjectFilesWorkspace({ projectId, projectName, onClose, onDocumentRegistered }: {
  projectId: string;
  projectName: string;
  onClose: () => void;
  onDocumentRegistered: () => void;
}) {
  const [directoryStates, setDirectoryStates] = useState<
    Record<string, DirectoryLoadState>
  >({});
  const [expandedDirectories, setExpandedDirectories] = useState<Set<string>>(
    new Set(),
  );
  const [selectedPath, setSelectedPath] = useState<string | null>(null);
  const directoryControllers = useRef(new Map<string, AbortController>());
  const workspaceRef = useRef<HTMLElement>(null);
  const treePaneRef = useRef<HTMLElement | null>(null);
  const previewPaneRef = useRef<HTMLElement | null>(null);

  async function loadDirectory(directory: string) {
    const previous = directoryControllers.current.get(directory);
    previous?.abort();
    const controller = new AbortController();
    directoryControllers.current.set(directory, controller);
    setDirectoryStates((current) => ({
      ...current,
      [directory]: { status: "loading" },
    }));
    try {
      const listing = await getProjectFiles(
        projectId,
        directory,
        controller.signal,
      );
      if (!controller.signal.aborted) {
        setDirectoryStates((current) => ({
          ...current,
          [directory]: { status: "ready", listing },
        }));
      }
    } catch (requestError) {
      if (!controller.signal.aborted && !isAbortError(requestError)) {
        setDirectoryStates((current) => ({
          ...current,
          [directory]: {
            status: "error",
            message: errorMessage(requestError),
          },
        }));
      }
    } finally {
      if (directoryControllers.current.get(directory) === controller) {
        directoryControllers.current.delete(directory);
      }
    }
  }

  useEffect(() => {
    workspaceRef.current?.focus({ preventScroll: true });
    setDirectoryStates({});
    setExpandedDirectories(new Set());
    setSelectedPath(null);
    void loadDirectory(".");
    return () => {
      for (const controller of directoryControllers.current.values()) {
        controller.abort();
      }
      directoryControllers.current.clear();
    };
  }, [projectId]);

  function toggleDirectory(directory: string, currentlyExpanded: boolean) {
    setExpandedDirectories((current) => {
      const next = new Set(current);
      if (currentlyExpanded) {
        next.delete(directory);
      } else {
        next.add(directory);
      }
      return next;
    });
    if (
      !currentlyExpanded &&
      directoryStates[directory]?.status !== "ready"
    ) {
      void loadDirectory(directory);
    }
  }

  function openFile(path: string, fromKeyboard: boolean) {
    setSelectedPath(path);
    window.requestAnimationFrame(() => {
      if (fromKeyboard || treePaneRef.current?.getClientRects().length === 0) {
        previewPaneRef.current?.focus({ preventScroll: true });
      }
    });
  }

  function retryDirectory(directory: string) {
    const focusTarget = directory === "."
      ? treePaneRef.current
      : treePaneRef.current?.querySelector<HTMLElement>(
          '[data-project-directory-path="' + CSS.escape(directory) + '"]',
        );
    focusTarget?.focus();
    void loadDirectory(directory);
  }

  function closePreview() {
    const path = selectedPath;
    setSelectedPath(null);
    window.requestAnimationFrame(() => {
      const target = path
        ? treePaneRef.current?.querySelector<HTMLElement>(
            `[data-project-file-path="${CSS.escape(path)}"]`,
          )
        : null;
      (
        target ??
        treePaneRef.current?.querySelector<HTMLElement>(
          "[data-project-tree-item]",
        )
      )?.focus();
    });
  }

  const rootState = directoryStates["."];

  function renderFile(entry: ProjectFileEntry, depth: number) {
    return (
      <li key={entry.path}>
        <button
          type="button"
          className={cx(
            "fc-tree__file",
            selectedPath === entry.path && "is-active",
          )}
          style={{ paddingLeft: 23 + depth * 15 }}
          data-project-tree-item
          data-project-file-path={entry.path}
          aria-current={selectedPath === entry.path ? "true" : undefined}
          title={entry.path}
          onClick={(event) => openFile(entry.path, event.detail === 0)}
        >
          <FileText size={13} aria-hidden="true" />
          <span className="fc-tree__name">{entry.name}</span>
        </button>
      </li>
    );
  }

  function renderDirectory(entry: ProjectFileEntry, depth: number) {
    const expanded = expandedDirectories.has(entry.path);
    const state = directoryStates[entry.path];
    return (
      <li key={entry.path}>
        <button
          type="button"
          className="fc-tree__directory"
          style={{ paddingLeft: 6 + depth * 15 }}
          data-project-tree-item
          data-project-directory-path={entry.path}
          aria-expanded={expanded}
          onClick={() => toggleDirectory(entry.path, expanded)}
          onKeyDown={(event) => {
            if (event.key === "ArrowRight" && !expanded) {
              event.preventDefault();
              toggleDirectory(entry.path, false);
            } else if (event.key === "ArrowLeft" && expanded) {
              event.preventDefault();
              toggleDirectory(entry.path, true);
            }
          }}
        >
          <ChevronRight
            className={cx("fc-tree__chevron", expanded && "is-open")}
            size={13}
            aria-hidden="true"
          />
          {expanded ? (
            <FolderOpen size={14} aria-hidden="true" />
          ) : (
            <Folder size={14} aria-hidden="true" />
          )}
          <span className="fc-tree__name">{entry.name}</span>
        </button>
        {expanded ? (
          <ul className="fc-tree__children">
            {state?.status === "loading" ? (
              <li className="fc-tree__state" role="status">
                <LoaderCircle
                  className="fc-spinner"
                  size={13}
                  aria-hidden="true"
                />
                正在读取目录
              </li>
            ) : state?.status === "error" ? (
              <li className="fc-tree__state fc-tree__state--error" role="alert">
                <span>{state.message}</span>
                <button type="button" onClick={() => retryDirectory(entry.path)}>
                  重试
                </button>
              </li>
            ) : state?.status === "ready" ? (
              <>
                {state.listing.entries.map((child) =>
                  child.type === "directory"
                    ? renderDirectory(child, depth + 1)
                    : renderFile(child, depth + 1),
                )}
                {state.listing.truncated ? (
                  <li className="fc-tree__state">目录内容过长，仅显示部分条目。</li>
                ) : state.listing.entries.length === 0 ? (
                  <li className="fc-tree__state">空目录</li>
                ) : null}
              </>
            ) : null}
          </ul>
        ) : null}
      </li>
    );
  }

  return (
    <main
      ref={workspaceRef}
      className="cr-view"
      aria-label="项目文件"
      tabIndex={-1}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || event.defaultPrevented) return;
        event.preventDefault();
        if (selectedPath) closePreview();
        else onClose();
      }}
    >
      <FileWorkspaceTab icon={FolderTree} title="项目文件" closeLabel="关闭项目文件" onClose={onClose} />
      <div className={cx("cr-body pf-layout", selectedPath && "is-previewing")}>
        {selectedPath ? (
          <section
            ref={previewPaneRef}
            className="cr-body__diff pf-preview"
            aria-label="文件源码"
            tabIndex={-1}
          >
            <div className="fc-source-toolbar">
              <button type="button" className="fc-toolbar-action" onClick={closePreview}>
                <ArrowLeft size={13} aria-hidden="true" />
                返回目录
              </button>
              <div className="fc-source-toolbar__path" title={selectedPath}>
                <FileText size={14} aria-hidden="true" />
                <span>{selectedPath}</span>
              </div>
            </div>
            <div className="pf-preview__body">
              <FileSourceLoader
                key={selectedPath}
                projectId={projectId}
                path={selectedPath}
                onDocumentRegistered={onDocumentRegistered}
              />
            </div>
          </section>
        ) : (
          <div className="cr-body__diff pf-preview">
            <div className="cr-state cr-state--empty">
              <FileText size={20} aria-hidden="true" />
              <span>选择一个文件查看源码。</span>
            </div>
          </div>
        )}

        <section
          ref={treePaneRef}
          className="cr-body__tree pf-tree-pane"
          aria-label="项目文件目录"
          tabIndex={-1}
        >
          <h2 className="pf-tree-pane__project" title={projectName}>{projectName}</h2>
          <div className="pf-tree-pane__body">
            {rootState?.status === "loading" || !rootState ? (
              <div className="fc-panel__state" role="status">
                <LoaderCircle className="fc-spinner" size={16} aria-hidden="true" />
                正在读取项目目录
              </div>
            ) : rootState.status === "error" ? (
              <div className="fc-panel__state fc-panel__state--error" role="alert">
                <CircleAlert size={16} aria-hidden="true" />
                <span>{rootState.message}</span>
                <button type="button" onClick={() => retryDirectory(".")}>
                  <RotateCcw size={13} aria-hidden="true" />
                  重试
                </button>
              </div>
            ) : rootState.listing.entries.length === 0 ? (
              <div className="fc-file-state">
                <Folder size={18} aria-hidden="true" />
                <span>项目目录为空。</span>
              </div>
            ) : (
              <>
                {rootState.listing.truncated ? (
                  <p className="fc-list__truncated">目录内容过长，仅显示部分条目。</p>
                ) : null}
                <ul className="fc-tree" aria-label="项目文件" onKeyDown={moveTreeFocus}>
                  {rootState.listing.entries.map((entry) =>
                    entry.type === "directory"
                      ? renderDirectory(entry, 0)
                      : renderFile(entry, 0),
                  )}
                </ul>
              </>
            )}
          </div>
        </section>
      </div>
    </main>
  );
}
