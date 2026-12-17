import { ChevronRight, FileText, ListChecks, MessageCircle } from "lucide-react";
import { useRef, useState } from "react";
import { HANDOFF_STATUS_LABELS } from "../types";
import type { Handoff, OrchestratorPlan, PlanTodo, TodoStatus, WorkspaceData } from "../types";
import { formatDateTime } from "../utils";
import { EmptyState } from "./ui";

export const TODO_STATES: Record<TodoStatus, { label: string; tone: string }> = {
  pending: { label: "待处理", tone: "neutral" },
  in_progress: { label: "进行中", tone: "delivered" },
  blocked: { label: "受阻", tone: "needs_confirmation" },
  completed: { label: "已完成", tone: "completed" },
  cancelled: { label: "已取消", tone: "cancelled" },
};

type TodoFilter = "all" | TodoStatus;

const TODO_FILTERS: ReadonlyArray<{ value: TodoFilter; label: string }> = [
  { value: "all", label: "全部" },
  { value: "pending", label: TODO_STATES.pending.label },
  { value: "in_progress", label: TODO_STATES.in_progress.label },
  { value: "blocked", label: TODO_STATES.blocked.label },
  { value: "completed", label: TODO_STATES.completed.label },
  { value: "cancelled", label: TODO_STATES.cancelled.label },
];

const TODO_STATUSES: ReadonlyArray<TodoStatus> = ["pending", "in_progress", "blocked", "completed", "cancelled"];

export function getPlanCounts(items: PlanTodo[]) {
  const completed = items.filter((item) => item.status === "completed").length;
  const cancelled = items.filter((item) => item.status === "cancelled").length;
  const total = items.length - cancelled;
  return { completed, cancelled, total, outstanding: total - completed };
}

export function getTodoFilterCounts(items: PlanTodo[]): Record<TodoFilter, number> {
  const counts: Record<TodoFilter, number> = {
    all: items.length,
    pending: 0,
    in_progress: 0,
    blocked: 0,
    completed: 0,
    cancelled: 0,
  };
  for (const item of items) {
    if (TODO_STATUSES.includes(item.status)) counts[item.status] += 1;
  }
  return counts;
}

export function OrchestratorTodos({
  plan,
  workspace,
  onOpenSession,
  onOpenArtifact,
  onOpenHandoff,
}: {
  plan?: OrchestratorPlan;
  workspace: WorkspaceData;
  onOpenSession: (sessionId: string) => void;
  onOpenArtifact: (artifactId: string) => void;
  onOpenHandoff: (handoffId: string) => void;
}) {
  const [filter, setFilter] = useState<TodoFilter>("all");
  const allFilterRef = useRef<HTMLButtonElement>(null);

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
  const counts = getTodoFilterCounts(plan.items);
  const receipts = workspace.handoffs.filter((handoff) => handoff.source_session_id === plan.session_id);
  const visible = filter === "all" ? plan.items : plan.items.filter((item) => item.status === filter);
  const activeLabel = TODO_FILTERS.find((entry) => entry.value === filter)?.label ?? "全部";

  const handoffsByTodo = new Map<string, Handoff[]>();
  for (const handoff of workspace.handoffs) {
    if (handoff.source_session_id !== plan.session_id || !handoff.todo_id) continue;
    const list = handoffsByTodo.get(handoff.todo_id);
    if (list) list.push(handoff);
    else handoffsByTodo.set(handoff.todo_id, [handoff]);
  }

  return (
    <section aria-label="调度待办" className="orchestrator-todos">
      <div className="todo-progress">
        <ListChecks size={16} aria-hidden="true" />
        <span>{outstanding} 项未完成 · {completed} 项已完成{cancelled > 0 ? ` · ${cancelled} 项已取消` : ""}</span>
      </div>
      <div className="todo-filters" role="group" aria-label="按状态筛选待办">
        {TODO_FILTERS.map((entry) => (
          <button
            key={entry.value}
            ref={entry.value === "all" ? allFilterRef : undefined}
            type="button"
            className="todo-filter"
            aria-pressed={filter === entry.value}
            aria-controls={visible.length > 0 ? "workboard-todo-list" : undefined}
            onClick={() => setFilter(entry.value)}
          >
            {entry.label}
            <span className="todo-filter__count">{counts[entry.value]}</span>
          </button>
        ))}
      </div>
      <p className="sr-only" aria-live="polite">当前显示 {visible.length} 项</p>
      {visible.length === 0 ? (
        <EmptyState
          compact
          icon={<ListChecks size={18} />}
          title={`没有「${activeLabel}」任务`}
          description="切换到「全部」查看当前会话的其它待办。"
          action={
            <button
              type="button"
              className="todo-link"
              onClick={() => {
                setFilter("all");
                allFilterRef.current?.focus();
              }}
            >
              查看全部
            </button>
          }
        />
      ) : (
        <ul
          id="workboard-todo-list"
          className="todo-list"
          aria-label={`待办列表：${activeLabel}，共 ${visible.length} 项`}
        >
          {visible.map((item) => {
            const state = TODO_STATES[item.status];
            const dispatches = receipts.filter((handoff) => handoff.todo_id === item.id);
            const todoHandoffs = handoffsByTodo.get(item.id) ?? [];
            // workspace.handoffs 由 /api/workspace 按最新在前返回，handoffsByTodo 保持该顺序，故首位即最新
            const latestHandoff = todoHandoffs[0];
            return (
              <li className="todo-item" key={item.id}>
                <div className="todo-item-heading">
                  <strong>{item.title}</strong>
                  <span className={`status-pill status-pill--${state.tone}`}>{state.label}</span>
                </div>
                {item.status === "blocked" ? (
                  latestHandoff ? (
                    <button
                      type="button"
                      className="todo-link todo-handoff-link"
                      aria-label={`打开「${item.title}」的交接记录`}
                      onClick={() => onOpenHandoff(latestHandoff.id)}
                    >
                      <FileText size={13} aria-hidden="true" />
                      <span>
                        {todoHandoffs.length > 1
                          ? `查看交接记录（共 ${todoHandoffs.length} 条，显示最新）`
                          : "查看交接记录"}
                      </span>
                    </button>
                  ) : (
                    <p className="todo-handoff-empty">未找到关联的交接记录</p>
                  )
                ) : null}
                {dispatches.length > 0 ? (
                  <details className="todo-dispatches" open={item.status === "in_progress"}>
                    <summary><ChevronRight size={13} aria-hidden="true" />{dispatches.length} 次派发</summary>
                    <ul className="todo-dispatch-list">
                      {dispatches.map((handoff) => {
                        const target = handoff.target_session_id ? sessions.get(handoff.target_session_id) : undefined;
                        const agentName = agents.get(handoff.target_agent_id) ?? handoff.target_agent_id;
                        const resultId = handoff.result_artifact_id;
                        const sameTitle = target && workspace.sessions.some(
                          (session) => session.id !== target.id
                            && session.agent_id === target.agent_id
                            && session.title === target.title,
                        );
                        const idSuffix = sameTitle && target ? ` · ${target.id.slice(0, 6)}` : "";
                        return (
                          <li key={handoff.id}>
                            <div className="todo-dispatch-heading">
                              {target?.deleted_at ? (
                                <span className="deleted-session-label">{agentName} · {target.title} · 已删除</span>
                              ) : target ? (
                                <button
                                  type="button"
                                  className="todo-link"
                                  onClick={() => onOpenSession(target.id)}
                                  title={target.id}
                                >
                                  <MessageCircle size={13} aria-hidden="true" />
                                  <span>{agentName} · {target.title}{idSuffix}</span>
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
      )}
    </section>
  );
}
