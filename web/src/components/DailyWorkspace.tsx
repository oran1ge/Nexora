import {
  Cpu,
  ChevronRight,
  FolderOpen,
} from "lucide-react";
import type {
  DailyAgent,
  DailySession,
  LibraryData,
  LibraryDraft,
  Message,
  MessageDelivery,
  PendingImageAttachment,
  WorkspaceModel,
} from "../types";
import {
  MessageStream,
  SessionTitle,
} from "./ChatWorkspace";
import { Composer } from "./Composer";
import type { ComposerModelControls } from "./ComposerModelPicker";
import { ConversationStart } from "./ConversationStart";
import { cx } from "../utils";
import { LibraryDraftList } from "./LibraryDraftCard";
import { Spinner, StatusDot } from "./ui";

interface DailyWorkspaceProps {
  agent: DailyAgent;
  session: DailySession | null;
  messages: Message[];
  messagesLoading: boolean;
  messagesError: string | null;
  library: LibraryData;
  workspaceModel: WorkspaceModel;
  modelControls: ComposerModelControls;
  draft: string;
  pendingImages: PendingImageAttachment[];
  imageError: string | null;
  composerFocusRequest: number;
  sending: boolean;
  stopping: boolean;
  folderOpening: boolean;
  renamePending: boolean;
  onDraftChange: (value: string) => void;
  onAddImages: (files: File[]) => void;
  onRemoveImage: (localId: string) => void;
  onSend: (delivery: MessageDelivery) => void;
  onStop: () => void;
  onRenameSession: (title: string) => Promise<boolean>;
  onDeleteSession: (session: DailySession) => void;
  onRetryMessages: () => void;
  onOpenFolder: () => void;
  onDecideDraft: (
    sessionId: string,
    draftId: string,
    action: "save" | "discard",
    payload?: Record<string, unknown>,
  ) => Promise<LibraryDraft>;
}

const DAILY_EXAMPLE_PROMPT =
  "帮我把每周整理研究资料的过程做成一个可复用的智能体。";

export function DailyWorkspace({
  agent,
  session,
  messages,
  messagesLoading,
  messagesError,
  library,
  workspaceModel,
  modelControls,
  draft,
  pendingImages,
  imageError,
  composerFocusRequest,
  sending,
  stopping,
  folderOpening,
  renamePending,
  onDraftChange,
  onAddImages,
  onRemoveImage,
  onSend,
  onStop,
  onRenameSession,
  onDeleteSession,
  onRetryMessages,
  onOpenFolder,
  onDecideDraft,
}: DailyWorkspaceProps) {
  const busy = Boolean(session?.running || (session?.queued ?? 0) > 0);

  return (
    <main className={cx("chat-column daily-workspace", !session && "chat-column--start")}>
      <header className="chat-header daily-header">
        <div className="agent-identity">
          <span className="agent-cube agent-cube--large">
            <Cpu size={21} />
          </span>
          <span>
            <strong>{agent.name}</strong>
            {session ? (
              <small>
                <StatusDot tone={busy ? "active" : "idle"} />
                {session.running ? "执行中" : session.queued > 0 ? `${session.queued} 条待处理` : "日常对话"}
              </small>
            ) : null}
          </span>
        </div>

        <nav className="breadcrumbs daily-breadcrumbs" aria-label="当前位置">
          <span>日常对话</span>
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

        <div className="header-actions">
          {session?.folder_available ? (
            <button
              type="button"
              className="daily-folder-button"
              aria-label="在 Finder 中打开对话文件夹"
              disabled={folderOpening}
              onClick={onOpenFolder}
            >
              {folderOpening ? (
                <Spinner size={14} />
              ) : (
                <FolderOpen size={15} />
              )}
              在 Finder 中打开
            </button>
          ) : null}
        </div>
      </header>

      {session ? (
        <MessageStream
          messages={messages}
          messagesLoading={messagesLoading}
          messagesError={messagesError}
          agent={agent}
          session={session}
          emptyPrompt={DAILY_EXAMPLE_PROMPT}
          onRetry={onRetryMessages}
          onExamplePrompt={() => onDraftChange(DAILY_EXAMPLE_PROMPT)}
          renderMessageFooter={(message) =>
            message.role === "assistant" &&
            message.library_drafts &&
            message.library_drafts.length > 0 ? (
              <LibraryDraftList
                drafts={message.library_drafts}
                sessionId={session.id}
                library={library}
                workspaceModel={workspaceModel}
                onDecide={onDecideDraft}
              />
            ) : null
          }
        />
      ) : (
        <ConversationStart title={`和 ${agent.name} 开始对话`} />
      )}
      <Composer
        agentName={agent.name}
        modelId={agent.model}
        modelEfforts={agent.reasoning_efforts}
        modelControls={modelControls}
        value={draft}
        pendingImages={pendingImages}
        imageError={imageError}
        usage={session ? { sessionId: session.id, messages } : undefined}
        mode="chat"
        artifacts={[]}
        selectedArtifactId={null}
        sessionRunning={session?.running ?? false}
        queued={session?.queued ?? 0}
        sending={sending}
        stopping={stopping}
        focusRequest={session ? undefined : composerFocusRequest}
        allowCollaboration={false}
        showArtifacts={false}
        onChange={onDraftChange}
        onAddImages={onAddImages}
        onRemoveImage={onRemoveImage}
        onModeChange={() => undefined}
        onArtifactChange={() => undefined}
        onSend={onSend}
        onStop={onStop}
      />
    </main>
  );
}
