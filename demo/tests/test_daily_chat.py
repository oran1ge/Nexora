import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sqlite3
from threading import Event, Thread
from types import SimpleNamespace
from uuid import uuid4

import aiosqlite
import pytest
from fastapi.testclient import TestClient

from nexora_demo.daily import (
    DAILY_AGENT_ID,
    build_daily_file_tools,
    daily_agent,
    daily_folder,
)
from nexora_demo.store import DAILY_SCOPE, ChatStore


@pytest.fixture
def daily_gateway():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            title_request = any(
                message["role"] == "system" and message["content"].startswith("生成会话标题")
                for message in body["messages"]
            )
            if not title_request:
                requests.append(body)
            user_inputs = [
                message["content"] for message in body["messages"] if message["role"] == "user"
            ]
            current = user_inputs[-1]
            if title_request:
                source = json.loads(current)["source"]
                answer = json.dumps({"title": "会话代号"}) if source == "会话代号是松林。" else ""
            elif current == "上次的会话代号是什么？":
                answer = "松林" if "会话代号是松林。" in user_inputs[:-1] else "这里没有会话代号。"
            elif current == "会话代号是松林。":
                answer = "已记住这次会话的代号。"
            elif current == "怎样组织新 Agent 的系统提示词？":
                if not any(message["role"] == "tool" for message in body["messages"]):
                    self.respond_tool_call_stream(body["model"], "read_agent_skill", {"skill_id": "agent-configuration"})
                    return
                answer = "可以从角色目标、判断条件、权限和交付开始。"
            elif current == "为资料库创建一个发布核对草稿":
                if not any(message["role"] == "tool" for message in body["messages"]):
                    self.respond_tool_call_stream(
                        body["model"],
                        "draft_agent_template",
                        {
                            "name": "发布前核对",
                            "role": "发布核对",
                            "instruction": "核对发布结果并列出已知风险。",
                        },
                    )
                    return
                answer = "已生成资料库草稿，等待你确认。当前尚未保存到资料库。"
            elif current == "把这段说明保存为 notes/brief.md":
                if not any(message["role"] == "tool" for message in body["messages"]):
                    self.respond_tool_call_stream(
                        body["model"],
                        "write_daily_file",
                        {"path": "notes/brief.md", "content": "日常会话文件内容"},
                    )
                    return
                answer = "已写入当前日常会话的文件。"
            else:
                answer = "请继续说明。"

            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for delta, finish_reason in (
                    ({"role": "assistant", "content": answer[:2]}, None),
                    ({"content": answer[2:]}, None),
                    ({}, "stop"),
                ):
                    packet = {
                        "id": "daily-test-completion",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": body["model"],
                        "choices": [{
                            "index": 0,
                            "delta": delta,
                            "finish_reason": finish_reason,
                        }],
                    }
                    self.wfile.write(f"data: {json.dumps(packet)}\n\n".encode())
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                return

            encoded = json.dumps({
                "id": "daily-test-completion",
                "object": "chat.completion",
                "created": 1,
                "model": body["model"],
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": answer},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def respond_tool_call_stream(self, model, name, arguments):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, finish_reason in (
                ({"role": "assistant", "content": "我先整理成待确认草稿。"}, None),
                ({"tool_calls": [{
                    "index": 0,
                    "id": "daily-draft-call",
                    "type": "function",
                    "function": {
                        "name": name,
                        "arguments": json.dumps(arguments, ensure_ascii=False),
                    },
                }]}, None),
                ({}, "tool_calls"),
            ):
                packet = {
                    "id": "daily-draft-completion",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": model,
                    "choices": [{
                        "index": 0,
                        "delta": delta,
                        "finish_reason": finish_reason,
                    }],
                }
                self.wfile.write(f"data: {json.dumps(packet)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", requests
        finally:
            server.shutdown()
            worker.join()


def open_demo(base_url: str, database: Path) -> TestClient:
    from nexora_demo.app import create_app
    from nexora_demo.config import Settings

    settings = Settings(base_url, "test-credential", "deepseek-chat", database)
    return TestClient(create_app(settings))


def test_daily_sessions_use_reserved_scope_and_normalize_publicly(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "store.sqlite3", isolation_level=None)
        connection.row_factory = aiosqlite.Row
        try:
            store = ChatStore(connection)
            await store.setup()
            daily = await store.create_session(None, DAILY_AGENT_ID)
            project = await store.create_session("nexora", "architect")

            raw = await store.one("SELECT project_id FROM sessions WHERE id = ?", (daily["id"],))
            assert raw == {"project_id": DAILY_SCOPE}
            assert daily["project_id"] is None
            assert (await store.get_session(daily["id"]))["project_id"] is None
            assert [item["id"] for item in await store.list_sessions(None)] == [daily["id"]]
            assert [item["id"] for item in await store.list_sessions("nexora")] == [project["id"]]
            assert await store.one("SELECT id FROM projects WHERE id = ?", (DAILY_SCOPE,)) is None
        finally:
            await connection.close()

    asyncio.run(scenario())


def test_daily_agent_has_workspace_shape_and_only_daily_tools():
    agent = daily_agent("deepseek-chat")
    assert agent["id"] == DAILY_AGENT_ID
    assert agent["name"] == "Nexora 助手"
    assert agent["project_id"] is None
    assert agent["model"] == "deepseek-chat"
    assert agent["configured_model"] == ""
    assert agent["reasoning"] == "default"
    assert agent["subagents_enabled"] is False
    assert agent["tool_ids"] == [
        "search_library",
        "read_library_agent",
        "read_library_combination",
        "list_library_options",
        "draft_agent_template",
        "draft_agent_template_update",
        "draft_agent_combination",
        "write_daily_file",
        "read_agent_skill",
    ]
    assert not {
        "project_overview",
        "list_project_artifacts",
        "read_project_artifact",
        "delegate_project_agent",
        "get_project_handoff",
        "execute",
    }.intersection(agent["tool_ids"])
    assert "用户确认后应用" in agent["system_prompt"]
    assert "用户明确要求" in agent["system_prompt"]


def test_daily_file_tools_are_lazy_session_scoped_and_reject_unsafe_paths(tmp_path):
    database = tmp_path / "nexora.sqlite3"
    first_session = str(uuid4())
    second_session = str(uuid4())
    first_root = daily_folder(database, first_session)
    second_root = daily_folder(database, second_session)
    assert not first_root.exists()
    assert not second_root.exists()

    tool = build_daily_file_tools(database)[0]
    assert set(tool.args) == {"path", "content"}
    first_result = tool.func(
        path="notes/first.txt",
        content="first",
        runtime=SimpleNamespace(context=SimpleNamespace(daily_session_id=first_session)),
    )
    second_result = tool.func(
        path="notes/second.txt",
        content="second",
        runtime=SimpleNamespace(context=SimpleNamespace(daily_session_id=second_session)),
    )
    assert json.loads(first_result) == {"path": "notes/first.txt", "bytes": 5}
    assert json.loads(second_result) == {"path": "notes/second.txt", "bytes": 6}
    assert (first_root / "notes/first.txt").read_text(encoding="utf-8") == "first"
    assert (second_root / "notes/second.txt").read_text(encoding="utf-8") == "second"
    assert not (first_root / "notes/second.txt").exists()

    outside = tmp_path / "outside"
    outside.mkdir()
    rejected = tool.func(
        path="../outside/escape.txt",
        content="unsafe",
        runtime=SimpleNamespace(context=SimpleNamespace(daily_session_id=first_session)),
    )
    assert "危险命令已标记" in rejected
    assert not (outside / "escape.txt").exists()

    with pytest.raises(ValueError):
        daily_folder(database, "../unsafe")


def test_daily_folder_rejects_symlink_displacement(tmp_path):
    database = tmp_path / "nexora.sqlite3"
    session_id = str(uuid4())
    daily_root = tmp_path / "daily-chats"
    daily_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (daily_root / session_id).symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError):
        daily_folder(database, session_id)


def test_daily_chat_persists_separately_in_the_workspace(daily_gateway, tmp_path):
    base_url, requests = daily_gateway
    with open_demo(base_url, tmp_path / "daily.sqlite3") as client:
        workspace = client.get("/api/workspace").json()
        assert workspace["daily"]["agent"]["id"] == DAILY_AGENT_ID
        assert workspace["daily"]["agent"]["project_id"] is None
        assert workspace["daily"]["sessions"] == []

        first = client.post("/api/daily/sessions")
        second = client.post("/api/daily/sessions")
        assert first.status_code == second.status_code == 201
        first, second = first.json(), second.json()
        assert first["project_id"] is None and first["agent_id"] == DAILY_AGENT_ID
        assert second["project_id"] is None and second["agent_id"] == DAILY_AGENT_ID

        first_messages = f"/api/sessions/{first['id']}/messages"
        second_messages = f"/api/sessions/{second['id']}/messages"
        remembered = client.post(first_messages, json={"content": "会话代号是松林。"})
        assert remembered.status_code == 200, remembered.text
        assert remembered.json()["session"]["title"] == "会话代号"
        recalled = client.post(first_messages, json={"content": "上次的会话代号是什么？"})
        assert recalled.status_code == 200, recalled.text
        assert recalled.json()["messages"][-1]["content"] == "松林"

        isolated = client.post(second_messages, json={"content": "上次的会话代号是什么？"})
        assert isolated.status_code == 200, isolated.text
        assert isolated.json()["messages"][-1]["content"] == "这里没有会话代号。"

        daily_sessions = client.get("/api/workspace").json()["daily"]["sessions"]
        assert {item["id"] for item in daily_sessions} == {first["id"], second["id"]}
        assert all(item["project_id"] is None for item in daily_sessions)
        assert client.post(
            f"/api/sessions/{first['id']}/collaborations",
            json={"content": "不应启动项目协作"},
        ).status_code == 409

    assert len(requests) == 3
    for body in requests:
        assert body["model"] == "deepseek-chat"
        assert "Nexora 助手" in next(
            message["content"] for message in body["messages"] if message["role"] == "system"
        )
        tool_names = {item["function"]["name"] for item in body.get("tools", [])}
        assert "write_daily_file" in tool_names
        assert {
            "search_library",
            "read_library_agent",
            "read_library_combination",
            "list_library_options",
            "draft_agent_template",
            "draft_agent_template_update",
            "draft_agent_combination",
        }.issubset(tool_names)
        assert not tool_names.intersection({
            "project_overview",
            "list_project_artifacts",
            "read_project_artifact",
            "delegate_project_agent",
            "get_project_handoff",
            "execute",
        })


def test_daily_configuration_applies_to_an_existing_session_and_survives_restart(daily_gateway, tmp_path):
    base_url, requests = daily_gateway
    database = tmp_path / "daily-configuration.sqlite3"
    instruction = "解释概念时从一个工作区里的例子开始。"
    with open_demo(base_url, database) as client:
        daily = client.get("/api/workspace").json()["daily"]["agent"]
        assert daily["skill_ids"] == ["agent-configuration"]
        assert not any(item["id"] == DAILY_AGENT_ID for item in client.get("/api/library").json()["agents"])

        session = client.post("/api/daily/sessions").json()
        message_url = f"/api/sessions/{session['id']}/messages"
        reply = client.post(message_url, json={"content": "怎样组织新 Agent 的系统提示词？"})
        assert reply.status_code == 200, reply.text
        skill_result = next(message["content"] for message in requests[-1]["messages"] if message["role"] == "tool")
        assert "name: agent-configuration" in skill_result
        assert "draft_agent_template_update" in skill_result

        model = client.post("/api/settings/models", json={"provider_id": "workspace", "model_id": "daily-test"})
        assert model.status_code == 201, model.text
        edited = client.patch("/api/daily/agent", json={
            "instruction": instruction, "model": "daily-test", "skill_ids": [], "max_output_tokens": 777,
        })
        assert edited.status_code == 200, edited.text
        assert edited.json()["configured_model"] == "daily-test"
        assert client.patch("/api/daily/agent", json={"tool_ids": ["execute"]}).status_code == 422
        assert client.delete("/api/settings/models/daily-test").status_code == 409

        reply = client.post(message_url, json={"content": "会话代号是松林。"})
        assert reply.status_code == 200, reply.text
        request = requests[-1]
        assert request["model"] == "daily-test"
        assert request["max_completion_tokens"] == 777
        assert any(instruction in message["content"] for message in request["messages"] if message["role"] == "system")
        assert "read_agent_skill" not in {item["function"]["name"] for item in request["tools"]}

    with open_demo(base_url, database) as client:
        daily = client.get("/api/workspace").json()["daily"]["agent"]
        assert daily["instruction"] == instruction
        assert daily["configured_model"] == "daily-test"
        assert daily["max_output_tokens"] == 777
        assert daily["skill_ids"] == []
        reset = client.patch("/api/daily/agent", json={"model": "", "max_output_tokens": None})
        assert reset.status_code == 200, reset.text
        assert reset.json()["model"] == "deepseek-chat"
        assert reset.json().get("max_output_tokens") is None


def test_daily_library_draft_is_staged_without_saving(daily_gateway, tmp_path):
    base_url, requests = daily_gateway
    with open_demo(base_url, tmp_path / "daily-draft.sqlite3") as client:
        session = client.post("/api/daily/sessions").json()
        messages_url = f"/api/sessions/{session['id']}/messages"
        response = client.post(
            messages_url,
            json={"content": "为资料库创建一个发布核对草稿"},
        )
        assert response.status_code == 200, response.text
        reply = response.json()["messages"][-1]
        assert "尚未保存" in reply["content"]
        assert len(reply["library_drafts"]) == 1
        draft = reply["library_drafts"][0]
        assert draft["kind"] == "create_agent"
        assert draft["status"] == "pending"
        assert draft["payload"]["name"] == "发布前核对"

        library = client.get("/api/library").json()
        assert not any(agent["name"] == "发布前核对" for agent in library["agents"])

    assert len(requests) == 2
    assert "draft_agent_template" in {
        item["function"]["name"] for item in requests[0].get("tools", [])
    }


def test_daily_file_tool_uses_the_runtime_session_context(daily_gateway, tmp_path):
    base_url, _ = daily_gateway
    database = tmp_path / "daily-file.sqlite3"
    with open_demo(base_url, database) as client:
        session = client.post("/api/daily/sessions").json()
        folder = daily_folder(database, session["id"])
        assert not folder.exists()

        response = client.post(
            f"/api/sessions/{session['id']}/messages",
            json={"content": "把这段说明保存为 notes/brief.md"},
        )
        assert response.status_code == 200, response.text
        assert response.json()["session"]["folder_available"] is True
        assert (folder / "notes/brief.md").read_text(encoding="utf-8") == "日常会话文件内容"


def test_failed_or_stopped_daily_turns_do_not_persist_drafts(
    daily_gateway, tmp_path, monkeypatch
):
    base_url, _ = daily_gateway
    from nexora_demo.runtime import AgentReplyError, AgentRuntime

    def staged_draft():
        return {
            "id": str(uuid4()),
            "kind": "create_agent",
            "target_agent_id": None,
            "title": "不应保存的草稿",
            "payload": {
                "name": "不应保存",
                "role": "测试",
                "instruction": "这一轮不会成功。",
            },
            "before": None,
            "status": "pending",
        }

    async def fail_after_staging(self, session_id, agent, prompt, *, context, on_update, request):
        context.library_drafts.append(staged_draft())
        raise AgentReplyError("模拟日常回合失败")

    monkeypatch.setattr(AgentRuntime, "generate", fail_after_staging)
    failed_database = tmp_path / "daily-failed.sqlite3"
    with open_demo(base_url, failed_database) as client:
        session = client.post("/api/daily/sessions").json()
        response = client.post(
            f"/api/sessions/{session['id']}/messages",
            json={"content": "创建一个失败草稿"},
        )
        assert response.status_code == 502
        assert "模拟日常回合失败" in response.text

    with sqlite3.connect(failed_database) as connection:
        assert connection.execute("SELECT count(*) FROM library_drafts").fetchone() == (0,)

    staged = Event()

    async def stop_after_staging(self, session_id, agent, prompt, *, context, on_update, request):
        context.library_drafts.append(staged_draft())
        staged.set()
        await asyncio.Future()

    monkeypatch.setattr(AgentRuntime, "generate", stop_after_staging)
    stopped_database = tmp_path / "daily-stopped.sqlite3"
    with open_demo(base_url, stopped_database) as client:
        session = client.post("/api/daily/sessions").json()
        response = client.post(
            f"/api/sessions/{session['id']}/messages",
            json={"content": "创建一个被停止的草稿", "wait": False},
        )
        assert response.status_code == 202
        assert staged.wait(5)
        assert client.post(f"/api/sessions/{session['id']}/stop").json()["stopped"] is True

    with sqlite3.connect(stopped_database) as connection:
        assert connection.execute("SELECT count(*) FROM library_drafts").fetchone() == (0,)
