import asyncio
from contextlib import asynccontextmanager
import json

import aiosqlite
import yaml

from nexora_demo.catalog import PRESETS_BY_ID, Catalog
from nexora_demo.plugins import (
    PLUGINS,
    PROJECT_TOOLS,
    TOOL_DETAILS,
    plugin_detail,
    skill_content,
    system_prompt,
)
from nexora_demo.project_tools import build_project_tools
from nexora_demo.store import ChatStore


LOCAL_CORE_SKILLS = ("architecture", "implementation", "review")
LOCAL_OPTIONAL_SKILLS = ("collaboration-plan", "handoff-report", "document-review")
LOCAL_SKILLS = (*LOCAL_CORE_SKILLS, *LOCAL_OPTIONAL_SKILLS)


@asynccontextmanager
async def open_store(tmp_path):
    database = tmp_path / "curated-capabilities.sqlite3"
    async with aiosqlite.connect(database, isolation_level=None) as connection:
        connection.row_factory = aiosqlite.Row
        store = ChatStore(connection)
        await store.setup()
        yield store


def run(tmp_path, scenario):
    async def execute():
        async with open_store(tmp_path) as store:
            await scenario(store)

    asyncio.run(execute())


def find_tool(tools, name):
    return next(tool for tool in tools if tool.name == name)


def agent(project_id, *, agent_id="developer", tool_ids=(), skill_ids=()):
    return {
        "id": agent_id,
        "project_id": project_id,
        "skill_ids": list(skill_ids),
        "tool_ids": list(tool_ids),
    }


def parse_frontmatter(content):
    lines = content.splitlines()
    assert lines[0] == "---"
    end = lines.index("---", 1)
    metadata = {}
    for line in lines[1:end]:
        key, value = line.split(":", 1)
        metadata[key.strip()] = value.strip()
    return metadata, "\n".join(lines[end + 1 :]).strip()


async def create_project_sessions(store, project_id):
    await store.execute(
        "INSERT INTO projects (id, name, auto_add, created_at) VALUES (?, ?, 0, ?)",
        (project_id, project_id, "2026-01-01T00:00:00+00:00"),
    )
    source = await store.create_session(project_id, "orchestrator")
    target = await store.create_session(project_id, "developer")
    return source["id"], target["id"]


async def create_collaboration(store, project_id, collaboration_id, source_session_id, title):
    await store.execute(
        """INSERT INTO collaborations
           (id, project_id, starter_session_id, orchestrator_session_id, title, request, status,
            stage, summary, created_at, mode)
           VALUES (?, ?, ?, NULL, ?, ?, 'running', 'delegated_task', NULL, ?, 'preset')""",
        (collaboration_id, project_id, source_session_id, title, title, "2026-01-01T00:00:00+00:00"),
    )


async def insert_artifact(store, project_id, collaboration_id, session_id, artifact_id, content):
    await store.execute(
        """INSERT INTO artifacts
           (id, project_id, collaboration_id, agent_id, session_id, name, kind, content, size, created_at)
           VALUES (?, ?, ?, 'developer', ?, ?, 'markdown', ?, ?, ?)""",
        (
            artifact_id,
            project_id,
            collaboration_id,
            session_id,
            f"{artifact_id}.md",
            content,
            len(content.encode("utf-8")),
            "2026-01-01T00:00:00+00:00",
        ),
    )


async def seed_handoff(
    store,
    *,
    project_id,
    collaboration_id,
    source_session_id,
    target_session_id,
    suffix,
    reason,
    result=None,
    error=None,
    status="completed",
):
    source_artifact_id = f"source-{suffix}"
    result_artifact_id = f"result-{suffix}"
    handoff_id = f"handoff-{suffix}"
    await insert_artifact(
        store, project_id, collaboration_id, target_session_id, source_artifact_id, f"输入 {suffix}"
    )
    if result is not None:
        await insert_artifact(
            store, project_id, collaboration_id, target_session_id, result_artifact_id, result
        )
    await store.execute(
        """INSERT INTO handoffs
           (id, project_id, collaboration_id, source_session_id, source_agent_id, target_agent_id,
            target_session_id, artifact_id, stage, status, reason, error, created_at, source_job_id)
           VALUES (?, ?, ?, ?, 'orchestrator', 'developer', ?, ?, 'delegated_task', ?, ?, ?, ?, NULL)""",
        (
            handoff_id,
            project_id,
            collaboration_id,
            source_session_id,
            target_session_id,
            source_artifact_id,
            status,
            reason,
            error,
            "2026-01-01T00:00:00+00:00",
        ),
    )
    job_id = await store.execute(
        """INSERT INTO jobs
           (session_id, collaboration_id, handoff_id, artifact_id, stage, prompt, visible_prompt,
            report_failure, queue_position, status, error, created_at)
           VALUES (?, ?, ?, ?, 'delegated_task', ?, 0, 0, ?, 'completed', NULL, ?)""",
        (
            target_session_id,
            collaboration_id,
            handoff_id,
            source_artifact_id,
            reason,
            1,
            "2026-01-01T00:00:00+00:00",
        ),
    )
    await store.execute(
        """INSERT INTO turns
           (session_id, prompt, reply, checkpoint_id, created_at, job_id, visible_prompt,
            artifact_id, process_json)
           VALUES (?, ?, ?, ?, ?, ?, 0, ?, NULL)""",
        (
            target_session_id,
            reason,
            result or "",
            f"checkpoint-{suffix}",
            "2026-01-01T00:00:00+00:00",
            job_id,
            result_artifact_id if result is not None else None,
        ),
    )
    return {
        "handoff_id": handoff_id,
        "result_artifact_id": result_artifact_id if result is not None else None,
    }


def test_local_skills_are_previewable_readable_and_not_enabled_by_default(tmp_path):
    async def scenario(store):
        catalog = Catalog(store, "test-model")
        await catalog.setup()
        project_agents = {item["id"]: item for item in await catalog.agents("nexora")}
        assert project_agents["architect"]["skill_ids"] == ["architecture"]
        assert project_agents["developer"]["skill_ids"] == ["implementation"]
        assert project_agents["reviewer"]["skill_ids"] == ["review"]

        enabled_by_default = {
            skill_id for item in project_agents.values() for skill_id in item["skill_ids"]
        }
        assert set(LOCAL_OPTIONAL_SKILLS).isdisjoint(enabled_by_default)
        default_tools = {
            tool_id for item in project_agents.values() for tool_id in item["tool_ids"]
        }
        assert "list_project_handoffs" not in default_tools

        for skill_id in LOCAL_SKILLS:
            assert skill_id in PLUGINS
            detail = plugin_detail(skill_id)
            assert detail is not None
            assert detail["kind"] == "skill"
            content = detail["content"]
            metadata, body = parse_frontmatter(content)
            assert metadata["name"] == skill_id
            assert metadata["description"]
            assert body.strip()
            assert skill_content(skill_id) == content

        architect = project_agents["architect"]
        tools = build_project_tools(store, architect, tmp_path, allow_delegation=False)
        read_skill = find_tool(tools, "read_agent_skill")
        assert read_skill.func(skill_id="architecture") == skill_content("architecture")

    run(tmp_path, scenario)


def test_list_project_handoffs_is_visible_and_registered_only_by_tool_ids(tmp_path):
    async def scenario(store):
        detail = plugin_detail("list_project_handoffs")
        assert detail is not None
        assert detail["kind"] == "tool"
        assert "list_project_handoffs" in PROJECT_TOOLS
        assert detail["description"] == TOOL_DETAILS["list_project_handoffs"]

        disabled = build_project_tools(
            store, agent("nexora", tool_ids=["project_overview"]), tmp_path, allow_delegation=False
        )
        assert {tool.name for tool in disabled} == {"project_overview"}

        enabled = build_project_tools(
            store,
            agent("nexora", tool_ids=["project_overview", "list_project_handoffs"]),
            tmp_path,
            allow_delegation=False,
        )
        assert {tool.name for tool in enabled} == {"project_overview", "list_project_handoffs"}

        orchestrator = build_project_tools(
            store,
            agent("nexora", agent_id="orchestrator", tool_ids=["get_project_handoff"]),
            tmp_path,
            allow_delegation=False,
        )
        assert {tool.name for tool in orchestrator} == {"get_project_handoff"}

    run(tmp_path, scenario)


def test_tool_details_expose_signature_annotations_without_implementation_body():
    for tool_id in PROJECT_TOOLS:
        detail = plugin_detail(tool_id)
        assert detail is not None
        contract = detail["tool_function"]
        assert contract["name"] == tool_id
        assert contract["decorators"] == ["@tool"]
        assert contract["signature"].startswith(("def ", "async def "))
        assert "\n" not in contract["signature"]
        assert "content" not in detail
        assert all(parameter["name"] != "runtime" for parameter in contract["parameters"])

    artifact = plugin_detail("read_project_artifact")["tool_function"]
    assert artifact["is_async"] is True
    assert artifact["returns"] == "str"
    assert artifact["parameters"] == [
        {
            "name": "artifact_id",
            "annotation": "str",
            "default": None,
            "required": True,
        },
        {
            "name": "offset",
            "annotation": "int",
            "default": "0",
            "required": False,
        },
        {
            "name": "limit",
            "annotation": "int",
            "default": "0",
            "required": False,
        },
    ]
    assert "next_offset" in artifact["docstring"]


def test_list_project_handoffs_filters_scope_and_locates_turn_result_artifact(tmp_path):
    async def scenario(store):
        source_a, target_a = await create_project_sessions(store, "project-a")
        source_b, target_b = await create_project_sessions(store, "project-b")
        await create_collaboration(store, "project-a", "collab-a1", source_a, "接口核对")
        await create_collaboration(store, "project-a", "collab-a2", source_a, "发布核对")
        await create_collaboration(store, "project-b", "collab-b1", source_b, "其他项目")
        first = await seed_handoff(
            store,
            project_id="project-a",
            collaboration_id="collab-a1",
            source_session_id=source_a,
            target_session_id=target_a,
            suffix="a1",
            reason="核对接口边界",
            result="接口边界已核对，发现一项待修复问题。",
        )
        await seed_handoff(
            store,
            project_id="project-a",
            collaboration_id="collab-a1",
            source_session_id=source_a,
            target_session_id=target_a,
            suffix="a2",
            reason="补充失败场景",
            error="缺少失败场景的验收条件。",
            status="failed",
        )
        await seed_handoff(
            store,
            project_id="project-a",
            collaboration_id="collab-a2",
            source_session_id=source_a,
            target_session_id=target_a,
            suffix="a3",
            reason="核对发布说明",
            result="发布说明可读取。",
        )
        await seed_handoff(
            store,
            project_id="project-b",
            collaboration_id="collab-b1",
            source_session_id=source_b,
            target_session_id=target_b,
            suffix="b1",
            reason="不应出现在 project-a",
            result="跨项目结果",
        )

        tool = find_tool(
            build_project_tools(
                store,
                agent("project-a", tool_ids=["list_project_handoffs"]),
                tmp_path,
                allow_delegation=False,
            ),
            "list_project_handoffs",
        )
        recent = json.loads(await tool.coroutine())
        assert [item["handoff_id"] for item in recent["handoffs"]] == [
            "handoff-a3",
            "handoff-a2",
            "handoff-a1",
        ]
        by_id = {item["handoff_id"]: item for item in recent["handoffs"]}
        assert by_id["handoff-a1"] == {
            "handoff_id": "handoff-a1",
            "collaboration_id": "collab-a1",
            "todo_id": None,
            "source_agent_id": "orchestrator",
            "target_agent_id": "developer",
            "target_session_id": target_a,
            "status": "completed",
            "task_summary": "核对接口边界",
            "result_summary": "接口边界已核对，发现一项待修复问题。",
            "result_artifact_id": first["result_artifact_id"],
        }
        assert by_id["handoff-a2"]["status"] == "failed"
        assert by_id["handoff-a2"]["result_summary"] == "缺少失败场景的验收条件。"
        assert "result_artifact_id" not in by_id["handoff-a2"]

        filtered = json.loads(await tool.coroutine(collaboration_id="collab-a1"))
        assert [item["handoff_id"] for item in filtered["handoffs"]] == [
            "handoff-a2",
            "handoff-a1",
        ]
        assert all(item["collaboration_id"] == "collab-a1" for item in filtered["handoffs"])

        other_project = json.loads(await tool.coroutine(collaboration_id="collab-b1"))
        assert other_project["handoffs"] == []
        assert other_project["error"] == "当前项目中找不到该协作。"
        assert "handoff-b1" not in json.dumps(other_project, ensure_ascii=False)

        missing = json.loads(await tool.coroutine(collaboration_id="missing"))
        assert missing["handoffs"] == []
        assert missing["error"] == "当前项目中找不到该协作。"

    run(tmp_path, scenario)


def test_list_project_handoffs_defaults_to_twenty_most_recent(tmp_path):
    async def scenario(store):
        source, target = await create_project_sessions(store, "project-a")
        await create_collaboration(store, "project-a", "collab-a1", source, "批量核对")
        for index in range(1, 23):
            await seed_handoff(
                store,
                project_id="project-a",
                collaboration_id="collab-a1",
                source_session_id=source,
                target_session_id=target,
                suffix=f"bulk-{index:02d}",
                reason=f"任务 {index}",
                result=f"结果 {index}",
            )
        tool = find_tool(
            build_project_tools(
                store,
                agent("project-a", tool_ids=["list_project_handoffs"]),
                tmp_path,
                allow_delegation=False,
            ),
            "list_project_handoffs",
        )
        recent = json.loads(await tool.coroutine())
        assert len(recent["handoffs"]) == 20
        assert [item["handoff_id"] for item in recent["handoffs"]] == [
            f"handoff-bulk-{index:02d}" for index in range(22, 2, -1)
        ]
        limited = json.loads(await tool.coroutine(limit=3))
        assert [item["handoff_id"] for item in limited["handoffs"]] == [
            "handoff-bulk-22",
            "handoff-bulk-21",
            "handoff-bulk-20",
        ]

    run(tmp_path, scenario)


def test_read_project_artifact_defaults_to_first_page_and_supports_bounded_pages(tmp_path):
    async def scenario(store):
        source_a, target_a = await create_project_sessions(store, "project-a")
        source_b, target_b = await create_project_sessions(store, "project-b")
        await create_collaboration(store, "project-a", "collab-a1", source_a, "长报告")
        await create_collaboration(store, "project-b", "collab-b1", source_b, "其他报告")
        content = "0123456789" * 8_000
        await insert_artifact(
            store, "project-a", "collab-a1", target_a, "artifact-long", content
        )
        await insert_artifact(
            store, "project-b", "collab-b1", target_b, "artifact-other", "其他项目内容"
        )
        tool = find_tool(
            build_project_tools(
                store,
                agent("project-a", tool_ids=["read_project_artifact"]),
                tmp_path,
                allow_delegation=False,
            ),
            "read_project_artifact",
        )

        first = json.loads(await tool.coroutine(artifact_id="artifact-long"))
        assert first["name"] == "artifact-long.md"
        assert first["content"] == content[:12_000]
        assert first["offset"] == 0
        assert first["limit"] == 12_000
        assert first["total_characters"] == 80_000
        assert first["next_offset"] == 12_000
        assert first["has_more"] is True

        second = json.loads(
            await tool.coroutine(artifact_id="artifact-long", offset=12_000, limit=20_000)
        )
        assert second["content"] == content[12_000:32_000]
        assert second["offset"] == 12_000
        assert second["limit"] == 20_000
        assert second["next_offset"] == 32_000
        assert second["has_more"] is True

        oversized = json.loads(
            await tool.coroutine(artifact_id="artifact-long", offset=40_000, limit=50_000)
        )
        assert oversized["content"] == content[40_000:60_000]
        assert oversized["limit"] == 20_000
        assert oversized["next_offset"] == 60_000

        zero_limit = json.loads(
            await tool.coroutine(artifact_id="artifact-long", offset=-5, limit=0)
        )
        assert zero_limit["content"] == content[:12_000]
        assert zero_limit["offset"] == 0
        assert zero_limit["limit"] == 12_000

        at_end = json.loads(await tool.coroutine(artifact_id="artifact-long", offset=80_000))
        assert at_end["content"] == ""
        assert at_end["offset"] == 80_000
        assert at_end["has_more"] is False
        assert at_end["next_offset"] is None

        beyond_end = json.loads(await tool.coroutine(artifact_id="artifact-long", offset=90_000))
        assert beyond_end["content"] == ""
        assert beyond_end["offset"] == 80_000
        assert beyond_end["has_more"] is False

        isolated = await tool.coroutine(artifact_id="artifact-other")
        assert isolated == "当前项目中找不到该产物。"

    run(tmp_path, scenario)


def test_system_prompt_mentions_only_enabled_capabilities_and_keeps_identity():
    instruction = "核对输入约束并说明验收证据。"
    only_artifact = {
        "id": "reviewer",
        "name": "Reviewer",
        "role": "方案与代码审查",
        "instruction": instruction,
        "tool_ids": ["project_overview", "read_project_artifact"],
        "skill_ids": ["architecture"],
        "subagents_enabled": False,
    }
    artifact_prompt = system_prompt(only_artifact)
    assert "方案与代码审查" in artifact_prompt
    assert instruction in artifact_prompt
    assert "read_project_artifact" in artifact_prompt
    assert "artifact_id" in artifact_prompt
    assert "read_agent_skill" in artifact_prompt
    assert "architecture" in artifact_prompt
    for disabled in (
        "list_project_handoffs",
        "delegate_project_agent",
        "get_project_handoff",
        "execute",
        "write_project_file",
    ):
        assert disabled not in artifact_prompt

    handoff_agent = {
        **only_artifact,
        "tool_ids": ["list_project_handoffs"],
        "skill_ids": [],
    }
    handoff_prompt = system_prompt(handoff_agent)
    assert "list_project_handoffs" in handoff_prompt
    assert "结果产物" in handoff_prompt
    for disabled in (
        "project_overview",
        "read_project_artifact",
        "read_agent_skill",
        "delegate_project_agent",
        "get_project_handoff",
        "execute",
        "write_project_file",
    ):
        assert disabled not in handoff_prompt

    orchestrator = {
        **only_artifact,
        "id": "orchestrator",
        "name": "Orchestrator",
        "role": "项目调度",
        "tool_ids": [
            "project_overview",
            "delegate_project_agent",
            "get_project_handoff",
        ],
        "skill_ids": [],
        "subagents_enabled": True,
    }
    orchestrator_prompt = system_prompt(orchestrator)
    assert "delegate_project_agent" in orchestrator_prompt
    assert "wait_for_handoff_report" in orchestrator_prompt
    for disabled in ("list_project_handoffs", "read_project_artifact", "read_agent_skill"):
        assert disabled not in orchestrator_prompt

    child_prompt = system_prompt(orchestrator, subagent=True)
    assert "delegate_project_agent" not in child_prompt
    assert "子任务" in child_prompt

    stale_developer = {
        **only_artifact,
        "tool_ids": ["delegate_project_agent", "get_project_handoff"],
        "skill_ids": [],
    }
    stale_prompt = system_prompt(stale_developer)
    assert "delegate_project_agent" not in stale_prompt
    assert "get_project_handoff" not in stale_prompt


def test_disabled_launch_skill_removes_room_tool_and_prompt_guidance(tmp_path):
    coordinator = {**PRESETS_BY_ID["orchestrator"], "skill_ids": [], "subagents_enabled": False, "project_id": "nexora"}
    tools = build_project_tools(None, coordinator, tmp_path, allow_delegation=True)
    assert "start_project_room" not in {item.name for item in tools}
    assert "start_project_room" not in system_prompt(coordinator)

    coordinator["skill_ids"] = ["room-launch"]
    tools = build_project_tools(None, coordinator, tmp_path, allow_delegation=True, allow_room_open=False)
    names = {item.name for item in tools}
    assert "read_agent_skill" in names
    assert "start_project_room" not in system_prompt(coordinator, available_tools=names)


def test_writing_agent_discovers_its_skill_without_inlining_the_body():
    writer = {**PRESETS_BY_ID["scene-writer"], "subagents_enabled": False}
    body = skill_content("scene-writing")
    description = yaml.safe_load(body.split("---", 2)[1])["description"]
    assert plugin_detail("scene-writing")["description"] == description
    prompt = system_prompt(writer)
    assert description in prompt
    assert "read_agent_skill" in prompt
    assert body not in prompt
