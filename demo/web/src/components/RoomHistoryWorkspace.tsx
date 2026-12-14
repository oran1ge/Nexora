import { ArrowLeft, ChevronRight, History, Search } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { listRooms, roomStatusLabel, type RoomSummary } from "../studioApi";
import type { Session } from "../types";
import { errorMessage, isAbortError } from "../utils";
import { EmptyState, InlineNotice, Spinner } from "./ui";
import "./studio.css";

type HistoryState =
  | { status: "loading" }
  | { status: "error"; message: string }
  | { status: "ready"; rooms: RoomSummary[] };

const historyDateFormat = new Intl.DateTimeFormat("zh-CN", {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "2-digit",
  minute: "2-digit",
  hour12: false,
});

function historyDate(value: string): string {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "时间未知" : historyDateFormat.format(date);
}

export function RoomHistoryWorkspace({
  projectId,
  projectName,
  sessions,
  currentRoomId,
  onBack,
  onOpenRoom,
}: {
  projectId: string;
  projectName: string;
  sessions: Pick<Session, "id" | "title">[];
  currentRoomId?: string;
  onBack: () => void;
  onOpenRoom: (room: RoomSummary) => void;
}) {
  const [state, setState] = useState<HistoryState>({ status: "loading" });
  const [query, setQuery] = useState("");
  const [attempt, setAttempt] = useState(0);
  const backButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    backButton.current?.focus({ preventScroll: true });
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    setState({ status: "loading" });
    void listRooms(projectId, controller.signal)
      .then((rooms) => {
        if (!controller.signal.aborted) setState({ status: "ready", rooms });
      })
      .catch((error: unknown) => {
        if (!controller.signal.aborted && !isAbortError(error)) {
          setState({ status: "error", message: errorMessage(error) });
        }
      });
    return () => controller.abort();
  }, [projectId, attempt]);

  const sessionTitles = new Map(sessions.map(({ id, title }) => [id, title]));
  const needle = query.trim().toLocaleLowerCase();
  const rooms = state.status === "ready"
    ? state.rooms.flatMap((room) => {
      const source = room.origin.session_id ? sessionTitles.get(room.origin.session_id) : undefined;
      const searchText = [room.title, room.goal, source].join(" ").toLocaleLowerCase();
      return searchText.includes(needle) ? [{ room, source }] : [];
    })
    : [];

  return (
    <main
      className="room-session-shell room-history"
      aria-label="历史推演"
      onKeyDown={(event) => {
        if (event.key !== "Escape" || event.defaultPrevented) return;
        event.preventDefault();
        onBack();
      }}
    >
      <header className="chat-header room-history__header">
        <button
          ref={backButton}
          type="button"
          className="inspector-toggle workspace-return-button"
          onClick={onBack}
        >
          <ArrowLeft size={14} aria-hidden="true" />
          {currentRoomId ? "返回推演室" : "返回聊天"}
        </button>
        <span className="agent-cube agent-cube--large" aria-hidden="true"><History size={16} /></span>
        <h1>历史推演</h1>
        <div className="breadcrumbs"><span title={projectName}>{projectName}</span></div>
      </header>
      <div className="room-history__body">
        <div className="room-history__content">
          <label className="room-history__search">
            <Search size={16} aria-hidden="true" />
            <input
              type="search"
              aria-label="搜索推演"
              placeholder="搜索标题、议题或来源会话"
              value={query}
              onChange={(event) => setQuery(event.currentTarget.value)}
            />
          </label>

          {state.status === "loading" ? (
            <div className="room-history__loading"><Spinner label="正在读取推演记录" /></div>
          ) : state.status === "error" ? (
            <InlineNotice
              tone="danger"
              action={<button type="button" onClick={() => setAttempt((value) => value + 1)}>重试</button>}
            >
              {state.message}
            </InlineNotice>
          ) : rooms.length === 0 ? (
            <EmptyState
              icon={<History size={22} />}
              title={state.rooms.length ? "没有匹配的推演" : "此项目暂无推演记录"}
            />
          ) : (
            <ul className="room-history__list" aria-label="推演记录">
              {rooms.map(({ room, source }) => (
                <li key={room.id}>
                  <button
                    type="button"
                    className="room-history__row"
                    aria-current={room.id === currentRoomId ? "true" : undefined}
                    onClick={() => onOpenRoom(room)}
                  >
                    <span className="room-history__topic">
                      <strong title={room.title}>{room.title}</strong>
                      <span>{room.goal}</span>
                      {source ? <small title={source}>来源会话 · {source}</small> : null}
                    </span>
                    <span className="room-history__meta">
                      <span className={`studio-status studio-status--${room.status}`}>{roomStatusLabel(room.status)}</span>
                      <time dateTime={room.created_at}>{historyDate(room.created_at)}</time>
                    </span>
                    <ChevronRight size={15} aria-hidden="true" />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </div>
    </main>
  );
}
