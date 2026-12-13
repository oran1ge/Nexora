import json
from pathlib import Path
from uuid import UUID

from langchain.tools import ToolRuntime, tool

from .local_shell import RISK_MARKER, ShellRisk, write_project_file
from .plugins import CURATED_SKILLS, skill_guidance
from .project_tools import AgentRunContext


DAILY_AGENT_ID = "nexora-daily"
DAILY_LIBRARY_TOOL_IDS = (
    "search_library",
    "read_library_agent",
    "read_library_combination",
    "list_library_options",
    "draft_agent_template",
    "draft_agent_template_update",
    "draft_agent_combination",
)

DAILY_CONFIGURATION_SKILL = "agent-configuration"
DAILY_ROLE_INSTRUCTION = "协助用户讨论和推进工作区里的日常工作，按需求核对资料库并准备可确认的配置草稿。"
DAILY_INSTRUCTIONS = """你是 Nexora 助手，负责工作区的日常会话。用当前会话提供的信息和实际可用的能力推进用户目标。

核对资料库现状时，已知 ID 可以直接读取，位置未知时按名称或用途查找。用户委托创建或更新资料库配置时，用对应工具准备草稿。说明拟变更和理由，用户确认后应用到资料库。依据工具结果报告状态与具体阻塞。

用户明确要求创建或修改会话文件时，用 write_daily_file 在当前日常会话中保存。"""


def daily_agent(default_model: str, settings: dict | None = None, *, skills: dict = CURATED_SKILLS) -> dict:
    settings = settings or {}
    instruction = settings.get("instruction", DAILY_ROLE_INSTRUCTION)
    model = settings.get("model", "")
    enabled_skills = [
        key for key in settings.get("skill_ids", [DAILY_CONFIGURATION_SKILL])
        if skills.get(key, {}).get("kind") == "skill"
    ]
    guidance = skill_guidance(enabled_skills, skills)
    prompt = "\n\n".join(filter(None, (DAILY_INSTRUCTIONS, f"## 工作方式\n{instruction}", guidance)))
    return {
        **settings,
        "id": DAILY_AGENT_ID,
        "name": "Nexora 助手",
        "role": "工作区助手",
        "instruction": instruction,
        "model": model or default_model,
        "configured_model": model,
        "reasoning": settings.get("reasoning", "default"),
        "skill_ids": enabled_skills,
        "mcp_ids": [],
        "tool_ids": [*DAILY_LIBRARY_TOOL_IDS, "write_daily_file", *(["read_agent_skill"] if enabled_skills else [])],
        "subagents_enabled": False,
        "system_prompt": prompt,
        "project_id": None,
    }


def daily_folder(database: Path, session_id: str) -> Path:
    try:
        identifier = UUID(session_id)
    except (TypeError, ValueError, AttributeError) as error:
        raise ValueError("无效的日常会话标识。") from error
    if str(identifier) != session_id:
        raise ValueError("无效的日常会话标识。")

    database_directory = database.parent.resolve()
    daily_root = database_directory / "daily-chats"
    if daily_root.is_symlink():
        raise ValueError("日常会话目录不能是指向其他位置的符号链接。")
    if daily_root.exists() and not daily_root.is_dir():
        raise ValueError("日常会话目录不可用。")

    folder = daily_root / session_id
    if folder.is_symlink():
        raise ValueError("日常会话目录不能是指向其他位置的符号链接。")
    resolved = folder.resolve()
    if resolved.parent != daily_root:
        raise ValueError("日常会话目录超出了工作区。")
    if resolved.exists() and not resolved.is_dir():
        raise ValueError("日常会话目录不可用。")
    return resolved


def build_daily_file_tools(database: Path) -> list:
    @tool(parse_docstring=True)
    def write_daily_file(
        path: str,
        content: str,
        runtime: ToolRuntime[AgentRunContext],
    ) -> str:
        """Create or replace a UTF-8 text file in the current daily session when the user requests a file.

        Returns the saved relative path and its byte count.

        Args:
            path: File path relative to the current daily session, including the filename.
            content: Complete text to save. This replaces any existing content at that path.
        """
        session_id = runtime.context.daily_session_id
        if session_id is None:
            return "当前运行不属于日常会话，无法写入会话文件。"
        try:
            saved = write_project_file(daily_folder(database, session_id), path, content)
        except (ShellRisk, ValueError) as error:
            return f"{RISK_MARKER}。{error}"
        return json.dumps(
            {"path": saved, "bytes": len(content.encode("utf-8"))},
            ensure_ascii=False,
        )

    return [write_daily_file]
