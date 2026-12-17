export function formatTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  return new Intl.DateTimeFormat("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

export function formatDateTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "时间未知";
  }
  return new Intl.DateTimeFormat("zh-CN", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

export function formatBytes(size: number): string {
  if (!Number.isFinite(size) || size < 0) {
    return "大小未知";
  }
  if (size < 1024) {
    return `${size} B`;
  }
  if (size < 1024 * 1024) {
    return `${(size / 1024).toFixed(1)} KB`;
  }
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

export function errorMessage(error: unknown): string {
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return "请求未完成，请稍后重试";
}

export function isOrchestratorName(name: string, role = ""): boolean {
  const value = `${name} ${role}`.toLowerCase();
  return value.includes("orchestrator") || value.includes("调度");
}

export const ORCHESTRATOR_ONLY_TOOL_IDS = new Set([
  "delegate_project_agent",
  "get_project_handoff",
  "list_project_agent_sessions",
  "read_project_plan",
  "start_project_room",
  "update_project_plan",
]);

export function splitModelId(model: string): {
  provider: string;
  modelName: string;
} {
  if (!model) {
    return { provider: "default", modelName: "工作区默认模型" };
  }
  const separator = model.indexOf("/");
  if (separator < 0) {
    return { provider: "default", modelName: model };
  }
  return {
    provider: model.slice(0, separator) || "default",
    modelName: model.slice(separator + 1) || "默认",
  };
}

export function reasoningLabel(value: string): string {
  const labels: Record<string, string> = {
    default: "工作区默认",
    none: "关闭",
    minimal: "极简",
    low: "低",
    medium: "标准",
    high: "高",
    xhigh: "极高",
    max: "最高",
  };
  return labels[value] ?? (value || "标准");
}

export function pluginDisplayName(plugin: {
  id: string;
  name: string;
}): string {
  const labels: Record<string, string> = {
    delegate_project_agent: "委派项目智能体",
    get_project_handoff: "读取项目交接",
    request_project_room: "申请项目推演室",
    start_project_room: "启动项目推演室",
    execute: "本机 Bash",
    write_project_file: "写入项目工作目录",
  };
  return labels[plugin.id] ?? plugin.name;
}

export function sortByCreatedAtDesc<T extends { created_at: string }>(
  items: T[],
): T[] {
  return [...items].sort(
    (left, right) =>
      new Date(right.created_at).getTime() - new Date(left.created_at).getTime(),
  );
}

export function cx(
  ...values: Array<string | false | null | undefined>
): string {
  return values.filter(Boolean).join(" ");
}

export function isAbortError(error: unknown): boolean {
  return error instanceof DOMException && error.name === "AbortError";
}
