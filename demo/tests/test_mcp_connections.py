import asyncio
import json

from fastapi.testclient import TestClient
from httpx2 import ASGITransport, AsyncClient
from mcp.server import MCPServer
from starlette.responses import Response

from nexora_demo import mcp_connections
from nexora_demo.app import create_app
from nexora_demo.config import Settings


def test_custom_mcp_configuration_preserves_credentials_and_calls_discovered_tool(tmp_path, monkeypatch):
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps([{
        "id": "topic-docs",
        "name": "专题文档",
        "description": "查询专题文档。",
        "url": "http://127.0.0.1:8001/mcp",
        "bearer_token_env": "NEXORA_TEST_MCP_TOKEN",
    }]), encoding="utf-8")
    monkeypatch.setenv("NEXORA_MCP_CONFIG", str(config))
    monkeypatch.setenv("NEXORA_TEST_MCP_TOKEN", "private-fixture")
    monkeypatch.setenv("NEXORA_BASE_URL", "http://127.0.0.1:1/v1")
    monkeypatch.setenv("NEXORA_DATABASE", str(tmp_path / "demo.sqlite3"))
    settings = Settings.load()

    with TestClient(create_app(settings)) as client:
        plugin = client.get("/api/library/plugins/topic-docs").json()
        assert plugin == {"id": "topic-docs", "name": "专题文档", "description": "查询专题文档。", "kind": "mcp"}
        url = "/api/projects/nexora/agents/architect"
        configured = client.patch(url, json={"mcp_ids": ["topic-docs"]})
        assert configured.status_code == 200
        assert configured.json()["mcp_ids"] == ["topic-docs"]

    server = MCPServer("topic-docs")

    @server.tool()
    def read_topic(topic: str) -> str:
        """Read a topic from the test documentation."""
        return f"专题笔记：{topic}"

    application = server.streamable_http_app(stateless_http=True, json_response=True)

    async def authenticated(scope, receive, send):
        if dict(scope.get("headers", [])).get(b"authorization") != b"Bearer private-fixture":
            await Response(status_code=401)(scope, receive, send)
            return
        await application(scope, receive, send)

    monkeypatch.setattr(
        mcp_connections, "AsyncClient", lambda **kwargs: AsyncClient(transport=ASGITransport(authenticated), **kwargs),
    )
    connections = [connection for connection in settings.mcp_connections if connection.id == "topic-docs"]
    list_tools, call_tool = mcp_connections.build_mcp_tools(connections)

    async def run_tools():
        async with application.router.lifespan_context(application):
            reply = await list_tools.ainvoke({
                "type": "tool_call", "name": "list_mcp_tools", "id": "listed",
                "args": {"server_id": "topic-docs"},
            })
            assert reply.status == "success", reply.content
            listed = json.loads(reply.content)
            assert [item["name"] for item in listed["tools"]] == ["read_topic"]
            assert listed["tools"][0]["input_schema"]["required"] == ["topic"]
            assert await call_tool.ainvoke({
                "server_id": "topic-docs", "tool_name": "read_topic", "arguments": {"topic": "协作"},
            }) == "专题笔记：协作"

            rejected = await list_tools.ainvoke({
                "type": "tool_call", "name": "list_mcp_tools", "id": "unselected",
                "args": {"server_id": "openai-developer-docs"},
            })
            assert rejected.status == "error"

    asyncio.run(run_tools())
