import {
  Check,
  ChevronDown,
  CircleAlert,
  LoaderCircle,
  X,
} from "lucide-react";
import {
  type ButtonHTMLAttributes,
  type HTMLAttributes,
  type KeyboardEvent,
  type ReactNode,
  useEffect,
  useId,
  useRef,
} from "react";
import { createPortal } from "react-dom";
import { cx } from "../utils";

export function BrandMark({ size = 28 }: { size?: number }) {
  return (
    <svg
      aria-hidden="true"
      className="brand-mark"
      viewBox="0 0 32 32"
      width={size}
      height={size}
    >
      <rect width="32" height="32" rx="10" fill="currentColor" />
      <path
        d="M9 22.5V10.7c0-1.1 1.3-1.7 2.1-.9l9.8 9.5c.8.8.2 2.1-.9 2.1H10.2A1.2 1.2 0 0 1 9 20.2"
        fill="none"
        stroke="white"
        strokeLinecap="round"
        strokeLinejoin="round"
        strokeWidth="2.25"
      />
      <path
        d="m13.1 14.8 5.3-5.2"
        fill="none"
        stroke="white"
        strokeLinecap="round"
        strokeWidth="2.25"
      />
    </svg>
  );
}

interface IconButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  label: string;
}

export function IconButton({
  label,
  className,
  children,
  ...props
}: IconButtonProps) {
  return (
    <button
      type="button"
      className={cx("icon-button", className)}
      aria-label={label}
      title={label}
      {...props}
    >
      {children}
    </button>
  );
}

export function Spinner({
  size = 16,
  label = "加载中",
}: {
  size?: number;
  label?: string;
}) {
  return (
    <span className="spinner-wrap" role="status" aria-label={label}>
      <LoaderCircle size={size} className="spinner" aria-hidden="true" />
    </span>
  );
}

export function StatusDot({
  tone = "idle",
  className,
}: {
  tone?: "active" | "waiting" | "idle" | "danger";
  className?: string;
}) {
  return <span className={cx("status-dot", `status-dot--${tone}`, className)} />;
}

export function InlineNotice({
  tone = "neutral",
  children,
  action,
}: {
  tone?: "neutral" | "danger" | "success";
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div className={cx("inline-notice", `inline-notice--${tone}`)} role="status">
      <CircleAlert size={16} aria-hidden="true" />
      <span>{children}</span>
      {action}
    </div>
  );
}

export interface TabItem<T extends string> {
  value: T;
  label: string;
  count?: number;
}

export function Tabs<T extends string>({
  items,
  value,
  onChange,
  className,
  ariaLabel,
  idPrefix,
}: {
  items: TabItem<T>[];
  value: T;
  onChange: (value: T) => void;
  className?: string;
  ariaLabel?: string;
  idPrefix?: string;
}) {
  const itemRefs = useRef(new Map<T, HTMLButtonElement>());

  const handleKeyDown = (
    event: KeyboardEvent<HTMLButtonElement>,
    index: number,
  ) => {
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") {
      return;
    }
    event.preventDefault();
    const offset = event.key === "ArrowRight" ? 1 : -1;
    const nextIndex = (index + offset + items.length) % items.length;
    const next = items[nextIndex];
    onChange(next.value);
    itemRefs.current.get(next.value)?.focus();
  };

  return (
    <div className={cx("tabs", className)} role="tablist" aria-label={ariaLabel}>
      {items.map((item, index) => (
        <button
          key={item.value}
          ref={(element) => {
            if (element) {
              itemRefs.current.set(item.value, element);
            } else {
              itemRefs.current.delete(item.value);
            }
          }}
          type="button"
          className={cx("tab", value === item.value && "tab--active")}
          role="tab"
          id={idPrefix ? idPrefix + "-tab-" + item.value : undefined}
          aria-controls={idPrefix ? idPrefix + "-panel-" + item.value : undefined}
          aria-selected={value === item.value}
          tabIndex={value === item.value ? 0 : -1}
          onClick={() => onChange(item.value)}
          onKeyDown={(event) => handleKeyDown(event, index)}
        >
          {item.label}
          {item.count !== undefined && item.count > 0 ? (
            <span className="tab-count">{item.count}</span>
          ) : null}
        </button>
      ))}
    </div>
  );
}

export function Dialog({
  title,
  description,
  icon,
  children,
  footer,
  onClose,
  size = "medium",
}: {
  title: string;
  description?: string;
  icon?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  onClose: () => void;
  size?: "small" | "medium" | "large" | "full";
}) {
  const titleId = useId();
  const descriptionId = useId();
  const panelRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    const previouslyFocused = document.activeElement as HTMLElement | null;
    const panel = panelRef.current;
    const focusable = panel?.querySelector<HTMLElement>(
      "button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex='-1'])",
    );
    focusable?.focus();

    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = "hidden";

    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === "Escape") {
        event.preventDefault();
        onCloseRef.current();
      }
      if (event.key !== "Tab" || !panel) {
        return;
      }
      const controls = Array.from(
        panel.querySelectorAll<HTMLElement>(
          "button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [href], [tabindex]:not([tabindex='-1'])",
        ),
      ).filter((element) => !element.hidden);
      if (controls.length === 0) {
        event.preventDefault();
        return;
      }
      const first = controls[0];
      const last = controls[controls.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.body.style.overflow = previousOverflow;
      previouslyFocused?.focus();
    };
  }, []);

  return createPortal(
    <div
      className={cx("dialog-backdrop", size === "full" && "dialog-backdrop--full")}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        ref={panelRef}
        className={cx("dialog-panel", `dialog-panel--${size}`)}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        aria-describedby={description ? descriptionId : undefined}
      >
        <div className="dialog-heading">
          <div className="dialog-heading__content">
            {icon ? <span className="dialog-heading__icon">{icon}</span> : null}
            <div className="dialog-heading__copy">
              <h2 id={titleId}>{title}</h2>
              {description ? <p id={descriptionId}>{description}</p> : null}
            </div>
          </div>
          <IconButton label="关闭" onClick={onClose}>
            <X size={18} />
          </IconButton>
        </div>
        <div className="dialog-body">{children}</div>
        {footer ? <div className="dialog-footer">{footer}</div> : null}
      </div>
    </div>,
    document.body,
  );
}

export function CheckLine({
  checked,
  label,
  description,
  onChange,
  disabled = false,
}: {
  checked: boolean;
  label: string;
  description?: string;
  onChange: (checked: boolean) => void;
  disabled?: boolean;
}) {
  return (
    <label className={cx("check-line", disabled && "check-line--disabled")}>
      <input
        type="checkbox"
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
      />
      <span className="check-visual" aria-hidden="true">
        {checked ? <Check size={12} strokeWidth={3} /> : null}
      </span>
      <span>
        <strong>{label}</strong>
        {description ? <small>{description}</small> : null}
      </span>
    </label>
  );
}

export function EmptyState({
  icon,
  title,
  description,
  action,
  compact = false,
}: {
  icon: ReactNode;
  title: string;
  description?: string;
  action?: ReactNode;
  compact?: boolean;
}) {
  return (
    <div className={cx("empty-state", compact && "empty-state--compact")}>
      <div className="empty-state__icon">{icon}</div>
      <h3>{title}</h3>
      {description ? <p>{description}</p> : null}
      {action ? <div className="empty-state__action">{action}</div> : null}
    </div>
  );
}

export function Field({
  label,
  hint,
  children,
  ...props
}: HTMLAttributes<HTMLLabelElement> & {
  label: string;
  hint?: string;
  children: ReactNode;
}) {
  return (
    <label className="field" {...props}>
      <span className="field-label">
        {label}
        {hint ? <small>{hint}</small> : null}
      </span>
      {children}
    </label>
  );
}

export function cleanFileRoots(roots: string[] | null | undefined): string[] | null {
  return roots == null ? null : roots.map((path) => path.trim()).filter(Boolean);
}

export function FileRootsField({
  access, roots, disabled, onChange,
}: {
  access: "读取" | "写入";
  roots?: string[] | null;
  disabled?: boolean;
  onChange: (roots: string[] | null) => void;
}) {
  const limited = roots != null;
  return (
    <>
      <CheckLine
        checked={limited}
        label={`限制项目文件工具的${access}目录`}
        description={limited ? "空列表会拒绝对应的文件操作。" : "按项目工作目录和已启用的工具判断。"}
        onChange={(enabled) => onChange(enabled ? [] : null)}
        disabled={disabled}
      />
      {limited ? (
        <Field label={`允许${access}的目录`} hint="每行一个项目相对目录">
          <textarea
            rows={2}
            disabled={disabled}
            placeholder={access === "读取" ? "canon/\nscenes/" : "drafts/"}
            value={roots.join("\n")}
            onChange={(event) => onChange(event.target.value.split("\n"))}
          />
        </Field>
      ) : null}
    </>
  );
}

export function SelectShell({ children }: { children: ReactNode }) {
  return (
    <span className="select-shell">
      {children}
      <ChevronDown size={15} aria-hidden="true" />
    </span>
  );
}
