import {
  ArrowUp,
  Check,
  ChevronRight,
  FileText,
  ImagePlus,
  Paperclip,
  Pause,
  Play,
  Plus,
  Square,
  Workflow,
  X,
} from "lucide-react";
import {
  type ClipboardEvent,
  type CompositionEvent,
  type DragEvent,
  type KeyboardEvent,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import type {
  Artifact,
  Message,
  MessageDelivery,
  PendingImageAttachment,
  ReasoningEffort,
} from "../types";
import { cx } from "../utils";
import {
  CHAT_IMAGE_MIME_TYPES,
  MAX_CHAT_IMAGE_COUNT,
  PendingImageAttachments,
  isSupportedChatImage,
} from "./ChatImageAttachments";
import { IconButton, Spinner } from "./ui";
import { SessionUsageControl } from "./SessionUsageControl";
import { ComposerModelPicker, type ComposerModelControls } from "./ComposerModelPicker";
import "./composer.css";

export type ComposerMode = "chat" | "collaboration";

interface ComposerProps {
  agentName: string;
  modelId: string;
  modelEfforts?: ReasoningEffort[];
  modelControls: ComposerModelControls;
  value: string;
  mode: ComposerMode;
  artifacts: Artifact[];
  selectedArtifactId: string | null;
  sessionRunning: boolean;
  pauseRunningHandoff?: boolean;
  queued: number;
  sending: boolean;
  stopping: boolean;
  allowCollaboration?: boolean;
  showArtifacts?: boolean;
  focusRequest?: number;
  pendingImages: PendingImageAttachment[];
  imageError: string | null;
  usage?: { sessionId: string; messages: Message[] };
  onChange: (value: string) => void;
  onModeChange: (mode: ComposerMode) => void;
  onArtifactChange: (artifactId: string | null) => void;
  onAddImages: (files: File[]) => void;
  onRemoveImage: (localId: string) => void;
  onSend: (delivery: MessageDelivery) => void;
  onStop: () => void;
  onResumeHandoff?: () => void;
}

export function Composer({
  agentName,
  modelId,
  modelEfforts,
  modelControls,
  value,
  mode,
  artifacts,
  selectedArtifactId,
  sessionRunning,
  pauseRunningHandoff = false,
  queued,
  sending,
  stopping,
  allowCollaboration = true,
  showArtifacts = true,
  focusRequest,
  pendingImages,
  imageError,
  usage,
  onChange,
  onModeChange,
  onArtifactChange,
  onAddImages,
  onRemoveImage,
  onSend,
  onStop,
  onResumeHandoff,
}: ComposerProps) {
  const inputId = useId();
  const hintId = useId();
  const imageErrorId = useId();
  const disclosureGroup = useId();
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const composerRef = useRef<HTMLDivElement>(null);
  const addMenuRef = useRef<HTMLDetailsElement>(null);
  const fileChoicesRef = useRef<HTMLDetailsElement>(null);
  const imageInputRef = useRef<HTMLInputElement>(null);
  const isComposingRef = useRef(false);
  const [draggingImages, setDraggingImages] = useState(false);

  const selectedArtifact = artifacts.find(
    (artifact) => artifact.id === selectedArtifactId,
  );
  const collaborating = mode === "collaboration";
  const resumeHandoff = sessionRunning ? undefined : onResumeHandoff;
  const ExecutionIcon = resumeHandoff ? Play : pauseRunningHandoff ? Pause : Square;
  const busy = sessionRunning || (!resumeHandoff && queued > 0);
  const hasPendingImages = pendingImages.length > 0;
  const hasRemovingImage = pendingImages.some(
    (attachment) => attachment.status === "removing",
  );
  const showDeliveryChoices = sessionRunning && !collaborating;
  const sendDisabled = (!value.trim() && !hasPendingImages) || sending || hasRemovingImage;
  const imageInputDisabled =
    collaborating ||
    sending ||
    pendingImages.length >= MAX_CHAT_IMAGE_COUNT;
  const fileActionHint = collaborating
    ? "退出协作模式后可添加图片"
    : pendingImages.length >= MAX_CHAT_IMAGE_COUNT
      ? `每条消息最多添加 ${MAX_CHAT_IMAGE_COUNT} 张图片`
      : "PNG、JPEG、WebP，可直接粘贴图片";

  useEffect(() => {
    if (focusRequest) textareaRef.current?.focus();
  }, [focusRequest]);

  useEffect(() => {
    const textarea = textareaRef.current;
    if (!textarea) {
      return;
    }
    textarea.style.height = "auto";
    textarea.style.height = `${Math.min(textarea.scrollHeight, 168)}px`;
  }, [value]);

  useEffect(() => {
    const dismissOutside = (event: Event) => {
      const menu = composerRef.current?.querySelector<HTMLDetailsElement>("[data-composer-disclosure][open]");
      if (menu && event.target instanceof Node && !menu.contains(event.target)) menu.open = false;
    };
    document.addEventListener("pointerdown", dismissOutside);
    document.addEventListener("focusin", dismissOutside);
    return () => {
      document.removeEventListener("pointerdown", dismissOutside);
      document.removeEventListener("focusin", dismissOutside);
    };
  }, []);

  useEffect(() => {
    if (selectedArtifactId && !selectedArtifact) {
      onArtifactChange(null);
    }
  }, [onArtifactChange, selectedArtifact, selectedArtifactId]);

  const submit = (delivery: MessageDelivery = "queue") => {
    if (!sendDisabled) onSend(delivery);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (
      event.key !== "Enter" ||
      event.shiftKey ||
      isComposingRef.current ||
      event.nativeEvent.isComposing
    ) {
      return;
    }
    event.preventDefault();
    submit();
  };

  const handleCompositionStart = (_event: CompositionEvent<HTMLTextAreaElement>) => {
    isComposingRef.current = true;
  };

  const handleCompositionEnd = (_event: CompositionEvent<HTMLTextAreaElement>) => {
    isComposingRef.current = false;
  };

  const addFiles = (files: File[]) => {
    if (files.length === 0 || sending) {
      return;
    }
    onAddImages(files);
  };

  const handlePaste = (event: ClipboardEvent<HTMLTextAreaElement>) => {
    const clipboard = event.clipboardData;
    const isImage = (file: File) => file.type.startsWith("image/") || isSupportedChatImage(file);
    const files = Array.from(clipboard.files).filter(isImage);
    if (files.length === 0) {
      for (const item of Array.from(clipboard.items)) {
        const file = item.kind === "file" ? item.getAsFile() : null;
        if (file && isImage(file)) files.push(file);
      }
    }
    if (files.length === 0) {
      return;
    }
    addFiles(files);
    if (!clipboard.getData("text/plain")) {
      event.preventDefault();
    }
  };

  const isFileDrag = (event: DragEvent<HTMLDivElement>) =>
    Array.from(event.dataTransfer.types).includes("Files");

  const handleDragOver = (event: DragEvent<HTMLDivElement>) => {
    if (!isFileDrag(event)) {
      return;
    }
    event.preventDefault();
    event.dataTransfer.dropEffect = imageInputDisabled ? "none" : "copy";
    if (!imageInputDisabled) {
      setDraggingImages(true);
    }
  };

  const handleDragLeave = (event: DragEvent<HTMLDivElement>) => {
    if (
      event.relatedTarget instanceof Node &&
      event.currentTarget.contains(event.relatedTarget)
    ) {
      return;
    }
    setDraggingImages(false);
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    setDraggingImages(false);
    if (!isFileDrag(event)) {
      return;
    }
    event.preventDefault();
    addFiles(Array.from(event.dataTransfer.files));
  };

  const dismissWithEscape = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    const menu = event.currentTarget.querySelector<HTMLDetailsElement>("[data-composer-disclosure][open]");
    if (!menu) return;
    event.preventDefault();
    event.stopPropagation();
    menu.open = false;
    menu.querySelector("summary")?.focus();
  };

  const returnToInput = () => {
    if (addMenuRef.current) addMenuRef.current.open = false;
    textareaRef.current?.focus();
  };

  const changeMode = (nextMode: ComposerMode) => {
    onModeChange(nextMode);
    returnToInput();
  };

  const chooseLocalFiles = (
    <button
      type="button"
      className="composer-popover__option"
      disabled={imageInputDisabled}
      onClick={() => {
        returnToInput();
        imageInputRef.current?.click();
      }}
    >
      <Paperclip size={16} aria-hidden="true" />
      <span>
        <span>{showArtifacts ? "选择本机文件" : "文件引用"}</span>
        <small>{fileActionHint}</small>
      </span>
    </button>
  );

  return (
    <div className="composer-stack" ref={composerRef} onKeyDown={dismissWithEscape}>
      <div
        className={cx(
          "composer-card",
          "message-composer",
          draggingImages && "composer-card--dragging",
        )}
        onDragOver={handleDragOver}
        onDragLeave={handleDragLeave}
        onDrop={handleDrop}
      >
        {draggingImages ? (
          <div className="composer-drop-overlay">
            <ImagePlus size={19} />
            松开以添加图片
          </div>
        ) : null}
        <PendingImageAttachments
          attachments={pendingImages}
          sending={sending}
          error={imageError}
          onRemove={onRemoveImage}
          onRetry={() => submit()}
        />

        {selectedArtifact ? (
          <div className="composer-reference">
            <FileText size={14} />
            <span title={selectedArtifact.name}>{selectedArtifact.name}</span>
            <IconButton
              label="移除产物引用"
              onClick={() => onArtifactChange(null)}
            >
              <X size={13} />
            </IconButton>
          </div>
        ) : null}

        <label className="sr-only" htmlFor={inputId}>
          消息内容
        </label>
        <textarea
          ref={textareaRef}
          id={inputId}
          className="composer-input"
          value={value}
          rows={2}
          placeholder={
            collaborating
              ? "描述目标，让智能体协作完成…"
              : `给 ${agentName} 发送消息…`
          }
          aria-describedby={cx(hintId, imageError && imageErrorId)}
          onChange={(event) => onChange(event.target.value)}
          onKeyDown={handleKeyDown}
          onPaste={handlePaste}
          onCompositionStart={handleCompositionStart}
          onCompositionEnd={handleCompositionEnd}
        />

        <div className="composer-controls">
          <div className="composer-tools">
            <input
              ref={imageInputRef}
              className="sr-only"
              type="file"
              accept={CHAT_IMAGE_MIME_TYPES.join(",")}
              multiple
              tabIndex={-1}
              aria-hidden="true"
              disabled={imageInputDisabled}
              onChange={(event) => {
                addFiles(Array.from(event.target.files ?? []));
                event.target.value = "";
              }}
            />
            <details
              className="composer-menu"
              name={disclosureGroup}
              data-composer-disclosure
              ref={addMenuRef}
              onToggle={(event) => {
                if (!event.currentTarget.open && fileChoicesRef.current) fileChoicesRef.current.open = false;
              }}
            >
              <summary className="composer-menu__trigger composer-add-trigger" aria-label="添加内容" title="添加内容">
                <Plus size={17} aria-hidden="true" />
                <span>添加</span>
              </summary>
              <div className="composer-popover">
                {showArtifacts ? (
                  <details className="composer-file-list" ref={fileChoicesRef}>
                    <summary className="composer-popover__option">
                      <Paperclip size={16} aria-hidden="true" />
                      <span>文件引用</span>
                      <ChevronRight size={14} className="composer-popover__end" aria-hidden="true" />
                    </summary>
                    <div className="composer-file-list__items">
                      {chooseLocalFiles}
                      <div className="composer-file-list__heading">项目产物</div>
                      {artifacts.length > 0 ? artifacts.map((artifact) => (
                        <button
                          key={artifact.id}
                          type="button"
                          aria-pressed={artifact.id === selectedArtifactId}
                          className="composer-popover__option"
                          title={artifact.name}
                          onClick={() => {
                            onArtifactChange(artifact.id);
                            returnToInput();
                          }}
                        >
                          <FileText size={14} aria-hidden="true" />
                          <span>{artifact.name}</span>
                          {artifact.id === selectedArtifactId ? <Check size={14} className="composer-popover__end" aria-hidden="true" /> : null}
                        </button>
                      )) : <p className="composer-file-list__empty">当前项目还没有可引用的产物。</p>}
                    </div>
                  </details>
                ) : chooseLocalFiles}
                {allowCollaboration ? (
                  <button
                    type="button"
                    className="composer-popover__option"
                    aria-pressed={collaborating}
                    disabled={hasPendingImages && !collaborating}
                    onClick={() => changeMode(collaborating ? "chat" : "collaboration")}
                  >
                    <Workflow size={16} aria-hidden="true" />
                    <span>
                      协作模式
                      {hasPendingImages && !collaborating ? <small>移除待发送图片后可用</small> : null}
                    </span>
                    {collaborating ? <Check size={14} className="composer-popover__end" aria-hidden="true" /> : null}
                  </button>
                ) : null}
              </div>
            </details>

            {collaborating ? (
              <button
                type="button"
                className="composer-collaboration"
                aria-label="关闭协作模式"
                title="关闭协作模式"
                onClick={() => changeMode("chat")}
              >
                <Workflow size={14} aria-hidden="true" />
                协作模式
                <X size={12} aria-hidden="true" />
              </button>
            ) : null}
          </div>

          <div className="composer-submit">
            <ComposerModelPicker
              modelId={modelId}
              defaultEfforts={modelEfforts}
              controls={modelControls}
              disclosureGroup={disclosureGroup}
              disabled={sending}
            />
            {busy ? (
              <span className="busy-label">
                <span className="busy-pulse" />
                {sessionRunning ? "执行中" : `${queued} 条排队`}
              </span>
            ) : null}
            {sessionRunning || resumeHandoff ? (
              <button
                type="button"
                className={cx("stop-button", (pauseRunningHandoff || resumeHandoff) && "stop-button--handoff")}
                disabled={stopping || Boolean(resumeHandoff && sending)}
                onClick={resumeHandoff ?? onStop}
              >
                {stopping ? <Spinner size={14} /> : <ExecutionIcon size={12} aria-hidden="true" />}
                {resumeHandoff ? "继续委派" : pauseRunningHandoff ? "暂停委派" : "停止"}
              </button>
            ) : null}
            {showDeliveryChoices && (
              <button
                type="button"
                className="send-button send-button--text send-button--secondary"
                disabled={sendDisabled || stopping}
                onClick={() => submit("interrupt")}
                title="打断当前执行，优先处理这条消息"
              >
                插队
              </button>
            )}
            <button
              type="button"
              className={cx("send-button", showDeliveryChoices && "send-button--text")}
              disabled={sendDisabled}
              onClick={() => submit()}
              aria-label={
                showDeliveryChoices ? "排队" : collaborating ? "发起协作" : "发送消息"
              }
            >
              {sending ? <Spinner size={15} /> : showDeliveryChoices ? "排队" : <ArrowUp size={18} />}
            </button>
          </div>
        </div>
        <p id={hintId} className="sr-only">
          {showDeliveryChoices ? "Enter 排队" : "Enter 发送"}，Shift + Enter 换行
          {hasPendingImages
            ? "，发起协作前请先移除图片"
            : collaborating
              ? "，图片仅支持普通对话"
              : ""}
        </p>
        {imageError ? (
          <span id={imageErrorId} className="sr-only">
            {imageError}
          </span>
        ) : null}
      </div>
      {usage ? (
        <div className="composer-footer">
          <SessionUsageControl key={usage.sessionId} messages={usage.messages} disclosureGroup={disclosureGroup} />
        </div>
      ) : null}
    </div>
  );
}
