import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
from uuid import uuid4

import aiosqlite

from nexora_demo.catalog import Catalog
from nexora_demo.scheduler import Scheduler
from nexora_demo.store import ChatStore, timestamp


@asynccontextmanager
async def open_store(database: Path):
    connection = await aiosqlite.connect(database, isolation_level=None)
    connection.row_factory = aiosqlite.Row
    try:
        store = ChatStore(connection)
        await store.setup()
        yield store
    finally:
        await connection.close()


async def make_scheduler(store: ChatStore) -> Scheduler:
    catalog = Catalog(store, "test-model")
    await catalog.setup()
    return Scheduler(store, catalog, None)


async def create_collaboration(
    store: ChatStore,
    project_id: str,
    starter_session_id: str,
    orchestrator_session_id: str,
) -> str:
    collaboration_id = str(uuid4())
    await store.execute(
        """INSERT INTO collaborations
           (id, project_id, starter_session_id, orchestrator_session_id, title, request,
            status, stage, created_at, mode)
           VALUES (?, ?, ?, ?, '项目删除测试', '项目删除测试', 'running',
                   'coordination', ?, 'delegated')""",
        (
            collaboration_id,
            project_id,
            starter_session_id,
            orchestrator_session_id,
            timestamp(),
        ),
    )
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
    status: str = "queued",
    task: str,
    artifact_id: str | None = None,
    job_status: str = "queued",
) -> tuple[str, int]:
    handoff_id = str(uuid4())
    await store.execute(
        """INSERT INTO handoffs
           (id, project_id, collaboration_id, source_session_id, source_agent_id,
            target_agent_id, target_session_id, artifact_id, stage, status, reason, created_at)
           VALUES (?, ?, ?, ?, 'orchestrator', 'developer', ?, ?, 'delegated_task', ?, ?, ?)""",
        (
            handoff_id,
            project_id,
            collaboration_id,
            source_session_id,
            target_session_id,
            artifact_id,
            status,
            task,
            timestamp(),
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


def test_project_deletion_stops_scoped_work_and_preserves_history_files_and_other_projects(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "project-deletion.sqlite3") as store:
            scheduler = await make_scheduler(store)
            workspace = tmp_path / "delivery-workspace"
            workspace.mkdir()
            delivered_file = workspace / "index.html"
            delivered_file.write_text("保留的交付文件", encoding="utf-8")

            project = await scheduler.catalog.create_project(
                "待删除项目",
                ["architect", "developer"],
                workspace_path=str(workspace),
            )
            other_project = await scheduler.catalog.create_project(
                "保留项目",
                ["developer"],
            )
            await store.execute(
                "UPDATE projects SET auto_add = 1 WHERE id = ?",
                (project["id"],),
            )

            starter = await store.create_session(project["id"], "developer", "发起会话")
            orchestrator = await store.create_session(project["id"], "orchestrator", "调度会话")
            worker = await store.create_session(project["id"], "developer", "执行会话")
            previously_deleted = await store.create_session(
                project["id"],
                "developer",
                "先前删除",
            )
            earlier_tombstone = "2026-01-01T00:00:00+00:00"
            await store.execute(
                "UPDATE sessions SET deleted_at = ? WHERE id = ?",
                (earlier_tombstone, previously_deleted["id"]),
            )
            other_session = await store.create_session(
                other_project["id"],
                "developer",
                "保留会话",
            )

            collaboration_id = await create_collaboration(
                store,
                project["id"],
                starter["id"],
                orchestrator["id"],
            )
            source_job_id = await store.enqueue(
                orchestrator["id"],
                "正在协调",
                collaboration_id=collaboration_id,
            )
            await store.execute(
                "UPDATE jobs SET status = 'running' WHERE id = ?",
                (source_job_id,),
            )
            active_handoff_id, worker_job_id = await add_handoff(
                store,
                project_id=project["id"],
                collaboration_id=collaboration_id,
                source_session_id=orchestrator["id"],
                target_session_id=worker["id"],
                task="仍未完成的派发",
            )
            ordinary_job_id = await store.enqueue(starter["id"], "普通任务")

            artifact_id = str(uuid4())
            await store.execute(
                """INSERT INTO artifacts
                   (id, project_id, collaboration_id, agent_id, session_id, name, kind,
                    content, size, created_at)
                   VALUES (?, ?, ?, 'developer', ?, '交付.md', 'markdown',
                           '已完成内容', ?, ?)""",
                (
                    artifact_id,
                    project["id"],
                    collaboration_id,
                    worker["id"],
                    len("已完成内容"),
                    timestamp(),
                ),
            )
            completed_handoff_id, completed_job_id = await add_handoff(
                store,
                project_id=project["id"],
                collaboration_id=collaboration_id,
                source_session_id=orchestrator["id"],
                target_session_id=worker["id"],
                status="completed",
                task="已完成的派发",
                artifact_id=artifact_id,
                job_status="completed",
            )
            completed_job = await store.one(
                "SELECT * FROM jobs WHERE id = ?",
                (completed_job_id,),
            )
            await store.save_turn(
                completed_job,
                "已完成交付内容",
                "completed-checkpoint",
                artifact_id,
            )

            other_collaboration_id = await create_collaboration(
                store,
                other_project["id"],
                other_session["id"],
                other_session["id"],
            )
            other_job_id = await store.enqueue(
                other_session["id"],
                "保留中的普通任务",
                collaboration_id=other_collaboration_id,
            )
            await store.execute(
                "UPDATE jobs SET status = 'running' WHERE id = ?",
                (other_job_id,),
            )
            other_handoff_id, other_worker_job_id = await add_handoff(
                store,
                project_id=other_project["id"],
                collaboration_id=other_collaboration_id,
                source_session_id=other_session["id"],
                target_session_id=other_session["id"],
                task="其他项目继续执行",
            )

            target_jobs = {}
            for session_id, job_id in (
                (orchestrator["id"], source_job_id),
                (worker["id"], worker_job_id),
                (starter["id"], ordinary_job_id),
            ):
                target_jobs[session_id] = await store.one(
                    "SELECT * FROM jobs WHERE id = ?",
                    (job_id,),
                )
            target_tasks = [
                asyncio.create_task(asyncio.sleep(60))
                for _ in target_jobs
            ]
            other_task = asyncio.create_task(asyncio.sleep(60))
            scheduler.active = {
                session_id: (job, task)
                for (session_id, job), task in zip(
                    target_jobs.items(),
                    target_tasks,
                    strict=True,
                )
            }
            scheduler.active[other_session["id"]] = (
                await store.one("SELECT * FROM jobs WHERE id = ?", (other_job_id,)),
                other_task,
            )

            deleted = await scheduler.delete_project(project["id"])
            await asyncio.sleep(0)

            assert deleted is not None
            assert deleted["id"] == project["id"]
            assert deleted["auto_add"] is True
            assert deleted["deleted_at"]
            assert await scheduler.delete_project(project["id"]) == deleted
            repeated = await asyncio.gather(
                scheduler.delete_project(project["id"]),
                scheduler.delete_project(project["id"]),
            )
            assert repeated == [deleted, deleted]
            assert await scheduler.delete_project(str(uuid4())) is None
            assert scheduler.changed.is_set()

            assert all(task.cancelled() for task in target_tasks)
            assert not other_task.cancelled()
            raw_project = await store.one(
                "SELECT * FROM projects WHERE id = ?",
                (project["id"],),
            )
            assert raw_project["deleted_at"] == deleted["deleted_at"]
            assert raw_project["auto_add"] == 1

            project_sessions = await store.all(
                "SELECT id, deleted_at FROM sessions WHERE project_id = ? ORDER BY rowid",
                (project["id"],),
            )
            assert {
                session["id"]
                for session in project_sessions
                if session["deleted_at"] == deleted["deleted_at"]
            } == {starter["id"], orchestrator["id"], worker["id"]}
            assert await store.one(
                "SELECT deleted_at FROM sessions WHERE id = ?",
                (previously_deleted["id"],),
            ) == {"deleted_at": earlier_tombstone}
            assert await store.one(
                "SELECT deleted_at FROM sessions WHERE id = ?",
                (other_session["id"],),
            ) == {"deleted_at": None}
            assert await store.list_sessions(project["id"]) == []
            assert [session["id"] for session in await store.list_sessions(other_project["id"])] == [
                other_session["id"],
            ]

            assert await store.one(
                "SELECT status FROM collaborations WHERE id = ?",
                (collaboration_id,),
            ) == {"status": "stopped"}
            assert await store.one(
                "SELECT status FROM collaborations WHERE id = ?",
                (other_collaboration_id,),
            ) == {"status": "running"}
            assert await store.all(
                "SELECT id, status FROM jobs WHERE id IN (?, ?, ?) ORDER BY id",
                (source_job_id, worker_job_id, ordinary_job_id),
            ) == [
                {"id": source_job_id, "status": "cancelled"},
                {"id": worker_job_id, "status": "cancelled"},
                {"id": ordinary_job_id, "status": "cancelled"},
            ]
            assert await store.one(
                "SELECT status FROM jobs WHERE id = ?",
                (completed_job_id,),
            ) == {"status": "completed"}
            assert await store.one(
                "SELECT status FROM handoffs WHERE id = ?",
                (active_handoff_id,),
            ) == {"status": "cancelled"}
            assert await store.one(
                "SELECT status, artifact_id, target_session_id FROM handoffs WHERE id = ?",
                (completed_handoff_id,),
            ) == {
                "status": "completed",
                "artifact_id": artifact_id,
                "target_session_id": worker["id"],
            }
            assert await store.one(
                "SELECT status FROM jobs WHERE id = ?",
                (other_job_id,),
            ) == {"status": "running"}
            assert await store.one(
                "SELECT status FROM jobs WHERE id = ?",
                (other_worker_job_id,),
            ) == {"status": "queued"}
            assert await store.one(
                "SELECT status FROM handoffs WHERE id = ?",
                (other_handoff_id,),
            ) == {"status": "queued"}

            completed_messages = await store.messages(worker["id"])
            assert "已完成交付内容" in {
                message["content"] for message in completed_messages
            }
            assert await store.one(
                "SELECT content FROM artifacts WHERE id = ?",
                (artifact_id,),
            ) == {"content": "已完成内容"}
            assert raw_project["workspace_path"] == str(workspace)
            assert delivered_file.read_text(encoding="utf-8") == "保留的交付文件"

            other_task.cancel()
            await asyncio.gather(other_task, return_exceptions=True)

    asyncio.run(scenario())


def test_setup_migrates_deleted_at_into_an_existing_projects_table(tmp_path):
    database = tmp_path / "legacy-projects.sqlite3"

    async def scenario():
        async with aiosqlite.connect(database, isolation_level=None) as connection:
            connection.row_factory = aiosqlite.Row
            await connection.execute(
                """CREATE TABLE projects (
                   id TEXT PRIMARY KEY,
                   name TEXT NOT NULL,
                   created_at TEXT NOT NULL
                )"""
            )
            await connection.execute(
                "INSERT INTO projects VALUES (?, ?, ?)",
                (
                    "legacy-project",
                    "旧项目",
                    "2026-01-01T00:00:00+00:00",
                ),
            )
            await connection.commit()

            store = ChatStore(connection)
            await store.setup()
            columns = {
                row["name"]
                for row in await store.all("PRAGMA table_info(projects)")
            }
            assert "deleted_at" in columns
            assert await store.one(
                "SELECT deleted_at FROM projects WHERE id = 'legacy-project'"
            ) == {"deleted_at": None}

            scheduler = await make_scheduler(store)
            deleted = await scheduler.delete_project("legacy-project")
            assert deleted is not None
            assert deleted["deleted_at"]
            assert deleted["auto_add"] is False
            assert await store.one(
                "SELECT deleted_at FROM projects WHERE id = 'legacy-project'"
            ) == {"deleted_at": deleted["deleted_at"]}

    asyncio.run(scenario())
