import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import json

import aiosqlite
from fastapi import HTTPException
import pytest
from langchain.tools import ToolRuntime

from nexora_demo.catalog import Catalog
from nexora_demo.gateway import GatewayChatOpenAI
from nexora_demo.library_drafts import (
    LibraryDraftDecision,
    build_library_tools,
    decide_library_draft,
    library_drafts_by_message,
    persist_library_drafts,
)
from nexora_demo.library_models import (
    AgentSettings,
    CreateAgent,
    validate_plugins,
)
from nexora_demo.store import ChatStore


@asynccontextmanager
async def open_demo(tmp_path):
    database = tmp_path / "daily-library.sqlite3"
    async with aiosqlite.connect(database, isolation_level=None) as connection:
        connection.row_factory = aiosqlite.Row
        store = ChatStore(connection)
        await store.setup()
        catalog = Catalog(store, "deepseek-default")
        await catalog.setup()
        yield store, catalog


@dataclass
class DailyContext:
    daily_session_id: str | None
    library_drafts: list[dict]


def tool_runtime(context):
    return ToolRuntime(
        state={},
        context=context,
        config={},
        stream_writer=lambda _event: None,
        tool_call_id="test-call",
        store=None,
    )


def find_tool(tools, name):
    return next(tool for tool in tools if tool.name == name)


async def invoke(tool, context, **arguments):
    result = await tool.coroutine(runtime=tool_runtime(context), **arguments)
    return json.loads(result)


async def complete_turn(store, session_id, drafts=None, *, status="completed"):
    job_id = await store.enqueue(session_id, "创建待确认的库变更")
    await store.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job_id,))
    job = await store.one("SELECT * FROM jobs WHERE id = ?", (job_id,))
    async with store.transaction():
        await store.save_turn(job, "已整理为待确认变更。", f"checkpoint-{job_id}", None)
        if drafts is not None:
            await persist_library_drafts(store, job_id, drafts)
        await store.execute("UPDATE jobs SET status = ? WHERE id = ?", (status, job_id))
    return job_id


def run(tmp_path, scenario):
    async def execute():
        async with open_demo(tmp_path) as resources:
            await scenario(*resources)

    asyncio.run(execute())


def test_shared_models_preserve_existing_validation():
    with pytest.raises(ValueError):
        CreateAgent(name="   ", role=" 核对 ", instruction="完成核对。")
    agent = CreateAgent(name=" 新角色 ", role=" 核对 ", instruction=" 完成核对。 ")
    assert agent.name == "新角色"
    assert agent.role == "核对"
    assert agent.instruction == "完成核对。"
    assert AgentSettings(reasoning="high").reasoning == "high"

    with pytest.raises(HTTPException) as invalid_plugin:
        validate_plugins({"skill_ids": ["missing"]})
    assert invalid_plugin.value.status_code == 422

    with pytest.raises(HTTPException) as delegated:
        validate_plugins({"tool_ids": ["delegate_project_agent"]})
    assert delegated.value.status_code == 422
    assert validate_plugins(
        {"tool_ids": ["delegate_project_agent"]}, agent_id="orchestrator"
    )["tool_ids"] == ["delegate_project_agent"]


def test_tools_are_chatopenai_compatible_and_only_work_in_daily_sessions(tmp_path):
    async def scenario(store, catalog):
        tools = build_library_tools(store, catalog)
        assert {tool.name for tool in tools} == {
            "search_library",
            "read_library_agent",
            "read_library_combination",
            "list_library_options",
            "draft_agent_template",
            "draft_agent_template_update",
            "draft_agent_combination",
        }
        for tool in tools:
            assert "runtime" in tool._injected_args_keys

        model = GatewayChatOpenAI(
            model="deepseek-v4.1-flash",
            base_url="http://127.0.0.1:1/v1",
            api_key="test",
            use_responses_api=False,
        )
        bound = model.bind_tools(tools)
        schemas = {
            schema["function"]["name"]: schema["function"]["parameters"]
            for schema in bound.kwargs["tools"]
        }
        assert set(schemas) == {tool.name for tool in tools}
        assert schemas["draft_agent_template"]["properties"]["name"]["type"] == "string"
        assert "runtime" not in schemas["draft_agent_template_update"]["properties"]

        session = await store.create_session("nexora", "architect")
        draft_tool = find_tool(tools, "draft_agent_template")
        blocked = await invoke(
            draft_tool,
            DailyContext(daily_session_id=None, library_drafts=[]),
            name="不可创建",
            role="测试",
            instruction="不应创建。",
        )
        assert blocked["status"] == "error"

        context = DailyContext(daily_session_id=session["id"], library_drafts=[])
        library_before_draft = await catalog.library()
        drafted = await invoke(
            draft_tool,
            context,
            name="  配置核对 ",
            role=" 核对配置 ",
            instruction=" 核对工具和技能配置。 ",
            skill_ids=["verification-before-completion"],
            tool_ids=["project_overview"],
        )
        assert drafted == {"id": context.library_drafts[0]["id"], "status": "pending"}
        record = context.library_drafts[0]
        assert set(record) == {
            "id",
            "kind",
            "target_agent_id",
            "title",
            "payload",
            "before",
            "status",
        }
        assert record["kind"] == "create_agent"
        assert record["target_agent_id"] is None
        assert record["payload"]["name"] == "配置核对"
        assert record["payload"]["model"] == ""
        assert record["before"] is None
        assert await catalog.library() == library_before_draft

        invalid = await invoke(
            draft_tool,
            context,
            name="错误配置",
            role="测试",
            instruction="不应创建。",
            tool_ids=["delegate_project_agent"],
        )
        assert invalid["status"] == "error"
        assert len(context.library_drafts) == 1
        assert await catalog.library() == library_before_draft

        update_tool = find_tool(tools, "draft_agent_template_update")
        rejected = await invoke(
            update_tool,
            context,
            target_agent_id="reviewer",
            tool_ids=["delegate_project_agent"],
        )
        assert rejected["status"] == "error"
        assert len(context.library_drafts) == 1

        searched = await invoke(find_tool(tools, "search_library"), context, query="review")
        assert any(
            item["type"] == "agent" and item["id"] == "reviewer"
            for item in searched["items"]
        )
        detail = await invoke(find_tool(tools, "read_library_agent"), context, agent_id="reviewer")
        assert detail["agent"]["id"] == "reviewer"
        assert detail["agent"]["model"] == ""
        options = await invoke(find_tool(tools, "list_library_options"), context)
        assert any(item["id"] == "project_overview" for item in options["options"])

    run(tmp_path, scenario)


def test_create_draft_can_be_saved_with_review_edits_and_is_idempotent(tmp_path):
    async def scenario(store, catalog):
        session = await store.create_session("nexora", "architect")
        other_session = await store.create_session("nexora", "developer")
        context = DailyContext(session["id"], [])
        tools = build_library_tools(store, catalog)
        drafted = await invoke(
            find_tool(tools, "draft_agent_template"),
            context,
            name="发布核对",
            role="交付核对",
            instruction="核对发布结果。",
        )
        record = context.library_drafts[0]
        job_id = await complete_turn(store, session["id"], context.library_drafts)

        async with store.lock:
            by_message = await asyncio.wait_for(
                library_drafts_by_message(store, session["id"]), timeout=1
            )
        assert by_message == {f"job-{job_id}-assistant": [record]}
        assert await library_drafts_by_message(store, other_session["id"]) == {}
        with pytest.raises(HTTPException) as wrong_session:
            await decide_library_draft(
                store,
                catalog,
                other_session["id"],
                drafted["id"],
                LibraryDraftDecision(action="save"),
            )
        assert wrong_session.value.status_code == 404

        edited = {
            **record["payload"],
            "name": "发布验收核对",
            "instruction": "核对发布结果并说明证据。",
        }
        saved = await decide_library_draft(
            store,
            catalog,
            session["id"],
            drafted["id"],
            LibraryDraftDecision(action="save", payload=edited),
        )
        assert saved["status"] == "applied"
        agents = (await catalog.library())["agents"]
        created = next(agent for agent in agents if agent["name"] == "发布验收核对")
        assert created["instruction"] == "核对发布结果并说明证据。"
        assert await catalog.template(created["id"]) is not None

        repeated = await decide_library_draft(
            store,
            catalog,
            session["id"],
            drafted["id"],
            LibraryDraftDecision(action="save"),
        )
        assert repeated == saved
        with pytest.raises(HTTPException) as second_action:
            await decide_library_draft(
                store,
                catalog,
                session["id"],
                drafted["id"],
                LibraryDraftDecision(action="discard"),
            )
        assert second_action.value.status_code == 409
        assert len([agent for agent in (await catalog.library())["agents"] if agent["name"] == "发布验收核对"]) == 1

    run(tmp_path, scenario)


def test_discard_keeps_library_unchanged_and_finalizes_idempotently(tmp_path):
    async def scenario(store, catalog):
        session = await store.create_session("nexora", "architect")
        context = DailyContext(session["id"], [])
        tools = build_library_tools(store, catalog)
        await invoke(
            find_tool(tools, "draft_agent_template"),
            context,
            name="仅草稿",
            role="测试",
            instruction="不要保存。",
        )
        draft_id = context.library_drafts[0]["id"]
        await complete_turn(store, session["id"], context.library_drafts)
        before = await catalog.library()

        with pytest.raises(HTTPException) as invalid_edit:
            await decide_library_draft(
                store,
                catalog,
                session["id"],
                draft_id,
                LibraryDraftDecision(
                    action="save",
                    payload={
                        **context.library_drafts[0]["payload"],
                        "name": "   ",
                    },
                ),
            )
        assert invalid_edit.value.status_code == 422
        assert await catalog.library() == before

        discarded = await decide_library_draft(
            store,
            catalog,
            session["id"],
            draft_id,
            LibraryDraftDecision(action="discard"),
        )
        assert discarded["status"] == "discarded"
        assert await catalog.library() == before
        repeated = await decide_library_draft(
            store,
            catalog,
            session["id"],
            draft_id,
            LibraryDraftDecision(action="discard"),
        )
        assert repeated == discarded
        with pytest.raises(HTTPException) as retry_as_save:
            await decide_library_draft(
                store,
                catalog,
                session["id"],
                draft_id,
                LibraryDraftDecision(action="save"),
            )
        assert retry_as_save.value.status_code == 409

    run(tmp_path, scenario)


def test_combination_requires_existing_agents_and_saves_after_confirmation(tmp_path):
    async def scenario(store, catalog):
        session = await store.create_session("nexora", "architect")
        context = DailyContext(session["id"], [])
        tools = build_library_tools(store, catalog)
        combination_tool = find_tool(tools, "draft_agent_combination")

        missing = await invoke(
            combination_tool,
            context,
            name="无效组合",
            agent_ids=["architect", "missing-agent"],
        )
        assert missing["status"] == "error"
        assert context.library_drafts == []

        drafted = await invoke(
            combination_tool,
            context,
            name="核对组合",
            agent_ids=["architect", "reviewer", "architect"],
        )
        assert drafted["status"] == "pending"
        record = context.library_drafts[0]
        assert record["kind"] == "create_combination"
        assert record["payload"]["agent_ids"] == ["architect", "reviewer"]
        await complete_turn(store, session["id"], context.library_drafts)

        with pytest.raises(HTTPException) as missing_edit:
            await decide_library_draft(
                store,
                catalog,
                session["id"],
                drafted["id"],
                LibraryDraftDecision(
                    action="save",
                    payload={
                        "name": "不存在的组合",
                        "agent_ids": ["architect", "missing-agent"],
                    },
                ),
            )
        assert missing_edit.value.status_code == 404
        assert not any(
            item["name"] == "不存在的组合"
            for item in (await catalog.library())["combinations"]
        )

        saved = await decide_library_draft(
            store,
            catalog,
            session["id"],
            drafted["id"],
            LibraryDraftDecision(
                action="save",
                payload={"name": "发布核对组合", "agent_ids": ["architect", "developer"]},
            ),
        )
        assert saved["status"] == "applied"
        combinations = (await catalog.library())["combinations"]
        combination = next(item for item in combinations if item["name"] == "发布核对组合")
        assert combination["agent_ids"] == ["architect", "developer"]
        repeated = await decide_library_draft(
            store,
            catalog,
            session["id"],
            drafted["id"],
            LibraryDraftDecision(action="save"),
        )
        assert repeated == saved

    run(tmp_path, scenario)


def test_template_update_uses_optimistic_fields_and_leaves_instances_untouched(tmp_path):
    async def scenario(store, catalog):
        session = await store.create_session("nexora", "architect")
        context = DailyContext(session["id"], [])
        tools = build_library_tools(store, catalog)
        update_tool = find_tool(tools, "draft_agent_template_update")
        instance_before = await catalog.agent("nexora", "reviewer")
        raw_before = await catalog.template("reviewer")

        first = await invoke(
            update_tool,
            context,
            target_agent_id="reviewer",
            instruction="只检查可以复现的问题。",
        )
        first_record = context.library_drafts[0]
        assert first_record["before"] == raw_before
        assert first_record["payload"] == {"instruction": "只检查可以复现的问题。"}
        await complete_turn(store, session["id"], context.library_drafts)

        async with store.transaction():
            await catalog.configure_template("reviewer", {"model": "deepseek-live-edit"})
        saved = await decide_library_draft(
            store,
            catalog,
            session["id"],
            first["id"],
            LibraryDraftDecision(
                action="save",
                payload={
                    "instruction": "只检查可以复现且有证据的问题。",
                    "id": "replacement-id",
                    "name": "不应改名",
                    "role": "不应改角色",
                },
            ),
        )
        assert saved["status"] == "applied"
        updated = await catalog.template("reviewer")
        assert updated["id"] == "reviewer"
        assert updated["name"] == raw_before["name"]
        assert updated["role"] == raw_before["role"]
        assert updated["instruction"] == "只检查可以复现且有证据的问题。"
        assert updated["model"] == "deepseek-live-edit"
        instance_after = await catalog.agent("nexora", "reviewer")
        assert instance_after == instance_before

        context.library_drafts = []
        conflict_draft = await invoke(
            update_tool,
            context,
            target_agent_id="reviewer",
            instruction="使用草稿里的说明。",
        )
        await complete_turn(store, session["id"], context.library_drafts)
        with pytest.raises(HTTPException) as delegated_edit:
            await decide_library_draft(
                store,
                catalog,
                session["id"],
                conflict_draft["id"],
                LibraryDraftDecision(
                    action="save",
                    payload={"tool_ids": ["delegate_project_agent"]},
                ),
            )
        assert delegated_edit.value.status_code == 422
        async with store.transaction():
            await catalog.configure_template("reviewer", {"instruction": "另一处实时修改。"})
        with pytest.raises(HTTPException) as conflict:
            await decide_library_draft(
                store,
                catalog,
                session["id"],
                conflict_draft["id"],
                LibraryDraftDecision(action="save"),
            )
        assert conflict.value.status_code == 409
        assert (await catalog.template("reviewer"))["instruction"] == "另一处实时修改。"

        context.library_drafts = []
        missing = await invoke(
            update_tool,
            context,
            target_agent_id="missing-agent",
            instruction="不应创建草稿。",
        )
        assert missing["status"] == "error"
        assert context.library_drafts == []
        assert AgentSettings.model_validate({"id": "replacement", "instruction": "说明"}).model_dump(
            exclude_none=True
        ) == {"instruction": "说明"}

    run(tmp_path, scenario)
