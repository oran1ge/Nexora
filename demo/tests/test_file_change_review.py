import importlib.util
import asyncio
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import aiosqlite
import pytest
from fastapi.testclient import TestClient

from nexora_demo.file_changes import MAX_SUMMARY_FILES, FileChangeCapture, compute_changes
from nexora_demo.project_files import build_project_file_tools
from nexora_demo.store import ChatStore


def file_tools_for(workspace):
    return {tool.name: tool for tool in build_project_file_tools(workspace)}


def call_file_tool(tool, **args):
    return tool.invoke({
        "type": "tool_call",
        "name": tool.name,
        "id": tool.name,
        "args": args,
    })


def open_demo(base_url, database, model="trae-cn/test-model"):
    assert importlib.util.find_spec("nexora_demo"), "Demo 应提供可启动的 FastAPI 应用"
    from nexora_demo.app import create_app
    from nexora_demo.config import Settings

    settings = Settings(
        base_url=base_url,
        api_key="test-credential",
        model=model,
        database=database,
    )
    return TestClient(create_app(settings))


def start_session(client, agent_id):
    response = client.post("/api/sessions", json={"agent_id": agent_id})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def send(client, session_id, content):
    return client.post(f"/api/sessions/{session_id}/messages", json={"content": content})


@pytest.fixture
def file_gateway():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append((self.path, self.headers.get("Authorization"), body))
            if not body.get("stream"):
                self.send_error(503)
                return
            tool_messages = [message for message in body["messages"] if message["role"] == "tool"]
            if any(message.get("content") == "删除项目测试文件" for message in body["messages"]):
                if not tool_messages:
                    self.respond_tool_call(body["model"], "delete_project_file", {"path": "notes/obsolete.md"})
                else:
                    result = json.loads(tool_messages[-1]["content"])
                    assert result == {"path": "notes/obsolete.md", "deleted": True}
                    self.respond_final(body["model"], "已删除 notes/obsolete.md。")
                return
            if not tool_messages:
                names = {item["function"]["name"] for item in body.get("tools", [])}
                assert "write_project_file" in names
                self.respond_tool_call(body["model"], "write_project_file", {
                    "path": "notes/hello.md",
                    "content": "# 你好\n\n第一行\n第二行\n",
                })
                return
            result = json.loads(tool_messages[-1]["content"])
            assert result["path"] == "notes/hello.md"
            self.respond_final(body["model"], "已写入 notes/hello.md。")

        def respond_tool_call(self, model, name, args):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, finish in (
                ({"role": "assistant", "content": "我先写入文件。"}, None),
                ({"tool_calls": [{
                    "index": 0, "id": "file-call-1", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                }]}, None),
                ({}, "tool_calls"),
            ):
                packet = {
                    "id": "file-change-completion",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                }
                self.wfile.write(f"data: {json.dumps(packet, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def respond_final(self, model, answer):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, finish in (
                ({"role": "assistant", "content": answer[:3]}, None),
                ({"content": answer[3:]}, None),
                ({}, "stop"),
            ):
                packet = {
                    "id": "file-change-completion",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                }
                self.wfile.write(f"data: {json.dumps(packet, ensure_ascii=False)}\n\n".encode())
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


def test_turn_file_changes_are_recorded_and_isolated(file_gateway, tmp_path):
    base_url, requests = file_gateway
    database = tmp_path / "nexora.sqlite3"
    workspace = tmp_path / "workspace"
    workspace.mkdir()

    with open_demo(base_url, database) as client:
        configured = client.patch("/api/projects/nexora", json={"workspace_path": str(workspace)})
        assert configured.status_code == 200, configured.text

        first = start_session(client, "developer")
        response = send(client, first, "写入项目文件")
        assert response.status_code == 200, response.text
        assistant = response.json()["messages"][-1]
        assert assistant["role"] == "assistant"
        assert assistant["content"] == "已写入 notes/hello.md。"

        change = assistant["file_changes"]
        assert change["job_id"]
        assert change["files"] == [{
            "path": "notes/hello.md",
            "status": "added",
            "additions": 4,
            "deletions": 0,
        }]
        assert change["totals"] == {"files": 1, "additions": 4, "deletions": 0}
        assert (workspace / "notes" / "hello.md").read_text(encoding="utf-8") == "# 你好\n\n第一行\n第二行\n"

        job_id = change["job_id"]
        diff = client.get(
            f"/api/sessions/{first}/changes/{job_id}",
            params={"path": "notes/hello.md"},
        )
        assert diff.status_code == 200, diff.text
        payload = diff.json()
        assert payload["path"] == "notes/hello.md"
        assert "+第一行" in payload["patch"]

        second = start_session(client, "reviewer")
        assert client.get(
            f"/api/sessions/{second}/changes/{job_id}",
            params={"path": "notes/hello.md"},
        ).status_code == 404
        assert client.get(
            f"/api/sessions/{first}/changes/{job_id}",
            params={"path": "notes/missing.md"},
        ).status_code == 404
        assert client.get(
            f"/api/sessions/{first}/changes/{job_id + 999}",
            params={"path": "notes/hello.md"},
        ).status_code == 404

    assert all(path == "/v1/chat/completions" for path, _, _ in requests)
    assert all(auth == "Bearer test-credential" for _, auth, _ in requests)


@pytest.mark.parametrize("with_changes", [False, True], ids=["empty", "truncated"])
def test_turn_file_change_summary_returns_full_totals(tmp_path, with_changes):
    capture = FileChangeCapture()
    if with_changes:
        for index in range(MAX_SUMMARY_FILES):
            capture.record(f"added-{index:03}.txt", None, b"new\n")
        capture.record("omitted-removal.txt", b"one\ntwo\n", None)
        capture.record("omitted-edit.txt", b"old\n", b"new\nsecond\n")
        capture.record("omitted-binary.dat", None, b"previous text\n")
        capture.record("omitted-binary.dat", b"\x00old", b"\x00new")

    with open_demo("http://127.0.0.1:1/v1", tmp_path / "totals.sqlite3") as client:
        session_id = start_session(client, "developer")

        async def save_completed_turn():
            store = client.app.state.store
            async with store.transaction():
                job_id = await store.enqueue(session_id, "检查文件变更统计")
                job = await store.one("SELECT * FROM jobs WHERE id = ?", (job_id,))
                await store.save_turn(job, "已完成", "checkpoint", None)
                await store.save_file_changes(job_id, compute_changes(capture))
                await store.execute("UPDATE jobs SET status = 'completed' WHERE id = ?", (job_id,))
            return job_id

        job_id = client.portal.call(save_completed_turn)
        response = client.get(f"/api/sessions/{session_id}/messages")
        assert response.status_code == 200, response.text
        summary = response.json()["messages"][-1]["file_changes"]
        assert summary["job_id"] == job_id
        assert summary["truncated"] is with_changes
        if with_changes:
            assert [file["path"] for file in summary["files"]] == [
                f"added-{index:03}.txt" for index in range(MAX_SUMMARY_FILES)
            ]
            assert summary["totals"] == {
                "files": MAX_SUMMARY_FILES + 3, "additions": MAX_SUMMARY_FILES + 2, "deletions": 3,
            }
            omitted_diff = client.get(
                f"/api/sessions/{session_id}/changes/{job_id}", params={"path": "omitted-removal.txt"},
            )
            assert omitted_diff.status_code == 200, omitted_diff.text
            assert "-one\n-two\n" in omitted_diff.json()["patch"]
        else:
            assert summary["files"] == []
            assert summary["totals"] == {"files": 0, "additions": 0, "deletions": 0}


def test_enabled_delete_tool_records_a_deleted_file_in_the_session(file_gateway, tmp_path):
    base_url, requests = file_gateway
    workspace = tmp_path / "workspace"
    obsolete = workspace / "notes" / "obsolete.md"
    obsolete.parent.mkdir(parents=True)
    obsolete.write_text("旧版本\n待移除\n", encoding="utf-8")

    with open_demo(base_url, tmp_path / "delete.sqlite3") as client:
        tool = client.get("/api/library/plugins/delete_project_file")
        assert tool.status_code == 200, tool.text
        assert [parameter["name"] for parameter in tool.json()["tool_function"]["parameters"]] == ["path"]
        assert client.patch("/api/projects/nexora", json={"workspace_path": str(workspace)}).status_code == 200
        workspace_data = client.get("/api/workspace").json()
        developer = next(agent for agent in workspace_data["agents"] if agent["id"] == "developer")
        assert "delete_project_file" not in developer["tool_ids"]
        configured = client.patch("/api/projects/nexora/agents/developer", json={
            "tool_ids": [*developer["tool_ids"], "delete_project_file"],
            "file_write_roots": ["notes"],
        })
        assert configured.status_code == 200, configured.text

        session = start_session(client, "developer")
        response = send(client, session, "删除项目测试文件")
        assert response.status_code == 200, response.text
        answer = response.json()["messages"][-1]
        assert not obsolete.exists()
        assert any(activity["label"] == "删除项目文件" and activity["status"] == "completed"
                   for activity in answer["process"]["activities"])
        assert answer["file_changes"]["files"] == [{
            "path": "notes/obsolete.md", "status": "deleted", "additions": 0, "deletions": 2,
        }]
        diff = client.get(
            f"/api/sessions/{session}/changes/{answer['file_changes']['job_id']}",
            params={"path": "notes/obsolete.md"},
        )
        assert diff.status_code == 200, diff.text
        assert "-旧版本\n-待移除" in diff.json()["patch"]

    first_tool_request = next(body for _, _, body in requests if body.get("tools"))
    offered_tools = {item["function"]["name"] for item in first_tool_request["tools"]}
    assert "delete_project_file" in offered_tools


def test_write_can_replace_write_only_file_for_direct_callers(tmp_path):
    path = tmp_path / "write-only.txt"
    path.write_text("secret", encoding="utf-8")
    path.chmod(0o200)
    write = file_tools_for(tmp_path)["write_project_file"]
    message = call_file_tool(write, path="write-only.txt", content="updated")
    assert message.status == "success", message.content
    path.chmod(0o600)
    assert path.read_text(encoding="utf-8") == "updated"


def test_patch_without_final_newline_keeps_lines_separate_and_counts_match():
    capture = FileChangeCapture()
    capture.record("note.txt", b"old", b"new")
    change, = compute_changes(capture)
    assert change.path == "note.txt"
    assert change.additions == 1 and change.deletions == 1
    assert "-old\n" in change.patch and "+new\n" in change.patch
    assert "-old+new" not in change.patch


def test_interleaved_writes_expose_one_summary_file_with_job_patches():
    capture = FileChangeCapture()
    capture.record("f.txt", None, b"a")
    capture.record("f.txt", b"x", b"a\nb")
    changes = compute_changes(capture)
    assert len(changes) == 1
    change = changes[0]
    assert change.path == "f.txt"
    assert change.additions == 3
    assert change.deletions == 1
    assert change.patch.count("+++ f.txt") >= 2


def test_removal_after_an_interleaved_write_reports_the_file_as_deleted():
    capture = FileChangeCapture()
    capture.record("f.txt", None, b"draft\n")
    capture.record("f.txt", b"a different version\n", None)
    change, = compute_changes(capture)
    assert change.status == "deleted"
    assert "-a different version\n" in change.patch


def test_resumed_file_changes_preserve_changes_from_the_paused_attempt():
    paused = FileChangeCapture()
    paused.record("draft.txt", None, b"draft\n")
    paused.record("notes.txt", None, b"notes\n")
    resumed = FileChangeCapture()
    resumed.record("draft.txt", b"draft\n", b"final\n")
    resumed.record("review.txt", None, b"accepted\n")

    changes = compute_changes(resumed, previous=compute_changes(paused))
    assert [change.path for change in changes] == ["draft.txt", "notes.txt", "review.txt"]
    assert "+draft\n" in changes[0].patch and "+final\n" in changes[0].patch


def test_file_tool_schema_excludes_runtime(tmp_path):
    tools = file_tools_for(tmp_path)
    assert set(tools["write_project_file"].args) == {"path", "content"}
    assert set(tools["edit_project_file"].args) == {"path", "old_text", "new_text"}
    assert set(tools["delete_project_file"].args) == {"path"}
    assert "runtime" not in tools["write_project_file"].args
    assert "runtime" not in tools["edit_project_file"].args


def test_failed_hidden_job_file_changes_attach_to_assistant_message(tmp_path):
    async def scenario():
        async with aiosqlite.connect(tmp_path / "store.sqlite3", isolation_level=None) as connection:
            connection.row_factory = aiosqlite.Row
            store = ChatStore(connection)
            await store.setup()
            session = await store.create_session("nexora", "developer")
            job_id = await store.enqueue(
                session["id"], "内部任务", stage="delegated_task", visible=False, report_failure=True,
            )
            await store.execute("UPDATE jobs SET status = 'failed', error = '执行失败' WHERE id = ?", (job_id,))
            capture = FileChangeCapture()
            capture.record("notes/f.md", None, b"x")
            await store.save_file_changes(job_id, compute_changes(capture))

            assistant = next(
                message for message in await store.messages(session["id"])
                if message["role"] == "assistant" and message.get("status") == "failed"
            )
            assert assistant["file_changes"] == {
                "job_id": job_id,
                "files": [{"path": "notes/f.md", "status": "added", "additions": 1, "deletions": 0}],
                "truncated": False,
                "totals": {"files": 1, "additions": 1, "deletions": 0},
            }

    asyncio.run(scenario())


def test_failed_visible_job_file_changes_get_assistant_summary(tmp_path):
    async def scenario():
        async with aiosqlite.connect(tmp_path / "store.sqlite3", isolation_level=None) as connection:
            connection.row_factory = aiosqlite.Row
            store = ChatStore(connection)
            await store.setup()
            session = await store.create_session("nexora", "developer")
            job_id = await store.enqueue(
                session["id"], "用户可见任务", visible=True, report_failure=True,
            )
            await store.execute(
                "UPDATE jobs SET status = 'cancelled', error = '用户停止执行' WHERE id = ?", (job_id,)
            )
            capture = FileChangeCapture()
            capture.record("notes/visible.md", None, b"one\ntwo\n")
            await store.save_file_changes(job_id, compute_changes(capture))

            messages = await store.messages(session["id"])
            user = next(message for message in messages if message["role"] == "user")
            assistant = next(
                message for message in messages
                if message["role"] == "assistant" and "file_changes" in message
            )
            assert user["status"] == "cancelled"
            assert user["error"] == "用户停止执行"
            assert assistant["id"] == f"job-{job_id}-assistant"
            assert assistant["content"] == ""
            assert assistant["file_changes"]["files"] == [{
                "path": "notes/visible.md",
                "status": "added",
                "additions": 2,
                "deletions": 0,
            }]

    asyncio.run(scenario())
