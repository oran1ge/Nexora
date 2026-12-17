import re
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

from .gateway import trae_model
from .library_models import MAX_MODEL_ID_LENGTH


ReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]


class ChatModelSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_MODEL_ID_LENGTH)]
    effort: ReasoningEffort | None = None

    @field_validator("model_id")
    @classmethod
    def validate_model_id(cls, value: str) -> str:
        if not value.isprintable() or any(part in {"", ".", ".."} for part in value.split("/")):
            raise ValueError("请输入有效的模型 ID。")
        return value


@dataclass(frozen=True, slots=True)
class ReasoningProfile:
    efforts: tuple[ReasoningEffort, ...] = ()
    thinking_switch: bool = False


_LOW_TO_HIGH: tuple[ReasoningEffort, ...] = ("low", "medium", "high")
_GPT_5 = ReasoningProfile(("minimal", *_LOW_TO_HIGH))
_GPT_5_1 = ReasoningProfile(("none", *_LOW_TO_HIGH))
_GPT_5_EXTENDED = ReasoningProfile(("none", *_LOW_TO_HIGH, "xhigh"))
_GPT_6_1_SOL = ReasoningProfile((*_LOW_TO_HIGH, "xhigh", "max"))
_GPT_6_WITH_OFF = ReasoningProfile(("none", *_LOW_TO_HIGH, "xhigh", "max"))
_OPENAI = {
    "gpt-5": _GPT_5,
    "gpt-5-mini": _GPT_5,
    "gpt-5-nano": _GPT_5,
    "gpt-5.1": _GPT_5_1,
    "gpt-5.2": _GPT_5_EXTENDED,
    "gpt-5.4": _GPT_5_EXTENDED,
    "gpt-5.4-mini": _GPT_5_EXTENDED,
    "gpt-5.4-nano": _GPT_5_EXTENDED,
    "gpt-5.5": _GPT_5_EXTENDED,
    "gpt-6.1-sol": _GPT_6_1_SOL,
    "gpt-6.1-terra": _GPT_6_WITH_OFF,
    "gpt-6-luna": _GPT_6_WITH_OFF,
}
_DEEPSEEK = ReasoningProfile(("none", "low", "high", "max"), thinking_switch=True)
_TRAE_DEEPSEEK = ReasoningProfile(("low", "high", "max"))
_PROVIDER_DEFAULT = ReasoningProfile()


def reasoning_profile(model: str) -> ReasoningProfile:
    """Documented effort values for the model on the Chat Completions route."""
    name = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model.rsplit("/", 1)[-1].lower())
    if name == "deepseek-flash" or re.fullmatch(r"deepseek-v4(?:\.1)?-(?:flash|pro)(?:-max)?", name):
        return _TRAE_DEEPSEEK if trae_model(model) else _DEEPSEEK
    # Claude's official OpenAI compatibility endpoint ignores reasoning_effort.
    return _OPENAI.get(name, _PROVIDER_DEFAULT)
