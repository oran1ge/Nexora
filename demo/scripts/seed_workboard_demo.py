#!/usr/bin/env python3
"""幂等写入「工作板任务筛选」演示项目及其待办、交接记录。"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from nexora_demo.catalog import Catalog
    from nexora_demo.config import Settings
    from nexora_demo.store import ChatStore

DEMO_DIRECTORY = Path(__file__).resolve().parent.parent

PROJECT_ID = "workboard-demo"
PROJECT_NAME = "工作板筛选演示"
ORCHESTRATOR_SESSION_ID = "workboard-demo-orchestrator"
DEVELOPER_SESSION_ID = "workboard-demo-starter"
COLLABORATION_ID = "workboard-demo-collab"
HANDOFF_ID = "workboard-demo-handoff"
ORCHESTRATOR_TITLE = "工作板演示：跨端发布"
DEVELOPER_TITLE = "实现跨端发布"
COLLABORATION_TITLE = "跨端发布协作"
HANDOFF_ERROR = "依赖版本冲突：构建所需的共享依赖版本与锁定版本不一致。"

TODOS: tuple[tuple[str, str], ...] = (
    ("补齐开放接口文档", "pending"),
    ("实现筛选交互", "in_progress"),
    ("修复构建阻塞：依赖版本冲突", "blocked"),
    ("搭好演示工程骨架", "completed"),
    ("尝试旧版方案", "cancelled"),
)
STATUSES = ("pending", "in_progress", "blocked", "completed", "cancelled")

# 属于演示项目的工作任务：按会话、协作或交接归属判定。
_DEMO_JOBS = """SELECT id FROM jobs
    WHERE session_id IN (SELECT id FROM sessions WHERE project_id = ?)
       OR collaboration_id IN (SELECT id FROM collaborations WHERE project_id = ?)
       OR handoff_id IN (SELECT id FROM handoffs WHERE project_id = ?)"""
_JOB_VALUES = (PROJECT_ID, PROJECT_ID, PROJECT_ID)


def _bootstrap_imports() -> None:
    if str(DEMO_DIRECTORY) not in sys.path:
        sys.path.insert(0, str(DEMO_DIRECTORY))


async def _table_exists(store: ChatStore, table: str) -> bool:
    return await store.one(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,),
    ) is not None


async def _clear(store: ChatStore, table: str, condition: str, values: tuple) -> None:
    # rooms/writing/studio 表只在服务启动后存在，按时检测并跳过。
    if await _table_exists(store, table):
        await store.execute(f"DELETE FROM {table} WHERE {condition}", values)


async def clear_demo_project(store: ChatStore) -> None:
    # 严格按外键依赖顺序清理，全部条件限定 workboard-demo 项目。
    for table in ("session_tool_results", "session_read_reflections", "file_changes"):
        await _clear(store, table, f"job_id IN ({_DEMO_JOBS})", _JOB_VALUES)

    for table in ("library_drafts", "chat_attachments"):
        await _clear(
            store, table,
            f"session_id IN (SELECT id FROM sessions WHERE project_id = ?) OR job_id IN ({_DEMO_JOBS})",
            (PROJECT_ID, *_JOB_VALUES),
        )

    await _clear(store, "room_creation_requests", "project_id = ?", (PROJECT_ID,))
    await _clear(store, "room_requests", "project_id = ?", (PROJECT_ID,))
    for table in (
        "room_participants", "room_materials", "room_messages", "room_sidebar", "room_events",
    ):
        await _clear(
            store, table, "room_id IN (SELECT id FROM rooms WHERE project_id = ?)", (PROJECT_ID,),
        )

    await _clear(
        store, "writing_rooms",
        """id IN (SELECT id FROM rooms WHERE project_id = ?)
           OR scene_id IN (SELECT id FROM writing_scenes WHERE project_id = ?)""",
        (PROJECT_ID, PROJECT_ID),
    )
    # scenes.approved_id 与 drafts.scene_id 互为外键，先断开再按依赖删除。
    if await _table_exists(store, "writing_scenes"):
        await store.execute(
            "UPDATE writing_scenes SET approved_id = NULL WHERE project_id = ?", (PROJECT_ID,),
        )
    await _clear(
        store, "writing_drafts",
        "scene_id IN (SELECT id FROM writing_scenes WHERE project_id = ?)", (PROJECT_ID,),
    )
    await _clear(store, "writing_scenes", "project_id = ?", (PROJECT_ID,))
    await _clear(store, "writing_works", "project_id = ?", (PROJECT_ID,))

    await _clear(
        store, "turns", "session_id IN (SELECT id FROM sessions WHERE project_id = ?)",
        (PROJECT_ID,),
    )
    await _clear(store, "jobs", f"id IN ({_DEMO_JOBS})", _JOB_VALUES)

    await _clear(store, "handoffs", "project_id = ?", (PROJECT_ID,))
    await _clear(
        store, "document_reviews",
        "artifact_id IN (SELECT artifact_id FROM document_versions WHERE project_id = ?)",
        (PROJECT_ID,),
    )
    await _clear(store, "document_versions", "project_id = ?", (PROJECT_ID,))
    await _clear(store, "artifacts", "project_id = ?", (PROJECT_ID,))
    await _clear(
        store, "bindings",
        "collaboration_id IN (SELECT id FROM collaborations WHERE project_id = ?)", (PROJECT_ID,),
    )
    await _clear(
        store, "orchestrator_plans",
        "session_id IN (SELECT id FROM sessions WHERE project_id = ?)", (PROJECT_ID,),
    )
    await _clear(store, "collaborations", "project_id = ?", (PROJECT_ID,))
    await _clear(store, "sessions", "project_id = ?", (PROJECT_ID,))
    await _clear(store, "rooms", "project_id = ?", (PROJECT_ID,))
    await _clear(store, "studio_jobs", "project_id = ?", (PROJECT_ID,))
    await _clear(store, "project_agents", "project_id = ?", (PROJECT_ID,))
    await _clear(store, "projects", "id = ?", (PROJECT_ID,))


async def seed_demo(store: ChatStore, catalog: Catalog) -> dict:
    from nexora_demo.collaboration_plan import TodoChange, update_plan
    from nexora_demo.store import timestamp

    async with store.transaction():
        await clear_demo_project(store)

        await catalog.create_project(PROJECT_NAME, ["developer"], project_id=PROJECT_ID)
        await store.create_session(
            PROJECT_ID, "orchestrator", ORCHESTRATOR_TITLE, session_id=ORCHESTRATOR_SESSION_ID,
        )
        await store.create_session(
            PROJECT_ID, "developer", DEVELOPER_TITLE, session_id=DEVELOPER_SESSION_ID,
        )
        await store.execute(
            """INSERT INTO collaborations
               (id, project_id, starter_session_id, orchestrator_session_id, title, request,
                status, stage, summary, created_at, mode)
               VALUES (?, ?, ?, ?, ?, ?, 'running', 'delegated_task', NULL, ?, 'preset')""",
            (
                COLLABORATION_ID, PROJECT_ID, DEVELOPER_SESSION_ID, ORCHESTRATOR_SESSION_ID,
                COLLABORATION_TITLE, COLLABORATION_TITLE, timestamp(),
            ),
        )

        plan = await update_plan(
            store,
            ORCHESTRATOR_SESSION_ID,
            0,
            [
                TodoChange(title=title, status=status, position=position)
                for position, (title, status) in enumerate(TODOS)
            ],
        )
        blocked = next(item for item in plan["items"] if item["status"] == "blocked")

        await store.execute(
            """INSERT INTO handoffs
               (id, project_id, collaboration_id, source_session_id, source_agent_id,
                target_agent_id, target_session_id, artifact_id, stage, status, reason, error,
                created_at, source_job_id, todo_id, requested_session_id, new_session,
                dispatch_key, input_file_paths_json, reference_session_id,
                reference_turn_ids_json, dispatch_reflection)
               VALUES (?, ?, ?, ?, 'orchestrator', 'developer', ?, NULL,
                       'delegated_task', 'failed', ?, ?, ?, NULL, ?, NULL, 0,
                       NULL, '[]', NULL, '[]', NULL)""",
            (
                HANDOFF_ID, PROJECT_ID, COLLABORATION_ID, ORCHESTRATOR_SESSION_ID,
                DEVELOPER_SESSION_ID, blocked["title"], HANDOFF_ERROR, timestamp(), blocked["id"],
            ),
        )

    counts = {
        status: sum(item["status"] == status for item in plan["items"]) for status in STATUSES
    }
    return {
        "project_id": PROJECT_ID,
        "orchestrator_session_id": ORCHESTRATOR_SESSION_ID,
        "counts": counts,
        "handoff_id": HANDOFF_ID,
        "todo_id": blocked["id"],
    }


def resolve_database(argument: str | None, fallback: Path) -> Path:
    if argument is None:
        return fallback
    path = Path(argument).expanduser()
    return (DEMO_DIRECTORY / path).resolve() if not path.is_absolute() else path


async def run(database: Path, settings: Settings) -> dict:
    import aiosqlite

    from nexora_demo.catalog import Catalog
    from nexora_demo.store import ChatStore

    database.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(database, isolation_level=None) as connection:
        connection.row_factory = aiosqlite.Row
        store = ChatStore(connection, context_experiment=settings.context_experiment)
        await store.setup()
        catalog = Catalog(store, settings.model, settings.mcp_connections, settings.local_skill_roots)
        await catalog.setup()
        return await seed_demo(store, catalog)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="写入「工作板任务筛选」演示数据（可重复执行）")
    parser.add_argument(
        "--database",
        help="SQLite 文件路径；默认使用 Settings.load().database（可用 NEXORA_DATABASE 覆盖）",
    )
    return parser.parse_args()


def main() -> int:
    _bootstrap_imports()
    from nexora_demo.config import Settings

    args = parse_args()
    try:
        settings = Settings.load()
        database = resolve_database(args.database, settings.database)
        summary = asyncio.run(run(database, settings))
    except Exception as error:
        print(f"演示数据写入失败：{error}", file=sys.stderr)
        return 1

    counts = " ".join(f"{status}={count}" for status, count in summary["counts"].items())
    print(f"数据库：{database}")
    print(f"项目 id：{summary['project_id']}")
    print(f"orchestrator 会话 id：{summary['orchestrator_session_id']}")
    print(f"待办状态计数：{counts}")
    print(f"handoff id：{summary['handoff_id']}（todo_id={summary['todo_id']}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())