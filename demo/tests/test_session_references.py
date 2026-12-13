import asyncio

import pytest

from nexora_demo.catalog import Catalog
from nexora_demo.process import Activity, AgentProcess, ProcessTrace
from nexora_demo.scheduler import Scheduler
from nexora_demo.session_references import archive_tool_result, referenced_tool_result
from test_collaboration_plan import open_store
from test_dispatch_receipts import start_dispatch


async def save_public_turn(store, session_id, prompt, reply, process=None):
    async with store.transaction():
        job_id = await store.enqueue(session_id, prompt)
        job = await store.one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        await store.save_turn(job, reply, f"checkpoint-{job_id}", None, process)
        await store.execute("UPDATE jobs SET status = 'completed' WHERE id = ?", (job_id,))
    return job_id


async def continue_dispatch(store, session_id):
    async with store.transaction():
        job_id = await store.enqueue(session_id, "继续派发")
        await store.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job_id,))
    return job_id


def test_handoff_reference_keeps_the_two_turns_available_at_dispatch(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "references.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            async with store.transaction():
                source = await store.create_session("nexora", "developer")
            source_id = source["id"]
            for number in range(1, 5):
                process = AgentProcess(activities=(
                    Activity(f"note-{number}", "note", "阶段说明", "completed", f"公开阶段说明 {number}"),
                    Activity(f"thinking-{number}", "thinking", "模型思考", "completed", "私有推理标记"),
                ))
                await save_public_turn(store, source_id, f"历史用户输入 {number}", f"历史回复 {number}", process)
            _, job_id, _ = await start_dispatch(store)

            async def dispatch():
                return await scheduler.delegate_agent(
                    job_id, "reviewer", "审核这次实现", None, new_session=True, dispatch_key="review",
                    reference_session_id=source_id,
                )

            receipt = await dispatch()
            await save_public_turn(store, source_id, "派发后的用户输入", "派发后的回复")
            assert await dispatch() == receipt

            target_job = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (receipt["handoff_id"],))
            target = await store.get_session(receipt["session_id"])
            prompt = await scheduler.build_handoff_task_prompt(target_job, target)

            assert receipt["reference_session_id"] == source_id
            assert "审核这次实现" in prompt
            assert "历史用户输入 3" in prompt and "历史回复 3" in prompt
            assert "历史用户输入 4" in prompt and "历史回复 4" in prompt
            assert prompt.index("历史用户输入 3") < prompt.index("历史用户输入 4")
            assert "公开阶段说明 3" in prompt and "公开阶段说明 4" in prompt
            assert "私有推理标记" not in prompt
            assert "历史回复 2" not in prompt and "派发后的回复" not in prompt

    asyncio.run(scenario())


def test_unavailable_reference_does_not_prevent_dispatch(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "missing.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            _, job_id, _ = await start_dispatch(store)
            receipt = await scheduler.delegate_agent(
                job_id, "reviewer", "处理任务", None, reference_session_id="missing",
            )
            assert receipt["status"] == "queued"
            target_job = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (receipt["handoff_id"],))
            target = await store.get_session(receipt["session_id"])
            assert "处理任务" in await scheduler.build_handoff_task_prompt(target_job, target)

    asyncio.run(scenario())


def test_public_stage_note_preserves_the_full_text():
    trace = ProcessTrace()
    public_note = "公开分析" * 600
    trace.model_chunk("analysis", "", public_note)
    trace.tool_event(Activity("tool-1", "tool", "读文件", "running"))
    assert trace.snapshot().activities[0].detail == public_note


def test_pinned_reference_survives_source_deletion_and_is_cleared_when_cancelled(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "lifecycle.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            async with store.transaction():
                source = await store.create_session("nexora", "developer")
            process = AgentProcess(activities=(
                Activity("tool-archive", "tool", "读取文件", "completed", result_id="tool-archive"),
            ))
            source_job = await save_public_turn(store, source["id"], "历史输入", "历史交付", process)
            await archive_tool_result(store, source_job, "tool-archive", "read_project_file", {}, "历史正文", "completed")
            _, job_id, _ = await start_dispatch(store)
            receipt = await scheduler.delegate_agent(
                job_id, "reviewer", "复核已归档的记录", None, reference_session_id=source["id"],
            )
            target = await store.get_session(receipt["session_id"])
            target_job = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (receipt["handoff_id"],))

            await scheduler.delete_session(source["id"])
            assert "历史交付" in await scheduler.build_handoff_task_prompt(target_job, target)
            result = await referenced_tool_result(store, target["id"], "tool-archive", receipt["handoff_id"])
            assert result["content"] == "历史正文"

            async with store.transaction():
                await scheduler.record_stop(receipt["collaboration_id"], "取消派发")
            assert await referenced_tool_result(store, target["id"], "tool-archive") is None
            assert all("session_reference" not in message for message in await store.messages(target["id"]))

    asyncio.run(scenario())


def test_public_handoff_receipt_is_included_in_a_referenced_turn(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "receipt.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            origin, origin_job, _ = await start_dispatch(store)
            first = await scheduler.delegate_agent(origin_job, "developer", "提交结果", None)
            async with store.transaction():
                member_job = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (first["handoff_id"],))
                await store.save_turn(member_job, "成员回执中的实际结论", "member-checkpoint", None)
                await store.execute("UPDATE handoffs SET status = 'completed' WHERE id = ?", (first["handoff_id"],))
                report_id = await store.enqueue(
                    origin["id"], "内部回执触发词", stage="summary", visible=False,
                    collaboration_id=first["collaboration_id"], report_handoff_id=first["handoff_id"],
                )
                report = await store.one("SELECT * FROM jobs WHERE id = ?", (report_id,))
                await store.save_turn(report, "调度回复", "report-checkpoint", None)
                await store.execute("UPDATE jobs SET status = 'completed' WHERE id IN (?, ?, ?)",
                                    (origin_job, member_job["id"], report_id))

            next_job = await continue_dispatch(store, origin["id"])
            receipt = await scheduler.delegate_agent(
                next_job, "reviewer", "核对前序回执", None, reference_session_id=origin["id"],
            )
            target = await store.get_session(receipt["session_id"])
            target_job = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (receipt["handoff_id"],))
            prompt = await scheduler.build_handoff_task_prompt(target_job, target)
            assert "成员回执中的实际结论" in prompt and "调度回复" in prompt
            assert "内部回执触发词" not in prompt

    asyncio.run(scenario())


def test_public_read_reflection_survives_resuming_the_delegated_job(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "resume.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            origin, origin_job, _ = await start_dispatch(store)
            receipt = await scheduler.delegate_agent(origin_job, "reviewer", "核对证据", None)
            task = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (receipt["handoff_id"],))
            await store.save_read_reflection(task["id"], "已记录的读取经验")
            async with store.transaction():
                await store.execute("UPDATE jobs SET status = 'paused' WHERE id = ?", (task["id"],))
                await store.execute("UPDATE handoffs SET status = 'paused' WHERE id = ?", (receipt["handoff_id"],))
            assert await scheduler.resume_handoff(receipt["handoff_id"])

            resumed = await store.one("SELECT * FROM jobs WHERE id = ?", (task["id"],))
            async with store.transaction():
                await store.save_turn(resumed, "恢复后的最终回复", "resumed-checkpoint", None)
                await store.execute("UPDATE jobs SET status = 'completed' WHERE id = ?", (task["id"],))
                await store.execute("UPDATE handoffs SET status = 'completed' WHERE id = ?", (receipt["handoff_id"],))
            messages = await store.messages(receipt["session_id"])
            assert [message["content"] for message in messages if message.get("reflection")] == ["已记录的读取经验"]

            next_job = await continue_dispatch(store, origin["id"])
            following = await scheduler.delegate_agent(
                next_job, "architect", "使用评审经验", None, reference_session_id=receipt["session_id"],
            )
            target = await store.get_session(following["session_id"])
            target_job = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (following["handoff_id"],))
            assert "已记录的读取经验" in await scheduler.build_handoff_task_prompt(target_job, target)

    asyncio.run(scenario())


@pytest.mark.parametrize("group", ["A", "B", "C", "D", "E"])
def test_experiment_profiles_control_handoff_context_and_reflection(tmp_path, group):
    async def scenario():
        async with open_store(tmp_path / "experiment.sqlite3") as store:
            store.context_experiment = group
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            async with store.transaction():
                source = await store.create_session("nexora", "developer")
            process = AgentProcess(activities=(
                Activity("reflection-1", "reflection", "读取反思", "completed", "前序经验"),
            ))
            await save_public_turn(store, source["id"], "引用中的用户消息", "历史回复", process)
            _, job_id, _ = await start_dispatch(store)
            receipt = await scheduler.delegate_agent(
                job_id, "reviewer", "接手任务", None, reference_session_id=source["id"],
                dispatch_reflection="本次派发复核",
            )
            target_job = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (receipt["handoff_id"],))
            handoff = await store.one("SELECT dispatch_reflection FROM handoffs WHERE id = ?", (receipt["handoff_id"],))
            target = await store.get_session(receipt["session_id"])
            prompt = await scheduler.build_handoff_task_prompt(target_job, target)
            assert ("引用中的用户消息" in prompt) == (group != "A")
            assert ("前序经验" in prompt) == (group == "E")
            assert (handoff["dispatch_reflection"] is not None) == (group in {"D", "E"})
            source_messages = await store.messages(source["id"])
            assert any(message["content"] == "前序经验" for message in source_messages)

    asyncio.run(scenario())
