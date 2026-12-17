import { ApiError } from "./api";
import type { AgentProcess } from "./types";

export type RoomStatus = "running" | "paused" | "completed";

export function roomStatusLabel(status: RoomStatus): string {
  if (status === "running") return "进行中";
  if (status === "paused") return "已暂停";
  return "已完成";
}

export interface RoomOrigin {
  kind: string;
  session_id?: string | null;
  scene_id?: string | null;
  scene_title?: string | null;
  chapter?: number | string | null;
  [key: string]: unknown;
}

export interface RoomSummary {
  id: string;
  title: string;
  goal: string;
  status: RoomStatus;
  origin: RoomOrigin;
  created_at: string;
  summary: string | null;
  error: string | null;
}

export interface RoomParticipant {
  id: string;
  name: string;
  agent_id: string;
}

export interface RoomMaterial {
  id?: string | number;
  title: string;
  content: string;
  source?: string | null;
}

export interface RoomMessage {
  id: string | number;
  job_id?: string | null;
  speaker_id: string;
  speaker_name: string;
  content: string;
  created_at: string;
  process?: AgentProcess;
}

export interface RoomSidebarItem {
  id: string | number;
  job_id?: string | null;
  role: "user" | "assistant";
  content: string;
  created_at: string;
  process?: AgentProcess;
}

export interface RoomReplyDraft {
  job_id: string;
  content: string;
  created_at: string;
  status: "running";
  process: AgentProcess;
}

export interface RoomDetail extends RoomSummary {
  project_id: string;
  updated_at: string;
  active_job_id: string | null;
  active_speaker: string | null;
  participants: RoomParticipant[];
  materials: RoomMaterial[];
  messages: RoomMessage[];
  sidebar: RoomSidebarItem[];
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

async function readResponsePayload(response: Response): Promise<unknown> {
  const contentType = response.headers.get("content-type") ?? "";
  if (response.status === 204) {
    return null;
  }
  return contentType.includes("application/json")
    ? response.json()
    : response.text();
}

async function request<T>(
  path: string,
  { method = "GET", body, signal }: RequestOptions = {},
): Promise<T> {
  const response = await fetch(path, {
    method,
    signal,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const payload = await readResponsePayload(response);
  if (!response.ok) {
    const detail =
      readDetail(payload) ||
      (typeof payload === "string" && payload.trim()) ||
      `请求失败（${response.status}）`;
    throw new ApiError(detail, response.status);
  }
  return payload as T;
}

function projectPath(projectId: string): string {
  return `/api/projects/${encodeURIComponent(projectId)}`;
}

function roomPath(projectId: string, roomId: string): string {
  return `${projectPath(projectId)}/rooms/${encodeURIComponent(roomId)}`;
}

export function roomEventsPath(projectId: string, roomId: string): string {
  return `${roomPath(projectId, roomId)}/events`;
}

function normalizeRoomOrigin(value: unknown): RoomOrigin {
  if (value && typeof value === "object" && "kind" in value) {
    const origin = value as RoomOrigin;
    return {
      ...origin,
      kind: typeof origin.kind === "string" ? origin.kind : "manual",
    };
  }
  return { kind: "manual" };
}

function normalizeRoomSummary(data: RoomSummary): RoomSummary {
  return {
    ...data,
    origin: normalizeRoomOrigin(data.origin),
  };
}

function normalizeRoomDetail(data: RoomDetail): RoomDetail {
  return {
    ...normalizeRoomSummary(data),
    project_id: data.project_id,
    participants: Array.isArray(data.participants) ? data.participants : [],
    materials: Array.isArray(data.materials) ? data.materials : [],
    messages: Array.isArray(data.messages) ? data.messages : [],
    sidebar: Array.isArray(data.sidebar) ? data.sidebar : [],
    updated_at: data.updated_at ?? data.created_at,
    active_job_id: data.active_job_id ?? null,
    active_speaker: data.active_speaker ?? null,
  };
}

export async function getRoom(
  projectId: string,
  roomId: string,
  signal?: AbortSignal,
): Promise<RoomDetail> {
  const data = await request<RoomDetail>(
    roomPath(projectId, roomId),
    { signal },
  );
  return normalizeRoomDetail(data);
}

export async function listRooms(
  projectId: string,
  signal?: AbortSignal,
): Promise<RoomSummary[]> {
  const data = await request<RoomSummary[]>(`${projectPath(projectId)}/rooms`, {
    signal,
  });
  return Array.isArray(data) ? data.map(normalizeRoomSummary) : [];
}

export async function sendRoomDirect(
  projectId: string,
  roomId: string,
  content: string,
): Promise<RoomDetail> {
  const data = await request<RoomDetail>(
    `${roomPath(projectId, roomId)}/direct`,
    { method: "POST", body: { content } },
  );
  return normalizeRoomDetail(data);
}

export async function pauseRoom(
  projectId: string,
  roomId: string,
): Promise<RoomDetail> {
  const data = await request<RoomDetail>(
    `${roomPath(projectId, roomId)}/pause`,
    { method: "POST" },
  );
  return normalizeRoomDetail(data);
}

export async function resumeRoom(
  projectId: string,
  roomId: string,
): Promise<RoomDetail> {
  const data = await request<RoomDetail>(
    `${roomPath(projectId, roomId)}/resume`,
    { method: "POST" },
  );
  return normalizeRoomDetail(data);
}
