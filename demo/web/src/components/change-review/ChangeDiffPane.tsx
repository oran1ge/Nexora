import {
  ArrowLeft,
  Binary,
  Check,
  Copy,
  FileDiff as FileDiffIcon,
  FileText,
} from "lucide-react";
import { useEffect, useState } from "react";
import type { ChangedFile, FileDiff } from "../../types";
import { cx } from "../../utils";
import { FileSourceLoader } from "../ProjectFilesPanel";
import type { HighlightLine, HighlightSpan } from "./highlight";
import { preloadHighlighter } from "./highlight";
import type { PatchRow } from "./patch";
import { usePatchHighlight } from "./usePatchHighlight";

const STATUS_GLYPH: Record<ChangedFile["status"], string> = {
  added: "A",
  modified: "M",
  deleted: "D",
};

function HighlightedCode({ spans }: { spans: HighlightLine }) {
  return (
    <span className="cr-diff__code">
      {spans.map((span: HighlightSpan, index: number) => (
        <span
          key={index}
          style={{
            color: span.color,
            fontStyle: span.italic ? "italic" : undefined,
            fontWeight: span.bold ? 600 : undefined,
            textDecoration: span.underline ? "underline" : undefined,
          }}
        >
          {span.text}
        </span>
      ))}
    </span>
  );
}

function PatchRows({
  rows,
  lines,
  wordWrap,
}: {
  rows: PatchRow[];
  lines: Map<PatchRow, HighlightLine>;
  wordWrap: boolean;
}) {
  return (
    <div
      className={cx("cr-patch__rows", wordWrap && "is-wrapped")}
      aria-label="差异内容"
      tabIndex={0}
    >
      {rows.map((row, index) => {
        if (row.type === "hunk") {
          return (
            <div key={`${index}-hunk`} className="cr-patch__hunk">
              {row.text}
            </div>
          );
        }
        if (row.type === "note") {
          return (
            <div key={`${index}-note`} className="cr-patch__note">
              {row.text}
            </div>
          );
        }
        if (row.type === "raw") {
          const isAdd =
            row.text.startsWith("+") && !row.text.startsWith("+++");
          const isDel =
            row.text.startsWith("-") && !row.text.startsWith("---");
          return (
            <div
              key={`${index}-raw`}
              className={cx(
                "cr-patch__raw",
                isAdd && "is-add",
                isDel && "is-del",
              )}
            >
              {row.text}
            </div>
          );
        }
        const spans = lines.get(row) ?? [{ text: row.text.slice(1) }];
        return (
          <div
            key={`${index}-${row.oldLine ?? "x"}-${row.newLine ?? "x"}`}
            className={cx(
              "cr-patch__line",
              row.sign === "+" && "is-add",
              row.sign === "-" && "is-del",
            )}
          >
            <span className="cr-patch__gutter">
              {row.oldLine ?? row.newLine ?? ""}
            </span>
            <span className="cr-patch__sign">
              {row.sign === " " ? "\u00A0" : row.sign}
            </span>
            <HighlightedCode spans={spans} />
          </div>
        );
      })}
    </div>
  );
}

function CopyPathButton({ path }: { path: string }) {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) {
      return;
    }
    const timer = window.setTimeout(() => setCopied(false), 1600);
    return () => window.clearTimeout(timer);
  }, [copied]);

  return (
    <button
      type="button"
      className="cr-icon-button"
      aria-label={copied ? "已复制路径" : "复制路径"}
      title={copied ? "已复制路径" : "复制路径"}
      onClick={() => {
        void navigator.clipboard?.writeText(path).then(
          () => setCopied(true),
          () => setCopied(false),
        );
      }}
    >
      {copied ? <Check size={14} aria-hidden="true" /> : <Copy size={14} aria-hidden="true" />}
    </button>
  );
}

export interface ChangeDiffPaneProps {
  projectId: string;
  file: ChangedFile | null;
  diff: FileDiff | null;
  scopeLabel: string;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  previewing: boolean;
  onPreviewChange: (value: boolean) => void;
  wordWrap?: boolean;
}

export function ChangeDiffPane({
  projectId,
  file,
  diff,
  scopeLabel,
  loading,
  error,
  onRetry,
  previewing,
  onPreviewChange,
  wordWrap = false,
}: ChangeDiffPaneProps) {
  const patch = diff && file && diff.path === file.path ? diff.patch : "";
  const { rows, lines } = usePatchHighlight(patch, file?.path ?? "");

  useEffect(() => {
    preloadHighlighter();
  }, []);

  if (!file) {
    return (
      <div className="cr-diff cr-diff--empty">
        <FileDiffIcon size={20} aria-hidden="true" />
        <span>从右侧选择一个文件查看差异。</span>
      </div>
    );
  }

  if (previewing) {
    return (
      <div className="cr-diff">
        <div className="cr-diff__toolbar">
          <button
            type="button"
            className="cr-text-button"
            onClick={() => onPreviewChange(false)}
            autoFocus
          >
            <ArrowLeft size={13} aria-hidden="true" />
            返回差异
          </button>
          <span className="cr-diff__path" title={file.path}>
            <FileText size={14} aria-hidden="true" />
            {file.path}
          </span>
          <span className="cr-scope-label">工作区文件</span>
        </div>
        <FileSourceLoader key={file.path} projectId={projectId} path={file.path} />
      </div>
    );
  }

  return (
    <div className="cr-diff">
      <div className="cr-diff__toolbar">
        <span className="cr-diff__path" title={file.path}>
          <span
            className={cx(
              "cr-status-glyph",
              `cr-status-glyph--${file.status}`,
            )}
            aria-hidden="true"
          >
            {STATUS_GLYPH[file.status]}↓
          </span>
          {file.path}
        </span>
        <span className="cr-diff__meta">
          <span className="cr-scope-label">{scopeLabel}</span>
          {file.binary ? (
            <span className="cr-diff__binary">
              <Binary size={12} aria-hidden="true" />
              二进制
            </span>
          ) : (
            <>
              <span className="cr-diff__add">+{file.additions}</span>
              <span className="cr-diff__del">−{file.deletions}</span>
            </>
          )}
          <button
            type="button"
            className="cr-icon-button"
            aria-label="查看文件"
            title="查看文件"
            onClick={() => onPreviewChange(true)}
          >
            <FileText size={14} aria-hidden="true" />
          </button>
          <CopyPathButton path={file.path} />
        </span>
      </div>

      {loading ? (
        <div className="cr-diff__state" role="status">
          正在读取差异
        </div>
      ) : error ? (
        <div className="cr-diff__state cr-diff__state--error" role="alert">
          <span>{error}</span>
          <button type="button" className="cr-text-button" onClick={onRetry}>
            重试
          </button>
        </div>
      ) : !patch ? (
        <div className="cr-diff__state">
          {file.binary
            ? "二进制文件没有逐行文本差异。"
            : "此文件没有可显示的文本差异。"}
        </div>
      ) : (
        <>
          <PatchRows rows={rows} lines={lines} wordWrap={wordWrap} />
          {diff?.truncated ? (
            <p className="cr-patch__truncated">差异内容过长，已截断显示。</p>
          ) : null}
        </>
      )}
    </div>
  );
}
