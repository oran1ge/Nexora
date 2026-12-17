import { Activity, FolderPlus, RotateCcw, TriangleAlert } from "lucide-react";
import {
  type CSSProperties,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import {
  addProjectAgent,
  ApiError,
  createCombination,
  createLibraryAgent,
  createProject,
  deleteCombination,
  deleteLibraryAgent,
  deleteProject,
  deleteSession,
  deleteSessionAttachment,
  decideHandoff,
  decideDailyLibraryDraft,
  getLibrary,
  getWorkspace,
  openDailySessionFolder,
  resumeCollaboration,
  resumeHandoff,
  sameModelSelection,
  sendFirstMessage,
  sendMessage,
  startCollaboration,
  stopCollaboration,
  stopSession,
  uploadSessionAttachment,
  updateDailyAgent,
  updateLibraryAgent,
  updateCombination,
  updateCombinationMember,
  updateProjectAgent,
  renameSession,
} from "./api";
import type { ComposerMode } from "./components/Composer";
import type { ComposerModelControls } from "./components/ComposerModelPicker";
import {
  chatImageFingerprint,
  isSupportedChatImage,
  MAX_CHAT_IMAGE_BYTES,
  MAX_CHAT_IMAGE_COUNT,
} from "./components/ChatImageAttachments";
import { DailyWorkspace } from "./components/DailyWorkspace";
import {
  type CreateProjectInput,
  AddMemberDialog,
  ConfirmActionDialog,
  CreateAgentDialog,
  CreateCombinationDialog,
  EditAgentConfiguration,
  ProjectCreateDialog,
  SessionDeleteDialog,
} from "./components/Dialogs";
import { ChatWorkspace } from "./components/ChatWorkspace";
import {
  ChangeReviewView,
  type ChangeScope,
} from "./components/change-review/ChangeReviewView";
import "./components/change-review/change-review.css";
import { ProjectFilesWorkspace } from "./components/ProjectFilesPanel";
import {
  type InspectorView,
  type WorkboardView,
  ProjectInspector,
  WORKBOARD_DRAWER_QUERY,
} from "./components/ProjectInspector";
import { Sidebar } from "./components/Sidebar";
import { RoomHistoryWorkspace } from "./components/RoomHistoryWorkspace";
import { RoomsWorkspace } from "./components/RoomsWorkspace";
import { ToastRegion } from "./components/ToastRegion";
import { BrandMark, EmptyState, Spinner } from "./components/ui";
import { useSessionMessages } from "./hooks/useSessionMessages";
import { useToasts } from "./hooks/useToasts";
import { listRooms, type RoomSummary } from "./studioApi";
import type {
  ChatModelSelection,
  AgentDraft,
  DailyAgentUpdate,
  DailySession,
  LibraryData,
  LibraryDraft,
  MessageDelivery,
  ModelSettings,
  PendingImageAttachment,
  Project,
  ProjectAgentUpdate,
  Session,
  TurnFileChanges,
  ViewName,
  WorkspaceData,
} from "./types";
import {
  cx,
  errorMessage,
  formatBytes,
  isAbortError,
  isOrchestratorName,
  sortByCreatedAtDesc,
} from "./utils";
import {
  AgentsLibraryView,
  PluginsLibraryView,
} from "./views/LibraryViews";
import { SettingsView } from "./views/SettingsView";
import "./components/file-changes.css";

type DialogState =
  | { kind: "project"; combinationId?: string }
  | { kind: "delete-project"; project: Project }
  | { kind: "delete-session"; session: Session }
  | { kind: "add-member" }
  | { kind: "create-agent" }
  | { kind: "create-combination" }
  | null;

const EMPTY_LIBRARY: LibraryData = {
  agents: [],
  combinations: [],
  plugins: [],
};

type LastChatSelection =
  | { scope: "daily"; sessionId: string | null }
  | { scope: "project"; projectId: string; sessionId: string | null; agentId?: string };

interface RoomTarget {
  id: string;
  projectId: string;
  title: string;
}

type RoomWorkspaceLocation = {
  sourceProjectId: string;
  sourceSessionId: string | null;
} & (
  | { kind: "room"; room: RoomTarget }
  | { kind: "history"; room: RoomTarget | null }
);

interface ProjectAgentEditor {
  projectId: string;
  agentId: string;
  sessionId: string | null;
}

interface ChangeReviewRequest {
  projectId: string;
  sessionId: string | null;
  sequence: number;
  scope: ChangeScope;
  path?: string;
  turn?: TurnFileChanges;
  fromWorkboard?: boolean;
}

function readLastChatSelection(): LastChatSelection | null {
  try {
    const stored = window.localStorage.getItem("nexora:last-chat:v1");
    if (!stored) {
      return null;
    }
    const parsed: unknown = JSON.parse(stored);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return null;
    }
    if (
      "scope" in parsed &&
      parsed.scope === "daily" &&
      (!("sessionId" in parsed) ||
        parsed.sessionId === null ||
        typeof parsed.sessionId === "string")
    ) {
      return {
        scope: "daily",
        sessionId:
          "sessionId" in parsed && typeof parsed.sessionId === "string"
            ? parsed.sessionId
            : null,
      };
    }
    if (
      "scope" in parsed &&
      parsed.scope === "project" &&
      "projectId" in parsed &&
      typeof parsed.projectId === "string" &&
      (!("sessionId" in parsed) ||
        parsed.sessionId === null ||
        typeof parsed.sessionId === "string")
    ) {
      return {
        scope: "project",
        projectId: parsed.projectId,
        sessionId:
          "sessionId" in parsed && typeof parsed.sessionId === "string"
            ? parsed.sessionId
            : null,
        agentId: "agentId" in parsed && typeof parsed.agentId === "string" ? parsed.agentId : undefined,
      };
    }
  } catch {
    // Fall back to a fresh daily composer.
  }
  return null;
}

function projectDraftKey(sessionId: string): string {
  return sessionId;
}

function newProjectDraftKey(projectId: string, agentId: string): string {
  return `project:new:${projectId}:${agentId}`;
}

function dailyDraftKey(sessionId: string | null): string {
  return sessionId ? `daily:${sessionId}` : "daily:new";
}

function sessionIdFromAttachmentScope(scopeKey: string): string | null {
  if (scopeKey === "daily:new" || scopeKey.startsWith("project:new:")) {
    return null;
  }
  return scopeKey.startsWith("daily:")
    ? scopeKey.slice("daily:".length)
    : scopeKey;
}

function revokePendingImagePreviews(
  attachments: PendingImageAttachment[],
): void {
  attachments.forEach((attachment) => {
    URL.revokeObjectURL(attachment.previewUrl);
  });
}

function preserveDailyFolderAvailability(
  next: WorkspaceData,
  current: WorkspaceData | null,
): WorkspaceData {
  if (!next.daily || !current?.daily) {
    return next;
  }
  const previousFolders = new Map(
    current.daily.sessions.map((session) => [
      session.id,
      session.folder_available,
    ]),
  );
  return {
    ...next,
    daily: {
      ...next.daily,
      sessions: next.daily.sessions.map((session) => ({
        ...session,
        folder_available:
          session.folder_available ?? previousFolders.get(session.id),
      })),
    },
  };
}

function readDrafts(): Record<string, string> {
  try {
    const stored = window.localStorage.getItem("nexora:session-drafts:v1");
    if (!stored) {
      return {};
    }
    const parsed: unknown = JSON.parse(stored);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return {};
    }
    return Object.fromEntries(
      Object.entries(parsed).filter(
        (entry): entry is [string, string] => typeof entry[1] === "string",
      ),
    );
  } catch {
    return {};
  }
}

const COMPOSER_MODELS_KEY = "nexora:composer-models:v1";

function readComposerModels(): Record<string, ChatModelSelection> {
  try {
    const saved: unknown = JSON.parse(window.localStorage.getItem(COMPOSER_MODELS_KEY) ?? "null");
    if (!saved || typeof saved !== "object" || Array.isArray(saved)) return {};
    return Object.fromEntries(Object.entries(saved).filter((entry): entry is [string, ChatModelSelection] => {
      const value = entry[1] as Partial<ChatModelSelection> | null;
      return value !== null && typeof value === "object" && typeof value.model_id === "string" &&
        (value.effort === null || ["none", "minimal", "low", "medium", "high", "xhigh", "max"].some((effort) => effort === value.effort));
    }));
  } catch {
    return {};
  }
}

export function App() {
  const [workspace, setWorkspace] = useState<WorkspaceData | null>(null);
  const project = workspace?.project ?? null;
  const [library, setLibrary] = useState<LibraryData>(EMPTY_LIBRARY);
  const [initialLoading, setInitialLoading] = useState(true);
  const [initialError, setInitialError] = useState<string | null>(null);
  const [initialAttempt, setInitialAttempt] = useState(0);
  const [workspaceLoading, setWorkspaceLoading] = useState(false);
  const [libraryLoading, setLibraryLoading] = useState(true);
  const [view, setView] = useState<ViewName>("daily");
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [roomWorkspace, setRoomWorkspace] = useState<RoomWorkspaceLocation | null>(null);
  const [projectAgentEditor, setProjectAgentEditor] = useState<ProjectAgentEditor | null>(null);
  const [selectedSessionId, setSelectedSessionId] = useState<string | null>(
    null,
  );
  const [selectedDailySessionId, setSelectedDailySessionId] = useState<
    string | null
  >(null);
  const [projectDraftTarget, setProjectDraftTarget] = useState<{ projectId: string; agentId: string } | null>(null);
  const [composerFocusRequest, setComposerFocusRequest] = useState(0);
  const [dialog, setDialog] = useState<DialogState>(null);
  const [floatingInspectorOpen, setFloatingInspectorOpen] = useState(true);
  const [drawerInspectorOpen, setDrawerInspectorOpen] = useState(false);
  const [workboardDrawer, setWorkboardDrawer] = useState(() => window.matchMedia(WORKBOARD_DRAWER_QUERY).matches);
  const inspectorOpen = workboardDrawer ? drawerInspectorOpen : floatingInspectorOpen;
  const setInspectorOpen = workboardDrawer ? setDrawerInspectorOpen : setFloatingInspectorOpen;
  useEffect(() => {
    const media = window.matchMedia(WORKBOARD_DRAWER_QUERY);
    const onChange = (event: MediaQueryListEvent) => setWorkboardDrawer(event.matches);
    media.addEventListener("change", onChange);
    return () => media.removeEventListener("change", onChange);
  }, []);
  const [inspectorView, setInspectorView] = useState<InspectorView>("overview");
  const [inspectorWidth, setInspectorWidth] = useState(320);
  const [artifactReturnView, setArtifactReturnView] = useState<WorkboardView>("overview");
  const [changeReviewRequest, setChangeReviewRequest] =
    useState<ChangeReviewRequest | null>(null);
  const [projectFilesLocation, setProjectFilesLocation] = useState<{
    projectId: string;
    sessionId: string | null;
  } | null>(null);
  const [selectedArtifactId, setSelectedArtifactId] = useState<string | null>(
    null,
  );
  const [drafts, setDrafts] = useState<Record<string, string>>(readDrafts);
  const [composerModels, setComposerModels] = useState(readComposerModels);
  const [pendingImagesByScope, setPendingImagesByScope] = useState<
    Record<string, PendingImageAttachment[]>
  >({});
  const [imageErrorsByScope, setImageErrorsByScope] = useState<
    Record<string, string>
  >({});
  const [artifactReferences, setArtifactReferences] = useState<
    Record<string, string>
  >({});
  const [collaborationDraftKey, setCollaborationDraftKey] = useState<string | null>(null);
  const [sending, setSending] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [dailySending, setDailySending] = useState(false);
  const [dailyStopping, setDailyStopping] = useState(false);
  const [folderOpening, setFolderOpening] = useState(false);
  const [collaborationActionPending, setCollaborationActionPending] =
    useState(false);
  const [roomOpening, setRoomOpening] = useState(false);
  const [renamePending, setRenamePending] = useState(false);

  const { toasts, notify, dismiss } = useToasts();
  const settingsButtonRef = useRef<HTMLButtonElement>(null);
  const viewRef = useRef(view);
  const selectedSessionRef = useRef<string | null>(null);
  const projectSelectionRevisionRef = useRef(0);
  const deletedSessionIds = useRef(new Set<string>());
  const selectedDailySessionRef = useRef<string | null>(null);
  const dailySelectionRevisionRef = useRef(0);
  const activeProjectIdRef = useRef<string | null>(null);
  const workspaceRequestIdRef = useRef(0);
  const workspaceControllerRef = useRef<AbortController | null>(null);
  const libraryControllerRef = useRef<AbortController | null>(null);
  const pendingImagesByScopeRef = useRef(pendingImagesByScope);
  const imageErrorsByScopeRef = useRef(imageErrorsByScope);
  const pendingImageIdRef = useRef(0);
  const firstMessageAttempts = useRef(new Map<string, { fingerprint: string; sessionId: string }>());

  viewRef.current = view;
  selectedSessionRef.current = selectedSessionId;
  selectedDailySessionRef.current = selectedDailySessionId;

  const commitScopeImages = useCallback(
    (
      scopeKey: string,
      update: (
        attachments: PendingImageAttachment[],
      ) => PendingImageAttachment[],
    ) => {
      const current = pendingImagesByScopeRef.current;
      const attachments = update(current[scopeKey] ?? []);
      const next = { ...current };
      if (attachments.length > 0) {
        next[scopeKey] = attachments;
      } else {
        delete next[scopeKey];
      }
      pendingImagesByScopeRef.current = next;
      setPendingImagesByScope(next);
    },
    [],
  );

  const setScopeImageError = useCallback(
    (scopeKey: string, message: string | null) => {
      const current = imageErrorsByScopeRef.current;
      const next = { ...current };
      if (message) {
        next[scopeKey] = message;
      } else {
        delete next[scopeKey];
      }
      imageErrorsByScopeRef.current = next;
      setImageErrorsByScope(next);
    },
    [],
  );

  const clearScopeImages = useCallback(
    (scopeKey: string) => {
      setScopeImageError(scopeKey, null);
      const current = pendingImagesByScopeRef.current;
      const attachments = current[scopeKey] ?? [];
      if (attachments.length === 0) {
        return;
      }
      const next = { ...current };
      delete next[scopeKey];
      pendingImagesByScopeRef.current = next;
      setPendingImagesByScope(next);
      revokePendingImagePreviews(attachments);
    },
    [setScopeImageError],
  );

  useEffect(
    () => () => {
      Object.values(pendingImagesByScopeRef.current).forEach(
        revokePendingImagePreviews,
      );
    },
    [],
  );

  useEffect(() => {
    try {
      window.localStorage.setItem(
        "nexora:session-drafts:v1",
        JSON.stringify(drafts),
      );
    } catch {
      // Drafts remain in memory when storage is unavailable.
    }
  }, [drafts]);

  useEffect(() => {
    try {
      window.localStorage.setItem(COMPOSER_MODELS_KEY, JSON.stringify(composerModels));
    } catch {
      // The selection remains available in this tab when storage is unavailable.
    }
  }, [composerModels]);

  useEffect(() => {
    if (initialLoading || !workspace) {
      return;
    }
    const selection: LastChatSelection | null =
      view === "daily"
        ? { scope: "daily", sessionId: selectedDailySessionId }
        : view === "workspace" && project
          ? {
              scope: "project",
              projectId: project.id,
              sessionId: selectedSessionId,
              agentId: projectDraftTarget?.projectId === project.id ? projectDraftTarget.agentId : undefined,
            }
          : null;
    if (!selection) {
      return;
    }
    try {
      window.localStorage.setItem(
        "nexora:last-chat:v1",
        JSON.stringify(selection),
      );
    } catch {
      // The active conversation remains usable without persisted selection.
    }
  }, [
    initialLoading,
    selectedDailySessionId,
    selectedSessionId,
    view,
    workspace,
    project,
    projectDraftTarget,
  ]);

  const refreshWorkspace = useCallback(
    async (
      projectId: string | null,
      options: {
        silent?: boolean;
        preferredSessionId?: string | null;
        preserveSession?: boolean;
      } = {},
    ): Promise<WorkspaceData | null> => {
      const requestId = ++workspaceRequestIdRef.current;
      workspaceControllerRef.current?.abort();
      const controller = new AbortController();
      workspaceControllerRef.current = controller;
      if (!options.silent) {
        setWorkspaceLoading(true);
      }

      try {
        const result = await getWorkspace(projectId, controller.signal);
        if (
          controller.signal.aborted ||
          requestId !== workspaceRequestIdRef.current
        ) {
          return null;
        }
        for (const session of result.deleted_sessions) deletedSessionIds.current.add(session.id);
        result.sessions = result.sessions.filter((session) => !deletedSessionIds.current.has(session.id));
        if (result.daily) {
          result.daily.sessions = result.daily.sessions.filter((session) => !deletedSessionIds.current.has(session.id));
        }
        setWorkspace((current) =>
          preserveDailyFolderAvailability(result, current),
        );
        activeProjectIdRef.current = result.project?.id ?? null;
        const sortedSessions = sortByCreatedAtDesc(result.sessions);
        const preferred = result.sessions.find((session) => session.id === options.preferredSessionId);
        const current = selectedSessionRef.current;
        const keepCurrent = current === null || result.sessions.some((session) => session.id === current);
        const nextSessionId = preferred?.id ?? (
          options.preserveSession !== false && keepCurrent ? current : sortedSessions[0]?.id ?? null
        );
        selectedSessionRef.current = nextSessionId;
        setSelectedSessionId(nextSessionId);
        return result;
      } catch (requestError: unknown) {
        if (
          !controller.signal.aborted &&
          !isAbortError(requestError) &&
          requestId === workspaceRequestIdRef.current
        ) {
          if (!options.silent) {
            notify(errorMessage(requestError), "danger");
          }
        }
        return null;
      } finally {
        if (requestId === workspaceRequestIdRef.current) {
          setWorkspaceLoading(false);
        }
      }
    },
    [notify],
  );

  const refreshLibrary = useCallback(async (): Promise<LibraryData | null> => {
    libraryControllerRef.current?.abort();
    const controller = new AbortController();
    libraryControllerRef.current = controller;
    setLibraryLoading(true);
    try {
      const result = await getLibrary(controller.signal);
      if (!controller.signal.aborted) {
        setLibrary(result);
        return result;
      }
      return null;
    } catch (requestError: unknown) {
      if (!controller.signal.aborted && !isAbortError(requestError)) {
        notify(errorMessage(requestError), "danger");
      }
      return null;
    } finally {
      if (!controller.signal.aborted) {
        setLibraryLoading(false);
      }
    }
  }, [notify]);

  const handleModelSettingsSaved = (settings: ModelSettings, message: string) => {
    setWorkspace((current) => current ? {
      ...current,
      model: {
        id: settings.default_model_id || settings.fallback_model_id || current.model.id,
        options: settings.models.map(({ id, name, model_id, reasoning_efforts }) => ({ id, name, model_id, reasoning_efforts })),
      },
    } : current);
    notify(message, "success");
    void refreshWorkspace(activeProjectIdRef.current, {
      silent: true,
    });
    void refreshLibrary();
  };

  useEffect(() => {
    const workspaceController = new AbortController();
    const libraryController = new AbortController();
    setInitialLoading(true);
    setInitialError(null);
    setLibraryLoading(true);

    const loadWorkspace = async () => {
      try {
        let result = await getWorkspace(null, workspaceController.signal);
        if (workspaceController.signal.aborted) {
          return;
        }

        const lastSelection = readLastChatSelection();
        if (
          lastSelection?.scope === "project" &&
          lastSelection.projectId !== result.project?.id &&
          result.projects.some((item) => item.id === lastSelection.projectId)
        ) {
          try {
            result = await getWorkspace(
              lastSelection.projectId,
              workspaceController.signal,
            );
          } catch (requestError: unknown) {
            if (!(requestError instanceof ApiError) || requestError.status !== 404) {
              throw requestError;
            }
            if (workspaceController.signal.aborted) {
              return;
            }
            setWorkspace(result);
            activeProjectIdRef.current = result.project?.id ?? null;
            selectedSessionRef.current = null;
            setSelectedSessionId(null);
            selectedDailySessionRef.current = null;
            setSelectedDailySessionId(null);
            setView("daily");
            return;
          }
        }
        if (workspaceController.signal.aborted) {
          return;
        }

        setWorkspace(result);
        activeProjectIdRef.current = result.project?.id ?? null;

        if (lastSelection?.scope === "daily") {
          const dailySession =
            result.daily?.sessions.find(
              (session) => session.id === lastSelection.sessionId,
            ) ?? null;
          selectedDailySessionRef.current = dailySession?.id ?? null;
          setSelectedDailySessionId(dailySession?.id ?? null);
          setView("daily");
          return;
        }

        if (lastSelection?.scope === "project") {
          if (
            !result.projects.some(
              (item) => item.id === lastSelection.projectId,
            )
          ) {
            selectedSessionRef.current = null;
            setSelectedSessionId(null);
            selectedDailySessionRef.current = null;
            setSelectedDailySessionId(null);
            setView("daily");
            return;
          }
          const projectSession = lastSelection.projectId === result.project?.id
            ? result.sessions.find((session) => session.id === lastSelection.sessionId)
            : undefined;
          const nextSessionId = projectSession?.id ?? null;
          if (lastSelection.agentId) {
            setProjectDraftTarget({ projectId: lastSelection.projectId, agentId: lastSelection.agentId });
          }
          selectedSessionRef.current = nextSessionId;
          setSelectedSessionId(nextSessionId);
          setView("workspace");
          return;
        }

        selectedSessionRef.current = null;
        setSelectedSessionId(null);
        selectedDailySessionRef.current = null;
        setSelectedDailySessionId(null);
        setView("daily");
      } catch (requestError: unknown) {
        if (
          !workspaceController.signal.aborted &&
          !isAbortError(requestError)
        ) {
          setInitialError(errorMessage(requestError));
        }
      } finally {
        if (!workspaceController.signal.aborted) {
          setInitialLoading(false);
        }
      }
    };
    void loadWorkspace();

    getLibrary(libraryController.signal)
      .then((result) => {
        if (!libraryController.signal.aborted) {
          setLibrary(result);
        }
      })
      .catch((requestError: unknown) => {
        if (!libraryController.signal.aborted && !isAbortError(requestError)) {
          notify(`智能体库读取失败：${errorMessage(requestError)}`, "danger");
        }
      })
      .finally(() => {
        if (!libraryController.signal.aborted) {
          setLibraryLoading(false);
        }
      });

    return () => {
      workspaceController.abort();
      libraryController.abort();
    };
  }, [initialAttempt, notify]);

  useEffect(
    () => () => {
      workspaceControllerRef.current?.abort();
      libraryControllerRef.current?.abort();
    },
    [],
  );

  const selectedSession =
    workspace?.sessions.find(
      (session) => session.id === selectedSessionId,
    ) ?? null;

  const activeRoomWorkspace = roomWorkspace && view === "workspace" &&
    project?.id === roomWorkspace.sourceProjectId && selectedSessionId === roomWorkspace.sourceSessionId
    ? roomWorkspace
    : null;
  const currentRoom = activeRoomWorkspace?.room;
  const roomHistoryProjectId = currentRoom?.projectId ?? project?.id ?? "";
  useEffect(() => {
    if (roomWorkspace && !activeRoomWorkspace) setRoomWorkspace(null);
  }, [roomWorkspace, activeRoomWorkspace]);

  useEffect(() => {
    setInspectorView("overview");
  }, [project?.id, selectedSession?.id]);

  const selectedDailySession =
    workspace?.daily?.sessions.find(
      (session) => session.id === selectedDailySessionId,
    ) ?? null;
  const dailyAgent = workspace?.daily?.agent ?? null;
  const selectedAgent = selectedSession
    ? (workspace?.agents.find(
        (agent) => agent.id === selectedSession.agent_id,
      ) ?? null)
    : (workspace?.agents.find((agent) =>
        projectDraftTarget?.projectId === project?.id && agent.id === projectDraftTarget?.agentId,
      ) ?? workspace?.agents.find((agent) =>
        isOrchestratorName(agent.name, agent.role),
      ) ??
      workspace?.agents[0] ??
      null);
  const activeProjectAgentEditor = projectAgentEditor && !settingsOpen && view === "workspace" &&
    project?.id === projectAgentEditor.projectId && selectedSessionId === projectAgentEditor.sessionId &&
    selectedAgent?.id === projectAgentEditor.agentId
    ? projectAgentEditor
    : null;
  useEffect(() => {
    if (projectAgentEditor && !activeProjectAgentEditor) setProjectAgentEditor(null);
  }, [projectAgentEditor, activeProjectAgentEditor]);

  const activeProjectFiles = projectFilesLocation && view === "workspace" &&
    project?.id === projectFilesLocation.projectId && selectedSessionId === projectFilesLocation.sessionId;
  useEffect(() => {
    if (projectFilesLocation && !activeProjectFiles) setProjectFilesLocation(null);
  }, [projectFilesLocation, activeProjectFiles]);

  const updateSessionFromResponse = useCallback((session: Session) => {
    if (session.deleted_at) deletedSessionIds.current.add(session.id);
    setWorkspace((current) => {
      if (!current || session.project_id !== current.project?.id) {
        return current;
      }
      if (deletedSessionIds.current.has(session.id)) {
        return {
          ...current,
          sessions: current.sessions.filter((item) => item.id !== session.id),
          deleted_sessions: session.deleted_at
            ? [session, ...current.deleted_sessions.filter((item) => item.id !== session.id)]
            : current.deleted_sessions,
        };
      }
      const exists = current.sessions.some((item) => item.id === session.id);
      return {
        ...current,
        sessions: exists
          ? current.sessions.map((item) =>
              item.id === session.id ? session : item,
            )
          : [session, ...current.sessions],
      };
    });
  }, []);

  const updateDailySessionFromResponse = useCallback(
    (session: Session & { folder_available?: boolean }) => {
      if (session.deleted_at) deletedSessionIds.current.add(session.id);
      setWorkspace((current) => {
        if (!current?.daily) {
          return current;
        }
        if (deletedSessionIds.current.has(session.id)) {
          return {
            ...current,
            daily: { ...current.daily, sessions: current.daily.sessions.filter((item) => item.id !== session.id) },
          };
        }
        const existing = current.daily.sessions.find(
          (item) => item.id === session.id,
        );
        const dailySession: DailySession = {
          ...session,
          project_id: null,
          folder_available:
            session.folder_available ?? existing?.folder_available,
        };
        return {
          ...current,
          daily: {
            ...current.daily,
            sessions: existing
              ? current.daily.sessions.map((item) =>
                  item.id === session.id ? dailySession : item,
                )
              : [dailySession, ...current.daily.sessions],
          },
        };
      });
    },
    [],
  );

  const selectedBusy = Boolean(
    selectedSession?.running ||
      (selectedSession?.queued ?? 0) > 0 ||
      workspace?.collaborations.some(
        (collaboration) =>
          collaboration.status === "running" &&
          (collaboration.starter_session_id === selectedSessionId ||
            collaboration.orchestrator_session_id === selectedSessionId),
      ),
  );
  const messageState = useSessionMessages(
    view === "workspace" ? selectedSessionId : null,
    selectedBusy,
    updateSessionFromResponse,
  );
  // 跟随最后一条消息，与聊天内的「本轮变更」卡片保持一致。
  // 早期实现用 reduce 取「最近一条有变更的消息」，会与卡片显示的轮次不一致。
  const lastMessage = messageState.messages.at(-1);
  const latestTurnChanges =
    messageState.session?.id === selectedSessionId
      ? lastMessage?.file_changes
      : undefined;
  const latestTurnReview = selectedSessionId && latestTurnChanges
    ? { sessionId: selectedSessionId, summary: latestTurnChanges }
    : null;
  const activeChangeReview = changeReviewRequest && view === "workspace" &&
    changeReviewRequest.projectId === project?.id && changeReviewRequest.sessionId === selectedSessionId
    ? changeReviewRequest
    : null;
  useEffect(() => {
    if (changeReviewRequest && !activeChangeReview) setChangeReviewRequest(null);
  }, [changeReviewRequest, activeChangeReview]);

  const workboardAvailable = !settingsOpen && view === "workspace" && project !== null &&
    !activeRoomWorkspace && !activeChangeReview && !activeProjectAgentEditor && !activeProjectFiles;
  const workboardVisible = workboardAvailable && inspectorOpen;
  const workboardDrawerOpen = workboardVisible && workboardDrawer;
  useEffect(() => {
    if (!workboardAvailable || !workboardDrawer) {
      setDrawerInspectorOpen(false);
    }
  }, [workboardAvailable, workboardDrawer]);

  const dailyBusy = Boolean(
    selectedDailySession?.running ||
      (selectedDailySession?.queued ?? 0) > 0,
  );
  const dailyMessageState = useSessionMessages(
    view === "daily" ? selectedDailySessionId : null,
    dailyBusy,
    updateDailySessionFromResponse,
  );

  const runtimeBusy = Boolean(
    workspace?.sessions.some(
      (session) => session.running || session.queued > 0,
    ) ||
      workspace?.collaborations.some(
        (collaboration) => collaboration.status === "running",
      ) ||
      workspace?.daily?.sessions.some(
        (session) => session.running || session.queued > 0,
      ),
  );

  const pollingProjectId = project?.id ?? null;
  useEffect(() => {
    if (!runtimeBusy && !workboardVisible) {
      return;
    }
    const intervalId = window.setInterval(() => {
      if (
        !workspaceLoading &&
        activeProjectIdRef.current === pollingProjectId &&
        (runtimeBusy || !document.hidden)
      ) {
        void refreshWorkspace(pollingProjectId, {
          silent: true,
          preserveSession: true,
        });
      }
    }, runtimeBusy ? 1800 : 4000);
    return () => window.clearInterval(intervalId);
  }, [refreshWorkspace, runtimeBusy, workboardVisible, pollingProjectId, workspaceLoading]);

  const currentCollaboration =
    workspace && selectedSessionId
      ? sortByCreatedAtDesc(
          workspace.collaborations.filter((collaboration) => {
            if (
              collaboration.status !== "running" &&
              collaboration.status !== "paused"
            ) {
              return false;
            }
            return collaboration.starter_session_id === selectedSessionId ||
              collaboration.orchestrator_session_id === selectedSessionId;
          }),
        )[0] ?? null
      : null;

  const activeDraftKey =
    view === "daily"
      ? dailyDraftKey(selectedDailySessionId)
      : view === "workspace" && project && selectedAgent
        ? selectedSessionId ? projectDraftKey(selectedSessionId) : newProjectDraftKey(project.id, selectedAgent.id)
        : null;
  const modelOptions = workspace?.model.options ?? [];
  const composerAgent = view === "daily" ? dailyAgent : selectedAgent;
  const storedModel = activeDraftKey ? composerModels[activeDraftKey] : undefined;
  const storedModelOption = modelOptions.find((option) => option.id === storedModel?.model_id);
  const storedEfforts = storedModelOption?.reasoning_efforts ??
    (storedModel?.model_id === composerAgent?.model ? composerAgent?.reasoning_efforts : undefined) ?? [];
  const modelSelection = storedModel && (storedModelOption || storedModel.model_id === composerAgent?.model)
    ? {
        model_id: storedModel.model_id,
        effort: storedModel.effort && storedEfforts.includes(storedModel.effort) ? storedModel.effort : null,
      }
    : null;
  const modelControls: ComposerModelControls = {
    options: modelOptions,
    selection: modelSelection,
    onChange: (selection) => {
      if (!activeDraftKey) return;
      setComposerModels((current) => {
        const next = { ...current };
        if (selection) next[activeDraftKey] = selection;
        else delete next[activeDraftKey];
        return next;
      });
    },
  };
  const composerMode: ComposerMode = collaborationDraftKey !== null && collaborationDraftKey === activeDraftKey
    ? "collaboration"
    : "chat";
  useEffect(() => {
    setCollaborationDraftKey((current) => current === activeDraftKey ? current : null);
  }, [activeDraftKey]);

  const draft = activeDraftKey ? (drafts[activeDraftKey] ?? "") : "";
  const activePendingImages = activeDraftKey
    ? (pendingImagesByScope[activeDraftKey] ?? [])
    : [];
  const activeImageError = activeDraftKey
    ? (imageErrorsByScope[activeDraftKey] ?? null)
    : null;
  const activeComposerSending =
    view === "daily" ? dailySending : sending;
  const selectedArtifactRef = view === "workspace" && activeDraftKey
    ? (artifactReferences[activeDraftKey] ?? null)
    : null;

  const setDraft = (value: string) => {
    if (!activeDraftKey) {
      return;
    }
    setDrafts((current) => ({
      ...current,
      [activeDraftKey]: value,
    }));
  };

  const handleAddImages = (files: File[]) => {
    if (!activeDraftKey) {
      return;
    }
    if (view === "workspace" && composerMode === "collaboration") {
      setScopeImageError(
        activeDraftKey,
        "图片只能作为普通对话发送。请先切换到对话，已有图片不会丢失。",
      );
      return;
    }
    if (activeComposerSending) {
      return;
    }

    const scopeKey = activeDraftKey;
    const current = pendingImagesByScopeRef.current[scopeKey] ?? [];
    const fingerprints = new Set(
      current.map((attachment) => chatImageFingerprint(attachment.file)),
    );
    const accepted: PendingImageAttachment[] = [];
    const errors: string[] = [];
    let remainingSlots = MAX_CHAT_IMAGE_COUNT - current.length;

    files.forEach((file) => {
      const fingerprint = chatImageFingerprint(file);
      if (fingerprints.has(fingerprint)) {
        return;
      }
      if (!isSupportedChatImage(file)) {
        errors.push(`“${file.name}”仅支持 PNG、JPEG 或 WebP`);
        return;
      }
      if (file.size > MAX_CHAT_IMAGE_BYTES) {
        errors.push(
          `“${file.name}”超过 5 MiB（${formatBytes(file.size)}）`,
        );
        return;
      }
      if (remainingSlots <= 0) {
        errors.push("每条消息最多添加 4 张图片");
        return;
      }

      remainingSlots -= 1;
      fingerprints.add(fingerprint);
      pendingImageIdRef.current += 1;
      accepted.push({
        localId: `pending-image-${pendingImageIdRef.current}`,
        file,
        previewUrl: URL.createObjectURL(file),
        status: "ready",
      });
    });

    if (accepted.length > 0) {
      commitScopeImages(scopeKey, (attachments) => [
        ...attachments,
        ...accepted,
      ]);
    }
    setScopeImageError(scopeKey, errors.length > 0 ? errors.join("；") : null);
  };

  const handleRemoveImage = async (localId: string) => {
    if (!activeDraftKey || activeComposerSending) {
      return;
    }
    const scopeKey = activeDraftKey;
    const attachment = (pendingImagesByScopeRef.current[scopeKey] ?? []).find(
      (item) => item.localId === localId,
    );
    if (!attachment) {
      return;
    }
    if (attachment.status === "removing") {
      return;
    }

    if (!attachment.uploaded) {
      commitScopeImages(scopeKey, (attachments) =>
        attachments.filter((item) => item.localId !== localId),
      );
      URL.revokeObjectURL(attachment.previewUrl);
      setScopeImageError(scopeKey, null);
      return;
    }

    const sessionId =
      attachment.sessionId ?? sessionIdFromAttachmentScope(scopeKey);
    if (!sessionId) {
      setScopeImageError(scopeKey, "无法确定图片所属会话，请重新发送。");
      return;
    }

    commitScopeImages(scopeKey, (attachments) =>
      attachments.map((item) =>
        item.localId === localId
          ? { ...item, status: "removing", error: undefined }
          : item,
      ),
    );
    try {
      await deleteSessionAttachment(sessionId, attachment.uploaded.id);
      commitScopeImages(scopeKey, (attachments) =>
        attachments.filter((item) => item.localId !== localId),
      );
      URL.revokeObjectURL(attachment.previewUrl);
      setScopeImageError(scopeKey, null);
    } catch (requestError: unknown) {
      if (requestError instanceof ApiError && requestError.status === 404) {
        commitScopeImages(scopeKey, (attachments) =>
          attachments.filter((item) => item.localId !== localId),
        );
        URL.revokeObjectURL(attachment.previewUrl);
        setScopeImageError(scopeKey, null);
        return;
      }
      const message = errorMessage(requestError);
      commitScopeImages(scopeKey, (attachments) =>
        attachments.map((item) =>
          item.localId === localId
            ? {
                ...item,
                status: "uploaded",
                error: `移除失败：${message}`,
              }
            : item,
        ),
      );
      notify(`图片移除失败：${message}`, "danger");
    }
  };

  const handleModeChange = (nextMode: ComposerMode) => {
    if (nextMode === "collaboration" && activePendingImages.length > 0) {
      if (activeDraftKey) {
        setScopeImageError(
          activeDraftKey,
          "当前对话有未发送图片。请先移除图片，或在图片所属的普通对话中发送。",
        );
      }
      return;
    }
    setCollaborationDraftKey(nextMode === "collaboration" ? activeDraftKey : null);
  };

  const uploadPendingAttachments = useCallback(
    async (
      scopeKey: string,
      sessionId: string,
    ): Promise<string[] | null> => {
      const submitted = pendingImagesByScopeRef.current[scopeKey] ?? [];
      if (submitted.length === 0) {
        return [];
      }

      setScopeImageError(scopeKey, null);
      let failed = false;

      for (const attachment of submitted) {
        const existing = (
          pendingImagesByScopeRef.current[scopeKey] ?? []
        ).find((item) => item.localId === attachment.localId);
        if (!existing) {
          continue;
        }
        if (existing.uploaded) {
          continue;
        }

        commitScopeImages(scopeKey, (attachments) =>
          attachments.map((item) =>
            item.localId === attachment.localId
              ? {
                  ...item,
                  status: "uploading",
                  error: undefined,
                  sessionId,
                }
              : item,
          ),
        );

        try {
          const uploaded = await uploadSessionAttachment(
            sessionId,
            attachment.file,
          );
          const stillPending = (
            pendingImagesByScopeRef.current[scopeKey] ?? []
          ).some((item) => item.localId === attachment.localId);
          if (!stillPending) {
            void deleteSessionAttachment(sessionId, uploaded.id).catch(
              () => undefined,
            );
            continue;
          }
          commitScopeImages(scopeKey, (attachments) =>
            attachments.map((item) =>
              item.localId === attachment.localId
                ? {
                    ...item,
                    status: "uploaded",
                    uploaded,
                    sessionId,
                    error: undefined,
                  }
                : item,
            ),
          );
        } catch (requestError: unknown) {
          failed = true;
          const message = errorMessage(requestError);
          commitScopeImages(scopeKey, (attachments) =>
            attachments.map((item) =>
              item.localId === attachment.localId
                ? {
                    ...item,
                    status: "failed",
                    sessionId,
                    error: message,
                  }
                : item,
            ),
          );
        }
      }

      const latest = pendingImagesByScopeRef.current[scopeKey] ?? [];
      const latestByLocalId = new Map(
        latest.map((attachment) => [attachment.localId, attachment]),
      );
      const attachmentIds = submitted.flatMap((attachment) => {
        const uploaded = latestByLocalId.get(attachment.localId)?.uploaded;
        return uploaded ? [uploaded.id] : [];
      });
      if (failed || attachmentIds.length !== submitted.length) {
        setScopeImageError(
          scopeKey,
          "部分图片上传失败，消息草稿和已上传图片均已保留。请重试。",
        );
        notify("有图片上传失败，消息草稿和图片已保留", "danger");
        return null;
      }
      return attachmentIds;
    },
    [commitScopeImages, notify, setScopeImageError],
  );

  useEffect(() => {
    if (
      view === "workspace" &&
      composerMode === "collaboration" &&
      activeDraftKey &&
      activePendingImages.length > 0
    ) {
      setCollaborationDraftKey(null);
      setScopeImageError(
        activeDraftKey,
        "当前对话有未发送图片，已保留为普通对话。移除图片后可重新发起协作。",
      );
    }
  }, [
    activeDraftKey,
    activePendingImages.length,
    composerMode,
    setScopeImageError,
    view,
  ]);

  const setArtifactRef = (artifactId: string | null) => {
    if (view !== "workspace" || !activeDraftKey) {
      return;
    }
    setArtifactReferences((current) => {
      const next = { ...current };
      if (artifactId) {
        next[activeDraftKey] = artifactId;
      } else {
        delete next[activeDraftKey];
      }
      return next;
    });
  };

  const selectSession = (session: Session) => {
    setRoomWorkspace(null);
    setProjectAgentEditor(null);
    setChangeReviewRequest(null);
    setProjectFilesLocation(null);
    projectSelectionRevisionRef.current += 1;
    selectedSessionRef.current = session.id;
    setSelectedSessionId(session.id);
    setView("workspace");
  };

  const startProjectConversation = (agentId: string) => {
    const projectId = project?.id;
    if (!projectId || activeProjectIdRef.current !== projectId) return;

    setRoomWorkspace(null);
    setProjectAgentEditor(null);
    setChangeReviewRequest(null);
    setProjectFilesLocation(null);
    projectSelectionRevisionRef.current += 1;
    setProjectDraftTarget({ projectId, agentId });
    selectedSessionRef.current = null;
    setSelectedSessionId(null);
    setCollaborationDraftKey(null);
    setView("workspace");
    setComposerFocusRequest((value) => value + 1);
  };

  const startDailyConversation = () => {
    setRoomWorkspace(null);
    dailySelectionRevisionRef.current += 1;
    selectedDailySessionRef.current = null;
    setSelectedDailySessionId(null);
    setView("daily");
    setComposerFocusRequest((value) => value + 1);
  };

  const selectDailySession = (session: DailySession) => {
    setRoomWorkspace(null);
    dailySelectionRevisionRef.current += 1;
    selectedDailySessionRef.current = session.id;
    setSelectedDailySessionId(session.id);
    setView("daily");
  };

  const switchProject = async (projectId: string) => {
    setRoomWorkspace(null);
    setChangeReviewRequest(null);
    setProjectFilesLocation(null);
    projectSelectionRevisionRef.current += 1;
    setView("workspace");
    setSelectedArtifactId(null);
    activeProjectIdRef.current = projectId;
    await refreshWorkspace(projectId, { preserveSession: false });
  };

  const openSessionInProject = async (
    projectId: string,
    sessionId: string,
  ) => {
    setRoomWorkspace(null);
    projectSelectionRevisionRef.current += 1;
    setView("workspace");
    activeProjectIdRef.current = projectId;
    await refreshWorkspace(projectId, {
      preferredSessionId: sessionId,
      preserveSession: false,
    });
  };

  const openProjectSession = (sessionId: string) => {
    if (!workspace || !project) return;
    if (deletedSessionIds.current.has(sessionId)) {
      notify("会话已删除", "neutral");
      return;
    }
    const session = workspace.sessions.find((item) => item.id === sessionId);
    if (session) {
      selectSession(session);
    } else {
      void openSessionInProject(project.id, sessionId);
    }
  };

  const clearSubmittedDraft = (
    scopeKey: string, content: string, artifactId?: string | null, nextScopeKey?: string,
  ) => {
    setDrafts((current) => {
      const value = current[scopeKey];
      if (value === undefined) return current;
      const edited = value.trim() !== content;
      if (edited && (!nextScopeKey || current[nextScopeKey] !== undefined)) return current;
      const next = { ...current };
      delete next[scopeKey];
      if (edited && nextScopeKey && value) next[nextScopeKey] = value;
      return next;
    });
    if (artifactId || nextScopeKey) {
      setArtifactReferences((current) => {
        const value = current[scopeKey];
        if (!value) return current;
        const changed = value !== artifactId;
        if (changed && (!nextScopeKey || current[nextScopeKey])) return current;
        const next = { ...current };
        delete next[scopeKey];
        if (changed && nextScopeKey) next[nextScopeKey] = value;
        return next;
      });
    }
  };

  const submitConversationDraft = async (
    scopeKey: string,
    options: Omit<Parameters<typeof sendFirstMessage>[1], "images">,
    attachments: PendingImageAttachment[],
  ) => {
    const fingerprint = JSON.stringify([options, attachments.map((attachment) => attachment.localId)]);
    const attempt = firstMessageAttempts.current.get(scopeKey);
    const sessionId = attempt?.fingerprint === fingerprint ? attempt.sessionId : crypto.randomUUID();
    firstMessageAttempts.current.set(scopeKey, { fingerprint, sessionId });
    const result = await sendFirstMessage(sessionId, { ...options, images: attachments.map((attachment) => attachment.file) });
    firstMessageAttempts.current.delete(scopeKey);
    if (options.modelSelection) {
      const submitted = options.modelSelection;
      const nextKey = result.session.project_id ? projectDraftKey(result.session.id) : dailyDraftKey(result.session.id);
      setComposerModels((current) => {
        const next = { ...current, [nextKey]: current[nextKey] ?? submitted };
        if (sameModelSelection(next[scopeKey], submitted)) delete next[scopeKey];
        return next;
      });
    }
    clearScopeImages(scopeKey);
    return result;
  };

  const handleProjectSend = async (delivery: MessageDelivery) => {
    const scopeKey = activeDraftKey;
    const submittedImages = scopeKey
      ? (pendingImagesByScopeRef.current[scopeKey] ?? [])
      : [];
    if (
      !project ||
      !selectedAgent ||
      !scopeKey ||
      activeProjectIdRef.current !== project.id ||
      (!draft.trim() && submittedImages.length === 0) ||
      sending
    ) {
      return;
    }
    if (composerMode === "collaboration" && submittedImages.length > 0) {
      setScopeImageError(scopeKey, "当前对话有未发送图片，请切换回普通对话发送，或先移除图片。");
      notify("请先处理当前对话中的图片，再发起协作", "danger");
      return;
    }

    const sessionId = selectedSessionId;
    const projectId = project.id;
    const content = draft.trim();
    const submittedArtifactId = selectedArtifactRef;
    let coordinatorSessionId: string | undefined;
    const selectionRevision = projectSelectionRevisionRef.current;
    setSending(true);
    try {
      if (!sessionId) {
        const result = await submitConversationDraft(scopeKey, {
          content, projectId, agentId: selectedAgent.id, mode: composerMode, artifactId: submittedArtifactId,
          modelSelection,
        }, submittedImages);
        const sameDraft = activeProjectIdRef.current === projectId && viewRef.current === "workspace" &&
          projectSelectionRevisionRef.current === selectionRevision;
        clearSubmittedDraft(scopeKey, content, submittedArtifactId, sameDraft ? projectDraftKey(result.session.id) : undefined);
        if (activeProjectIdRef.current === projectId) {
          updateSessionFromResponse(result.session);
          if (sameDraft) {
            selectSession(result.session);
            setCollaborationDraftKey(null);
            if (composerMode === "collaboration" && !workboardDrawer) setInspectorOpen(true);
            messageState.applyResponse(result.session.id, result, { acceptPendingSelection: true });
          }
          void refreshWorkspace(projectId, { silent: true });
        }
        notify(composerMode === "collaboration" ? "已交给调度 Agent" : "消息已发送", "success");
        return;
      }
      if (composerMode === "collaboration") {
        const collaboration = await startCollaboration(sessionId, {
          content,
          model_selection: modelSelection,
          ...(submittedArtifactId
            ? { artifact_id: submittedArtifactId }
            : {}),
        });
        notify("已交给调度 Agent", "success");
        if (activeProjectIdRef.current === projectId && selectedSessionRef.current === sessionId) {
          coordinatorSessionId = collaboration.orchestrator_session_id ?? sessionId;
          setCollaborationDraftKey(null);
          if (!workboardDrawer) setInspectorOpen(true);
          if (coordinatorSessionId === sessionId) await messageState.reload();
        }
      } else {
        const attachmentIds = await uploadPendingAttachments(scopeKey, sessionId);
        if (attachmentIds === null) {
          return;
        }
        const result = await sendMessage(sessionId, {
          content,
          wait: false,
          delivery,
          model_selection: modelSelection,
          ...(submittedArtifactId
            ? { artifact_id: submittedArtifactId }
            : {}),
          ...(attachmentIds.length > 0
            ? { attachment_ids: attachmentIds }
            : {}),
        });
        messageState.applyResponse(sessionId, result);
        clearScopeImages(scopeKey);
        notify(
          delivery === "interrupt" ? "插队消息已发送" : selectedSession?.running ? "已加入当前会话队列" : "消息已发送",
          "success",
        );
      }

      clearSubmittedDraft(scopeKey, content, submittedArtifactId);
      if (activeProjectIdRef.current === projectId) {
        await refreshWorkspace(projectId, {
          silent: true,
          preserveSession: true,
          preferredSessionId: selectedSessionRef.current === sessionId ? coordinatorSessionId : undefined,
        });
      }
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      if (requestError instanceof ApiError && requestError.status === 409 && activeProjectIdRef.current === projectId) {
        void refreshWorkspace(projectId, { silent: true });
      }
    } finally {
      setSending(false);
    }
  };

  const handleDailySend = async (delivery: MessageDelivery) => {
    const scopeKey = activeDraftKey ?? dailyDraftKey(null);
    const submittedImages =
      pendingImagesByScopeRef.current[scopeKey] ?? [];
    if (
      !workspace?.daily ||
      !dailyAgent ||
      (!draft.trim() && submittedImages.length === 0) ||
      dailySending
    ) {
      return;
    }

    const content = draft.trim();
    const sessionId = selectedDailySessionRef.current;
    const selectionRevision = dailySelectionRevisionRef.current;
    setDailySending(true);

    try {
      if (!sessionId) {
        const result = await submitConversationDraft(scopeKey, { content, modelSelection }, submittedImages);
        updateDailySessionFromResponse(result.session);
        const sameDraft = viewRef.current === "daily" && dailySelectionRevisionRef.current === selectionRevision;
        clearSubmittedDraft(scopeKey, content, undefined, sameDraft ? dailyDraftKey(result.session.id) : undefined);
        if (sameDraft) {
          selectedDailySessionRef.current = result.session.id;
          setSelectedDailySessionId(result.session.id);
          dailyMessageState.applyResponse(result.session.id, result, { acceptPendingSelection: true });
        }
      } else {
        const attachmentIds = await uploadPendingAttachments(scopeKey, sessionId);
        if (attachmentIds === null) return;
        const result = await sendMessage(sessionId, {
          content,
          wait: false,
          delivery,
          model_selection: modelSelection,
          ...(attachmentIds.length ? { attachment_ids: attachmentIds } : {}),
        });
        if (selectedDailySessionRef.current === sessionId) dailyMessageState.applyResponse(sessionId, result);
        clearSubmittedDraft(scopeKey, content);
        clearScopeImages(scopeKey);
      }
      notify(delivery === "interrupt" ? "插队消息已发送" : selectedDailySession?.running ? "已加入当前会话队列" : "消息已发送", "success");

      const projectId = project?.id ?? null;
      if (activeProjectIdRef.current === projectId) {
        await refreshWorkspace(projectId, {
          silent: true,
          preserveSession: true,
        });
      }
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
    } finally {
      setDailySending(false);
    }
  };

  const handleSessionExecution = async (handoffId?: string) => {
    if (!selectedSessionId || stopping) {
      return;
    }
    const sessionId = selectedSessionId;
    const projectId = project?.id ?? null;
    setStopping(true);
    try {
      if (handoffId) {
        const result = await resumeHandoff(handoffId);
        notify(result.resumed ? "委派已进入队列" : "当前没有可继续的委派", "neutral");
      } else {
        const result = await stopSession(sessionId, selectedSession?.running_handoff_id ?? undefined);
        notify(result.paused ? "委派已暂停，可以在本会话发送调整要求"
          : result.stopped ? "当前执行已停止" : "当前没有可停止的执行", "neutral");
      }
      await messageState.reload();
      if (projectId && activeProjectIdRef.current === projectId) {
        await refreshWorkspace(projectId, {
          silent: true,
          preserveSession: true,
        });
      }
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
    } finally {
      setStopping(false);
    }
  };

  const handleDailyStopSession = async () => {
    if (!selectedDailySessionId || dailyStopping) {
      return;
    }
    const sessionId = selectedDailySessionId;
    const projectId = project?.id ?? null;
    setDailyStopping(true);
    try {
      const result = await stopSession(sessionId);
      notify(result.stopped ? "当前执行已停止" : "当前没有可停止的执行", "neutral");
      await dailyMessageState.reload();
      if (activeProjectIdRef.current === projectId) {
        await refreshWorkspace(projectId, {
          silent: true,
          preserveSession: true,
        });
      }
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
    } finally {
      setDailyStopping(false);
    }
  };

  const handleOpenDailyFolder = async () => {
    if (
      !selectedDailySessionId ||
      !selectedDailySession?.folder_available ||
      folderOpening
    ) {
      return;
    }
    setFolderOpening(true);
    try {
      const result = await openDailySessionFolder(selectedDailySessionId);
      notify(
        result.opened ? "已在 Finder 中打开对话文件夹" : "未找到可打开的文件夹",
        result.opened ? "success" : "neutral",
      );
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
    } finally {
      setFolderOpening(false);
    }
  };

  const handleDailyDraftDecision = async (
    sessionId: string,
    draftId: string,
    action: "save" | "discard",
    payload?: Record<string, unknown>,
  ): Promise<LibraryDraft> => {
    try {
      const updated = await decideDailyLibraryDraft(sessionId, draftId, {
        action,
        ...(payload ? { payload } : {}),
      });
      dailyMessageState.updateLibraryDraft(updated);
      await dailyMessageState.reload();
      if (action === "save") {
        await refreshLibrary();
        notify("库变更已保存", "success");
      } else {
        notify("库变更建议已忽略", "neutral");
      }
      const projectId = project?.id ?? null;
      if (activeProjectIdRef.current === projectId) {
        await refreshWorkspace(projectId, {
          silent: true,
          preserveSession: true,
        });
      }
      return updated;
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      throw requestError;
    }
  };

  const handleCollaborationAction = async () => {
    if (
      !currentCollaboration ||
      collaborationActionPending ||
      !project
    ) {
      return;
    }
    setCollaborationActionPending(true);
    const projectId = project.id;
    try {
      if (currentCollaboration.status === "paused") {
        await resumeCollaboration(currentCollaboration.id);
        notify("协作已继续", "success");
      } else {
        await stopCollaboration(currentCollaboration.id);
        notify("本轮协作已停止，已有记录已保留", "success");
      }
      if (activeProjectIdRef.current === projectId) {
        await refreshWorkspace(projectId, {
          silent: true,
          preserveSession: true,
        });
      }
      await messageState.reload();
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
    } finally {
      setCollaborationActionPending(false);
    }
  };

  const handleRenameSession = async (title: string): Promise<boolean> => {
    if (!selectedSessionId) {
      return false;
    }
    const sessionId = selectedSessionId;
    setRenamePending(true);
    try {
      const session = await renameSession(sessionId, title);
      updateSessionFromResponse(session);
      notify("会话标题已更新", "success");
      return true;
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      return false;
    } finally {
      setRenamePending(false);
    }
  };

  const handleRenameDailySession = async (title: string): Promise<boolean> => {
    if (!selectedDailySessionId) {
      return false;
    }
    const sessionId = selectedDailySessionId;
    setRenamePending(true);
    try {
      const session = await renameSession(sessionId, title);
      updateDailySessionFromResponse(session);
      notify("会话标题已更新", "success");
      return true;
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      return false;
    } finally {
      setRenamePending(false);
    }
  };

  const handleDeleteSession = async (session: Session) => {
    const deleted = await deleteSession(session.id);
    deletedSessionIds.current.add(session.id);
    if (session.project_id === null) {
      updateDailySessionFromResponse(deleted);
      if (selectedDailySessionRef.current === session.id) {
        dailySelectionRevisionRef.current += 1;
        selectedDailySessionRef.current = null;
        setSelectedDailySessionId(null);
      }
    } else {
      updateSessionFromResponse(deleted);
      if (selectedSessionRef.current === session.id) {
        projectSelectionRevisionRef.current += 1;
        setProjectDraftTarget({ projectId: session.project_id, agentId: session.agent_id });
        selectedSessionRef.current = null;
        setSelectedSessionId(null);
        setCollaborationDraftKey(null);
      }
    }
    const scopeKey = session.project_id === null ? dailyDraftKey(session.id) : projectDraftKey(session.id);
    clearScopeImages(scopeKey);
    setDrafts((current) => {
      const next = { ...current };
      delete next[scopeKey];
      return next;
    });
    setArtifactReferences((current) => {
      const next = { ...current };
      delete next[session.id];
      return next;
    });
    setDialog(null);
    notify("会话已删除", "success");
    const projectId = activeProjectIdRef.current;
    if (projectId) await refreshWorkspace(projectId, { silent: true, preserveSession: true });
  };

  const handleDeleteProject = async (target: Project) => {
    await deleteProject(target.id);
    const wasActive = activeProjectIdRef.current === target.id;
    if (roomWorkspace?.sourceProjectId === target.id || roomWorkspace?.room?.projectId === target.id) {
      setRoomWorkspace(null);
    }
    if (wasActive) {
      activeProjectIdRef.current = null;
      selectedSessionRef.current = null;
      setSelectedSessionId(null);
      setSelectedArtifactId(null);
    }
    setWorkspace((current) => {
      if (!current) return current;
      const projects = current.projects.filter((item) => item.id !== target.id);
      if (current.project?.id !== target.id) return { ...current, projects };
      return {
        ...current,
        project: null,
        projects,
        agents: [],
        sessions: [],
        deleted_sessions: [],
        collaborations: [],
        plans: [],
        handoffs: [],
        artifacts: [],
        active_orchestrator_session_id: null,
      };
    });
    setDialog(null);
    notify(`已删除项目「${target.name}」`, "success");
    await refreshWorkspace(activeProjectIdRef.current, { silent: true, preserveSession: !wasActive });
  };

  const handleCreateProject = async (
    input: CreateProjectInput,
  ): Promise<boolean> => {
    try {
      const project = await createProject(input);
      setRoomWorkspace(null);
      activeProjectIdRef.current = project.id;
      await refreshWorkspace(project.id, { preserveSession: false });
      setView("workspace");
      setDialog(null);
      notify(`项目“${project.name}”已创建`, "success");
      return true;
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      return false;
    }
  };

  const handleDecideHandoff = async (
    handoffId: string,
    approve: boolean,
  ): Promise<boolean> => {
    if (!project) {
      return false;
    }
    const projectId = project.id;
    try {
      await decideHandoff(handoffId, approve);
      notify(approve ? "成员已加入项目" : "补人请求已拒绝", "success");
      if (activeProjectIdRef.current === projectId) {
        await refreshWorkspace(projectId, {
          silent: true,
          preserveSession: true,
        });
      }
      return true;
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      return false;
    }
  };

  const handleAddAgent = async (agentId: string): Promise<boolean> => {
    if (!project) {
      return false;
    }
    const projectId = project.id;
    try {
      await addProjectAgent(projectId, agentId);
      notify("成员已加入当前项目", "success");
      if (activeProjectIdRef.current === projectId) {
        await refreshWorkspace(projectId, {
          silent: true,
          preserveSession: true,
        });
      }
      return true;
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      return false;
    }
  };

  const handleCreateLibraryAgent = async (
    input: AgentDraft,
  ): Promise<boolean> => {
    try {
      await createLibraryAgent(input);
      await refreshLibrary();
      setDialog(null);
      notify(`智能体“${input.name}”已创建`, "success");
      return true;
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      return false;
    }
  };

  const handleUpdateLibraryAgent = async (
    agentId: string,
    input: ProjectAgentUpdate,
  ): Promise<boolean> => {
    try {
      const updated = await updateLibraryAgent(agentId, input);
      setLibrary((current) => ({
        ...current,
        agents: current.agents.map((agent) =>
          agent.id === updated.id ? updated : agent,
        ),
      }));
      notify(`模板“${updated.name}”已保存`, "success");
      return true;
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      return false;
    }
  };

  const handleUpdateProjectAgent = async (
    projectId: string,
    agentId: string,
    input: ProjectAgentUpdate,
  ): Promise<boolean> => {
    try {
      const updated = await updateProjectAgent(projectId, agentId, input);
      setWorkspace((current) => current?.project?.id === projectId ? {
        ...current,
        agents: current.agents.map((agent) => agent.id === updated.id
          ? { ...updated, running: agent.running }
          : agent),
      } : current);
      if (activeProjectIdRef.current === projectId) {
        void refreshWorkspace(projectId, { silent: true, preserveSession: true });
      }
      notify(`项目成员“${updated.name}”的配置已保存`, "success");
      return true;
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      return false;
    }
  };

  const handleUpdateDailyAgent = async (input: DailyAgentUpdate): Promise<boolean> => {
    try {
      const agent = await updateDailyAgent(input);
      setWorkspace((current) => current?.daily ? {
        ...current,
        daily: { ...current.daily, agent },
      } : current);
      // This refresh supersedes workspace reads started before the save.
      void refreshWorkspace(activeProjectIdRef.current, { silent: true });
      notify("助手配置已保存", "success");
      return true;
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      return false;
    }
  };

  const handleCreateCombination = async (input: {
    name: string;
    agent_ids: string[];
  }): Promise<boolean> => {
    try {
      await createCombination(input);
      await refreshLibrary();
      setDialog(null);
      notify(`组合“${input.name}”已创建`, "success");
      return true;
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      return false;
    }
  };

  const handleDeleteLibraryAgent = async (agentId: string): Promise<void> => {
    await deleteLibraryAgent(agentId);
    await refreshLibrary();
    notify("模板已删除", "success");
  };

  const handleChangeCombinationMembers = async (
    combinationId: string,
    agentIds: string[],
  ): Promise<void> => {
    const updated = await updateCombination(combinationId, agentIds);
    setLibrary((current) => ({
      ...current,
      combinations: current.combinations.map((combination) =>
        combination.id === updated.id ? updated : combination,
      ),
    }));
    notify(`组合“${updated.name}”已更新`, "success");
  };

  const handleDeleteCombination = async (combinationId: string): Promise<void> => {
    await deleteCombination(combinationId);
    setLibrary((current) => ({
      ...current,
      combinations: current.combinations.filter((combination) => combination.id !== combinationId),
    }));
    notify("组合已删除", "success");
  };

  const handleUpdateCombinationMember = async (
    combinationId: string,
    agentId: string,
    input: ProjectAgentUpdate,
  ): Promise<boolean> => {
    try {
      const updated = await updateCombinationMember(combinationId, agentId, input);
      setLibrary((current) => ({
        ...current,
        combinations: current.combinations.map((combination) => combination.id === combinationId
          ? {
              ...combination,
              members: combination.members.map((member) => member.agent_id === agentId
                ? { ...member, agent: updated }
                : member),
            }
          : combination),
      }));
      notify(`成员“${updated.name}”配置已保存`, "success");
      return true;
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
      return false;
    }
  };

  const openArtifact = (artifactId: string, returnView: WorkboardView = "overview") => {
    setSelectedArtifactId(artifactId);
    setArtifactReturnView(returnView);
    setInspectorView("artifact");
    setInspectorOpen(true);
  };

  const openFileChanges = (sessionId: string, summary: TurnFileChanges, path?: string) => {
    if (!project || sessionId !== selectedSessionId || messageState.session?.id !== sessionId) {
      return;
    }
    openChangeReview({
      scope: "turn",
      sessionId,
      turn: summary,
      path,
    });
  };

  const openChangeReview = (input: {
    scope: ChangeScope;
    sessionId?: string | null;
    turn?: TurnFileChanges;
    path?: string;
    fromWorkboard?: boolean;
  }) => {
    if (!project) {
      return;
    }
    setChangeReviewRequest((current) => ({
      projectId: project.id,
      sessionId: input.sessionId ?? selectedSessionId,
      sequence: (current?.sequence ?? 0) + 1,
      scope: input.scope,
      path: input.path,
      turn: input.turn,
      fromWorkboard: input.fromWorkboard,
    }));
    setRoomWorkspace(null);
  };

  const closeChangeReview = () => {
    setChangeReviewRequest(null);
    requestAnimationFrame(() => {
      const selector = activeChangeReview?.fromWorkboard
        ? "[data-workboard-review-trigger]"
        : "[data-change-review-trigger]";
      const trigger = document.querySelector<HTMLButtonElement>(selector) ??
        document.querySelector<HTMLButtonElement>('[aria-controls="project-inspector"]');
      trigger?.focus({ preventScroll: true });
    });
  };

  const openChangesFromWorkboard = (scope: ChangeScope, path?: string) => {
    openChangeReview({ scope, path, turn: scope === "turn" ? latestTurnChanges : undefined, fromWorkboard: true });
  };

  const closeWorkboard = () => {
    setInspectorView("overview");
    setInspectorOpen(false);
    requestAnimationFrame(() => {
      document.querySelector<HTMLButtonElement>('[aria-controls="project-inspector"]')?.focus();
    });
  };

  const navigate = (nextView: ViewName) => {
    setSettingsOpen(false);
    setRoomWorkspace(null);
    setProjectAgentEditor(null);
    setChangeReviewRequest(null);
    setProjectFilesLocation(null);
    if (project && nextView === "workspace") {
      void refreshWorkspace(project.id, { silent: true });
    }
    setView(nextView);
  };

  const closeProjectFiles = () => {
    setProjectFilesLocation(null);
    requestAnimationFrame(() => {
      const trigger = document.querySelector<HTMLButtonElement>("[data-project-files-trigger]") ??
        document.querySelector<HTMLButtonElement>('[aria-controls="project-inspector"]');
      trigger?.focus({ preventScroll: true });
    });
  };

  const openRoom = (room: {
    id: string;
    title: string;
    projectId?: string;
  }) => {
    if (!project || !selectedSession) {
      return;
    }
    setRoomWorkspace({
      kind: "room",
      room: { id: room.id, title: room.title, projectId: room.projectId ?? project.id },
      sourceProjectId: project.id,
      sourceSessionId: selectedSession.id,
    });
    setView("workspace");
  };

  const openCurrentSessionRoom = async () => {
    if (!project || !selectedSession || roomOpening) {
      return;
    }
    const projectId = project.id;
    const sessionId = selectedSession.id;
    const revision = projectSelectionRevisionRef.current;
    setRoomOpening(true);
    try {
      const rooms = await listRooms(projectId);
      if (activeProjectIdRef.current !== projectId || selectedSessionRef.current !== sessionId ||
        viewRef.current !== "workspace" || projectSelectionRevisionRef.current !== revision) return;
      const room = rooms.find((item) => item.origin.session_id === sessionId);
      if (!room) {
        notify("当前会话还没有关联的推演室", "neutral");
        return;
      }
      setRoomWorkspace((current) => current ?? {
        kind: "room",
        room: { id: room.id, title: room.title, projectId },
        sourceProjectId: projectId,
        sourceSessionId: sessionId,
      });
    } catch (requestError: unknown) {
      notify(errorMessage(requestError), "danger");
    } finally {
      setRoomOpening(false);
    }
  };

  const openRoomHistory = () => {
    if (!project) return;
    setRoomWorkspace({
      kind: "history",
      room: currentRoom ?? null,
      sourceProjectId: project.id,
      sourceSessionId: selectedSessionId,
    });
  };

  const focusRoomHistoryTrigger = () => {
    requestAnimationFrame(() => {
      const trigger = document.querySelector<HTMLButtonElement>("[data-room-history-trigger]") ??
        document.querySelector<HTMLButtonElement>('[aria-controls="project-inspector"]');
      trigger?.focus({ preventScroll: true });
    });
  };

  const closeRoomHistory = () => {
    setRoomWorkspace((current) => {
      if (current?.kind !== "history") return current;
      return current.room ? { ...current, kind: "room", room: current.room } : null;
    });
    focusRoomHistoryTrigger();
  };

  const openHistoricalRoom = (room: RoomSummary) => {
    setRoomWorkspace((current) => {
      if (current?.kind !== "history") return current;
      return {
        ...current,
        kind: "room",
        room: { id: room.id, title: room.title, projectId: roomHistoryProjectId },
      };
    });
    focusRoomHistoryTrigger();
  };

  const returnToRoomSource = () => {
    if (!activeRoomWorkspace) return;
    const { sourceProjectId, sourceSessionId } = activeRoomWorkspace;
    if (sourceSessionId) void openSessionInProject(sourceProjectId, sourceSessionId);
    else setRoomWorkspace(null);
  };

  const openRoomSourceSession = (sessionId: string) => {
    if (currentRoom) void openSessionInProject(currentRoom.projectId, sessionId);
  };

  if (initialLoading && !workspace) {
    return (
      <div className="app-loading">
        <BrandMark size={38} />
        <span>正在读取 Nexora 工作区</span>
        <Spinner size={18} />
      </div>
    );
  }

  if (!workspace) {
    return (
      <>
        <div className="app-loading app-loading--error">
          <TriangleAlert size={26} />
          <strong>无法打开工作区</strong>
          <p>{initialError ?? "工作区数据未返回"}</p>
          <button
            type="button"
            className="primary-button"
            onClick={() => setInitialAttempt((value) => value + 1)}
          >
            <RotateCcw size={15} />
            重新连接
          </button>
        </div>
        <ToastRegion toasts={toasts} dismiss={dismiss} />
      </>
    );
  }

  return (
    <div
      className={cx(
        "app-shell",
        settingsOpen && "app-shell--settings",
      )}
      style={{ "--inspector-width": inspectorWidth + "px" } as CSSProperties}
    >
      <Sidebar
        workspace={workspace}
        inert={workboardDrawerOpen}
        view={settingsOpen ? "settings" : view}
        settingsButtonRef={settingsButtonRef}
        selectedSessionId={selectedSessionId}
        selectedDailySessionId={selectedDailySessionId}
        onNavigate={navigate}
        onOpenSettings={() => setSettingsOpen(true)}
        onSelectProject={(projectId) => {
          setSettingsOpen(false);
          void switchProject(projectId);
        }}
        onSelectSession={selectSession}
        onSelectDailySession={(session) => {
          setSettingsOpen(false);
          selectDailySession(session);
        }}
        onStartProjectChat={startProjectConversation}
        onStartDailyChat={() => {
          setSettingsOpen(false);
          startDailyConversation();
        }}
        onCreateProject={() => {
          setSettingsOpen(false);
          setDialog({ kind: "project" });
        }}
        onDeleteProject={(target) => setDialog({ kind: "delete-project", project: target })}
        onDeleteSession={(session) => setDialog({ kind: "delete-session", session })}
      />

      <div className="workspace-main" hidden={settingsOpen} inert={workboardDrawerOpen}>
        {view === "daily" ? (
          dailyAgent ? (
            <DailyWorkspace
              agent={dailyAgent}
              session={selectedDailySession}
              messages={dailyMessageState.messages}
              messagesLoading={dailyMessageState.loading}
              messagesError={dailyMessageState.error}
              library={library}
              workspaceModel={workspace.model}
              modelControls={modelControls}
              draft={draft}
              pendingImages={activePendingImages}
              imageError={activeImageError}
              composerFocusRequest={composerFocusRequest}
              sending={dailySending}
              stopping={dailyStopping}
              folderOpening={folderOpening}
              renamePending={renamePending}
              onDraftChange={setDraft}
              onAddImages={handleAddImages}
              onRemoveImage={(localId) => {
                void handleRemoveImage(localId);
              }}
              onSend={(delivery) => {
                void handleDailySend(delivery);
              }}
              onStop={() => {
                void handleDailyStopSession();
              }}
              onRenameSession={handleRenameDailySession}
              onDeleteSession={(session) => setDialog({ kind: "delete-session", session })}
              onRetryMessages={() => {
                void dailyMessageState.reload();
              }}
              onOpenFolder={() => {
                void handleOpenDailyFolder();
              }}
              onDecideDraft={handleDailyDraftDecision}
            />
          ) : (
            <main className="chat-column">
              <div className="empty-state daily-unavailable">
                <div className="empty-state__icon">
                  <TriangleAlert size={21} />
                </div>
                <h3>日常对话暂不可用</h3>
                <p>工作区没有返回日常助手配置，请重新连接后再试。</p>
                <button
                  type="button"
                  className="secondary-button"
                  onClick={() => setInitialAttempt((value) => value + 1)}
                >
                  <RotateCcw size={15} />
                  重新连接
                </button>
              </div>
            </main>
          )
        ) : activeProjectAgentEditor && project && selectedAgent ? (
          <EditAgentConfiguration
            key={`${project.id}:${selectedAgent.id}`}
            scope="project"
            agent={selectedAgent}
            projectName={project.name}
            library={library}
            workspaceModel={workspace.model}
            onClose={() => {
              setProjectAgentEditor(null);
              requestAnimationFrame(() => {
                document.querySelector<HTMLButtonElement>("[data-project-agent-config]")?.focus();
              });
            }}
            onSave={async (agentId, changes) => {
              const saved = await handleUpdateProjectAgent(project.id, agentId, changes);
              if (saved) {
                setProjectAgentEditor((current) => current === activeProjectAgentEditor ? null : current);
              }
              return saved;
            }}
          />
        ) : activeRoomWorkspace && project ? (
          <>
            {currentRoom ? (
              <RoomsWorkspace
                key={`${currentRoom.projectId}:${currentRoom.id}`}
                roomProjectId={currentRoom.projectId}
                roomId={currentRoom.id}
                projects={workspace.projects}
                fallbackTitle={currentRoom.title}
                sourceSessionId={activeRoomWorkspace.sourceSessionId}
                sourceSessionTitle={selectedSession?.title ?? ""}
                hidden={activeRoomWorkspace.kind === "history"}
                onBackToSource={returnToRoomSource}
                onOpenHistory={openRoomHistory}
                onOpenSession={openRoomSourceSession}
              />
            ) : null}
            {activeRoomWorkspace.kind === "history" ? (
              <RoomHistoryWorkspace
                key={roomHistoryProjectId}
                projectId={roomHistoryProjectId}
                projectName={workspace.projects.find((item) => item.id === roomHistoryProjectId)?.name ?? roomHistoryProjectId}
                sessions={roomHistoryProjectId === project.id ? [...workspace.sessions, ...workspace.deleted_sessions] : []}
                currentRoomId={currentRoom?.id}
                onBack={closeRoomHistory}
                onOpenRoom={openHistoricalRoom}
              />
            ) : null}
          </>
        ) : view === "workspace" && project && activeChangeReview ? (
          <ChangeReviewView
            key={`${activeChangeReview.projectId}:${activeChangeReview.sessionId ?? ""}:${activeChangeReview.sequence}`}
            projectId={project.id}
            projectName={project.name}
            turn={
              activeChangeReview.turn && activeChangeReview.sessionId
                ? {
                    sessionId: activeChangeReview.sessionId,
                    summary: activeChangeReview.turn,
                    path: activeChangeReview.path,
                  }
                : latestTurnReview
            }
            initialScope={activeChangeReview.scope}
            initialPath={activeChangeReview.path}
            onClose={closeChangeReview}
          />
        ) : activeProjectFiles && project ? (
          <ProjectFilesWorkspace
            key={project.id}
            projectId={project.id}
            projectName={project.name}
            onClose={closeProjectFiles}
            onDocumentRegistered={() => {
              if (activeProjectIdRef.current === project.id) {
                void refreshWorkspace(project.id, { silent: true, preserveSession: true });
              }
            }}
          />
        ) : view === "workspace" && project ? (
          <ChatWorkspace
            project={project}
            agents={workspace.agents}
            agent={selectedAgent}
            session={selectedSession}
            messages={messageState.messages}
            messagesLoading={messageState.loading}
            messagesError={messageState.error}
            collaboration={currentCollaboration}
            artifacts={workspace.artifacts}
            deletedSessions={workspace.deleted_sessions}
            draft={draft}
            pendingImages={activePendingImages}
            imageError={activeImageError}
            composerFocusRequest={composerFocusRequest}
            mode={composerMode}
            modelControls={modelControls}
            selectedArtifactId={selectedArtifactRef}
            sending={sending}
            stopping={stopping}
            collaborationActionPending={collaborationActionPending}
            renamePending={renamePending}
            workboardOpen={workboardVisible}
            onToggleWorkboard={() => {
              if (inspectorOpen) closeWorkboard();
              else setInspectorOpen(true);
            }}
            onSelectProject={() => {
              setView("workspace");
              setInspectorView("overview");
              setInspectorOpen(true);
            }}
            onRetryMessages={() => {
              void messageState.reload();
            }}
            onDraftChange={setDraft}
            onAddImages={handleAddImages}
            onRemoveImage={(localId) => {
              void handleRemoveImage(localId);
            }}
            onModeChange={handleModeChange}
            onArtifactChange={setArtifactRef}
            onSend={(delivery) => {
              void handleProjectSend(delivery);
            }}
            onStop={() => {
              void handleSessionExecution();
            }}
            onResumeHandoff={(handoffId) => {
              void handleSessionExecution(handoffId);
            }}
            onStopCollaboration={() => {
              void handleCollaborationAction();
            }}
            onResumeCollaboration={() => {
              void handleCollaborationAction();
            }}
            onOpenAgentDetail={() => {
              if (selectedAgent) {
                setProjectAgentEditor({
                  projectId: project.id,
                  agentId: selectedAgent.id,
                  sessionId: selectedSessionId,
                });
              }
            }}
            onOpenArtifact={openArtifact}
            onOpenFileChanges={openFileChanges}
            onOpenChangeReview={() =>
              openChangeReview({
                scope: latestTurnChanges ? "turn" : "branch",
                sessionId: selectedSessionId,
                turn: latestTurnChanges,
              })
            }
            onOpenSession={openProjectSession}
            onOpenRoom={openRoom}
            onRenameSession={handleRenameSession}
            onDeleteSession={(session) => setDialog({ kind: "delete-session", session })}
          />
        ) : view === "workspace" ? (
          <main className="chat-column">
            <EmptyState
              icon={<FolderPlus size={24} />}
              title={workspace.projects.length ? "请选择一个项目" : "还没有项目"}
              description={workspace.projects.length ? "从左侧项目树选择项目。" : "创建项目后即可组织智能体和会话。"}
              action={!workspace.projects.length ? (
                <button type="button" className="primary-button" onClick={() => setDialog({ kind: "project" })}>
                  <FolderPlus size={15} />
                  创建项目
                </button>
              ) : null}
            />
          </main>
        ) : view === "agents" ? (
          <AgentsLibraryView
            library={library}
            workspaceModel={workspace.model}
            dailyAgent={dailyAgent}
            loading={libraryLoading}
            currentProjectName={project?.name ?? null}
            projectAgents={workspace.agents}
            onNewAgent={() => setDialog({ kind: "create-agent" })}
            onNewCombination={() => setDialog({ kind: "create-combination" })}
            onCreateProjectFromCombination={(combinationId) =>
              setDialog({ kind: "project", combinationId })
            }
            onAddToProject={handleAddAgent}
            onSaveTemplate={handleUpdateLibraryAgent}
            onSaveDailyAgent={handleUpdateDailyAgent}
            onSaveCombinationMember={handleUpdateCombinationMember}
            onDeleteTemplate={handleDeleteLibraryAgent}
            onChangeCombinationMembers={handleChangeCombinationMembers}
            onDeleteCombination={handleDeleteCombination}
          />
        ) : (
          <PluginsLibraryView library={library} loading={libraryLoading} />
        )}
      </div>

      <SettingsView
        open={settingsOpen}
        onClose={() => {
          setSettingsOpen(false);
          settingsButtonRef.current?.focus();
        }}
        onSaved={handleModelSettingsSaved}
      />

      {workboardDrawerOpen ? (
        <div className="workboard-scrim" aria-hidden="true" onClick={closeWorkboard} />
      ) : null}
      {workboardVisible ? (
        <ProjectInspector
          key={project.id}
          workspace={workspace}
          library={library}
          drawer={workboardDrawer}
          view={inspectorView}
          currentSession={selectedSession}
          artifactReturnView={artifactReturnView}
          selectedArtifactId={selectedArtifactId}
          latestChanges={latestTurnChanges}
          roomOpening={roomOpening}
          onWidthChange={setInspectorWidth}
          onClose={closeWorkboard}
          onOpenRoom={() => {
            void openCurrentSessionRoom();
          }}
          onOpenRoomHistory={openRoomHistory}
          onSelectView={setInspectorView}
          onOpenProjectFiles={() => {
            setProjectFilesLocation({ projectId: project.id, sessionId: selectedSessionId });
          }}
          onOpenChanges={openChangesFromWorkboard}
          onOpenArtifact={(artifactId) => openArtifact(
            artifactId,
            inspectorView === "artifact" ? artifactReturnView : inspectorView,
          )}
          onOpenSession={openProjectSession}
          onAddMember={() => setDialog({ kind: "add-member" })}
          onDecideHandoff={handleDecideHandoff}
        />
      ) : null}

      {workspaceLoading && !settingsOpen && view === "workspace" ? (
        <div className="workspace-loading-bar" role="status">
          <Activity size={14} />
          刷新项目数据
        </div>
      ) : null}

      {dialog?.kind === "project" ? (
        <ProjectCreateDialog
          library={library}
          initialCombinationId={dialog.combinationId}
          onClose={() => setDialog(null)}
          onCreate={handleCreateProject}
        />
      ) : null}
      {dialog?.kind === "delete-project" ? (
        <ConfirmActionDialog
          title="删除项目"
          description={`将「${dialog.project.name}」从项目树移除。`}
          note="项目中的执行和协作会结束。系统会保留本地工作文件夹和已有记录。"
          confirmLabel="确认删除"
          danger
          onConfirm={() => handleDeleteProject(dialog.project)}
          onClose={() => setDialog(null)}
        />
      ) : null}
      {dialog?.kind === "delete-session" ? (
        <SessionDeleteDialog
          session={dialog.session}
          stopsCollaboration={workspace.collaborations.some((collaboration) =>
            (collaboration.status === "running" || collaboration.status === "paused") &&
            (collaboration.orchestrator_session_id ?? collaboration.starter_session_id) === dialog.session.id
          )}
          onClose={() => setDialog(null)}
          onDelete={handleDeleteSession}
        />
      ) : null}
      {dialog?.kind === "add-member" && project ? (
        <AddMemberDialog
          projectName={project.name}
          agents={workspace.agents}
          library={library}
          onClose={() => setDialog(null)}
          onAdd={async (agentId) => {
            const added = await handleAddAgent(agentId);
            if (added) {
              setDialog(null);
            }
            return added;
          }}
        />
      ) : null}
      {dialog?.kind === "create-agent" ? (
        <CreateAgentDialog
          library={library}
          workspaceModel={workspace.model}
          onClose={() => setDialog(null)}
          onCreate={handleCreateLibraryAgent}
        />
      ) : null}
      {dialog?.kind === "create-combination" ? (
        <CreateCombinationDialog
          agents={library.agents}
          onClose={() => setDialog(null)}
          onCreate={handleCreateCombination}
        />
      ) : null}

      <ToastRegion toasts={toasts} dismiss={dismiss} />
    </div>
  );
}
