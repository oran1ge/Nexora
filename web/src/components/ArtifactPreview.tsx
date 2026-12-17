import {
  FileText,
  RotateCcw,
  TriangleAlert,
} from "lucide-react";
import { useEffect, useState } from "react";
import { getArtifact } from "../api";
import type { Artifact, ArtifactContent } from "../types";
import {
  errorMessage,
  formatBytes,
  formatDateTime,
  isAbortError,
} from "../utils";
import { MarkdownMessage } from "./MarkdownMessage";
import { Spinner } from "./ui";

export function ArtifactPreview({
  artifactId,
  artifact,
}: {
  artifactId: string;
  artifact?: Artifact;
}) {
  const [data, setData] = useState<ArtifactContent | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setLoading(true);
    setError(null);
    setData(null);

    getArtifact(artifactId, controller.signal)
      .then((result) => {
        if (!controller.signal.aborted) {
          setData(result);
        }
      })
      .catch((requestError: unknown) => {
        if (!controller.signal.aborted && !isAbortError(requestError)) {
          setError(errorMessage(requestError));
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      });

    return () => controller.abort();
  }, [artifactId, attempt]);

  const metadata = data ?? artifact;

  return (
    <div className="artifact-preview">
      {metadata ? (
        <div className="artifact-preview__heading">
          <span className="artifact-file-icon">
            <FileText size={19} />
          </span>
          <div>
            <h3>{metadata.name}</h3>
            <p>
              {formatBytes(metadata.size)} · {formatDateTime(metadata.created_at)}
            </p>
          </div>
        </div>
      ) : null}

      <div className="artifact-preview__body">
        {loading ? (
          <div className="preview-loading">
            <Spinner size={20} label="正在读取产物" />
            <span>正在读取产物</span>
          </div>
        ) : error ? (
          <div className="preview-error">
            <TriangleAlert size={21} />
            <strong>无法打开这个产物</strong>
            <p>{error}</p>
            <button
              type="button"
              className="secondary-button"
              onClick={() => setAttempt((value) => value + 1)}
            >
              <RotateCcw size={14} />
              重试
            </button>
          </div>
        ) : data ? (
          data.content.trim() ? (
            <MarkdownMessage content={data.content} />
          ) : (
            <div className="preview-empty">
              <FileText size={22} />
              <strong>这个产物还没有内容</strong>
            </div>
          )
        ) : null}
      </div>
    </div>
  );
}
