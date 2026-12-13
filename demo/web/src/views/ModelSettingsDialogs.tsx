import { Plus, Save } from "lucide-react";
import { type FormEvent, type ReactNode, useId, useState } from "react";
import {
  createModelProvider,
  createRegisteredModel,
  updateModelProvider,
  updateRegisteredModel,
} from "../api";
import { modelOptionChanges, ModelOptionsFields, readModelOptions } from "../components/ModelOptionsFields";
import { CheckLine, Dialog, Field, InlineNotice, SelectShell, Spinner } from "../components/ui";
import type { ModelProvider, ModelSettings, OutputTokenParameter, RegisteredModel } from "../types";
import { errorMessage } from "../utils";

type SaveModelSettings = (operation: () => Promise<ModelSettings>, message: string) => Promise<void>;

function SettingsFormDialog({ title, description, editing, onClose, onSubmit, children }: {
  title: string;
  description?: string;
  editing: boolean;
  onClose: () => void;
  onSubmit: () => Promise<void>;
  children: ReactNode;
}) {
  const formId = useId();
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (pending) return;
    setPending(true);
    setError(null);
    try {
      await onSubmit();
    } catch (failure: unknown) {
      setError(errorMessage(failure));
    } finally {
      setPending(false);
    }
  }

  return (
    <Dialog
      title={title}
      description={description}
      onClose={() => { if (!pending) onClose(); }}
      footer={
        <>
          <button type="button" className="secondary-button" onClick={onClose} disabled={pending}>取消</button>
          <button type="submit" form={formId} className="primary-button" disabled={pending}>
            {pending ? <Spinner size={14} /> : editing ? <Save size={14} /> : <Plus size={14} />}
            {editing ? "保存" : "添加"}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={submit}>
        <fieldset className="settings-fields" disabled={pending}>
          {children}
        </fieldset>
        {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
      </form>
    </Dialog>
  );
}

export function ProviderSettingsDialog({ provider, onClose, onSave }: {
  provider?: ModelProvider;
  onClose: () => void;
  onSave: SaveModelSettings;
}) {
  const [id, setId] = useState(provider?.id ?? "");
  const [name, setName] = useState(provider?.name ?? "");
  const [baseUrl, setBaseUrl] = useState(provider?.base_url ?? "");
  const [apiKey, setApiKey] = useState("");
  const [clearKey, setClearKey] = useState(false);
  const keyHelpId = useId();
  const urlChanged = Boolean(provider && baseUrl.trim() !== provider.base_url);
  const keyHelp = provider?.has_api_key && !apiKey.trim()
    ? urlChanged
      ? "保存新地址时会清除原 API Key。可填写新的 API Key。"
      : clearKey ? "保存后将清除 API Key。" : "留空保留现有 API Key。"
    : null;

  function submit() {
    const providerName = name.trim();
    if (!providerName) throw new Error("请输入提供商名称。");

    const newKey = apiKey.trim();
    const keyChange = newKey ? { api_key: newKey } : clearKey || urlChanged ? { api_key: null } : {};
    if (provider) {
      return onSave(() => updateModelProvider(provider.id, {
        ...(providerName !== provider.name ? { name: providerName } : {}),
        ...(urlChanged ? { base_url: baseUrl.trim() } : {}),
        ...keyChange,
      }), "提供商已保存");
    }
    return onSave(() => createModelProvider({
      id,
      name: providerName,
      base_url: baseUrl.trim(),
      ...keyChange,
    }), "提供商已添加");
  }

  return (
    <SettingsFormDialog
      title={provider ? "编辑提供商" : "添加提供商"}
      description="支持兼容 OpenAI Chat Completions 的接口。"
      editing={Boolean(provider)}
      onClose={onClose}
      onSubmit={submit}
    >
      <div className="field-grid">
        <Field label="提供商 ID" hint={provider ? "只读" : "小写字母开头，最多 40 位"}>
          <input
            value={id}
            readOnly={Boolean(provider)}
            required
            maxLength={40}
            pattern="[a-z](?:[a-z0-9]|-){0,39}"
            title="以小写字母开头，最多 40 个小写字母、数字或连字符"
            placeholder="my-provider"
            autoCapitalize="none"
            spellCheck={false}
            onChange={(event) => setId(event.target.value)}
          />
        </Field>
        <Field label="提供商名称">
          <input value={name} required onChange={(event) => setName(event.target.value)} />
        </Field>
      </div>
      <Field label="API Base URL">
        <input
          type="url"
          value={baseUrl}
          required
          placeholder="https://example.com/v1"
          autoCapitalize="none"
          spellCheck={false}
          onChange={(event) => setBaseUrl(event.target.value)}
        />
      </Field>
      <Field label="API Key" hint={provider?.has_api_key ? "已配置" : "可选"}>
        <input
          type="password"
          value={apiKey}
          autoComplete="new-password"
          aria-label="API Key"
          aria-describedby={keyHelp ? keyHelpId : undefined}
          onChange={(event) => {
            setApiKey(event.target.value);
            setClearKey(false);
          }}
        />
      </Field>
      {keyHelp ? <p id={keyHelpId} className="settings-field-help">{keyHelp}</p> : null}
      {provider?.has_api_key && !urlChanged ? (
        <CheckLine
          label="清除 API Key"
          checked={clearKey}
          onChange={(checked) => {
            setClearKey(checked);
            if (checked) setApiKey("");
          }}
        />
      ) : null}
    </SettingsFormDialog>
  );
}

export function RegisteredModelDialog({ model, providers, onClose, onSave }: {
  model?: RegisteredModel;
  providers: ModelProvider[];
  onClose: () => void;
  onSave: SaveModelSettings;
}) {
  const [providerId, setProviderId] = useState(
    model?.provider_id ?? providers.find((provider) => provider.built_in)?.id ?? providers[0]?.id ?? "",
  );
  const [modelId, setModelId] = useState(model?.model_id ?? "");
  const [name, setName] = useState(model?.name ?? "");
  const [tokenParameter, setTokenParameter] = useState<OutputTokenParameter | "">(model?.output_token_parameter ?? "");
  const [options, setOptions] = useState(() => ({ ...readModelOptions(model ?? {}), reasoning: model?.reasoning || "default" }));
  const provider = providers.find((entry) => entry.id === providerId);

  function submit() {
    const displayName = name.trim();
    const outputTokenParameter = tokenParameter || null;
    if (model) {
      return onSave(() => updateRegisteredModel(model.id, {
        ...modelOptionChanges(model, options),
        ...(displayName !== model.name ? { name: displayName || null } : {}),
        ...(options.reasoning !== model.reasoning ? { reasoning: options.reasoning } : {}),
        ...(outputTokenParameter !== model.output_token_parameter ? { output_token_parameter: outputTokenParameter } : {}),
      }), "模型已保存");
    }

    const wireModelId = modelId.trim();
    if (!wireModelId) throw new Error("请输入模型 ID。");
    return onSave(() => createRegisteredModel({
      provider_id: providerId,
      model_id: wireModelId,
      name: displayName || null,
      output_token_parameter: outputTokenParameter,
      ...options,
    }), "模型已添加");
  }

  return (
    <SettingsFormDialog
      title={model ? "编辑模型" : "添加模型"}
      editing={Boolean(model)}
      onClose={onClose}
      onSubmit={submit}
    >
      <div className="field-grid">
        <Field label="提供商" hint={model ? "只读" : undefined}>
          {model ? (
            <input value={provider?.name || providerId} readOnly />
          ) : (
            <SelectShell>
              <select value={providerId} required onChange={(event) => setProviderId(event.target.value)}>
                {providers.map((entry) => <option key={entry.id} value={entry.id}>{entry.name}</option>)}
              </select>
            </SelectShell>
          )}
        </Field>
        <Field label="模型 ID" hint={model ? "只读" : "提供商接口使用的模型名"}>
          <input
            value={modelId}
            required
            readOnly={Boolean(model)}
            placeholder={provider?.built_in ? "trae-cn/deepseek-v4.1-flash" : undefined}
            autoCapitalize="none"
            spellCheck={false}
            onChange={(event) => setModelId(event.target.value)}
          />
        </Field>
      </div>
      <Field label="显示名称" hint="留空使用模型 ID">
        <input value={name} onChange={(event) => setName(event.target.value)} />
      </Field>
      <ModelOptionsFields
        modelId={modelId}
        value={options}
        settings
        defaultMaxOutputTokens={model?.default_max_output_tokens}
        onChange={(changes) => setOptions((current) => ({ ...current, ...changes }))}
      />
      <Field label="输出上限请求字段" hint="默认按模型选择">
        <SelectShell>
          <select value={tokenParameter} onChange={(event) => {
            const field = event.target.value;
            setTokenParameter(field === "max_tokens" || field === "max_completion_tokens" ? field : "");
          }}>
            <option value="">自动</option>
            <option value="max_tokens">max_tokens</option>
            <option value="max_completion_tokens">max_completion_tokens</option>
          </select>
        </SelectShell>
      </Field>
      <p className="settings-field-help">实际输出 token 上限以提供商为准。</p>
    </SettingsFormDialog>
  );
}
