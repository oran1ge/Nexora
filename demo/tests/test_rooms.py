import asyncio
from dataclasses import dataclass, field
import json
import socket
from threading import Event, Thread
from time import monotonic, sleep

import aiosqlite
import httpx
import pytest
import uvicorn

from nexora_demo.app import create_app
from nexora_demo.catalog import Catalog
from nexora_demo.config import Settings
from nexora_demo.rooms import RoomError, RoomService
from nexora_demo.store import ChatStore
from test_chat import gateway as gateway, release_stream as release_stream


@dataclass
class Job:
    id: str
    kind: str
    project_id: str
    subject_id: str
    payload: dict


@dataclass
class FakeJobs:
    records: dict[str, Job] = field(default_factory=dict)
    handlers: dict = field(default_factory=dict)
    failures: dict = field(default_factory=dict)
    cancelled: set[str] = field(default_factory=set)
    failed: set[str] = field(default_factory=set)
    sequence: int = 0

    def register(self, kind, handler, failed):
        self.handlers[kind] = handler
        self.failures[kind] = failed

    async def add(self, kind, project_id, subject_id, payload):
        self.sequence += 1
        job = Job(f"room-job-{self.sequence}", kind, project_id, subject_id, payload)
        self.records[job.id] = job
        return job.id

    async def cancel(self, job_id):
        if job_id is not None:
            self.cancelled.add(job_id)

    async def run_next(self):
        job = next(
            (item for item in self.records.values()
             if item.id not in self.cancelled
             and item.id not in self.failed
             and not hasattr(item, "completed")),
            None,
        )
        assert job is not None
        await self.handlers[job.kind](job)
        job.completed = True
        return job


def test_room_streams_live_turns_and_keeps_finished_process_in_history(gateway, tmp_path):
    model_url, requests = gateway
    invite, participant = Event(), Event()
    requests.room_stream_releases.update(invite=invite, participant=participant)
    settings = Settings(model_url, "test-credential", "trae-cn/test-model", tmp_path / "room-stream.sqlite3")
    server = uvicorn.Server(uvicorn.Config(create_app(settings), log_level="error", timeout_graceful_shutdown=2))

    def wait_for_draft(lines, content, reasoning):
        for line in lines:
            if line.startswith("data:"):
                draft = json.loads(line[5:])
                if draft and draft.get("content") == content:
                    assert draft["status"] == "running"
                    assert draft["process"]["phase"] == "writing"
                    assert draft["process"]["activities"][0]["detail"] == reasoning
                    return draft
        pytest.fail(f"没有收到增量回复 {content!r}")

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 5
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.01)
            assert server.started

            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=4, trust_env=False) as client:
                base = "/api/projects/nexora/rooms"
                created = client.post(base, json={
                    "title": "房间流式测试", "goal": "逐段查看回复", "participants": [{"agent_id": "reviewer"}],
                })
                assert created.status_code == 200, created.text
                room_id = created.json()["id"]
                room_url = f"{base}/{room_id}"
                assert client.get(f"/api/projects/wrong-project/rooms/{room_id}/events").status_code == 404
                with client.stream("GET", room_url + "/events") as stream:
                    assert stream.status_code == 200
                    assert stream.headers["content-type"].startswith("text/event-stream")
                    lines = stream.iter_lines()
                    organizer_draft = wait_for_draft(lines, "@p1", "组织者正在选择参与者。")
                    room = client.get(room_url).json()
                    assert room["active_job_id"] == organizer_draft["job_id"]
                    assert room["active_speaker"] is None
                    assert room["sidebar"] == room["messages"] == []
                    invite.set()

                    participant_draft = wait_for_draft(lines, "参与者", "参与者正在判断。")
                    room = client.get(room_url).json()
                    assert room["active_job_id"] == participant_draft["job_id"]
                    assert room["active_speaker"] == room["participants"][0]["name"]
                    assert room["messages"] == []
                    assert room["sidebar"][0]["job_id"] == organizer_draft["job_id"]
                    participant.set()

                deadline = monotonic() + 4
                while monotonic() < deadline:
                    room = client.get(room_url).json()
                    if room["status"] != "running":
                        break
                    sleep(0.025)
                assert room["status"] == "completed", room
                assert room["summary"] == "推演已完成。"
                assert len(room["messages"]) == 1
                message = room["messages"][0]
                assert message["job_id"] == participant_draft["job_id"]
                assert message["content"] == "参与者给出完整发言。"
                assert message["process"]["phase"] == "completed"
                assert message["process"]["activities"][0]["detail"] == "参与者正在判断。"
                assert room["sidebar"][0]["process"]["activities"][0]["detail"] == "组织者正在选择参与者。"
                assert all(body["stream"] is True and "tools" not in body for _, _, body in requests)
                assert all(
                    "组织者正在选择参与者。" not in body["messages"][-1]["content"]
                    and "参与者正在判断。" not in body["messages"][-1]["content"]
                    for _, _, body in requests
                )
        finally:
            invite.set()
            participant.set()
            server.should_exit = True
            thread.join(timeout=4)


def test_room_runs_with_private_sidebar_and_survives_restart(tmp_path):
    database = tmp_path / "rooms.sqlite3"

    async def scenario():
        connection = await aiosqlite.connect(database, isolation_level=None)
        connection.row_factory = aiosqlite.Row
        store = ChatStore(connection)
        await store.setup()
        catalog = Catalog(store, "test-model")
        await catalog.setup()

        replies = [
            "@p1\n请评估重启时可能丢失哪一轮邀请。",
            "参与者意见：邀请和 active_job_id 必须同事务持久化。",
            "/finish\n## 结论\n邀请持久化并做 active_job_id 比较后再推进。",
        ]
        calls = []

        async def generate(agent, system, prompt, *, on_update):
            calls.append((agent, system, prompt))
            return replies.pop(0)

        jobs = FakeJobs()
        service = RoomService(store, catalog, jobs, generate)
        await service.setup()
        created = await service.create(
            "nexora",
            title="持久化推演",
            goal="确认房间能否在失败后继续",
            participants=[
                {"agent_id": "architect", "name": "架构师"},
                {"agent_id": "reviewer"},
            ],
            materials=[
                {"title": "约束", "content": "不得写参与者会话", "source": "需求"}
            ],
            organizer_model="room-organizer-test",
            origin={"workflow_id": "wf-1", "revision": 3},
        )
        assert created["participants"][0]["id"] == "p1"
        assert created["participants"][0]["name"] == "架构师"
        assert created["materials"][0]["source"] == "需求"
        assert created["origin"] == {"workflow_id": "wf-1", "revision": 3}

        await service.direct("nexora", created["id"], "作者补充：恢复后不要重播结论。")
        assert len(jobs.records) == 1

        await jobs.run_next()
        await jobs.run_next()
        await jobs.run_next()
        detail = await service.get("nexora", created["id"])
        assert detail["status"] == "completed"
        assert detail["summary"].startswith("## 结论")
        assert [message["speaker_id"] for message in detail["messages"]] == ["p1"]
        assert [item["role"] for item in detail["sidebar"]][:3] == [
            "user", "assistant", "assistant"
        ]
        assert detail["active_speaker"] is None
        assert calls[0][0]["model"] == "room-organizer-test"
        assert calls[0][0]["tool_ids"] == []
        assert calls[0][0]["mcp_ids"] == []
        assert calls[0][0]["subagents_enabled"] is False
        assert "输出协议" in calls[0][1]
        assert "作者补充：恢复后不要重播结论。" in calls[0][2]
        assert "技能正文 room-organization" in calls[0][1]
        assert calls[1][0]["tool_ids"] == []
        assert calls[1][0]["mcp_ids"] == []
        assert calls[1][0]["subagents_enabled"] is False
        assert "作者补充：恢复后不要重播结论。" not in calls[1][2]
        assert "技能正文 room-discussion" in calls[1][1]
        assert "技能正文 architecture" in calls[1][1]
        assert await store.one("SELECT count(*) AS count FROM sessions") == {"count": 0}
        assert await store.one("SELECT count(*) AS count FROM jobs") == {"count": 0}
        await connection.close()

        reopened = await aiosqlite.connect(database, isolation_level=None)
        reopened.row_factory = aiosqlite.Row
        try:
            restored_store = ChatStore(reopened)
            await restored_store.setup()
            restored_catalog = Catalog(restored_store, "test-model")
            restored = RoomService(restored_store, restored_catalog, FakeJobs(), generate)
            await restored.setup()
            loaded = await restored.get("nexora", created["id"])
            assert loaded == detail
        finally:
            await reopened.close()

    asyncio.run(scenario())


def test_rooms_are_project_isolated_and_templates_can_repeat(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "isolation.sqlite3", isolation_level=None)
        connection.row_factory = aiosqlite.Row
        store = ChatStore(connection)
        await store.setup()
        catalog = Catalog(store, "test-model")
        await catalog.setup()
        async with store.transaction():
            other = await catalog.create_project(
                "另一个项目", ["reviewer"], project_id="other-project"
            )

        calls = []

        async def generate(agent, system, prompt, *, on_update):
            calls.append((agent, system, prompt))
            return "@p1\n请检查材料。"

        jobs = FakeJobs()
        service = RoomService(store, catalog, jobs, generate)
        await service.setup()
        async with store.transaction():
            room = await service.create_locked(
                "nexora",
                title="模板实例",
                goal="确认隔离",
                participants=[
                    {"agent_id": "architect", "template": True},
                    {
                        "agent_id": "architect",
                        "template": True,
                        "name": "第二架构师",
                    },
                ],
            )
            listed_in_transaction = await service.list_locked("nexora")
            fetched_in_transaction = await service.get_locked("nexora", room["id"])

        assert [item["id"] for item in room["participants"]] == ["p1", "p2"]
        assert [item["agent_id"] for item in room["participants"]] == [
            "architect", "architect"
        ]
        assert room["participants"][1]["name"] == "第二架构师"
        assert room["origin"] is None
        assert listed_in_transaction[0]["id"] == room["id"]
        assert fetched_in_transaction == room
        assert await service.list(other["id"]) == []
        assert await service.get(other["id"], room["id"]) is None
        assert await service.get("missing-project", room["id"]) is None
        await connection.close()

    asyncio.run(scenario())


def test_invalid_directive_pause_and_resume_restore_the_same_invite(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "pause.sqlite3", isolation_level=None)
        connection.row_factory = aiosqlite.Row
        store = ChatStore(connection)
        await store.setup()
        catalog = Catalog(store, "test-model")
        await catalog.setup()
        replies = [
            " @p1\n格式错误的邀请",
            "@p1\n核对重启恢复路径。",
            "参与者：恢复时应重放同一邀请。",
            "/finish\n## 结论\n已恢复同一邀请。",
        ]

        async def generate(agent, system, prompt, *, on_update):
            return replies.pop(0)

        jobs = FakeJobs()
        service = RoomService(store, catalog, jobs, generate)
        await service.setup()
        room = await service.create(
            "nexora",
            title="暂停恢复",
            goal="验证精确恢复",
            participants=[{"agent_id": "reviewer", "name": "审阅者"}],
        )
        first_job = next(iter(jobs.records.values()))
        await jobs.run_next()
        paused = await service.get("nexora", room["id"])
        assert paused["status"] == "paused"
        assert paused["error"].startswith("组织者指令无效")
        assert paused["active_speaker"] is None

        await service.direct("nexora", room["id"], "作者在暂停时补充")
        assert len(jobs.records) == 1
        await service.resume("nexora", room["id"])
        assert len(jobs.records) == 2
        await jobs.run_next()
        invited = await service.get("nexora", room["id"])
        assert invited["active_speaker"] == "审阅者"
        participant_job = jobs.records[f"room-job-3"]

        await service.pause("nexora", room["id"])
        assert participant_job.id in jobs.cancelled
        assert len(jobs.records) == 3
        await service.direct("nexora", room["id"], "作者在第二次暂停时补充")
        assert len(jobs.records) == 3

        resumed = await service.resume("nexora", room["id"])
        assert resumed["active_speaker"] == "审阅者"
        assert len(jobs.records) == 4
        replay = jobs.records["room-job-4"]
        assert replay.payload["participant_id"] == "p1"
        assert replay.payload["guidance"] == "核对重启恢复路径。"
        await jobs.run_next()
        await jobs.run_next()
        completed = await service.get("nexora", room["id"])
        assert completed["status"] == "completed"
        assert completed["error"] is None
        assert first_job.id in jobs.records
        await connection.close()

    asyncio.run(scenario())


def test_stale_job_replay_is_deduplicated_and_finish_callback_runs_once(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "dedupe.sqlite3", isolation_level=None)
        connection.row_factory = aiosqlite.Row
        store = ChatStore(connection)
        await store.setup()
        catalog = Catalog(store, "test-model")
        await catalog.setup()
        replies = [
            "@p1\n提出一条可核查的结论。",
            "参与者：事务内比较 active_job_id。",
            "/finish\n## 结论\n按持久状态继续。",
        ]

        async def generate(agent, system, prompt, *, on_update):
            return replies.pop(0)

        callbacks = []
        jobs = FakeJobs()
        service = RoomService(store, catalog, jobs, generate)
        await service.setup()

        async def on_finish(summary_row):
            current = await service.get_locked(
                summary_row["project_id"], summary_row["id"]
            )
            callbacks.append((summary_row, current))

        service.on_finish = on_finish
        room = await service.create(
            "nexora",
            title="去重",
            goal="确认回调一次",
            participants=[{"agent_id": "developer"}],
            origin={"receipt": "r-9"},
        )
        await jobs.run_next()
        await jobs.run_next()
        await jobs.run_next()
        finish_job = jobs.records["room-job-3"]
        finished = await service.get("nexora", room["id"])
        assert finished["status"] == "completed"
        assert len(finished["messages"]) == 1
        assert len(callbacks) == 1
        callback_row, callback_room = callbacks[0]
        assert set(callback_row) == {"id", "project_id", "origin", "title", "summary"}
        assert callback_row["origin"] == {"receipt": "r-9"}
        assert callback_room["status"] == "completed"

        await jobs.handlers["room-turn"](finish_job)
        await jobs.handlers["room-turn"](jobs.records["room-job-2"])
        repeated = await service.get("nexora", room["id"])
        assert repeated == finished
        assert len(callbacks) == 1
        events = await store.all(
            "SELECT event_type FROM room_events WHERE room_id = ? ORDER BY id",
            (room["id"],),
        )
        assert events == [
            {"event_type": "invite"},
            {"event_type": "participant_reply"},
            {"event_type": "finish"},
        ]
        with pytest.raises(RoomError) as direct_error:
            await service.direct("nexora", room["id"], "结束后补充")
        assert direct_error.value.status_code == 409
        with pytest.raises(RoomError) as pause_error:
            await service.pause("nexora", room["id"])
        assert pause_error.value.status_code == 409
        with pytest.raises(RoomError) as resume_error:
            await service.resume("nexora", room["id"])
        assert resume_error.value.status_code == 409
        await connection.close()

    asyncio.run(scenario())


def test_failed_job_pauses_and_resumes_from_the_same_organizer_phase(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "failure.sqlite3", isolation_level=None)
        connection.row_factory = aiosqlite.Row
        store = ChatStore(connection)
        await store.setup()
        catalog = Catalog(store, "test-model")
        await catalog.setup()
        attempts = 0

        async def generate(agent, system, prompt, *, on_update):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("模型暂时不可用")
            return "/finish\n## 结论\n恢复后完成。"

        jobs = FakeJobs()
        service = RoomService(store, catalog, jobs, generate)
        await service.setup()
        with pytest.raises(RoomError) as missing_project:
            await service.create(
                "missing-project",
                title="不存在",
                goal="失败",
                participants=[{"agent_id": "reviewer"}],
            )
        assert missing_project.value.status_code == 404

        room = await service.create(
            "nexora",
            title="异常恢复",
            goal="验证任务失败可续",
            participants=[{"agent_id": "reviewer"}],
        )
        failed_job = next(iter(jobs.records.values()))
        with pytest.raises(RuntimeError):
            await jobs.handlers["room-turn"](failed_job)
        async with store.transaction():
            await jobs.failures["room-turn"](
                failed_job, RuntimeError("模型暂时不可用")
            )
        jobs.failed.add(failed_job.id)
        async with store.transaction():
            await jobs.failures["room-turn"](
                failed_job, RuntimeError("模型暂时不可用")
            )
        paused = await service.get("nexora", room["id"])
        assert paused["status"] == "paused"
        assert paused["error"] == "模型暂时不可用"
        assert paused["active_speaker"] is None

        resumed = await service.resume("nexora", room["id"])
        assert resumed["status"] == "running"
        assert resumed["error"] is None
        await jobs.run_next()
        completed = await service.get("nexora", room["id"])
        assert completed["status"] == "completed"
        assert completed["summary"] == "## 结论\n恢复后完成。"
        await connection.close()

    asyncio.run(scenario())


def test_direct_to_idle_room_only_records_until_explicit_resume(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "idle.sqlite3", isolation_level=None)
        connection.row_factory = aiosqlite.Row
        store = ChatStore(connection)
        await store.setup()
        catalog = Catalog(store, "test-model")
        await catalog.setup()
        replies = [
            "@p1\n请回应作者补充。",
            "参与者：已读取补充。",
            "/finish\n## 结论\n空闲输入由 resume 推进。",
        ]

        async def generate(agent, system, prompt, *, on_update):
            return replies.pop(0)

        jobs = FakeJobs()
        service = RoomService(store, catalog, jobs, generate)
        await service.setup()
        room = await service.create(
            "nexora",
            title="空闲补充",
            goal="避免并发连派",
            participants=[{"agent_id": "reviewer"}],
        )
        await store.execute(
            """UPDATE rooms SET active_job_id = NULL, status = 'running',
               phase = 'organizer' WHERE id = ?""",
            (room["id"],),
        )
        next(iter(jobs.records.values())).completed = True
        before = len(jobs.records)
        recorded = await service.direct("nexora", room["id"], "空闲时只记录")
        assert len(jobs.records) == before
        assert recorded["sidebar"][-1]["content"] == "空闲时只记录"
        resumed = await service.resume("nexora", room["id"])
        assert resumed["status"] == "running"
        assert len(jobs.records) == before + 1
        await jobs.run_next()
        await jobs.run_next()
        await jobs.run_next()
        assert (await service.get("nexora", room["id"]))["status"] == "completed"
        await connection.close()

    asyncio.run(scenario())
