export type ViewName = "daily" | "workspace" | "agents" | "plugins";

export interface Project {
  id: string;
  name: string;
  auto_add: boolean;
  created_at: string;
  workspace_path?: string | null;
}

export interface AgentModelOptions {
  max_output_tokens?: number | null;
  request_timeout_seconds?: number | null;
  thinking_mode?: "enabled" | "disabled" | null;
}

export interface ModelReference {
  id: string;
  name: string;
  model_id: string;
  reasoning_efforts?: ReasoningEffort[];
}

export type ReasoningEffort = "none" | "minimal" | "low" | "medium" | "high" | "xhigh" | "max";

export interface ChatModelSelection {
  model_id: string;
  effort: ReasoningEffort | null;
}

export interface WorkspaceModel {
  id: string;
  options?: ModelReference[];
}

export interface ModelProvider {
  id: string;
  name: string;
  base_url: string;
  has_api_key: boolean;
  built_in: boolean;
}

export type OutputTokenParameter = "max_tokens" | "max_completion_tokens";

export interface RegisteredModel extends ModelReference, Required<AgentModelOptions> {
  provider_id: string;
  default_max_output_tokens: number;
  output_token_parameter: OutputTokenParameter | null;
  reasoning: string;
  built_in: boolean;
}

export interface ModelSettings {
  default_model_id: string;
  fallback_model_id: string;
  providers: ModelProvider[];
  models: RegisteredModel[];
}

export interface ModelDiscoveryResult {
  settings: ModelSettings;
  returned_count: number;
  added_count: number;
}

/** 服务商返回的单个可选模型，用于勾选添加前的预览。 */
export interface PreviewModel {
  /** Nexora 侧的完整模型 ID，添加时原样回传。 */
  model_id: string;
  /** 服务商返回的原始 ID。 */
  wire_id: string;
  /** 展示用名称。 */
  name: string;
  /** 该模型是否已在库中，已存在的不必再勾选。 */
  already_added: boolean;
}

export interface ModelPreviewResult {
  provider_id: string;
  models: PreviewModel[];
}

export interface ProjectAgent extends AgentModelOptions {
  id: string;
  name: string;
  role: string;
  instruction: string;
  system_prompt: string;
  project_id: string;
  model: string;
  configured_model: string;
  skill_ids: string[];
  mcp_ids: string[];
  tool_ids: string[];
  file_read_roots?: string[] | null;
  file_write_roots?: string[] | null;
  reasoning: string;
  reasoning_efforts?: ReasoningEffort[];
  subagents_enabled: boolean;
  running: boolean;
}

export interface Session {
  id: string;
  agent_id: string;
  project_id: string | null;
  title: string;
  created_at: string;
  /** 最后一条消息的时间；无消息时为 null。用于按最近活跃排序。 */
  last_message_at?: string | null;
  running: boolean;
  queued: number;
  running_handoff_id?: string | null;
  paused_handoff_id?: string | null;
  deleted_at?: string | null;
}

export interface DailyAgent
  extends Omit<ProjectAgent, "project_id"> {
  project_id: null;
}

export type DailyAgentUpdate = Partial<
  Pick<DailyAgent, "instruction" | "model" | "reasoning" | "skill_ids" | keyof AgentModelOptions>
>;

export interface DailySession extends Session {
  project_id: null;
  folder_available?: boolean;
}

export interface DailyWorkspace {
  agent: DailyAgent;
  sessions: DailySession[];
}

export type CollaborationStatus =
  | "running"
  | "paused"
  | "completed"
  | "stopped";

export interface Collaboration {
  id: string;
  title: string;
  status: CollaborationStatus;
  starter_session_id: string;
  orchestrator_session_id: string | null;
  summary: string | null;
  created_at: string;
  stage: string;
}

export type HandoffStatus =
  | "pending"
  | "needs_confirmation"
  | "queued"
  | "delivered"
  | "paused"
  | "completed"
  | "cancelled"
  | "failed";

export interface Handoff {
  id: string;
  collaboration_id: string;
  source_agent_id: string;
  source_session_id: string;
  target_agent_id: string;
  target_session_id: string | null;
  artifact_id: string | null;
  stage: string;
  status: HandoffStatus;
  reason: string;
  created_at: string;
  error?: string | null;
  todo_id?: string | null;
  result_artifact_id?: string | null;
  input_file_paths?: string[];
}

export type TodoStatus = "pending" | "in_progress" | "blocked" | "completed" | "cancelled";

export interface PlanTodo {
  id: string;
  title: string;
  status: TodoStatus;
  position: number;
}

export interface OrchestratorPlan {
  session_id: string;
  revision: number;
  updated_at: string | null;
  items: PlanTodo[];
}

export interface Artifact {
  id: string;
  name: string;
  kind: "markdown";
  agent_id: string;
  session_id: string | null;
  collaboration_id: string | null;
  created_at: string;
  size: number;
}

export interface ArtifactContent extends Artifact {
  content: string;
}

export type DocumentStatus = "draft" | "in_review" | "accepted" | "archived";
export type DocumentTrust = "unverified" | "verified";

export interface DocumentVersion {
  artifact_id: string;
  document_id: string;
  version: number;
  title: string;
  type: string;
  summary: string;
  tags: string[];
  scope: string[];
  dependencies: string[];
  status: DocumentStatus;
  trust: DocumentTrust;
  source_path: string;
  created_at: string;
  owner: string | null;
  review_note: string | null;
  reviewed_at: string | null;
  review_required: boolean;
}

export type AgentActivityKind = "thinking" | "tool" | "note" | "reflection";
export type AgentActivityStatus = "running" | "completed" | "failed";

export interface Activity {
  id: string;
  kind: AgentActivityKind;
  label: string;
  status: AgentActivityStatus;
  detail: string;
  elapsed_ms: number | null;
}

export interface ChatImageAttachment {
  id: string;
  filename: string;
  mime_type: string;
  size: number;
  width: number;
  height: number;
  type?: string;
}

export type PendingImageStatus =
  | "ready"
  | "uploading"
  | "uploaded"
  | "removing"
  | "failed";

export interface PendingImageAttachment {
  localId: string;
  file: File;
  previewUrl: string;
  status: PendingImageStatus;
  sessionId?: string;
  uploaded?: ChatImageAttachment;
  error?: string;
}

export type MessageDelivery = "queue" | "interrupt";

export type AgentProcessPhase =
  | "waiting"
  | "thinking"
  | "tool"
  | "writing"
  | "completed"
  | "interrupted";

export interface ModelUsageSample {
  model: string;
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number | null;
  context_window: number | null;
  decode_ms: number | null;
  sampled_at: string;
}

export interface AgentProcess {
  phase: AgentProcessPhase;
  activities: Activity[];
  elapsed_ms: number | null;
  model_usage?: { steps: number; samples: ModelUsageSample[] } | null;
}

export type SessionReferenceRecord =
  | { kind: "user" | "assignment" | "receipt" | "note" | "reflection" | "reply"; text: string }
  | {
      kind: "tool";
      name: string;
      arguments?: Record<string, string | number | boolean>;
      status: AgentActivityStatus;
      result_id?: string;
    };

export interface SessionReference {
  session_id: string;
  agent_id?: string;
  source_deleted?: boolean;
  turns: { turn_id: number; records: SessionReferenceRecord[] }[];
}

export interface Message {
  id: string;
  role: "user" | "assistant";
  content: string;
  model_selection?: ChatModelSelection;
  created_at: string;
  status?: "queued" | "running" | "paused" | "failed" | "cancelled";
  has_dispatch?: boolean;
  process?: AgentProcess;
  artifact_id?: string;
  error?: string;
  session_reference?: SessionReference;
  reflection?: "tool_result";
  dispatch_reflection?: string;
  coordination?: {
    kind: "assignment" | "dispatch" | "report";
    handoff_id: string;
    agent_id: string;
    session_id: string | null;
    status?: HandoffStatus;
  };
  library_drafts?: LibraryDraft[];
  room_session?: {
    id: string;
    title: string;
    project_id: string;
    status: "running" | "paused" | "completed";
  };
  room_receipt?: {
    id: string;
    title: string;
    project_id?: string;
  };
  attachments?: ChatImageAttachment[];
  file_changes?: TurnFileChanges;
}

export type ChangedFileStatus = "added" | "modified" | "deleted";

export interface ChangedFile {
  path: string;
  status: ChangedFileStatus;
  additions: number;
  deletions: number;
  binary?: boolean;
}

export interface FileDiff {
  path: string;
  patch: string;
  truncated?: boolean;
}

export interface TurnFileChanges {
  job_id: number;
  files: ChangedFile[];
  truncated?: boolean;
  totals?: ChangeTotals;
}

export interface ChangeTotals {
  files: number;
  additions: number;
  deletions: number;
}

export interface BranchChanges {
  available: boolean;
  base: string | null;
  branch: string | null;
  revision: string | null;
  files: ChangedFile[];
  truncated?: boolean;
  reason?: string;
  totals?: ChangeTotals;
}

export interface ProjectFileEntry {
  path: string;
  name: string;
  type: "directory" | "file";
}

export interface ProjectDirectoryListing {
  directory: string;
  entries: ProjectFileEntry[];
  truncated: boolean;
}

export interface ProjectFilePreview {
  path: string;
  content: string;
}

export type LibraryDraftKind =
  | "create_agent"
  | "update_agent"
  | "create_combination";

export type LibraryDraftStatus = "pending" | "applied" | "discarded";

export interface LibraryDraft {
  id: string;
  kind: LibraryDraftKind;
  target_agent_id: string | null;
  title: string;
  payload: Record<string, unknown>;
  before: Record<string, unknown> | null;
  status: LibraryDraftStatus;
}

export interface WorkspaceData {
  project: Project | null;
  projects: Project[];
  model: WorkspaceModel;
  agents: ProjectAgent[];
  sessions: Session[];
  deleted_sessions: Session[];
  collaborations: Collaboration[];
  plans: OrchestratorPlan[];
  handoffs: Handoff[];
  artifacts: Artifact[];
  archive_downloads?: { label: string; href: string }[];
  active_orchestrator_session_id: string | null;
  daily: DailyWorkspace | null;
}

export interface LibraryAgent extends AgentModelOptions {
  id: string;
  name: string;
  role: string;
  instruction: string;
  system_prompt: string;
  model: string;
  configured_model: string;
  skill_ids: string[];
  mcp_ids: string[];
  tool_ids: string[];
  file_read_roots?: string[] | null;
  file_write_roots?: string[] | null;
  reasoning: string;
  subagents_enabled: boolean;
}

export interface Combination {
  id: string;
  name: string;
  description: string;
  agent_ids: string[];
  members: CombinationMember[];
}

export interface CombinationMember {
  agent_id: string;
  agent: LibraryAgent;
}

export interface Plugin {
  id: string;
  name: string;
  kind: "skill" | "mcp" | "tool";
  description: string;
  source_url?: string;
  source_label?: string;
  license?: string;
}

export interface ToolFunctionParameter {
  name: string;
  annotation: string | null;
  default: string | null;
  required: boolean;
}

export interface ToolFunctionContract {
  name: string;
  module: string;
  decorators: string[];
  signature: string;
  is_async: boolean;
  returns: string | null;
  parameters: ToolFunctionParameter[];
  docstring: string;
}

export interface PluginDetails extends Plugin {
  content?: string;
  tool_function?: ToolFunctionContract;
}

export interface LibraryData {
  agents: LibraryAgent[];
  combinations: Combination[];
  plugins: Plugin[];
}

export interface SessionMessages {
  session: Session;
  messages: Message[];
}

export interface AgentDraft extends AgentModelOptions {
  name: string;
  role: string;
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

export type ProjectAgentUpdate = Partial<
  Pick<
    ProjectAgent,
    | "model"
    | "instruction"
    | "skill_ids"
    | "mcp_ids"
    | "tool_ids"
    | "file_read_roots"
    | "file_write_roots"
    | "reasoning"
    | "subagents_enabled"
    | keyof AgentModelOptions
  >
>;

export const COLLABORATION_STATUS_LABELS: Record<CollaborationStatus, string> = {
  running: "进行中",
  paused: "已暂停",
  completed: "已完成",
  stopped: "已停止",
};

export const HANDOFF_STATUS_LABELS: Record<HandoffStatus, string> = {
  pending: "待调度",
  needs_confirmation: "待确认",
  queued: "已排队",
  delivered: "已送达",
  paused: "已暂停",
  completed: "已完成",
  cancelled: "已取消",
  failed: "失败",
};
