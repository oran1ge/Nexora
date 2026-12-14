import asyncio
from hashlib import sha256
import json

import aiosqlite
import pytest
from langchain.tools import ToolRuntime

from nexora_demo.catalog import Catalog, normalize_agent, preset
from nexora_demo.project_tools import AgentRunContext, build_project_tools, queued_room_request
from nexora_demo.rooms import RoomError, RoomService
from nexora_demo.scheduler import room_launch_allowed
from nexora_demo.studio_api import TemporaryRoomParticipant, open_from_job, request_from_job
from nexora_demo.store import ChatStore, timestamp


class FakeJobs:
    def __init__(self):
        self.sequence = 0

    def register(self, _kind, _handler, _failure):
        return None

    async def add(self, _kind, _project_id, _subject_id, _payload):
        self.sequence += 1
        return f"room-job-{self.sequence}"


async def running_job(store, agent_id):
    session = await store.create_session("nexora", agent_id)
    job_id = await store.enqueue(session["id"], "测试项目任务")
    await store.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job_id,))
    return session, job_id


async def add_artifact(store, artifact_id, name, content):
    await store.execute(
        """INSERT INTO artifacts (id, project_id, agent_id, name, kind, content, size, created_at)
           VALUES (?, 'nexora', 'developer', ?, 'markdown', ?, ?, ?)""",
        (artifact_id, name, content, len(content.encode("utf-8")), timestamp()),
    )


def test_room_launch_capabilities_are_role_scoped(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "room-launch.sqlite3", isolation_level=None)
        connection.row_factory = aiosqlite.Row
        try:
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()

            orchestrator = await catalog.agent("nexora", "orchestrator")
            developer = await catalog.agent("nexora", "developer")
            assert "room-launch" in orchestrator["skill_ids"]
            assert "start_project_room" in orchestrator["tool_ids"]
            assert "request_project_room" in developer["tool_ids"]

            orchestrator_tools = {
                item.name for item in build_project_tools(
                    store, orchestrator, tmp_path, allow_delegation=True, allow_room_open=True,
                )
            }
            developer_tools = {
                item.name for item in build_project_tools(
                    store, developer, tmp_path, allow_delegation=False, allow_room_open=True,
                )
            }
            assert {"read_agent_skill", "start_project_room"} <= orchestrator_tools
            assert "request_project_room" in developer_tools
            assert "start_project_room" not in developer_tools
            assert "request_project_room" not in orchestrator_tools
            room_only_tools = {
                item.name for item in build_project_tools(
                    store, {**orchestrator, "tool_ids": ["start_project_room"]}, tmp_path,
                    allow_delegation=False, catalog=catalog,
                )
            }
            assert "list_project_room_skills" in room_only_tools
            closed_tools = {
                item.name for item in build_project_tools(
                    store, orchestrator, tmp_path, allow_delegation=True, allow_room_open=False,
                )
            }
            assert "start_project_room" not in closed_tools
        finally:
            await connection.close()

    asyncio.run(scenario())


def test_room_launch_migration_runs_after_legacy_tool_upgrade():
    legacy_orchestrator = {
        "id": "orchestrator", "name": "Orchestrator", "role": "项目调度",
        "instruction": "旧配置", "model": "", "reasoning": "default",
        "skill_ids": [], "mcp_ids": [],
        "tool_ids": [
            "project_overview", "list_project_artifacts", "read_project_artifact",
            "delegate_project_agent", "get_project_handoff",
        ],
    }
    upgraded = normalize_agent(legacy_orchestrator)
    assert "room-launch" in upgraded["skill_ids"]
    assert "start_project_room" in upgraded["tool_ids"]
    assert "request_project_room" not in upgraded["tool_ids"]

    legacy_member = {
        **preset("developer", "Developer", "实现", "旧成员", ["implementation"]),
        "tool_ids": ["start_project_room", "project_overview"],
    }
    legacy_member.pop("room_launch_initialized")
    migrated_member = normalize_agent(legacy_member)
    assert "request_project_room" in migrated_member["tool_ids"]
    assert "start_project_room" not in migrated_member["tool_ids"]
    custom_member = normalize_agent({**legacy_member, "id": "custom-editor"})
    assert custom_member["tool_ids"] == ["request_project_room", "project_overview"]

    explicit = {
        **upgraded,
        "skill_ids": [],
        "tool_ids": ["project_overview"],
        "room_launch_initialized": True,
    }
    assert normalize_agent(explicit)["tool_ids"] == ["project_overview"]
    assert normalize_agent(explicit)["skill_ids"] == []


def test_start_room_requires_a_successful_room_launch_skill_read(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "skill-gate.sqlite3", isolation_level=None)
        connection.row_factory = aiosqlite.Row
        try:
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            orchestrator = await catalog.agent("nexora", "orchestrator")
            tools = {
                item.name: item for item in build_project_tools(
                    store, orchestrator, tmp_path, allow_delegation=True, allow_room_open=True,
                )
            }
            opened = []

            async def opener(*args, **kwargs):
                opened.append((args, kwargs))
                return {"room_id": "room-1", "status": "running", "title": args[1], "session_id": "session-1"}

            context = AgentRunContext(
                job_id=1, can_delegate=True, delegate=lambda *args, **kwargs: None,
                handoff_status=lambda *args: None, session_id="session-1",
                open_room=opener, can_open_room=True,
            )
            runtime = ToolRuntime(
                state={}, config={}, stream_writer=lambda _: None, tool_call_id="room",
                store=None, context=context,
            )
            args = {
                "title": "恢复行为", "goal": "确定重试边界",
                "participant_agent_ids": ["reviewer"], "runtime": runtime,
            }
            blocked = json.loads(await tools["start_project_room"].coroutine(**args))
            assert "room-launch" in blocked["error"]
            assert opened == []

            partial_read = tools["read_agent_skill"].func(
                skill_id="room-launch", offset=10_000_000, runtime=runtime,
            )
            assert partial_read.strip() == ""
            still_blocked = json.loads(await tools["start_project_room"].coroutine(**args))
            assert "room-launch" in still_blocked["error"]
            assert opened == []

            content = tools["read_agent_skill"].func(
                skill_id="room-launch", runtime=runtime,
            )
            assert "start_project_room" in content
            receipt = json.loads(await tools["start_project_room"].coroutine(**args))
            assert receipt["room_id"] == "room-1"
            assert opened
        finally:
            await connection.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(("selection", "error"), [
    ({"participant_skill_ids": {"architect": ["architecture"]}}, "未受邀的 Agent architect"),
    ({"participant_skill_ids": {"reviewer": ["architecture"]}}, "尚未启用 Skill architecture"),
    ({"organizer_skill_ids": ["review"]}, "尚未启用 Skill review"),
    ({"participant_skill_ids": {"reviewer": {"review": False}}}, "Skill ID 列表"),
])
def test_room_rejects_invalid_skill_choices(tmp_path, selection, error):
    async def scenario():
        async with aiosqlite.connect(tmp_path / "room-skill-selection.sqlite3", isolation_level=None) as connection:
            connection.row_factory = aiosqlite.Row
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            jobs = FakeJobs()
            rooms = RoomService(store, catalog, jobs, generate=None)
            await rooms.setup()
            _, job_id = await running_job(store, "orchestrator")

            with pytest.raises(RoomError, match=error) as rejected:
                await open_from_job(store, rooms, job_id, "接口审查", "核对风险", ["reviewer"], [], **selection)
            assert rejected.value.status_code == 422
            assert await rooms.list("nexora") == []
            assert jobs.sequence == 0

    asyncio.run(scenario())


def test_explicit_empty_skill_choices_do_not_reuse_a_legacy_dispatch(tmp_path):
    async def scenario():
        async with aiosqlite.connect(tmp_path / "legacy-room-dispatch.sqlite3", isolation_level=None) as connection:
            connection.row_factory = aiosqlite.Row
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            rooms = RoomService(store, catalog, FakeJobs(), generate=None)
            await rooms.setup()
            session, job_id = await running_job(store, "orchestrator")
            legacy_key = sha256(json.dumps({
                "title": "旧版讨论", "goal": "比较 Skill 快照", "participants": ["reviewer"],
                "artifacts": [], "files": [], "materials": [], "requester_session_id": None, "request_id": None,
            }, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
            legacy = await rooms.create(
                "nexora", title="旧版讨论", goal="比较 Skill 快照", participants=[{"agent_id": "reviewer"}],
                origin={"kind": "session", "session_id": session["id"], "job_id": job_id, "dispatch_key": legacy_key},
            )
            args = (store, rooms, job_id, "旧版讨论", "比较 Skill 快照", ["reviewer"], [])
            assert (await open_from_job(*args))["room_id"] == legacy["id"]
            chosen = await open_from_job(*args, participant_skill_ids={"reviewer": []})
            assert chosen["room_id"] != legacy["id"]
            assert (await open_from_job(*args, organizer_skill_ids=[]))["room_id"] == chosen["room_id"]
            assert (await open_from_job(*args))["room_id"] == legacy["id"]

    asyncio.run(scenario())


def test_temporary_room_participant_uses_template_file_permissions(tmp_path):
    async def scenario():
        database = tmp_path / "temporary-room.sqlite3"
        async with aiosqlite.connect(database, isolation_level=None) as connection:
            connection.row_factory = aiosqlite.Row
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            await catalog.add_agent("nexora", "character-actor")
            await catalog.configure_template("character-actor", {"tool_ids": []})
            rooms = RoomService(store, catalog, FakeJobs(), generate=None)
            await rooms.setup()
            _, job_id = await running_job(store, "orchestrator")

            with pytest.raises(RoomError, match="character-actor 未启用读取项目文件") as rejected:
                await open_from_job(
                    store, rooms, job_id, "场景排演", "推演本场对话", ["character-actor"], [],
                    database=database, file_paths=["scene.md"], temporary_participants=[
                        TemporaryRoomParticipant(template_id="character-actor", name="顾舟", instruction="正在等船。"),
                    ],
                )
            assert rejected.value.status_code == 403
            assert await rooms.list("nexora") == []

    asyncio.run(scenario())


def test_temporary_instruction_sources_are_checked_for_the_receiving_template(tmp_path):
    async def scenario():
        database = tmp_path / "private-instructions.sqlite3"
        (tmp_path / "profiles").mkdir()
        (tmp_path / "profiles" / "actor.md").write_text("顾舟知道信的位置。", encoding="utf-8")
        async with aiosqlite.connect(database, isolation_level=None) as connection:
            connection.row_factory = aiosqlite.Row
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            await store.execute("UPDATE projects SET workspace_path = ? WHERE id = 'nexora'", (str(tmp_path),))
            await catalog.configure("nexora", "reviewer", {"file_read_roots": ["scenes"]})
            await catalog.configure_template("character-actor", {"file_read_roots": ["scenes"]})
            rooms = RoomService(store, catalog, FakeJobs(), generate=None)
            await rooms.setup()
            _, job_id = await running_job(store, "orchestrator")
            args = (store, rooms, job_id, "场景排演", "推演本场对话", ["reviewer"], [])
            options = {"temporary_participants": [TemporaryRoomParticipant(
                template_id="character-actor", name="顾舟", instruction="顾舟知道信的位置。",
                instruction_paths=["profiles/actor.md"],
            )]}

            with pytest.raises(RoomError, match="不能读取材料「profiles/actor.md」") as denied:
                await open_from_job(*args, **options)
            assert denied.value.status_code == 403
            assert await rooms.list("nexora") == []

            await catalog.configure_template("character-actor", {"file_read_roots": ["profiles"]})
            receipt = await open_from_job(*args, **options)
            room = await rooms.get("nexora", receipt["room_id"])
            assert [item["name"] for item in room["participants"]] == ["Reviewer", "顾舟"]
            assert room["materials"] == []

    asyncio.run(scenario())


def test_request_file_material_is_revalidated_against_final_participants(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "final-scope.sqlite3", isolation_level=None)
        connection.row_factory = aiosqlite.Row
        workspace = tmp_path / "workspace"
        (workspace / "chapters").mkdir(parents=True)
        (workspace / "private.md").write_text("请求时可见，最终不可见\n", encoding="utf-8")
        try:
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            await store.execute("UPDATE projects SET workspace_path = ? WHERE id = 'nexora'", (str(workspace),))
            await catalog.configure("nexora", "reviewer", {"file_read_roots": ["chapters"]})
            rooms = RoomService(store, catalog, FakeJobs(), generate=None)
            await rooms.setup()
            requester, requester_job = await running_job(store, "developer")
            coordinator, coordinator_job = await running_job(store, "orchestrator")

            request = await request_from_job(
                store, rooms, requester_job, "读取私稿", "提交给调度",
                [], [], file_paths=["private.md"], database=tmp_path / "native.sqlite3",
            )
            (workspace / "private.md").write_text("后来变化的文件\n", encoding="utf-8")
            repeated = await request_from_job(
                store, rooms, requester_job, "读取私稿", "提交给调度",
                [], [], file_paths=["private.md"], database=tmp_path / "native.sqlite3",
            )
            assert repeated["request_id"] == request["request_id"]
            assert repeated["duplicate"] is True
            stored = await store.one(
                "SELECT materials_json, status FROM room_requests WHERE id = ?",
                (request["request_id"],),
            )
            assert stored["status"] == "queued"
            materials = json.loads(stored["materials_json"])
            assert materials[0]["path"] == "private.md"

            async def opener(*args, **kwargs):
                return await open_from_job(store, rooms, *args, **kwargs, database=tmp_path / "native.sqlite3")

            agent = await catalog.agent("nexora", "orchestrator")
            launch = next(tool for tool in build_project_tools(
                store, agent, workspace, allow_delegation=True, catalog=catalog,
            ) if tool.name == "start_project_room")
            runtime = ToolRuntime(
                state={}, config={}, stream_writer=lambda _: None, tool_call_id="room", store=None,
                context=AgentRunContext(
                    job_id=coordinator_job, can_delegate=True, delegate=lambda *args: None,
                    handoff_status=lambda *args: None, open_room=opener, can_open_room=True,
                    loaded_skills={"room-launch"}, requester_session_id=requester["id"],
                    room_request={"id": request["request_id"], "materials": materials},
                ),
            )
            without_path = [{key: value for key, value in item.items() if key != "path"} for item in materials]
            denied = json.loads(await launch.coroutine(
                title="读取私稿", goal="提交给调度", participant_agent_ids=["reviewer"],
                materials=without_path, runtime=runtime,
            ))
            assert "不能读取材料「private.md」" in denied.get("error", "")
            assert await store.one("SELECT count(*) AS total FROM rooms") == {"total": 0}
            current = await store.one(
                "SELECT status FROM room_requests WHERE id = ?", (request["request_id"],),
            )
            assert current["status"] == "queued"
            assert coordinator["id"] == request["session_id"]
        finally:
            await connection.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("agent_id", ["reviewer", "orchestrator"])
def test_queued_artifact_requires_read_access_at_launch(tmp_path, agent_id):
    async def scenario():
        async with aiosqlite.connect(tmp_path / "artifact-access.sqlite3", isolation_level=None) as connection:
            connection.row_factory = aiosqlite.Row
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            rooms = RoomService(store, catalog, FakeJobs(), generate=None)
            await rooms.setup()
            requester, requester_job = await running_job(store, "developer")
            await add_artifact(store, "pinned", "项目记录", "测试内容")
            request = await request_from_job(
                store, rooms, requester_job, "审阅材料", "核对项目记录", [], ["pinned"],
            )
            stored = await store.one(
                "SELECT scheduler_job_id FROM room_requests WHERE id = ?", (request["request_id"],),
            )
            scheduler_job = stored["scheduler_job_id"]
            await store.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (scheduler_job,))
            agent = await catalog.agent("nexora", agent_id)
            await catalog.configure("nexora", agent_id, {
                "tool_ids": [tool for tool in agent["tool_ids"] if tool != "read_project_artifact"],
            })

            with pytest.raises(RoomError, match="未启用读取项目产物") as denied:
                await open_from_job(
                    store, rooms, scheduler_job, "审阅材料", "核对项目记录", ["reviewer"], [],
                    requester_session_id=requester["id"], request_id=request["request_id"],
                )
            assert denied.value.status_code == 403
            assert await store.one("SELECT count(*) AS total FROM rooms") == {"total": 0}
            assert await store.one(
                "SELECT status, room_id FROM room_requests WHERE id = ?", (request["request_id"],),
            ) == {"status": "queued", "room_id": None}

    asyncio.run(scenario())


def test_queued_room_preserves_long_artifact_and_merges_explicit_ids(tmp_path):
    async def scenario():
        async with aiosqlite.connect(tmp_path / "artifact-launch.sqlite3", isolation_level=None) as connection:
            connection.row_factory = aiosqlite.Row
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            rooms = RoomService(store, catalog, FakeJobs(), generate=None)
            await rooms.setup()
            requester, requester_job = await running_job(store, "developer")
            long_title = "项目记录" * 25
            long_body = "产物正文标记\n" + "文" * 16_000
            await add_artifact(store, "pinned-long", long_title, long_body)
            await add_artifact(store, "pinned-short", "第二份记录", "第二份正文")
            await add_artifact(store, "added-at-launch", "补充记录", "补充正文")
            inline = {"title": "说明", "content": "保留内联材料"}
            request = await request_from_job(
                store, rooms, requester_job, "审阅材料", "核对项目记录", ["reviewer"],
                ["pinned-long", "pinned-short", "pinned-long"], materials=[inline],
            )
            stored = await store.one(
                "SELECT scheduler_job_id FROM room_requests WHERE id = ?",
                (request["request_id"],),
            )
            scheduler_job = stored["scheduler_job_id"]
            job = await store.one("SELECT prompt FROM jobs WHERE id = ?", (scheduler_job,))
            for text in (long_title, "pinned-long", "第二份记录", "pinned-short", inline["content"]):
                assert text in job["prompt"]
            assert "产物正文标记" not in job["prompt"]
            assert "第二份正文" not in job["prompt"]
            refs = await store.one(
                "SELECT artifact_ids_json FROM room_requests WHERE id = ?", (request["request_id"],),
            )
            assert json.loads(refs["artifact_ids_json"]) == ["pinned-long", "pinned-short"]

            queued = await queued_room_request(store, scheduler_job)
            assert queued["materials"] == [{**inline, "source": None, "path": None}]
            await store.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (scheduler_job,))
            receipt = await open_from_job(
                store, rooms, scheduler_job, "审阅材料", "核对项目记录", ["reviewer"],
                ["pinned-short", "added-at-launch"], materials=queued["materials"],
                requester_session_id=requester["id"], request_id=queued["id"],
            )
            opened = await rooms.get("nexora", receipt["room_id"])
            assert [(item["source"], item["title"], item["content"]) for item in opened["materials"]] == [
                (None, inline["title"], inline["content"]),
                ("pinned-long", long_title, long_body),
                ("pinned-short", "第二份记录", "第二份正文"),
                ("added-at-launch", "补充记录", "补充正文"),
            ]

    asyncio.run(scenario())


def test_room_setup_migrates_legacy_requests_with_empty_artifact_ids(tmp_path):
    async def scenario():
        async with aiosqlite.connect(tmp_path / "legacy-request.sqlite3", isolation_level=None) as connection:
            connection.row_factory = aiosqlite.Row
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            rooms = RoomService(store, catalog, FakeJobs(), generate=None)
            await rooms.setup()
            _, requester_job = await running_job(store, "developer")
            inline = {"title": "说明", "content": "历史内联材料"}
            request = await request_from_job(
                store, rooms, requester_job, "审阅材料", "核对项目记录", [], [], materials=[inline],
            )
            columns = await store.all("PRAGMA table_info(room_requests)")
            if any(column["name"] == "artifact_ids_json" for column in columns):
                await store.execute("ALTER TABLE room_requests DROP COLUMN artifact_ids_json")

            await rooms.setup()
            await rooms.setup()
            stored = await store.one(
                "SELECT artifact_ids_json, materials_json, status FROM room_requests WHERE id = ?",
                (request["request_id"],),
            )
            assert json.loads(stored["artifact_ids_json"]) == []
            assert json.loads(stored["materials_json"]) == [{**inline, "source": None, "path": None}]
            assert stored["status"] == "queued"

    asyncio.run(scenario())


def test_room_launch_is_allowed_for_a_valid_summary_turn():
    orchestrator = {"agent_id": "orchestrator"}
    assert room_launch_allowed(orchestrator, {"stage": "chat"}, True, object()) is True
    assert room_launch_allowed(orchestrator, {"stage": "summary"}, True, object()) is True
    assert room_launch_allowed(orchestrator, {"stage": "summary"}, False, object()) is False
    assert room_launch_allowed({"agent_id": "developer"}, {"stage": "chat"}, True, object()) is False


def test_room_request_is_deduplicated_and_uses_an_existing_coordinator(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "request.sqlite3", isolation_level=None)
        connection.row_factory = aiosqlite.Row
        try:
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            rooms = RoomService(store, catalog, FakeJobs(), generate=None)
            await rooms.setup()
            requester, requester_job = await running_job(store, "developer")
            coordinator, coordinator_job = await running_job(store, "orchestrator")
            await store.execute(
                """INSERT INTO collaborations
                   (id, project_id, starter_session_id, orchestrator_session_id, title, request,
                    status, stage, created_at, mode)
                   VALUES ('active-launch', 'nexora', ?, ?, '活跃调度', '测试', 'running',
                           'chat', ?, 'delegated')""",
                (requester["id"], coordinator["id"], timestamp()),
            )
            newer_coordinator, newer_job = await running_job(store, "orchestrator")
            await store.execute("UPDATE jobs SET queue_position = 0 WHERE id = ?", (newer_job,))

            kwargs = {
                "artifact_ids": [],
                "materials": [{"title": "边界", "content": "重试不能重复执行。", "source": "测试输入"}],
            }
            first = await request_from_job(
                store, rooms, requester_job, "重试边界", "确定任务重复时的恢复方式",
                ["architect", "reviewer"], **kwargs,
            )
            second = await request_from_job(
                store, rooms, requester_job, "重试边界", "确定任务重复时的恢复方式",
                ["architect", "reviewer"], **kwargs,
            )
            assert first["session_id"] == coordinator["id"]
            assert first["session_id"] == second["session_id"]
            assert first["request_id"] == second["request_id"]
            assert second["duplicate"] is True
            assert await store.one("SELECT count(*) AS total FROM room_requests") == {"total": 1}
            assert await store.one("SELECT count(*) AS total FROM rooms") == {"total": 0}
            with pytest.raises(RoomError) as member_open:
                await open_from_job(
                    store, rooms, requester_job, "普通成员越权", "不得直接开房",
                    ["reviewer"], [],
                )
            assert member_open.value.status_code == 403
            jobs = await store.all(
                "SELECT id, session_id, prompt FROM jobs WHERE session_id = ? ORDER BY id",
                (coordinator["id"],),
            )
            assert [item["id"] for item in jobs] == [coordinator_job, jobs[1]["id"]]
            assert "read_agent_skill(skill_id='room-launch')" in jobs[-1]["prompt"]
            assert first["request_id"] in jobs[-1]["prompt"]
            assert requester["id"] != coordinator["id"]
            assert newer_coordinator["id"] != first["session_id"]

            opened = await open_from_job(
                store, rooms, coordinator_job, "第一次标题", "第一次目标",
                ["reviewer"], [], requester_session_id=requester["id"],
                request_id=first["request_id"],
            )
            replayed = await open_from_job(
                store, rooms, coordinator_job, "重放的不同标题", "重放的不同目标",
                ["architect"], [], requester_session_id=requester["id"],
                request_id=first["request_id"],
            )
            assert replayed["room_id"] == opened["room_id"]
            with pytest.raises(RoomError, match="开房时的 Skill") as changed_choice:
                await open_from_job(
                    store, rooms, coordinator_job, "再选 Skill", "确定任务重复时的恢复方式",
                    ["reviewer"], [], request_id=first["request_id"],
                    participant_skill_ids={"reviewer": ["review"]},
                )
            assert changed_choice.value.status_code == 409
            assert await store.one("SELECT count(*) AS total FROM rooms") == {"total": 1}
            request = await store.one(
                "SELECT status, room_id FROM room_requests WHERE id = ?", (first["request_id"],),
            )
            assert request == {"status": "opened", "room_id": opened["room_id"]}
        finally:
            await connection.close()

    asyncio.run(scenario())


def test_room_request_creates_a_coordinator_when_the_project_has_none(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "new-coordinator.sqlite3", isolation_level=None)
        connection.row_factory = aiosqlite.Row
        try:
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            rooms = RoomService(store, catalog, FakeJobs(), generate=None)
            await rooms.setup()
            _, requester_job = await running_job(store, "developer")

            request = await request_from_job(
                store, rooms, requester_job, "新建调度", "确认默认分流",
                ["reviewer"], [],
            )
            coordinator = await store.get_session(request["session_id"])
            assert coordinator["project_id"] == "nexora"
            assert coordinator["agent_id"] == "orchestrator"
            assert await store.one(
                """SELECT count(*) AS total FROM jobs
                   WHERE session_id = ? AND status = 'queued'""",
                (coordinator["id"],),
            ) == {"total": 1}
        finally:
            await connection.close()

    asyncio.run(scenario())


def test_open_from_job_captures_files_and_rechecks_source_permission(tmp_path):
    async def scenario():
        connection = await aiosqlite.connect(tmp_path / "open.sqlite3", isolation_level=None)
        connection.row_factory = aiosqlite.Row
        workspace = tmp_path / "workspace"
        workspace.mkdir()
        (workspace / "chapters").mkdir()
        (workspace / "chapters" / "draft.md").write_text("第一版快照\n", encoding="utf-8")
        (workspace / "private.md").write_text("不应外带\n", encoding="utf-8")
        try:
            store = ChatStore(connection)
            await store.setup()
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            await store.execute("UPDATE projects SET workspace_path = ? WHERE id = 'nexora'", (str(workspace),))
            rooms = RoomService(store, catalog, FakeJobs(), generate=None)
            await rooms.setup()
            source, source_job = await running_job(store, "orchestrator")
            await catalog.configure("nexora", "reviewer", {"file_read_roots": ["chapters"]})

            with pytest.raises(RoomError) as material_denied:
                await open_from_job(
                    store, rooms, source_job, "越权材料", "不得读取", ["reviewer"], [],
                    materials=[{"title": "私稿", "content": "不应外带", "path": "private.md"}],
                )
            assert material_denied.value.status_code == 403

            receipt = await open_from_job(
                store, rooms, source_job, "稿件审读", "确认第一版快照",
                ["reviewer"], [], file_paths=["chapters/draft.md"], database=tmp_path / "nexora.sqlite3",
                requester_session_id=source["id"],
            )
            detail = await rooms.get("nexora", receipt["room_id"])
            file_material = next(item for item in detail["materials"] if item["title"] == "chapters/draft.md")
            assert file_material["content"] == "第一版快照\n"
            assert "SHA-256" in file_material["source"]
            assert detail["origin"]["requester_session_id"] == source["id"]
            assert receipt["requester_session_id"] == source["id"]

            orchestrator = await catalog.agent("nexora", "orchestrator")
            await catalog.configure("nexora", "orchestrator", {
                "tool_ids": [
                    tool for tool in orchestrator["tool_ids"] if tool != "read_project_file"
                ],
            })
            _, denied_job = await running_job(store, "orchestrator")
            with pytest.raises(RoomError) as denied:
                await open_from_job(
                    store, rooms, denied_job, "越权材料", "不得读取",
                    ["reviewer"], [], file_paths=["draft.md"],
                )
            assert denied.value.status_code == 403
        finally:
            await connection.close()

    asyncio.run(scenario())
