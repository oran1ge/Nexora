import { ArrowLeft, Cpu, PencilLine, Plus, RefreshCw, Save, Trash2 } from "lucide-react";
import { type FormEvent, useEffect, useId, useRef, useState } from "react";
import {
  addProviderModels,
  deleteModelProvider,
  deleteRegisteredModel,
  getModelSettings,
  previewProviderModels,
  setWorkspaceDefaultModel,
} from "../api";
import { ConfirmActionDialog } from "../components/Dialogs";
import { InlineNotice, SelectShell, Spinner } from "../components/ui";
import type {
  ModelProvider,
  ModelSettings,
  PreviewModel,
  RegisteredModel,
} from "../types";
import { errorMessage } from "../utils";
import { ModelPickerDialog } from "./ModelPickerDialog";
import { ProviderSettingsDialog, RegisteredModelDialog } from "./ModelSettingsDialogs";
import "./settings.css";

type SettingsDialog =
  | { kind: "provider"; provider?: ModelProvider }
  | { kind: "model"; model?: RegisteredModel }
  | { kind: "delete-provider"; provider: ModelProvider }
  | { kind: "delete-model"; model: RegisteredModel }
  | { kind: "pick-models"; provider: ModelProvider };

export function SettingsView({ open, onClose, onSaved }: {
  open: boolean;
  onClose: () => void;
  onSaved: (settings: ModelSettings, message: string) => void;
}) {
  const [settings, setSettings] = useState<ModelSettings | null>(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [loadAttempt, setLoadAttempt] = useState(0);
  const [dialog, setDialog] = useState<SettingsDialog | null>(null);
  const [defaultChoice, setDefaultChoice] = useState<string | null>(null);
  const [defaultSaving, setDefaultSaving] = useState(false);
  const [defaultError, setDefaultError] = useState<string | null>(null);
  const [discoveringProviderId, setDiscoveringProviderId] = useState<string | null>(null);
  const [discoveryError, setDiscoveryError] = useState<{ providerId: string; message: string } | null>(null);
  const [pickerModels, setPickerModels] = useState<PreviewModel[] | null>(null);
  const [pickerLoading, setPickerLoading] = useState(false);
  const [pickerError, setPickerError] = useState<string | null>(null);
  const [pickerAdding, setPickerAdding] = useState(false);
  const loadController = useRef<AbortController | null>(null);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const addProviderRef = useRef<HTMLButtonElement>(null);
  const addModelRef = useRef<HTMLButtonElement>(null);
  const headingId = useId();
  const modelsHeadingId = useId();

  useEffect(() => {
    if (open) headingRef.current?.focus();
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    loadController.current = controller;
    setLoading(true);
    setLoadError(null);
    void getModelSettings(controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) setSettings(result);
      })
      .catch((failure: unknown) => {
        if (!controller.signal.aborted) setLoadError(errorMessage(failure));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [open, loadAttempt]);

  async function save(operation: () => Promise<ModelSettings>, message: string) {
    const result = await operation();
    loadController.current?.abort();
    setSettings(result);
    setLoading(false);
    setLoadError(null);
    setDiscoveryError(null);
    setDialog(null);
    onSaved(result, message);
  }

  if (!open) return null;

  const fallback = settings?.fallback_model_id ?? "";
  const effectiveDefault = settings?.default_model_id || fallback;
  const savedDefault = effectiveDefault === fallback ? "" : effectiveDefault;
  const models = settings?.models ?? [];
  const providers = settings?.providers ?? [];
  const fallbackName = models.find((model) => model.id === fallback)?.name || fallback;
  const providerNames = new Map(providers.map((provider) => [provider.id, provider.name]));
  const providerBusy = defaultSaving || discoveringProviderId !== null;
  const selectedDefault = defaultChoice === "" || models.some((model) => model.id === defaultChoice)
    ? defaultChoice ?? savedDefault
    : savedDefault;

  async function submitDefault(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (providerBusy || selectedDefault === savedDefault) return;
    setDefaultSaving(true);
    setDefaultError(null);
    try {
      await save(() => setWorkspaceDefaultModel(selectedDefault || null), "工作区默认模型已更新");
      setDefaultChoice(null);
    } catch (failure: unknown) {
      setDefaultError(errorMessage(failure));
    } finally {
      setDefaultSaving(false);
    }
  }

  // 打开勾选对话框并拉取可选模型。不写库，由用户勾选后再添加。
  async function returnProviderModels(provider: ModelProvider) {
    if (providerBusy) return;
    setDiscoveringProviderId(provider.id);
    setDiscoveryError(null);
    setPickerModels(null);
    setPickerError(null);
    setPickerLoading(true);
    setDialog({ kind: "pick-models", provider });
    try {
      const result = await previewProviderModels(provider.id);
      setPickerModels(result.models);
    } catch (failure: unknown) {
      setPickerError(errorMessage(failure));
    } finally {
      setPickerLoading(false);
      setDiscoveringProviderId(null);
    }
  }

  // 只添加用户勾选的模型。
  async function addPickedModels(provider: ModelProvider, modelIds: string[]) {
    if (pickerAdding || modelIds.length === 0) return;
    setPickerAdding(true);
    setDiscoveryError(null);
    try {
      const result = await addProviderModels(provider.id, modelIds);
      const message = result.added_count
        ? `已添加 ${result.added_count} 个模型`
        : "所选模型都已存在，未新增";
      await save(async () => result.settings, message);
      setDialog(null);
      setPickerModels(null);
    } catch (failure: unknown) {
      setPickerError(errorMessage(failure));
    } finally {
      setPickerAdding(false);
    }
  }

  function closeDialog() {
    setDialog(null);
  }

  return (
    <main className="settings-view" aria-labelledby={headingId}>
      <div className="settings-content">
        <header className="settings-header">
          <h1 id={headingId} ref={headingRef} tabIndex={-1}>设置</h1>
          <button type="button" className="secondary-button" onClick={onClose}>
            <ArrowLeft size={15} aria-hidden="true" /> 返回
          </button>
        </header>

        <section className="settings-section" aria-labelledby={modelsHeadingId}>
          <h2 id={modelsHeadingId}><Cpu size={19} aria-hidden="true" /> 模型配置</h2>
          {loading ? (
            <div className="settings-loading">
              <Spinner size={16} label="正在读取模型配置" />
              <span aria-hidden="true">正在读取模型配置</span>
            </div>
          ) : loadError ? (
            <InlineNotice
              tone="danger"
              action={<button type="button" onClick={() => setLoadAttempt((attempt) => attempt + 1)}>重试</button>}
            >
              读取模型配置失败。{loadError}
            </InlineNotice>
          ) : settings ? (
            <>
              <div className="settings-block settings-default">
                <h3>工作区默认模型</h3>
                <p>日常助手和选择继承的智能体使用此模型。</p>
                <form onSubmit={submitDefault}>
                  <SelectShell>
                    <select
                      aria-label="工作区默认模型"
                      value={selectedDefault}
                      disabled={providerBusy}
                      onChange={(event) => {
                        setDefaultChoice(event.target.value);
                        setDefaultError(null);
                      }}
                    >
                      <option value="">{fallbackName ? `使用环境默认（${fallbackName}）` : "未设置默认模型"}</option>
                      {savedDefault && !models.some((model) => model.id === savedDefault) ? (
                        <option value={savedDefault}>{savedDefault}</option>
                      ) : null}
                      {models.filter((model) => model.id !== fallback).map((model) => (
                        <option key={model.id} value={model.id}>
                          {model.name && model.name !== model.id ? `${model.name}（${model.id}）` : model.id}
                        </option>
                      ))}
                    </select>
                  </SelectShell>
                  <button type="submit" className="primary-button" disabled={providerBusy || selectedDefault === savedDefault}>
                    {defaultSaving ? <Spinner size={14} /> : <Save size={14} aria-hidden="true" />} 保存默认模型
                  </button>
                </form>
                {defaultError ? <InlineNotice tone="danger">{defaultError}</InlineNotice> : null}
              </div>

              <section className="settings-block">
                <div className="settings-block-heading">
                  <h3>提供商</h3>
                  <button type="button" className="secondary-button" ref={addProviderRef}
                    disabled={providerBusy} onClick={() => setDialog({ kind: "provider" })}>
                    <Plus size={15} aria-hidden="true" /> 添加提供商
                  </button>
                </div>
                {providers.length ? (
                  <ul className="settings-list" aria-label="提供商">
                    {providers.map((provider) => (
                      <li key={provider.id} className="settings-row">
                        <div className="settings-row-copy">
                          <div className="settings-row-title">
                            <strong>{provider.name}</strong>
                            {provider.built_in ? <span className="settings-tag">内置，只读</span> : null}
                          </div>
                          <div className="settings-row-details">
                            <code>{provider.id}</code>
                            {provider.base_url ? <span>{provider.base_url}</span> : null}
                            <span>{provider.has_api_key ? "已配置 API Key" : "未配置 API Key"}</span>
                          </div>
                        </div>
                        <SettingsRowActions
                          label={`提供商 ${provider.name}`}
                          disabled={providerBusy}
                          onEdit={provider.built_in ? undefined : () => setDialog({ kind: "provider", provider })}
                          onDelete={provider.built_in ? undefined : () => setDialog({ kind: "delete-provider", provider })}
                          onDiscover={() => { void returnProviderModels(provider); }}
                          discovering={discoveringProviderId === provider.id}
                        />
                      </li>
                    ))}
                  </ul>
                ) : <p className="settings-empty">还没有提供商。</p>}
                {discoveryError ? (
                  <div className="settings-provider-error">
                    <InlineNotice tone="danger">
                      {providers.find((provider) => provider.id === discoveryError.providerId)?.name ?? "服务商"}
                      {" "}{discoveryError.message}
                    </InlineNotice>
                  </div>
                ) : null}
              </section>

              <section className="settings-block">
                <div className="settings-block-heading">
                  <div>
                    <h3>模型</h3>
                    <p>实际输出 token 上限以提供商为准。</p>
                  </div>
                  <button type="button" className="secondary-button" ref={addModelRef}
                    disabled={providerBusy || !providers.length} onClick={() => setDialog({ kind: "model" })}>
                    <Plus size={15} aria-hidden="true" /> 添加模型
                  </button>
                </div>
                {models.length ? (
                  <ul className="settings-list" aria-label="模型">
                    {models.map((model) => {
                      const isFallback = model.id === fallback;
                      const isDefault = model.id === effectiveDefault;
                      const name = model.name || model.id;
                      const outputTokens = model.max_output_tokens ?? model.default_max_output_tokens;
                      return (
                        <li key={model.id} className="settings-row">
                          <div className="settings-row-copy">
                            <div className="settings-row-title">
                              <strong>{name}</strong>
                              {isDefault ? <span className="settings-tag settings-tag--accent">当前默认</span> : null}
                              {isFallback ? <span className="settings-tag">环境默认</span> : null}
                            </div>
                            <div className="settings-row-details">
                              {name !== model.id ? <code>{model.id}</code> : null}
                              <span>{providerNames.get(model.provider_id) ?? model.provider_id}</span>
                              <span>
                                {model.max_output_tokens === null ? "继承输出上限" : "输出上限"} {outputTokens.toLocaleString("zh-CN")} token
                              </span>
                            </div>
                          </div>
                          <SettingsRowActions
                            label={`模型 ${name}`}
                            disabled={providerBusy}
                            onEdit={() => setDialog({ kind: "model", model })}
                            onDelete={model.built_in || isFallback ? undefined : () => setDialog({ kind: "delete-model", model })}
                            deletionBlocked={isDefault}
                          />
                        </li>
                      );
                    })}
                  </ul>
                ) : <p className="settings-empty">{providers.length ? "还没有模型。" : "添加提供商后即可添加模型。"}</p>}
              </section>
            </>
          ) : null}
        </section>
      </div>

      {dialog?.kind === "provider" ? (
        <ProviderSettingsDialog provider={dialog.provider} onClose={closeDialog} onSave={save} />
      ) : null}
      {dialog?.kind === "model" ? (
        <RegisteredModelDialog model={dialog.model} providers={providers} onClose={closeDialog} onSave={save} />
      ) : null}
      {dialog?.kind === "delete-provider" ? (
        <ConfirmActionDialog
          title="删除提供商"
          description={`删除「${dialog.provider.name}」？`}
          note="仍有模型使用此提供商时，请先移除这些模型。"
          confirmLabel="确认删除"
          danger
          onClose={closeDialog}
          onConfirm={async () => {
            await save(() => deleteModelProvider(dialog.provider.id), "提供商已删除");
            addProviderRef.current?.focus();
          }}
        />
      ) : null}
      {dialog?.kind === "pick-models" ? (
        <ModelPickerDialog
          provider={dialog.provider}
          models={pickerModels}
          loading={pickerLoading}
          error={pickerError}
          adding={pickerAdding}
          onClose={() => {
            if (pickerAdding) return;
            setDialog(null);
            setPickerModels(null);
            setPickerError(null);
          }}
          onConfirm={(modelIds) => {
            void addPickedModels(dialog.provider, modelIds);
          }}
        />
      ) : null}
      {dialog?.kind === "delete-model" ? (
        <ConfirmActionDialog
          title="删除模型"
          description={`删除「${dialog.model.name || dialog.model.id}」？`}
          note="如果智能体正在使用此模型，请先修改它们的模型配置。"
          confirmLabel="确认删除"
          danger
          onClose={closeDialog}
          onConfirm={async () => {
            await save(() => deleteRegisteredModel(dialog.model.id), "模型已删除");
            addModelRef.current?.focus();
          }}
        />
      ) : null}
    </main>
  );
}

function SettingsRowActions({ label, disabled, onEdit, onDelete, deletionBlocked = false, onDiscover, discovering = false }: {
  label: string;
  disabled: boolean;
  onEdit?: () => void;
  onDelete?: () => void;
  deletionBlocked?: boolean;
  onDiscover?: () => void;
  discovering?: boolean;
}) {
  return (
    <div className="settings-row-actions">
      {onDiscover ? (
        <button
          type="button"
          className="text-button settings-discover-button"
          aria-label={`返回${label}的模型列表`}
          disabled={disabled}
          onClick={onDiscover}
        >
          {discovering ? <Spinner size={14} label="正在返回模型列表" /> : <RefreshCw size={14} aria-hidden="true" />}
          返回模型列表
        </button>
      ) : null}
      {onEdit ? (
        <button type="button" className="text-button" aria-label={`编辑${label}`} disabled={disabled} onClick={onEdit}>
          <PencilLine size={14} aria-hidden="true" /> 编辑
        </button>
      ) : null}
      {onDelete ? (
        <button
          type="button"
          className="text-button settings-delete-button"
          aria-label={`删除${label}`}
          disabled={disabled || deletionBlocked}
          title={deletionBlocked ? "请先切换工作区默认模型" : undefined}
          onClick={onDelete}
        >
          <Trash2 size={14} aria-hidden="true" /> 删除
        </button>
      ) : null}
    </div>
  );
}
