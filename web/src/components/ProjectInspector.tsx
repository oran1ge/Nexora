import {
  ArrowLeft,
  ArrowUpRight,
  Check,
  ChevronRight,
  Cpu,
  FileDiff,
  FileText,
  FolderTree,
  History,
  MessagesSquare,
  PanelRight,
  PlugZap,
  Settings2,
  X,
} from "lucide-react";
import {
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
  useEffect,
  useRef,
  useState,
} from "react";
import type {
  Handoff,
  LibraryAgent,
  LibraryData,
  Plugin,
  Session,
  TurnFileChanges,
  WorkspaceData,
} from "../types";
import {
  COLLABORATION_STATUS_LABELS,
  HANDOFF_STATUS_LABELS,
} from "../types";
import {
  cx,
  formatBytes,
  formatDateTime,
} from "../utils";
import { ArtifactPreview } from "./ArtifactPreview";
import { OrchestratorTodos } from "./OrchestratorTodos";
import { ProjectFileReferences } from "./ProjectFilesPanel";
import {
  ProjectWorkboard,
  WorkboardConfirmations,
} from "./ProjectWorkboard";
import {
  graphSourceName,
  graphTargetName,
} from "./CollaborationGraph";
import {
  IconButton,
  InlineNotice,
  Spinner,
  Tabs,
  type TabItem,
} from "./ui";

export type WorkboardView = "overview" | "files" | "agents" | "collaboration";
export type InspectorView = WorkboardView | "artifact";
export const WORKBOARD_DRAWER_QUERY = "(max-width: 1160px)";

type WorkboardDetail = { kind: "handoff"; id: string };

const WORKBOARD_TABS: TabItem<WorkboardView>[] = [
  { value: "overview", label: "概览" },
  { value: "files", label: "文件与变更" },
  { value: "collaboration", label: "协作" },
];
const WORKBOARD_TAB_ID = "project-workboard";
const DEFAULT_INSPECTOR_WIDTH = 320;
const DEFAULT_FILE_INSPECTOR_WIDTH = 460;
const EXPANDED_INSPECTOR_WIDTH = 640;
const MIN_INSPECTOR_WIDTH = 280;
const MAX_INSPECTOR_WIDTH = 760;
const DEFAULT_INSPECTOR_HEIGHT = 300;
const MIN_INSPECTOR_HEIGHT = 180;
const MAX_INSPECTOR_HEIGHT = 640;
const INSPECTOR_TOP_GAP = 16;
const INSPECTOR_EDGE_GAP = 16;
const INSPECTOR_WIDTH_STORAGE_KEY = "nexora.inspector-width";
const INSPECTOR_HEIGHT_STORAGE_KEY = "nexora.inspector-height";

type ResizeEdge = "n" | "s" | "e" | "w" | "ne" | "nw" | "se" | "sw";

const RESIZE_EDGES: ResizeEdge[] = ["n", "s", "e", "w", "ne", "nw", "se", "sw"];

function readStoredNumber(key: string): number | null {
  const raw = window.localStorage.getItem(key);
  if (raw === null) return null;
  const value = Number(raw);
  return Number.isFinite(value) && value > 0 ? value : null;
}

function clampInspectorWidth(width: number, viewportWidth: number): number {
  const viewportLimit = Math.max(
    MIN_INSPECTOR_WIDTH,
    Math.min(MAX_INSPECTOR_WIDTH, viewportWidth - 48),
  );
  return Math.min(Math.max(width, MIN_INSPECTOR_WIDTH), viewportLimit);
}

interface ProjectInspectorProps {
  workspace: WorkspaceData;
  library: LibraryData;
  drawer: boolean;
  view: InspectorView;
  currentSession: Session | null;
  artifactReturnView: WorkboardView;
  selectedArtifactId: string | null;
  latestChanges?: TurnFileChanges;
  roomOpening: boolean;
  onWidthChange?: (width: number) => void;
  onClose: () => void;
  onOpenRoom: () => void;
  onOpenRoomHistory: () => void;
  onSelectView: (view: WorkboardView) => void;
  onOpenProjectFiles: () => void;
  onOpenChanges: (scope: "turn" | "working" | "branch", path?: string) => void;
  onOpenArtifact: (artifactId: string) => void;
  onOpenSession: (sessionId: string) => void;
  onAddMember: () => void;
  onDecideHandoff: (handoffId: string, approve: boolean) => Promise<boolean>;
}

export function ProjectInspector({
  workspace,
  library,
  drawer,
  view,
  currentSession,
  artifactReturnView,
  selectedArtifactId,
  latestChanges,
  roomOpening,
  onWidthChange,
  onClose,
  onOpenRoom,
  onOpenRoomHistory,
  onSelectView,
  onOpenProjectFiles,
  onOpenChanges,
  onOpenArtifact,
  onOpenSession,
  onAddMember,
  onDecideHandoff,
}: ProjectInspectorProps) {
  const [detail, setDetail] = useState<WorkboardDetail | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [viewport, setViewport] = useState(() => ({
    width: window.innerWidth,
    height: window.innerHeight,
  }));
  const [preferredWidth, setPreferredWidth] = useState(() => readStoredNumber(INSPECTOR_WIDTH_STORAGE_KEY));
  const [preferredHeight, setPreferredHeight] = useState(() => readStoredNumber(INSPECTOR_HEIGHT_STORAGE_KEY));
  const activeTab = view === "artifact" ? artifactReturnView : view;
  const fileWorkspace = activeTab === "files";
  const defaultWidth = fileWorkspace ? DEFAULT_FILE_INSPECTOR_WIDTH : DEFAULT_INSPECTOR_WIDTH;
  const baseWidth = clampInspectorWidth(preferredWidth ?? defaultWidth, viewport.width);
  const expandedWidth = Math.max(baseWidth, clampInspectorWidth(EXPANDED_INSPECTOR_WIDTH, viewport.width));
  const inspectorWidth = expanded ? expandedWidth : baseWidth;
  const inspectorHeight = Math.min(
    Math.max(preferredHeight ?? DEFAULT_INSPECTOR_HEIGHT, MIN_INSPECTOR_HEIGHT),
    Math.min(MAX_INSPECTOR_HEIGHT, viewport.height - 120),
  );
  const panelRef = useRef<HTMLElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const detailHeadingRef = useRef<HTMLHeadingElement>(null);
  const resizeState = useRef<{
    edge: ResizeEdge;
    startX: number;
    startY: number;
    startWidth: number;
    startHeight: number;
    width: number;
    height: number;
  } | null>(null);

  useEffect(() => () => {
    document.body.classList.remove("is-resizing-inspector");
  }, []);
  useEffect(() => {
    if (drawer) panelRef.current?.focus();
  }, [drawer]);
  useEffect(() => {
    const updateViewport = () => setViewport({ width: window.innerWidth, height: window.innerHeight });
    window.addEventListener("resize", updateViewport);
    return () => window.removeEventListener("resize", updateViewport);
  }, []);

  useEffect(() => {
    onWidthChange?.(Math.round(inspectorWidth));
  }, [inspectorWidth, onWidthChange]);

  function rememberWidth(width: number) {
    setPreferredWidth(width);
    window.localStorage.setItem(INSPECTOR_WIDTH_STORAGE_KEY, String(width));
  }

  function rememberHeight(height: number) {
    setPreferredHeight(height);
    window.localStorage.setItem(INSPECTOR_HEIGHT_STORAGE_KEY, String(height));
  }

  function startResize(edge: ResizeEdge, event: ReactPointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    const rect = panelRef.current?.getBoundingClientRect();
    const startWidth = rect?.width ?? inspectorWidth;
    const startHeight = rect?.height ?? inspectorHeight;
    resizeState.current = {
      edge,
      startX: event.clientX,
      startY: event.clientY,
      startWidth,
      startHeight,
      width: startWidth,
      height: startHeight,
    };
    document.body.classList.add("is-resizing-inspector");
  }

  function resize(event: ReactPointerEvent<HTMLDivElement>) {
    const drag = resizeState.current;
    if (!drag) return;
    const deltaX = event.clientX - drag.startX;
    const deltaY = event.clientY - drag.startY;
    const horizontal = drag.edge.includes("e") ? 1 : drag.edge.includes("w") ? -1 : 0;
    const vertical = drag.edge.includes("s") ? 1 : drag.edge.includes("n") ? -1 : 0;
    const maxWidth = Math.max(MIN_INSPECTOR_WIDTH, Math.min(MAX_INSPECTOR_WIDTH, viewport.width - INSPECTOR_EDGE_GAP * 2));
    const maxHeight = Math.max(
      MIN_INSPECTOR_HEIGHT,
      Math.min(MAX_INSPECTOR_HEIGHT, viewport.height - INSPECTOR_TOP_GAP - INSPECTOR_EDGE_GAP),
    );
    drag.width = Math.min(Math.max(drag.startWidth + deltaX * horizontal, MIN_INSPECTOR_WIDTH), maxWidth);
    drag.height = Math.min(Math.max(drag.startHeight + deltaY * vertical, MIN_INSPECTOR_HEIGHT), maxHeight);
    setExpanded(false);
    setPreferredWidth(drag.width);
    setPreferredHeight(drag.height);
  }

  function finishResize() {
    if (!resizeState.current) return;
    rememberWidth(resizeState.current.width);
    rememberHeight(resizeState.current.height);
    resizeState.current = null;
    document.body.classList.remove("is-resizing-inspector");
  }

  const project = workspace.project;
  const plan = workspace.plans.find((item) => item.session_id === currentSession?.id);
  const pendingHandoffs = workspace.handoffs.filter((handoff) => handoff.status === "needs_confirmation");
  const handoff = view === "collaboration" && detail?.kind === "handoff"
    ? workspace.handoffs.find((item) => item.id === detail.id)
    : undefined;
  const artifactId = view === "artifact" ? selectedArtifactId : null;
  const detailTitle = artifactId ? "文件预览"
    : handoff ? "协作详情"
    : null;
  const activeTabLabel = WORKBOARD_TABS.find((tab) => tab.value === activeTab)?.label;

  useEffect(() => {
    if (contentRef.current) contentRef.current.scrollTop = 0;
    detailHeadingRef.current?.focus();
  }, [view, handoff?.id, artifactId]);

  if (!project) return null;

  function focusTab(tab: WorkboardView) {
    requestAnimationFrame(() => document.getElementById(WORKBOARD_TAB_ID + "-tab-" + tab)?.focus());
  }

  function selectTab(tab: WorkboardView) {
    if (tab === activeTab && !detailTitle) return;
    setDetail(null);
    onSelectView(tab);
  }

  function returnFromDetail() {
    if (view === "artifact") {
      onSelectView(artifactReturnView);
    } else {
      setDetail(null);
    }
    focusTab(activeTab);
  }

  function openCollaboration() {
    selectTab("collaboration");
    focusTab("collaboration");
  }

  function openSession(sessionId: string) {
    if (drawer) onClose();
    else {
      setDetail(null);
      onSelectView("overview");
    }
    onOpenSession(sessionId);
  }

  let content;
  if (artifactId) {
    content = (
      <ArtifactPreview
        key={artifactId}
        artifactId={artifactId}
        artifact={workspace.artifacts.find((item) => item.id === artifactId)}
      />
    );
  } else if (handoff) {
    content = (
      <HandoffDetails
        key={handoff.id}
        handoff={handoff}
        workspace={workspace}
        library={library}
        onOpenSession={openSession}
        onOpenArtifact={onOpenArtifact}
        onDecide={onDecideHandoff}
      />
    );
  } else if (view === "files") {
    content = null;
  } else if (view === "collaboration") {
    content = (
      <>
        <WorkboardConfirmations
          handoffs={pendingHandoffs}
          workspace={workspace}
          libraryAgents={library.agents}
          onOpenHandoff={(id) => setDetail({ kind: "handoff", id })}
        />
        <section className="workboard-section" aria-labelledby="workboard-todos">
          <div className="workboard-section__heading">
            <h3 id="workboard-todos">当前会话待办</h3>
          </div>
          <OrchestratorTodos
            key={currentSession?.id}
            plan={plan}
            workspace={workspace}
            onOpenSession={openSession}
            onOpenArtifact={onOpenArtifact}
            onOpenHandoff={(id) => setDetail({ kind: "handoff", id })}
          />
        </section>
      </>
    );
  } else {
    content = (
      <ProjectWorkboard
        workspace={workspace}
        currentSession={currentSession}
        plan={plan}
        pendingCount={pendingHandoffs.length}
        latestChanges={latestChanges}
        onOpenChanges={onOpenChanges}
        onOpenArtifact={onOpenArtifact}
        onOpenSession={openSession}
        onAddMember={onAddMember}
        onOpenCollaboration={openCollaboration}
      />
    );
  }

  return (
    <aside
      ref={panelRef}
      id="project-inspector"
      className="project-inspector is-open"
      style={{
        "--inspector-width": inspectorWidth + "px",
        "--inspector-height": inspectorHeight + "px",
      } as CSSProperties}
      aria-label="项目工作板"
      role={drawer ? "dialog" : undefined}
      aria-modal={drawer || undefined}
      tabIndex={drawer ? -1 : undefined}
      onKeyDown={(event) => {
        if (drawer && event.key === "Tab" && !event.defaultPrevented) {
          const controls = Array.from(event.currentTarget.querySelectorAll<HTMLElement>(
            "button:not([disabled]), a[href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), summary, [tabindex='0']",
          )).filter((element) => element.tabIndex >= 0 && element.getClientRects().length > 0);
          const first = controls[0];
          const last = controls.at(-1);
          if (event.shiftKey && (event.target === first || event.target === event.currentTarget)) {
            event.preventDefault();
            last?.focus();
          } else if (!event.shiftKey && event.target === last) {
            event.preventDefault();
            first?.focus();
          }
        }
        if (event.key !== "Escape" || event.defaultPrevented) return;
        event.stopPropagation();
        if (drawer) onClose();
        else if (detailTitle) returnFromDetail();
        else if (activeTab === "overview") onClose();
        else {
          selectTab("overview");
          focusTab("overview");
        }
      }}
    >
      {!drawer ? (
        <div
          className="inspector-resize-handle"
          role="separator"
          aria-orientation="vertical"
          aria-label="调整工作板大小"
          aria-valuemin={MIN_INSPECTOR_WIDTH}
          aria-valuemax={MAX_INSPECTOR_WIDTH}
          aria-valuenow={Math.round(inspectorWidth)}
          tabIndex={0}
          onPointerDown={(event) => startResize("w", event)}
          onPointerMove={resize}
          onPointerUp={finishResize}
          onPointerCancel={finishResize}
          onDoubleClick={() => {
            setExpanded(false);
            setPreferredWidth(null);
            setPreferredHeight(null);
            window.localStorage.removeItem(INSPECTOR_WIDTH_STORAGE_KEY);
            window.localStorage.removeItem(INSPECTOR_HEIGHT_STORAGE_KEY);
          }}
          onKeyDown={(event) => {
            const step = 16;
            const moves: Record<string, { dx: number; dy: number }> = {
              ArrowLeft: { dx: step, dy: 0 },
              ArrowRight: { dx: -step, dy: 0 },
              ArrowUp: { dx: 0, dy: step },
              ArrowDown: { dx: 0, dy: -step },
            };
            const move = moves[event.key];
            if (!move) return;
            event.preventDefault();
            setExpanded(false);
            const maxWidth = Math.max(
              MIN_INSPECTOR_WIDTH,
              Math.min(MAX_INSPECTOR_WIDTH, viewport.width - INSPECTOR_EDGE_GAP * 2),
            );
            const maxHeight = Math.max(
              MIN_INSPECTOR_HEIGHT,
              Math.min(MAX_INSPECTOR_HEIGHT, viewport.height - INSPECTOR_TOP_GAP - INSPECTOR_EDGE_GAP),
            );
            rememberWidth(Math.min(Math.max(inspectorWidth + move.dx, MIN_INSPECTOR_WIDTH), maxWidth));
            rememberHeight(Math.min(Math.max(inspectorHeight + move.dy, MIN_INSPECTOR_HEIGHT), maxHeight));
          }}
        />
      ) : null}
      {!drawer
        ? RESIZE_EDGES.filter((edge) => edge !== "w").map((edge) => (
            <div
              key={edge}
              className="inspector-resize-edge"
              data-edge={edge}
              onPointerDown={(event) => startResize(edge, event)}
              onPointerMove={resize}
              onPointerUp={finishResize}
              onPointerCancel={finishResize}
            />
          ))
        : null}
      <header className="workboard-header">
        <span className="workboard-header__icon"><PanelRight size={17} aria-hidden="true" /></span>
        <div className="workboard-header__title">
          <h2>项目工作板</h2>
          <p title={project.name}>{project.name}</p>
        </div>
        <IconButton label="历史推演" data-room-history-trigger onClick={onOpenRoomHistory}>
          <History size={17} aria-hidden="true" />
        </IconButton>
        {currentSession ? (
          <IconButton
            label={roomOpening ? "正在查找推演室" : "打开当前会话的推演室"}
            onClick={onOpenRoom}
            disabled={roomOpening}
          >
            {roomOpening ? <Spinner size={14} /> : <MessagesSquare size={17} />}
          </IconButton>
        ) : null}
        {pendingHandoffs.length > 0 ? (
          <button
            type="button"
            className="workboard-pending"
            onClick={openCollaboration}
            aria-label={`${pendingHandoffs.length} 项协作待确认`}
          >
            {pendingHandoffs.length}
          </button>
        ) : null}
        {drawer ? (
          <IconButton label="关闭工作板" onClick={onClose}>
            <X size={16} />
          </IconButton>
        ) : null}
      </header>

      <Tabs
        items={WORKBOARD_TABS}
        value={activeTab}
        onChange={selectTab}
        className="workboard-tabs"
        ariaLabel="项目工作板"
        idPrefix={WORKBOARD_TAB_ID}
      />

      {WORKBOARD_TABS.map((tab) => (
        <div
          key={tab.value}
          className="workboard-pane"
          role="tabpanel"
          id={WORKBOARD_TAB_ID + "-panel-" + tab.value}
          aria-labelledby={WORKBOARD_TAB_ID + "-tab-" + tab.value}
          hidden={tab.value !== activeTab}
        >
          {tab.value === activeTab ? (
            <>
              {detailTitle ? (
                <div className="workboard-detail-header">
                  <IconButton label={"返回" + activeTabLabel} onClick={returnFromDetail}>
                    <ArrowLeft size={16} />
                  </IconButton>
                  <h3 ref={detailHeadingRef} tabIndex={-1} title={detailTitle}>{detailTitle}</h3>
                </div>
              ) : fileWorkspace ? (
                <div className="workboard-file-mode" role="group" aria-label="文件视图">
                  <button
                    type="button"
                    data-project-files-trigger
                    onClick={onOpenProjectFiles}
                  >
                    <FolderTree size={15} aria-hidden="true" />项目文件<ArrowUpRight size={13} aria-hidden="true" />
                  </button>
                  <button
                    type="button"
                    data-workboard-review-trigger
                    onClick={() => onOpenChanges(latestChanges ? "turn" : "branch")}
                  >
                    <FileDiff size={15} aria-hidden="true" />变更审查<ArrowUpRight size={13} aria-hidden="true" />
                  </button>
                </div>
              ) : null}
              {content ? (
                <div ref={contentRef} className={cx("inspector-scroll", !fileWorkspace && !detailTitle && "workboard-scroll")}>
                  {content}
                </div>
              ) : null}
            </>
          ) : null}
        </div>
      ))}
    </aside>
  );
}

function HandoffDetails({
  handoff,
  workspace,
  library,
  onOpenSession,
  onOpenArtifact,
  onDecide,
}: {
  handoff: Handoff;
  workspace: WorkspaceData;
  library: LibraryData;
  onOpenSession: (sessionId: string) => void;
  onOpenArtifact: (artifactId: string) => void;
  onDecide: (handoffId: string, approve: boolean) => Promise<boolean>;
}) {
  const [pending, setPending] = useState(false);
  const sourceName = graphSourceName(
    handoff,
    workspace.agents,
    library.agents,
  );
  const targetName = graphTargetName(
    handoff,
    workspace.agents,
    library.agents,
  );
  const sessions = [...workspace.sessions, ...workspace.deleted_sessions];
  const sourceSession = sessions.find(
    (session) => session.id === handoff.source_session_id,
  );
  const targetSession = handoff.target_session_id
    ? sessions.find(
        (session) => session.id === handoff.target_session_id,
      )
    : undefined;
  const collaboration = workspace.collaborations.find(
    (item) => item.id === handoff.collaboration_id,
  );
  const artifacts = [...new Set([handoff.result_artifact_id, handoff.artifact_id])].flatMap((id) => {
    const artifact = workspace.artifacts.find((item) => item.id === id);
    return artifact ? [artifact] : [];
  });

  const decide = async (approve: boolean) => {
    setPending(true);
    await onDecide(handoff.id, approve);
    setPending(false);
  };

  return (
    <div className="handoff-details">

      <div className="handoff-detail-heading">
        <span className={`handoff-marker handoff-marker--${handoff.status}`} />
        <div>
          <span className={`status-pill status-pill--${handoff.status}`}>
            {HANDOFF_STATUS_LABELS[handoff.status]}
          </span>
          <h3>{handoff.stage || "工作交接"}</h3>
          <p>{collaboration?.title ?? "项目协作"}</p>
        </div>
      </div>

      <div className="handoff-route">
        <AgentRouteItem
          name={sourceName}
          session={sourceSession}
          label="来源"
          onOpenSession={onOpenSession}
        />
        <span className="route-arrow" aria-hidden="true">
          <ChevronRight size={17} />
        </span>
        <AgentRouteItem
          name={targetName}
          session={targetSession}
          label="目标"
          onOpenSession={onOpenSession}
        />
      </div>

      <section className="detail-section">
        <div className="inspector-section-heading">
          <span>交接原因</span>
        </div>
        <p className="handoff-reason">
          {handoff.reason || "没有提供额外说明。"}
        </p>
        {handoff.error ? (
          <InlineNotice tone="danger">{handoff.error}</InlineNotice>
        ) : null}
      </section>

      <dl className="detail-list">
        <div>
          <dt>来源会话</dt>
          <dd>{sourceSession?.title ?? shortId(handoff.source_session_id)}</dd>
        </div>
        <div>
          <dt>目标会话</dt>
          <dd>
            {targetSession?.title ??
              (handoff.target_session_id
                ? shortId(handoff.target_session_id)
                : "尚未绑定")}
          </dd>
        </div>
        <div>
          <dt>记录时间</dt>
          <dd>{formatDateTime(handoff.created_at)}</dd>
        </div>
      </dl>

      <ProjectFileReferences projectId={workspace.project?.id} paths={handoff.input_file_paths} label="参考文件" />
      {artifacts.map((artifact) => (
        <button
          key={artifact.id}
          type="button"
          className="handoff-artifact"
          onClick={() => onOpenArtifact(artifact.id)}
        >
          <FileText size={16} />
          <span>
            <strong>{artifact.name}</strong>
            <small>{artifact.id === handoff.result_artifact_id ? "交付产物" : "参考产物"} · {formatBytes(artifact.size)}</small>
          </span>
          <ChevronRight size={15} />
        </button>
      ))}

      {handoff.status === "needs_confirmation" ? (
        <section className="confirmation-panel">
          <strong>是否将 {targetName} 加入项目？</strong>
          <p>
            确认后会加入库内已有能力并长期保留为项目成员，原交接在目标会话中继续。
          </p>
          <div className="form-actions">
            <button
              type="button"
              className="secondary-button"
              disabled={pending}
              onClick={() => decide(false)}
            >
              拒绝
            </button>
            <button
              type="button"
              className="primary-button"
              disabled={pending}
              onClick={() => decide(true)}
            >
              {pending ? <Spinner size={14} /> : <Check size={15} />}
              确认加入
            </button>
          </div>
        </section>
      ) : null}
    </div>
  );
}

function AgentRouteItem({
  name,
  session,
  label,
  onOpenSession,
}: {
  name: string;
  session: Session | undefined;
  label: string;
  onOpenSession: (sessionId: string) => void;
}) {
  return (
    <div className="route-agent">
      <span className="route-label">{label}</span>
      <strong>{name}</strong>
      {session?.deleted_at ? (
        <small className="deleted-session-label">{session.title} · 已删除</small>
      ) : session ? (
        <button type="button" onClick={() => onOpenSession(session.id)}>
          {session.title || "打开会话"}
        </button>
      ) : (
        <small>会话尚未建立</small>
      )}
    </div>
  );
}

function shortId(id: string): string {
  return id.length > 12 ? `${id.slice(0, 8)}…` : id;
}

export function PendingIndicator({ count }: { count: number }) {
  if (count <= 0) {
    return null;
  }
  return (
    <span className="pending-indicator" aria-label={`${count} 项待确认`}>
      {count}
    </span>
  );
}

export function CollaborationSummary({
  status,
}: {
  status: keyof typeof COLLABORATION_STATUS_LABELS;
}) {
  return (
    <span className={`status-pill collaboration-status--${status}`}>
      {COLLABORATION_STATUS_LABELS[status]}
    </span>
  );
}

export function PluginMark({ plugin }: { plugin: Plugin }) {
  return (
    <span className="plugin-mark">
      {plugin.kind === "mcp" ? <PlugZap size={16} /> : <Settings2 size={16} />}
    </span>
  );
}

export function LibraryAgentCompact({ agent }: { agent: LibraryAgent }) {
  return (
    <span className="library-agent-compact">
      <Cpu size={14} />
      {agent.name}
    </span>
  );
}
