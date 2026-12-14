from dataclasses import dataclass, field
import os
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values

from .local_shell import DEFAULT_BASH_LOCALE, DEFAULT_BASH_PATH
from .mcp_connections import BUILTIN_MCP_CONNECTIONS, McpConnection, load_mcp_connections


DEMO_DIRECTORY = Path(__file__).resolve().parent.parent
LOCAL_API_KEY = "nexora-local"


@dataclass(frozen=True)
class Settings:
    base_url: str
    api_key: str = field(repr=False)
    model: str
    database: Path
    mcp_connections: tuple[McpConnection, ...] = BUILTIN_MCP_CONNECTIONS
    local_skill_roots: tuple[Path, ...] = ()
    shell_path: str = DEFAULT_BASH_PATH
    shell_locale: str = DEFAULT_BASH_LOCALE
    context_experiment: str = "E"
    document_context: str = "progressive"
    handoff_context: str = "progressive"

    @classmethod
    def load(cls) -> "Settings":
        file_settings = dotenv_values(DEMO_DIRECTORY / ".env")
        base_url = (os.getenv("NEXORA_BASE_URL") or file_settings.get("NEXORA_BASE_URL") or "").strip().rstrip("/")
        model = (os.getenv("NEXORA_MODEL") or file_settings.get("NEXORA_MODEL") or "").strip()
        api_key = os.getenv("NEXORA_API_KEY") or file_settings.get("NEXORA_API_KEY") or ""
        database = os.getenv("NEXORA_DATABASE") or file_settings.get("NEXORA_DATABASE") or ".data/nexora.sqlite3"
        mcp_config = os.getenv("NEXORA_MCP_CONFIG") or file_settings.get("NEXORA_MCP_CONFIG")
        skill_dirs = os.getenv("NEXORA_SKILL_DIRS", file_settings.get("NEXORA_SKILL_DIRS"))
        context_experiment = (
            os.getenv("NEXORA_CONTEXT_EXPERIMENT") or file_settings.get("NEXORA_CONTEXT_EXPERIMENT") or "E"
        ).strip().upper()
        document_context = _context_mode("NEXORA_DOCUMENT_CONTEXT", file_settings)
        handoff_context = _context_mode("NEXORA_HANDOFF_CONTEXT", file_settings)
        shell_path = (
            os.getenv("NEXORA_BASH_PATH") or file_settings.get("NEXORA_BASH_PATH") or DEFAULT_BASH_PATH
        ).strip()
        shell_locale = (
            os.getenv("NEXORA_BASH_LOCALE") or file_settings.get("NEXORA_BASH_LOCALE") or DEFAULT_BASH_LOCALE
        ).strip()

        if base_url:
            endpoint = urlsplit(base_url)
            if endpoint.scheme not in {"http", "https"} or not endpoint.hostname or endpoint.username or endpoint.password:
                raise ValueError("NEXORA_BASE_URL 必须是有效的模型 API 根地址")
            if not api_key:
                if endpoint.hostname not in {"127.0.0.1", "::1", "localhost"}:
                    raise ValueError("远程模型网关需要配置 NEXORA_API_KEY")
                api_key = LOCAL_API_KEY
        if not shell_path:
            raise ValueError("NEXORA_BASH_PATH 不能为空")
        if not shell_locale:
            raise ValueError("NEXORA_BASH_LOCALE 不能为空")
        if context_experiment not in {"A", "B", "C", "D", "E"}:
            raise ValueError("NEXORA_CONTEXT_EXPERIMENT 必须是 A、B、C、D 或 E")
        if handoff_context == "eager" and context_experiment == "A":
            raise ValueError("eager 会话历史需要启用固定来源引用（B–E）")
        if skill_dirs is None:
            local_skill_roots = tuple(
                parent / folder / "skills"
                for parent in (DEMO_DIRECTORY.parent, Path.home())
                for folder in (".agent", ".agents")
            )
        else:
            local_skill_roots = tuple(
                DEMO_DIRECTORY / Path(directory.strip()).expanduser()
                for directory in skill_dirs.split(os.pathsep) if directory.strip()
            )
        return cls(
            base_url=base_url, api_key=api_key, model=model, database=DEMO_DIRECTORY / database,
            mcp_connections=(
                load_mcp_connections(DEMO_DIRECTORY / Path(mcp_config).expanduser())
                if mcp_config else BUILTIN_MCP_CONNECTIONS
            ),
            local_skill_roots=local_skill_roots,
            shell_path=shell_path,
            shell_locale=shell_locale,
            context_experiment=context_experiment,
            document_context=document_context,
            handoff_context=handoff_context,
        )


def _context_mode(name: str, file_settings) -> str:
    mode = (os.getenv(name) or file_settings.get(name) or "progressive").strip().lower()
    if mode not in {"progressive", "eager"}:
        raise ValueError(f"{name} 必须是 progressive 或 eager")
    return mode
