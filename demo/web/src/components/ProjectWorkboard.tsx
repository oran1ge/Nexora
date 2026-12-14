import {
  ChevronRight,
  CircleAlert,
  FileDiff,
  FileText,
  GitBranch,
  ListChecks,
  MessageSquare,
  Plus,
} from "lucide-react";
import { useEffect, useState } from "react";
import { getBranchChanges, getWorkingTreeChanges } from "../api";
import type {
  BranchChanges,
  Handoff,
  LibraryAgent,
  OrchestratorPlan,
  Session,
  TurnFileChanges,
  WorkspaceData,
} from "../types";
import { formatDateTime, sortByCreatedAtDesc } from "../utils";
import { graphTargetName } from "./CollaborationGraph";
import { fileTotals } from "./FileChangesCard";
import { getPlanCounts, TODO_STATES } from "./OrchestratorTodos";
import { IconButton } from "./ui";

interface AgentListProps {
  workspace: WorkspaceData;
  currentSession: Session | null;
  onOpenSession: (sessionId: string) => void;
}

interface WorkboardProps extends AgentListProps {
  plan?: OrchestratorPlan;
  pendingCount: number;
  latestChanges?: TurnFileChanges;
  onOpenChanges: (scope: "turn" | "working" | "branch", path?: string) => void;
  onOpenArtifact: (artifactId: string) => void;
  onAddMember: () => void;
  onOpenCollaboration: () => void;
}

function ChangeNumbers({ additions, deletions }: { additions: number; deletions: number }) {
  return (
    <span className="workboard-delta">
      <span className="workboard-delta--added">+{additions}</span>
      <span className="workboard-delta--removed">−{deletions}</span>
    </span>
  );
}

function RowChevron() {
  return <ChevronRight size={14} className="workboard-chevron" aria-hidden="true" />;
}

export function ProjectWorkboard({
  workspace,
  currentSession,
  plan,
  pendingCount,
  latestChanges,
  onOpenChanges,
  onOpenArtifact,
  onOpenSession,
  onAddMember,
  onOpenCollaboration,
}: WorkboardProps) {
  const projectId = workspace.project?.id;
  const workspacePath = workspace.project?.workspace_path;
  const turnFiles = latestChanges?.files;
  const hasTurnFiles = Boolean(turnFiles?.length);
  const [branch, setBranch] = useState<BranchChanges | null>(null);
  const [working, setWorking] = useState<BranchChanges | null>(null);
  const [agentsExpanded, setAgentsExpanded] = useState(false);

  useEffect(() => {
    setBranch(null);
    setWorking(null);
    if (!projectId || hasTurnFiles) return;

    const controller = new AbortController();
    // 未提交的改动不在 branch-changes 里（它只算 merge-base → HEAD），
    // 所以先查工作区，没有未提交改动才回退到分支变更。
    void getWorkingTreeChanges(projectId, controller.signal)
      .then((summary) => {
        if (controller.signal.aborted) return;
        if (summary.available && summary.files.length > 0) {
          setWorking(summary);
          return;
        }
        return getBranchChanges(projectId, controller.signal).then((branchSummary) => {
          if (!controller.signal.aborted) setBranch(branchSummary);
        });
      })
      .catch(() => {});
    return () => controller.abort();
  }, [projectId, workspacePath, hasTurnFiles]);

  const gitSummary = working ?? branch;
  const gitScope: "working" | "branch" = working ? "working" : "branch";
  const gitTotals = gitSummary?.available ? fileTotals(gitSummary.files) : null;
  const gitTotalsFromApi = gitSummary?.available ? gitSummary.totals : null;
  const turnTotalsFromApi = latestChanges?.totals;
  const capsuleTotals = hasTurnFiles
    ? {
        files: turnTotalsFromApi?.files ?? turnFiles?.length ?? 0,
        additions: turnTotalsFromApi?.additions ?? fileTotals(turnFiles ?? []).additions,
        deletions: turnTotalsFromApi?.deletions ?? fileTotals(turnFiles ?? []).deletions,
      }
    : gitTotalsFromApi
      ? gitTotalsFromApi
      : gitTotals
        ? {
            files: gitTotals.count,
            additions: gitTotals.additions,
            deletions: gitTotals.deletions,
          }
        : null;
  const capsuleLabel = hasTurnFiles
    ? `${workspace.project?.name ?? "项目"} · 本轮`
    : gitSummary?.branch
      ? `${workspace.project?.name ?? "项目"} · ${gitScope === "working" ? "未提交" : gitSummary.branch}`
      : "分支变更";
  const capsuleTruncated = hasTurnFiles
    ? Boolean(latestChanges?.truncated)
    : Boolean(gitSummary?.truncated);
  // 快捷文件行：本轮优先，否则取 git 范围的未提交或分支变更。
  const quickScope: "turn" | "working" | "branch" = hasTurnFiles ? "turn" : gitScope;
  const quickFiles = hasTurnFiles
    ? (turnFiles ?? []).slice(0, 3)
    : (gitSummary?.files ?? []).slice(0, 3);
  const artifacts = sortByCreatedAtDesc(workspace.artifacts).slice(0, 2);

  return (
    <div className="workboard-content">
      {pendingCount > 0 ? (
        <button type="button" className="workboard-row workboard-attention" onClick={onOpenCollaboration}>
          <CircleAlert size={16} aria-hidden="true" />
          <strong className="workboard-row__main">{pendingCount} 项协作待确认</strong>
          <RowChevron />
        </button>
      ) : null}

      <section className="workboard-section" aria-labelledby="workboard-current">
        <div className="workboard-section__heading">
          <h3 id="workboard-current">{plan?.items.length ? "本轮协作" : "当前会话"}</h3>
        </div>
        <CurrentWork plan={plan} session={currentSession} onOpenCollaboration={onOpenCollaboration} />
      </section>

      <section className="workboard-section" aria-labelledby="workboard-changes">
        <div className="workboard-section__heading">
          <h3 id="workboard-changes">最近变更</h3>
        </div>
        {capsuleTotals ? (
          <button
            type="button"
            className="workboard-change-capsule"
            onClick={() => onOpenChanges(hasTurnFiles ? "turn" : gitScope)}
            title={capsuleTruncated ? "含未列出的文件，合计为全量统计" : undefined}
          >
            <GitBranch size={15} aria-hidden="true" />
            <span className="workboard-change-capsule__label">{capsuleLabel}</span>
            <span className="workboard-change-capsule__totals">
              <span className="workboard-change-capsule__add">
                +{capsuleTotals.additions.toLocaleString("en-US")}
              </span>
              <span className="workboard-change-capsule__del">
                −{capsuleTotals.deletions.toLocaleString("en-US")}
              </span>
            </span>
            <RowChevron />
          </button>
        ) : null}
        {quickFiles.length ? quickFiles.map((file) => (
          <button
            key={file.path}
            type="button"
            className="workboard-row"
            title={file.path}
            onClick={() => onOpenChanges(quickScope, file.path)}
          >
            <FileDiff size={16} aria-hidden="true" />
            <span className="workboard-row__main">{file.path}</span>
            <ChangeNumbers additions={file.additions} deletions={file.deletions} />
            <RowChevron />
          </button>
        )) : gitSummary?.available ? (
          <button type="button" className="workboard-row" onClick={() => onOpenChanges(gitScope)}>
            <GitBranch size={16} aria-hidden="true" />
            <span className="workboard-row__main">{gitScope === "working" ? "未提交变更" : "分支变更"}</span>
            {gitTotals ? (
              <>
                <span className="workboard-row__meta">{gitTotals.count}{gitSummary.truncated ? "+" : ""} 个文件</span>
                <ChangeNumbers {...gitTotals} />
              </>
            ) : null}
            <RowChevron />
          </button>
        ) : null}
      </section>

      {artifacts.length ? (
        <section className="workboard-section" aria-labelledby="workboard-artifacts">
          <div className="workboard-section__heading">
            <h3 id="workboard-artifacts">最近产物</h3>
          </div>
          {artifacts.map((artifact) => {
            const author = workspace.agents.find((agent) => agent.id === artifact.agent_id);
            return (
              <button
                key={artifact.id}
                type="button"
                className="workboard-row workboard-artifact"
                title={artifact.name}
                onClick={() => onOpenArtifact(artifact.id)}
              >
                <span className="workboard-file-icon"><FileText size={17} aria-hidden="true" /></span>
                <span className="workboard-row__main workboard-row__stack">
                  <strong>{artifact.name}</strong>
                  <small>{author ? author.name + " · " : ""}{formatDateTime(artifact.created_at)}</small>
                </span>
                <RowChevron />
              </button>
            );
          })}
        </section>
      ) : null}

      <section className="workboard-section" aria-labelledby="workboard-agents">
        <div className="workboard-section__heading">
          <h3 id="workboard-agents">智能体状态</h3>
          <span className="workboard-section__actions">
            <IconButton label="添加智能体" onClick={onAddMember}><Plus size={16} /></IconButton>
            <button
              type="button"
              className="workboard-section-link"
              aria-expanded={agentsExpanded}
              onClick={() => setAgentsExpanded((value) => !value)}
            >
              {agentsExpanded ? "收起" : "查看全部"}
              <RowChevron />
            </button>
          </span>
        </div>
        <WorkboardAgentList
          compact={!agentsExpanded}
          workspace={workspace}
          currentSession={currentSession}
          onOpenSession={onOpenSession}
        />
      </section>

      {workspace.archive_downloads?.length ? (
        <details className="workboard-section workboard-archive">
          <summary>旧稿归档</summary>
          {workspace.archive_downloads.map(({ label, href }) => (
            <a key={href} href={href} className="workboard-row">{label}</a>
          ))}
        </details>
      ) : null}
    </div>
  );
}

function CurrentWork({
  plan,
  session,
  onOpenCollaboration,
}: {
  plan?: OrchestratorPlan;
  session: Session | null;
  onOpenCollaboration: () => void;
}) {
  if (!plan?.items.length) {
    if (!session) return <p className="workboard-empty">选择会话后查看本轮进度。</p>;
    const status = session.running ? "执行中" : session.queued > 0 ? session.queued + " 条排队" : "空闲";
    return (
      <div className="workboard-row workboard-current">
        <MessageSquare size={16} aria-hidden="true" />
        <strong className="workboard-row__main" title={session.title}>{session.title || "新对话"}</strong>
        <span className="workboard-row__meta">{status}</span>
      </div>
    );
  }

  const { completed, cancelled, total } = getPlanCounts(plan.items);
  const current = plan.items.find((item) => item.status === "blocked") ??
    plan.items.find((item) => item.status === "in_progress") ??
    plan.items.find((item) => item.status === "pending");
  const status = current ? TODO_STATES[current.status] : null;

  return (
    <>
      <div className="workboard-progress">
        <span>{total > 0 ? completed + " / " + total + " 项已完成" : null}</span>
        {cancelled > 0 ? <span>{cancelled} 项已取消</span> : null}
        {total > 0 ? <progress aria-label="本轮待办进度" value={completed} max={total} /> : null}
      </div>
      <button
        type="button"
        className="workboard-row workboard-current"
        title={current?.title}
        onClick={onOpenCollaboration}
      >
        <ListChecks size={16} aria-hidden="true" />
        <strong className="workboard-row__main">{current?.title ?? "查看本轮待办"}</strong>
        {status ? <span className={"status-pill status-pill--" + status.tone}>{status.label}</span> : null}
        <RowChevron />
      </button>
    </>
  );
}

export function getAgentActivity(
  coordinating: boolean,
  sessions: Session[],
): { label: string; tone: "active" | "waiting" | "idle" } {
  if (sessions.some((session) => !session.deleted_at && session.running)) {
    return { label: "执行中", tone: "active" };
  }
  if (sessions.some((session) => !session.deleted_at && session.queued > 0)) {
    return { label: "排队中", tone: "waiting" };
  }
  return coordinating ? { label: "协作中", tone: "active" } : { label: "空闲", tone: "idle" };
}

export function WorkboardAgentList({
  workspace,
  currentSession,
  onOpenSession,
  compact = false,
  onAddMember,
}: AgentListProps & { compact?: boolean; onAddMember?: () => void }) {
  const activeSessions = new Map<string, Session[]>();
  for (const session of workspace.sessions) {
    if (session.deleted_at || (!session.running && !session.queued &&
        session.id !== workspace.active_orchestrator_session_id)) {
      continue;
    }
    const sessions = activeSessions.get(session.agent_id) ?? [];
    sessions.push(session);
    activeSessions.set(session.agent_id, sessions);
  }

  const agents = workspace.agents.map((agent) => {
    const sessions = activeSessions.get(agent.id) ?? [];
    const activity = getAgentActivity(agent.running, sessions);
    return { agent, sessions, activity };
  });
  const visibleAgents = compact ? agents.filter(({ activity }) => activity.tone !== "idle").slice(0, 3) : agents;

  return (
    <>
      {onAddMember ? (
        <div className="workboard-section__heading">
          <h3>项目智能体</h3>
          <IconButton label="添加智能体" onClick={onAddMember}><Plus size={16} /></IconButton>
        </div>
      ) : null}
      {visibleAgents.length ? (
        <ul className="workboard-agents">
          {visibleAgents.map(({ agent, sessions, activity }) => (
            <li key={agent.id} className="workboard-agent">
              <div className="workboard-row" title={agent.name}>
                <span className="workboard-agent__signal" data-state={activity.tone} aria-hidden="true" />
                <span className="workboard-row__main">{agent.name}</span>
                {agent.id === currentSession?.agent_id && !compact ? (
                  <span className="workboard-row__meta">当前会话</span>
                ) : null}
                <span className="workboard-row__meta">{activity.label}</span>
              </div>
              {!compact && sessions.length ? (
                <ul className="workboard-sessions" aria-label={agent.name + "的活跃对话"}>
                  {sessions.map((session) => (
                    <li key={session.id}>
                      <button
                        type="button"
                        className="workboard-session"
                        title={session.title}
                        onClick={() => onOpenSession(session.id)}
                      >
                        <MessageSquare size={13} aria-hidden="true" />
                        <span className="workboard-row__main">{session.title || "新对话"}</span>
                        {session.queued > 0 && (
                          <span className="workboard-row__meta">{session.queued} 条排队</span>
                        )}
                      </button>
                    </li>
                  ))}
                </ul>
              ) : null}
            </li>
          ))}
        </ul>
      ) : (
        <p className="workboard-empty">{compact && agents.length ? "当前没有运行或排队的智能体。" : "暂无智能体。"}</p>
      )}
    </>
  );
}

export function WorkboardConfirmations({
  handoffs,
  workspace,
  libraryAgents,
  onOpenHandoff,
}: {
  handoffs: Handoff[];
  workspace: WorkspaceData;
  libraryAgents: LibraryAgent[];
  onOpenHandoff: (handoffId: string) => void;
}) {
  if (!handoffs.length) return null;
  return (
    <section className="workboard-section" aria-labelledby="workboard-confirmations">
      <div className="workboard-section__heading">
        <h3 id="workboard-confirmations">待确认</h3>
      </div>
      {handoffs.map((handoff) => (
        <button
          key={handoff.id}
          type="button"
          className="workboard-row workboard-row--pending"
          onClick={() => onOpenHandoff(handoff.id)}
        >
          <CircleAlert size={16} aria-hidden="true" />
          <span className="workboard-row__main">加入 {graphTargetName(handoff, workspace.agents, libraryAgents)}</span>
          <span className="workboard-row__meta">待确认</span>
          <RowChevron />
        </button>
      ))}
    </section>
  );
}
