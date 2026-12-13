from __future__ import annotations

import base64
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import AnyMessage, HumanMessage
from openai import APIStatusError

from .attachments import (
    AttachmentError,
    attachment_ids_for_job,
    get_attachment,
    load_attachment,
)


__all__ = [
    "AttachmentError",
    "ImageInputError",
    "ImageInputMiddleware",
    "JOB_ID_KEY",
    "MAX_IMAGE_INPUT_BYTES",
    "MESSAGE_ATTACHMENT_IDS_KEY",
    "MESSAGE_ORIGINAL_TEXT_KEY",
    "attachment_ids_for_job",
    "load_attachment",
]

MAX_IMAGE_INPUT_BYTES = 24 * 1024 * 1024
IMAGE_REJECTION_STATUSES = frozenset({400, 415, 422})
MESSAGE_ATTACHMENT_IDS_KEY = "nexora_attachment_ids"
MESSAGE_ORIGINAL_TEXT_KEY = "nexora_original_text"
JOB_ID_KEY = "nexora_job_id"


class ImageInputError(ValueError):
    """An image input cannot be delivered safely to the active model."""


def message_attachment_ids(message: AnyMessage) -> list[str]:
    identifiers = message.additional_kwargs.get(MESSAGE_ATTACHMENT_IDS_KEY)
    if not isinstance(identifiers, (list, tuple)):
        return []
    return [
        identifier
        for identifier in identifiers
        if isinstance(identifier, str) and identifier
    ]


def model_accepts_images(model: Any) -> bool:
    """Return False only when the model profile explicitly disables image inputs."""
    profile = getattr(model, "profile", None)
    if not isinstance(profile, Mapping):
        return True
    return profile.get("image_inputs") is not False


class ImageInputMiddleware(AgentMiddleware):
    """Expand durable attachment references into transient multimodal model input."""

    def __init__(
        self,
        *,
        store: Any,
        database: Path,
        max_raw_bytes: int = MAX_IMAGE_INPUT_BYTES,
    ):
        self.store = store
        self.database = database
        self.max_raw_bytes = max_raw_bytes

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler,
    ) -> ModelResponse:
        context = request.runtime.context
        session_id = getattr(context, "session_id", None)
        job_id = getattr(context, "job_id", None)

        reference_indexes = [
            index
            for index, message in enumerate(request.messages)
            if isinstance(message, HumanMessage) and message_attachment_ids(message)
        ]
        current_indexes = {
            index
            for index in reference_indexes
            if request.messages[index].additional_kwargs.get(JOB_ID_KEY) == job_id
        }
        if not current_indexes and reference_indexes:
            latest = reference_indexes[-1]
            if request.messages[latest].additional_kwargs.get(JOB_ID_KEY) is None:
                current_indexes.add(latest)
        has_current_images = bool(current_indexes)
        accepts_images = model_accepts_images(request.model)
        if not accepts_images and has_current_images:
            raise ImageInputError(
                "当前模型配置为 image_inputs=False，不能接收本次图片。"
                "请选择支持图片输入的模型，或移除本次图片后重试。"
            )

        current_total = 0
        current_results: dict[str, tuple[dict | None, bytes | None, str]] = {}
        current_metadata: dict[str, dict] = {}
        if accepts_images:
            for index in sorted(current_indexes):
                for attachment_id in message_attachment_ids(request.messages[index]):
                    meta, reason = await self._metadata(session_id, attachment_id)
                    if meta is None:
                        raise ImageInputError(
                            f"无法读取当前消息中的图片“{attachment_id}”（{reason}）。"
                            "请重新上传图片后再试。"
                        )
                    current_metadata[attachment_id] = meta
                    current_total += meta["size"]
            if current_total > self.max_raw_bytes:
                limit_mib = self.max_raw_bytes / (1024 * 1024)
                raise ImageInputError(
                    f"本次图片共 {current_total / (1024 * 1024):.1f} MiB，"
                    f"超过单次 {limit_mib:.0f} MiB 的图片请求预算。"
                    "请减少图片数量或压缩图片后重试。"
                )
            for index in sorted(current_indexes):
                for attachment_id in message_attachment_ids(request.messages[index]):
                    meta, data, reason = await self._read(
                        session_id,
                        attachment_id,
                        expected_meta=current_metadata[attachment_id],
                    )
                    current_results[attachment_id] = (meta, data, reason)
                    if meta is None or data is None:
                        label = self._display_name(current_metadata[attachment_id], attachment_id)
                        raise ImageInputError(
                            f"无法读取当前消息中的图片“{label}”（{reason}）。"
                            "请重新上传图片后再试。"
                        )

        remaining = max(0, self.max_raw_bytes - current_total)
        prepared: dict[int, AnyMessage] = {}
        has_outbound_images = bool(current_results)
        historical_indexes = [index for index in reference_indexes if index not in current_indexes]
        for index in reversed(historical_indexes):
            message = request.messages[index]
            blocks: list[dict] = []
            original_text = self._original_text(message)
            if original_text:
                blocks.append({"type": "text", "text": original_text})

            image_count = 0
            for attachment_id in message_attachment_ids(message):
                if not accepts_images:
                    blocks.append(self._omission_block(attachment_id, "当前模型不接收图片", profile=True))
                    continue
                if remaining <= 0:
                    blocks.append(self._omission_block(attachment_id, "超出本次图片请求预算", budget=True))
                    continue
                meta, reason = await self._metadata(session_id, attachment_id)
                if meta is None:
                    blocks.append(self._omission_block(attachment_id, reason))
                    continue
                if meta["size"] > remaining:
                    blocks.append(
                        self._omission_block(
                            attachment_id,
                            "超出本次图片请求预算",
                            budget=True,
                            filename=self._display_name(meta, attachment_id),
                        )
                    )
                    continue
                meta, data, reason = await self._read(
                    session_id,
                    attachment_id,
                    expected_meta=meta,
                )
                if meta is None or data is None:
                    blocks.append(
                        self._omission_block(
                            attachment_id,
                            reason,
                            filename=attachment_id,
                        )
                    )
                    continue
                if len(data) > remaining:
                    del data
                    blocks.append(
                        self._omission_block(
                            attachment_id,
                            "超出本次图片请求预算",
                            budget=True,
                            filename=self._display_name(meta, attachment_id),
                        )
                    )
                    continue
                blocks.append(self._image_block(meta, data))
                has_outbound_images = True
                image_count += 1
                remaining -= len(data)
                del data

            blocks = self._with_stable_text(blocks, original_text, image_count)
            prepared[index] = message.model_copy(update={"content": blocks})

        for index in sorted(current_indexes):
            message = request.messages[index]
            blocks = self._current_blocks(message, current_results)
            prepared[index] = message.model_copy(update={"content": blocks})

        if not prepared:
            return await handler(request)
        messages = [
            prepared.get(index, message)
            for index, message in enumerate(request.messages)
        ]
        try:
            return await handler(request.override(messages=messages))
        except APIStatusError as error:
            if has_outbound_images and error.status_code in IMAGE_REJECTION_STATUSES:
                raise ImageInputError(
                    f"模型网关拒绝了本次图片输入（HTTP {error.status_code}）。"
                    "请确认所选模型支持图片输入，或移除图片后重试。"
                ) from error
            raise

    async def _metadata(
        self,
        session_id: Any,
        attachment_id: str,
    ) -> tuple[dict | None, str]:
        if not isinstance(session_id, str) or not session_id:
            return None, "无法确认当前会话，已阻止读取附件。"
        try:
            meta = await get_attachment(self.store, session_id, attachment_id)
        except (OSError, ValueError) as error:
            detail = str(error).strip()[:180]
            return None, detail or "附件读取失败。"
        if meta is None:
            return None, "附件文件不存在。"
        mime_type = meta.get("mime_type")
        size = meta.get("size")
        if not isinstance(mime_type, str) or not mime_type.lower().startswith("image/"):
            return None, "附件不是可发送的图片类型。"
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            return None, "附件大小无效。"
        return meta, ""

    async def _read(
        self,
        session_id: Any,
        attachment_id: str,
        *,
        expected_meta: Mapping,
    ) -> tuple[dict | None, bytes | None, str]:
        if not isinstance(session_id, str) or not session_id:
            return None, None, "无法确认当前会话，已阻止读取附件。"
        try:
            meta, data = await load_attachment(
                self.store,
                self.database,
                session_id,
                attachment_id,
            )
        except FileNotFoundError:
            return None, None, "附件文件不存在。"
        except (OSError, ValueError) as error:
            detail = str(error).strip()[:180]
            return None, None, detail or "附件读取失败。"
        if not isinstance(data, bytes):
            return None, None, "附件读取结果无效。"
        if len(data) != expected_meta["size"]:
            return None, None, "附件文件不完整。"
        return meta, data, ""

    def _current_blocks(
        self,
        message: HumanMessage,
        current_results: Mapping[str, tuple[dict | None, bytes | None, str]],
    ) -> list[dict]:
        original_text = self._original_text(message)
        blocks: list[dict] = []
        if original_text:
            blocks.append({"type": "text", "text": original_text})
        for attachment_id in message_attachment_ids(message):
            meta, data, reason = current_results[attachment_id]
            if meta is None or data is None:
                raise ImageInputError(
                    f"无法读取当前消息中的图片“{attachment_id}”（{reason}）。"
                    "请重新上传图片后再试。"
                )
            blocks.append(self._image_block(meta, data))
        return self._with_stable_text(blocks, original_text, len(blocks) - bool(original_text))

    def _original_text(self, message: AnyMessage) -> str:
        original = message.additional_kwargs.get(MESSAGE_ORIGINAL_TEXT_KEY)
        if isinstance(original, str):
            return original
        if isinstance(message.content, str):
            return message.content
        if isinstance(message.content, list):
            return "\n".join(
                block.get("text", "")
                for block in message.content
                if isinstance(block, dict) and block.get("type") == "text"
            )
        return message.text

    def _with_stable_text(
        self,
        blocks: list[dict],
        original_text: str,
        image_count: int,
    ) -> list[dict]:
        if original_text or image_count == 0:
            return blocks
        return [{"type": "text", "text": "请查看随消息附上的图片。"}, *blocks]

    def _image_block(self, meta: Mapping, data: bytes) -> dict:
        return {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": str(meta["mime_type"]),
                "data": base64.b64encode(data).decode("ascii"),
            },
        }

    def _omission_block(
        self,
        attachment_id: str,
        reason: str,
        *,
        profile: bool = False,
        budget: bool = False,
        filename: str | None = None,
    ) -> dict:
        label = self._display_name({"filename": filename}, attachment_id)
        if profile:
            text = (
                f"[较早图片已省略：{label}。"
                "当前模型配置为 image_inputs=False，未发送原图。]"
            )
        elif budget:
            text = f"[较早图片已省略：{label}。超出本次图片请求预算。]"
        else:
            text = f"[较早图片已省略：{label}。{reason}]"
        return {"type": "text", "text": text}

    def _display_name(self, meta: Mapping, fallback: str) -> str:
        filename = meta.get("filename")
        if isinstance(filename, str) and filename.strip():
            return filename.strip()[:120]
        return fallback
