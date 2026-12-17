import { RotateCcw, X } from "lucide-react";
import { useEffect, useState } from "react";
import type {
  ChatImageAttachment,
  PendingImageAttachment,
} from "../types";
import { sessionAttachmentUrl } from "../api";
import { cx, formatBytes } from "../utils";
import { Dialog, IconButton, Spinner } from "./ui";

export const MAX_CHAT_IMAGE_COUNT = 4;
export const MAX_CHAT_IMAGE_BYTES = 5 * 1024 * 1024;
export const CHAT_IMAGE_MIME_TYPES = [
  "image/png",
  "image/jpeg",
  "image/webp",
] as const;

export function isSupportedChatImage(file: File): boolean {
  if (CHAT_IMAGE_MIME_TYPES.some((mimeType) => mimeType === file.type)) {
    return true;
  }
  if (file.type && file.type !== "application/octet-stream") {
    return false;
  }
  return /\.(png|jpe?g|webp)$/i.test(file.name);
}

export function chatImageFingerprint(file: File): string {
  return [
    file.name,
    file.type,
    file.size,
    file.lastModified,
  ].join(":");
}

function attachmentDetails(
  attachment: Pick<
    ChatImageAttachment,
    "filename" | "mime_type" | "size" | "width" | "height"
  >,
): string {
  return [
    `${attachment.width} × ${attachment.height}`,
    formatBytes(attachment.size),
    attachment.mime_type.replace("image/", "").toUpperCase(),
  ].join(" · ");
}

function ImagePreviewDialog({
  filename,
  details,
  src,
  onClose,
}: {
  filename: string;
  details: string;
  src: string;
  onClose: () => void;
}) {
  return (
    <Dialog
      title={filename}
      description={details}
      size="large"
      onClose={onClose}
    >
      <div className="image-preview-dialog">
        <img src={src} alt={filename} />
      </div>
    </Dialog>
  );
}

function pendingStatusLabel(attachment: PendingImageAttachment): string {
  if (attachment.error) {
    return attachment.error;
  }
  if (attachment.status === "uploading") {
    return "正在上传";
  }
  if (attachment.status === "uploaded") {
    return "已上传，等待发送";
  }
  if (attachment.status === "removing") {
    return "正在移除";
  }
  if (attachment.status === "failed") {
    return attachment.error ?? "上传失败";
  }
  return "待发送";
}

export function PendingImageAttachments({
  attachments,
  sending,
  error,
  onRemove,
  onRetry,
}: {
  attachments: PendingImageAttachment[];
  sending: boolean;
  error: string | null;
  onRemove: (localId: string) => void;
  onRetry: () => void;
}) {
  const [preview, setPreview] = useState<PendingImageAttachment | null>(null);
  const hasFailed = attachments.some(
    (attachment) => attachment.status === "failed",
  );
  const visiblePreview =
    preview &&
    attachments.some((attachment) => attachment.localId === preview.localId)
      ? preview
      : null;

  useEffect(() => {
    if (
      preview &&
      !attachments.some(
        (attachment) => attachment.localId === preview.localId,
      )
    ) {
      setPreview(null);
    }
  }, [attachments, preview]);

  if (attachments.length === 0 && !error) {
    return null;
  }

  return (
    <>
      <section className="composer-images" aria-label="待发送图片">
        {attachments.length > 0 ? (
          <div className="composer-images__heading">
            <span>
              图片 {attachments.length}/{MAX_CHAT_IMAGE_COUNT}
            </span>
            {hasFailed ? (
              <button type="button" disabled={sending} onClick={onRetry}>
                <RotateCcw size={12} />
                重试上传并发送
              </button>
            ) : null}
          </div>
        ) : null}
        {attachments.length > 0 ? (
          <ul className="composer-image-list">
            {attachments.map((attachment) => (
              <li
                key={attachment.localId}
                className={cx(
                  "composer-image",
                  `composer-image--${attachment.status}`,
                  attachment.error && "composer-image--error",
                )}
              >
                <button
                  type="button"
                  className="composer-image__preview"
                  aria-label={`预览图片 ${attachment.file.name}`}
                  aria-haspopup="dialog"
                  onClick={() => setPreview(attachment)}
                >
                  <img src={attachment.previewUrl} alt="" />
                </button>
                <div className="composer-image__copy">
                  <strong title={attachment.file.name}>
                    {attachment.file.name}
                  </strong>
                  <span
                    role={
                      attachment.status === "failed" || attachment.error
                        ? "alert"
                        : "status"
                    }
                    title={pendingStatusLabel(attachment)}
                  >
                    {attachment.status === "uploading" ||
                    attachment.status === "removing" ? (
                      <Spinner size={10} />
                    ) : null}
                    {pendingStatusLabel(attachment)}
                  </span>
                </div>
                <IconButton
                  label={`移除图片 ${attachment.file.name}`}
                  disabled={sending || attachment.status === "removing"}
                  onClick={() => onRemove(attachment.localId)}
                >
                  <X size={13} />
                </IconButton>
              </li>
            ))}
          </ul>
        ) : null}
        {error ? (
          <p className="composer-image-error" role="alert">
            {error}
          </p>
        ) : null}
      </section>
      {visiblePreview ? (
        <ImagePreviewDialog
          filename={visiblePreview.file.name}
          details={[
            formatBytes(visiblePreview.file.size),
            visiblePreview.file.type.replace("image/", "").toUpperCase(),
          ].join(" · ")}
          src={visiblePreview.previewUrl}
          onClose={() => setPreview(null)}
        />
      ) : null}
    </>
  );
}

export function MessageImageAttachments({
  sessionId,
  attachments,
}: {
  sessionId: string;
  attachments: ChatImageAttachment[];
}) {
  const [preview, setPreview] = useState<ChatImageAttachment | null>(null);
  const visiblePreview =
    preview &&
    attachments.some((attachment) => attachment.id === preview.id)
      ? preview
      : null;

  useEffect(() => {
    setPreview(null);
  }, [sessionId]);

  return (
    <>
      <div
        className={cx(
          "message-images",
          attachments.length === 1 && "message-images--single",
        )}
        role="group"
        aria-label="消息中的图片"
      >
        {attachments.map((attachment) => (
          <button
            key={attachment.id}
            type="button"
            className="message-image"
            aria-label={`查看图片 ${attachment.filename}`}
            aria-haspopup="dialog"
            onClick={() => setPreview(attachment)}
          >
            <img
              src={sessionAttachmentUrl(sessionId, attachment.id)}
              alt=""
              loading="lazy"
            />
          </button>
        ))}
      </div>
      {visiblePreview ? (
        <ImagePreviewDialog
          filename={visiblePreview.filename}
          details={attachmentDetails(visiblePreview)}
          src={sessionAttachmentUrl(sessionId, visiblePreview.id)}
          onClose={() => setPreview(null)}
        />
      ) : null}
    </>
  );
}
