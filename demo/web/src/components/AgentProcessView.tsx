import {
  Brain,
  Check,
  ChevronRight,
  CircleAlert,
  Clock3,
  Wrench,
} from "lucide-react";
import type {
  Activity,
  AgentActivityStatus,
  AgentProcess,
  AgentProcessPhase,
} from "../types";
import { cx } from "../utils";
import { MarkdownMessage } from "./MarkdownMessage";
import { Spinner } from "./ui";

const PHASE_LABELS: Record<AgentProcessPhase, string> = {
  waiting: "正在等待模型回复",
  thinking: "正在思考",
  tool: "正在执行工具",
  writing: "正在生成正文",
  completed: "已完成",
  interrupted: "执行已停止",
};

const ACTIVITY_STATUS_LABELS: Record<AgentActivityStatus, string> = {
  running: "进行中",
  completed: "已完成",
  failed: "失败",
};

type ProcessEntry =
  | { kind: "note"; activity: Activity }
  | { kind: "details"; activities: Activity[] };

export function AgentProcessView({
  process,
  fallbackWaiting = false,
  onArtifactOpen,
}: {
  process?: AgentProcess;
  fallbackWaiting?: boolean;
  onArtifactOpen?: (artifactId: string) => void;
}) {
  if (!process) {
    return fallbackWaiting ? (
      <div className="message-progress" role="status">
        <Spinner size={14} />
        正在等待模型回复…
      </div>
    ) : null;
  }

  const finished =
    process.phase === "completed" || process.phase === "interrupted";
  const statusLabel = finished && process.elapsed_ms !== null
    ? `${process.phase === "interrupted" ? "已停止" : "用时"} ${formatDuration(process.elapsed_ms)}`
    : PHASE_LABELS[process.phase];

  const entries: ProcessEntry[] = [];
  for (const activity of process.activities) {
    if (activity.kind === "reflection") continue;
    const previous = entries[entries.length - 1];
    if (activity.kind === "note") {
      entries.push({ kind: "note", activity });
    } else if (previous?.kind === "details") {
      previous.activities.push(activity);
    } else {
      entries.push({ kind: "details", activities: [activity] });
    }
  }

  return (
    <section className="agent-process">
      <div className="agent-process__status" role={finished ? undefined : "status"}>
        {finished ? (
          <Clock3 size={13} aria-hidden="true" />
        ) : process.phase === "waiting" ? (
          <Spinner size={13} />
        ) : (
          <span className="process-pulse" aria-hidden="true" />
        )}
        <span>{statusLabel}</span>
      </div>
      {entries.length > 0 ? (
        <ol className="process-timeline">
          {entries.map((entry) => entry.kind === "note" ? (
            <li key={entry.activity.id} className="process-note">
              <MarkdownMessage content={entry.activity.detail} onArtifactOpen={onArtifactOpen} />
            </li>
          ) : (
            <li key={entry.activities[0].id}>
              <ProcessDetails activities={entry.activities} />
            </li>
          ))}
        </ol>
      ) : null}
    </section>
  );
}

function ProcessDetails({ activities }: { activities: Activity[] }) {
  const toolNames = [...new Set(activities.filter((step) => step.kind === "tool").map((step) => step.label || "调用工具"))];
  const thinking = activities.some((step) => step.kind === "thinking");
  const toolSummary = toolNames.slice(0, 2).join("、");
  const summary = [
    thinking ? "思考过程" : "",
    toolNames.length > 2 ? `${toolSummary} 等 ${toolNames.length} 项` : toolSummary,
  ].filter(Boolean).join(" · ");

  return (
    <details className="process-details">
      <summary>
        {toolNames.length ? <Wrench size={13} aria-hidden="true" /> : <Brain size={13} aria-hidden="true" />}
        <span className="process-details__label">{summary}</span>
        <ChevronRight size={13} className="process-chevron" aria-hidden="true" />
      </summary>
      <ol className="process-activities">
        {activities.map((activity) => <ActivityItem key={activity.id} activity={activity} />)}
      </ol>
    </details>
  );
}

function ActivityItem({ activity }: { activity: Activity }) {
  const thinking = activity.kind === "thinking";
  return (
    <li
      className={cx(
        "process-activity",
        `process-activity--${activity.kind}`,
        `is-${activity.status}`,
      )}
    >
      <span className="activity-icon" aria-hidden="true">
        {thinking ? <Brain size={14} /> : activity.status === "running" ? (
          <Spinner size={13} />
        ) : activity.status === "failed" ? (
          <CircleAlert size={14} />
        ) : (
          <Wrench size={14} />
        )}
      </span>
      <span className="activity-copy">
        <span className="activity-title">
          <strong>{activity.label || (thinking ? "思考过程" : "调用工具")}</strong>
          <ActivityMeta activity={activity} />
        </span>
        {activity.detail ? (
          <span className={thinking ? "thinking-detail" : "activity-detail"}>{activity.detail}</span>
        ) : null}
      </span>
    </li>
  );
}

function ActivityMeta({ activity }: { activity: Activity }) {
  return (
    <span className={cx("activity-meta", `is-${activity.status}`)}>
      {activity.status === "running" ? null : activity.status === "completed" ? (
        <Check size={11} aria-hidden="true" />
      ) : (
        <CircleAlert size={11} aria-hidden="true" />
      )}
      <span>{ACTIVITY_STATUS_LABELS[activity.status]}</span>
      {activity.elapsed_ms !== null ? (
        <span>· {formatDuration(activity.elapsed_ms)}</span>
      ) : null}
    </span>
  );
}

function formatDuration(milliseconds: number): string {
  const seconds = Math.max(0, milliseconds) / 1000;
  if (seconds < 1) {
    return "< 1 秒";
  }
  if (seconds < 60) {
    return `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)} 秒`;
  }
  const minutes = Math.floor(seconds / 60);
  const remainingSeconds = Math.round(seconds % 60);
  return remainingSeconds > 0
    ? `${minutes} 分 ${remainingSeconds} 秒`
    : `${minutes} 分`;
}
