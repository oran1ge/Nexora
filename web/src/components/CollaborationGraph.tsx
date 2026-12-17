import { Bot, CircleAlert, Network } from "lucide-react";
import type {
  Handoff,
  LibraryAgent,
  ProjectAgent,
  Session,
} from "../types";
import { HANDOFF_STATUS_LABELS } from "../types";
import {
  cx,
  isOrchestratorName,
  sortByCreatedAtDesc,
} from "../utils";
import { StatusDot } from "./ui";

interface Position {
  x: number;
  y: number;
}

interface GraphNode {
  id: string;
  name: string;
  role: string;
  busy: boolean;
  queued: number;
  orchestrator: boolean;
  candidate: boolean;
  position: Position;
}

const NODE_WIDTH = 94;
const NODE_HEIGHT = 62;

function nodePositions(count: number): Position[] {
  if (count <= 1) {
    return [{ x: 180, y: 232 }];
  }
  if (count === 2) {
    return [
      { x: 92, y: 230 },
      { x: 268, y: 230 },
    ];
  }
  if (count === 3) {
    return [
      { x: 56, y: 228 },
      { x: 180, y: 228 },
      { x: 304, y: 228 },
    ];
  }
  if (count === 4) {
    return [
      { x: 88, y: 202 },
      { x: 272, y: 202 },
      { x: 88, y: 316 },
      { x: 272, y: 316 },
    ];
  }
  return Array.from({ length: count }, (_, index) => {
    const row = Math.floor(index / 3);
    const rowSize = Math.min(3, count - row * 3);
    const columns = rowSize === 1 ? [180] : rowSize === 2 ? [116, 244] : [52, 180, 308];
    return { x: columns[index % 3], y: 202 + row * 114 };
  });
}

function handoffStroke(status: Handoff["status"]): string {
  switch (status) {
    case "needs_confirmation":
      return "#d58a23";
    case "failed":
    case "cancelled":
      return "#c45b5b";
    case "completed":
      return "#a6a7b2";
    default:
      return "#8064e8";
  }
}

export function CollaborationGraph({
  agents,
  sessions,
  handoffs,
  libraryAgents,
  selectedAgentId,
  selectedHandoffId,
  onSelectAgent,
  onSelectHandoff,
}: {
  agents: ProjectAgent[];
  sessions: Session[];
  handoffs: Handoff[];
  libraryAgents: LibraryAgent[];
  selectedAgentId: string | null;
  selectedHandoffId: string | null;
  onSelectAgent: (agentId: string) => void;
  onSelectHandoff: (handoffId: string) => void;
}) {
  const orchestrator = agents.find((agent) =>
    isOrchestratorName(agent.name, agent.role),
  );
  const workers = agents.filter((agent) => agent.id !== orchestrator?.id);
  const missingTargets = handoffs
    .filter(
      (handoff) =>
        handoff.status === "needs_confirmation" &&
        !agents.some((agent) => agent.id === handoff.target_agent_id),
    )
    .filter(
      (handoff, index, all) =>
        all.findIndex(
          (item) => item.target_agent_id === handoff.target_agent_id,
        ) === index,
    );

  const workerPositions = nodePositions(workers.length + missingTargets.length);
  const nodes: GraphNode[] = workers.map((agent, index) => {
    const agentSessions = sessions.filter(
      (session) => session.agent_id === agent.id,
    );
    return {
      id: agent.id,
      name: agent.name,
      role: agent.role,
      busy: agent.running || agentSessions.some((session) => session.running),
      queued: agentSessions.reduce(
        (total, session) => total + session.queued,
        0,
      ),
      orchestrator: false,
      candidate: false,
      position: workerPositions[index] ?? { x: 180, y: 330 },
    };
  });

  missingTargets.forEach((handoff, index) => {
    const libraryAgent = libraryAgents.find(
      (agent) => agent.id === handoff.target_agent_id,
    );
    nodes.push({
      id: handoff.target_agent_id,
      name: libraryAgent?.name ?? "待确认成员",
      role: libraryAgent?.role ?? "需要加入项目",
      busy: false,
      queued: 0,
      orchestrator: false,
      candidate: true,
      position:
        workerPositions[workers.length + index] ?? { x: 180, y: 330 },
    });
  });

  if (orchestrator) {
    const orchestratorSessions = sessions.filter(
      (session) => session.agent_id === orchestrator.id,
    );
    nodes.unshift({
      id: orchestrator.id,
      name: orchestrator.name,
      role: orchestrator.role,
      busy:
        orchestrator.running ||
        orchestratorSessions.some(
          (session) => session.running || session.queued > 0,
        ),
      queued: orchestratorSessions.reduce(
        (total, session) => total + session.queued,
        0,
      ),
      orchestrator: true,
      candidate: false,
      position: { x: 180, y: 80 },
    });
  }

  const nodeMap = new Map(nodes.map((node) => [node.id, node]));
  const graphHeight = Math.max(374, ...nodes.map((node) => node.position.y + NODE_HEIGHT / 2 + 20));
  const visibleHandoffs = sortByCreatedAtDesc(handoffs).slice(0, 10);
  if (nodes.length === 0) {
    return (
      <div className="graph-empty">
        <Network size={24} />
        <strong>还没有成员</strong>
        <p>从智能体库添加成员后，这里会显示协作关系。</p>
      </div>
    );
  }

  return (
    <div className="collaboration-graph">
      <div className="graph-canvas" style={{ height: graphHeight }}>
        <svg
          className="graph-edges"
          viewBox={`0 0 360 ${graphHeight}`}
          aria-hidden="true"
        >
          {orchestrator
            ? workers.map((worker) => {
                const from = nodeMap.get(orchestrator.id)?.position;
                const to = nodeMap.get(worker.id)?.position;
                if (!from || !to) {
                  return null;
                }
                return (
                  <path
                    key={worker.id}
                    className="configured-edge"
                    d={curvePath(from, to, 0)}
                  />
                );
              })
            : null}

          {visibleHandoffs.map((handoff, index) => {
            const source = nodeMap.get(handoff.source_agent_id)?.position;
            const target = nodeMap.get(handoff.target_agent_id)?.position;
            if (!source || !target) {
              return null;
            }
            return (
              <path
                key={handoff.id}
                className={cx(
                  "handoff-edge",
                  selectedHandoffId === handoff.id && "is-selected",
                  `handoff-edge--${handoff.status}`,
                )}
                d={curvePath(source, target, (index % 3) * 12 - 12)}
                stroke={handoffStroke(handoff.status)}
                markerEnd="url(#handoff-arrow)"
              />
            );
          })}
          <defs>
            <marker
              id="handoff-arrow"
              markerWidth="7"
              markerHeight="7"
              refX="6"
              refY="3.5"
              orient="auto"
            >
              <path d="M0,0 L7,3.5 L0,7 Z" fill="currentColor" />
            </marker>
          </defs>
        </svg>

        {nodes.map((node) => (
          <button
            key={node.id}
            type="button"
            className={cx(
              "graph-node",
              node.orchestrator && "graph-node--orchestrator",
              node.candidate && "graph-node--candidate",
              node.busy && "is-busy",
              selectedAgentId === node.id && "is-selected",
            )}
            style={{
              left: `${(node.position.x / 360) * 100}%`,
              top: node.position.y,
              width: NODE_WIDTH,
              minHeight: NODE_HEIGHT,
            }}
            aria-label={node.candidate ? `确认加入 ${node.name}` : `查看 ${node.name} 配置`}
            onClick={() => {
              if (node.candidate) {
                const handoff = missingTargets.find(
                  (item) => item.target_agent_id === node.id,
                );
                if (handoff) {
                  onSelectHandoff(handoff.id);
                }
              } else {
                onSelectAgent(node.id);
              }
            }}
          >
            <span className="graph-node__icon">
              {node.candidate ? (
                <CircleAlert size={15} />
              ) : (
                <Bot size={15} />
              )}
            </span>
            <strong>{node.name}</strong>
            <span className={cx("graph-node__state", node.busy && "is-busy")}>
              <StatusDot
                tone={node.busy ? "active" : node.candidate ? "waiting" : "idle"}
              />
              {node.candidate
                ? "待确认"
                : node.busy
                  ? node.queued > 0
                    ? `执行中 · ${node.queued} 排队`
                    : "执行中"
                  : "空闲"}
            </span>
          </button>
        ))}

        {visibleHandoffs.map((handoff, index) => {
          const source = nodeMap.get(handoff.source_agent_id)?.position;
          const target = nodeMap.get(handoff.target_agent_id)?.position;
          if (!source || !target) {
            return null;
          }
          const midpoint = {
            x: (source.x + target.x) / 2 + ((index % 3) * 12 - 12) / 2,
            y: (source.y + target.y) / 2,
          };
          return (
            <button
              key={handoff.id}
              type="button"
              className={cx(
                "handoff-edge-hit",
                `handoff-edge-hit--${handoff.status}`,
                selectedHandoffId === handoff.id && "is-selected",
              )}
              style={{
                left: `${(midpoint.x / 360) * 100}%`,
                top: midpoint.y,
              }}
              aria-label={`查看 ${sourceLabel(handoff, agents, libraryAgents)} 的交接记录`}
              onClick={() => onSelectHandoff(handoff.id)}
            />
          );
        })}
      </div>

      <div className="graph-legend" aria-label="图谱图例">
        <span>
          <i className="legend-line legend-line--configured" />
          配置路径
        </span>
        <span>
          <i className="legend-line legend-line--active" />
          实际交接
        </span>
        <span>
          <i className="legend-line legend-line--waiting" />
          待确认
        </span>
      </div>

      {missingTargets.length > 0 ? (
        <div className="graph-warning">
          <CircleAlert size={16} />
          <span>
            {missingTargets.length} 项补人请求等待你的决定。上方虚线节点尚未加入项目。
          </span>
        </div>
      ) : null}

      {handoffs.length > 0 ? (
        <div className="graph-handoff-list">
          <div className="inspector-section-heading">
            <span>最近交接</span>
            <small>{handoffs.length} 项</small>
          </div>
          {visibleHandoffs.slice(0, 5).map((handoff) => (
            <button
              key={handoff.id}
              type="button"
              className={cx(
                "handoff-list-item",
                selectedHandoffId === handoff.id && "is-selected",
              )}
              onClick={() => onSelectHandoff(handoff.id)}
            >
              <span className={`handoff-marker handoff-marker--${handoff.status}`} />
              <span>
                <strong>{handoff.reason || handoff.stage || "交接"}</strong>
                <small>
                  {sourceLabel(handoff, agents, libraryAgents)}
                  {" → "}
                  {targetLabel(handoff, agents, libraryAgents)}
                </small>
              </span>
              <span className={`status-pill status-pill--${handoff.status}`}>
                {HANDOFF_STATUS_LABELS[handoff.status]}
              </span>
            </button>
          ))}
        </div>
      ) : (
        <p className="graph-no-handoffs">还没有交接记录，发起协作后会显示在这里。</p>
      )}
    </div>
  );
}

function curvePath(source: Position, target: Position, bend: number): string {
  const controlX = (source.x + target.x) / 2 + bend;
  const controlY = (source.y + target.y) / 2;
  return `M ${source.x} ${source.y} Q ${controlX} ${controlY} ${target.x} ${target.y}`;
}

function sourceLabel(
  handoff: Handoff,
  agents: ProjectAgent[],
  libraryAgents: LibraryAgent[],
): string {
  return (
    agents.find((agent) => agent.id === handoff.source_agent_id)?.name ??
    libraryAgents.find((agent) => agent.id === handoff.source_agent_id)?.name ??
    "来源智能体"
  );
}

function targetLabel(
  handoff: Handoff,
  agents: ProjectAgent[],
  libraryAgents: LibraryAgent[],
): string {
  return (
    agents.find((agent) => agent.id === handoff.target_agent_id)?.name ??
    libraryAgents.find((agent) => agent.id === handoff.target_agent_id)?.name ??
    "待确认成员"
  );
}

export function graphTargetName(
  handoff: Handoff,
  agents: ProjectAgent[],
  libraryAgents: LibraryAgent[],
): string {
  return targetLabel(handoff, agents, libraryAgents);
}

export function graphSourceName(
  handoff: Handoff,
  agents: ProjectAgent[],
  libraryAgents: LibraryAgent[],
): string {
  return sourceLabel(handoff, agents, libraryAgents);
}
