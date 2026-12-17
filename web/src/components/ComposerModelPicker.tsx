import { ChevronDown } from "lucide-react";
import type { ChatModelSelection, ModelReference, ReasoningEffort } from "../types";
import { reasoningLabel, splitModelId } from "../utils";

export interface ComposerModelControls {
  options: ModelReference[];
  selection: ChatModelSelection | null;
  onChange: (selection: ChatModelSelection | null) => void;
}

export function ComposerModelPicker({
  modelId,
  defaultEfforts,
  controls,
  disclosureGroup,
  disabled,
}: {
  modelId: string;
  defaultEfforts?: ReasoningEffort[];
  controls: ComposerModelControls;
  disclosureGroup: string;
  disabled: boolean;
}) {
  const { options, selection, onChange } = controls;
  const currentId = selection?.model_id ?? modelId;
  const reference = options.find((option) => option.id === currentId);
  const modelName = splitModelId(currentId).modelName;
  const defaultName = splitModelId(modelId).modelName;
  const efforts = reference?.reasoning_efforts ?? (currentId === modelId ? defaultEfforts ?? [] : []);
  const selectedEffort = selection?.effort ?? null;
  const currentModelListed = options.some((option) => option.id === modelId);

  return (
    <details className="composer-menu composer-model-menu" name={disclosureGroup} data-composer-disclosure>
      <summary className="composer-menu__trigger composer-model-trigger" aria-label="模型和思考强度" title={currentId}>
        <span className="composer-model-menu__name">{modelName}</span>
        {selectedEffort ? <span className="composer-model-menu__effort">{reasoningLabel(selectedEffort)}</span> : null}
        <ChevronDown size={12} aria-hidden="true" />
      </summary>
      <div className="composer-popover composer-model-popover">
        <label>
          <span>模型</span>
          <select
            value={selection?.model_id ?? ""}
            disabled={disabled}
            onChange={(event) => {
              const next = event.target.value;
              onChange(next ? { model_id: next, effort: null } : null);
            }}
          >
            <option value="">跟随智能体（{defaultName}）</option>
            {!currentModelListed && modelId ? <option value={modelId}>{modelId}</option> : null}
            {options.map((option) => <option key={option.id} value={option.id}>{option.name || option.id}</option>)}
          </select>
        </label>
        <label>
          <span>思考强度</span>
          <select
            value={selectedEffort ?? ""}
            disabled={disabled || !currentId || efforts.length === 0}
            onChange={(event) => {
              const effort = efforts.find((value) => value === event.target.value) ?? null;
              onChange({ model_id: currentId, effort });
            }}
          >
            <option value="">默认配置</option>
            {efforts.map((effort) => <option key={effort} value={effort}>{reasoningLabel(effort)}</option>)}
          </select>
        </label>
        {efforts.length === 0 ? <p>此模型使用提供商默认的思考设置。</p> : null}
      </div>
    </details>
  );
}
