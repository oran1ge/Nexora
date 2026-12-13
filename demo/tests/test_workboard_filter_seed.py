"""工作板筛选演示数据 seed 的幂等性与数据结构测试。"""

import asyncio
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys

import pytest

from nexora_demo.config import Settings

from test_chat import open_demo


SEED_FILE = Path(__file__).resolve().parents[1] / "scripts" / "seed_workboard_demo.py"
EXPECTED_DISTRIBUTION = {
    "pending": 1,
    "in_progress": 1,
    "blocked": 1,
    "completed": 1,
    "cancelled": 1,
}


def _load_seed_module():
    spec = importlib.util.spec_from_file_location("seed_workboard_demo_under_test", SEED_FILE)
    assert spec is not None and spec.loader is not None, "应能加载演示 seed 脚本"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


seed = _load_seed_module()


@pytest.fixture
def settings(tmp_path):
    return Settings(
        base_url="http://127.0.0.1:3425/v1",
        api_key="test-credential",
        model="trae-cn/test-model",
        database=tmp_path / "workboard.sqlite3",
    )


@pytest.fixture
def database(tmp_path):
    return tmp_path / "workboard.sqlite3"


def read_plan(database: Path) -> tuple[int, list[dict]]:
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            "SELECT revision, items_json FROM orchestrator_plans WHERE session_id = ?",
            (seed.ORCHESTRATOR_SESSION_ID,),
        ).fetchone()
    assert row is not None, "演示数据库应包含 orchestrator 计划"
    revision, items_json = row
    return revision, json.loads(items_json)


def read_handoffs(database: Path) -> list[dict]:
    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            "SELECT * FROM handoffs WHERE project_id = ? ORDER BY rowid",
            (seed.PROJECT_ID,),
        ).fetchall()
    return [dict(row) for row in rows]


def read_collaboration(database: Path) -> dict:
    with sqlite3.connect(database) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(
            "SELECT * FROM collaborations WHERE id = ?", (seed.COLLABORATION_ID,)
        ).fetchone()
    assert row is not None, "演示数据库应包含协作记录"
    return dict(row)


ACTIVITY_TIMESTAMP = "2026-01-01T00:00:00+00:00"
_DEMO_SESSIONS = "SELECT id FROM sessions WHERE project_id = ?"
_DEMO_COLLABORATIONS = "SELECT id FROM collaborations WHERE project_id = ?"
_DEMO_HANDOFFS = "SELECT id FROM handoffs WHERE project_id = ?"
_DEMO_JOBS = (
    f"SELECT id FROM jobs WHERE session_id IN ({_DEMO_SESSIONS})"
    f" OR collaboration_id IN ({_DEMO_COLLABORATIONS})"
    f" OR handoff_id IN ({_DEMO_HANDOFFS})"
)
_DEMO_JOB_VALUES = (seed.PROJECT_ID, seed.PROJECT_ID, seed.PROJECT_ID)

# 与实现独立维护的「演示项目活动数据」范围，用于证明重跑后没有残留。
DEMO_ACTIVITY_SCOPE = {
    "jobs": (f"id IN ({_DEMO_JOBS})", _DEMO_JOB_VALUES),
    "turns": (f"session_id IN ({_DEMO_SESSIONS})", (seed.PROJECT_ID,)),
    "artifacts": ("project_id = ?", (seed.PROJECT_ID,)),
    "document_versions": ("project_id = ?", (seed.PROJECT_ID,)),
    "session_tool_results": (f"job_id IN ({_DEMO_JOBS})", _DEMO_JOB_VALUES),
    "file_changes": (f"job_id IN ({_DEMO_JOBS})", _DEMO_JOB_VALUES),
    "chat_attachments": (
        f"session_id IN ({_DEMO_SESSIONS}) OR job_id IN ({_DEMO_JOBS})",
        (seed.PROJECT_ID, *_DEMO_JOB_VALUES),
    ),
    "bindings": (f"collaboration_id IN ({_DEMO_COLLABORATIONS})", (seed.PROJECT_ID,)),
}


def count_demo_activity(database: Path) -> dict[str, int]:
    with sqlite3.connect(database) as connection:
        return {
            table: connection.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {condition}", values
            ).fetchone()[0]
            for table, (condition, values) in DEMO_ACTIVITY_SCOPE.items()
        }


def seed_demo_activity(database: Path) -> None:
    """模拟演示项目真实跑过一轮后留下的作业、轮次、产物等数据。"""
    with sqlite3.connect(database) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute(
            """INSERT INTO jobs (id, session_id, collaboration_id, handoff_id, stage, prompt,
                                 visible_prompt, status, created_at)
               VALUES (1, ?, ?, ?, 'delegated_task', '实现跨端发布', 1, 'failed', ?)""",
            (
                seed.ORCHESTRATOR_SESSION_ID, seed.COLLABORATION_ID,
                seed.HANDOFF_ID, ACTIVITY_TIMESTAMP,
            ),
        )
        connection.execute(
            """INSERT INTO jobs (id, session_id, collaboration_id, stage, prompt,
                                 visible_prompt, status, created_at)
               VALUES (2, ?, ?, 'chat', '继续完善发布脚本', 1, 'completed', ?)""",
            (seed.DEVELOPER_SESSION_ID, seed.COLLABORATION_ID, ACTIVITY_TIMESTAMP),
        )
        connection.execute(
            """INSERT INTO turns (session_id, prompt, reply, checkpoint_id, created_at, job_id)
               VALUES (?, '实现跨端发布', '已完成发布脚本。', 'checkpoint-1', ?, 1)""",
            (seed.DEVELOPER_SESSION_ID, ACTIVITY_TIMESTAMP),
        )
        connection.execute(
            """INSERT INTO turns (session_id, prompt, reply, checkpoint_id, created_at, job_id)
               VALUES (?, '继续完善发布脚本', '已补充回滚步骤。', 'checkpoint-2', ?, 2)""",
            (seed.DEVELOPER_SESSION_ID, ACTIVITY_TIMESTAMP),
        )
        connection.execute(
            """INSERT INTO artifacts (id, project_id, collaboration_id, agent_id, session_id,
                                      name, kind, content, size, created_at)
               VALUES ('workboard-demo-artifact', ?, ?, 'developer', ?,
                       '发布脚本', 'file', 'echo release', 12, ?)""",
            (
                seed.PROJECT_ID, seed.COLLABORATION_ID,
                seed.DEVELOPER_SESSION_ID, ACTIVITY_TIMESTAMP,
            ),
        )
        connection.execute(
            """INSERT INTO document_versions (artifact_id, project_id, document_id, version,
                                              title, type, summary, tags, scope, dependencies,
                                              source_path, source_digest)
               VALUES ('workboard-demo-artifact', ?, 'release', 1, '发布脚本', 'file',
                       '发布脚本', '[]', 'project', '[]', 'release.sh', 'digest')""",
            (seed.PROJECT_ID,),
        )
        connection.execute(
            """INSERT INTO session_tool_results
                   (id, job_id, tool_name, arguments_json, content, characters, status)
               VALUES ('workboard-demo-tool', 1, 'write_project_file', '{}', '写入完成', 4, 'success')""",
        )
        connection.execute(
            """INSERT INTO file_changes
                   (job_id, path, status, additions, deletions, binary, patch, truncated, position)
               VALUES (1, 'release.sh', 'added', 1, 0, 0, '+echo release', 0, 0)""",
        )
        connection.execute(
            """INSERT INTO chat_attachments
                   (id, session_id, job_id, filename, mime_type, size, width, height,
                    job_position, created_at)
               VALUES ('workboard-demo-attachment', ?, 2, 'release.png', 'image/png', 128, 4, 4, 0, ?)""",
            (seed.DEVELOPER_SESSION_ID, ACTIVITY_TIMESTAMP),
        )
        connection.execute(
            """INSERT INTO bindings (collaboration_id, agent_id, session_id)
               VALUES (?, 'developer', ?)""",
            (seed.COLLABORATION_ID, seed.DEVELOPER_SESSION_ID),
        )
        connection.commit()


def test_seed_runs_twice_and_keeps_one_plan_with_one_handoff(database, settings):
    first = asyncio.run(seed.run(database, settings))
    second = asyncio.run(seed.run(database, settings))

    assert first["project_id"] == seed.PROJECT_ID
    assert second["project_id"] == seed.PROJECT_ID
    assert first["counts"] == EXPECTED_DISTRIBUTION
    assert second["counts"] == EXPECTED_DISTRIBUTION
    assert first["handoff_id"] == seed.HANDOFF_ID
    assert second["handoff_id"] == seed.HANDOFF_ID

    revision, items = read_plan(database)
    assert revision == 1, "重复执行应从 revision 1 重新开始，而不是累加"
    assert len(items) == 5, "重复执行后计划不应增殖"

    handoffs = read_handoffs(database)
    assert len(handoffs) == 1, "重复执行后交接记录不应增殖"
    assert handoffs[0]["id"] == seed.HANDOFF_ID
    assert handoffs[0]["todo_id"] == second["todo_id"]
    assert second["todo_id"] in {item["id"] for item in items}


def test_seed_plan_distributes_every_status_once(database, settings):
    asyncio.run(seed.run(database, settings))
    revision, items = read_plan(database)

    assert revision == 1
    assert len(items) == 5
    assert len({item["id"] for item in items}) == 5
    assert [item["title"] for item in items] == [title for title, _ in seed.TODOS]
    assert [item["status"] for item in items] == [status for _, status in seed.TODOS]
    assert [item["position"] for item in items] == list(range(5))

    counts = {
        status: sum(item["status"] == status for item in items) for status in seed.STATUSES
    }
    assert counts == EXPECTED_DISTRIBUTION
    assert set(counts) == {"pending", "in_progress", "blocked", "completed", "cancelled"}
    assert counts["blocked"] == 1, "演示数据必须包含卡住的任务，供「受阻」筛选演示"


def test_blocked_todo_owns_the_single_failed_handoff(database, settings):
    summary = asyncio.run(seed.run(database, settings))
    _, items = read_plan(database)

    blocked_items = [item for item in items if item["status"] == "blocked"]
    assert len(blocked_items) == 1
    blocked = blocked_items[0]

    handoffs = read_handoffs(database)
    assert len(handoffs) == 1
    handoff = handoffs[0]

    assert handoff["todo_id"] == blocked["id"] == summary["todo_id"]
    assert handoff["status"] == "failed"
    assert handoff["stage"] == "delegated_task"
    assert handoff["reason"] == blocked["title"]
    assert handoff["error"] == seed.HANDOFF_ERROR
    assert "依赖版本冲突" in handoff["error"]
    assert handoff["project_id"] == seed.PROJECT_ID
    assert handoff["collaboration_id"] == seed.COLLABORATION_ID
    assert handoff["source_session_id"] == seed.ORCHESTRATOR_SESSION_ID
    assert handoff["target_session_id"] == seed.DEVELOPER_SESSION_ID
    assert handoff["source_agent_id"] == "orchestrator"
    assert handoff["target_agent_id"] == "developer"


def test_seed_leaves_other_projects_untouched(database, settings):
    asyncio.run(seed.run(database, settings))

    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO projects (id, name, created_at) VALUES (?, ?, ?)",
            ("other-project", "其它项目", "2026-01-01T00:00:00+00:00"),
        )
        connection.commit()

    asyncio.run(seed.run(database, settings))

    with sqlite3.connect(database) as connection:
        kept = connection.execute(
            "SELECT name FROM projects WHERE id = ?", ("other-project",)
        ).fetchone()
        demo_projects = connection.execute(
            "SELECT COUNT(*) FROM projects WHERE id = ?", (seed.PROJECT_ID,)
        ).fetchone()[0]
    assert kept == ("其它项目",), "seed 只能重置固定演示项目"
    assert demo_projects == 1


def test_workspace_api_matches_seeded_plan_and_handoff(database, settings):
    summary = asyncio.run(seed.run(database, settings))
    revision, items = read_plan(database)

    with open_demo("http://127.0.0.1:3425/v1", database) as client:
        response = client.get("/api/workspace", params={"project_id": seed.PROJECT_ID})
        assert response.status_code == 200, response.text
        workspace = response.json()

    assert workspace["project"]["id"] == seed.PROJECT_ID
    assert workspace["project"]["name"] == seed.PROJECT_NAME
    assert {session["id"] for session in workspace["sessions"]} == {
        seed.ORCHESTRATOR_SESSION_ID,
        seed.DEVELOPER_SESSION_ID,
    }

    plans = [
        plan for plan in workspace["plans"]
        if plan["session_id"] == seed.ORCHESTRATOR_SESSION_ID
    ]
    assert len(plans) == 1
    api_plan = plans[0]
    assert api_plan["revision"] == revision == 1
    assert [
        (item["id"], item["title"], item["status"], item["position"])
        for item in api_plan["items"]
    ] == [
        (item["id"], item["title"], item["status"], item["position"]) for item in items
    ]

    handoffs = [item for item in workspace["handoffs"] if item["id"] == seed.HANDOFF_ID]
    assert len(handoffs) == 1
    api_handoff = handoffs[0]
    blocked_id = next(
        item["id"] for item in api_plan["items"] if item["status"] == "blocked"
    )
    assert api_handoff["todo_id"] == blocked_id == summary["todo_id"]
    assert api_handoff["status"] == "failed"
    assert api_handoff["error"] == seed.HANDOFF_ERROR
    # 前端用 source_session_id + todo_id 关联「查看交接记录」，两者都必须匹配。
    assert api_handoff["source_session_id"] == api_plan["session_id"]


def test_cli_seeds_twice_and_prints_status_counts(database, settings, monkeypatch, capsys):
    monkeypatch.setattr(Settings, "load", classmethod(lambda cls: settings))
    monkeypatch.setattr(sys, "argv", [str(SEED_FILE), "--database", str(database)])

    assert seed.main() == 0
    first_output = capsys.readouterr().out
    assert "待办状态计数：pending=1 in_progress=1 blocked=1 completed=1 cancelled=1" in first_output

    assert seed.main() == 0
    second_output = capsys.readouterr().out
    assert f"数据库：{database}" in second_output
    assert f"项目 id：{seed.PROJECT_ID}" in second_output
    assert "待办状态计数：pending=1 in_progress=1 blocked=1 completed=1 cancelled=1" in second_output
    assert f"handoff id：{seed.HANDOFF_ID}（todo_id=" in second_output

    _, items = read_plan(database)
    assert len(items) == 5
    assert len(read_handoffs(database)) == 1


def test_cli_reports_failure_when_database_cannot_be_opened(tmp_path, settings, monkeypatch, capsys):
    directory_instead_of_file = tmp_path / "not-a-database"
    directory_instead_of_file.mkdir()
    monkeypatch.setattr(Settings, "load", classmethod(lambda cls: settings))
    monkeypatch.setattr(
        sys, "argv", [str(SEED_FILE), "--database", str(directory_instead_of_file)]
    )

    assert seed.main() == 1
    captured = capsys.readouterr()
    assert "演示数据写入失败：" in captured.err
    assert captured.out == ""


def test_bootstrap_imports_inserts_demo_directory_once():
    original = list(sys.path)
    try:
        sys.path[:] = [
            entry for entry in sys.path if Path(entry or ".").resolve() != seed.DEMO_DIRECTORY
        ]
        seed._bootstrap_imports()
        seed._bootstrap_imports()

        assert sys.path[0] == str(seed.DEMO_DIRECTORY)
        assert sys.path.count(str(seed.DEMO_DIRECTORY)) == 1
    finally:
        sys.path[:] = original


def test_resolve_database_falls_back_and_anchors_relative_paths(tmp_path):
    fallback = tmp_path / "fallback.sqlite3"

    assert seed.resolve_database(None, fallback) == fallback
    assert seed.resolve_database(str(fallback), fallback) == fallback

    relative = seed.resolve_database("data/demo.sqlite3", fallback)
    assert relative.is_absolute()
    assert relative == (seed.DEMO_DIRECTORY / "data" / "demo.sqlite3").resolve()

def test_seed_resets_demo_project_after_it_accumulated_activity(database, settings):
    asyncio.run(seed.run(database, settings))
    # 启动一次服务，让数据库具备 rooms/writing/studio_jobs 等运行期表结构。
    with open_demo("http://127.0.0.1:3425/v1", database):
        pass

    assert count_demo_activity(database) == {table: 0 for table in DEMO_ACTIVITY_SCOPE}

    seed_demo_activity(database)
    seeded_activity = count_demo_activity(database)
    assert seeded_activity == {
        "jobs": 2,
        "turns": 2,
        "artifacts": 1,
        "document_versions": 1,
        "session_tool_results": 1,
        "file_changes": 1,
        "chat_attachments": 1,
        "bindings": 1,
    }

    summary = asyncio.run(seed.run(database, settings))

    assert summary["counts"] == EXPECTED_DISTRIBUTION
    revision, items = read_plan(database)
    assert revision == 1
    assert len(items) == 5
    handoffs = read_handoffs(database)
    assert len(handoffs) == 1
    assert handoffs[0]["id"] == seed.HANDOFF_ID
    assert handoffs[0]["todo_id"] == summary["todo_id"]
    assert handoffs[0]["status"] == "failed"
    assert count_demo_activity(database) == {table: 0 for table in DEMO_ACTIVITY_SCOPE}

    collaboration = read_collaboration(database)
    assert collaboration["status"] == "running"
    assert collaboration["stage"] == "delegated_task"
    assert collaboration["mode"] == "preset"
    assert collaboration["title"] == seed.COLLABORATION_TITLE