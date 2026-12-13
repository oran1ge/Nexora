import asyncio
from uuid import uuid4

import aiosqlite
import pytest

from nexora_demo.catalog import Catalog
from nexora_demo.collaboration_plan import TodoChange, update_plan
from nexora_demo.delegation import DelegationRejected
from nexora_demo.scheduler import Scheduler, WorkflowConflict
from nexora_demo.store import ChatStore, timestamp
from test_collaboration_plan import open_store
from test_chat import gateway, open_demo, release_stream, start_session, wait_workspace
from test_curated_capabilities import insert_artifact


async def make_scheduler(store: ChatStore) -> Scheduler:
    catalog = Catalog(store, "test-model")
    await catalog.setup()
    return Scheduler(store, catalog, None)


def test_delete_api_keeps_project_handoffs_artifacts_and_the_original_transcript(gateway, tmp_path):
    base_url, _ = gateway
    db = tmp_path / "history.sqlite3"
    with open_demo(base_url, db) as client:
        origin = start_session(client, "orchestrator")
        run = client.post(f"/api/sessions/{origin}/collaborations", json={"content": "做一个可打开的博客"})
        assert run.status_code == 202
        before = wait_workspace(client, "nexora", lambda data: any(
            run["status"] == "completed" for run in data["collaborations"]
        ))
        receipt = before["handoffs"][0]
        worker = receipt["target_session_id"]

        async def add_historical_report():
            store = client.app.state.store
            async with store.transaction():
                await insert_artifact(store, "nexora", receipt["collaboration_id"], worker, "old-report", "历史报告")
                await store.execute("""UPDATE turns SET artifact_id = 'old-report'
                    WHERE job_id = (SELECT id FROM jobs WHERE handoff_id = ?)""", (receipt["id"],))

        client.portal.call(add_historical_report)
        before = client.get("/api/workspace").json()
        assert before["handoffs"][0]["result_artifact_id"] == "old-report"
        session_url = f"/api/sessions/{worker}"
        before_messages = client.get(f"{session_url}/messages").json()["messages"]

        deleted = client.delete(session_url)
        assert deleted.status_code == 200 and deleted.json()["deleted_at"]
        assert deleted.json()["last_message_at"] == before_messages[-1]["created_at"]
        assert client.delete(session_url).json() == deleted.json()
        assert client.patch(session_url, json={"title": "不能重命名"}).status_code == 409
        assert client.post(f"{session_url}/messages", json={"content": "不能继续发送"}).status_code == 409
        assert client.get(f"{session_url}/events").status_code == 409
        assert client.get(f"{session_url}/messages").json()["messages"] == before_messages

        workspace = client.get("/api/workspace").json()
        assert [session["id"] for session in workspace["sessions"]] == [origin]
        assert workspace["deleted_sessions"] == [deleted.json()]
        assert workspace["handoffs"] == before["handoffs"]
        assert client.get("/api/artifacts/old-report").json()["content"] == "历史报告"

    with open_demo(base_url, db) as restarted:
        assert restarted.get("/api/workspace").json()["deleted_sessions"] == [deleted.json()]


def test_daily_session_deletion_removes_it_from_the_daily_list(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "daily.sqlite3") as client:
        daily = client.post("/api/daily/sessions").json()
        url = f"/api/sessions/{daily['id']}"
        assert client.delete(url).json()["deleted_at"]
        assert client.get("/api/workspace").json()["daily"]["sessions"] == []
        assert client.get(f"{url}/messages").json()["session"]["deleted_at"]


async def create_collaboration(
    store: ChatStore,
    *,
    project_id: str,
    starter_session_id: str,
    orchestrator_session_id: str | None,
    mode: str = "delegated",
    status: str = "running",
) -> str:
    collaboration_id = str(uuid4())
    await store.execute(
        """INSERT INTO collaborations
           (id, project_id, starter_session_id, orchestrator_session_id, title, request,
            status, stage, created_at, mode)
           VALUES (?, ?, ?, ?, '删除测试', '删除测试', ?, 'coordination', ?, ?)""",
        (
            collaboration_id,
            project_id,
            starter_session_id,
            orchestrator_session_id,
            status,
            timestamp(),
            mode,
        ),
    )
    if orchestrator_session_id:
        await store.execute(
            "INSERT INTO bindings VALUES (?, 'orchestrator', ?)",
            (collaboration_id, orchestrator_session_id),
        )
    return collaboration_id


async def add_handoff(
    store: ChatStore,
    *,
    project_id: str,
    collaboration_id: str,
    source_session_id: str,
    target_session_id: str,
    status: str,
    task: str,
    job_status: str = "queued",
    source_job_id: int | None = None,
) -> tuple[str, int]:
    handoff_id = str(uuid4())
    await store.execute(
        """INSERT INTO handoffs
           (id, project_id, collaboration_id, source_session_id, source_agent_id,
            target_agent_id, target_session_id, stage, status, reason, created_at, source_job_id)
           VALUES (?, ?, ?, ?, 'orchestrator', 'developer', ?, 'delegated_task', ?, ?, ?, ?)""",
        (
            handoff_id,
            project_id,
            collaboration_id,
            source_session_id,
            target_session_id,
            status,
            task,
            timestamp(),
            source_job_id,
        ),
    )
    job_id = await store.enqueue(
        target_session_id,
        task,
        stage="delegated_task",
        visible=False,
        collaboration_id=collaboration_id,
        handoff_id=handoff_id,
        report_failure=True,
    )
    await store.execute("UPDATE jobs SET status = ? WHERE id = ?", (job_status, job_id))
    return handoff_id, job_id


def test_soft_delete_keeps_history_and_returns_the_same_tombstone(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "history.sqlite3") as store:
            scheduler = await make_scheduler(store)
            session = await store.create_session("nexora", "orchestrator", "保留名称")

            async with store.transaction():
                job_id = await store.enqueue(session["id"], "核对历史")
                await store.execute(
                    "UPDATE jobs SET status = 'completed' WHERE id = ?",
                    (job_id,),
                )
                job = await store.one("SELECT * FROM jobs WHERE id = ?", (job_id,))
                await store.save_turn(job, "历史仍在", "checkpoint", None)
                plan = await update_plan(
                    store,
                    session["id"],
                    0,
                    [TodoChange(title="保留待办", status="completed")],
                )

            deleted = await scheduler.delete_session(session["id"])
            assert deleted is not None
            assert deleted["id"] == session["id"]
            assert deleted["title"] == "保留名称"
            assert deleted["deleted_at"]
            assert await store.list_sessions("nexora") == []
            assert [item["id"] for item in await store.list_deleted_sessions("nexora")] == [
                session["id"],
            ]

            historical = await store.get_session(session["id"])
            assert historical["deleted_at"] == deleted["deleted_at"]
            assert historical["title"] == "保留名称"
            messages = await store.messages(session["id"])
            assert [message["content"] for message in messages] == ["核对历史", "历史仍在"]
            assert await store.one(
                "SELECT revision FROM orchestrator_plans WHERE session_id = ?",
                (session["id"],),
            ) == {"revision": plan["revision"]}

            repeated = await asyncio.gather(
                scheduler.delete_session(session["id"]),
                scheduler.delete_session(session["id"]),
            )
            assert repeated == [deleted, deleted]
            assert await store.one(
                "SELECT count(*) AS count FROM turns WHERE session_id = ?",
                (session["id"],),
            ) == {"count": 1}
            assert await scheduler.delete_session(str(uuid4())) is None

    asyncio.run(scenario())


def test_setup_migrates_deleted_at_into_an_existing_sessions_table(tmp_path):
    database = tmp_path / "legacy.sqlite3"

    async def scenario():
        async with aiosqlite.connect(database) as connection:
            connection.row_factory = aiosqlite.Row
            await connection.execute(
                """CREATE TABLE sessions (
                   id TEXT PRIMARY KEY,
                   agent_id TEXT NOT NULL,
                   created_at TEXT NOT NULL
                )"""
            )
            store = ChatStore(connection)
            await store.setup()
            columns = {
                row["name"]
                for row in await store.all("PRAGMA table_info(sessions)")
            }
            assert "deleted_at" in columns

    asyncio.run(scenario())


def test_deleted_sessions_reject_stale_send_start_dispatch_and_resume(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "reject.sqlite3") as store:
            scheduler = await make_scheduler(store)
            stale = await store.create_session("nexora", "orchestrator", "待删除")
            target = await store.create_session("nexora", "developer", "目标")

            await scheduler.delete_session(stale["id"])
            with pytest.raises(WorkflowConflict, match="删除"):
                await scheduler.enqueue_chat(
                    stale,
                    "不能复活",
                    None,
                    report_failure=True,
                )
            with pytest.raises(WorkflowConflict, match="删除"):
                await scheduler.start_collaboration(stale, "不能复活", None)

            origin = await store.create_session("nexora", "orchestrator", "调度")
            job_id = await store.enqueue(origin["id"], "派发一次")
            await store.execute(
                "UPDATE jobs SET status = 'running' WHERE id = ?",
                (job_id,),
            )
            await scheduler.delete_session(target["id"])
            with pytest.raises(DelegationRejected, match="删除"):
                await scheduler.delegate_agent(
                    job_id,
                    "developer",
                    "不能投递给墓碑",
                    None,
                    target_session_id=target["id"],
                )

            collaboration_id = await create_collaboration(
                store,
                project_id="nexora",
                starter_session_id=origin["id"],
                orchestrator_session_id=origin["id"],
                status="paused",
            )
            await scheduler.delete_session(origin["id"])
            with pytest.raises(WorkflowConflict, match="删除"):
                await scheduler.resume(collaboration_id)

    asyncio.run(scenario())


def test_deleting_a_modern_starter_keeps_the_orchestrator_round_running(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "starter.sqlite3") as store:
            scheduler = await make_scheduler(store)
            starter = await store.create_session("nexora", "developer", "普通发起者")
            orchestrator = await store.create_session("nexora", "orchestrator", "调度")
            collaboration_id = await create_collaboration(
                store,
                project_id="nexora",
                starter_session_id=starter["id"],
                orchestrator_session_id=orchestrator["id"],
            )
            starter_job_id = await store.enqueue(
                starter["id"],
                "发起者补充",
                collaboration_id=collaboration_id,
            )
            orchestrator_job_id = await store.enqueue(
                orchestrator["id"],
                "继续调度",
                collaboration_id=collaboration_id,
            )
            await store.execute(
                "UPDATE jobs SET status = 'running' WHERE id IN (?, ?)",
                (starter_job_id, orchestrator_job_id),
            )
            starter_task = asyncio.create_task(asyncio.sleep(60))
            orchestrator_task = asyncio.create_task(asyncio.sleep(60))
            scheduler.active = {
                starter["id"]: (
                    await store.one("SELECT * FROM jobs WHERE id = ?", (starter_job_id,)),
                    starter_task,
                ),
                orchestrator["id"]: (
                    await store.one("SELECT * FROM jobs WHERE id = ?", (orchestrator_job_id,)),
                    orchestrator_task,
                ),
            }

            await scheduler.delete_session(starter["id"])
            await asyncio.sleep(0)
            assert starter_task.cancelled()
            assert not orchestrator_task.cancelled()
            assert await store.one(
                "SELECT status FROM collaborations WHERE id = ?",
                (collaboration_id,),
            ) == {"status": "running"}
            assert await store.one(
                "SELECT status FROM jobs WHERE id = ?",
                (starter_job_id,),
            ) == {"status": "cancelled"}
            assert await store.one(
                "SELECT status FROM jobs WHERE id = ?",
                (orchestrator_job_id,),
            ) == {"status": "running"}
            assert await store.active_orchestrator("nexora") == orchestrator["id"]

    asyncio.run(scenario())


def test_deleting_an_owner_stops_owned_rounds_and_cancels_memory_tasks(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "owners.sqlite3") as store:
            scheduler = await make_scheduler(store)
            starter = await store.create_session("nexora", "developer", "普通发起者")
            orchestrator = await store.create_session("nexora", "orchestrator", "调度")
            worker = await store.create_session("nexora", "developer", "执行者")
            collaboration_id = await create_collaboration(
                store,
                project_id="nexora",
                starter_session_id=starter["id"],
                orchestrator_session_id=orchestrator["id"],
            )
            owner_job_id = await store.enqueue(
                orchestrator["id"],
                "调度任务",
                collaboration_id=collaboration_id,
            )
            await store.execute(
                "UPDATE jobs SET status = 'running' WHERE id = ?",
                (owner_job_id,),
            )
            handoff_id, worker_job_id = await add_handoff(
                store,
                project_id="nexora",
                collaboration_id=collaboration_id,
                source_session_id=orchestrator["id"],
                target_session_id=worker["id"],
                status="queued",
                task="执行任务",
            )

            owner_task = asyncio.create_task(asyncio.sleep(60))
            worker_task = asyncio.create_task(asyncio.sleep(60))
            scheduler.active = {
                orchestrator["id"]: (
                    await store.one("SELECT * FROM jobs WHERE id = ?", (owner_job_id,)),
                    owner_task,
                ),
                worker["id"]: (
                    await store.one("SELECT * FROM jobs WHERE id = ?", (worker_job_id,)),
                    worker_task,
                ),
            }

            deleted = await scheduler.delete_session(orchestrator["id"])
            await asyncio.sleep(0)
            assert deleted["deleted_at"]
            assert owner_task.cancelled() and worker_task.cancelled()
            assert await store.active_orchestrator("nexora") is None
            assert await store.one(
                "SELECT status FROM collaborations WHERE id = ?",
                (collaboration_id,),
            ) == {"status": "stopped"}
            assert await store.all(
                """SELECT status FROM jobs
                   WHERE session_id IN (?, ?) ORDER BY id""",
                (orchestrator["id"], worker["id"]),
            ) == [{"status": "cancelled"}, {"status": "cancelled"}]
            assert await store.one(
                "SELECT status FROM handoffs WHERE id = ?",
                (handoff_id,),
            ) == {"status": "cancelled"}

            legacy_starter = await store.create_session("nexora", "developer", "旧流程发起者")
            legacy_collaboration = await create_collaboration(
                store,
                project_id="nexora",
                starter_session_id=legacy_starter["id"],
                orchestrator_session_id=None,
                mode="preset",
            )
            legacy_job = await store.enqueue(
                legacy_starter["id"],
                "旧流程任务",
                collaboration_id=legacy_collaboration,
            )
            await scheduler.delete_session(legacy_starter["id"])
            assert await store.one(
                "SELECT status FROM collaborations WHERE id = ?",
                (legacy_collaboration,),
            ) == {"status": "stopped"}
            assert await store.one(
                "SELECT status FROM jobs WHERE id = ?",
                (legacy_job,),
            ) == {"status": "cancelled"}

    asyncio.run(scenario())


def test_worker_deletion_reports_and_other_sessions_continue(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "workers.sqlite3") as store:
            scheduler = await make_scheduler(store)
            starter = await store.create_session("nexora", "developer", "普通发起者")
            orchestrator = await store.create_session("nexora", "orchestrator", "调度")
            worker = await store.create_session("nexora", "developer", "待删执行者")
            other = await store.create_session("nexora", "developer", "继续执行者")
            collaboration_id = await create_collaboration(
                store,
                project_id="nexora",
                starter_session_id=starter["id"],
                orchestrator_session_id=orchestrator["id"],
            )
            source_job_id = await store.enqueue(
                orchestrator["id"],
                "协调",
                collaboration_id=collaboration_id,
            )
            await store.execute(
                "UPDATE jobs SET status = 'running' WHERE id = ?",
                (source_job_id,),
            )
            cancelled_handoff, cancelled_job = await add_handoff(
                store,
                project_id="nexora",
                collaboration_id=collaboration_id,
                source_session_id=orchestrator["id"],
                target_session_id=worker["id"],
                status="queued",
                task="待取消的交付",
                source_job_id=source_job_id,
            )
            other_handoff, other_job = await add_handoff(
                store,
                project_id="nexora",
                collaboration_id=collaboration_id,
                source_session_id=orchestrator["id"],
                target_session_id=other["id"],
                status="queued",
                task="继续的交付",
                source_job_id=source_job_id,
            )
            completed_handoff, completed_job = await add_handoff(
                store,
                project_id="nexora",
                collaboration_id=collaboration_id,
                source_session_id=orchestrator["id"],
                target_session_id=worker["id"],
                status="completed",
                task="已完成的交付",
                job_status="completed",
                source_job_id=source_job_id,
            )
            await store.execute(
                """INSERT INTO turns
                   (session_id, prompt, reply, checkpoint_id, created_at, job_id, visible_prompt)
                   VALUES (?, '已完成的交付', '已完成结果', 'checkpoint', ?, ?, 0)""",
                (worker["id"], timestamp(), completed_job),
            )

            orchestrator_task = asyncio.create_task(asyncio.sleep(60))
            worker_task = asyncio.create_task(asyncio.sleep(60))
            scheduler.active = {
                orchestrator["id"]: (
                    await store.one("SELECT * FROM jobs WHERE id = ?", (source_job_id,)),
                    orchestrator_task,
                ),
                worker["id"]: (
                    await store.one("SELECT * FROM jobs WHERE id = ?", (cancelled_job,)),
                    worker_task,
                ),
            }

            await scheduler.delete_session(worker["id"])
            await asyncio.sleep(0)
            assert worker_task.cancelled()
            assert not orchestrator_task.cancelled()
            assert await store.one(
                "SELECT status FROM jobs WHERE id = ?",
                (cancelled_job,),
            ) == {"status": "cancelled"}
            assert await store.one(
                "SELECT status, error FROM handoffs WHERE id = ?",
                (cancelled_handoff,),
            ) == {"status": "cancelled", "error": "目标会话已删除"}
            assert await store.one(
                "SELECT status FROM handoffs WHERE id = ?",
                (completed_handoff,),
            ) == {"status": "completed"}
            assert await store.one(
                "SELECT status FROM handoffs WHERE id = ?",
                (other_handoff,),
            ) == {"status": "queued"}
            assert await store.one(
                "SELECT status FROM jobs WHERE id = ?",
                (other_job,),
            ) == {"status": "queued"}
            report = await store.one(
                """SELECT * FROM jobs
                   WHERE report_handoff_id = ? AND session_id = ?""",
                (cancelled_handoff, orchestrator["id"]),
            )
            assert report is not None and report["status"] == "queued"
            assert await store.one(
                "SELECT status FROM collaborations WHERE id = ?",
                (collaboration_id,),
            ) == {"status": "running"}

    asyncio.run(scenario())


def test_legacy_target_deletion_pauses_without_resuming_a_tombstone(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "legacy-target.sqlite3") as store:
            scheduler = await make_scheduler(store)
            starter = await store.create_session("nexora", "developer", "旧流程发起者")
            worker = await store.create_session("nexora", "developer", "旧流程执行者")
            collaboration_id = await create_collaboration(
                store,
                project_id="nexora",
                starter_session_id=starter["id"],
                orchestrator_session_id=None,
                mode="preset",
            )
            handoff_id, job_id = await add_handoff(
                store,
                project_id="nexora",
                collaboration_id=collaboration_id,
                source_session_id=starter["id"],
                target_session_id=worker["id"],
                status="queued",
                task="旧流程交付",
            )

            await scheduler.delete_session(worker["id"])
            assert await store.one(
                "SELECT status FROM collaborations WHERE id = ?",
                (collaboration_id,),
            ) == {"status": "paused"}
            assert await store.one(
                "SELECT status FROM handoffs WHERE id = ?",
                (handoff_id,),
            ) == {"status": "cancelled"}
            assert await store.one(
                "SELECT status FROM jobs WHERE id = ?",
                (job_id,),
            ) == {"status": "cancelled"}

            resumed = await scheduler.resume(collaboration_id)
            assert resumed["status"] == "paused"
            assert await store.one(
                "SELECT status FROM collaborations WHERE id = ?",
                (collaboration_id,),
            ) == {"status": "paused"}
            assert await store.one(
                "SELECT status FROM jobs WHERE session_id = ? ORDER BY id DESC LIMIT 1",
                (worker["id"],),
            ) == {"status": "cancelled"}

    asyncio.run(scenario())


def test_implicit_reuse_repairs_a_binding_instead_of_targeting_a_tombstone(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "binding.sqlite3") as store:
            scheduler = await make_scheduler(store)
            starter = await store.create_session("nexora", "developer", "普通发起者")
            orchestrator = await store.create_session("nexora", "orchestrator", "调度")
            old_worker = await store.create_session("nexora", "developer", "旧执行者")
            collaboration_id = await create_collaboration(
                store,
                project_id="nexora",
                starter_session_id=starter["id"],
                orchestrator_session_id=orchestrator["id"],
            )
            await store.execute(
                "INSERT INTO bindings VALUES (?, 'developer', ?)",
                (collaboration_id, old_worker["id"]),
            )
            source_job_id = await store.enqueue(
                orchestrator["id"],
                "继续派发",
                collaboration_id=collaboration_id,
            )
            await store.execute(
                "UPDATE jobs SET status = 'running' WHERE id = ?",
                (source_job_id,),
            )
            await add_handoff(
                store,
                project_id="nexora",
                collaboration_id=collaboration_id,
                source_session_id=orchestrator["id"],
                target_session_id=old_worker["id"],
                status="completed",
                task="旧交付",
                job_status="completed",
                source_job_id=source_job_id,
            )

            await scheduler.delete_session(old_worker["id"])
            receipt = await scheduler.delegate_agent(
                source_job_id,
                "developer",
                "继续下一项交付",
                None,
            )
            assert receipt["session_id"] != old_worker["id"]
            repaired = await store.get_session(receipt["session_id"])
            assert repaired is not None
            assert repaired["deleted_at"] is None
            assert repaired["project_id"] == "nexora"
            assert repaired["agent_id"] == "developer"
            assert await store.one(
                "SELECT session_id FROM bindings WHERE collaboration_id = ? AND agent_id = 'developer'",
                (collaboration_id,),
            ) == {"session_id": receipt["session_id"]}
            assert await store.one(
                "SELECT status FROM jobs WHERE session_id = ? AND handoff_id = ?",
                (old_worker["id"], receipt["handoff_id"]),
            ) is None

    asyncio.run(scenario())
