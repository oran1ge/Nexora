import {
  Bot,
  CheckCircle2,
  ChevronDown,
  Layers3,
  PencilLine,
  Save,
  Trash2,
  XCircle,
} from "lucide-react";
import {
  type FormEvent,
  useEffect,
  useMemo,
  useState,
} from "react";
import type {
  AgentModelOptions,
  LibraryData,
  LibraryDraft,
  LibraryDraftKind,
  LibraryDraftStatus,
  Plugin,
  WorkspaceModel,
} from "../types";
import {
  ORCHESTRATOR_ONLY_TOOL_IDS,
  cx,
  isOrchestratorName,
  pluginDisplayName,
  reasoningLabel,
} from "../utils";
import { AgentModelFields, modelOptionChanges, readModelOptions, thinkingModeLabel } from "./ModelOptionsFields";
import {
  CheckLine,
  Field,
  InlineNotice,
  Spinner,
} from "./ui";

type DraftAction = "save" | "discard";

interface LibraryDraftListProps {
  drafts: LibraryDraft[];
  sessionId: string;
  library: LibraryData;
  workspaceModel: WorkspaceModel;
  onDecide: (
    sessionId: string,
    draftId: string,
    action: DraftAction,
    payload?: Record<string, unknown>,
  ) => Promise<LibraryDraft>;
}

interface AgentDraftForm extends AgentModelOptions {
  name: string;
  role: string;
  instruction: string;
  model: string;
  skill_ids: string[];
  mcp_ids: string[];
  tool_ids: string[];
  reasoning: string;
  subagents_enabled: boolean;
}

interface CombinationDraftForm {
  name: string;
  agent_ids: string[];
}

const KIND_LABELS: Record<LibraryDraftKind, string> = {
  create_agent: "新建智能体",
  update_agent: "更新智能体",
  create_combination: "新建组合",
};

const STATUS_LABELS: Record<LibraryDraftStatus, string> = {
  pending: "待确认",
  applied: "已保存到库",
  discarded: "已忽略",
};

function isRecord(value: unknown): value is Record<string, unknown> {
  return Boolean(value) && typeof value === "object" && !Array.isArray(value);
}

function stringValue(
  value: Record<string, unknown>,
  key: string,
  fallback = "",
): string {
  return typeof value[key] === "string" ? value[key] : fallback;
}

function booleanValue(
  value: Record<string, unknown>,
  key: string,
  fallback: boolean,
): boolean {
  return typeof value[key] === "boolean" ? value[key] : fallback;
}

function stringArrayValue(
  value: Record<string, unknown>,
  key: string,
): string[] {
  const candidate = value[key];
  return Array.isArray(candidate)
    ? candidate.filter((item): item is string => typeof item === "string")
    : [];
}

function rawModel(value: Record<string, unknown>): string {
  if (typeof value.configured_model === "string") {
    return value.configured_model;
  }
  return stringValue(value, "model");
}

function effectiveAgentRecord(draft: LibraryDraft): Record<string, unknown> {
  return draft.kind === "update_agent" && draft.before
    ? { ...draft.before, ...draft.payload }
    : draft.payload;
}

function proposedModel(draft: LibraryDraft): string {
  if (
    draft.kind === "update_agent" &&
    typeof draft.payload.model === "string"
  ) {
    return draft.payload.model;
  }
  return rawModel(effectiveAgentRecord(draft));
}

function agentFormFromDraft(draft: LibraryDraft): AgentDraftForm {
  const value = effectiveAgentRecord(draft);
  return {
    ...readModelOptions(value),
    name: stringValue(value, "name"),
    role: stringValue(value, "role"),
    instruction: stringValue(value, "instruction"),
    model: proposedModel(draft),
    skill_ids: stringArrayValue(value, "skill_ids"),
    mcp_ids: stringArrayValue(value, "mcp_ids"),
    tool_ids: stringArrayValue(value, "tool_ids"),
    reasoning: stringValue(value, "reasoning", "medium"),
    subagents_enabled: booleanValue(
      value,
      "subagents_enabled",
      draft.kind === "create_agent",
    ),
  };
}

function combinationFormFromDraft(draft: LibraryDraft): CombinationDraftForm {
  const value =
    draft.kind === "create_combination" && draft.before
      ? { ...draft.before, ...draft.payload }
      : draft.payload;
  return {
    name: stringValue(value, "name"),
    agent_ids: stringArrayValue(value, "agent_ids"),
  };
}

function toggleId(ids: string[], id: string, checked: boolean): string[] {
  if (checked) {
    return ids.includes(id) ? ids : [...ids, id];
  }
  return ids.filter((value) => value !== id);
}

function sameIds(left: string[], right: string[]): boolean {
  if (left.length !== right.length) {
    return false;
  }
  const values = new Set(right);
  return left.every((value) => values.has(value));
}

function pluginNames(ids: string[], library: LibraryData): string {
  if (ids.length === 0) {
    return "未启用";
  }
  return ids
    .map((id) => {
      const plugin = library.plugins.find((item) => item.id === id);
      return plugin ? pluginDisplayName(plugin) : id;
    })
    .join("、");
}

function diffValue(
  key: keyof AgentDraftForm,
  value: Record<string, unknown>,
  library: LibraryData,
): string {
  if (key === "model") {
    return rawModel(value) || "工作区默认";
  }
  if (key === "reasoning") {
    return reasoningLabel(stringValue(value, key, "default"));
  }
  if (key === "thinking_mode") {
    return thinkingModeLabel(readModelOptions(value).thinking_mode);
  }
  if (key === "max_output_tokens" || key === "request_timeout_seconds") {
    const number = readModelOptions(value)[key];
    return number === null ? "工作区默认" : `${number}${key === "request_timeout_seconds" ? " 秒" : ""}`;
  }
  if (key === "subagents_enabled") {
    return booleanValue(value, key, false) ? "已启用" : "已关闭";
  }
  if (key === "skill_ids" || key === "mcp_ids" || key === "tool_ids") {
    return pluginNames(stringArrayValue(value, key), library);
  }
  return stringValue(value, key) || "未填写";
}

function differingAgentFields(
  draft: LibraryDraft,
  library: LibraryData,
): Array<{ key: keyof AgentDraftForm; label: string; before: string; after: string }> {
  if (draft.kind !== "update_agent" || !draft.before) {
    return [];
  }
  const labels: Array<{ key: keyof AgentDraftForm; label: string }> = [
    { key: "instruction", label: "系统提示词" },
    { key: "model", label: "模型 ID" },
    { key: "reasoning", label: "思考等级" },
    { key: "thinking_mode", label: "思考模式" },
    { key: "max_output_tokens", label: "输出 token 上限" },
    { key: "request_timeout_seconds", label: "请求超时" },
    { key: "subagents_enabled", label: "子代理" },
    { key: "skill_ids", label: "Skills" },
    { key: "mcp_ids", label: "MCP" },
    { key: "tool_ids", label: "工具" },
  ];
  const proposed = { ...draft.before, ...draft.payload };
  if (draft.kind === "update_agent") {
    proposed.configured_model = proposedModel(draft);
  }
  return labels.flatMap(({ key, label }) => {
    const before = diffValue(key, draft.before ?? {}, library);
    const after = diffValue(key, proposed, library);
    if (before === after) {
      return [];
    }
    if (
      (key === "skill_ids" || key === "mcp_ids" || key === "tool_ids") &&
      sameIds(
        stringArrayValue(draft.before ?? {}, key),
        stringArrayValue(proposed, key),
      )
    ) {
      return [];
    }
    return [{ key, label, before, after }];
  });
}

function pluginChoices(
  library: LibraryData,
  kind: Plugin["kind"],
  selectedIds: string[],
  includeAllTools: boolean,
): Array<Pick<Plugin, "id" | "name" | "description">> {
  const known = library.plugins.filter(
    (plugin) =>
      plugin.kind === kind &&
      (kind !== "tool" ||
        includeAllTools ||
        !ORCHESTRATOR_ONLY_TOOL_IDS.has(plugin.id)),
  );
  const catalogIds = new Set(
    library.plugins
      .filter((plugin) => plugin.kind === kind)
      .map((plugin) => plugin.id),
  );
  const missing = selectedIds
    .filter((id) => !catalogIds.has(id))
    .map((id) => ({
      id,
      name: id,
      description: "当前智能体已保留此项；库目录中未找到同名条目。",
    }));
  return [...known, ...missing];
}

function buildAgentPayload(
  draft: LibraryDraft,
  form: AgentDraftForm,
): Record<string, unknown> {
  const payload: Record<string, unknown> = {
    ...draft.payload,
    ...modelOptionChanges(effectiveAgentRecord(draft), form),
    instruction: form.instruction.trim(),
    model: form.model.trim(),
    skill_ids: form.skill_ids,
    mcp_ids: form.mcp_ids,
    tool_ids: form.tool_ids,
    reasoning: form.reasoning,
    subagents_enabled: form.subagents_enabled,
  };
  if (draft.kind === "create_agent") {
    payload.name = form.name.trim();
    payload.role = form.role.trim();
  }
  if ("configured_model" in payload) {
    payload.configured_model = form.model.trim();
  }
  return payload;
}

function DraftStatus({
  status,
  pending,
}: {
  status: LibraryDraftStatus;
  pending: boolean;
}) {
  return (
    <span
      className={cx(
        "library-draft__status",
        `library-draft__status--${status}`,
      )}
      aria-live="polite"
    >
      {pending ? (
        <Spinner size={12} />
      ) : status === "applied" ? (
        <CheckCircle2 size={13} />
      ) : status === "discarded" ? (
        <XCircle size={13} />
      ) : null}
      {STATUS_LABELS[status]}
    </span>
  );
}

export function LibraryDraftList({
  drafts,
  sessionId,
  library,
  workspaceModel,
  onDecide,
}: LibraryDraftListProps) {
  return (
    <div className="library-draft-list" aria-label="库变更建议">
      {drafts.map((draft) => (
        <LibraryDraftCard
          key={draft.id}
          draft={draft}
          sessionId={sessionId}
          library={library}
          workspaceModel={workspaceModel}
          onDecide={onDecide}
        />
      ))}
    </div>
  );
}

function LibraryDraftCard({
  draft,
  sessionId,
  library,
  workspaceModel,
  onDecide,
}: {
  draft: LibraryDraft;
  sessionId: string;
  library: LibraryData;
  workspaceModel: WorkspaceModel;
  onDecide: LibraryDraftListProps["onDecide"];
}) {
  const initialAgent = useMemo(() => agentFormFromDraft(draft), [draft]);
  const initialCombination = useMemo(
    () => combinationFormFromDraft(draft),
    [draft],
  );
  const [expanded, setExpanded] = useState(false);
  const [agentForm, setAgentForm] = useState(initialAgent);
  const [combinationForm, setCombinationForm] = useState(initialCombination);
  const [status, setStatus] = useState(draft.status);
  const [pendingAction, setPendingAction] = useState<DraftAction | null>(null);
  const [error, setError] = useState<string | null>(null);
  const differences = useMemo(
    () => differingAgentFields(draft, library),
    [draft, library],
  );

  useEffect(() => {
    setAgentForm(initialAgent);
    setCombinationForm(initialCombination);
    setStatus(draft.status);
    setError(null);
    setExpanded(false);
  }, [draft.id, draft.status, initialAgent, initialCombination]);

  const includesAllTools =
    isOrchestratorName(agentForm.name, agentForm.role) ||
    draft.target_agent_id === "orchestrator";
  const skills = pluginChoices(library, "skill", agentForm.skill_ids, true);
  const mcps = pluginChoices(library, "mcp", agentForm.mcp_ids, true);
  const tools = pluginChoices(
    library,
    "tool",
    agentForm.tool_ids,
    includesAllTools,
  );
  const retainedRestrictedTools = includesAllTools
    ? []
    : agentForm.tool_ids.filter((id) => ORCHESTRATOR_ONLY_TOOL_IDS.has(id));
  const agentChoices = Array.from(
    new Map(
      [
        ...library.agents.map((agent) => ({
          id: agent.id,
          name: agent.name,
          role: agent.role,
        })),
        ...combinationForm.agent_ids
          .filter(
            (id) => !library.agents.some((agent) => agent.id === id),
          )
          .map((id) => ({
            id,
            name: id,
            role: "当前组合中已保留",
          })),
      ].map((agent) => [agent.id, agent]),
    ).values(),
  );

  const valid =
    draft.kind === "create_combination"
      ? combinationForm.name.trim().length > 0 &&
        combinationForm.agent_ids.length > 0
      : draft.kind === "create_agent"
        ? agentForm.instruction.trim().length > 0 &&
          agentForm.name.trim().length > 0 &&
          agentForm.role.trim().length > 0
        : agentForm.instruction.trim().length > 0;

  const save = async () => {
    if (pendingAction || !valid) {
      return;
    }
    setPendingAction("save");
    setError(null);
    try {
      const payload =
        draft.kind === "create_combination"
          ? {
              ...draft.payload,
              name: combinationForm.name.trim(),
              agent_ids: combinationForm.agent_ids,
            }
          : buildAgentPayload(draft, agentForm);
      const updated = await onDecide(sessionId, draft.id, "save", payload);
      setStatus(updated.status);
      setExpanded(false);
    } catch (requestError) {
      setError(
        requestError instanceof Error && requestError.message
          ? requestError.message
          : "库变更未保存，请稍后重试。",
      );
    } finally {
      setPendingAction(null);
    }
  };

  const decide = (event: FormEvent) => {
    event.preventDefault();
    void save();
  };

  const discard = async () => {
    if (pendingAction) {
      return;
    }
    setPendingAction("discard");
    setError(null);
    try {
      const updated = await onDecide(sessionId, draft.id, "discard");
      setStatus(updated.status);
      setExpanded(false);
    } catch (requestError) {
      setError(
        requestError instanceof Error && requestError.message
          ? requestError.message
          : "建议未忽略，请稍后重试。",
      );
    } finally {
      setPendingAction(null);
    }
  };

  return (
    <section
      className={cx(
        "library-draft",
        `library-draft--${status}`,
        !isRecord(draft.payload) && "library-draft--invalid",
      )}
      aria-label={`${KIND_LABELS[draft.kind]}建议：${draft.title}`}
    >
      <div className="library-draft__heading">
        <span className="library-draft__icon" aria-hidden="true">
          {draft.kind === "create_combination" ? (
            <Layers3 size={16} />
          ) : (
            <Bot size={16} />
          )}
        </span>
        <span className="library-draft__title">
          <small>{KIND_LABELS[draft.kind]}</small>
          <strong>{draft.title || KIND_LABELS[draft.kind]}</strong>
        </span>
        <DraftStatus status={status} pending={pendingAction !== null} />
      </div>

      {status === "pending" ? (
        <>
          <p className="library-draft__summary">
            {draft.kind === "update_agent"
              ? "以下变更只会写入共享智能体库；项目实例配置不会自动覆盖。"
              : draft.kind === "create_agent"
                ? "确认后，这个角色会加入智能体库，可继续用于项目或组合。"
                : "确认后，这个组合会加入智能体库，创建项目时可直接套用。"}
          </p>

          <button
            type="button"
            className="library-draft__review-toggle"
            aria-expanded={expanded}
            onClick={() => setExpanded((current) => !current)}
          >
            <PencilLine size={14} />
            {expanded ? "收起提议" : "查看并编辑提议"}
            <ChevronDown
              size={14}
              className={cx("chevron", expanded && "chevron--open")}
            />
          </button>

          {expanded ? (
            <div className="library-draft__editor">
              {draft.kind === "update_agent" && differences.length > 0 ? (
                <div className="library-draft__diff">
                  <div className="library-draft__diff-heading">
                    <span>当前配置</span>
                    <span>建议配置</span>
                  </div>
                  {differences.map((difference) => (
                    <div
                      key={difference.key}
                      className="library-draft__diff-row"
                    >
                      <strong>{difference.label}</strong>
                      <span>{difference.before}</span>
                      <span>{difference.after}</span>
                    </div>
                  ))}
                </div>
              ) : null}

              {draft.kind === "create_combination" ? (
                <form className="draft-editor" onSubmit={decide}>
                  <Field label="组合名称">
                    <input
                      value={combinationForm.name}
                      placeholder="例如 日常研究与写作"
                      onChange={(event) =>
                        setCombinationForm((current) => ({
                          ...current,
                          name: event.target.value,
                        }))
                      }
                    />
                  </Field>
                  <div className="draft-editor__choices">
                    {agentChoices.map((agent) => (
                      <CheckLine
                        key={agent.id}
                        checked={combinationForm.agent_ids.includes(agent.id)}
                        label={agent.name}
                        description={agent.role}
                        disabled={pendingAction !== null}
                        onChange={(checked) =>
                          setCombinationForm((current) => ({
                            ...current,
                            agent_ids: toggleId(
                              current.agent_ids,
                              agent.id,
                              checked,
                            ),
                          }))
                        }
                      />
                    ))}
                  </div>
                  <DraftActions
                    pendingAction={pendingAction}
                    valid={valid}
                    onDiscard={() => {
                      void discard();
                    }}
                  />
                </form>
              ) : (
                <form className="draft-editor" onSubmit={decide}>
                  {draft.kind === "create_agent" ? (
                    <div className="field-grid">
                      <Field label="名称">
                        <input
                          value={agentForm.name}
                          placeholder="例如 每日研究助手"
                          onChange={(event) =>
                            setAgentForm((current) => ({
                              ...current,
                              name: event.target.value,
                            }))
                          }
                        />
                      </Field>
                      <Field label="角色">
                        <input
                          value={agentForm.role}
                          placeholder="例如 资料整理"
                          onChange={(event) =>
                            setAgentForm((current) => ({
                              ...current,
                              role: event.target.value,
                            }))
                          }
                        />
                      </Field>
                    </div>
                  ) : (
                    <div className="library-draft__target">
                      <strong>{agentForm.name || "当前智能体"}</strong>
                      <span>{agentForm.role || draft.target_agent_id}</span>
                    </div>
                  )}

                  <Field label="系统提示词">
                    <textarea
                      value={agentForm.instruction}
                      rows={4}
                      placeholder="说明这个角色负责什么、如何给出结论。"
                      onChange={(event) =>
                        setAgentForm((current) => ({
                          ...current,
                          instruction: event.target.value,
                        }))
                      }
                    />
                  </Field>
                  <AgentModelFields
                    workspaceModel={workspaceModel}
                    model={agentForm.model}
                    value={agentForm}
                    disabled={pendingAction !== null}
                    onModelChange={(model) => setAgentForm((current) => ({ ...current, model }))}
                    onOptionsChange={(changes) => setAgentForm((current) => ({ ...current, ...changes }))}
                  />
                  <CheckLine
                    checked={agentForm.subagents_enabled}
                    label="允许使用子代理"
                    description="子代理继承当前智能体配置，最多一层。"
                    disabled={pendingAction !== null}
                    onChange={(checked) =>
                      setAgentForm((current) => ({
                        ...current,
                        subagents_enabled: checked,
                      }))
                    }
                  />
                  <div className="draft-editor__capabilities">
                    <CapabilityChoices
                      title="Skills"
                      choices={skills}
                      selectedIds={agentForm.skill_ids}
                      disabled={pendingAction !== null}
                      onChange={(skillIds) =>
                        setAgentForm((current) => ({
                          ...current,
                          skill_ids: skillIds,
                        }))
                      }
                    />
                    <CapabilityChoices
                      title="MCP"
                      choices={mcps}
                      selectedIds={agentForm.mcp_ids}
                      disabled={pendingAction !== null}
                      onChange={(mcpIds) =>
                        setAgentForm((current) => ({
                          ...current,
                          mcp_ids: mcpIds,
                        }))
                      }
                    />
                    <CapabilityChoices
                      title="工具"
                      choices={tools}
                      selectedIds={agentForm.tool_ids}
                      disabled={pendingAction !== null}
                      onChange={(toolIds) =>
                        setAgentForm((current) => ({
                          ...current,
                          tool_ids: toolIds,
                        }))
                      }
                    />
                  </div>
                  {retainedRestrictedTools.length > 0 ? (
                    <p className="draft-editor__restriction">
                      已保留 {retainedRestrictedTools.length} 个调度专用工具选择。
                      调度专用工具只在调度智能体中显示和切换。
                    </p>
                  ) : null}
                  <DraftActions
                    pendingAction={pendingAction}
                    valid={valid}
                    onDiscard={() => {
                      void discard();
                    }}
                  />
                </form>
              )}
            </div>
          ) : null}

          {!expanded ? (
            <div className="library-draft__actions">
              <button
                type="button"
                className="secondary-button library-draft__discard"
                disabled={pendingAction !== null}
                onClick={() => {
                  void discard();
                }}
              >
                {pendingAction === "discard" ? (
                  <Spinner size={13} />
                ) : (
                  <Trash2 size={14} />
                )}
                忽略
              </button>
              <button
                type="button"
                className="primary-button"
                disabled={pendingAction !== null || !valid}
                onClick={() => {
                  void save();
                }}
              >
                {pendingAction === "save" ? (
                  <Spinner size={13} />
                ) : (
                  <Save size={14} />
                )}
                保存到库
              </button>
            </div>
          ) : null}
          {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
        </>
      ) : (
        <div className="library-draft__resolved" aria-live="polite">
          {status === "applied" ? (
            <span>已按当前提议写入共享库。</span>
          ) : (
            <span>这条提议未写入共享库。</span>
          )}
          {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
        </div>
      )}
    </section>
  );
}

function CapabilityChoices({
  title,
  choices,
  selectedIds,
  disabled,
  onChange,
}: {
  title: string;
  choices: Array<Pick<Plugin, "id" | "name" | "description">>;
  selectedIds: string[];
  disabled: boolean;
  onChange: (ids: string[]) => void;
}) {
  return (
    <section>
      <div className="capability-heading">
        <span>{title}</span>
        <small>{selectedIds.length} 已启用</small>
      </div>
      {choices.length > 0 ? (
        choices.map((choice) => (
          <CheckLine
            key={choice.id}
            checked={selectedIds.includes(choice.id)}
            label={choice.name}
            description={choice.description}
            disabled={disabled}
            onChange={(checked) =>
              onChange(toggleId(selectedIds, choice.id, checked))
            }
          />
        ))
      ) : (
        <p className="draft-editor__empty">库内还没有可选项。</p>
      )}
    </section>
  );
}

function DraftActions({
  pendingAction,
  valid,
  onDiscard,
}: {
  pendingAction: DraftAction | null;
  valid: boolean;
  onDiscard: () => void;
}) {
  return (
    <div className="form-actions">
      <button
        type="button"
        className="secondary-button"
        disabled={pendingAction !== null}
        onClick={onDiscard}
      >
        {pendingAction === "discard" ? <Spinner size={13} /> : null}
        忽略建议
      </button>
      <button
        type="submit"
        className="primary-button"
        disabled={pendingAction !== null || !valid}
      >
        {pendingAction === "save" ? <Spinner size={13} /> : <Save size={14} />}
        保存到库
      </button>
    </div>
  );
}
