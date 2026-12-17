import { ArrowLeft, ChevronRight, FileText } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { getProjectDocuments, registerProjectDocument, updateProjectDocument } from "../api";
import type { DocumentStatus, DocumentTrust, DocumentVersion } from "../types";
import { errorMessage, formatDateTime } from "../utils";
import { ArtifactPreview } from "./ArtifactPreview";
import { Field, InlineNotice, Spinner } from "./ui";
import "./project-file-versions.css";

const PAGE_SIZE = 25;
const STATUS_LABELS: Record<DocumentStatus, string> = {
  draft: "草稿",
  in_review: "审阅中",
  accepted: "已采纳",
  archived: "已归档",
};
const TRUST_LABELS: Record<DocumentTrust, string> = {
  unverified: "未验证",
  verified: "已验证",
};
type ReviewField = "status" | "trust";

export function ProjectFileVersions({
  projectId,
  path,
  canRegister,
  onRegistered,
}: {
  projectId: string;
  path: string;
  canRegister: boolean;
  onRegistered: () => void;
}) {
  const [expanded, setExpanded] = useState(false);

  return (
    <details className="project-file-versions" onToggle={(event) => setExpanded(event.currentTarget.open)}>
      <summary>版本与审核</summary>
      {expanded ? (
        <FileVersionControls projectId={projectId} path={path} canRegister={canRegister} onRegistered={onRegistered} />
      ) : null}
    </details>
  );
}

function FileVersionControls({
  projectId,
  path,
  canRegister,
  onRegistered,
}: {
  projectId: string;
  path: string;
  canRegister: boolean;
  onRegistered: () => void;
}) {
  const [selected, setSelected] = useState<DocumentVersion | null>(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function register() {
    setPending(true);
    setError(null);
    try {
      setSelected(await registerProjectDocument(projectId, path));
      onRegistered();
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setPending(false);
    }
  }

  return (
    <div className="project-documents">
      {selected ? (
        <DocumentDetails
          key={selected.artifact_id}
          projectId={projectId}
          document={selected}
          onChange={setSelected}
          onBack={() => setSelected(null)}
        />
      ) : (
        <>
          {canRegister ? (
            <div className="project-documents__actions">
              <button type="button" className="secondary-button" disabled={pending} onClick={() => void register()}>
                {pending ? "正在登记…" : "登记当前版本"}
              </button>
            </div>
          ) : null}
          {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
          <DocumentList projectId={projectId} path={path} onSelect={setSelected} />
        </>
      )}
    </div>
  );
}

function DocumentList({
  projectId,
  path,
  onSelect,
}: {
  projectId: string;
  path: string;
  onSelect: (document: DocumentVersion) => void;
}) {
  const [documents, setDocuments] = useState<DocumentVersion[]>([]);
  const [offset, setOffset] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    void getProjectDocuments(projectId, { source_path: path, offset, limit: PAGE_SIZE }, controller.signal)
      .then((page) => {
        if (controller.signal.aborted) return;
        setDocuments((current) => {
          if (!offset) return page.documents;
          const byId = new Map(current.map((document) => [document.artifact_id, document]));
          for (const document of page.documents) byId.set(document.artifact_id, document);
          return [...byId.values()];
        });
        setHasMore(page.has_more);
      })
      .catch((requestError: unknown) => {
        if (!controller.signal.aborted) setError(errorMessage(requestError));
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [projectId, path, offset, attempt]);

  return (
    <div className="project-documents__results">
      {documents.length ? (
        <ul className="project-documents__list" aria-label="文档版本">
          {documents.map((document) => (
            <li key={document.artifact_id}>
              <button type="button" className="project-documents__row" onClick={() => onSelect(document)}>
                <FileText size={16} aria-hidden="true" />
                <span className="project-documents__row-content">
                  <span className="project-documents__title">
                    <strong>{document.title}</strong>
                    <code>v{document.version}</code>
                  </span>
                  <DocumentBadges document={document} />
                </span>
                <ChevronRight size={15} aria-hidden="true" />
              </button>
            </li>
          ))}
        </ul>
      ) : null}
      {loading ? (
        <div className="project-documents__loading"><Spinner label="正在读取版本" /> 正在读取版本</div>
      ) : error ? (
        <InlineNotice tone="danger" action={
          <button type="button" onClick={() => {
            setError(null);
            setLoading(true);
            setAttempt((value) => value + 1);
          }}>重试</button>
        }>无法读取版本。{error}</InlineNotice>
      ) : !documents.length ? (
        <p className="project-documents__empty" role="status">
          尚未登记版本
        </p>
      ) : hasMore ? (
        <button type="button" className="secondary-button project-documents__more" onClick={() => {
          setLoading(true);
          setOffset((value) => value + PAGE_SIZE);
        }}>加载更多</button>
      ) : null}
    </div>
  );
}

function DocumentBadges({ document }: { document: DocumentVersion }) {
  return (
    <span className="project-documents__badges">
      <span data-state={document.status}>{STATUS_LABELS[document.status]}</span>
      <span data-state={document.trust}>{TRUST_LABELS[document.trust]}</span>
      {document.review_required ? <span data-state="review-required">需复核</span> : null}
    </span>
  );
}

function DocumentDetails({
  projectId,
  document,
  onChange,
  onBack,
}: {
  projectId: string;
  document: DocumentVersion;
  onChange: (document: DocumentVersion) => void;
  onBack: () => void;
}) {
  const [preview, setPreview] = useState(false);
  const [review, setReview] = useState<ReviewField | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const previewBody = useRef<HTMLDivElement>(null);

  useEffect(() => heading.current?.focus(), []);
  useEffect(() => {
    if (preview) previewBody.current?.scrollIntoView({ block: "nearest" });
  }, [preview]);

  return (
    <>
      <button type="button" className="secondary-button project-documents__back" onClick={onBack}>
        <ArrowLeft size={15} aria-hidden="true" /> 返回版本列表
      </button>
      <div className="project-documents__heading">
        <h3 ref={heading} tabIndex={-1}>{document.title}</h3>
        <code>{document.document_id}@{document.version}</code>
        <DocumentBadges document={document} />
      </div>
      {document.summary ? <p className="project-documents__summary">{document.summary}</p> : null}
      <dl className="project-documents__metadata">
        <dt>依赖</dt>
        <dd>{document.dependencies.length ? (
          <ul>{document.dependencies.map((dependency) => <li key={dependency}><code>{dependency}</code></li>)}</ul>
        ) : "无"}</dd>
        <dt>类型</dt><dd>{document.type}</dd>
        {document.scope.length ? <><dt>适用范围</dt><dd>{document.scope.join("、")}</dd></> : null}
        {document.tags.length ? <><dt>标签</dt><dd>{document.tags.join("、")}</dd></> : null}
        {document.owner ? <><dt>负责人</dt><dd>{document.owner}</dd></> : null}
      </dl>
      <section className="project-documents__review" aria-label="版本审阅">
        {document.review_note ? (
          <div className="project-documents__previous-review">
            <strong>最近审阅说明</strong>
            {document.reviewed_at ? <time dateTime={document.reviewed_at}>{formatDateTime(document.reviewed_at)}</time> : null}
            <p>{document.review_note}</p>
          </div>
        ) : null}
        {review ? (
          <DocumentReview
            key={review}
            projectId={projectId}
            document={document}
            field={review}
            onCancel={() => setReview(null)}
            onSave={(updated) => {
              onChange(updated);
              setReview(null);
            }}
          />
        ) : (
          <div className="project-documents__actions">
            <button type="button" className="secondary-button" onClick={() => setReview("status")}>修改采纳状态</button>
            <button type="button" className="secondary-button" onClick={() => setReview("trust")}>修改可信度</button>
          </div>
        )}
      </section>
      <section className="project-documents__preview" aria-label="文档正文">
        <button type="button" className="secondary-button" aria-expanded={preview} onClick={() => setPreview(!preview)}>
          <FileText size={15} aria-hidden="true" /> {preview ? "收起正文" : "预览正文"}
        </button>
        {preview ? (
          <div ref={previewBody}>
            <ArtifactPreview artifactId={document.artifact_id} />
          </div>
        ) : null}
      </section>
    </>
  );
}

function DocumentReview({
  projectId,
  document,
  field,
  onCancel,
  onSave,
}: {
  projectId: string;
  document: DocumentVersion;
  field: ReviewField;
  onCancel: () => void;
  onSave: (document: DocumentVersion) => void;
}) {
  const currentValue = document[field];
  const [value, setValue] = useState(currentValue);
  const [note, setNote] = useState("");
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const label = field === "status" ? "采纳状态" : "可信度";
  const choices = field === "status" ? STATUS_LABELS : TRUST_LABELS;
  const canSave = value !== currentValue && Boolean(note.trim()) && !pending;

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!canSave) return;
    const review = field === "status"
      ? { status: value as DocumentStatus, note: note.trim() }
      : { trust: value as DocumentTrust, note: note.trim() };
    setPending(true);
    setError(null);
    try {
      onSave(await updateProjectDocument(projectId, document.artifact_id, review));
    } catch (requestError) {
      setError(errorMessage(requestError));
    } finally {
      setPending(false);
    }
  }

  return (
    <form className="project-documents__form" onSubmit={save}>
      <Field label={label}>
        <select value={value} onChange={(event) => setValue(event.target.value as typeof value)} disabled={pending}>
          {Object.entries(choices).map(([choice, text]) => <option key={choice} value={choice}>{text}</option>)}
        </select>
      </Field>
      <Field label="审阅说明">
        <textarea
          value={note}
          placeholder="请说明本次修改的理由"
          onChange={(event) => setNote(event.target.value)}
          disabled={pending}
          required
          rows={2}
        />
      </Field>
      {error ? <InlineNotice tone="danger">{error}</InlineNotice> : null}
      <div className="project-documents__actions">
        <button type="submit" className="primary-button" disabled={!canSave}>
          {pending ? "正在保存…" : `保存${label}`}
        </button>
        <button type="button" className="secondary-button" onClick={onCancel} disabled={pending}>取消</button>
      </div>
    </form>
  );
}
