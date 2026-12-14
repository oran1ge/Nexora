import asyncio
import json

import pytest
from langchain.tools import ToolRuntime

from nexora_demo.catalog import Catalog
from nexora_demo.collaboration_plan import TodoChange, read_plan, update_plan
from nexora_demo.delegation import DelegationRejected
from nexora_demo.project_tools import AgentRunContext, build_project_tools
from nexora_demo.runtime import AgentReplyError
from nexora_demo.scheduler import Scheduler, WorkflowConflict
from test_collaboration_plan import open_store


HANDOFF_METADATA_PREFIX = "后台 Handoff 记录\n```json\n"


def handoff_record(prompt: str) -> dict:
    assert prompt.startswith((
        "来自项目成员的 Handoff 回执",
        "来自调度 Agent 的 Handoff 任务",
    ))
    start = prompt.index(HANDOFF_METADATA_PREFIX) + len(HANDOFF_METADATA_PREFIX)
    record, _ = json.JSONDecoder().raw_decode(prompt[start:])
    assert isinstance(record, dict)
    return record


def handoff_task_text(prompt: str) -> str:
    return prompt.split("\n\n原始任务\n", 1)[1].split("\n\n", 1)[0]


async def start_dispatch(store, project_id="nexora", prompt="核对接口"):
    async with store.transaction():
        origin = await store.create_session(project_id, "orchestrator")
        plan = await update_plan(store, origin["id"], 0, [TodoChange(title="核对接口", status="in_progress")])
        job_id = await store.enqueue(origin["id"], prompt)
        await store.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job_id,))
    return origin, job_id, plan["items"][0]["id"]


def test_retries_with_the_same_dispatch_key_open_only_one_session(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "dispatch.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            _, job_id, todo_id = await start_dispatch(store)
            workspace = tmp_path.resolve()
            first_file = str(workspace / "design.md")

            async def dispatch(key, task="核对同一个接口", path=first_file):
                return await scheduler.delegate_agent(
                    job_id, "developer", task, None, todo_id=todo_id, new_session=True, dispatch_key=key,
                    workspace=workspace, input_file_paths=[path],
                )

            with pytest.raises(DelegationRejected, match="绝对路径"):
                await dispatch("first", path="design.md")
            with pytest.raises(DelegationRejected, match="超出了项目工作目录"):
                await dispatch("first", path=str(workspace.parent / "unrelated.md"))
            first, retry = await asyncio.gather(dispatch("first"), dispatch("first"))
            assert first == retry
            second = await dispatch("second")
            assert first["handoff_id"] != second["handoff_id"]
            assert first["session_id"] != second["session_id"]
            with pytest.raises(DelegationRejected, match="派发键已用于不同"):
                await dispatch("first", "改查另一个接口")
            with pytest.raises(DelegationRejected, match="派发键已用于不同"):
                await dispatch("first", path=str(workspace / "different.md"))
            receipts = await store.all("SELECT target_session_id FROM handoffs ORDER BY rowid")
            assert [row["target_session_id"] for row in receipts] == [first["session_id"], second["session_id"]]

    asyncio.run(scenario())


def test_dispatch_rejects_a_foreign_todo_or_mismatched_target_session(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "scope.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            await catalog.create_project("另一个项目", ["developer"], project_id="another")
            scheduler = Scheduler(store, catalog, None)
            _, job_id, todo_id = await start_dispatch(store)
            _, _, other_todo = await start_dispatch(store, "another")
            local = await store.create_session("nexora", "developer")
            foreign = await store.create_session("another", "developer")
            wrong_role = await store.create_session("nexora", "architect")

            with pytest.raises(DelegationRejected, match="待办不属于"):
                await scheduler.delegate_agent(job_id, "developer", "读报告", None, todo_id=other_todo)
            for invalid in (foreign, wrong_role):
                with pytest.raises(DelegationRejected, match="目标会话必须属于"):
                    await scheduler.delegate_agent(
                        job_id, "developer", "读报告", None, todo_id=todo_id, target_session_id=invalid["id"],
                    )
            with pytest.raises(DelegationRejected, match="指定已有会话或新建会话"):
                await scheduler.delegate_agent(
                    job_id, "developer", "读报告", None, todo_id=todo_id,
                    target_session_id=local["id"], new_session=True,
                )
            assert await store.all("SELECT id FROM handoffs") == []
            assert await store.all("SELECT id FROM collaborations") == []

    asyncio.run(scenario())


def test_missing_member_approval_preserves_the_todo_and_creates_one_target_session(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "approval.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            await catalog.create_project("待审批", [], project_id="approval")
            scheduler = Scheduler(store, catalog, None)
            _, job_id, todo_id = await start_dispatch(store, "approval")
            pending = await scheduler.delegate_agent(
                job_id, "reviewer", "审查接口", None, todo_id=todo_id, new_session=True,
            )
            assert pending["status"] == "needs_confirmation" and pending["session_id"] is None
            confirmed = await scheduler.decide(pending["handoff_id"], True)
            repeated = await scheduler.decide(pending["handoff_id"], True)
            assert confirmed == repeated
            assert confirmed["todo_id"] == todo_id and confirmed["status"] == "queued"
            sessions = await store.list_sessions("approval")
            assert [session["id"] for session in sessions if session["agent_id"] == "reviewer"] == [
                confirmed["target_session_id"],
            ]
            assert len(await store.all("SELECT id FROM jobs WHERE handoff_id = ?", (pending["handoff_id"],))) == 1

    asyncio.run(scenario())


def test_user_input_during_a_report_turn_blocks_stale_plan_writes_and_dispatches(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "stale.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            origin, job_id, todo_id = await start_dispatch(store)
            receipt = await scheduler.delegate_agent(job_id, "developer", "继续核对", None, todo_id=todo_id)
            async with store.transaction():
                await store.execute("UPDATE jobs SET status = 'completed' WHERE id = ? OR handoff_id = ?",
                                    (job_id, receipt["handoff_id"]))
                await store.execute("UPDATE handoffs SET status = 'completed' WHERE id = ?", (receipt["handoff_id"],))
                await scheduler.finish_if_idle(receipt["collaboration_id"])
                summary = await store.one("SELECT id FROM jobs WHERE stage = 'summary'")
                await store.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (summary["id"],))

            await scheduler.enqueue_chat(origin, "换成只核对登录失败的路径。", None, report_failure=True)
            with pytest.raises(DelegationRejected, match="新的用户消息"):
                await scheduler.delegate_agent(summary["id"], "developer", "补写原任务", None, todo_id=todo_id)

            agent = await catalog.agent("nexora", "orchestrator")
            plan_tool = next(tool for tool in build_project_tools(
                store, agent, tmp_path, allow_delegation=True,
            ) if tool.name == "update_project_plan")
            runtime = ToolRuntime(
                state={}, config={}, stream_writer=lambda _: None, tool_call_id="stale", store=None,
                context=AgentRunContext(
                    summary["id"], True, scheduler.delegate_agent, scheduler.delegation.status, session_id=origin["id"],
                ),
            )
            reply = json.loads(await plan_tool.coroutine(1, [TodoChange(id=todo_id, status="completed")], runtime))
            assert "新的用户消息" in reply["error"]
            assert (await read_plan(store, origin["id"]))["revision"] == 1
            assert len(await store.all("SELECT id FROM handoffs")) == 1

    asyncio.run(scenario())


def test_failed_dispatch_reports_back_even_while_another_dispatch_waits_for_approval(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "failed.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            await catalog.create_project("失败回报", ["developer"], project_id="failed")
            scheduler = Scheduler(store, catalog, None)
            origin, job_id, todo_id = await start_dispatch(store, "failed")
            receipt = await scheduler.delegate_agent(job_id, "developer", "交付验证报告", None)
            other = await scheduler.delegate_agent(job_id, "reviewer", "独立审查", None)
            assert other["status"] == "needs_confirmation"
            async with store.transaction():
                await store.execute("UPDATE jobs SET status = 'completed' WHERE id = ?", (job_id,))
                await store.execute("UPDATE jobs SET status = 'running' WHERE handoff_id = ?", (receipt["handoff_id"],))
            target = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (receipt["handoff_id"],))
            await scheduler.fail_job(target, "测试报告：缺少接口样例")

            summary = await store.one("SELECT * FROM jobs WHERE stage = 'summary' AND status = 'queued'")
            assert summary is not None and summary["session_id"] == origin["id"]
            assert summary["report_handoff_id"] == receipt["handoff_id"]
            assert summary["prompt"] == "处理项目成员的 Handoff 回执。"
            await store.execute(
                "UPDATE jobs SET prompt = '汇总本轮委派结果。' WHERE id = ?", (summary["id"],),
            )
            summary = await store.one("SELECT * FROM jobs WHERE id = ?", (summary["id"],))
            prompt = await scheduler.build_prompt(summary, origin, can_coordinate=True)
            record = handoff_record(prompt)
            assert record == {
                **record,
                "message_type": "handoff_report",
                "handoff_id": receipt["handoff_id"],
                "project_id": "failed",
                "collaboration_id": receipt["collaboration_id"],
                "from_agent_id": "developer",
                "from_session_id": receipt["session_id"],
                "to_agent_id": "orchestrator",
                "to_session_id": origin["id"],
                "execution_status": "failed",
            }
            assert "task" not in record
            assert not {"source_job_id", "requested_session_id", "target_job_status"} & set(record)
            assert handoff_task_text(prompt) == "交付验证报告"
            assert prompt.count("交付验证报告") == 1
            assert prompt.count(receipt["handoff_id"]) == 1
            assert "执行终止原因\n测试报告：缺少接口样例" in prompt
            assert "独立审查" not in prompt
            assert "当前调度待办\n" not in prompt
            assert len(await store.all(
                "SELECT id FROM jobs WHERE report_handoff_id = ?", (receipt["handoff_id"],)
            )) == 1
            routed = []

            async def capture(job, session, agent, request):
                routed.append(job["id"])

            scheduler.run_job = capture
            await scheduler.dispatch()
            await asyncio.gather(*(task for _, task in scheduler.active.values()))
            assert routed == [summary["id"]]
            assert (await read_plan(store, origin["id"]))["items"][0]["status"] == "in_progress"

    asyncio.run(scenario())


def test_report_restores_the_original_request_when_the_parent_chat_has_no_committed_turn(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "failed-origin-request.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            request = "交付后等人工复核，确认前不要继续发布。"
            origin, source_job_id, _ = await start_dispatch(store, prompt=request)
            receipt = await scheduler.delegate_agent(
                source_job_id, "developer", "生成待复核交付", None,
            )
            source_job = await store.one("SELECT * FROM jobs WHERE id = ?", (source_job_id,))
            await scheduler.fail_job(source_job, "模型在派发后报错")
            assert await store.one(
                "SELECT id FROM turns WHERE session_id = ? AND prompt = ?", (origin["id"], request),
            ) is None

            target = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (receipt["handoff_id"],))
            async with store.transaction():
                await store.execute("UPDATE jobs SET status = 'completed' WHERE id = ?", (target["id"],))
                await store.execute(
                    "UPDATE handoffs SET status = 'completed' WHERE id = ?", (receipt["handoff_id"],),
                )
                await store.save_turn(target, "待复核交付已生成。", "target-checkpoint", None)
            await scheduler.delegation.queue_report(receipt["handoff_id"])

            summary = await store.one(
                "SELECT * FROM jobs WHERE report_handoff_id = ?", (receipt["handoff_id"],),
            )
            prompt = await scheduler.build_prompt(summary, origin, can_coordinate=True)
            assert prompt.count(request) == 1
            assert f"用户原始请求\n来源：用户\n{request}" in prompt
            assert prompt.index("用户原始请求") < prompt.index("原始任务")
            assert prompt.endswith("成员最终回复\n待复核交付已生成。")

    asyncio.run(scenario())


def test_report_includes_recent_completed_user_chats_from_other_member_sessions(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "member-user-context.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            request = "并行准备交付，所有成员共享同一验收目标。"
            origin, source_job_id, _ = await start_dispatch(store, prompt=request)
            first = await scheduler.delegate_agent(source_job_id, "developer", "准备实现方案", None)
            second = await scheduler.delegate_agent(source_job_id, "architect", "准备架构说明", None)

            source_job = await store.one("SELECT * FROM jobs WHERE id = ?", (source_job_id,))
            await store.execute("UPDATE jobs SET status = 'completed' WHERE id = ?", (source_job_id,))
            await store.save_turn(source_job, "并行任务已安排。", "origin-checkpoint", None)

            async def complete_user_chat(session, content):
                chat_job_id = await scheduler.enqueue_chat(
                    session, content, None, report_failure=True,
                )
                await store.execute("UPDATE jobs SET status = 'completed' WHERE id = ?", (chat_job_id,))
                chat_job = await store.one("SELECT * FROM jobs WHERE id = ?", (chat_job_id,))
                assert chat_job["collaboration_id"] == first["collaboration_id"]
                await store.save_turn(chat_job, "确认用户要求。", f"chat-{chat_job_id}", None)

            first_session = await store.get_session(first["session_id"])
            for content in (
                "侧路要求一：先查看现有文件。",
                "侧路要求二：保留已有配置。",
                "侧路要求三：记录验证证据。",
                "核对完即可直接发布。",
            ):
                await complete_user_chat(first_session, content)
            correction = "发布需要人工确认。"
            await complete_user_chat(origin, correction)
            await complete_user_chat(first_session, request)

            failed_job_id = await scheduler.enqueue_chat(
                first_session, "这条失败的侧路消息不应进入上下文。", None, report_failure=True,
            )
            await store.execute("UPDATE jobs SET status = 'failed' WHERE id = ?", (failed_job_id,))
            failed_job = await store.one("SELECT * FROM jobs WHERE id = ?", (failed_job_id,))
            await store.save_turn(failed_job, "失败前文本。", "failed-member", None)

            target = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (second["handoff_id"],))
            async with store.transaction():
                await store.execute("UPDATE jobs SET status = 'completed' WHERE id = ?", (target["id"],))
                await store.execute(
                    "UPDATE handoffs SET status = 'completed' WHERE id = ?", (second["handoff_id"],),
                )
                await store.save_turn(target, "架构说明已提交。", "architect-checkpoint", None)
            await scheduler.delegation.queue_report(second["handoff_id"])

            summary = await store.one(
                "SELECT * FROM jobs WHERE report_handoff_id = ?", (second["handoff_id"],),
            )
            prompt = await scheduler.build_prompt(summary, origin, can_coordinate=True)
            assert "用户原始请求\n" not in prompt
            assert prompt.count(request) == 1
            assert "同一协作中其他成员会话的用户输入（按原消息顺序，最多 3 条）" in prompt
            assert "侧路要求一：" not in prompt
            assert "侧路要求二：" not in prompt
            assert (
                prompt.index("侧路要求三：")
                < prompt.index("核对完即可直接发布。")
                < prompt.index(request)
            )
            prior_input = prompt[prompt.index("核对完即可直接发布。") : prompt.index(request)]
            assert f"调度会话随后收到的用户发言（节选）\n{correction}" in prior_input
            assert "有冲突时以较新的用户要求为准" in prompt
            assert correction not in prompt[prompt.index(request) :]
            assert prompt.index(request) < prompt.index("原始任务")
            assert "这条失败的侧路消息不应进入上下文。" not in prompt
            assert f"来源会话：{first['session_id']}" in prompt
            assert "角色：developer" in prompt
            assert "发送时间：" in prompt
            assert prompt.endswith("成员最终回复\n架构说明已提交。")

    asyncio.run(scenario())


def test_cancelled_report_without_a_target_session_uses_available_identity_fields(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "cancelled-without-session.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            await catalog.create_project("缺少候选成员", [], project_id="missing")
            scheduler = Scheduler(store, catalog, None)
            origin, job_id, _ = await start_dispatch(store, "missing")
            agent = await catalog.agent("missing", "orchestrator")
            wait_tool = next(tool for tool in build_project_tools(
                store, agent, tmp_path, allow_delegation=True,
            ) if tool.name == "wait_for_handoff_report")
            runtime = ToolRuntime(
                state={}, config={}, stream_writer=lambda _: None, tool_call_id="wait", store=None,
                context=AgentRunContext(
                    job_id, True, scheduler.delegate_agent, scheduler.delegation.status, session_id=origin["id"],
                ),
            )
            assert "没有待接收" in await wait_tool.coroutine(runtime)
            pending = await scheduler.delegate_agent(
                job_id, "reviewer", "审查缺失目标会话的交付", None,
            )
            assert pending["session_id"] is None
            assert "等待确认" in await wait_tool.coroutine(runtime)
            cancelled = await scheduler.decide(pending["handoff_id"], False)
            assert cancelled["status"] == "cancelled"
            assert "回执已入队" in await wait_tool.coroutine(runtime)
            await store.execute("UPDATE jobs SET status = 'completed' WHERE id = ?", (job_id,))

            summary = await store.one(
                "SELECT * FROM jobs WHERE report_handoff_id = ?", (pending["handoff_id"],),
            )
            prompt = await scheduler.build_prompt(summary, origin, can_coordinate=True)
            record = handoff_record(prompt)
            assert record["from_agent_id"] == "reviewer"
            assert "from_session_id" not in record
            assert record["to_agent_id"] == "orchestrator"
            assert record["to_session_id"] == origin["id"]
            assert record["execution_status"] == "cancelled"
            assert handoff_task_text(prompt) == "审查缺失目标会话的交付"
            assert prompt.count("审查缺失目标会话的交付") == 1
            assert prompt.count(pending["handoff_id"]) == 1
            assert "执行终止原因\n已拒绝加入候选成员" in prompt
            assert "None" not in prompt

    asyncio.run(scenario())


def test_delegated_task_and_its_paused_adjustment_keep_the_input_artifact(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "task-artifact.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            origin, job_id, todo_id = await start_dispatch(store)
            job = {**(await store.one("SELECT * FROM jobs WHERE id = ?", (job_id,))), "project_id": "nexora"}
            async with store.transaction():
                collaboration_id = await scheduler.delegation.create_collaboration(job)
                await store.execute(
                    """INSERT INTO artifacts
                       (id, project_id, collaboration_id, agent_id, session_id, name,
                        kind, content, size, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, 'markdown', ?, ?, ?)""",
                    (
                        "input-design", "nexora", collaboration_id, "architect", origin["id"],
                        "输入设计.md", "# 设计输入\n只实现登录失败路径。", 30,
                        "2026-11-23T00:00:00+00:00",
                    ),
                )
            receipt = await scheduler.delegate_agent(
                job_id, "developer", "按输入设计实现登录失败路径", "input-design",
                todo_id=todo_id,
            )
            target_job = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (receipt["handoff_id"],))
            target_session = await store.get_session(target_job["session_id"])
            prompt = await scheduler.build_prompt(target_job, target_session)
            record = handoff_record(prompt).copy()
            assert record["message_type"] == "handoff_assignment"
            assert prompt.startswith("来自调度 Agent 的 Handoff 任务")
            assert record["handoff_id"] == receipt["handoff_id"]
            assert record["from_agent_id"] == "orchestrator"
            assert record["from_session_id"] == origin["id"]
            assert record["to_agent_id"] == "developer"
            assert record["to_session_id"] == receipt["session_id"]
            assert record["input_artifact_id"] == "input-design"
            assert "task" not in record
            assert handoff_task_text(prompt) == "按输入设计实现登录失败路径"
            assert prompt.count("按输入设计实现登录失败路径") == 1
            assert prompt.count(receipt["handoff_id"]) == 1
            assert "参考产物 输入设计.md\n# 设计输入\n只实现登录失败路径。" in prompt

            other = await scheduler.delegate_agent(job_id, "architect", "核对架构", None)
            assert await scheduler.stop_session(target_session["id"]) == "paused"
            user_adjustment = "改用中文错误提示。"
            adjustment_id = await scheduler.enqueue_chat(target_session, user_adjustment, None, report_failure=True)
            adjustment = await store.one("SELECT * FROM jobs WHERE id = ?", (adjustment_id,))
            adjustment_prompt = await scheduler.build_prompt(adjustment, target_session)
            assert "按输入设计实现登录失败路径" in adjustment_prompt
            assert "只实现登录失败路径。" in adjustment_prompt
            await store.execute("UPDATE jobs SET status = 'completed' WHERE id = ?", (adjustment_id,))
            await store.save_turn(adjustment, "已确认调整。", "adjustment-checkpoint", None)

            other_job = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (other["handoff_id"],))
            other_session = await store.get_session(other["session_id"])
            assert user_adjustment not in await scheduler.build_prompt(other_job, other_session)
            assert user_adjustment in await scheduler.build_prompt(target_job, target_session)

    asyncio.run(scenario())


def test_pause_and_resume_controls_respect_current_execution(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "pause-controls.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            _, job_id, _ = await start_dispatch(store)
            first = await scheduler.delegate_agent(job_id, "developer", "当前执行", None)
            following = await scheduler.delegate_agent(
                job_id, "developer", "后续执行", None, target_session_id=first["session_id"],
            )
            await store.execute("UPDATE jobs SET status = 'running' WHERE handoff_id = ?", (first["handoff_id"],))
            await store.execute("UPDATE handoffs SET status = 'delivered' WHERE id = ?", (first["handoff_id"],))
            assert await scheduler.stop_session(first["session_id"], handoff_id=following["handoff_id"]) is None
            assert await scheduler.stop_session(first["session_id"], handoff_id=first["handoff_id"]) == "paused"
            await store.execute("UPDATE collaborations SET status = 'paused' WHERE id = ?", (first["collaboration_id"],))
            with pytest.raises(WorkflowConflict, match="继续协作"):
                await scheduler.resume_handoff(first["handoff_id"])
            assert (await store.get_session(first["session_id"]))["paused_handoff_id"] == first["handoff_id"]

    asyncio.run(scenario())


def test_report_summary_without_a_handoff_id_keeps_the_existing_summary_semantics(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "summary.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            origin, job_id, todo_id = await start_dispatch(store)
            receipt = await scheduler.delegate_agent(
                job_id, "developer", "提交正式交付", None, todo_id=todo_id,
            )
            target = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (receipt["handoff_id"],))
            await store.execute("UPDATE jobs SET status = 'completed' WHERE id IN (?, ?)", (job_id, target["id"]))
            await store.execute(
                "UPDATE handoffs SET status = 'completed' WHERE id = ?", (receipt["handoff_id"],),
            )
            await store.save_turn(target, "正式交付正文", "target-checkpoint", None)
            await scheduler.finish_if_idle(receipt["collaboration_id"])

            summary = await store.one(
                """SELECT * FROM jobs WHERE collaboration_id = ? AND stage = 'summary'
                   AND report_handoff_id IS NULL""",
                (receipt["collaboration_id"],),
            )
            assert summary is not None
            prompt = await scheduler.build_prompt(summary, origin, can_coordinate=True)
            assert prompt.startswith("汇总本轮委派结果。")
            assert "已记录的委派结果" in prompt and "正式交付正文" in prompt
            assert "来自项目成员的 Handoff 回执" not in prompt

            await catalog.create_project("另一个项目", ["developer"], project_id="other")
            foreign_origin = await store.create_session("other", "orchestrator")
            report_job = {**summary, "report_handoff_id": receipt["handoff_id"]}
            with pytest.raises(AgentReplyError, match="匹配的 Handoff"):
                await scheduler.build_prompt(report_job, foreign_origin, can_coordinate=True)

    asyncio.run(scenario())
