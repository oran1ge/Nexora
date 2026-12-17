import { X, type LucideIcon } from "lucide-react";

export function FileWorkspaceTab({
  icon: Icon,
  title,
  closeLabel,
  onClose,
}: {
  icon: LucideIcon;
  title: string;
  closeLabel: string;
  onClose: () => void;
}) {
  return (
    <div className="cr-view__tabbar">
      <span className="cr-view__tab">
        <Icon size={14} aria-hidden="true" />
        {title}
        <button type="button" aria-label={closeLabel} title={closeLabel} onClick={onClose}>
          <X size={13} aria-hidden="true" />
        </button>
      </span>
    </div>
  );
}
