import {
  ArrowDown,
  ArrowRight,
  Cpu,
  ChevronRight,
  FileDiff,
  FileText,
  MessagesSquare,
  PanelRight,
  Pencil,
  Play,
  RotateCcw,
  Trash2,
  TriangleAlert,
} from "lucide-react";
import {
  type FormEvent,
  type ReactNode,
  useEffect,
  useRef,
  useState,
} from "react";
import type {
  Artifact,
  Collaboration,
  Handoff,
  Message,
  MessageDelivery,
  PendingImageAttachment,
  Project,
  ProjectAgent,
  Session,
  TurnFileChanges,
} from "../types";
import {
  COLLABORATION_STATUS_LABELS,
  HANDOFF_STATUS_LABELS,
} from "../types";
import {
  cx,
  formatTime,
  splitModelId,
} from "../utils";
import {
  Composer,
  type ComposerMode,
} from "./Composer";
import { AgentProcessView } from "./AgentProcessView";
import type { ComposerModelControls } from "./ComposerModelPicker";
import { ConversationStart } from "./ConversationStart";
import { MessageImageAttachments } from "./ChatImageAttachments";
import { FileChangesCard } from "./FileChangesCard";
import { MarkdownMessage } from "./MarkdownMessage";
import { SessionReferenceView } from "./SessionReferenceView";
import {
  IconButton,
  InlineNotice,
  Spinner,
  StatusDot,
} from "./ui";

const EXAMPLE_PROMPT = "请设计登录功能的会话状态、接口和审查要点。";


const COLLABORATION_STAGES: Record<string, string> = {
  coordination: "任务调度",
  kickoff: "需求梳理",
  architecture: "架构设计",
  delegated_task: "委派任务",
  implementation: "功能实现",
  review: "方案审查",
  revision: "反馈修订",
  summary: "报告处理",
};

interface ChatWorkspaceProps {
  project: Project;
  agents: ProjectAgent[];
  agent: ProjectAgent | null;
  session: Session | null;
  messages: Message[];
  messagesLoading: boolean;
  messagesError: string | null;
  collaboration: Collaboration | null;
  artifacts: Artifact[];
  deletedSessions: Session[];
  draft: string;
  pendingImages: PendingImageAttachment[];
  imageError: string | null;
  composerFocusRequest: number;
  mode: ComposerMode;
  modelControls: ComposerModelControls;
  selectedArtifactId: string | null;
  sending: boolean;
  stopping: boolean;
  collaborationActionPending: boolean;
  renamePending: boolean;
  workboardOpen: boolean;
  onToggleWorkboard: () => void;
  onSelectProject: () => void;
  onRetryMessages: () => void;
  onDraftChange: (value: string) => void;
  onAddImages: (files: File[]) => void;
  onRemoveImage: (localId: string) => void;
  onModeChange: (mode: ComposerMode) => void;
  onArtifactChange: (artifactId: string | null) => void;
  onSend: (delivery: MessageDelivery) => void;
  onStop: () => void;
  onResumeHandoff: (handoffId: string) => void;
  onStopCollaboration: () => void;
  onResumeCollaboration: () => void;
  onOpenAgentDetail: () => void;
  onOpenArtifact: (artifactId: string) => void;
  onOpenFileChanges: (sessionId: string, summary: TurnFileChanges, path?: string) => void;
  onOpenChangeReview: () => void;
  onOpenSession: (sessionId: string) => void;
  onOpenRoom: (room: {
    id: string;
    title: string;
    projectId?: string;
  }) => void;
  onRenameSession: (title: string) => Promise<boolean>;
  onDeleteSession: (session: Session) => void;
}

export function ChatWorkspace({
  project,
  agents,
  agent,
  session,
  messages,
  messagesLoading,
  messagesError,
  collaboration,
  artifacts,
  deletedSessions,
  draft,
  pendingImages,
  imageError,
  composerFocusRequest,
  mode,
  modelControls,
  selectedArtifactId,
  sending,
  stopping,
  collaborationActionPending,
  renamePending,
  workboardOpen,
  onToggleWorkboard,
  onSelectProject,
  onRetryMessages,
  onDraftChange,
  onAddImages,
  onRemoveImage,
  onModeChange,
  onArtifactChange,
  onSend,
  onStop,
  onResumeHandoff,
  onStopCollaboration,
  onResumeCollaboration,
  onOpenAgentDetail,
  onOpenArtifact,
  onOpenFileChanges,
  onOpenChangeReview,
  onOpenSession,
  onOpenRoom,
  onRenameSession,
  onDeleteSession,
}: ChatWorkspaceProps) {
  const pausedHandoffId = session?.paused_handoff_id;
  return (
    <main className={cx("chat-column", !session && "chat-column--start")}>
      <header className="chat-header">
        <div className="agent-identity">
          <button
            type="button"
            className="agent-cube agent-cube--large agent-cube--button"
            data-project-agent-config
            onClick={onOpenAgentDetail}
            disabled={!agent}
            aria-label={agent ? `配置项目成员 ${agent.name}` : "选择一个智能体"}
            title={agent ? `配置项目成员 ${agent.name}` : undefined}
          >
            <Cpu size={21} />
          </button>
          <span>
            <strong>{agent?.name ?? "选择一个智能体"}</strong>
            {session ? (
              <small>
                {session.running ? (
                  <><StatusDot tone="active" />执行中</>
                ) : pausedHandoffId ? (
                  "委派已暂停"
                ) : session.queued > 0 ? (
                  `${session.queued} 条待处理`
                ) : collaboration ? null : "空闲"}
              </small>
            ) : null}
          </span>
        </div>

        <nav className="breadcrumbs" aria-label="当前位置">
          <button type="button" onClick={onSelectProject}>
            {project.name}
          </button>
          {session ? (
            <>
              <ChevronRight size={13} aria-hidden="true" />
              <SessionTitle
                session={session}
                pending={renamePending}
                onRename={onRenameSession}
                onDelete={() => onDeleteSession(session)}
              />
            </>
          ) : null}
        </nav>
        <button
          type="button"
          className="chat-change-review-trigger"
          data-change-review-trigger
          onClick={onOpenChangeReview}
          disabled={!session}
        >
          <FileDiff size={14} aria-hidden="true" />
          变更
        </button>
        <button
          type="button"
          className={cx("inspector-toggle", "chat-workboard-toggle", workboardOpen && "is-open")}
          aria-controls="project-inspector"
          aria-expanded={workboardOpen}
          aria-label={workboardOpen ? "关闭工作板" : "打开工作板"}
          onClick={onToggleWorkboard}
        >
          <PanelRight size={14} aria-hidden="true" />
          <span>工作板</span>
        </button>
        {collaboration ? (
          <CollaborationStatus
            collaboration={collaboration}
            pending={collaborationActionPending}
            onStop={onStopCollaboration}
            onResume={onResumeCollaboration}
          />
        ) : null}
      </header>

      {session && agent ? (
          <MessageStream
            messages={messages}
            messagesLoading={messagesLoading}
            messagesError={messagesError}
            agent={agent}
            session={session}
            artifacts={artifacts}
            deletedSessions={deletedSessions}
            onRetry={onRetryMessages}
            onOpenArtifact={onOpenArtifact}
            onOpenSession={onOpenSession}
            projectAgents={agents}
            onExamplePrompt={() => onDraftChange(EXAMPLE_PROMPT)}
            renderMessageFooter={(message) => {
              const roomSession = message.room_session;
              const receipt = roomSession ?? message.room_receipt;
              const changes = message.file_changes;
              return (
                <>
                  {changes ? (
                    <FileChangesCard
                      summary={changes}
                      onOpen={(path) => onOpenFileChanges(session.id, changes, path)}
                    />
                  ) : null}
                  {receipt ? (
                    <button
                      type="button"
                      className="message-artifact message-room-link"
                      onClick={() =>
                        onOpenRoom({
                          id: receipt.id,
                          title: receipt.title,
                          projectId: receipt.project_id,
                        })
                      }
                    >
                      <MessagesSquare size={16} />
                      <span>
                        <strong>{receipt.title}</strong>
                        <small>
                          {roomSession ? "打开推演房间" : "查看推演回执"}
                        </small>
                      </span>
                      <ChevronRight size={15} />
                    </button>
                  ) : null}
                </>
              );
            }}
          />
      ) : (
        <ConversationStart title={agent ? `在「${project.name}」里开始对话` : "添加智能体后开始对话"} />
      )}
      {agent ? (
          <Composer
            agentName={agent.name}
            modelId={agent.model}
            modelEfforts={agent.reasoning_efforts}
            modelControls={modelControls}
            value={draft}
            pendingImages={pendingImages}
            imageError={imageError}
            usage={session ? { sessionId: session.id, messages } : undefined}
            mode={mode}
            artifacts={artifacts}
            selectedArtifactId={selectedArtifactId}
            sessionRunning={session?.running ?? false}
            pauseRunningHandoff={Boolean(session?.running_handoff_id)}
            queued={session?.queued ?? 0}
            sending={sending}
            stopping={stopping}
            focusRequest={session ? undefined : composerFocusRequest}
            onChange={onDraftChange}
            onAddImages={onAddImages}
            onRemoveImage={onRemoveImage}
            onModeChange={onModeChange}
            onArtifactChange={onArtifactChange}
            onSend={onSend}
            onStop={onStop}
            onResumeHandoff={pausedHandoffId ? () => onResumeHandoff(pausedHandoffId) : undefined}
          />
      ) : null}
    </main>
  );
}

export function SessionTitle({
  session,
  pending,
  onRename,
  onDelete,
}: {
  session: Pick<Session, "id" | "title">;
  pending: boolean;
  onRename: (title: string) => Promise<boolean>;
  onDelete?: () => void;
}) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState(session.title);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    setValue(session.title);
    setEditing(false);
  }, [session.id, session.title]);

  useEffect(() => {
    if (editing) {
      inputRef.current?.focus();
      inputRef.current?.select();
    }
  }, [editing]);

  const save = async (event: FormEvent) => {
    event.preventDefault();
    const title = value.trim();
    if (!title || title === session.title) {
      setEditing(false);
      setValue(session.title);
      return;
    }
    if (await onRename(title)) {
      setEditing(false);
    }
  };

  if (editing) {
    return (
      <form className="session-title-form" onSubmit={save}>
        <input
          ref={inputRef}
          value={value}
          maxLength={80}
          aria-label="会话标题"
          onChange={(event) => setValue(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Escape") {
              setValue(session.title);
              setEditing(false);
            }
          }}
          onBlur={(event) => {
            const form = event.currentTarget.closest("form");
            if (
              !pending &&
              !(event.relatedTarget instanceof Node
                ? form?.contains(event.relatedTarget)
                : false)
            ) {
              setValue(session.title);
              setEditing(false);
            }
          }}
        />
        <button type="submit" disabled={pending}>
          保存
        </button>
      </form>
    );
  }

  return (
    <span className="session-title">
      <span>{session.title || "新对话"}</span>
      <IconButton label="重命名会话" onClick={() => setEditing(true)}>
        <Pencil size={12} />
      </IconButton>
      {onDelete ? (
        <IconButton label="删除会话" onClick={onDelete}>
          <Trash2 size={12} />
        </IconButton>
      ) : null}
    </span>
  );
}

function CollaborationStatus({
  collaboration,
  pending,
  onStop,
  onResume,
}: {
  collaboration: Collaboration;
  pending: boolean;
  onStop: () => void;
  onResume: () => void;
}) {
  return (
    <div className="collaboration-status" role="status" title={collaboration.title}>
      <span className="collaboration-status__label">
        {collaboration.status === "paused" ? "协作已暂停" : `协作${COLLABORATION_STATUS_LABELS[collaboration.status]}`}
        {COLLABORATION_STAGES[collaboration.stage] ? ` · ${COLLABORATION_STAGES[collaboration.stage]}` : ""}
      </span>
      {collaboration.status === "running" ? (
        <button type="button" onClick={onStop} disabled={pending}>
          {pending ? <Spinner size={13} /> : null}
          停止本轮
        </button>
      ) : collaboration.status === "paused" ? (
        <button type="button" onClick={onResume} disabled={pending}>
          {pending ? <Spinner size={13} /> : <Play size={13} />}
          继续协作
        </button>
      ) : null}
    </div>
  );
}

export function MessageStream({
  messages,
  messagesLoading,
  messagesError,
  agent,
  session,
  artifacts = [],
  onRetry,
  onOpenArtifact,
  onOpenSession,
  projectAgents = [],
  deletedSessions = [],
  onExamplePrompt,
  emptyPrompt = EXAMPLE_PROMPT,
  renderMessageFooter,
}: {
  messages: Message[];
  messagesLoading: boolean;
  messagesError: string | null;
  agent: Pick<ProjectAgent, "name" | "role">;
  session: Pick<Session, "id" | "title">;
  artifacts?: Artifact[];
  onRetry: () => void;
  onOpenArtifact?: (artifactId: string) => void;
  onOpenSession?: (sessionId: string) => void;
  projectAgents?: Pick<ProjectAgent, "id" | "name">[];
  deletedSessions?: Session[];
  onExamplePrompt: () => void;
  emptyPrompt?: string;
  renderMessageFooter?: (message: Message) => ReactNode;
}) {
  const viewportRef = useRef<HTMLDivElement>(null);
  const shellRef = useRef<HTMLDivElement>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const nearBottomRef = useRef(true);
  const [showScrollToBottom, setShowScrollToBottom] = useState(false);
  const [expandedHandoffIds, setExpandedHandoffIds] = useState<Set<string>>(() => new Set());

  const scrollToBottom = (behavior: ScrollBehavior) => {
    const element = viewportRef.current;
    if (!element) {
      return;
    }
    // The list reserves room for the floating composer, so the viewport has to
    // travel to its own bottom. Aligning the trailing sentinel would stop
    // short of that padding and leave the last message under the card.
    element.scrollTo({ top: element.scrollHeight, behavior });
  };

  /*
   * The composer floats over the bottom of the stream and its height changes
   * with the textarea, attachments and artifact reference. Publish the live
   * height so the list can reserve exactly that much room.
   */
  useEffect(() => {
    const shell = shellRef.current;
    const column = shell?.closest(".chat-column");
    const stack = column?.querySelector(":scope > .composer-stack");
    if (!(shell instanceof HTMLElement) || !(stack instanceof HTMLElement)) {
      return;
    }
    const publish = () => {
      const floating = getComputedStyle(stack).position === "absolute";
      shell.style.setProperty(
        "--composer-height",
        floating ? `${Math.round(stack.getBoundingClientRect().height)}px` : "0px",
      );
    };
    publish();
    const observer = new ResizeObserver(publish);
    observer.observe(stack);
    return () => {
      observer.disconnect();
      shell.style.removeProperty("--composer-height");
    };
  }, [session.id]);

  const updateScrollState = () => {
    const element = viewportRef.current;
    if (!element) {
      return;
    }
    const distanceToBottom =
      element.scrollHeight - element.scrollTop - element.clientHeight;
    nearBottomRef.current = distanceToBottom < 140;
    setShowScrollToBottom(distanceToBottom > 140);
  };

  useEffect(() => {
    nearBottomRef.current = true;
    setShowScrollToBottom(false);
  }, [session.id]);

  useEffect(() => {
    if (messages.length > 0 && nearBottomRef.current) {
      const generating = messages.some((message) => message.role === "assistant" && message.status === "running");
      scrollToBottom(generating ? "auto" : "smooth");
      setShowScrollToBottom(false);
    } else {
      updateScrollState();
    }
  }, [messages]);

  if (messagesLoading && messages.length === 0) {
    return (
      <div className="message-loading">
        <Spinner size={22} label="正在读取会话" />
        <span>正在读取会话</span>
      </div>
    );
  }

  if (messagesError && messages.length === 0) {
    return (
      <div className="message-error">
        <TriangleAlert size={22} />
        <h3>会话暂时不可用</h3>
        <p>{messagesError}</p>
        <button type="button" className="secondary-button" onClick={onRetry}>
          <RotateCcw size={15} />
          重新读取
        </button>
      </div>
    );
  }

  return (
    <div className="message-shell" ref={shellRef}>
      <div
        ref={viewportRef}
        className="message-viewport"
        onScroll={updateScrollState}
      >
        <div className={cx("message-list", messages.length === 0 && "message-list--empty")}>
        {messagesError ? (
          <InlineNotice
            tone="danger"
            action={
              <button type="button" onClick={onRetry}>
                重试
              </button>
            }
          >
            {messagesError}
          </InlineNotice>
        ) : null}

        {messages.length === 0 ? (
          <div className="conversation-start">
            <h2>向 {agent.name} 描述任务</h2>
            <button
              type="button"
              className="example-prompt"
              onClick={onExamplePrompt}
            >
              <span>{emptyPrompt}</span>
              <ArrowRight size={16} />
            </button>
          </div>
        ) : (
          messages.map((message) => {
            const delivery = message.coordination;
            const generating = !delivery && message.role === "assistant" && message.status === "running";
            const dispatchRecorded = message.status === "failed" && message.has_dispatch;
            const cancelledReceipt = delivery?.kind === "report" && delivery.status === "cancelled";
            const repeatedStopReason = cancelledReceipt && message.content === "接手任务已停止";
            const visibleError = message.status === "cancelled" || message.error === "用户停止执行"
              ? null : message.error;
            const foldLabel = delivery?.kind === "dispatch" ? "派发内容"
              : delivery?.kind === "report" && message.content && !repeatedStopReason && !visibleError ? "回执内容"
              : undefined;
            const expanded = expandedHandoffIds.has(message.id);
            const folded = Boolean(foldLabel) && !expanded;
            const contentId = foldLabel ? `${message.id}-content` : undefined;
            const linkedAgentName = projectAgents.find((item) => item.id === delivery?.agent_id)?.name ?? delivery?.agent_id;
            const deliveryLabel = delivery && {
              assignment: `${linkedAgentName} → ${agent.name} · 任务`,
              dispatch: `${agent.name} → ${linkedAgentName} · 派发`,
              report: `${linkedAgentName} → ${agent.name} · 回执`,
            }[delivery.kind];
            const linkedSession = delivery?.session_id;
            const deletedSession = deletedSessions.find((item) => item.id === linkedSession);
            const artifact = message.artifact_id
              ? artifacts.find((item) => item.id === message.artifact_id)
              : undefined;
            return (
              <article
                key={message.id}
                data-streaming={generating || undefined}
                className={cx(
                  "message",
                  delivery ? "message--assistant message--coordination" : `message--${message.role}`,
                  message.status && `message--${message.status}`,
                )}
              >
                <div className="message-meta">
                  {message.role === "assistant" || delivery ? (
                    <span className="agent-cube agent-cube--small">
                      <Cpu size={14} />
                    </span>
                  ) : null}
                  <strong>
                    {message.room_session
                      ? "推演房间"
                      : message.room_receipt
                        ? "推演回执"
                        : message.reflection
                          ? `${agent.name} · 读取反思`
                          : deliveryLabel ?? (message.role === "assistant" ? agent.name : "你")}
                  </strong>
                  <time dateTime={message.created_at}>
                    {formatTime(message.created_at)}
                  </time>
                  {delivery?.status ? (
                    <span className={`status-pill status-pill--${delivery.status}`}>
                      {delivery.status === "completed" ? "已回报"
                        : repeatedStopReason ? "已停止" : HANDOFF_STATUS_LABELS[delivery.status]}
                    </span>
                  ) : message.status && !(message.role === "assistant" && message.process) ? (
                    <span className={cx("message-status", !dispatchRecorded && message.status)}>
                      {dispatchRecorded ? "已派发" : message.status === "queued"
                        ? "已排队"
                        : message.status === "running"
                          ? (generating ? "生成中" : "执行中")
                          : message.status === "paused"
                            ? "已暂停"
                            : message.status === "failed"
                              ? "未完成"
                              : "已停止"}
                    </span>
                  ) : null}
                  {foldLabel ? (
                    <button
                      type="button"
                      className="todo-link"
                      aria-label={`${expanded ? "收起" : "展开"}${foldLabel}`}
                      aria-expanded={expanded}
                      aria-controls={contentId}
                      onClick={() => setExpandedHandoffIds((current) => {
                        const next = new Set(current);
                        if (!next.delete(message.id)) next.add(message.id);
                        return next;
                      })}
                    >
                      <ChevronRight
                        size={12}
                        className={cx("chevron", expanded && "chevron--open")}
                        aria-hidden="true"
                      />
                      {expanded ? "收起正文" : "展开正文"}
                    </button>
                  ) : null}
                  {deletedSession ? (
                    <span className="deleted-session-label" title={deletedSession.title}>会话已删除</span>
                  ) : linkedSession && onOpenSession ? (
                    <button type="button" className="todo-link" onClick={() => onOpenSession(linkedSession)}>
                      打开会话 <ArrowRight size={12} />
                    </button>
                  ) : null}
                </div>
                <div className="message-content" id={contentId} hidden={folded}>
                  {message.role === "assistant" && message.process ? (
                    <AgentProcessView process={message.process} onArtifactOpen={onOpenArtifact} />
                  ) : generating && !message.content ? (
                    <AgentProcessView fallbackWaiting />
                  ) : null}
                  {message.content && !repeatedStopReason && !folded ? (
                    <MarkdownMessage
                      content={message.content}
                      onArtifactOpen={onOpenArtifact}
                    />
                  ) : null}
                  {message.dispatch_reflection && !folded ? (
                    <div className="session-reference__record">
                      <strong>派发复核</strong>
                      <MarkdownMessage content={message.dispatch_reflection} />
                    </div>
                  ) : null}
                  {message.session_reference && delivery?.kind === "assignment" ? (
                    <SessionReferenceView
                      reference={message.session_reference}
                      sourceName={projectAgents.find((item) => item.id === message.session_reference?.agent_id)?.name}
                      sessionId={session.id}
                      handoffId={delivery.handoff_id}
                      onOpenSession={onOpenSession}
                      onArtifactOpen={onOpenArtifact}
                    />
                  ) : null}
                  {message.attachments && message.attachments.length > 0 ? (
                    <MessageImageAttachments
                      sessionId={session.id}
                      attachments={message.attachments}
                    />
                  ) : null}
                  {artifact && onOpenArtifact ? (
                    <button
                      type="button"
                      className="message-artifact"
                      onClick={() => onOpenArtifact(artifact.id)}
                    >
                      <FileText size={16} />
                      <span>
                        <strong>{artifact.name}</strong>
                        <small>Markdown 产物</small>
                      </span>
                      <ChevronRight size={15} />
                    </button>
                  ) : null}
                  {visibleError ? (
                    <InlineNotice tone={dispatchRecorded ? "neutral" : "danger"}>
                      {dispatchRecorded ? "调度回复中断。" : delivery?.kind === "report" ? "处理回执失败。" : ""}
                      {visibleError}
                    </InlineNotice>
                  ) : null}
                  {renderMessageFooter?.(message)}
                </div>
              </article>
            );
          })
        )}
          <div ref={endRef} />
        </div>
      </div>
      {showScrollToBottom ? (
        <button
          type="button"
          className="scroll-to-bottom"
          onClick={() => {
            nearBottomRef.current = true;
            setShowScrollToBottom(false);
            scrollToBottom("smooth");
          }}
        >
          <ArrowDown size={15} />
          回到底部
        </button>
      ) : null}
    </div>
  );
}

export function SelectedAgentSummary({ agent }: { agent: ProjectAgent }) {
  const model = splitModelId(agent.model);
  return (
    <span className="selected-agent-summary">
      <span>{agent.role}</span>
      <small>
        {model.provider} / {model.modelName}
      </small>
    </span>
  );
}

export function HandoffStatusLabel({ status }: { status: Handoff["status"] }) {
  return (
    <span className={`status-pill status-pill--${status}`}>
      {HANDOFF_STATUS_LABELS[status]}
    </span>
  );
}
