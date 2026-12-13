from collections.abc import AsyncIterator
from contextlib import aclosing
from typing import Literal

from langchain_core.language_models import LanguageModelInput
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langchain_core.outputs import ChatGenerationChunk
from langchain_openai import ChatOpenAI
from openai import APIStatusError, Omit
from pydantic import PrivateAttr

from .document_reflection import DOCUMENT_WRITE_ADVICE_CONTENT


OutputTokenParameter = Literal["max_tokens", "max_completion_tokens"]


def deepseek_thinking_model(model: str) -> bool:
    name = model.rsplit("/", 1)[-1].lower()
    return name.startswith("deepseek-v4") or name in {"deepseek-flash", "deepseek-reasoner"}


def trae_model(model: str) -> bool:
    # Magpie's Trae subscription adapter maps reasoning_effort but omits the thinking object.
    return model.lower().partition("/")[0] in {"trae-cn", "trae-global"}


class GatewayChatOpenAI(ChatOpenAI):
    """Keep reasoning and usage returned by compatible Chat Completions gateways."""

    omit_authorization: bool = False
    output_token_parameter: OutputTokenParameter | None = None
    _usage_option_rejected: bool = PrivateAttr(default=False)

    @property
    def context_window(self) -> int | None:
        limit = (self.profile or {}).get("max_input_tokens")
        if isinstance(limit, int) and limit > 0:
            return limit
        model = self.model_name.rsplit("/", 1)[-1].lower()
        if model in {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4.1-flash", "deepseek-v4-pro"}:
            return 1_048_576
        return None

    def use_registered_provider_credentials(self) -> None:
        # The SDK merges environment headers into each client even when an API key is supplied.
        for client in (self.root_client, self.root_async_client):
            if client is not None:
                client._custom_headers = {}
                client.organization = None
                client.project = None
                client.admin_api_key = None

    def _convert_chunk_to_generation_chunk(
        self, chunk: dict, default_chunk_class: type, base_generation_info: dict | None
    ) -> ChatGenerationChunk | None:
        generation = super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)
        if generation is None or not isinstance(message := generation.message, AIMessageChunk):
            return generation
        choices = chunk.get("choices") or []
        if choices:
            reasoning = (choices[0].get("delta") or {}).get("reasoning_content")
            if isinstance(reasoning, str) and reasoning:
                message.additional_kwargs["reasoning_content"] = reasoning
        if message.usage_metadata is not None:
            raw = chunk["usage"]
            if not all(type(raw.get(key)) is int and raw[key] >= 0 for key in ("prompt_tokens", "completion_tokens")):
                # LangChain fills absent fields with zero. Keep incomplete reports out of the meter.
                message.usage_metadata = None
                return generation
            details = message.usage_metadata.setdefault("input_token_details", {})
            prompt_details = raw.get("prompt_tokens_details") or {}
            cached = prompt_details.get("cached_tokens")
            if cached is None:
                cached = raw.get("prompt_cache_hit_tokens")
            if type(cached) is int and 0 <= cached <= raw["prompt_tokens"]:
                details["cache_read"] = cached
            message.response_metadata["usage_model"] = self.model_name
            message.response_metadata["context_window"] = self.context_window
        return generation

    async def _astream(self, *args, stream_usage: bool | None = None, **kwargs) -> AsyncIterator[ChatGenerationChunk]:
        report_usage = not self._usage_option_rejected and self._should_stream_usage(stream_usage, **kwargs)
        while True:
            emitted = False
            try:
                async with aclosing(super()._astream(*args, stream_usage=report_usage, **kwargs)) as stream:
                    async for chunk in stream:
                        emitted = True
                        yield chunk
                return
            except APIStatusError as error:
                message = error.message.lower()
                if (emitted or not report_usage or error.status_code not in {400, 422}
                        or not ("stream_options" in message or "include_usage" in message)):
                    raise
                # A compatible gateway may reject this optional parameter before starting the stream.
                self._usage_option_rejected = True
                report_usage = False

    def _get_request_payload(self, input_: LanguageModelInput, *, stop=None, **kwargs) -> dict:
        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        if self.omit_authorization:
            payload["extra_headers"] = {**(payload.get("extra_headers") or {}), "Authorization": Omit()}
        deepseek = deepseek_thinking_model(self.model_name)
        token_parameter = self.output_token_parameter or ("max_tokens" if deepseek else "max_completion_tokens")
        if token_parameter == "max_tokens" and "max_completion_tokens" in payload:
            payload["max_tokens"] = payload.pop("max_completion_tokens")
        if (messages := payload.get("messages")) is None:
            return payload
        send_reasoning = (
            deepseek and bool(payload.get("tools"))
            and (self.extra_body or {}).get("thinking") != {"type": "disabled"}
        )
        for original, encoded in zip(self._convert_input(input_).to_messages(), messages, strict=True):
            if isinstance(original, ToolMessage):
                model_content = original.additional_kwargs.get(DOCUMENT_WRITE_ADVICE_CONTENT)
                if isinstance(model_content, str) and encoded["content"] == original.content:
                    encoded["content"] = model_content
            elif send_reasoning and isinstance(original, AIMessage):
                # DeepSeek thinking-mode tool calls require the original reasoning in assistant history.
                # An empty value covers older saved messages that predate reasoning support.
                reasoning = original.additional_kwargs.get("reasoning_content")
                encoded["reasoning_content"] = reasoning if isinstance(reasoning, str) else ""
        return payload
