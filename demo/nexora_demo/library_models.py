from pathlib import PurePosixPath, PureWindowsPath
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from .plugins import ORCHESTRATOR_TOOLS, PLUGINS


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
Reasoning = Literal["default", "low", "medium", "high", "xhigh"]
FileRoot = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]
MAX_MODEL_ID_LENGTH = 160
AgentModelId = Annotated[str, StringConstraints(strip_whitespace=True, max_length=MAX_MODEL_ID_LENGTH)]
ModelSettingInteger = Annotated[int, Field(strict=True, gt=0, le=9_007_199_254_740_991)]
AGENT_MODEL_OPTION_FIELDS = ("max_output_tokens", "request_timeout_seconds", "thinking_mode")


def _file_roots(values: list[str] | None) -> list[str] | None:
    if values is None:
        return None
    roots = []
    for value in values:
        posix = PurePosixPath(value)
        windows = PureWindowsPath(value)
        reserved = {".env", ".git"}
        unsafe = (
            not value
            or value.startswith("~")
            or "\x00" in value
            or "\\" in value
            or posix.is_absolute()
            or windows.anchor
            or ".." in posix.parts
            or ".." in windows.parts
            or any(
                part.casefold() in reserved
                or part.casefold().startswith((".env.", ".nexora-"))
                for part in posix.parts
            )
        )
        if unsafe:
            raise ValueError("文件目录必须是项目内不含保留配置的相对路径")
        normalized = posix.as_posix()
        if normalized not in roots:
            roots.append(normalized)
    return roots


class AgentModelOptions(BaseModel):
    max_output_tokens: ModelSettingInteger | None = None
    request_timeout_seconds: ModelSettingInteger | None = None
    thinking_mode: Literal["enabled", "disabled"] | None = None


class DailyAgentSettings(AgentModelOptions):
    model_config = ConfigDict(extra="forbid")
    instruction: Text | None = None
    model: AgentModelId | None = None
    reasoning: Reasoning | None = None
    skill_ids: list[str] | None = Field(default=None, max_length=32)


class AgentSettings(AgentModelOptions):
    instruction: Text | None = None
    tool_ids: list[str] | None = Field(default=None, max_length=32)
    model: AgentModelId | None = None
    reasoning: Reasoning | None = None
    subagents_enabled: bool | None = None
    skill_ids: list[str] | None = Field(default=None, max_length=32)
    mcp_ids: list[str] | None = Field(default=None, max_length=32)
    file_read_roots: list[FileRoot] | None = Field(default=None, max_length=32)
    file_write_roots: list[FileRoot] | None = Field(default=None, max_length=32)

    @field_validator("file_read_roots", "file_write_roots")
    @classmethod
    def validate_file_roots(cls, values: list[str] | None) -> list[str] | None:
        return _file_roots(values)


class CreateAgent(AgentModelOptions):
    tool_ids: list[str] = Field(default_factory=list, max_length=32)
    name: Name
    role: Name
    instruction: Text
    model: AgentModelId = ""
    reasoning: Reasoning = "default"
    subagents_enabled: bool = True
    skill_ids: list[str] = Field(default_factory=list, max_length=32)
    mcp_ids: list[str] = Field(default_factory=list, max_length=32)
    file_read_roots: list[FileRoot] | None = Field(default=None, max_length=32)
    file_write_roots: list[FileRoot] | None = Field(default=None, max_length=32)

    @field_validator("file_read_roots", "file_write_roots")
    @classmethod
    def validate_file_roots(cls, values: list[str] | None) -> list[str] | None:
        return _file_roots(values)


class CreateCombination(BaseModel):
    name: Name
    agent_ids: list[str] = Field(min_length=1, max_length=32)


class UpdateCombination(BaseModel):
    agent_ids: list[str] = Field(min_length=1, max_length=32)


def agent_changes(data: AgentModelOptions) -> dict:
    resettable = {"file_read_roots", "file_write_roots", *AGENT_MODEL_OPTION_FIELDS}
    return {
        key: value for key, value in data.model_dump(exclude_unset=True).items()
        if value is not None or key in resettable
    }


def validate_plugins(values: dict, *, agent_id: str | None = None, plugins: dict = PLUGINS) -> dict:
    for key, kind in (("skill_ids", "skill"), ("mcp_ids", "mcp"), ("tool_ids", "tool")):
        if key in values:
            ids = list(dict.fromkeys(values[key]))
            if any(plugin not in plugins or plugins[plugin]["kind"] != kind for plugin in ids):
                raise HTTPException(status_code=422, detail="配置中含有无效的插件")
            values[key] = ids
    if agent_id != "orchestrator":
        tools = set(values.get("tool_ids", ()))
        if "start_project_room" in tools:
            raise HTTPException(status_code=422, detail="发起推演室工具仅由项目调度 Agent 使用")
        if tools.intersection(set(ORCHESTRATOR_TOOLS) - {"start_project_room"}):
            raise HTTPException(status_code=422, detail="委派工具由项目调度 Agent 使用")
    return values
