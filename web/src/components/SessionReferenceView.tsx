import { useState } from "react";
import { getReferencedToolResult } from "../api";
import type { SessionReference, SessionReferenceRecord } from "../types";
import { errorMessage } from "../utils";
import { MarkdownMessage } from "./MarkdownMessage";

const RECORD_LABELS = {
  user: "用户消息",
  assignment: "原任务",
  receipt: "前序回执",
  note: "阶段说明",
  reflection: "反思",
  reply: "Agent 回复",
};

type ToolRecord = Extract<SessionReferenceRecord, { kind: "tool" }>;

function ReferencedTool({
  tool, sessionId, handoffId,
}: {
  tool: ToolRecord;
  sessionId: string;
  handoffId: string;
}) {
  const [content, setContent] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const args = Object.entries(tool.arguments ?? {});
  const label = (
    <>
      <code>{tool.name}</code>
      {args.length > 0 ? <small>{args.map(([key, value]) => `${key}=${String(value)}`).join(" · ")}</small> : null}
    </>
  );
  if (!tool.result_id) {
    return <div className="session-reference__tool">{label}</div>;
  }

  async function loadResult() {
    if (loading || content !== null || !tool.result_id) return;
    setLoading(true);
    setError(null);
    try {
      const response = await getReferencedToolResult(sessionId, handoffId, tool.result_id);
      setContent(response.content);
    } catch (failure) {
      setError(errorMessage(failure));
    } finally {
      setLoading(false);
    }
  }

  return (
    <details
      className="session-reference__tool"
      onToggle={(event) => {
        if (event.currentTarget.open && !error) void loadResult();
      }}
    >
      <summary>{label} <span>工具结果</span></summary>
      {loading ? <p role="status">正在读取工具结果…</p> : null}
      {error ? (
        <p role="alert">
          {error} <button className="todo-link" type="button" onClick={() => void loadResult()}>重试</button>
        </p>
      ) : null}
      {content !== null ? <pre>{content || "工具返回了空结果。"}</pre> : null}
    </details>
  );
}

export function SessionReferenceView({
  reference, sourceName, sessionId, handoffId, onOpenSession, onArtifactOpen,
}: {
  reference: SessionReference;
  sourceName?: string;
  sessionId: string;
  handoffId: string;
  onOpenSession?: (sessionId: string) => void;
  onArtifactOpen?: (artifactId: string) => void;
}) {
  return (
    <section className="session-reference" aria-label="引用会话">
      <header>
        <strong>{sourceName ? `${sourceName} 的会话引用` : "引用会话"}</strong>
        {reference.source_deleted ? <span className="deleted-session-label">来源会话已删除</span> : null}
        {reference.agent_id && !reference.source_deleted && onOpenSession ? (
          <button className="todo-link" type="button" onClick={() => onOpenSession(reference.session_id)}>
            打开来源会话
          </button>
        ) : null}
      </header>
      {reference.turns.length === 0 ? <p>来源会话暂无可引用的对话。</p> : null}
      {reference.turns.map((turn) => (
        <div key={turn.turn_id} className="session-reference__turn">
          {turn.records.map((record, index) => record.kind === "tool" ? (
            <ReferencedTool key={index} tool={record} sessionId={sessionId} handoffId={handoffId} />
          ) : (
            <div key={index} className="session-reference__record">
              <strong>{RECORD_LABELS[record.kind]}</strong>
              <MarkdownMessage content={record.text} onArtifactOpen={onArtifactOpen} />
            </div>
          ))}
        </div>
      ))}
    </section>
  );
}
