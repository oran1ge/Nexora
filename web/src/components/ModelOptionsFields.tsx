import { ChevronDown } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { AgentModelOptions, WorkspaceModel } from "../types";
import { cx, reasoningLabel } from "../utils";
import { Field, SelectShell } from "./ui";

type ModelOptionValues = Required<AgentModelOptions>;
type ModelOptionsSource = Partial<Record<keyof AgentModelOptions, unknown>>;

function positiveInteger(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0 ? value : null;
}

function thinkingModeValue(value: unknown): ModelOptionValues["thinking_mode"] {
  return value === "enabled" || value === "disabled" ? value : null;
}

function inputNumber(input: HTMLInputElement): number | null {
  return input.value === "" ? null : input.valueAsNumber;
}

export function readModelOptions(source: ModelOptionsSource): ModelOptionValues {
  return {
    max_output_tokens: positiveInteger(source.max_output_tokens),
    request_timeout_seconds: positiveInteger(source.request_timeout_seconds),
    thinking_mode: thinkingModeValue(source.thinking_mode),
  };
}

export function modelOptionChanges(before: ModelOptionsSource, after: ModelOptionsSource): AgentModelOptions {
  const initial = readModelOptions(before);
  const next = readModelOptions(after);
  const changes: AgentModelOptions = {};
  if (initial.max_output_tokens !== next.max_output_tokens) {
    changes.max_output_tokens = next.max_output_tokens;
  }
  if (initial.request_timeout_seconds !== next.request_timeout_seconds) {
    changes.request_timeout_seconds = next.request_timeout_seconds;
  }
  if (initial.thinking_mode !== next.thinking_mode) {
    changes.thinking_mode = next.thinking_mode;
  }
  return changes;
}

export function thinkingModeLabel(mode: AgentModelOptions["thinking_mode"]): string {
  if (mode === "enabled") return "开启";
  if (mode === "disabled") return "关闭";
  return "模型默认";
}

function thinkingSupport(modelId: string) {
  const parts = modelId.trim().toLowerCase().split("/");
  const name = parts[parts.length - 1];
  const deepseek = name.startsWith("deepseek-v4") || name === "deepseek-flash" || name === "deepseek-reasoner";
  const trae = parts[0] === "trae-cn" || parts[0] === "trae-global";
  return { available: deepseek && !trae, trae };
}

export function AgentModelFields({ workspaceModel, model, value, disabled, onModelChange, onOptionsChange }: {
  workspaceModel: WorkspaceModel;
  model: string;
  value: AgentModelOptions & { reasoning: string };
  disabled?: boolean;
  onModelChange: (model: string) => void;
  onOptionsChange: (changes: AgentModelOptions & { reasoning?: string }) => void;
}) {
  const options = workspaceModel.options ?? [];
  const reference = model.trim() || workspaceModel.id;
  const wireModel = options.find((option) => option.id === reference)?.model_id ?? reference;

  return (
    <>
      <Field label="模型 ID" hint={options.length ? "选择或手动输入，留空继承工作区默认模型" : "留空使用工作区默认模型"}>
        <ModelPicker
          model={model}
          options={options}
          placeholder={workspaceModel.id}
          disabled={disabled}
          onModelChange={onModelChange}
        />
      </Field>
      <ModelOptionsFields modelId={wireModel} value={value} disabled={disabled} onChange={onOptionsChange} />
    </>
  );
}

/**
 * 模型选择器。原生 datalist 会按当前输入值过滤，已选模型时只剩一个匹配项，
 * 无法浏览其他模型；这里改为自定义下拉，点开即列出全部并支持搜索。
 */
function ModelPicker({
  model,
  options,
  placeholder,
  disabled,
  onModelChange,
}: {
  model: string;
  options: WorkspaceModel["options"];
  placeholder: string;
  disabled?: boolean;
  onModelChange: (model: string) => void;
}) {
  const listId = useId();
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const items = options ?? [];

  const filtered = useMemo(() => {
    const keyword = query.trim().toLocaleLowerCase();
    if (!keyword) {
      return items;
    }
    return items.filter((option) =>
      `${option.id} ${option.name}`.toLocaleLowerCase().includes(keyword),
    );
  }, [items, query]);

  useEffect(() => {
    if (!open) {
      return;
    }
    function handlePointerDown(event: MouseEvent) {
      if (!wrapRef.current?.contains(event.target as Node)) {
        setOpen(false);
      }
    }
    // 监听 window 捕获阶段并 stopPropagation：对话框自身在 document 冒泡阶段
    // 监听 Escape，事件从 window 向下传播时这里先拦截，否则按 Esc 会连对话框一起关掉。
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key !== "Escape") {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
    }
    document.addEventListener("mousedown", handlePointerDown);
    window.addEventListener("keydown", handleKeyDown, true);
    return () => {
      document.removeEventListener("mousedown", handlePointerDown);
      window.removeEventListener("keydown", handleKeyDown, true);
    };
  }, [open]);

  if (items.length === 0) {
    return (
      <input
        value={model}
        placeholder={placeholder}
        disabled={disabled}
        onChange={(event) => onModelChange(event.target.value)}
      />
    );
  }

  return (
    <div className="model-picker" ref={wrapRef}>
      <input
        value={model}
        placeholder={placeholder}
        disabled={disabled}
        role="combobox"
        aria-expanded={open}
        aria-controls={listId}
        aria-autocomplete="list"
        onChange={(event) => {
          onModelChange(event.target.value);
          setQuery(event.target.value);
          setOpen(true);
        }}
        onFocus={() => {
          setQuery("");
          setOpen(true);
        }}
      />
      <button
        type="button"
        className="model-picker__toggle"
        aria-label={open ? "收起模型列表" : "展开模型列表"}
        disabled={disabled}
        onClick={() => {
          // 收起时清空过滤；展开时也清空，方便浏览全部模型。
          setQuery("");
          setOpen((value) => !value);
        }}
      >
        <ChevronDown size={14} aria-hidden="true" />
      </button>
      {open ? (
        <ul className="model-picker__list" id={listId} role="listbox">
          {filtered.length === 0 ? (
            <li className="model-picker__empty">没有匹配的模型</li>
          ) : (
            filtered.map((option) => (
              <li key={option.id}>
                <button
                  type="button"
                  role="option"
                  aria-selected={option.id === model}
                  className={cx(
                    "model-picker__option",
                    option.id === model && "is-selected",
                  )}
                  onClick={() => {
                    onModelChange(option.id);
                    setOpen(false);
                  }}
                >
                  {option.id}
                </button>
              </li>
            ))
          )}
        </ul>
      ) : null}
    </div>
  );
}

export function ModelOptionsFields({
  modelId, value, disabled, onChange, settings = false, defaultMaxOutputTokens,
}: {
  modelId: string;
  value: AgentModelOptions & { reasoning: string };
  disabled?: boolean;
  onChange: (changes: AgentModelOptions & { reasoning?: string }) => void;
  settings?: boolean;
  defaultMaxOutputTokens?: number;
}) {
  const support = thinkingSupport(modelId);
  const thinkingAvailable = support.available || (settings && !support.trae);
  const thinkingMode = thinkingAvailable ? value.thinking_mode : null;
  const reasoningOptions = [...new Set(["default", "low", "medium", "high", "xhigh", value.reasoning].filter(Boolean))];
  const outputHint = defaultMaxOutputTokens == null
    ? "留空用默认"
    : `留空继承 ${defaultMaxOutputTokens.toLocaleString("zh-CN")}`;

  return (
    <div className="field-grid">
      <Field label="思考模式" hint={support.trae ? "Trae 仅转发思考等级" : "需提供商支持"}>
        <SelectShell>
          <select
            value={thinkingMode ?? ""}
            disabled={disabled || !thinkingAvailable}
            onChange={(event) => onChange({ thinking_mode: thinkingModeValue(event.target.value) })}
          >
            <option value="">模型默认</option>
            <option value="enabled">开启</option>
            <option value="disabled">关闭</option>
          </select>
        </SelectShell>
      </Field>
      <Field label="思考等级">
        <SelectShell>
          <select
            value={value.reasoning || "default"}
            disabled={disabled || thinkingMode === "disabled"}
            onChange={(event) => onChange({ reasoning: event.target.value })}
          >
            {reasoningOptions.map((option) => (
              <option key={option} value={option}>
                {settings && option === "default" ? "默认" : reasoningLabel(option)}
              </option>
            ))}
          </select>
        </SelectShell>
      </Field>
      <Field label="输出 token 上限" hint={outputHint}>
        <input
          type="number"
          min={1}
          max={Number.MAX_SAFE_INTEGER}
          value={value.max_output_tokens ?? ""}
          disabled={disabled}
          onChange={(event) => onChange({ max_output_tokens: inputNumber(event.currentTarget) })}
        />
      </Field>
      <Field label="请求超时（秒）" hint="留空用默认">
        <input
          type="number"
          min={1}
          max={Number.MAX_SAFE_INTEGER}
          value={value.request_timeout_seconds ?? ""}
          disabled={disabled}
          onChange={(event) => onChange({ request_timeout_seconds: inputNumber(event.currentTarget) })}
        />
      </Field>
    </div>
  );
}

export function ModelOptionsDetails({ modelId, value }: { modelId: string; value: AgentModelOptions }) {
  return (
    <>
      {thinkingSupport(modelId).available && value.thinking_mode ? (
        <div><dt>思考模式</dt><dd>{thinkingModeLabel(value.thinking_mode)}</dd></div>
      ) : null}
      {value.max_output_tokens != null ? <div><dt>输出 token 上限</dt><dd>{value.max_output_tokens}</dd></div> : null}
      {value.request_timeout_seconds != null ? <div><dt>请求超时</dt><dd>{value.request_timeout_seconds} 秒</dd></div> : null}
    </>
  );
}
