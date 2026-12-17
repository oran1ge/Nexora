import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlsplit

from httpx2 import AsyncClient
from langchain.tools import tool
from langchain_core.tools import ToolException
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import TextContent
from pydantic import BaseModel, ConfigDict, StringConstraints, TypeAdapter, field_validator


MCP_TOOL_LABELS = {"list_mcp_tools": "查看 MCP 工具", "call_mcp_tool": "调用 MCP 工具"}
MCP_TIMEOUT_SECONDS = 20
MCP_RESULT_LIMIT = 12_000


class McpConnection(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    id: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,62}$")]
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
    description: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    url: str
    source_url: str | None = None
    bearer_token_env: Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")] | None = None

    @field_validator("url", "source_url")
    @classmethod
    def validate_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        endpoint = urlsplit(value)
        if (
            endpoint.scheme not in {"https", "http"} or not endpoint.hostname
            or endpoint.username is not None or endpoint.password is not None or endpoint.fragment
        ):
            raise ValueError("MCP 地址必须是有效的 HTTP 或 HTTPS URL")
        return value

    def plugin(self) -> dict:
        result = {"id": self.id, "kind": "mcp", "name": self.name, "description": self.description}
        if self.source_url:
            result["source_url"] = self.source_url
        return result


BUILTIN_MCP_CONNECTIONS = (
    McpConnection(
        id="openai-developer-docs", name="OpenAI 开发者文档",
        description="搜索和读取 OpenAI 官方开发者文档及 API 参考。",
        url="https://developers.openai.com/mcp",
        source_url="https://developers.openai.com/learn/docs-mcp",
    ),
    McpConnection(
        id="cloudflare-agents-docs", name="Cloudflare Agents 文档",
        description="搜索 Cloudflare Agents SDK 官方文档。",
        url="https://agents.cloudflare.com/mcp",
        source_url="https://developers.cloudflare.com/agents/model-context-protocol/cloudflare/servers-for-cloudflare/",
    ),
    McpConnection(
        id="context7", name="Context7",
        description="按库和版本查找开发文档与用法示例。",
        url="https://mcp.context7.com/mcp",
        source_url="https://context7.com/docs/resources/all-clients",
    ),
)


def load_mcp_connections(path: Path) -> tuple[McpConnection, ...]:
    try:
        configured = TypeAdapter(list[McpConnection]).validate_json(path.read_bytes())
    except (OSError, ValueError):
        raise ValueError(f"无法读取 MCP 配置 {path}，请检查文件和连接字段。") from None
    return (*BUILTIN_MCP_CONNECTIONS, *configured)


@asynccontextmanager
async def mcp_client(connection: McpConnection) -> AsyncIterator[Client]:
    headers = {}
    if connection.bearer_token_env:
        token = os.getenv(connection.bearer_token_env, "").strip()
        if not token:
            raise ToolException(f"{connection.name} 缺少环境变量 {connection.bearer_token_env} 中的凭据。")
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with (
            asyncio.timeout(MCP_TIMEOUT_SECONDS),
            AsyncClient(headers=headers, timeout=MCP_TIMEOUT_SECONDS) as http,
            Client(streamable_http_client(connection.url, http_client=http)) as client,
        ):
            yield client
    except TimeoutError as error:
        raise ToolException(f"{connection.name} 响应超时。") from error
    except Exception as error:
        raise ToolException(f"{connection.name} 请求失败。请检查连接、凭据及工具参数。") from error


def build_mcp_tools(connections: list[McpConnection]) -> list:
    if not connections:
        return []
    enabled = {connection.id: connection for connection in connections}

    def get_connection(server_id: str) -> McpConnection:
        connection = enabled.get(server_id)
        if connection is None:
            raise ToolException("此 Agent 未启用指定的 MCP 服务。")
        return connection

    @tool(parse_docstring=True)
    async def list_mcp_tools(server_id: str = "", cursor: str | None = None) -> str:
        """List enabled MCP servers or discover a server's tools. A tool page contains names, descriptions,
        and `input_schema` for use with `call_mcp_tool`.

        Args:
            server_id: Exact enabled server ID. Omit or pass an empty string to list servers.
            cursor: Opaque `next_cursor` from the previous tool page for the same server. Omit for the first page.
        """
        if not server_id:
            servers = [connection.plugin() for connection in enabled.values()]
            return json.dumps({"servers": servers}, ensure_ascii=False)
        async with mcp_client(get_connection(server_id)) as client:
            page = await client.list_tools(cursor=cursor)
        return json.dumps({
            "tools": [
                {"name": item.name, "description": item.description, "input_schema": item.input_schema}
                for item in page.tools
            ],
            "next_cursor": page.next_cursor,
        }, ensure_ascii=False)

    @tool(parse_docstring=True)
    async def call_mcp_tool(server_id: str, tool_name: str, arguments: dict[str, Any] | None = None) -> str:
        """Send arguments to an enabled MCP server and run the action described by its tool.

        Returns text or JSON, with a truncation marker after 12,000 characters. Remote failures and timeouts
        surface as tool errors. Consult the discovered tool schema when correcting an argument error.

        Args:
            server_id: Exact enabled MCP server ID from `list_mcp_tools`.
            tool_name: Exact tool name returned by `list_mcp_tools` for that server.
            arguments: JSON object that matches the discovered `input_schema`. Omit for a tool with no inputs.
        """
        async with mcp_client(get_connection(server_id)) as client:
            result = await client.call_tool(tool_name, arguments)
        output = "\n\n".join(block.text for block in result.content if isinstance(block, TextContent))
        if not output and result.structured_content is not None:
            output = json.dumps(result.structured_content, ensure_ascii=False)
        if result.is_error:
            raise ToolException(output[:1_000] or "MCP 工具执行失败。")
        if not output:
            return "MCP 工具未返回文本或结构化内容。"
        if len(output) > MCP_RESULT_LIMIT:
            return output[:MCP_RESULT_LIMIT] + "\n\n[MCP 输出已截断]"
        return output

    list_mcp_tools.description += " Enabled MCP servers: " + ", ".join(enabled)
    list_mcp_tools.handle_tool_error = True
    call_mcp_tool.handle_tool_error = True
    return [list_mcp_tools, call_mcp_tool]
