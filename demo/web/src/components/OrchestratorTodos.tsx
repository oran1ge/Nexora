import { ChevronRight, FileText, ListChecks, MessageCircle } from "lucide-react";
import { HANDOFF_STATUS_LABELS } from "../types";
import type { OrchestratorPlan, PlanTodo, TodoStatus, WorkspaceData } from "../types";
import { formatDateTime } from "../utils";
import { EmptyState } from "./ui";

export const TODO_STATES: Record<TodoStatus, { label: string; tone: string }> = {
  pending: { label: "待处理", tone: "neutral" },
  in_progress: { label: "进行中", tone: "delivered" },
  blocked: { label: "受阻", tone: "needs_confirmation" },
  completed: { label: "已完成", tone: "completed" },
  cancelled: { label: "已取消", tone: "cancelled" },
};

export function getPlanCounts(items: PlanTodo[]) {
  const completed = items.filter((item) => item.status === "completed").length;
  const cancelled = items.filter((item) => item.status === "cancelled").length;
  const total = items.length - cancelled;
  return { completed, cancelled, total, outstanding: total - completed };
}

export function OrchestratorTodos({
  plan,
  workspace,
  onOpenSession,
  onOpenArtifact,
}: {
  plan?: OrchestratorPlan;
  workspace: WorkspaceData;
  onOpenSession: (sessionId: string) => void;
  onOpenArtifact: (artifactId: string) => void;
}) {
  if (!plan?.items.length) {
    return (
      <EmptyState
        compact
        icon={<ListChecks size={18} />}
        title="这条会话还没有待办"
        description="调度 Agent 保存计划后，你可以在这里查看进度和每次派发的结果。"
      />
    );
  }

  const sessions = new Map([...workspace.sessions, ...workspace.deleted_sessions].map((session) => [session.id, session]));
  const agents = new Map(workspace.agents.map((agent) => [agent.id, agent.name]));
  const { completed, cancelled, outstanding } = getPlanCounts(plan.items);
  const receipts = workspace.handoffs.filter((handoff) => handoff.source_session_id === plan.session_id);

  return (
    <section aria-label="调度待办" className="orchestrator-todos">
      <div className="todo-progress">
        <ListChecks size={16} aria-hidden="true" />
        <span>{outstanding} 项待处理 · {completed} 项已完成{cancelled > 0 ? ` · ${cancelled} 项已取消` : ""}</span>
      </div>
      <ul className="todo-list">
        {plan.items.map((item) => {
          const state = TODO_STATES[item.status];
          const dispatches = receipts.filter((handoff) => handoff.todo_id === item.id);
          return (
            <li className="todo-item" key={item.id}>
              <div className="todo-item-heading">
                <strong>{item.title}</strong>
                <span className={`status-pill status-pill--${state.tone}`}>{state.label}</span>
              </div>
              {dispatches.length > 0 ? (
                <details className="todo-dispatches" open={item.status === "in_progress"}>
                  <summary><ChevronRight size={13} aria-hidden="true" />{dispatches.length} 次派发</summary>
                  <ul className="todo-dispatch-list">
                    {dispatches.map((handoff) => {
                      const target = handoff.target_session_id ? sessions.get(handoff.target_session_id) : undefined;
                      const agentName = agents.get(handoff.target_agent_id) ?? handoff.target_agent_id;
                      const resultId = handoff.result_artifact_id;
                      const sameTitle = target && workspace.sessions.some((session) =>
                        session.id !== target.id && session.agent_id === target.agent_id && session.title === target.title,
                      );
                      return (
                        <li key={handoff.id}>
                          <div className="todo-dispatch-heading">
                            {target?.deleted_at ? (
                              <span className="deleted-session-label">{agentName} · {target.title} · 已删除</span>
                            ) : target ? (
                              <button type="button" className="todo-link" onClick={() => onOpenSession(target.id)} title={target.id}>
                                <MessageCircle size={13} aria-hidden="true" />
                                <span>{agentName} · {target.title}{sameTitle ? ` · ${target.id.slice(0, 6)}` : ""}</span>
                              </button>
                            ) : <span>{agentName}</span>}
                            <span className={`status-pill status-pill--${handoff.status}`}>
                              {HANDOFF_STATUS_LABELS[handoff.status]}
                            </span>
                          </div>
                          <p>{handoff.reason}</p>
                          {handoff.error ? <p className="todo-dispatch-error">{handoff.error}</p> : null}
                          <div className="todo-dispatch-footer">
                            <time dateTime={handoff.created_at}>{formatDateTime(handoff.created_at)}</time>
                            {resultId ? (
                              <button type="button" className="todo-link" onClick={() => onOpenArtifact(resultId)}>
                                <FileText size={13} aria-hidden="true" /> 查看交付
                              </button>
                            ) : null}
                          </div>
                        </li>
                      );
                    })}
                  </ul>
                </details>
              ) : null}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
