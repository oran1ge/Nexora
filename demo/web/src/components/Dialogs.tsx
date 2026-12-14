import {
  ArrowLeft,
  Bot,
  Check,
  ChevronRight,
  FolderOpen,
  FolderPlus,
  Plus,
  Save,
  Settings2,
  UsersRound,
  X,
} from "lucide-react";
import {
  type FormEvent,
  type ReactNode,
  useId,
  useMemo,
  useState,
} from "react";
import { pickProjectFolder } from "../api";
import type {
  AgentDraft,
  AgentModelOptions,
  Combination,
  DailyAgent,
  DailyAgentUpdate,
  LibraryAgent,
  LibraryData,
  ProjectAgent,
  ProjectAgentUpdate,
  Session,
  WorkspaceModel,
} from "../types";
import {
  cx,
  errorMessage,
  ORCHESTRATOR_ONLY_TOOL_IDS,
  splitModelId,
} from "../utils";
import { AgentModelFields, modelOptionChanges, readModelOptions } from "./ModelOptionsFields";
import {
  CheckLine,
  cleanFileRoots,
  Dialog,
  EmptyState,
  Field,
  FileRootsField,
  InlineNotice,
  Spinner,
  Tabs,
} from "./ui";
import "./agent-configuration-page.css";

export interface CreateProjectInput {
  name: string;
  agent_ids?: string[];
  combination_id?: string;
  workspace_path?: string | null;
}

function ProjectFolderField({
  value, onChange, picking, onPickingChange, pending,
}: {
  value: string;
  onChange: (value: string) => void;
  picking: boolean;
  onPickingChange: (picking: boolean) => void;
  pending: boolean;
}) {
  const [error, setError] = useState<string | null>(null);
  const pick = async () => {
    onPickingChange(true);
    setError(null);
    try {
      const { path } = await pickProjectFolder();
      if (path !== null) onChange(path);
    } catch (failure: unknown) {
      setError(errorMessage(failure));
    } finally {
      onPickingChange(false);
    }
  };

  return (
    <>
      <div className="project-folder-field">
        <Field label="工作文件夹" hint="可选">
          <input
            value={value}
            onChange={(event) => onChange(event.target.value)}
            placeholder="留空使用 Nexora 默认目录"
            spellCheck={false}
            disabled={pending || picking}
          />
        </Field>
        <button type="button" className="secondary-button" onClick={() => void pick()} disabled={pending || picking}>
          {picking ? <Spinner size={14} /> : <FolderOpen size={14} />}
          选择文件夹
        </button>
      </div>
      {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
    </>
  );
}

export function ProjectCreateDialog({
  library,
  initialCombinationId,
  onClose,
  onCreate,
}: {
  library: LibraryData;
  initialCombinationId?: string;
  onClose: () => void;
  onCreate: (input: CreateProjectInput) => Promise<boolean>;
}) {
  const [name, setName] = useState("");
  const [folder, setFolder] = useState("");
  const [picking, setPicking] = useState(false);
  const [mode, setMode] = useState<"combination" | "self">("combination");
  const [combinationId, setCombinationId] = useState(
    initialCombinationId ?? library.combinations[0]?.id ?? "",
  );
  const [agentIds, setAgentIds] = useState<string[]>([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selectedCombination = library.combinations.find(
    (combination) => combination.id === combinationId,
  );
  const valid =
    name.trim().length > 0 &&
    (mode === "combination"
      ? Boolean(combinationId)
      : agentIds.length > 0);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!valid || pending || picking) {
      return;
    }
    setPending(true);
    setError(null);
    const created = await onCreate({
      name: name.trim(),
      workspace_path: folder.trim() ? folder : null,
      ...(mode === "combination"
        ? { combination_id: combinationId }
        : { agent_ids: agentIds }),
    });
    setPending(false);
    if (!created) {
      setError("项目未创建，请检查表单输入。");
    }
  };

  return (
    <Dialog
      title="创建项目"
      description="项目独立保存成员、会话与产物。调度 Agent 会自动加入。"
      onClose={() => { if (!pending && !picking) onClose(); }}
      size="large"
      footer={
        <>
          <button type="button" className="secondary-button" onClick={onClose} disabled={pending || picking}>
            取消
          </button>
          <button
            type="submit"
            form="create-project-form"
            className="primary-button"
            disabled={!valid || pending || picking}
          >
            {pending ? <Spinner size={14} /> : <FolderPlus size={15} />}
            创建项目
          </button>
        </>
      }
    >
      <form id="create-project-form" onSubmit={submit}>
        <Field label="项目名称">
          <input
            value={name}
            autoFocus
            maxLength={80}
            placeholder="例如 登录体验改造"
            onChange={(event) => setName(event.target.value)}
          />
        </Field>
        <ProjectFolderField
          value={folder}
          onChange={setFolder}
          picking={picking}
          onPickingChange={setPicking}
          pending={pending}
        />

        <Tabs
          className="dialog-tabs"
          value={mode}
          onChange={setMode}
          items={[
            { value: "combination", label: "现成组合" },
            { value: "self", label: "自选成员" },
          ]}
        />

        {mode === "combination" ? (
          <div className="selection-list">
            {library.combinations.length > 0 ? (
              library.combinations.map((combination) => (
                <label
                  key={combination.id}
                  className={cx(
                    "selection-card",
                    combinationId === combination.id && "is-selected",
                  )}
                >
                  <input
                    type="radio"
                    name="combination"
                    value={combination.id}
                    checked={combinationId === combination.id}
                    onChange={() => setCombinationId(combination.id)}
                  />
                  <span className="selection-check" aria-hidden="true">
                    {combinationId === combination.id ? (
                      <Check size={13} />
                    ) : null}
                  </span>
                  <span>
                    <strong>{combination.name}</strong>
                    <small>{combination.description || "智能体组合"}</small>
                    <span className="member-inline">
                      {combination.agent_ids
                        .map(
                          (id) =>
                            library.agents.find((agent) => agent.id === id)
                              ?.name ?? id,
                        )
                        .join(" · ") || "未配置成员"}
                    </span>
                  </span>
                </label>
              ))
            ) : (
              <EmptyState
                compact
                icon={<UsersRound size={21} />}
                title="还没有现成组合"
                description="切换到自选成员，或先在智能体库创建组合。"
              />
            )}
          </div>
        ) : (
          <div className="selection-list selection-list--compact">
            {library.agents.length > 0 ? (
              library.agents.map((agent) => {
                const checked = agentIds.includes(agent.id);
                return (
                  <CheckLine
                    key={agent.id}
                    checked={checked}
                    label={agent.name}
                    description={`${agent.role} · ${splitModelId(agent.model).modelName}`}
                    onChange={(nextChecked) => {
                      setAgentIds((current) =>
                        nextChecked
                          ? [...new Set([...current, agent.id])]
                          : current.filter((id) => id !== agent.id),
                      );
                    }}
                  />
                );
              })
            ) : (
              <EmptyState
                compact
                icon={<Bot size={21} />}
                title="智能体库为空"
                description="先在智能体库创建角色，再回到这里选配项目成员。"
              />
            )}
          </div>
        )}

        <div className="member-preview">
          <span className="member-preview__icon">
            <Bot size={15} />
          </span>
          <span>
            <strong>调度 Agent</strong>
            <small>由 Nexora 自动加入，负责项目协作</small>
          </span>
          {mode === "combination" ? (
            <span className="preview-count">
              {selectedCombination?.agent_ids.length ?? 0} 位成员
            </span>
          ) : (
            <span className="preview-count">{agentIds.length} 位成员</span>
          )}
        </div>
        {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
      </form>
    </Dialog>
  );
}

export function SessionDeleteDialog({
  session, stopsCollaboration, onClose, onDelete,
}: {
  session: Session;
  stopsCollaboration: boolean;
  onClose: () => void;
  onDelete: (session: Session) => Promise<void>;
}) {
  const stoppedWork = stopsCollaboration ? "这条会话负责的协作也会停止。" : "此会话中的待处理任务会停止。";
  const history = session.project_id
    ? "已有的协作记录会标记这条会话已删除，仍可从交接中查看交付产物。"
    : "会话生成的本机文件会保留。";
  return (
    <ConfirmActionDialog
      title="删除会话"
      description={`将「${session.title}」从会话列表移除。`}
      note={stoppedWork + history}
      confirmLabel="确认删除"
      danger
      onClose={onClose}
      onConfirm={() => onDelete(session)}
    />
  );
}

export function ConfirmActionDialog({
  title, description, note, confirmLabel, danger = false, onClose, onConfirm,
}: {
  title: string;
  description: string;
  note: string;
  confirmLabel: string;
  danger?: boolean;
  onClose: () => void;
  onConfirm: () => Promise<void>;
}) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const confirm = async () => {
    if (pending) return;
    setPending(true);
    setError(null);
    try {
      await onConfirm();
    } catch (failure: unknown) {
      setError(errorMessage(failure));
    } finally {
      setPending(false);
    }
  };

  return (
    <Dialog
      title={title}
      description={description}
      onClose={() => { if (!pending) onClose(); }}
      footer={
        <>
          <button type="button" className="secondary-button" onClick={onClose} disabled={pending}>取消</button>
          <button
            type="button"
            className={cx("primary-button", danger && "primary-button--danger")}
            onClick={() => void confirm()}
            disabled={pending}
          >
            {pending ? <Spinner size={14} /> : null}
            {confirmLabel}
          </button>
        </>
      }
    >
      <p className="confirm-action-note">{note}</p>
      {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
    </Dialog>
  );
}

export function AddMemberDialog({
  projectName,
  agents,
  library,
  onClose,
  onAdd,
}: {
  projectName: string;
  agents: ProjectAgent[];
  library: LibraryData;
  onClose: () => void;
  onAdd: (agentId: string) => Promise<boolean>;
}) {
  const available = library.agents.filter(
    (agent) => !agents.some((projectAgent) => projectAgent.id === agent.id),
  );
  const [agentId, setAgentId] = useState(available[0]?.id ?? "");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!agentId || pending) {
      return;
    }
    setPending(true);
    const added = await onAdd(agentId);
    setPending(false);
    if (!added) {
      setError("成员未加入，请稍后重试。");
    }
  };

  return (
    <Dialog
      title="添加项目成员"
      description={`从智能体库加入 ${projectName}。成员会长期保留在项目中。`}
      onClose={onClose}
      size="medium"
      footer={
        <>
          <button type="button" className="secondary-button" onClick={onClose}>
            取消
          </button>
          <button
            type="submit"
            form="add-member-form"
            className="primary-button"
            disabled={!agentId || pending}
          >
            {pending ? <Spinner size={14} /> : <Plus size={15} />}
            加入项目
          </button>
        </>
      }
    >
      <form id="add-member-form" className="dialog-form" onSubmit={submit}>
        {available.length > 0 ? (
          <div className="selection-list selection-list--compact">
            {available.map((agent) => (
              <label
                key={agent.id}
                className={cx(
                  "selection-card selection-card--agent",
                  agentId === agent.id && "is-selected",
                )}
              >
                <input
                  type="radio"
                  name="member"
                  value={agent.id}
                  checked={agentId === agent.id}
                  onChange={() => setAgentId(agent.id)}
                />
                <span className="agent-cube">
                  <Bot size={16} />
                </span>
                <span>
                  <strong>{agent.name}</strong>
                  <small>{agent.role}</small>
                </span>
                <span className="selection-check" aria-hidden="true">
                  {agentId === agent.id ? <Check size={13} /> : null}
                </span>
              </label>
            ))}
          </div>
        ) : (
          <EmptyState
            compact
            icon={<UsersRound size={21} />}
            title="库内成员都已加入"
            description="可以在智能体库创建新角色，再添加到当前项目。"
          />
        )}
        {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
      </form>
    </Dialog>
  );
}

interface AgentConfigurationDraft extends AgentModelOptions {
  instruction: string;
  model: string;
  skill_ids: string[];
  mcp_ids: string[];
  tool_ids: string[];
  file_read_roots?: string[] | null;
  file_write_roots?: string[] | null;
  reasoning: string;
  subagents_enabled: boolean;
}

function configurationFromAgent(
  agent: LibraryAgent,
): AgentConfigurationDraft {
  return {
    ...readModelOptions(agent),
    instruction: agent.instruction,
    model: agent.configured_model ?? agent.model,
    skill_ids: agent.skill_ids,
    mcp_ids: agent.mcp_ids,
    tool_ids: agent.tool_ids,
    file_read_roots: agent.file_read_roots,
    file_write_roots: agent.file_write_roots,
    reasoning: agent.reasoning,
    subagents_enabled: agent.subagents_enabled,
  };
}

function sameIds(left: string[], right: string[]): boolean {
  if (left.length !== right.length) {
    return false;
  }
  const rightIds = new Set(right);
  return left.every((value) => rightIds.has(value));
}

function sharedAgentConfigurationChanges(
  initial: AgentConfigurationDraft,
  current: AgentConfigurationDraft,
): DailyAgentUpdate {
  const changes: DailyAgentUpdate = modelOptionChanges(initial, current);
  if (current.instruction !== initial.instruction) {
    changes.instruction = current.instruction;
  }
  if (current.model !== initial.model) {
    changes.model = current.model;
  }
  if (!sameIds(current.skill_ids, initial.skill_ids)) {
    changes.skill_ids = current.skill_ids;
  }
  if (current.reasoning !== initial.reasoning) {
    changes.reasoning = current.reasoning;
  }
  return changes;
}

function agentConfigurationChanges(
  initial: AgentConfigurationDraft,
  current: AgentConfigurationDraft,
): ProjectAgentUpdate {
  const changes: ProjectAgentUpdate = sharedAgentConfigurationChanges(initial, current);
  if (!sameIds(current.mcp_ids, initial.mcp_ids)) {
    changes.mcp_ids = current.mcp_ids;
  }
  if (!sameIds(current.tool_ids, initial.tool_ids)) {
    changes.tool_ids = current.tool_ids;
  }
  for (const key of ["file_read_roots", "file_write_roots"] as const) {
    const before = cleanFileRoots(initial[key]);
    const after = cleanFileRoots(current[key]);
    if (JSON.stringify(before) !== JSON.stringify(after)) changes[key] = after;
  }
  if (current.subagents_enabled !== initial.subagents_enabled) {
    changes.subagents_enabled = current.subagents_enabled;
  }
  return changes;
}

function AgentConfigurationFields({
  value,
  library,
  agentId,
  workspaceModel,
  daily = false,
  disabled = false,
  onChange,
}: {
  value: AgentConfigurationDraft;
  library: LibraryData;
  agentId?: string;
  workspaceModel: WorkspaceModel;
  daily?: boolean;
  disabled?: boolean;
  onChange: (value: AgentConfigurationDraft) => void;
}) {
  const skills = library.plugins.filter((plugin) => plugin.kind === "skill");
  const promptAndModelFields = (
    <>
      <Field label={daily ? "助手指令" : "系统提示词"}>
        <textarea
          value={value.instruction}
          rows={4}
          placeholder="说明这个智能体负责什么、如何给出结论。"
          disabled={disabled}
          onChange={(event) =>
            onChange({ ...value, instruction: event.target.value })
          }
        />
      </Field>
      <AgentModelFields
        workspaceModel={workspaceModel}
        model={value.model}
        value={value}
        disabled={disabled}
        onModelChange={(model) => onChange({ ...value, model })}
        onOptionsChange={(changes) => onChange({ ...value, ...changes })}
      />
    </>
  );
  const skillFields = (
    <div className={daily ? "capability-group" : undefined}>
      <div className="capability-heading">
        <span>Skills</span>
        <small>{value.skill_ids.length} 已启用</small>
      </div>
      {skills.map((plugin) => (
        <CheckLine
          key={plugin.id}
          checked={value.skill_ids.includes(plugin.id)}
          label={plugin.name}
          description={plugin.description}
          disabled={disabled}
          onChange={(checked) =>
            onChange({
              ...value,
              skill_ids: toggleId(value.skill_ids, plugin.id, checked),
            })
          }
        />
      ))}
      {daily && skills.length === 0 ? (
        <p className="dialog-helper">暂无可选 Skills。</p>
      ) : null}
    </div>
  );

  if (daily) {
    return (
      <>
        {promptAndModelFields}
        {skillFields}
      </>
    );
  }

  const mcps = library.plugins.filter((plugin) => plugin.kind === "mcp");
  const tools = library.plugins.filter(
    (plugin) =>
      plugin.kind === "tool" &&
      (agentId === "orchestrator" ||
        !ORCHESTRATOR_ONLY_TOOL_IDS.has(plugin.id)),
  );
  return (
    <>
      {promptAndModelFields}
      <CheckLine
        checked={value.subagents_enabled}
        label="允许使用子代理"
        description="可并行处理独立子任务。子代理继承当前 Agent 的配置，最多一层。"
        disabled={disabled}
        onChange={(checked) =>
          onChange({ ...value, subagents_enabled: checked })
        }
      />
      <FileRootsField
        access="读取" roots={value.file_read_roots} disabled={disabled}
        onChange={(roots) => onChange({ ...value, file_read_roots: roots })}
      />
      <FileRootsField
        access="写入" roots={value.file_write_roots} disabled={disabled}
        onChange={(roots) => onChange({ ...value, file_write_roots: roots })}
      />
      <div className="three-column-checks">
        {skillFields}
        <div>
          <div className="capability-heading">
            <span>MCP</span>
            <small>{value.mcp_ids.length} 已启用</small>
          </div>
          {mcps.map((plugin) => (
            <CheckLine
              key={plugin.id}
              checked={value.mcp_ids.includes(plugin.id)}
              label={plugin.name}
              description={plugin.description}
              disabled={disabled}
              onChange={(checked) =>
                onChange({
                  ...value,
                  mcp_ids: toggleId(value.mcp_ids, plugin.id, checked),
                })
              }
            />
          ))}
        </div>
        <div>
          <div className="capability-heading">
            <span>工具</span>
            <small>{value.tool_ids.length} 已启用</small>
          </div>
          {tools.map((plugin) => (
            <CheckLine
              key={plugin.id}
              checked={value.tool_ids.includes(plugin.id)}
              label={plugin.name}
              description={plugin.description}
              disabled={disabled}
              onChange={(checked) =>
                onChange({
                  ...value,
                  tool_ids: toggleId(value.tool_ids, plugin.id, checked),
                })
              }
            />
          ))}
        </div>
      </div>
    </>
  );
}

export function CreateAgentDialog({
  library,
  workspaceModel,
  onClose,
  onCreate,
}: {
  library: LibraryData;
  workspaceModel: WorkspaceModel;
  onClose: () => void;
  onCreate: (input: AgentDraft) => Promise<boolean>;
}) {
  const [draft, setDraft] = useState<AgentDraft>({
    name: "",
    role: "",
    instruction: "",
    model: "",
    skill_ids: [],
    mcp_ids: [],
    tool_ids: [],
    reasoning: "medium",
    subagents_enabled: true,
  });
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const valid = Boolean(
    draft.name.trim() && draft.role.trim() && draft.instruction.trim(),
  );

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!valid || pending) {
      return;
    }
    setPending(true);
    const created = await onCreate({
      ...draft,
      file_read_roots: cleanFileRoots(draft.file_read_roots),
      file_write_roots: cleanFileRoots(draft.file_write_roots),
      name: draft.name.trim(),
      role: draft.role.trim(),
      instruction: draft.instruction.trim(),
      model: draft.model.trim(),
    });
    setPending(false);
    if (!created) {
      setError("智能体未创建，请检查输入后重试。");
    }
  };

  return (
    <Dialog
      title="新建智能体"
      description="创建一个可复用的角色，并为项目实例配置默认能力。"
      onClose={onClose}
      size="large"
      footer={
        <>
          <button type="button" className="secondary-button" onClick={onClose}>
            取消
          </button>
          <button
            type="submit"
            form="create-agent-form"
            className="primary-button"
            disabled={!valid || pending}
          >
            {pending ? <Spinner size={14} /> : <Plus size={15} />}
            创建角色
          </button>
        </>
      }
    >
      <form
        id="create-agent-form"
        className="dialog-form agent-create-form"
        onSubmit={submit}
      >
        <div className="field-grid">
          <Field label="名称">
            <input
              value={draft.name}
              autoFocus
              placeholder="例如 Security Reviewer"
              onChange={(event) =>
                setDraft((current) => ({
                  ...current,
                  name: event.target.value,
                }))
              }
            />
          </Field>
          <Field label="角色">
            <input
              value={draft.role}
              placeholder="例如 安全审查"
              onChange={(event) =>
                setDraft((current) => ({
                  ...current,
                  role: event.target.value,
                }))
              }
            />
          </Field>
        </div>
        <AgentConfigurationFields
          value={draft}
          library={library}
          workspaceModel={workspaceModel}
          disabled={pending}
          onChange={(configuration) =>
            setDraft((current) => ({ ...current, ...configuration }))
          }
        />
        {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
      </form>
    </Dialog>
  );
}

function ConfigurationPage({
  title, parent, name, backLabel, onBack, description, pending = false, hidden = false, children, footer,
}: {
  title: string;
  parent: string;
  name: string;
  backLabel: string;
  onBack: () => void;
  description?: string;
  pending?: boolean;
  hidden?: boolean;
  children: ReactNode;
  footer: ReactNode;
}) {
  const titleId = useId();
  const descriptionId = useId();
  return (
    <main
      className="agent-configuration-page"
      hidden={hidden}
      aria-labelledby={titleId}
      aria-describedby={description ? descriptionId : undefined}
      aria-busy={pending || undefined}
      onKeyDown={(event) => {
        if (event.key === "Escape" && !event.defaultPrevented && !pending) {
          event.preventDefault();
          onBack();
        }
      }}
    >
      <header className="chat-header">
        <button
          type="button"
          className="inspector-toggle workspace-return-button"
          onClick={onBack}
          disabled={pending}
          autoFocus={!hidden}
        >
          <ArrowLeft size={14} aria-hidden="true" />
          {backLabel}
        </button>
        <div className="agent-configuration-page__heading">
          <span className="agent-cube agent-cube--large" aria-hidden="true"><Settings2 size={17} /></span>
          <h1 id={titleId}>{title}</h1>
        </div>
        <nav className="breadcrumbs" aria-label="当前位置">
          <span title={parent}>{parent}</span>
          <ChevronRight size={12} aria-hidden="true" />
          <span title={name}>{name}</span>
        </nav>
      </header>
      <div className="agent-configuration-page__body">
        {description ? <p id={descriptionId} className="agent-configuration-page__description">{description}</p> : null}
        {children}
      </div>
      <footer className="agent-configuration-page__footer">
        <div className="agent-configuration-page__actions">{footer}</div>
      </footer>
    </main>
  );
}

const AGENT_CONFIGURATION_SCOPES = {
  daily: { formId: "edit-daily-agent-form", label: "助手配置", saveLabel: "保存配置", backLabel: "返回助手详情" },
  template: { formId: "edit-agent-template-form", label: "模板配置", saveLabel: "保存模板", backLabel: "返回模板详情" },
  combination: { formId: "edit-combination-member-form", label: "组合成员配置", saveLabel: "保存成员配置", backLabel: "返回组合配置" },
  project: { formId: "edit-project-member-form", label: "项目成员配置", saveLabel: "保存成员配置", backLabel: "返回聊天" },
};

export function EditAgentConfiguration(props: {
  library: LibraryData;
  workspaceModel: WorkspaceModel;
  onClose: () => void;
} & (
  | {
      scope: "daily";
      agent: DailyAgent;
      onSave: (input: DailyAgentUpdate) => Promise<boolean>;
    }
  | {
      scope: "template";
      agent: LibraryAgent;
      onSave: (agentId: string, input: ProjectAgentUpdate) => Promise<boolean>;
    }
  | {
      scope: "combination";
      agent: LibraryAgent;
      combinationName: string;
      onSave: (agentId: string, input: ProjectAgentUpdate) => Promise<boolean>;
    }
  | {
      scope: "project";
      agent: ProjectAgent;
      projectName: string;
      onSave: (agentId: string, input: ProjectAgentUpdate) => Promise<boolean>;
    }
)) {
  const { agent, library, workspaceModel, onClose } = props;
  const daily = props.scope === "daily";
  const { formId, label, saveLabel, backLabel } = AGENT_CONFIGURATION_SCOPES[props.scope];
  const [initial] = useState(() => configurationFromAgent(agent));
  const [draft, setDraft] = useState(initial);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const valid = draft.instruction.trim().length > 0;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!valid || pending) {
      return;
    }
    const normalized = {
      ...draft,
      instruction: draft.instruction.trim(),
      model: draft.model.trim(),
    };
    setPending(true);
    setError(null);
    const saved = props.scope === "daily"
      ? await props.onSave(sharedAgentConfigurationChanges(initial, normalized))
      : await props.onSave(agent.id, agentConfigurationChanges(initial, normalized));
    setPending(false);
    if (!saved) {
      setError(`${label}未保存，请检查输入后重试。`);
    }
  };

  const footer = (
    <>
      <button type="button" className="secondary-button" onClick={onClose} disabled={pending}>
        取消
      </button>
      <button type="submit" form={formId} className="primary-button" disabled={!valid || pending}>
        {pending ? <Spinner size={14} /> : <Save size={14} />}
        {saveLabel}
      </button>
    </>
  );
  const form = (
    <form id={formId} className="dialog-form agent-create-form" onSubmit={submit}>
      {!daily ? (
        <dl className="detail-list" aria-label={props.scope === "template" ? "模板身份" : "成员身份"}>
          <div>
            <dt>名称</dt>
            <dd>{agent.name}</dd>
          </div>
          <div>
            <dt>角色</dt>
            <dd>{agent.role}</dd>
          </div>
          <div>
            <dt>ID</dt>
            <dd>{agent.id}</dd>
          </div>
        </dl>
      ) : null}
      <AgentConfigurationFields
        value={draft}
        library={library}
        agentId={agent.id}
        workspaceModel={workspaceModel}
        daily={daily}
        disabled={pending}
        onChange={setDraft}
      />
      {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
    </form>
  );

  const parent = props.scope === "project" ? props.projectName
    : props.scope === "combination" ? props.combinationName : "智能体库";
  const description = props.scope === "template" ? "新加入项目的成员会使用这份模板作为初始配置。"
    : props.scope === "combination" ? "此配置用于组合中的这个成员。" : undefined;
  return (
    <ConfigurationPage
      title={`编辑${label}`}
      parent={parent}
      name={agent.name}
      backLabel={backLabel}
      onBack={onClose}
      description={description}
      pending={pending}
      footer={footer}
    >
      {form}
    </ConfigurationPage>
  );
}

export function CombinationConfiguration({
  combination,
  agents,
  hidden,
  onClose,
  onEditMember,
  onChangeMembers,
}: {
  combination: Combination;
  agents: LibraryAgent[];
  hidden: boolean;
  onClose: () => void;
  onEditMember: (agentId: string, trigger: HTMLButtonElement) => void;
  onChangeMembers: (agentIds: string[]) => Promise<void>;
}) {
  const [pendingId, setPendingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const memberIds = combination.agent_ids;
  const available = agents.filter(
    (agent) => agent.id !== "orchestrator" && !memberIds.includes(agent.id),
  );
  const change = async (agentIds: string[], pending: string) => {
    setPendingId(pending);
    setError(null);
    try {
      await onChangeMembers(agentIds);
    } catch (failure: unknown) {
      setError(errorMessage(failure));
    } finally {
      setPendingId(null);
    }
  };

  return (
    <ConfigurationPage
      title="配置组合"
      parent="组合列表"
      name={combination.name}
      description="组合成员使用独立的配置副本。"
      backLabel="返回组合列表"
      onBack={onClose}
      pending={pendingId !== null}
      hidden={hidden}
      footer={
        <button type="button" className="secondary-button" onClick={onClose} disabled={pendingId !== null}>
          完成
        </button>
      }
    >
      <div className="combination-configuration">
        {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
        <section className="combination-config-list" aria-label="组合成员">
          <h2>组合成员</h2>
          {combination.members.map((member) => (
            <div key={member.agent_id} className="combination-config-item">
              <span className="agent-cube">
                <Bot size={15} aria-hidden="true" />
              </span>
              <span className="combination-config-item__copy">
                <strong>{member.agent.name}</strong>
                <small>{member.agent.role || "项目智能体"} · {splitModelId(member.agent.model).modelName}</small>
              </span>
              <button
                type="button"
                className="small-action-button"
                disabled={pendingId !== null}
                onClick={(event) => onEditMember(member.agent_id, event.currentTarget)}
              >
                <Settings2 size={13} aria-hidden="true" />
                编辑配置
              </button>
              <button
                type="button"
                className="small-action-button"
                disabled={combination.members.length <= 1 || pendingId !== null}
                title={combination.members.length > 1 ? `从组合移除 ${member.agent.name}` : "组合至少保留一个成员"}
                onClick={() => void change(memberIds.filter((id) => id !== member.agent_id), member.agent_id)}
              >
                {pendingId === member.agent_id ? <Spinner size={13} /> : <X size={13} aria-hidden="true" />}
                移除
              </button>
            </div>
          ))}
          {combination.members.length === 0 ? <p className="dialog-helper">这个组合还没有成员。</p> : null}
        </section>
        <section className="combination-config-list" aria-label="添加成员">
          <h2>添加成员</h2>
          {available.length > 0 ? available.map((agent) => (
            <div key={agent.id} className="combination-config-item">
              <span className="agent-cube">
                <Bot size={15} aria-hidden="true" />
              </span>
              <span className="combination-config-item__copy">
                <strong>{agent.name}</strong>
                <small>{agent.role}</small>
              </span>
              <button
                type="button"
                className="small-action-button"
                disabled={pendingId !== null}
                onClick={() => void change([...memberIds, agent.id], agent.id)}
              >
                {pendingId === agent.id ? <Spinner size={13} /> : <Plus size={13} aria-hidden="true" />}
                添加
              </button>
            </div>
          )) : <p className="dialog-helper">角色库里的角色都已在组合中。</p>}
          <p className="dialog-helper">新成员使用当前模板作为初始配置。调度 Agent 会自动加入项目。</p>
        </section>
      </div>
    </ConfigurationPage>
  );
}

export function CreateCombinationDialog({
  agents,
  onClose,
  onCreate,
}: {
  agents: LibraryAgent[];
  onClose: () => void;
  onCreate: (input: { name: string; agent_ids: string[] }) => Promise<boolean>;
}) {
  const [name, setName] = useState("");
  const [agentIds, setAgentIds] = useState<string[]>([]);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const valid = name.trim().length > 0 && agentIds.length > 0;

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (!valid || pending) {
      return;
    }
    setPending(true);
    const created = await onCreate({
      name: name.trim(),
      agent_ids: agentIds,
    });
    setPending(false);
    if (!created) {
      setError("组合未创建，请稍后重试。");
    }
  };

  return (
    <Dialog
      title="新建组合"
      description="把常用角色组合起来，创建项目时可以直接套用。"
      onClose={onClose}
      size="medium"
      footer={
        <>
          <button type="button" className="secondary-button" onClick={onClose}>
            取消
          </button>
          <button
            type="submit"
            form="create-combination-form"
            className="primary-button"
            disabled={!valid || pending}
          >
            {pending ? <Spinner size={14} /> : <Plus size={15} />}
            创建组合
          </button>
        </>
      }
    >
      <form
        id="create-combination-form"
        className="dialog-form"
        onSubmit={submit}
      >
        <Field label="组合名称">
          <input
            value={name}
            autoFocus
            placeholder="例如 登录功能交付组"
            onChange={(event) => setName(event.target.value)}
          />
        </Field>
        <div className="selection-list selection-list--compact">
          {agents.map((agent) => (
            <CheckLine
              key={agent.id}
              checked={agentIds.includes(agent.id)}
              label={agent.name}
              description={agent.role}
              onChange={(checked) =>
                setAgentIds((current) => toggleId(current, agent.id, checked))
              }
            />
          ))}
        </div>
        <p className="dialog-helper">
          已选择 {agentIds.length} 个角色。调度 Agent 会在创建项目时自动补上。
        </p>
        {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
      </form>
    </Dialog>
  );
}

function toggleId(ids: string[], id: string, checked: boolean): string[] {
  return checked
    ? [...new Set([...ids, id])]
    : ids.filter((current) => current !== id);
}

export function CombinationMembers({
  combination,
  agents,
  onRemove,
  pendingId = null,
}: {
  combination: Combination;
  agents: LibraryAgent[];
  onRemove?: (agentId: string) => void;
  pendingId?: string | null;
}) {
  const members = useMemo(
    () =>
      combination.agent_ids.map((id) => ({
        id,
        name:
          combination.members?.find((member) => member.agent_id === id)?.agent.name
          ?? agents.find((agent) => agent.id === id)?.name
          ?? id,
      })),
    [agents, combination.agent_ids, combination.members],
  );
  if (!onRemove) {
    return <span>{members.map((member) => member.name).join(" · ")}</span>;
  }
  const removable = members.length > 1;
  return (
    <span className="combination-member-list">
      {members.map((member) => (
        <span key={member.id} className="combination-member">
          {member.name}
          <button
            type="button"
            className="combination-member__remove"
            aria-label={`从组合移除 ${member.name}`}
            title={removable ? `从组合移除 ${member.name}` : "组合至少保留一个成员"}
            disabled={!removable || pendingId === member.id}
            onClick={() => onRemove(member.id)}
          >
            <X size={11} aria-hidden="true" />
          </button>
        </span>
      ))}
    </span>
  );
}
