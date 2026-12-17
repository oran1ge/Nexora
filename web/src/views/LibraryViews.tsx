import {
  ArrowLeft,
  Bot,
  BookOpen,
  Boxes,
  ChevronRight,
  ExternalLink,
  FolderPlus,
  Plug,
  Plus,
  Search,
  Settings2,
  Trash2,
  UsersRound,
  Wrench,
  X,
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { getPluginDetails } from "../api";
import type {
  Combination,
  DailyAgent,
  DailyAgentUpdate,
  LibraryAgent,
  LibraryData,
  Plugin,
  PluginDetails,
  ProjectAgent,
  ProjectAgentUpdate,
  WorkspaceModel,
} from "../types";
import {
  cx,
  errorMessage,
  isAbortError,
  pluginDisplayName,
  reasoningLabel,
  splitModelId,
} from "../utils";
import { CombinationConfiguration, CombinationMembers, ConfirmActionDialog, EditAgentConfiguration } from "../components/Dialogs";
import { MarkdownMessage } from "../components/MarkdownMessage";
import { ModelOptionsDetails } from "../components/ModelOptionsFields";
import {
  Dialog,
  EmptyState,
  InlineNotice,
  Spinner,
  StatusDot,
  Tabs,
} from "../components/ui";

export function AgentsLibraryView({
  library,
  workspaceModel,
  dailyAgent,
  loading,
  currentProjectName,
  projectAgents,
  onNewAgent,
  onNewCombination,
  onCreateProjectFromCombination,
  onAddToProject,
  onSaveTemplate,
  onSaveDailyAgent,
  onSaveCombinationMember,
  onDeleteTemplate,
  onChangeCombinationMembers,
  onDeleteCombination,
}: {
  library: LibraryData;
  workspaceModel: WorkspaceModel;
  dailyAgent: DailyAgent | null;
  loading: boolean;
  currentProjectName: string | null;
  projectAgents: ProjectAgent[];
  onNewAgent: () => void;
  onNewCombination: () => void;
  onCreateProjectFromCombination: (combinationId: string) => void;
  onAddToProject: (agentId: string) => Promise<boolean>;
  onSaveTemplate: (agentId: string, input: ProjectAgentUpdate) => Promise<boolean>;
  onSaveDailyAgent: (input: DailyAgentUpdate) => Promise<boolean>;
  onSaveCombinationMember: (combinationId: string, agentId: string, input: ProjectAgentUpdate) => Promise<boolean>;
  onDeleteTemplate: (agentId: string) => Promise<void>;
  onChangeCombinationMembers: (combinationId: string, agentIds: string[]) => Promise<void>;
  onDeleteCombination: (combinationId: string) => Promise<void>;
}) {
  const [tab, setTab] = useState<"agents" | "combinations">("agents");
  const [selection, setSelection] = useState<
    { scope: "daily" } | { scope: "template"; id: string } | null
  >(null);
  const [configuration, setConfiguration] = useState<
    { kind: "agent" } | { kind: "combination"; combinationId: string; memberId?: string } | null
  >(null);
  const libraryEditTrigger = useRef<HTMLButtonElement>(null);
  const memberEditTrigger = useRef<HTMLButtonElement>(null);
  const [deleteTarget, setDeleteTarget] = useState<LibraryAgent | null>(null);
  const [deleteCombinationTarget, setDeleteCombinationTarget] = useState<Combination | null>(null);
  const [pendingMember, setPendingMember] = useState<string | null>(null);
  const [memberError, setMemberError] = useState<string | null>(null);
  const selectedDailyAgent = selection?.scope === "daily" ? dailyAgent : null;
  const selectedTemplate = selection?.scope === "template"
    ? library.agents.find((agent) => agent.id === selection.id)
    : null;
  const editingTemplate = configuration?.kind === "agent" ? selectedTemplate : null;
  const editingDailyAgent = configuration?.kind === "agent" ? selectedDailyAgent : null;
  const configuredCombination = configuration?.kind === "combination"
    ? library.combinations.find((combination) => combination.id === configuration.combinationId)
    : null;
  const editingMember = configuration?.kind === "combination" && configuration.memberId
    ? configuredCombination?.members.find((member) => member.agent_id === configuration.memberId)
    : null;
  const openAgentConfiguration = (trigger: HTMLButtonElement) => {
    libraryEditTrigger.current = trigger;
    setConfiguration({ kind: "agent" });
  };
  const closeConfiguration = () => {
    setConfiguration(null);
    requestAnimationFrame(() => libraryEditTrigger.current?.focus({ preventScroll: true }));
  };
  const closeMemberEditor = (combinationId: string) => {
    setConfiguration({ kind: "combination", combinationId });
    requestAnimationFrame(() => memberEditTrigger.current?.focus({ preventScroll: true }));
  };
  const backToAgents = () => {
    setSelection(null);
    setConfiguration(null);
  };
  const removeMember = async (combinationId: string, agentIds: string[], agentId: string) => {
    setPendingMember(agentId);
    setMemberError(null);
    try {
      await onChangeCombinationMembers(combinationId, agentIds.filter((id) => id !== agentId));
    } catch (failure: unknown) {
      setMemberError(errorMessage(failure));
    } finally {
      setPendingMember(null);
    }
  };

  const libraryView = (
    <main className="library-view" hidden={Boolean(editingTemplate || editingDailyAgent || configuredCombination)}>
      <header className="library-header">
        <div>
          <h1>角色与组合</h1>
        </div>
        <button
          type="button"
          className="primary-button"
          onClick={tab === "agents" ? onNewAgent : onNewCombination}
        >
          <Plus size={15} />
          {tab === "agents" ? "新建角色" : "新建组合"}
        </button>
      </header>

      <Tabs
        className="library-tabs"
        value={tab}
        onChange={(value) => {
          setTab(value);
          backToAgents();
        }}
        items={[
          {
            value: "agents",
            label: "智能体",
            count: library.agents.length + (dailyAgent ? 1 : 0),
          },
          {
            value: "combinations",
            label: "组合",
            count: library.combinations.length,
          },
        ]}
      />

      {loading ? (
        <div className="library-loading">
          <Spinner size={20} />
          读取智能体库
        </div>
      ) : tab === "agents" ? (
        selectedDailyAgent ? (
          <AgentLibraryDetail
            scope="daily"
            agent={selectedDailyAgent}
            library={library}
            onBack={backToAgents}
            onEdit={openAgentConfiguration}
          />
        ) : selectedTemplate ? (
          <AgentLibraryDetail
            scope="template"
            agent={selectedTemplate}
            library={library}
            currentProjectName={currentProjectName}
            inCurrentProject={projectAgents.some(
              (agent) => agent.id === selectedTemplate.id,
            )}
            onBack={backToAgents}
            onAddToProject={onAddToProject}
            onEdit={openAgentConfiguration}
            onDelete={selectedTemplate.id === "orchestrator" ? undefined : () => setDeleteTarget(selectedTemplate)}
          />
        ) : (
          <div className="agent-card-grid">
            {dailyAgent ? (
              <AgentCard
                agent={dailyAgent}
                daily
                onSelect={() => setSelection({ scope: "daily" })}
              />
            ) : null}
            {library.agents.map((agent) => (
              <AgentCard
                key={agent.id}
                agent={agent}
                onSelect={() => setSelection({ scope: "template", id: agent.id })}
                onDelete={agent.id === "orchestrator" ? undefined : () => setDeleteTarget(agent)}
              />
            ))}
            {library.agents.length === 0 ? (
              <EmptyState
                icon={<Bot size={24} />}
                title={dailyAgent ? "还没有库内智能体角色" : "还没有智能体角色"}
                description="创建一个角色，定义它的职责、默认模型和可用能力。"
                action={
                  <button
                    type="button"
                    className="primary-button"
                    onClick={onNewAgent}
                  >
                    <Plus size={15} />
                    新建角色
                  </button>
                }
              />
            ) : null}
          </div>
        )
      ) : (
        <div className="combination-grid">
          {memberError ? <InlineNotice tone="danger">{memberError}</InlineNotice> : null}
          {library.combinations.length > 0 ? (
            library.combinations.map((combination) => (
              <article key={combination.id} className="combination-card">
                <button
                  type="button"
                  className="card-delete-button card-config-button"
                  aria-label={`配置组合 ${combination.name}`}
                  title="配置组合"
                  onClick={(event) => {
                    libraryEditTrigger.current = event.currentTarget;
                    setConfiguration({ kind: "combination", combinationId: combination.id });
                  }}
                >
                  <Settings2 size={13} aria-hidden="true" />
                </button>
                <button
                  type="button"
                  className="card-delete-button"
                  aria-label={`删除组合 ${combination.name}`}
                  title="删除组合"
                  onClick={() => setDeleteCombinationTarget(combination)}
                >
                  <Trash2 size={13} aria-hidden="true" />
                </button>
                <div className="combination-card__heading">
                  <span className="agent-cube">
                    <UsersRound size={17} />
                  </span>
                  <span>
                    <h2>{combination.name}</h2>
                    <p>{combination.description || "可复用项目成员组合"}</p>
                  </span>
                </div>
                <p className="combination-members">
                  <CombinationMembers
                    combination={combination}
                    agents={library.agents}
                    pendingId={pendingMember}
                    onRemove={(agentId) => {
                      void removeMember(combination.id, combination.agent_ids, agentId);
                    }}
                  />
                </p>
                <button
                  type="button"
                  className="secondary-button"
                  onClick={() =>
                    onCreateProjectFromCombination(combination.id)
                  }
                >
                  <FolderPlus size={15} />
                  用此组合创建项目
                </button>
              </article>
            ))
          ) : (
            <EmptyState
              icon={<Boxes size={24} />}
              title="还没有智能体组合"
              description="把配合稳定的角色保存为组合，创建项目时会更快。"
              action={
                <button
                  type="button"
                  className="primary-button"
                  onClick={onNewCombination}
                >
                  <Plus size={15} />
                  新建组合
                </button>
              }
            />
          )}
        </div>
      )}
      {deleteTarget ? (
        <ConfirmActionDialog
          title={`删除模板“${deleteTarget.name}”`}
          description="从角色库中移除这个模板。"
          note="已加入项目的成员保留各自配置，不受影响。仍被项目或组合引用时删除会被拒绝；内置角色在服务重启后会重新出现。"
          confirmLabel="确认删除"
          danger
          onClose={() => setDeleteTarget(null)}
          onConfirm={async () => {
            await onDeleteTemplate(deleteTarget.id);
            setDeleteTarget(null);
            backToAgents();
          }}
        />
      ) : null}
      {deleteCombinationTarget ? (
        <ConfirmActionDialog
          title={`删除组合“${deleteCombinationTarget.name}”`}
          description="从角色库中移除这个组合。"
          note="已创建的项目不受影响。内置组合在服务重启后会重新出现。"
          confirmLabel="确认删除"
          danger
          onClose={() => setDeleteCombinationTarget(null)}
          onConfirm={async () => {
            await onDeleteCombination(deleteCombinationTarget.id);
            setDeleteCombinationTarget(null);
          }}
        />
      ) : null}
    </main>
  );

  return (
    <>
      {libraryView}
      {editingTemplate ? (
        <EditAgentConfiguration
          key={editingTemplate.id}
          scope="template"
          agent={editingTemplate}
          library={library}
          workspaceModel={workspaceModel}
          onClose={closeConfiguration}
          onSave={async (agentId, changes) => {
            const saved = await onSaveTemplate(agentId, changes);
            if (saved) closeConfiguration();
            return saved;
          }}
        />
      ) : null}
      {editingDailyAgent ? (
        <EditAgentConfiguration
          scope="daily"
          agent={editingDailyAgent}
          library={library}
          workspaceModel={workspaceModel}
          onClose={closeConfiguration}
          onSave={async (changes) => {
            const saved = await onSaveDailyAgent(changes);
            if (saved) closeConfiguration();
            return saved;
          }}
        />
      ) : null}
      {configuredCombination ? (
        <CombinationConfiguration
          key={configuredCombination.id}
          combination={configuredCombination}
          agents={library.agents}
          hidden={Boolean(editingMember)}
          onClose={closeConfiguration}
          onEditMember={(memberId, trigger) => {
            memberEditTrigger.current = trigger;
            setConfiguration({ kind: "combination", combinationId: configuredCombination.id, memberId });
          }}
          onChangeMembers={(agentIds) => onChangeCombinationMembers(configuredCombination.id, agentIds)}
        />
      ) : null}
      {configuredCombination && editingMember ? (
        <EditAgentConfiguration
          key={`${configuredCombination.id}:${editingMember.agent_id}`}
          scope="combination"
          agent={editingMember.agent}
          combinationName={configuredCombination.name}
          library={library}
          workspaceModel={workspaceModel}
          onClose={() => closeMemberEditor(configuredCombination.id)}
          onSave={async (agentId, changes) => {
            const saved = await onSaveCombinationMember(configuredCombination.id, agentId, changes);
            if (saved) closeMemberEditor(configuredCombination.id);
            return saved;
          }}
        />
      ) : null}
    </>
  );
}

function AgentCard({
  agent,
  daily = false,
  onSelect,
  onDelete,
}: {
  agent: LibraryAgent;
  daily?: boolean;
  onSelect: () => void;
  onDelete?: () => void;
}) {
  return (
    <div className="agent-card-shell">
      <button type="button" className="agent-card" onClick={onSelect}>
        <span className="agent-card__head">
          <span className="agent-cube agent-cube--large">
            <Bot size={19} aria-hidden="true" />
          </span>
          <span className="agent-card__titles">
            <strong>{agent.name}</strong>
            <small>{daily ? "工作区助手" : agent.role || "项目智能体"}</small>
          </span>
        </span>
        <span className="agent-card__model" title={agent.model}>
          {splitModelId(agent.model).modelName}
        </span>
        {agent.instruction ? (
          <span className="agent-card__brief">{agent.instruction}</span>
        ) : null}
        <span className="agent-card__caps">
          <span title={`技能 ${agent.skill_ids.length}`}>技能 {agent.skill_ids.length}</span>
          <span title={`工具 ${agent.tool_ids.length}`}>工具 {agent.tool_ids.length}</span>
          {!daily ? (
            <>
              <span title={`MCP ${agent.mcp_ids.length}`}>MCP {agent.mcp_ids.length}</span>
              {agent.subagents_enabled ? (
                <span className="agent-card__badge">子代理</span>
              ) : null}
            </>
          ) : null}
        </span>
      </button>
      {onDelete ? (
        <button
          type="button"
          className="card-delete-button"
          aria-label={`删除模板 ${agent.name}`}
          title="删除模板"
          onClick={onDelete}
        >
          <Trash2 size={13} aria-hidden="true" />
        </button>
      ) : null}
    </div>
  );
}

function AgentLibraryDetail(props: {
  library: LibraryData;
  onBack: () => void;
  onEdit: (trigger: HTMLButtonElement) => void;
} & (
  | { scope: "daily"; agent: DailyAgent }
  | {
      scope: "template";
      agent: LibraryAgent;
      currentProjectName: string | null;
      inCurrentProject: boolean;
      onAddToProject: (agentId: string) => Promise<boolean>;
      onDelete?: () => void;
    }
)) {
  const { agent, library, onBack, onEdit } = props;
  const daily = props.scope === "daily";
  const [pending, setPending] = useState(false);
  const model = splitModelId(agent.model);
  const skills = pluginLabels(agent.skill_ids, library);
  const tools = pluginLabels(agent.tool_ids, library);
  const promptLabel = daily ? "生效系统提示词" : "系统提示词";

  return (
    <div className="library-detail">
      <button type="button" className="back-button" onClick={onBack}>
        <ArrowLeft size={15} />
        返回智能体
      </button>
      <div className="library-detail__hero">
        <span className="agent-cube agent-cube--hero">
          <Bot size={24} />
        </span>
        <div>
          <span className="library-kicker">{daily ? "工作区智能体" : "库内智能体"}</span>
          <h2>{agent.name}</h2>
          {!daily ? <p>{agent.role}</p> : null}
        </div>
        <div className="library-detail__hero-actions">
          {props.scope === "template" && props.inCurrentProject ? (
            <span className="in-project-label">
              <StatusDot tone="active" />
              已在 {props.currentProjectName}
            </span>
          ) : null}
          <button
            type="button"
            className="secondary-button"
            onClick={(event) => onEdit(event.currentTarget)}
          >
            <Settings2 size={14} />
            {daily ? "编辑助手配置" : "编辑模板配置"}
          </button>
          {props.scope === "template" && props.onDelete ? (
            <button
              type="button"
              className="secondary-button secondary-button--danger"
              onClick={props.onDelete}
            >
              <Trash2 size={14} />
              删除模板
            </button>
          ) : null}
          {props.scope === "template" && props.currentProjectName && !props.inCurrentProject ? (
            <button
              type="button"
              className="primary-button"
              disabled={pending}
              onClick={async () => {
                setPending(true);
                await props.onAddToProject(agent.id);
                setPending(false);
              }}
            >
              {pending ? <Spinner size={14} /> : <Plus size={15} />}
              加入当前项目
            </button>
          ) : null}
        </div>
      </div>
      <section className="library-prompts">
        <h3>{promptLabel}</h3>
        <pre className="system-prompt-preview" tabIndex={0} aria-label={promptLabel}>
          {agent.system_prompt || agent.instruction || "尚未配置系统提示词。"}
        </pre>
      </section>
      <section className="library-default-config">
        <h3>{daily ? "当前执行配置" : "库默认执行配置"}</h3>
        <div>
          <dl className="detail-list">
            <div>
              <dt>提供商</dt>
              <dd>{model.provider}</dd>
            </div>
            <div>
              <dt>模型</dt>
              <dd>
                {model.modelName}
                {daily && agent.configured_model === "" ? "（继承工作区默认）" : null}
              </dd>
            </div>
            <div>
              <dt>思考等级</dt>
              <dd>{reasoningLabel(agent.reasoning)}</dd>
            </div>
            <ModelOptionsDetails modelId={agent.model} value={agent} />
            {!daily ? (
              <div>
                <dt>子代理</dt>
                <dd>{agent.subagents_enabled ? "已启用" : "已关闭"}</dd>
              </div>
            ) : null}
            <div>
              <dt>Skills</dt>
              <dd>{skills || "未启用"}</dd>
            </div>
            <div>
              <dt>{daily ? "固定工具" : "工具"}</dt>
              <dd>{tools || "未启用"}</dd>
            </div>
            {!daily ? (
              <div>
                <dt>MCP</dt>
                <dd>{pluginLabels(agent.mcp_ids, library) || "未启用"}</dd>
              </div>
            ) : null}
          </dl>
        </div>
      </section>
    </div>
  );
}

export function PluginsLibraryView({
  library,
  loading,
}: {
  library: LibraryData;
  loading: boolean;
}) {
  const [tab, setTab] = useState<"all" | Plugin["kind"]>("all");
  const [query, setQuery] = useState("");
  const [detailPlugin, setDetailPlugin] = useState<Plugin | null>(null);
  const counts = useMemo(
    () => ({
      all: library.plugins.length,
      skill: library.plugins.filter((plugin) => plugin.kind === "skill").length,
      tool: library.plugins.filter((plugin) => plugin.kind === "tool").length,
      mcp: library.plugins.filter((plugin) => plugin.kind === "mcp").length,
    }),
    [library.plugins],
  );
  const normalizedQuery = query.trim().toLocaleLowerCase();
  const filteredPlugins = useMemo(() => {
    const scoped =
      tab === "all"
        ? library.plugins
        : library.plugins.filter((plugin) => plugin.kind === tab);
    if (!normalizedQuery) {
      return scoped;
    }
    return scoped.filter((plugin) =>
      [
        plugin.name,
        plugin.description,
        plugin.id,
        plugin.source_label ?? "",
        plugin.license ?? "",
      ].some((value) =>
        value.toLocaleLowerCase().includes(normalizedQuery),
      ),
    );
  }, [library.plugins, normalizedQuery, tab]);
  const sections = (
    tab === "all" ? PLUGIN_KIND_ORDER : [tab]
  ).map((kind) => ({
    kind,
    ...PLUGIN_KIND_META[kind],
    plugins: filteredPlugins.filter((plugin) => plugin.kind === kind),
  }));
  const clearSearch = () => setQuery("");

  return (
    <main className="library-view plugins-view plugin-market">
      <div className="plugin-market__inner">
        <header className="plugin-market__header">
          <div className="plugin-market__heading">
            <h1>插件库</h1>
            <p>
              为智能体查找 Skills、工具与 MCP。预览规则，确认来源，再按需启用。
            </p>
          </div>
          <div className="plugin-search" role="search">
            <Search size={16} aria-hidden="true" />
            <input
              type="search"
              value={query}
              disabled={loading}
              autoComplete="off"
              aria-label="搜索插件库"
              placeholder="搜索能力、用途或来源"
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  clearSearch();
                }
              }}
            />
            {query ? (
              <button
                type="button"
                aria-label="清除搜索"
                onClick={clearSearch}
              >
                <X size={14} />
              </button>
            ) : null}
          </div>
        </header>

        <div className="plugin-market__browsebar">
          <Tabs
            className="plugin-filter-tabs"
            value={tab}
            onChange={setTab}
            items={[
              { value: "all", label: "全部", count: counts.all },
              { value: "skill", label: "Skills", count: counts.skill },
              { value: "tool", label: "工具", count: counts.tool },
              { value: "mcp", label: "MCP", count: counts.mcp },
            ]}
          />
          <span className="plugin-result-count" aria-live="polite">
            {loading
              ? "正在读取"
              : normalizedQuery
                ? `找到 ${filteredPlugins.length} 项`
                : `共 ${filteredPlugins.length} 项`}
          </span>
        </div>

        {loading ? (
          <PluginLibrarySkeleton />
        ) : filteredPlugins.length === 0 ? (
          <EmptyState
            icon={<Search size={22} />}
            title="没有匹配的能力"
            description={
              normalizedQuery
                ? `没有找到与“${query.trim()}”匹配的条目。换个名称、用途或来源试试。`
                : "这个分类下暂时没有可用条目。"
            }
            action={
              normalizedQuery ? (
                <button
                  type="button"
                  className="secondary-button"
                  onClick={clearSearch}
                >
                  清除搜索
                </button>
              ) : null
            }
          />
        ) : (
          <div className="plugin-sections" id="plugin-results">
            {sections.map((section) =>
              section.plugins.length > 0 ? (
                <PluginGroup
                  key={section.kind}
                  kind={section.kind}
                  title={section.title}
                  description={section.description}
                  plugins={section.plugins}
                  showKind={tab === "all"}
                  onOpen={setDetailPlugin}
                />
              ) : null,
            )}
          </div>
        )}
      </div>
      {detailPlugin ? (
        <PluginDetailDialog
          plugin={detailPlugin}
          onClose={() => setDetailPlugin(null)}
        />
      ) : null}
    </main>
  );
}

const PLUGIN_KIND_ORDER: Plugin["kind"][] = ["skill", "tool", "mcp"];

const PLUGIN_KIND_META: Record<
  Plugin["kind"],
  { title: string; description: string }
> = {
  skill: {
    title: "Skills",
    description: "可复用的工作方法、规则与说明文档",
  },
  tool: {
    title: "工具",
    description: "智能体执行过程中可以调用的项目能力",
  },
  mcp: {
    title: "MCP",
    description: "可连接的本地或远程工具服务",
  },
};

function PluginGroup({
  kind,
  title,
  description,
  plugins,
  showKind,
  onOpen,
}: {
  kind: Plugin["kind"];
  title: string;
  description: string;
  plugins: LibraryData["plugins"];
  showKind: boolean;
  onOpen: (plugin: Plugin) => void;
}) {
  return (
    <section className="plugin-section" aria-labelledby={`plugin-${kind}`}>
      <div className="plugin-section__heading">
        <div>
          <h2 id={`plugin-${kind}`}>{title}</h2>
          <p>{description}</p>
        </div>
        <span className="plugin-section__count">{plugins.length}</span>
      </div>
      <div className="plugin-grid">
        {plugins.map((plugin) => (
          <PluginEntry
            key={plugin.id}
            plugin={plugin}
            showKind={showKind}
            onOpen={onOpen}
          />
        ))}
      </div>
    </section>
  );
}

function PluginEntry({
  plugin,
  showKind,
  onOpen,
}: {
  plugin: Plugin;
  showKind: boolean;
  onOpen: (plugin: Plugin) => void;
}) {
  return (
    <button
      type="button"
      className="plugin-entry"
      aria-label={`查看 ${plugin.name}`}
      onClick={() => onOpen(plugin)}
    >
      <span
        className={cx(
          "plugin-entry__icon",
          `plugin-entry__icon--${plugin.kind}`,
        )}
      >
        {pluginKindIcon(plugin.kind, 17)}
      </span>
      <span className="plugin-entry__copy">
        <span className="plugin-entry__title">
          <strong>{plugin.name}</strong>
          {showKind ? (
            <span className="plugin-entry__kind">
              {pluginKindLabel(plugin.kind)}
            </span>
          ) : null}
        </span>
        <span className="plugin-entry__description">
          {plugin.description || "未提供能力说明。"}
        </span>
        {plugin.source_label || plugin.license ? (
          <span className="plugin-entry__meta">
            {plugin.source_label ? <span>{plugin.source_label}</span> : null}
            {plugin.license ? <span>{plugin.license}</span> : null}
          </span>
        ) : null}
      </span>
      <ChevronRight
        className="plugin-entry__chevron"
        size={15}
        aria-hidden="true"
      />
    </button>
  );
}

function PluginLibrarySkeleton() {
  return (
    <div
      className="plugin-skeleton"
      role="status"
      aria-label="正在读取插件库"
    >
      {Array.from({ length: 8 }, (_, index) => (
        <span className="plugin-skeleton__row" key={index} aria-hidden="true">
          <span className="plugin-skeleton__icon" />
          <span className="plugin-skeleton__copy">
            <span />
            <span />
          </span>
        </span>
      ))}
    </div>
  );
}

function PluginDetailDialog({
  plugin,
  onClose,
}: {
  plugin: Plugin;
  onClose: () => void;
}) {
  const [details, setDetails] = useState<PluginDetails | null>(null);
  const [error, setError] = useState<string | null>(null);
  const sourceUrl = safeExternalUrl(plugin.source_url);

  useEffect(() => {
    if (plugin.kind === "mcp") {
      setDetails(null);
      setError(null);
      return;
    }
    const controller = new AbortController();
    setDetails(null);
    setError(null);
    getPluginDetails(plugin.id, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) {
          setDetails(result);
        }
      })
      .catch((requestError: unknown) => {
        if (!controller.signal.aborted && !isAbortError(requestError)) {
          setError(errorMessage(requestError));
        }
      });
    return () => controller.abort();
  }, [plugin.id, plugin.kind]);

  return (
    <Dialog
      title={plugin.name}
      description={plugin.description || "未提供能力说明。"}
      icon={
        <span
          className={cx(
            "plugin-dialog-icon",
            `plugin-dialog-icon--${plugin.kind}`,
          )}
        >
          {pluginKindIcon(plugin.kind, 19)}
        </span>
      }
      onClose={onClose}
      size="large"
      footer={
        <>
          {sourceUrl ? (
            <a
              className="secondary-button"
              href={sourceUrl}
              target="_blank"
              rel="noreferrer noopener"
            >
              <ExternalLink size={14} />
              打开来源
            </a>
          ) : null}
          <button type="button" className="primary-button" onClick={onClose}>
            完成
          </button>
        </>
      }
    >
      <div className="plugin-detail">
        <div className="plugin-detail__meta">
          <span
            className={cx(
              "plugin-detail__kind",
              `plugin-detail__kind--${plugin.kind}`,
            )}
          >
            {pluginKindLabel(plugin.kind)}
          </span>
          <span>{plugin.source_label || "Nexora 内置"}</span>
          {plugin.license ? <span>许可 {plugin.license}</span> : null}
          {sourceUrl ? <span>外部来源</span> : null}
        </div>

        {plugin.kind === "skill" ? (
          <>
            {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
            {!details && !error ? (
              <div className="plugin-detail__loading">
                <Spinner size={16} />
                正在读取规则内容
              </div>
            ) : null}
            {details?.content ? (
              <div className="plugin-detail__document">
                <MarkdownMessage
                  content={stripSkillFrontmatter(details.content)}
                />
              </div>
            ) : details && !error ? (
              <InlineNotice tone="neutral">
                这个 Skill 没有返回可预览的 Markdown 内容。
              </InlineNotice>
            ) : null}
          </>
        ) : plugin.kind === "tool" ? (
          <>
            {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
            {!details && !error ? (
              <div className="plugin-detail__loading">
                <Spinner size={16} />
                正在读取函数签名
              </div>
            ) : null}
            {details?.tool_function ? (
              <ToolContract contract={details.tool_function} />
            ) : details && !error ? (
              <InlineNotice tone="neutral">
                这个工具没有返回可展示的函数签名。
              </InlineNotice>
            ) : null}
            <p className="plugin-detail__footnote">
              在智能体「当前配置」中启用后，Agent 才能调用该函数。
            </p>
          </>
        ) : (
          <div className="plugin-detail__hint">
            <span className="plugin-detail__hint-icon">
              {pluginKindIcon(plugin.kind, 17)}
            </span>
            <div>
              <strong>在 MCP 配置中连接</strong>
              <p>
                打开智能体的「当前配置」，在 MCP
                列表中勾选已连接的服务，下一次执行即可调用。
              </p>
            </div>
          </div>
        )}
      </div>
    </Dialog>
  );
}

function ToolContract({
  contract,
}: {
  contract: NonNullable<PluginDetails["tool_function"]>;
}) {
  return (
    <section className="tool-contract" aria-label="工具函数签名">
      <div className="tool-contract__signature-card">
        <div className="tool-contract__signature-heading">
          <span>函数签名</span>
          <code>{contract.module}</code>
        </div>
        <pre className="tool-contract__signature">
          <code>
            {contract.decorators.map((decorator) => (
              <span className="tool-contract__decorator" key={decorator}>
                {decorator}
              </span>
            ))}
            <span>{contract.signature}</span>
          </code>
        </pre>
      </div>

      <section className="tool-contract__section">
        <div className="tool-contract__section-heading">
          <h3>参数注解</h3>
          <span>
            {contract.parameters.length > 0
              ? `${contract.parameters.length} 个参数`
              : "无参数"}
          </span>
        </div>
        {contract.parameters.length > 0 ? (
          <div className="tool-contract__parameters">
            <div className="tool-contract__parameter-head" aria-hidden="true">
              <span>参数</span>
              <span>类型</span>
              <span>默认值</span>
            </div>
            {contract.parameters.map((parameter) => (
              <div
                className="tool-contract__parameter-row"
                key={parameter.name}
              >
                <code>{parameter.name}</code>
                <code>{parameter.annotation || "未注解"}</code>
                <span
                  className={cx(
                    "tool-contract__default",
                    parameter.required && "is-required",
                  )}
                >
                  {parameter.default ?? (parameter.required ? "必填" : "—")}
                </span>
              </div>
            ))}
          </div>
        ) : (
          <p className="tool-contract__empty">这个函数没有对外参数。</p>
        )}
      </section>

      {contract.docstring ? (
        <section className="tool-contract__section">
          <div className="tool-contract__section-heading">
            <h3>代码注解</h3>
          </div>
          <p className="tool-contract__docstring">{contract.docstring}</p>
        </section>
      ) : null}
    </section>
  );
}

function pluginKindIcon(kind: Plugin["kind"], size: number) {
  if (kind === "mcp") {
    return <Plug size={size} aria-hidden="true" />;
  }
  if (kind === "tool") {
    return <Wrench size={size} aria-hidden="true" />;
  }
  return <BookOpen size={size} aria-hidden="true" />;
}

function pluginKindLabel(kind: Plugin["kind"]): string {
  if (kind === "skill") {
    return "Skill";
  }
  if (kind === "tool") {
    return "工具";
  }
  return "MCP";
}

function safeExternalUrl(value: string | undefined): string | null {
  if (!value) {
    return null;
  }
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:"
      ? url.toString()
      : null;
  } catch {
    return null;
  }
}

function stripSkillFrontmatter(content: string): string {
  return content.replace(/^---\r?\n[\s\S]*?\r?\n---\r?\n?/, "");
}

function pluginLabels(ids: string[], library: LibraryData): string {
  return ids
    .map((id) => {
      const plugin = library.plugins.find((item) => item.id === id);
      return pluginDisplayName(plugin ?? { id, name: id });
    })
    .join("、");
}
