import { Check, Search, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Spinner } from "../components/ui";
import type { ModelProvider, PreviewModel } from "../types";
import { cx } from "../utils";

/**
 * 模型勾选添加对话框。
 * 「返回模型列表」不再一次性全部添加，而是先展示服务商返回的模型，
 * 由用户勾选要添加哪些；已存在的模型置灰不可勾选。
 */
export function ModelPickerDialog({
  provider,
  models,
  loading,
  error,
  adding,
  onClose,
  onConfirm,
}: {
  provider: ModelProvider;
  models: PreviewModel[] | null;
  loading: boolean;
  error: string | null;
  adding: boolean;
  onClose: () => void;
  onConfirm: (modelIds: string[]) => void;
}) {
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [query, setQuery] = useState("");
  const searchRef = useRef<HTMLInputElement | null>(null);

  // 可勾选项：已存在的不参与选择。
  const selectable = useMemo(
    () => (models ?? []).filter((model) => !model.already_added),
    [models],
  );
  const filtered = useMemo(() => {
    const keyword = query.trim().toLocaleLowerCase();
    if (!keyword) {
      return models ?? [];
    }
    return (models ?? []).filter((model) =>
      `${model.model_id} ${model.name}`.toLocaleLowerCase().includes(keyword),
    );
  }, [models, query]);

  useEffect(() => {
    searchRef.current?.focus();
  }, []);

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape" && !adding) {
        event.preventDefault();
        event.stopPropagation();
        onClose();
      }
    }
    window.addEventListener("keydown", handleKeyDown, true);
    return () => window.removeEventListener("keydown", handleKeyDown, true);
  }, [adding, onClose]);

  const visibleSelectable = filtered.filter((model) => !model.already_added);
  const allVisibleSelected =
    visibleSelectable.length > 0 &&
    visibleSelectable.every((model) => selected.has(model.model_id));

  function toggle(modelId: string) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(modelId)) {
        next.delete(modelId);
      } else {
        next.add(modelId);
      }
      return next;
    });
  }

  function selectAllVisible() {
    setSelected((current) => {
      const next = new Set(current);
      for (const model of visibleSelectable) {
        next.add(model.model_id);
      }
      return next;
    });
  }

  function clearSelection() {
    setSelected(new Set());
  }

  return (
    <div className="dialog-backdrop" role="presentation">
      <div
        className="dialog-panel dialog-panel--medium model-picker-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="model-picker-title"
      >
        <header className="model-picker-dialog__header">
          <div>
            <h2 id="model-picker-title">添加模型</h2>
            <p className="model-picker-dialog__subtitle">
              来自「{provider.name}」。勾选要添加的模型，已添加的模型不会重复添加。
            </p>
          </div>
          <button
            type="button"
            className="icon-button"
            aria-label="关闭"
            disabled={adding}
            onClick={onClose}
          >
            <X size={16} aria-hidden="true" />
          </button>
        </header>

        {loading ? (
          <div className="model-picker-dialog__state">
            <Spinner size={16} label="正在读取模型列表" />
          </div>
        ) : error ? (
          <div className="model-picker-dialog__state model-picker-dialog__state--error" role="alert">
            {error}
          </div>
        ) : (models ?? []).length === 0 ? (
          <div className="model-picker-dialog__state">
            该服务商没有返回任何模型。
          </div>
        ) : (
          <>
            <div className="model-picker-dialog__toolbar">
              <label className="model-picker-dialog__search">
                <Search size={14} aria-hidden="true" />
                <input
                  ref={searchRef}
                  type="search"
                  value={query}
                  placeholder="筛选模型"
                  aria-label="筛选模型"
                  onChange={(event) => setQuery(event.currentTarget.value)}
                />
              </label>
              <div className="model-picker-dialog__bulk">
                <button
                  type="button"
                  className="secondary-button"
                  disabled={visibleSelectable.length === 0 || allVisibleSelected}
                  onClick={selectAllVisible}
                >
                  全选
                </button>
                <button
                  type="button"
                  className="secondary-button"
                  disabled={selected.size === 0}
                  onClick={clearSelection}
                >
                  全不选
                </button>
              </div>
            </div>

            <ul className="model-picker-dialog__list" role="listbox" aria-multiselectable="true">
              {filtered.length === 0 ? (
                <li className="model-picker-dialog__empty">没有匹配的模型</li>
              ) : (
                filtered.map((model) => {
                  const checked = selected.has(model.model_id);
                  return (
                    <li key={model.model_id}>
                      <button
                        type="button"
                        role="option"
                        aria-selected={checked}
                        aria-disabled={model.already_added}
                        disabled={model.already_added}
                        className={cx(
                          "model-picker-dialog__option",
                          checked && "is-selected",
                          model.already_added && "is-added",
                        )}
                        onClick={() => toggle(model.model_id)}
                      >
                        <span
                          className={cx(
                            "model-picker-dialog__checkbox",
                            checked && "is-checked",
                          )}
                          aria-hidden="true"
                        >
                          {checked ? <Check size={12} /> : null}
                        </span>
                        <span className="model-picker-dialog__label">
                          {model.name || model.wire_id}
                        </span>
                        {model.already_added ? (
                          <span className="model-picker-dialog__tag">已添加</span>
                        ) : null}
                      </button>
                    </li>
                  );
                })
              )}
            </ul>
          </>
        )}

        <footer className="model-picker-dialog__footer">
          <span className="model-picker-dialog__count">
            {models
              ? `可选 ${selectable.length} 个 · 已选 ${selected.size} 个`
              : ""}
          </span>
          <div className="model-picker-dialog__actions">
            <button
              type="button"
              className="secondary-button"
              disabled={adding}
              onClick={onClose}
            >
              取消
            </button>
            <button
              type="button"
              className="primary-button"
              disabled={adding || selected.size === 0}
              onClick={() => onConfirm([...selected])}
            >
              {adding ? "正在添加" : `添加 ${selected.size} 个模型`}
            </button>
          </div>
        </footer>
      </div>
    </div>
  );
}
