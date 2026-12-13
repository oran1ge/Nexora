import type {
  AgentDraft,
  AgentModelOptions,
  ArtifactContent,
  BranchChanges,
  ChatImageAttachment,
  ChatModelSelection,
  Collaboration,
  Combination,
  DailyAgent,
  DailyAgentUpdate,
  DocumentStatus,
  DocumentTrust,
  DocumentVersion,
  FileDiff,
  Handoff,
  LibraryAgent,
  LibraryDraft,
  LibraryData,
  MessageDelivery,
  ModelSettings,
  ModelDiscoveryResult,
  ModelPreviewResult,
  OutputTokenParameter,
  PluginDetails,
  Project,
  ProjectAgent,
  ProjectAgentUpdate,
  ProjectDirectoryListing,
  ProjectFilePreview,
  Session,
  SessionMessages,
  WorkspaceData,
} from "./types";

export class ApiError extends Error {
  readonly status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

interface RequestOptions {
  method?: string;
  body?: unknown;
  signal?: AbortSignal;
}

function readDetail(payload: unknown): string | null {
  if (!payload || typeof payload !== "object" || !("detail" in payload)) {
    return null;
  }

  const detail = payload.detail;
  if (typeof detail === "string") {
    return detail;
  }
  if (Array.isArray(detail)) {
    const messages = detail.flatMap((item) => {
      if (!item || typeof item !== "object" || !("msg" in item)) {
        return [];
      }
      return typeof item.msg === "string" ? [item.msg] : [];
    });
    return messages.join("；") || null;
  }
  return null;
}

async function request<T>(
  path: string,
  { method = "GET", body, signal }: RequestOptions = {},
): Promise<T> {
  const multipart = body instanceof FormData;
  const response = await fetch(path, {
    method,
    signal,
    headers: body === undefined || multipart ? undefined : { "Content-Type": "application/json" },
    body: multipart ? body : JSON.stringify(body),
  });

  if (response.status === 204) {
    return undefined as T;
  }

  const contentType = response.headers.get("content-type") ?? "";
  const payload: unknown = contentType.includes("application/json")
    ? await response.json()
    : await response.text();

  if (!response.ok) {
    const detail =
      readDetail(payload) ||
      (typeof payload === "string" && payload.trim()) ||
      `请求失败（${response.status}）`;
    throw new ApiError(detail, response.status);
  }

  return payload as T;
}

function arrayOrEmpty<T>(value: T[] | null | undefined): T[] {
  return Array.isArray(value) ? value : [];
}

function normalizeWorkspace(data: Partial<WorkspaceData>): WorkspaceData {
  if (!data.model) {
    throw new ApiError("工作区数据缺少模型信息", 500);
  }
  const projects = arrayOrEmpty(data.projects);
  return {
    project: data.project ?? null,
    projects: projects.length > 0 ? projects : data.project ? [data.project] : [],
    model: data.model,
    agents: arrayOrEmpty(data.agents),
    sessions: arrayOrEmpty(data.sessions),
    deleted_sessions: arrayOrEmpty(data.deleted_sessions),
    collaborations: arrayOrEmpty(data.collaborations),
    plans: arrayOrEmpty(data.plans),
    handoffs: arrayOrEmpty(data.handoffs),
    artifacts: arrayOrEmpty(data.artifacts),
    archive_downloads: arrayOrEmpty(data.archive_downloads),
    active_orchestrator_session_id: data.active_orchestrator_session_id ?? null,
    daily:
      data.daily?.agent && data.daily.agent.id
        ? {
            agent: data.daily.agent,
            sessions: arrayOrEmpty(data.daily.sessions),
          }
        : null,
  };
}

function normalizeLibrary(data: Partial<LibraryData>): LibraryData {
  return {
    agents: arrayOrEmpty(data.agents),
    combinations: arrayOrEmpty(data.combinations),
    plugins: arrayOrEmpty(data.plugins),
  };
}

export async function getWorkspace(
  projectId?: string | null,
  signal?: AbortSignal,
): Promise<WorkspaceData> {
  const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  const data = await request<Partial<WorkspaceData>>(`/api/workspace${query}`, { signal });
  return normalizeWorkspace(data);
}

export function updateDailyAgent(input: DailyAgentUpdate): Promise<DailyAgent> {
  return request("/api/daily/agent", { method: "PATCH", body: input });
}

export async function getLibrary(signal?: AbortSignal): Promise<LibraryData> {
  const data = await request<Partial<LibraryData>>("/api/library", { signal });
  return normalizeLibrary(data);
}

interface ModelProviderInput {
  name: string;
  base_url: string;
  api_key?: string | null;
}

interface RegisteredModelInput extends AgentModelOptions {
  name?: string | null;
  reasoning?: string;
  output_token_parameter?: OutputTokenParameter | null;
}

const SETTINGS_PROVIDERS_PATH = "/api/settings/providers";
const SETTINGS_MODELS_PATH = "/api/settings/models";

export function getModelSettings(signal?: AbortSignal): Promise<ModelSettings> {
  return request(SETTINGS_MODELS_PATH, { signal });
}

export function createModelProvider(input: ModelProviderInput & { id: string }): Promise<ModelSettings> {
  return request(SETTINGS_PROVIDERS_PATH, { method: "POST", body: input });
}

export function updateModelProvider(id: string, input: Partial<ModelProviderInput>): Promise<ModelSettings> {
  return request(`${SETTINGS_PROVIDERS_PATH}/${encodeURIComponent(id)}`, { method: "PATCH", body: input });
}

export function deleteModelProvider(id: string): Promise<ModelSettings> {
  return request(`${SETTINGS_PROVIDERS_PATH}/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export function discoverProviderModels(id: string): Promise<ModelDiscoveryResult> {
  return request(`${SETTINGS_PROVIDERS_PATH}/${encodeURIComponent(id)}/models`, { method: "POST" });
}

/**
 * 仅列出服务商返回的模型，不写库。用于让用户勾选要添加哪些模型。
 */
export function previewProviderModels(id: string): Promise<ModelPreviewResult> {
  return request(
    `${SETTINGS_PROVIDERS_PATH}/${encodeURIComponent(id)}/models/preview`,
    { method: "POST" },
  );
}

/**
 * 批量添加用户勾选的模型。只添加 model_ids 里列出的模型。
 */
export function addProviderModels(
  id: string,
  modelIds: string[],
): Promise<ModelDiscoveryResult> {
  return request(
    `${SETTINGS_PROVIDERS_PATH}/${encodeURIComponent(id)}/models/add`,
    { method: "POST", body: { model_ids: modelIds } },
  );
}

export function createRegisteredModel(input: RegisteredModelInput & {
  provider_id: string;
  model_id: string;
}): Promise<ModelSettings> {
  return request(SETTINGS_MODELS_PATH, { method: "POST", body: input });
}

export function updateRegisteredModel(id: string, input: RegisteredModelInput): Promise<ModelSettings> {
  return request(`${SETTINGS_MODELS_PATH}/${encodeURIComponent(id)}`, { method: "PATCH", body: input });
}

export function deleteRegisteredModel(id: string): Promise<ModelSettings> {
  return request(`${SETTINGS_MODELS_PATH}/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export function setWorkspaceDefaultModel(modelId: string | null): Promise<ModelSettings> {
  return request("/api/settings/default-model", { method: "PUT", body: { model_id: modelId } });
}

export function createProject(input: {
  name: string;
  agent_ids?: string[];
  combination_id?: string;
  workspace_path?: string | null;
}): Promise<Project> {
  return request<Project>("/api/projects", { method: "POST", body: input });
}

export function updateProject(
  projectId: string,
  input: { auto_add?: boolean; workspace_path?: string | null },
): Promise<Project> {
  return request<Project>(`/api/projects/${encodeURIComponent(projectId)}`, {
    method: "PATCH",
    body: input,
  });
}

export function deleteProject(projectId: string): Promise<Project> {
  return request(`/api/projects/${encodeURIComponent(projectId)}`, { method: "DELETE" });
}

export function pickProjectFolder(): Promise<{ path: string | null }> {
  return request("/api/project-folders/pick", { method: "POST", body: {} });
}

export function addProjectAgent(
  projectId: string,
  agentId: string,
): Promise<ProjectAgent> {
  return request<ProjectAgent>(
    `/api/projects/${encodeURIComponent(projectId)}/agents`,
    { method: "POST", body: { agent_id: agentId } },
  );
}

export function syncProjectAgentTemplate(projectId: string, agentId: string): Promise<ProjectAgent> {
  return request(
    `/api/projects/${encodeURIComponent(projectId)}/agents/${encodeURIComponent(agentId)}/sync-template`,
    { method: "POST" },
  );
}

export function updateProjectAgent(
  projectId: string,
  agentId: string,
  input: ProjectAgentUpdate,
): Promise<ProjectAgent> {
  return request<ProjectAgent>(
    `/api/projects/${encodeURIComponent(projectId)}/agents/${encodeURIComponent(agentId)}`,
    { method: "PATCH", body: input },
  );
}

export function createLibraryAgent(input: AgentDraft): Promise<LibraryAgent> {
  return request<LibraryAgent>("/api/library/agents", {
    method: "POST",
    body: input,
  });
}

export function updateLibraryAgent(
  agentId: string,
  input: ProjectAgentUpdate,
): Promise<LibraryAgent> {
  return request<LibraryAgent>(
    `/api/library/agents/${encodeURIComponent(agentId)}`,
    { method: "PATCH", body: input },
  );
}

export function deleteLibraryAgent(agentId: string): Promise<void> {
  return request<void>(
    `/api/library/agents/${encodeURIComponent(agentId)}`,
    { method: "DELETE" },
  );
}

export function getPluginDetails(
  pluginId: string,
  signal?: AbortSignal,
): Promise<PluginDetails> {
  return request<PluginDetails>(
    `/api/library/plugins/${encodeURIComponent(pluginId)}`,
    { signal },
  );
}

export function createCombination(input: {
  name: string;
  agent_ids: string[];
}): Promise<Combination> {
  return request<Combination>("/api/library/combinations", {
    method: "POST",
    body: input,
  });
}

export function updateCombination(
  combinationId: string,
  agentIds: string[],
): Promise<Combination> {
  return request<Combination>(
    `/api/library/combinations/${encodeURIComponent(combinationId)}`,
    { method: "PATCH", body: { agent_ids: agentIds } },
  );
}

export function deleteCombination(combinationId: string): Promise<void> {
  return request<void>(
    `/api/library/combinations/${encodeURIComponent(combinationId)}`,
    { method: "DELETE" },
  );
}

export function updateCombinationMember(
  combinationId: string,
  agentId: string,
  input: ProjectAgentUpdate,
): Promise<LibraryAgent> {
  return request<LibraryAgent>(
    `/api/library/combinations/${encodeURIComponent(combinationId)}/agents/${encodeURIComponent(agentId)}`,
    { method: "PATCH", body: input },
  );
}

export function renameSession(sessionId: string, title: string): Promise<Session> {
  return request<Session>(`/api/sessions/${encodeURIComponent(sessionId)}`, {
    method: "PATCH",
    body: { title },
  });
}

export function deleteSession(sessionId: string): Promise<Session> {
  return request(`/api/sessions/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
}

export function getSessionMessages(
  sessionId: string,
  signal?: AbortSignal,
): Promise<SessionMessages> {
  return request<SessionMessages>(
    `/api/sessions/${encodeURIComponent(sessionId)}/messages`,
    { signal },
  );
}

export function getReferencedToolResult(sessionId: string, handoffId: string, resultId: string) {
  const session = encodeURIComponent(sessionId);
  const handoff = encodeURIComponent(handoffId);
  const result = encodeURIComponent(resultId);
  return request<{ content: string }>(`/api/sessions/${session}/handoffs/${handoff}/tool-results/${result}`);
}

export function sessionAttachmentUrl(
  sessionId: string,
  attachmentId: string,
): string {
  return `/api/sessions/${encodeURIComponent(sessionId)}/attachments/${encodeURIComponent(attachmentId)}`;
}

export async function uploadSessionAttachment(
  sessionId: string,
  file: File,
  signal?: AbortSignal,
): Promise<ChatImageAttachment> {
  const formData = new FormData();
  formData.append("file", file);
  const response = await fetch(
    `/api/sessions/${encodeURIComponent(sessionId)}/attachments`,
    {
      method: "POST",
      body: formData,
      signal,
    },
  );
  const contentType = response.headers.get("content-type") ?? "";
  const payload: unknown = contentType.includes("application/json")
    ? await response.json()
    : await response.text();

  if (!response.ok) {
    const detail =
      readDetail(payload) ||
      (typeof payload === "string" && payload.trim()) ||
      `图片上传失败（${response.status}）`;
    throw new ApiError(detail, response.status);
  }

  return payload as ChatImageAttachment;
}

export function deleteSessionAttachment(
  sessionId: string,
  attachmentId: string,
): Promise<void> {
  return request<void>(
    `/api/sessions/${encodeURIComponent(sessionId)}/attachments/${encodeURIComponent(attachmentId)}`,
    { method: "DELETE" },
  );
}

interface SendMessageInput {
  content: string;
  wait: false;
  delivery: MessageDelivery;
  artifact_id?: string;
  attachment_ids?: string[];
  model_selection?: ChatModelSelection | null;
}

export function sendMessage(sessionId: string, input: SendMessageInput): Promise<SessionMessages> {
  return sendMessageWithAttachmentReconciliation(sessionId, input);
}

export async function sendFirstMessage(
  sessionId: string,
  input: {
    content: string;
    images: File[];
    projectId?: string;
    agentId?: string;
    mode?: "chat" | "collaboration";
    artifactId?: string | null;
    modelSelection?: ChatModelSelection | null;
  },
): Promise<SessionMessages> {
  const form = new FormData();
  form.set("session_id", sessionId);
  form.set("content", input.content);
  if (input.projectId) form.set("project_id", input.projectId);
  if (input.agentId) form.set("agent_id", input.agentId);
  if (input.mode) form.set("mode", input.mode);
  if (input.artifactId) form.set("artifact_id", input.artifactId);
  if (input.modelSelection) form.set("model_selection", JSON.stringify(input.modelSelection));
  for (const image of input.images) form.append("images", image);

  try {
    return await request<SessionMessages>("/api/sessions/first-message", { method: "POST", body: form });
  } catch (error: unknown) {
    if (!isAmbiguousSendError(error)) throw error;
    try {
      const transcript = await getSessionMessages(sessionId);
      const first = transcript.messages.find((message) => message.role === "user" && !message.coordination);
      const agentId = input.mode === "collaboration" ? "orchestrator" : input.agentId;
      if (
        !transcript.session.deleted_at && transcript.session.project_id === (input.projectId ?? null) &&
        (!agentId || transcript.session.agent_id === agentId) && first?.content === input.content &&
        (first.artifact_id ?? null) === (input.artifactId ?? null) &&
        sameModelSelection(first.model_selection, input.modelSelection) &&
        (first.attachments?.length ?? 0) === input.images.length
      ) {
        return transcript;
      }
    } catch {}
    throw error;
  }
}

function isAmbiguousSendError(error: unknown): boolean {
  return error instanceof ApiError
    ? error.status === 409 || error.status >= 500
    : true;
}

export function sameModelSelection(left?: ChatModelSelection | null, right?: ChatModelSelection | null): boolean {
  return left?.model_id === right?.model_id && left?.effort === right?.effort;
}

async function sendMessageWithAttachmentReconciliation(
  sessionId: string,
  input: SendMessageInput,
): Promise<SessionMessages> {
  const attachmentIds = input.attachment_ids ?? [];
  try {
    return await request<SessionMessages>(
      `/api/sessions/${encodeURIComponent(sessionId)}/messages`,
      { method: "POST", body: input },
    );
  } catch (error: unknown) {
    if (attachmentIds.length === 0 || !isAmbiguousSendError(error)) {
      throw error;
    }

    try {
      const transcript = await getSessionMessages(sessionId);
      const expectedContent = input.content.trim();
      const expectedArtifactId = input.artifact_id ?? null;
      const accepted = transcript.messages.some((message) => {
        const messageAttachmentIds = (message.attachments ?? []).map(
          (attachment) => attachment.id,
        );
        return (
          message.role === "user" &&
          message.content.trim() === expectedContent &&
          (message.artifact_id ?? null) === expectedArtifactId &&
          sameModelSelection(message.model_selection, input.model_selection) &&
          messageAttachmentIds.length === attachmentIds.length &&
          messageAttachmentIds.every(
            (attachmentId, index) => attachmentId === attachmentIds[index],
          )
        );
      });
      if (accepted) {
        return transcript;
      }
    } catch {}

    throw error;
  }
}

export function stopSession(sessionId: string, handoffId?: string): Promise<{ stopped: boolean; paused: boolean }> {
  const query = handoffId ? `?handoff_id=${encodeURIComponent(handoffId)}` : "";
  return request<{ stopped: boolean; paused: boolean }>(
    `/api/sessions/${encodeURIComponent(sessionId)}/stop${query}`,
    { method: "POST" },
  );
}

export function openDailySessionFolder(
  sessionId: string,
): Promise<{ opened: boolean }> {
  return request<{ opened: boolean }>(
    `/api/daily/sessions/${encodeURIComponent(sessionId)}/open-folder`,
    { method: "POST" },
  );
}

export function decideDailyLibraryDraft(
  sessionId: string,
  draftId: string,
  input: {
    action: "save" | "discard";
    payload?: Record<string, unknown>;
  },
): Promise<LibraryDraft> {
  return request<LibraryDraft>(
    `/api/daily/sessions/${encodeURIComponent(sessionId)}/library-drafts/${encodeURIComponent(draftId)}`,
    { method: "PATCH", body: input },
  );
}

export function startCollaboration(
  sessionId: string,
  input: { content: string; artifact_id?: string; model_selection?: ChatModelSelection | null },
): Promise<Collaboration> {
  return request<Collaboration>(
    `/api/sessions/${encodeURIComponent(sessionId)}/collaborations`,
    { method: "POST", body: input },
  );
}

export function stopCollaboration(
  collaborationId: string,
): Promise<Collaboration> {
  return request<Collaboration>(
    `/api/collaborations/${encodeURIComponent(collaborationId)}/stop`,
    { method: "POST" },
  );
}

export function resumeCollaboration(
  collaborationId: string,
): Promise<Collaboration> {
  return request<Collaboration>(
    `/api/collaborations/${encodeURIComponent(collaborationId)}/resume`,
    { method: "POST" },
  );
}

export function resumeHandoff(handoffId: string): Promise<{ resumed: boolean }> {
  return request<{ resumed: boolean }>(
    `/api/handoffs/${encodeURIComponent(handoffId)}/resume`,
    { method: "POST" },
  );
}

export function decideHandoff(
  handoffId: string,
  approve: boolean,
): Promise<Handoff> {
  return request<Handoff>(
    `/api/handoffs/${encodeURIComponent(handoffId)}/decision`,
    { method: "POST", body: { approve } },
  );
}

export function getArtifact(
  artifactId: string,
  signal?: AbortSignal,
): Promise<ArtifactContent> {
  return request<ArtifactContent>(
    `/api/artifacts/${encodeURIComponent(artifactId)}`,
    { signal },
  );
}

interface DocumentFilters {
  query?: string;
  status?: DocumentStatus;
  type?: string;
  scope?: string;
  tag?: string;
  trust?: DocumentTrust;
  document_id?: string;
  source_path?: string;
  offset?: number;
  limit?: number;
}

interface DocumentReviewInput {
  status?: DocumentStatus;
  trust?: DocumentTrust;
  note: string;
}

function projectDocumentsPath(projectId: string): string {
  return `/api/projects/${encodeURIComponent(projectId)}/documents`;
}

export function getProjectDocuments(
  projectId: string,
  filters: DocumentFilters,
  signal?: AbortSignal,
): Promise<{ documents: DocumentVersion[]; has_more: boolean }> {
  const params = new URLSearchParams();
  for (const [name, value] of Object.entries(filters)) {
    if (value !== undefined && value !== "") params.set(name, String(value));
  }
  const query = params.toString();
  return request(projectDocumentsPath(projectId) + (query ? `?${query}` : ""), { signal });
}

export function registerProjectDocument(projectId: string, path: string): Promise<DocumentVersion> {
  return request(projectDocumentsPath(projectId), { method: "POST", body: { path } });
}

export function updateProjectDocument(
  projectId: string,
  artifactId: string,
  input: DocumentReviewInput,
): Promise<DocumentVersion> {
  return request(`${projectDocumentsPath(projectId)}/${encodeURIComponent(artifactId)}`, {
    method: "PATCH",
    body: input,
  });
}

export function getBranchChanges(
  projectId: string,
  signal?: AbortSignal,
): Promise<BranchChanges> {
  return request<BranchChanges>(
    `/api/projects/${encodeURIComponent(projectId)}/branch-changes`,
    { signal },
  );
}

export function getWorkingTreeChanges(
  projectId: string,
  signal?: AbortSignal,
): Promise<BranchChanges> {
  return request<BranchChanges>(
    `/api/projects/${encodeURIComponent(projectId)}/working-tree-changes`,
    { signal },
  );
}

export function getBranchFileDiff(
  projectId: string,
  path: string,
  revision: string,
  signal?: AbortSignal,
): Promise<FileDiff> {
  const query = new URLSearchParams({ path, revision }).toString();
  return request<FileDiff>(
    `/api/projects/${encodeURIComponent(projectId)}/branch-changes/file?${query}`,
    { signal },
  );
}

export function getWorkingTreeFileDiff(
  projectId: string,
  path: string,
  signal?: AbortSignal,
): Promise<FileDiff> {
  const query = new URLSearchParams({ path }).toString();
  return request<FileDiff>(
    `/api/projects/${encodeURIComponent(projectId)}/working-tree-changes/file?${query}`,
    { signal },
  );
}

export function getProjectFiles(
  projectId: string,
  directory = ".",
  signal?: AbortSignal,
): Promise<ProjectDirectoryListing> {
  const query = new URLSearchParams({ directory }).toString();
  return request<ProjectDirectoryListing>(
    `/api/projects/${encodeURIComponent(projectId)}/files?${query}`,
    { signal },
  );
}

export function getProjectFilePreview(
  projectId: string,
  path: string,
  signal?: AbortSignal,
): Promise<ProjectFilePreview> {
  const query = new URLSearchParams({ path }).toString();
  return request<ProjectFilePreview>(
    `/api/projects/${encodeURIComponent(projectId)}/files/preview?${query}`,
    { signal },
  );
}

export function getTurnFileDiff(
  sessionId: string,
  jobId: number,
  path: string,
  signal?: AbortSignal,
): Promise<FileDiff> {
  const query = new URLSearchParams({ path }).toString();
  return request<FileDiff>(
    `/api/sessions/${encodeURIComponent(sessionId)}/changes/${jobId}?${query}`,
    { signal },
  );
}
