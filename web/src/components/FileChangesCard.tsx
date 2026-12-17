import {
  ArrowUpRight,
  Binary,
  ChevronRight,
  FileDiff,
  FileMinus2,
  FilePenLine,
  FilePlus2,
} from "lucide-react";
import { useState } from "react";
import type {
  ChangedFile,
  TurnFileChanges,
} from "../types";
import { cx } from "../utils";

const STATUS_LABELS: Record<ChangedFile["status"], string> = {
  added: "新增",
  modified: "修改",
  deleted: "删除",
};

export interface FileTotals {
  count: number;
  additions: number;
  deletions: number;
}

export function fileTotals(files: ChangedFile[]): FileTotals {
  return files.reduce<FileTotals>(
    (totals, file) => ({
      count: totals.count + 1,
      additions: totals.additions + file.additions,
      deletions: totals.deletions + file.deletions,
    }),
    { count: 0, additions: 0, deletions: 0 },
  );
}

function fileDelta(file: ChangedFile): string {
  if (file.binary) {
    return "二进制";
  }
  const parts: string[] = [];
  if (file.additions > 0) {
    parts.push(`+${file.additions}`);
  }
  if (file.deletions > 0) {
    parts.push(`−${file.deletions}`);
  }
  return parts.length > 0 ? parts.join(" ") : "0";
}

function StatusIcon({ status }: { status: ChangedFile["status"] }) {
  if (status === "added") {
    return <FilePlus2 size={14} aria-hidden="true" />;
  }
  if (status === "deleted") {
    return <FileMinus2 size={14} aria-hidden="true" />;
  }
  return <FilePenLine size={14} aria-hidden="true" />;
}

export function ChangeFileList({
  files,
  truncated = false,
  selectedPath,
  onActivate,
}: {
  files: ChangedFile[];
  truncated?: boolean;
  selectedPath?: string | null;
  onActivate: (path: string) => void;
}) {
  if (files.length === 0) {
    return <p className="fc-list__empty">没有文件变更</p>;
  }

  return (
    <div className="fc-list-wrap">
      <ul className="fc-list">
        {files.map((file) => (
          <li key={file.path}>
            <button
              type="button"
              data-file-path={file.path}
              className={cx(
                "fc-file-row",
                `fc-file-row--${file.status}`,
                selectedPath === file.path && "is-active",
              )}
              aria-current={selectedPath === file.path ? "true" : undefined}
              onClick={() => onActivate(file.path)}
            >
              <span className="fc-file-row__icon">
                <StatusIcon status={file.status} />
              </span>
              <span className="fc-file-row__path" title={file.path}>
                {file.path}
              </span>
              {file.binary ? (
                <span className="fc-file-row__binary">
                  <Binary size={11} aria-hidden="true" />
                  二进制
                </span>
              ) : null}
              <span className="fc-file-row__delta">
                {fileDelta(file)}
              </span>
              <span className="fc-file-row__status">
                {STATUS_LABELS[file.status]}
              </span>
            </button>
          </li>
        ))}
      </ul>
      {truncated ? (
        <p className="fc-list__truncated">文件列表过长，仅显示部分条目。</p>
      ) : null}
    </div>
  );
}

export function FileChangesCard({
  summary,
  onOpen,
}: {
  summary: TurnFileChanges;
  onOpen: (path?: string) => void;
}) {
  const [expanded, setExpanded] = useState(false);
  const totals = fileTotals(summary.files);

  return (
    <section className="fc-card" aria-label="本轮变更">
      <div className="fc-card__row">
        <button
          type="button"
          className="fc-card__summary"
          aria-expanded={expanded}
          onClick={() => setExpanded((value) => !value)}
        >
          <FileDiff className="fc-card__lead" aria-hidden="true" />
          <span className="fc-card__label">本轮变更</span>
          <span className="fc-card__stats">
            {totals.count} 个文件
            {totals.additions > 0 ? ` · +${totals.additions}` : ""}
            {totals.deletions > 0 ? ` · −${totals.deletions}` : ""}
          </span>
          <ChevronRight
            className={cx("fc-card__chevron", expanded && "is-open")}
            aria-hidden="true"
          />
        </button>
        <button
          type="button"
          className="fc-card__open"
          onClick={() => onOpen()}
        >
          查看差异
          <ArrowUpRight size={13} aria-hidden="true" />
        </button>
      </div>
      {expanded ? (
        <ChangeFileList
          files={summary.files}
          truncated={summary.truncated}
          onActivate={(path) => onOpen(path)}
        />
      ) : null}
    </section>
  );
}
