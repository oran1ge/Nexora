import { useCallback, useEffect, useRef, useState } from "react";
import { getSessionMessages } from "../api";
import type {
  AgentProcess,
  LibraryDraft,
  Message,
  Session,
  SessionMessages,
} from "../types";
import { errorMessage, isAbortError } from "../utils";

interface SessionMessagesState {
  messages: Message[];
  session: Session | null;
  loading: boolean;
  error: string | null;
}

interface ReplyDraft {
  job_id: number;
  content: string;
  created_at: string;
  status: "running" | "completed" | "interrupted";
  process?: AgentProcess;
}

function withDraft(messages: Message[], draft: ReplyDraft | undefined): Message[] {
  if (!draft) {
    return messages;
  }
  const assistantId = `job-${draft.job_id}-assistant`;
  const replyStatus =
    draft.status === "running"
      ? "running"
      : draft.status === "interrupted"
        ? "cancelled"
        : undefined;
  const reply: Message = {
    id: assistantId,
    role: "assistant",
    content: draft.content,
    created_at: draft.created_at,
    status: replyStatus,
    process: draft.process,
  };
  const existing = messages.find((message) => message.id === assistantId);
  if (existing) {
    if (draft.status === "running" && existing.file_changes && !existing.content && !existing.process) {
      return messages.map((message) => message.id === assistantId ? { ...message, ...reply } : message);
    }
    return messages;
  }

  const promptIndex = messages.findIndex((message) => message.id === `job-${draft.job_id}-user`);
  const queuedIndex = messages.findIndex((message) => message.status === "queued");
  const insertAt = promptIndex >= 0 ? promptIndex + 1 : queuedIndex >= 0 ? queuedIndex : messages.length;
  return [...messages.slice(0, insertAt), reply, ...messages.slice(insertAt)];
}

const EMPTY_STATE: SessionMessagesState = {
  messages: [],
  session: null,
  loading: false,
  error: null,
};

export function useSessionMessages(
  sessionId: string | null,
  busy: boolean,
  onSessionUpdate: (session: Session) => void,
) {
  const [state, setState] = useState<SessionMessagesState>(EMPTY_STATE);
  const [progress, setProgress] = useState<{ sessionId: string; draft: ReplyDraft } | null>(null);
  const activeSessionRef = useRef(sessionId);
  const requestIdRef = useRef(0);
  const requestControllerRef = useRef<AbortController | null>(null);
  const inFlightRef = useRef(false);
  const pendingReloadRef = useRef<string | null>(null);

  activeSessionRef.current = sessionId;

  const load = useCallback(
    async (silent = false): Promise<void> => {
      const expectedSessionId = activeSessionRef.current;
      if (!expectedSessionId) {
        return;
      }
      if (inFlightRef.current) {
        pendingReloadRef.current = expectedSessionId;
        return;
      }

      pendingReloadRef.current = null;
      const requestId = ++requestIdRef.current;
      const controller = new AbortController();
      requestControllerRef.current?.abort();
      requestControllerRef.current = controller;
      inFlightRef.current = true;

      if (!silent) {
        setState((current) => ({
          ...current,
          loading: current.session?.id !== expectedSessionId,
          error: null,
          messages:
            current.session?.id === expectedSessionId ? current.messages : [],
          session:
            current.session?.id === expectedSessionId ? current.session : null,
        }));
      }

      try {
        const result = await getSessionMessages(
          expectedSessionId,
          controller.signal,
        );
        if (
          controller.signal.aborted ||
          requestId !== requestIdRef.current ||
          activeSessionRef.current !== expectedSessionId
        ) {
          return;
        }
        setState({
          messages: result.messages,
          session: result.session,
          loading: false,
          error: null,
        });
        onSessionUpdate(result.session);
      } catch (requestError: unknown) {
        if (
          controller.signal.aborted ||
          isAbortError(requestError) ||
          activeSessionRef.current !== expectedSessionId
        ) {
          return;
        }
        setState((current) => ({
          ...current,
          loading: false,
          error: errorMessage(requestError),
        }));
      } finally {
        if (requestId === requestIdRef.current) {
          inFlightRef.current = false;
          if (
            !controller.signal.aborted &&
            activeSessionRef.current === expectedSessionId &&
            pendingReloadRef.current === expectedSessionId
          ) {
            void load(true);
          }
        }
      }
    },
    [onSessionUpdate],
  );

  useEffect(() => {
    requestIdRef.current += 1;
    requestControllerRef.current?.abort();
    requestControllerRef.current = null;
    inFlightRef.current = false;
    pendingReloadRef.current = null;
    setProgress(null);
    setState(EMPTY_STATE);
    if (sessionId) {
      void load();
    }
    return () => {
      requestControllerRef.current?.abort();
      inFlightRef.current = false;
    };
  }, [load, sessionId]);

  useEffect(() => {
    if (!sessionId || !busy) {
      return;
    }
    const intervalId = window.setInterval(() => {
      void load(true);
    }, 2200);
    return () => window.clearInterval(intervalId);
  }, [busy, load, sessionId]);

  useEffect(() => {
    if (!sessionId || typeof EventSource === "undefined") {
      return;
    }
    const stream = new EventSource(`/api/sessions/${encodeURIComponent(sessionId)}/events`);
    let lastJob: number | undefined;
    stream.onmessage = (event) => {
      if (activeSessionRef.current !== sessionId) {
        return;
      }
      let draft: ReplyDraft | null;
      try {
        draft = JSON.parse(event.data) as ReplyDraft | null;
      } catch {
        return;
      }
      const needsReload = draft?.job_id !== lastJob || (draft !== null && draft.status !== "running");
      lastJob = draft?.job_id;
      setProgress(draft ? { sessionId, draft } : null);
      if (needsReload) {
        void load(true);
      }
    };
    stream.addEventListener("refresh", () => {
      if (activeSessionRef.current === sessionId) void load(true);
    });
    return () => stream.close();
  }, [sessionId, load]);

  const applyResponse = useCallback(
    (
      expectedSessionId: string,
      result: SessionMessages,
      options: { acceptPendingSelection?: boolean } = {},
    ) => {
      if (
        activeSessionRef.current !== expectedSessionId &&
        !(
          options.acceptPendingSelection &&
          activeSessionRef.current === null
        )
      ) {
        return;
      }
      const refreshAfterApply = activeSessionRef.current === expectedSessionId && inFlightRef.current;
      requestIdRef.current += 1;
      requestControllerRef.current?.abort();
      requestControllerRef.current = null;
      inFlightRef.current = false;
      setState({
        messages: result.messages,
        session: result.session,
        loading: false,
        error: null,
      });
      onSessionUpdate(result.session);
      if (refreshAfterApply) {
        void load(true);
      }
    },
    [load, onSessionUpdate],
  );

  const updateLibraryDraft = useCallback((draft: LibraryDraft) => {
    setState((current) => ({
      ...current,
      messages: current.messages.map((message) =>
        message.library_drafts?.some((item) => item.id === draft.id)
          ? {
              ...message,
              library_drafts: message.library_drafts.map((item) =>
                item.id === draft.id ? draft : item,
              ),
            }
          : message,
      ),
    }));
  }, []);

  return {
    ...state,
    messages: withDraft(
      state.session?.id === sessionId ? state.messages : EMPTY_STATE.messages,
      progress?.sessionId === sessionId ? progress.draft : undefined,
    ),
    reload: () => load(false),
    applyResponse,
    updateLibraryDraft,
  };
}
