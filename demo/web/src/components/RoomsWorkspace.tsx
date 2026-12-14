import {
  ArrowDown,
  ArrowLeft,
  ArrowUp,
  Bot,
  CheckCircle2,
  ChevronRight,
  CornerDownLeft,
  FileText,
  History,
  MessageSquare,
  Pause,
  Play,
  RefreshCw,
  UserRound,
  Users,
} from "lucide-react";
import {
  memo,
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
} from "react";
import type { AgentProcess, Project } from "../types";
import {
  getRoom,
  pauseRoom,
  resumeRoom,
  roomEventsPath,
  roomStatusLabel,
  sendRoomDirect,
  type RoomDetail,
  type RoomOrigin,
  type RoomReplyDraft,
  type RoomSidebarItem,
} from "../studioApi";
import {
  cx,
  errorMessage,
  formatDateTime,
  formatTime,
  isAbortError,
} from "../utils";
import { AgentProcessView } from "./AgentProcessView";
import { MarkdownMessage } from "./MarkdownMessage";
import {
  EmptyState,
  InlineNotice,
  Spinner,
  StatusDot,
  Tabs,
} from "./ui";
import "./studio.css";

interface RoomsWorkspaceProps {
  roomProjectId: string;
  roomId: string;
  projects: Project[];
  fallbackTitle: string;
  sourceSessionId: string | null;
  sourceSessionTitle: string;
  hidden?: boolean;
  onBackToSource: () => void;
  onOpenHistory: () => void;
  onOpenSession: (sessionId: string) => void;
}

interface FeedbackState {
  tone: "neutral" | "success" | "danger";
  text: string;
}

interface RoomViewState {
  detail: RoomDetail;
  draft: RoomReplyDraft | null;
}

type MobilePane = "discussion" | "organizer";
type RoomAction = "direct" | "pause" | "resume" | null;
type OrganizerTab = "messages" | "materials";

const DEFAULT_ORGANIZER_WIDTH = 376;
const MIN_ORGANIZER_WIDTH = 300;
const MAX_ORGANIZER_WIDTH = 760;
const ORGANIZER_WIDTH_STORAGE_KEY = "nexora.room-organizer-width";

function clampOrganizerWidth(width: number): number {
  const viewportLimit =
    typeof window === "undefined"
      ? MAX_ORGANIZER_WIDTH
      : Math.max(
          MIN_ORGANIZER_WIDTH,
          Math.min(MAX_ORGANIZER_WIDTH, window.innerWidth - 460),
        );
  return Math.min(Math.max(width, MIN_ORGANIZER_WIDTH), viewportLimit);
}

function originLabel(origin: RoomOrigin): string {
  if (origin.kind === "session") {
    return "来源会话";
  }
  if (origin.kind === "writing_review") {
    return "写作评审";
  }
  if (origin.kind === "writing_chapter_review") {
    return "章末审读";
  }
  if (origin.kind === "writing_rehearsal") {
    return "角色推演";
  }
  return "项目房间";
}

function sceneOriginLabel(origin: RoomOrigin): string | null {
  const title =
    typeof origin.scene_title === "string"
      ? origin.scene_title
      : typeof origin.title === "string"
        ? origin.title
        : typeof origin.scene_id === "string"
          ? origin.scene_id
          : null;
  if (!title) {
    return null;
  }
  const chapter =
    typeof origin.chapter === "number" || typeof origin.chapter === "string"
      ? origin.chapter
      : null;
  return chapter ? `${chapter} · ${title}` : title;
}

function isWritingOrigin(origin: RoomOrigin): boolean {
  return (
    origin.kind === "writing_review" ||
    origin.kind === "writing_chapter_review" ||
    origin.kind === "writing_rehearsal"
  );
}

const RoomReplyContent = memo(function RoomReplyContent({
  content,
  process,
  streaming,
}: {
  content: string;
  process?: AgentProcess;
  streaming: boolean;
}) {
  return (
    <>
      <AgentProcessView process={process} fallbackWaiting={streaming} />
      {content ? <MarkdownMessage content={content} /> : null}
    </>
  );
});

export function RoomsWorkspace({
  roomProjectId,
  roomId,
  projects,
  fallbackTitle,
  sourceSessionId,
  sourceSessionTitle,
  hidden,
  onBackToSource,
  onOpenHistory,
  onOpenSession,
}: RoomsWorkspaceProps) {
  const [roomView, setRoomView] = useState<RoomViewState | null>(null);
  const room = roomView?.detail ?? null;
  const draft = roomView?.draft ?? null;
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [syncError, setSyncError] = useState<string | null>(null);
  const [streamConnected, setStreamConnected] = useState(false);
  const [busy, setBusy] = useState<RoomAction>(null);
  const [feedback, setFeedback] = useState<FeedbackState | null>(null);
  const [directInput, setDirectInput] = useState("");
  const [mobilePane, setMobilePane] = useState<MobilePane>("discussion");
  const [organizerTab, setOrganizerTab] =
    useState<OrganizerTab>("messages");
  const [showScrollToBottom, setShowScrollToBottom] = useState(false);
  const [organizerWidth, setOrganizerWidth] = useState(() => {
    const storedWidth = Number(
      window.localStorage.getItem(ORGANIZER_WIDTH_STORAGE_KEY),
    );
    return Number.isFinite(storedWidth) && storedWidth > 0
      ? clampOrganizerWidth(storedWidth)
      : clampOrganizerWidth(DEFAULT_ORGANIZER_WIDTH);
  });
  const composerInputId = useId();
  const composerHintId = useId();
  const composerInputRef = useRef<HTMLTextAreaElement>(null);
  const messageViewportRef = useRef<HTMLDivElement>(null);
  const messageEndRef = useRef<HTMLDivElement>(null);
  const organizerViewportRef = useRef<HTMLDivElement>(null);
  const nearBottomRef = useRef(true);
  const organizerNearBottomRef = useRef(true);
  const receivedDraftRef = useRef<RoomReplyDraft | null>(null);
  const detailRequestRef = useRef<AbortController | null>(null);
  const organizerWidthRef = useRef(organizerWidth);
  const organizerResizeRef = useRef<{
    startX: number;
    startWidth: number;
  } | null>(null);

  const report = useCallback(
    (text: string, tone: FeedbackState["tone"] = "neutral") => {
      setFeedback({ tone, text });
    },
    [],
  );

  useEffect(
    () => () => {
      document.body.classList.remove("is-resizing-inspector");
    },
    [],
  );

  const saveOrganizerWidth = (width: number) => {
    window.localStorage.setItem(ORGANIZER_WIDTH_STORAGE_KEY, String(width));
  };

  const startOrganizerResize = (
    event: ReactPointerEvent<HTMLDivElement>,
  ) => {
    if (event.button !== 0) {
      return;
    }
    event.preventDefault();
    event.currentTarget.setPointerCapture(event.pointerId);
    organizerResizeRef.current = {
      startX: event.clientX,
      startWidth: organizerWidth,
    };
    document.body.classList.add("is-resizing-inspector");
  };

  const resizeOrganizer = (event: ReactPointerEvent<HTMLDivElement>) => {
    const resizeState = organizerResizeRef.current;
    if (!resizeState) {
      return;
    }
    const nextWidth = clampOrganizerWidth(
      resizeState.startWidth + resizeState.startX - event.clientX,
    );
    organizerWidthRef.current = nextWidth;
    setOrganizerWidth(nextWidth);
  };

  const finishOrganizerResize = () => {
    if (!organizerResizeRef.current) {
      return;
    }
    organizerResizeRef.current = null;
    document.body.classList.remove("is-resizing-inspector");
    saveOrganizerWidth(organizerWidthRef.current);
  };

  const nudgeOrganizerWidth = (delta: number) => {
    const nextWidth = clampOrganizerWidth(organizerWidth + delta);
    organizerWidthRef.current = nextWidth;
    setOrganizerWidth(nextWidth);
    saveOrganizerWidth(nextWidth);
  };

  const applyRoom = useCallback((detail: RoomDetail) => {
    const received = receivedDraftRef.current;
    setRoomView((current) => {
      if (current?.detail.id === detail.id && current.detail.updated_at > detail.updated_at) {
        return current;
      }
      const previous = current?.draft;
      const draft = received?.job_id === detail.active_job_id ? received
        : previous?.job_id === detail.active_job_id ? previous : null;
      return { detail, draft };
    });
  }, []);

  const loadRoom = useCallback(async (background = false) => {
    detailRequestRef.current?.abort();
    const controller = new AbortController();
    detailRequestRef.current = controller;
    if (!background) {
      setLoading(true);
      setError(null);
    }
    try {
      const next = await getRoom(roomProjectId, roomId, controller.signal);
      if (!controller.signal.aborted) {
        applyRoom(next);
        setSyncError(null);
      }
    } catch (requestError: unknown) {
      if (!controller.signal.aborted && !isAbortError(requestError)) {
        const showError = background ? setSyncError : setError;
        showError(errorMessage(requestError));
      }
    } finally {
      if (!controller.signal.aborted) {
        detailRequestRef.current = null;
        setLoading(false);
      }
    }
  }, [applyRoom, roomId, roomProjectId]);

  useEffect(() => {
    void loadRoom();
    return () => detailRequestRef.current?.abort();
  }, [loadRoom]);

  const roomRunning = room?.status === "running";
  const canStream = room !== null && room.status !== "completed";

  useEffect(() => {
    if (!canStream || typeof EventSource === "undefined") {
      return;
    }
    const stream = new EventSource(roomEventsPath(roomProjectId, roomId));
    const refresh = () => void loadRoom(true);
    let lastJobId: string | undefined;
    stream.onopen = () => {
      setStreamConnected(true);
      refresh();
    };
    stream.onerror = () => setStreamConnected(false);
    stream.onmessage = (event) => {
      let next: RoomReplyDraft | null;
      try {
        next = JSON.parse(event.data) as RoomReplyDraft | null;
      } catch {
        return;
      }
      receivedDraftRef.current = next;
      if (next) {
        setRoomView((current) => current?.detail.active_job_id === next.job_id
          ? { ...current, draft: next } : current);
      }
      if (next?.job_id !== lastJobId) {
        lastJobId = next?.job_id;
        refresh();
      }
    };
    stream.addEventListener("refresh", refresh);
    return () => stream.close();
  }, [canStream, loadRoom, roomId, roomProjectId]);

  useEffect(() => {
    if (!roomRunning || (streamConnected && !syncError)) {
      return;
    }
    const timer = window.setInterval(() => {
      if (!detailRequestRef.current) {
        void loadRoom(true);
      }
    }, 2500);
    return () => window.clearInterval(timer);
  }, [loadRoom, roomRunning, streamConnected, syncError]);

  useEffect(() => {
    const textarea = composerInputRef.current;
    if (!textarea) {
      return;
    }
    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(textarea.scrollHeight, 168)}px`;
  }, [directInput]);

  const updateMessageScroll = () => {
    const viewport = messageViewportRef.current;
    if (!viewport) {
      return;
    }
    const distanceToBottom =
      viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight;
    nearBottomRef.current = distanceToBottom < 140;
    setShowScrollToBottom(distanceToBottom > 140);
  };

  useEffect(() => {
    nearBottomRef.current = true;
    organizerNearBottomRef.current = true;
    setShowScrollToBottom(false);
  }, [roomId, roomProjectId]);

  const activeJobId = roomRunning ? room.active_job_id : null;
  const publicDraft = room?.active_speaker ? draft : null;
  const organizerDraft = room?.active_speaker ? null : draft;

  useEffect(() => {
    const viewport = messageViewportRef.current;
    if (!viewport?.clientHeight || !nearBottomRef.current) {
      return;
    }
    viewport.scrollTop = viewport.scrollHeight;
    setShowScrollToBottom(false);
  }, [activeJobId, mobilePane, publicDraft, room?.messages.length, room?.status, room?.summary]);

  useEffect(() => {
    const viewport = organizerViewportRef.current;
    if (viewport?.clientHeight && organizerTab === "messages" && organizerNearBottomRef.current) {
      viewport.scrollTop = viewport.scrollHeight;
    }
  }, [activeJobId, mobilePane, organizerDraft, organizerTab, room?.sidebar.length]);

  const sendDirective = async (content = directInput) => {
    if (!room || busy !== null) {
      return;
    }
    const trimmed = content.trim();
    if (!trimmed) {
      report("请输入需要告诉组织者的内容。", "danger");
      return;
    }
    setBusy("direct");
    report("正在发送侧栏消息。");
    try {
      const next = await sendRoomDirect(roomProjectId, room.id, trimmed);
      applyRoom(next);
      setDirectInput("");
      report("组织者已收到侧栏消息。", "success");
    } catch (requestError: unknown) {
      report(errorMessage(requestError), "danger");
    } finally {
      setBusy(null);
    }
  };

  const changeRoomStatus = async (action: "pause" | "resume") => {
    if (!room) {
      return;
    }
    setBusy(action);
    report(action === "pause" ? "正在暂停房间。" : "正在恢复房间。");
    try {
      const next =
        action === "pause"
          ? await pauseRoom(roomProjectId, room.id)
          : await resumeRoom(roomProjectId, room.id);
      applyRoom(next);
      report(
        action === "pause" ? "房间已暂停。" : "房间已恢复运行。",
        "success",
      );
    } catch (requestError: unknown) {
      report(errorMessage(requestError), "danger");
    } finally {
      setBusy(null);
    }
  };

  const actualProjectId = room?.project_id ?? roomProjectId;
  const actualProjectName =
    projects.find((project) => project.id === actualProjectId)?.name ??
    actualProjectId;
  const actualRoomTitle = room?.title ?? fallbackTitle;
  const sourceScene = room ? sceneOriginLabel(room.origin) : null;
  const originSessionId =
    room && typeof room.origin.session_id === "string"
      ? room.origin.session_id
      : null;
  const liveReply = activeJobId ? {
    id: activeJobId,
    job_id: activeJobId,
    content: draft?.content ?? "",
    created_at: draft?.created_at ?? "",
    process: draft?.process,
  } : null;
  const publicMessages = liveReply && room?.active_speaker
    ? [...room.messages, { ...liveReply, speaker_name: room.active_speaker }]
    : room?.messages ?? [];
  const sidebarMessages: RoomSidebarItem[] = liveReply && room && !room.active_speaker
    ? [...room.sidebar, { ...liveReply, role: "assistant" }]
    : room?.sidebar ?? [];

  return (
    <main
      className="room-session-shell"
      hidden={hidden}
      data-mobile-pane={mobilePane}
      aria-label={`${actualProjectName} · ${actualRoomTitle}`}
    >
      <header className="chat-header room-session-header">
        <button
          type="button"
          className="inspector-toggle workspace-return-button"
          onClick={onBackToSource}
          title={sourceSessionTitle ? `返回 ${sourceSessionTitle}` : "返回聊天"}
        >
          <ArrowLeft size={14} aria-hidden="true" />
          <span>返回聊天</span>
        </button>
        <div className="agent-identity">
          <span className="agent-cube agent-cube--large">
            <Users size={19} />
          </span>
          <span>
            <strong>推演室</strong>
            <small>
              <StatusDot
                tone={
                  room?.status === "running"
                    ? "active"
                    : room?.status === "paused"
                      ? "waiting"
                      : "idle"
                }
              />
              {room ? roomStatusLabel(room.status) : "读取中"}
              {room ? (
                <span className="room-session-participant-count">· {room.participants.length} 位参与者</span>
              ) : null}
            </small>
          </span>
        </div>

        <nav
          className="breadcrumbs room-session-breadcrumbs"
          aria-label="当前位置"
        >
          <span className="room-breadcrumb-project">{actualProjectName}</span>
          <ChevronRight size={12} aria-hidden="true" />
          <span>{actualRoomTitle}</span>
        </nav>

        <div className="header-actions">
          {roomRunning ? (
            <span className="room-session-sync">
              <StatusDot tone="active" />
              {streamConnected ? "实时同步" : "同步中"}
            </span>
          ) : null}
          <button
            type="button"
            className="inspector-toggle"
            aria-label="历史推演"
            title="历史推演"
            data-room-history-trigger
            onClick={onOpenHistory}
          >
            <History size={14} aria-hidden="true" />
            <span>历史推演</span>
          </button>
          <button
            type="button"
            className="inspector-toggle"
            onClick={() => void loadRoom()}
            disabled={loading}
          >
            <RefreshCw size={14} />
            <span>刷新</span>
          </button>
          {room?.status === "running" ? (
            <button
              type="button"
              className="inspector-toggle"
              onClick={() => void changeRoomStatus("pause")}
              disabled={busy !== null}
            >
              <Pause size={14} />
              <span>暂停</span>
            </button>
          ) : room?.status === "paused" ? (
            <button
              type="button"
              className="inspector-toggle is-open"
              onClick={() => void changeRoomStatus("resume")}
              disabled={busy !== null}
            >
              <Play size={14} />
              <span>恢复</span>
            </button>
          ) : null}
        </div>
      </header>

      <nav className="room-session-mobile-nav" aria-label="推演房间视图">
        <button
          type="button"
          className={cx(mobilePane === "discussion" && "is-active")}
          onClick={() => setMobilePane("discussion")}
        >
          <MessageSquare size={16} />
          公开讨论
        </button>
        <button
          type="button"
          className={cx(mobilePane === "organizer" && "is-active")}
          onClick={() => setMobilePane("organizer")}
        >
          <Bot size={16} />
          组织者
        </button>
      </nav>

      {feedback ? (
        <div className="room-session-feedback">
          <InlineNotice tone={feedback.tone}>{feedback.text}</InlineNotice>
        </div>
      ) : null}
      {syncError ? (
        <div className="room-session-feedback">
          <InlineNotice tone="danger">{syncError}</InlineNotice>
        </div>
      ) : null}

      <div
        className="room-session-layout"
        style={
          {
            "--room-organizer-width": `${organizerWidth}px`,
          } as CSSProperties
        }
      >
        <section
          className={cx(
            "room-session-pane",
            "room-session-pane--discussion",
            mobilePane === "discussion" && "is-mobile-active",
          )}
        >
          {loading && !room ? (
            <div className="studio-loading">
              <Spinner size={20} label="加载房间详情" />
              <strong>正在读取房间</strong>
              <p>公开讨论和组织者侧栏会一起载入。</p>
            </div>
          ) : error && !room ? (
            <div className="room-error-state">
              <EmptyState
                icon={<MessageSquare size={22} />}
                title="房间暂时无法打开"
                description={error}
                action={
                  <button
                    type="button"
                    className="primary-button"
                    onClick={() => void loadRoom()}
                  >
                    <RefreshCw size={15} />
                    重新加载
                  </button>
                }
              />
            </div>
          ) : room ? (
            <>
              <div className="message-shell room-chat-shell">
                <div
                  ref={messageViewportRef}
                  className="message-viewport room-chat-viewport"
                  onScroll={updateMessageScroll}
                >
                  <div className="message-list room-chat-list">
                    <section className="room-brief">
                      <div className="room-brief__meta">
                        <span
                          className={cx(
                            "studio-status",
                            `studio-status--${room.status}`,
                          )}
                        >
                          {roomStatusLabel(room.status)}
                        </span>
                        <span>{originLabel(room.origin)}</span>
                        {sourceScene ? <span>{sourceScene}</span> : null}
                        {room.active_speaker ? (
                          <span className="room-speaking">
                            <StatusDot tone="active" />
                            {room.active_speaker} 正在发言
                          </span>
                        ) : null}
                        <time dateTime={room.created_at}>
                          {formatDateTime(room.created_at)}
                        </time>
                      </div>

                      <div className="room-brief__intro">
                        <span className="room-brief__mark" aria-hidden="true">
                          <Users size={22} />
                        </span>
                        <div>
                          <h2>{actualRoomTitle}</h2>
                          <p>{room.goal}</p>
                        </div>
                      </div>

                      {room.participants.length > 0 ? (
                        <div
                          className="room-brief__participants"
                          aria-label="推演参与者"
                        >
                          {room.participants.map((participant) => (
                            <span key={participant.id}>
                              <UserRound size={12} />
                              {participant.name}
                            </span>
                          ))}
                        </div>
                      ) : null}

                      {originSessionId || isWritingOrigin(room.origin) ? (
                        <div className="room-brief__links">
                          {originSessionId ? (
                            originSessionId === sourceSessionId ? (
                              <span>{sourceSessionTitle || "当前来源会话"}</span>
                            ) : (
                              <button
                                type="button"
                                className="text-button"
                                onClick={() => onOpenSession(originSessionId)}
                              >
                                打开房间来源会话
                              </button>
                            )
                          ) : null}
                          {isWritingOrigin(room.origin) ? (
                            <a
                              className="text-button"
                              href={`/api/projects/${encodeURIComponent(actualProjectId)}/writing/archive`}
                            >
                              历史写作归档
                            </a>
                          ) : null}
                        </div>
                      ) : null}
                    </section>

                    {publicMessages.length ? (
                      publicMessages.map((message) => (
                        <article
                          className="message message--assistant room-chat-message"
                          key={message.job_id ?? message.id}
                          data-streaming={message.id === liveReply?.id || undefined}
                        >
                          <div className="message-meta">
                            <span className="agent-cube agent-cube--small">
                              <Bot size={14} />
                            </span>
                            <strong>{message.speaker_name}</strong>
                            {message.created_at ? (
                              <time dateTime={message.created_at}>{formatTime(message.created_at)}</time>
                            ) : null}
                          </div>
                          <div className="message-content">
                            <RoomReplyContent
                              content={message.content}
                              process={message.process}
                              streaming={message.id === liveReply?.id}
                            />
                          </div>
                        </article>
                      ))
                    ) : (
                      <div className="conversation-start room-conversation-start">
                        <h2>等待第一条公开回复</h2>
                        <p>
                          {roomRunning
                            ? "组织者正在读取材料和侧栏消息，确认后会邀请参与者发言。"
                            : "参与者发言会显示在这里。"}
                        </p>
                      </div>
                    )}

                    {room.summary ? (
                      <article className="message message--assistant room-conclusion">
                        <div className="message-meta">
                          <span className="agent-cube agent-cube--small room-conclusion__cube">
                            <CheckCircle2 size={14} />
                          </span>
                          <strong>房间结论</strong>
                        </div>
                        <div className="message-content">
                          <MarkdownMessage content={room.summary} />
                        </div>
                      </article>
                    ) : null}

                    {room.error ? (
                      <div className="room-chat-notice">
                        <InlineNotice tone="danger">{room.error}</InlineNotice>
                      </div>
                    ) : null}
                    <div ref={messageEndRef} />
                  </div>
                </div>

                {showScrollToBottom ? (
                  <button
                    type="button"
                    className="scroll-to-bottom"
                    onClick={() => {
                      nearBottomRef.current = true;
                      setShowScrollToBottom(false);
                      messageEndRef.current?.scrollIntoView({
                        block: "end",
                        behavior: "smooth",
                      });
                    }}
                  >
                    <ArrowDown size={15} />
                    回到底部
                  </button>
                ) : null}
              </div>

              <div className="composer-stack room-composer-stack">
                <div
                  className={cx(
                    "composer-card",
                    "room-composer-card",
                    room.status === "completed" && "is-completed",
                  )}
                >
                  <div className="composer-topline">
                    <span className="composer-target">
                      <span className="agent-cube agent-cube--small">
                        <Bot size={13} />
                      </span>
                      发给 组织者
                    </span>
                    <span className="composer-model">
                      {room.status === "completed"
                        ? "推演已结束"
                        : "仅组织者可见"}
                    </span>
                  </div>
                  <label className="sr-only" htmlFor={composerInputId}>
                    给组织者的消息
                  </label>
                  <textarea
                    ref={composerInputRef}
                    id={composerInputId}
                    className="composer-input room-composer-input"
                    value={directInput}
                    rows={1}
                    disabled={room.status === "completed"}
                    aria-describedby={composerHintId}
                    placeholder={
                      room.status === "completed"
                        ? "这一轮推演已经结束"
                        : "补充关注点、点名建议或要求收尾…"
                    }
                    onChange={(event) => setDirectInput(event.target.value)}
                    onKeyDown={(event) => {
                      if (
                        event.key === "Enter" &&
                        !event.shiftKey &&
                        !event.nativeEvent.isComposing &&
                        directInput.trim()
                      ) {
                        event.preventDefault();
                        void sendDirective();
                      }
                    }}
                  />
                  <div className="composer-controls">
                    <div className="composer-tools room-quick-actions">
                      {room.participants.slice(0, 3).map((participant) => (
                        <button
                          key={participant.id}
                          type="button"
                          className="room-quick-pill"
                          disabled={room.status === "completed"}
                          onClick={() =>
                            setDirectInput(
                              `请优先邀请 ${participant.name} 回应，并说明需要补充的材料或判断。`,
                            )
                          }
                        >
                          <UserRound size={12} />
                          {participant.name}
                        </button>
                      ))}
                      <button
                        type="button"
                        className="room-quick-pill"
                        disabled={room.status === "completed"}
                        onClick={() =>
                          setDirectInput(
                            "如果当前证据已足够，请收尾并给出结论、剩余分歧与下一步材料。",
                          )
                        }
                      >
                        <FileText size={12} />
                        请求收尾
                      </button>
                    </div>
                    <div className="composer-submit">
                      {busy === "direct" ? (
                        <span className="busy-label">
                          <span className="busy-pulse" />
                          发送中
                        </span>
                      ) : null}
                      <button
                        type="button"
                        className="send-button"
                        aria-label="发送给组织者"
                        disabled={
                          busy !== null ||
                          room.status === "completed" ||
                          !directInput.trim()
                        }
                        onClick={() => void sendDirective()}
                      >
                        {busy === "direct" ? (
                          <Spinner size={15} />
                        ) : (
                          <ArrowUp size={18} />
                        )}
                      </button>
                    </div>
                  </div>
                  <p id={composerHintId} className="composer-hint">
                    <CornerDownLeft size={12} />
                    Enter 发送，Shift + Enter 换行 · 仅组织者可见
                  </p>
                </div>
              </div>
            </>
          ) : null}
        </section>

        <aside
          className={cx(
            "room-session-pane",
            "room-session-pane--organizer",
            "room-organizer",
            mobilePane === "organizer" && "is-mobile-active",
          )}
        >
          <div
            className="inspector-resize-handle"
            role="separator"
            aria-orientation="vertical"
            aria-label="调整组织者侧栏宽度"
            tabIndex={0}
            onPointerDown={startOrganizerResize}
            onPointerMove={resizeOrganizer}
            onPointerUp={finishOrganizerResize}
            onPointerCancel={finishOrganizerResize}
            onDoubleClick={() => {
              const defaultWidth = clampOrganizerWidth(
                DEFAULT_ORGANIZER_WIDTH,
              );
              organizerWidthRef.current = defaultWidth;
              setOrganizerWidth(defaultWidth);
              saveOrganizerWidth(defaultWidth);
            }}
            onKeyDown={(event) => {
              if (event.key === "ArrowLeft") {
                event.preventDefault();
                nudgeOrganizerWidth(16);
              } else if (event.key === "ArrowRight") {
                event.preventDefault();
                nudgeOrganizerWidth(-16);
              }
            }}
          />
          {room ? (
            <>
              <div className="inspector-header">
                <div>
                  <span className="inspector-title">
                    <Bot size={17} />
                    组织者侧栏
                  </span>
                  <small>{actualProjectName} · 仅组织者可见</small>
                </div>
                <span className="inspector-header-actions">
                  <span
                    className={cx(
                      "studio-status",
                      `studio-status--${room.status}`,
                    )}
                  >
                    {roomStatusLabel(room.status)}
                  </span>
                </span>
              </div>

              <Tabs<OrganizerTab>
                className="inspector-tabs room-organizer-tabs"
                value={organizerTab}
                onChange={setOrganizerTab}
                items={[
                  {
                    value: "messages",
                    label: "侧栏消息",
                    count: room.sidebar.length,
                  },
                  {
                    value: "materials",
                    label: "材料",
                    count: room.materials.length,
                  },
                ]}
              />

              <div
                ref={organizerViewportRef}
                className="inspector-scroll room-organizer__scroll"
                onScroll={(event) => {
                  if (organizerTab === "messages") {
                    const { scrollHeight, scrollTop, clientHeight } = event.currentTarget;
                    organizerNearBottomRef.current = scrollHeight - scrollTop - clientHeight < 140;
                  }
                }}
              >
                {organizerTab === "messages" ? (
                  <>
                    <InlineNotice>
                      室内讨论，不修改工作区。侧栏内容不会出现在公开讨论中。
                    </InlineNotice>

                    <section className="room-organizer__section">
                      <div className="room-organizer__section-heading">
                        <h3>调度记录</h3>
                        <span>{room.sidebar.length}</span>
                      </div>
                      {sidebarMessages.length ? (
                        <div className="organizer-log">
                          {sidebarMessages.map((item) => (
                            <article
                              key={item.job_id ?? item.id}
                              data-streaming={item.id === liveReply?.id || undefined}
                              className={cx(
                                "organizer-log__item",
                                `organizer-log__item--${item.role}`,
                              )}
                            >
                              <header>
                                <span>
                                  {item.role === "user" ? "作者" : "组织者"}
                                </span>
                                {item.created_at ? (
                                  <time dateTime={item.created_at}>{formatTime(item.created_at)}</time>
                                ) : null}
                              </header>
                              <RoomReplyContent
                                content={item.content}
                                process={item.process}
                                streaming={item.id === liveReply?.id}
                              />
                            </article>
                          ))}
                        </div>
                      ) : (
                        <p className="studio-help">
                          组织者还没有在侧栏留下调度说明。
                        </p>
                      )}
                    </section>

                    {room.status !== "completed" ? (
                      <section className="room-organizer__section">
                        {room.status === "running" ? (
                          <button
                            type="button"
                            className="secondary-button"
                            onClick={() => void changeRoomStatus("pause")}
                            disabled={busy !== null}
                          >
                            <Pause size={14} />
                            暂停房间
                          </button>
                        ) : (
                          <button
                            type="button"
                            className="secondary-button"
                            onClick={() => void changeRoomStatus("resume")}
                            disabled={busy !== null}
                          >
                            <Play size={14} />
                            恢复房间
                          </button>
                        )}
                      </section>
                    ) : null}
                  </>
                ) : (
                  <section className="room-organizer__section">
                    <div className="room-organizer__section-heading">
                      <h3>材料快照</h3>
                      <span>{room.materials.length}</span>
                    </div>
                    {room.materials.length ? (
                      <div className="room-material-list">
                        {room.materials.map((material, index) => (
                          <details
                            className="room-material"
                            key={material.id ?? `${material.title}-${index}`}
                          >
                            <summary>
                              <span>{material.title}</span>
                              {material.source ? (
                                <small>{material.source}</small>
                              ) : null}
                            </summary>
                            <div className="room-material__content">
                              <MarkdownMessage content={material.content} />
                            </div>
                          </details>
                        ))}
                      </div>
                    ) : (
                      <p className="studio-help">本次房间没有附加材料。</p>
                    )}
                  </section>
                )}
              </div>
            </>
          ) : (
            <div className="room-organizer__empty">
              <Bot size={20} />
              <strong>组织者侧栏</strong>
              <p>房间载入后可在这里查看调度记录和材料。</p>
            </div>
          )}
        </aside>
      </div>
    </main>
  );
}
