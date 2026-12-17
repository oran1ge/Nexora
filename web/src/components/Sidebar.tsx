import {
  ChevronRight,
  Folder,
  MessageCircle,
  MessageSquarePlus,
  Plug,
  Plus,
  Settings2,
  Trash2,
  UsersRound,
} from "lucide-react";
import { type Ref, useEffect, useId, useMemo, useState } from "react";
import type {
  Project,
  ProjectAgent,
  Session,
  DailySession,
  ViewName,
  WorkspaceData,
} from "../types";
import {
  cx,
  isOrchestratorName,
  sortByCreatedAtDesc,
  splitModelId,
} from "../utils";
import { BrandMark, IconButton, StatusDot } from "./ui";

interface SidebarProps {
  workspace: WorkspaceData;
  inert?: boolean;
  view: ViewName | "settings";
  settingsButtonRef: Ref<HTMLButtonElement>;
  selectedSessionId: string | null;
  selectedDailySessionId: string | null;
  onNavigate: (view: ViewName) => void;
  onOpenSettings: () => void;
  onSelectProject: (projectId: string) => void;
  onSelectSession: (session: Session) => void;
  onSelectDailySession: (session: DailySession) => void;
  onStartProjectChat: (agentId: string) => void;
  onStartDailyChat: () => void;
  onCreateProject: () => void;
  onDeleteProject: (project: Project) => void;
  onDeleteSession: (session: Session) => void;
}

function isAgentBusy(agent: ProjectAgent, sessions: Session[]): boolean {
  if (!isOrchestratorName(agent.name, agent.role)) {
    return false;
  }
  return sessions.some(
    (session) =>
      session.agent_id === agent.id && (session.running || session.queued > 0),
  );
}

/**
 * 按最近活跃排序：优先用最后消息时间，无消息时回退到创建时间。
 * 无消息且无创建时间的会话排到最后。
 */
function sortByLastActive(sessions: Session[]): Session[] {
  const time = (session: Session) => {
    const stamp = session.last_message_at ?? session.created_at;
    const value = stamp ? new Date(stamp).getTime() : Number.NaN;
    return Number.isNaN(value) ? Number.NEGATIVE_INFINITY : value;
  };
  return [...sessions].sort((left, right) => time(right) - time(left));
}

export function Sidebar({
  workspace,
  inert,
  view,
  settingsButtonRef,
  selectedSessionId,
  selectedDailySessionId,
  onNavigate,
  onOpenSettings,
  onSelectProject,
  onSelectSession,
  onSelectDailySession,
  onStartProjectChat,
  onStartDailyChat,
  onCreateProject,
  onDeleteProject,
  onDeleteSession,
}: SidebarProps) {
  const selectedProjectId = workspace.project?.id ?? null;
  const [expandedProjects, setExpandedProjects] = useState<Set<string>>(
    () => new Set(selectedProjectId ? [selectedProjectId] : []),
  );
  const [expandedAgents, setExpandedAgents] = useState<Set<string>>(
    () =>
      new Set(
        selectedSessionId
          ? [
              workspace.sessions.find(
                (session) => session.id === selectedSessionId,
              )?.agent_id ?? "",
            ]
          : workspace.agents[0]
            ? [workspace.agents[0].id]
            : [],
      ),
  );

  useEffect(() => {
    if (!selectedProjectId) return;
    setExpandedProjects((current) => {
      if (current.has(selectedProjectId)) return current;
      const next = new Set(current);
      next.add(selectedProjectId);
      return next;
    });
  }, [selectedProjectId]);

  useEffect(() => {
    if (!selectedSessionId) {
      return;
    }
    const agentId = workspace.sessions.find(
      (session) => session.id === selectedSessionId,
    )?.agent_id;
    if (!agentId) {
      return;
    }
    setExpandedAgents((current) => {
      if (current.has(agentId)) {
        return current;
      }
      const next = new Set(current);
      next.add(agentId);
      return next;
    });
  }, [selectedSessionId, workspace.sessions]);

  const activeOrchestratorId = workspace.active_orchestrator_session_id;
  const orchestratorPaused = activeOrchestratorId !== null && workspace.collaborations.some(
    (collaboration) => collaboration.orchestrator_session_id === activeOrchestratorId && collaboration.status === "paused",
  );

  const model = splitModelId(workspace.model.id);
  const modelSummaryId = useId();
  const dailySessions = useMemo(
    () => sortByCreatedAtDesc(workspace.daily?.sessions ?? []),
    [workspace.daily?.sessions],
  );

  const toggleProject = (projectId: string) => {
    setExpandedProjects((current) => {
      const next = new Set(current);
      if (next.has(projectId)) {
        next.delete(projectId);
      } else {
        next.add(projectId);
      }
      return next;
    });
  };

  const selectProject = (projectId: string) => {
    setExpandedProjects((current) => {
      const next = new Set(current);
      next.add(projectId);
      return next;
    });
    onSelectProject(projectId);
  };

  const toggleAgent = (agentId: string) => {
    setExpandedAgents((current) => {
      const next = new Set(current);
      if (next.has(agentId)) {
        next.delete(agentId);
      } else {
        next.add(agentId);
      }
      return next;
    });
  };

  return (
    <aside className="sidebar" aria-label="工作区导航" inert={inert}>
      <button
        type="button"
        className="brand-button"
        onClick={() => onNavigate("workspace")}
      >
        <BrandMark />
        <span>Nexora</span>
      </button>

      <nav className="primary-nav" aria-label="主导航">
        <button
          type="button"
          className="nav-button nav-button--primary"
          onClick={onStartDailyChat}
        >
          <MessageSquarePlus size={18} />
          新建对话
        </button>
        <button
          type="button"
          className={cx(
            "nav-button",
            view === "agents" && "nav-button--active",
          )}
          onClick={() => onNavigate("agents")}
        >
          <UsersRound size={18} />
          智能体
        </button>
        <button
          type="button"
          className={cx(
            "nav-button",
            view === "plugins" && "nav-button--active",
          )}
          onClick={() => onNavigate("plugins")}
        >
          <Plug size={18} />
          插件库
        </button>
      </nav>

      <div className="project-nav">
        <div className="section-heading daily-section-heading">
          <span>日常对话</span>
          <IconButton label="新建日常对话" onClick={onStartDailyChat}>
            <Plus size={16} />
          </IconButton>
        </div>

        {workspace.daily ? (
          <div className="daily-tree" aria-label="日常对话历史">
            <div
              className={cx(
                "tree-row",
                "tree-row--project",
                "daily-agent-row",
                view === "daily" &&
                  selectedDailySessionId === null &&
                  "is-selected",
              )}
            >
              <span className="daily-agent-mark" aria-hidden="true">
                <MessageCircle size={14} />
              </span>
              <button
                type="button"
                className="tree-project-button"
                onClick={() => {
                  const latest = dailySessions[0];
                  if (latest) {
                    onSelectDailySession(latest);
                  } else {
                    onStartDailyChat();
                  }
                }}
              >
                <span>{workspace.daily.agent.name}</span>
              </button>
              <IconButton
                className="tree-action daily-new-action"
                label="新建日常对话"
                onClick={onStartDailyChat}
              >
                <Plus size={14} />
              </IconButton>
            </div>
            <div className="tree-children tree-children--sessions daily-session-list">
              {dailySessions.map((session) => (
                <SessionTreeRow
                  key={session.id}
                  session={session}
                  selected={view === "daily" && selectedDailySessionId === session.id}
                  onOpen={() => {
                    onNavigate("daily");
                    onSelectDailySession(session);
                  }}
                  onDelete={() => onDeleteSession(session)}
                />
              ))}
              {dailySessions.length === 0 ? (
                <p className="daily-empty-copy">还没有日常对话</p>
              ) : null}
            </div>
          </div>
        ) : (
          <p className="daily-empty-copy daily-empty-copy--unavailable">
            日常对话暂不可用
          </p>
        )}

        <div className="section-heading project-section-heading">
          <span>项目</span>
          <IconButton label="创建项目" onClick={onCreateProject}>
            <Plus size={16} />
          </IconButton>
        </div>

        <div className="project-tree" role="tree" aria-label="项目树">
          {workspace.projects.map((project) => (
            <ProjectTreeItem
              key={project.id}
              project={project}
              selectedProjectId={selectedProjectId}
              scopeActive={view === "workspace"}
              expanded={expandedProjects.has(project.id)}
              agents={
                project.id === selectedProjectId ? workspace.agents : []
              }
              sessions={
                project.id === selectedProjectId ? workspace.sessions : []
              }
              expandedAgents={expandedAgents}
              selectedSessionId={selectedSessionId}
              activeOrchestratorSessionId={project.id === selectedProjectId ? activeOrchestratorId : null}
              orchestratorPaused={orchestratorPaused}
              onProjectToggle={() => toggleProject(project.id)}
              onProjectSelect={() => selectProject(project.id)}
              onProjectDelete={() => onDeleteProject(project)}
              onAgentToggle={toggleAgent}
              onStartProjectChat={onStartProjectChat}
              onSessionSelect={(session) => {
                onNavigate("workspace");
                onSelectSession(session);
              }}
              onSessionDelete={onDeleteSession}
            />
          ))}
        </div>

      </div>

      <button
        ref={settingsButtonRef}
        type="button"
        className="sidebar-footer"
        aria-label="设置"
        aria-describedby={modelSummaryId}
        aria-current={view === "settings" ? "page" : undefined}
        onClick={onOpenSettings}
      >
        <span className="workspace-avatar" aria-hidden="true">
          <Settings2 size={16} />
        </span>
        <span className="workspace-meta">
          <strong>设置</strong>
          <small id={modelSummaryId} title={workspace.model.id}>
            {model.provider} / {model.modelName}
          </small>
        </span>
      </button>
    </aside>
  );
}

function SessionTreeRow({
  session, selected, collaboration, onOpen, onDelete,
}: {
  session: Session;
  selected: boolean;
  collaboration?: "paused" | "running";
  onOpen: () => void;
  onDelete: () => void;
}) {
  const title = session.title || "新对话";
  return (
    <div className={cx("tree-session-row", selected && "is-selected")}>
      <button type="button" className="tree-session" onClick={onOpen} aria-current={selected ? "page" : undefined} title={title}>
        <MessageCircle size={14} />
        <span>{title}</span>
        {collaboration === "paused" ? (
          <span className="tree-session-status">已暂停</span>
        ) : session.running ? (
          <StatusDot tone="active" />
        ) : session.paused_handoff_id ? (
          <span className="tree-session-status">已暂停</span>
        ) : session.queued > 0 ? (
          <span className="queue-count">{session.queued}</span>
        ) : collaboration === "running" ? (
          <span className="tree-session-status">协作中</span>
        ) : null}
      </button>
      <IconButton className="tree-action tree-action--delete tree-session-delete" label={`删除会话：${title}`} onClick={onDelete}>
        <Trash2 size={14} />
      </IconButton>
    </div>
  );
}

function ProjectTreeItem({
  project,
  selectedProjectId,
  scopeActive,
  expanded,
  agents,
  sessions,
  expandedAgents,
  selectedSessionId,
  activeOrchestratorSessionId,
  orchestratorPaused,
  onProjectToggle,
  onProjectSelect,
  onProjectDelete,
  onAgentToggle,
  onStartProjectChat,
  onSessionSelect,
  onSessionDelete,
}: {
  project: Project;
  selectedProjectId: string | null;
  scopeActive: boolean;
  expanded: boolean;
  agents: ProjectAgent[];
  sessions: Session[];
  expandedAgents: Set<string>;
  selectedSessionId: string | null;
  activeOrchestratorSessionId: string | null;
  orchestratorPaused: boolean;
  onProjectToggle: () => void;
  onProjectSelect: () => void;
  onProjectDelete: () => void;
  onAgentToggle: (agentId: string) => void;
  onStartProjectChat: (agentId: string) => void;
  onSessionSelect: (session: Session) => void;
  onSessionDelete: (session: Session) => void;
}) {
  const selected = scopeActive && project.id === selectedProjectId;
  const coordinationLabel = orchestratorPaused ? "协作已暂停" : "协作进行中";
  return (
    <div className="project-tree__group" role="treeitem" aria-expanded={expanded}>
      <div className={cx("tree-row tree-row--project", selected && "is-selected")}>
        <button
          type="button"
          className="tree-chevron"
          aria-label={`${expanded ? "收起" : "展开"} ${project.name}`}
          onClick={() => {
            onProjectToggle();
            if (!selected && !expanded) {
              onProjectSelect();
            }
          }}
        >
          <ChevronRight
            size={15}
            className={cx("chevron", expanded && "chevron--open")}
          />
        </button>
        <button
          type="button"
          className="tree-project-button"
          onClick={selected ? onProjectToggle : onProjectSelect}
        >
          <Folder size={16} />
          <span>{project.name}</span>
          {activeOrchestratorSessionId && (!selected || !expanded) ? (
            <span className="tree-activity" title={coordinationLabel}>
              <StatusDot tone={orchestratorPaused ? "idle" : "active"} />
              <span className="sr-only">{coordinationLabel}</span>
            </span>
          ) : null}
        </button>
        <IconButton
          className="tree-action tree-action--delete"
          label={`删除项目 ${project.name}`}
          onClick={onProjectDelete}
        >
          <Trash2 size={14} />
        </IconButton>
      </div>

      {selected && expanded ? (
        <div className="tree-children">
          {agents.map((agent) => {
            const agentSessions = sortByLastActive(
              sessions.filter((session) => session.agent_id === agent.id),
            );
            const agentExpanded = expandedAgents.has(agent.id);
            const orchestrator = isOrchestratorName(agent.name, agent.role);
            const preferredActiveSession =
              orchestrator && activeOrchestratorSessionId
                ? agentSessions.find(
                    (session) =>
                      session.id === activeOrchestratorSessionId,
                  )
                : undefined;
            const busy =
              Boolean(preferredActiveSession) || isAgentBusy(agent, sessions);
            const activeSession =
              preferredActiveSession ??
              (orchestrator && busy
                ? agentSessions.find(
                    (session) => session.running || session.queued > 0,
                  )
                : undefined);
            const newChatLabel = `为 ${agent.name} 新建对话`;

            return (
              <div
                key={agent.id}
                className="project-tree__group"
                role="treeitem"
                aria-expanded={agentExpanded}
              >
                <div className="tree-row tree-row--agent">
                  <button
                    type="button"
                    className="tree-chevron"
                    aria-label={`${agentExpanded ? "收起" : "展开"} ${agent.name}`}
                    onClick={() => onAgentToggle(agent.id)}
                  >
                    <ChevronRight
                      size={14}
                      className={cx(
                        "chevron",
                        agentExpanded && "chevron--open",
                      )}
                    />
                  </button>
                  <button
                    type="button"
                    className="tree-agent-button"
                    onClick={() => onAgentToggle(agent.id)}
                  >
                    <span>{agent.name}</span>
                    {!agentExpanded && (preferredActiveSession || agent.running) ? (
                      <StatusDot tone={preferredActiveSession && orchestratorPaused ? "idle" : "active"} />
                    ) : null}
                  </button>
                  <IconButton
                    className="tree-action tree-action--new"
                    label={newChatLabel}
                    title={activeSession ? "请打开当前调度会话" : newChatLabel}
                    disabled={Boolean(activeSession)}
                    onClick={() => onStartProjectChat(agent.id)}
                  >
                    <Plus size={14} />
                  </IconButton>
                </div>
                {agentExpanded ? (
                  <div className="tree-children tree-children--sessions">
                    {agentSessions.length > 0 ? (
                      agentSessions.map((session) => (
                        <SessionTreeRow
                          key={session.id}
                          session={session}
                          selected={scopeActive && selectedSessionId === session.id}
                          collaboration={session.id === preferredActiveSession?.id
                            ? orchestratorPaused ? "paused" : "running"
                            : undefined
                          }
                          onOpen={() => onSessionSelect(session)}
                          onDelete={() => onSessionDelete(session)}
                        />
                      ))
                    ) : null}
                  </div>
                ) : null}
              </div>
            );
          })}

          {agents.length === 0 ? (
            <p className="tree-empty-copy">这个项目还没有可访问的智能体。</p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
