import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.types import Command

from nexora_demo.document_reflection import (
    DOCUMENT_WRITE_ADVICE_CONTENT, DocumentWriteReflectionMiddleware, write_reflection_prompt,
)
from nexora_demo.gateway import GatewayChatOpenAI
from nexora_demo.process import AgentProcess
from nexora_demo.project_tools import AgentRunContext
from nexora_demo.runtime import AgentRuntime
from nexora_demo.scheduler import Scheduler


def run_context() -> AgentRunContext:
    return AgentRunContext(1, False, AsyncMock(), AsyncMock())


def write_request(context: AgentRunContext, call_id: str, name: str = "write_project_file"):
    return SimpleNamespace(
        tool_call={"name": name, "id": call_id},
        runtime=SimpleNamespace(context=context),
        state={"messages": [HumanMessage(content="写一份协作草稿")]},
    )


def recording_handler(
    context: AgentRunContext, path: str, before: bytes | None, after: bytes,
    *, status: str = "success", result_id: str = "provider-result",
):
    async def handler(request):
        from nexora_demo.file_changes import FILE_INVOCATION_ID

        context.file_changes.record(
            path, before, after, invocation_id=FILE_INVOCATION_ID.get(),
        )
        return ToolMessage(
            content='{"path":"' + path + '"}',
            tool_call_id=request.tool_call["id"],
            id=result_id,
            status=status,
        )

    return handler


def test_plain_markdown_write_triggers_one_reflection_per_path():
    async def run():
        context = run_context()
        reflect = AsyncMock(return_value="保留原样。")
        middleware = DocumentWriteReflectionMiddleware(reflect)
        results = []

        for call_id, before, content in (
            ("first", None, b"# Draft"), ("second", b"# Draft", b"# Revised"),
        ):
            request = write_request(context, call_id)
            results.append(await middleware.awrap_tool_call(
                request, recording_handler(context, "draft.md", before, content, result_id=call_id),
            ))

        reflect.assert_awaited_once()
        assert results[0].tool_call_id == "first"
        assert results[1].tool_call_id == "second"
        assert [result.id for result in results] == ["first", "second"]
        assert results[0].content == '{"path":"draft.md"}'
        assert "保留原样。" in results[0].additional_kwargs[DOCUMENT_WRITE_ADVICE_CONTENT]
        assert DOCUMENT_WRITE_ADVICE_CONTENT not in results[1].additional_kwargs

    asyncio.run(run())


def test_markdown_reflection_skips_frontmatter_non_markdown_noops_and_failed_writes():
    async def run():
        context = run_context()
        reflect = AsyncMock(return_value="不应出现")
        middleware = DocumentWriteReflectionMiddleware(reflect)

        cases = (
            ("shared", "shared.md", None, b"---\npurpose: shared notes\n---\n\nBody\n", "success"),
            ("text", "notes.txt", None, b"plain", "success"),
            ("same", "same.md", b"same", b"same", "success"),
            ("failed", "failed.md", None, b"# Failed", "error"),
        )
        for call_id, path, before, after, status in cases:
            result = await middleware.awrap_tool_call(
                write_request(context, call_id),
                recording_handler(context, path, before, after, status=status, result_id=call_id),
            )
            assert result.id == call_id

        reflect.assert_not_awaited()

    asyncio.run(run())


def test_successful_markdown_edit_triggers_reflection():
    async def run():
        context = run_context()
        reflect = AsyncMock(return_value="建议补充协作说明。")
        middleware = DocumentWriteReflectionMiddleware(reflect)

        result = await middleware.awrap_tool_call(
            write_request(context, "edit-1", name="edit_project_file"),
            recording_handler(context, "draft.markdown", b"# Draft\n", b"# Draft\n\nMore\n"),
        )

        reflect.assert_awaited_once()
        assert result.tool_call_id == "edit-1"
        assert result.id == "provider-result"
        assert "建议补充协作说明。" in result.additional_kwargs[DOCUMENT_WRITE_ADVICE_CONTENT]

    asyncio.run(run())


def test_reflection_failure_preserves_the_original_successful_result():
    async def run():
        context = run_context()
        middleware = DocumentWriteReflectionMiddleware(AsyncMock(side_effect=RuntimeError("offline")))

        result = await middleware.awrap_tool_call(
            write_request(context, "write-1"),
            recording_handler(context, "draft.md", None, b"# Draft"),
        )

        assert result.tool_call_id == "write-1"
        assert result.id == "provider-result"
        assert result.content == '{"path":"draft.md"}'
        assert DOCUMENT_WRITE_ADVICE_CONTENT not in result.additional_kwargs
        assert context.reflected_document_paths == {"draft.md"}

    asyncio.run(run())


def test_document_advice_survives_checkpoint_and_keeps_serialized_history_stable():
    async def run():
        context = run_context()
        reflect = AsyncMock(return_value="可以补充 YAML 页头。")
        middleware = DocumentWriteReflectionMiddleware(reflect)
        write = write_request(context, "write-1")
        record = recording_handler(context, "draft.md", None, b"# Draft")
        receipt = ToolMessage(
            content='{"path":"draft.md","bytes":7}',
            tool_call_id="write-1", id="original", name="write_project_file",
            artifact={"receipt": True}, status="success", additional_kwargs={"other": "keep"},
        )

        async def handler(request):
            await record(request)
            return receipt

        result = await middleware.awrap_tool_call(write, handler)
        assert result.model_dump(exclude={"additional_kwargs"}) == receipt.model_dump(exclude={"additional_kwargs"})
        assert result.additional_kwargs["other"] == "keep"

        serializer = JsonPlusSerializer()
        restored = serializer.loads_typed(serializer.dumps_typed(result))
        gateway = GatewayChatOpenAI(model="deepseek-flash", api_key="unused", use_responses_api=False)
        prefix = [SystemMessage(content="原始系统说明"), HumanMessage(content="写入草稿")]
        assistant = AIMessage(content="", tool_calls=[{"id": "write-1", "name": "write_project_file", "args": {}}])
        before = gateway._get_request_payload(prefix)["messages"]
        after = gateway._get_request_payload([*prefix, assistant, restored])["messages"]
        later = gateway._get_request_payload([*prefix, assistant, restored, AIMessage(content="完成")])["messages"]

        assert after[:len(before)] == before
        assert later[:len(after)] == after
        assert after[-1]["role"] == "tool"
        assert after[-1]["tool_call_id"] == receipt.tool_call_id
        model_receipt = json.loads(after[-1]["content"])
        advice = model_receipt.pop("document_write_advice")
        assert model_receipt == json.loads(receipt.content)
        assert advice.count("[文档写后自查（供参考）]") == 1
        assert advice.endswith("可以补充 YAML 页头。")
        reflect.assert_awaited_once()

    asyncio.run(run())


@pytest.mark.parametrize("result", (
    Command(update={"messages": []}),
    ToolMessage(content=[{"type": "text", "text": "receipt"}], tool_call_id="write-1"),
    ToolMessage(content='{"document_write_advice":"existing"}', tool_call_id="write-1"),
    ToolMessage(content='["receipt"]', tool_call_id="write-1"),
))
def test_document_advice_skips_unsupported_results_without_changing_them(result):
    async def run():
        context = run_context()
        reflect = AsyncMock(return_value="不应出现")
        middleware = DocumentWriteReflectionMiddleware(reflect)
        record = recording_handler(context, "draft.md", None, b"# Draft")

        async def handler(request):
            await record(request)
            return result

        assert await middleware.awrap_tool_call(write_request(context, "write-1"), handler) is result
        reflect.assert_not_awaited()

    asyncio.run(run())


def test_parallel_writes_with_the_same_provider_call_id_keep_advice_separate():
    async def run():
        context = run_context()
        reflect = AsyncMock(side_effect=lambda prompt: f"note:{prompt.splitlines()[1]}")
        middleware = DocumentWriteReflectionMiddleware(reflect)
        both_started = asyncio.Event()
        release = asyncio.Event()
        started = 0

        async def handler(request):
            nonlocal started
            from nexora_demo.file_changes import FILE_INVOCATION_ID

            started += 1
            if started == 2:
                both_started.set()
            await release.wait()
            path = request.tool_call["args"]["path"]
            context.file_changes.record(
                path, None, path.encode(), invocation_id=FILE_INVOCATION_ID.get(),
            )
            return ToolMessage(
                content='{"path":"' + path + '"}', tool_call_id="same-provider-id", id="same-result-id",
            )

        requests = [
            SimpleNamespace(
                tool_call={"name": "write_project_file", "id": "same-provider-id", "args": {"path": path}},
                runtime=SimpleNamespace(context=context),
                state={"messages": [HumanMessage(content="并行写入")]},
            )
            for path in ("one.md", "two.md")
        ]
        tasks = [
            asyncio.create_task(middleware.awrap_tool_call(request, handler))
            for request in requests
        ]
        await both_started.wait()
        release.set()
        results = await asyncio.gather(*tasks)

        assert [result.tool_call_id for result in results] == ["same-provider-id", "same-provider-id"]
        assert [result.id for result in results] == ["same-result-id", "same-result-id"]
        for result, path in zip(results, ("one.md", "two.md"), strict=True):
            receipt = json.loads(result.additional_kwargs[DOCUMENT_WRITE_ADVICE_CONTENT])
            assert receipt["path"] == path
            assert receipt["document_write_advice"].endswith(f"note:写入路径：{path}")

    asyncio.run(run())


def test_cancellation_waits_for_the_started_file_mutation_before_unwinding():
    async def run():
        context = run_context()
        reflect = AsyncMock(return_value="不应出现")
        middleware = DocumentWriteReflectionMiddleware(reflect)
        started = asyncio.Event()
        release = asyncio.Event()

        async def handler(request):
            from nexora_demo.file_changes import FILE_INVOCATION_ID

            started.set()
            await release.wait()
            context.file_changes.record(
                "cancelled.md", None, b"# Cancelled", invocation_id=FILE_INVOCATION_ID.get(),
            )
            return ToolMessage(content='{"path":"cancelled.md"}', tool_call_id=request.tool_call["id"])

        running = asyncio.create_task(
            middleware.awrap_tool_call(write_request(context, "provider-call"), handler)
        )
        await started.wait()
        running.cancel()
        await asyncio.sleep(0)
        assert not running.done()

        release.set()
        with pytest.raises(asyncio.CancelledError):
            await running

        assert [event.path for event in context.file_changes.events] == ["cancelled.md"]
        assert context.file_write_tasks == set()
        reflect.assert_not_awaited()

    asyncio.run(run())


def test_net_zero_success_clears_stale_changes():
    async def run():
        job = {
            "id": 1, "session_id": "worker", "collaboration_id": None, "handoff_id": "handoff",
            "stage": "delegated_task", "prompt": "write", "visible_prompt": 1, "created_at": "2026-01-01",
            "status": "running",
        }

        class Database:
            def __init__(self):
                self.lock = asyncio.Lock()
                self.in_transaction = False
                self.saved_changes = []

            @asynccontextmanager
            async def transaction(self):
                self.in_transaction = True
                try:
                    yield
                finally:
                    self.in_transaction = False

            async def all(self, statement, values=()):
                return []

            async def one(self, statement, values=()):
                if "SELECT * FROM jobs" in statement:
                    return dict(job)
                return None

            async def execute(self, statement, values=()):
                return 0

            async def save_turn(self, *args):
                return None

            async def save_file_changes(self, job_id, changes):
                assert self.in_transaction
                self.saved_changes.append((job_id, changes))

        database = Database()

        class Runtime:
            settings = SimpleNamespace()

            async def generate(self, session_id, agent, prompt, *, context, on_update, request):
                context.file_changes.record("report.md", b"same", b"temporary")
                context.file_changes.record("report.md", b"temporary", b"same")
                return "reply", "checkpoint", AgentProcess()

        runtime = Runtime()
        scheduler = Scheduler(database, None, runtime)
        scheduler.build_prompt = AsyncMock(return_value="write")
        await scheduler.run_job(
            job, {"id": "worker", "agent_id": "developer", "project_id": "nexora"},
            {"id": "developer", "project_id": "nexora"}, request=object(),
        )

        assert database.saved_changes == [(1, [])]

    asyncio.run(run())


def test_write_reflection_prompt_contains_path_and_latest_user_task():
    prompt = write_reflection_prompt(
        "docs/draft.md",
        [HumanMessage(content="较早任务"), HumanMessage(content="最新写作任务")],
    )

    assert "docs/draft.md" in prompt
    assert "最新写作任务" in prompt
    assert "较早任务" not in prompt
    assert "YAML" in prompt
    assert "保留原样" in prompt


def test_reflect_document_reuses_the_current_request_outside_graph_context():
    async def run():
        runtime = AgentRuntime.__new__(AgentRuntime)
        request = SimpleNamespace(name="current request")
        context_marker = ContextVar("reflection_context", default="isolated")
        captured = {}

        async def generate_text(agent, system, prompt, *, request=None):
            captured.update(
                agent=agent, system=system, prompt=prompt, request=request,
                context_marker=context_marker.get(),
            )
            return "  选择摘要  "

        runtime.generate_text = generate_text
        context_marker.set("outer graph")
        reply = await runtime.reflect_document(
            {"id": "developer", "system_prompt": "成员角色"}, request, "变更清单",
        )

        assert reply == "选择摘要"
        assert captured["request"] is request
        assert captured["prompt"] == "变更清单"
        assert "成员角色" in captured["system"]
        assert "内部文档自查" in captured["system"]
        assert captured["context_marker"] == "isolated"

    asyncio.run(run())


def test_reflect_document_failure_and_empty_reply_are_optional():
    async def run():
        runtime = AgentRuntime.__new__(AgentRuntime)

        async def fail(*args, **kwargs):
            raise RuntimeError("reflection unavailable")

        async def empty(*args, **kwargs):
            return "   "

        runtime.generate_text = fail
        assert await runtime.reflect_document({"system_prompt": "角色"}, None, "提示") is None
        runtime.generate_text = empty
        assert await runtime.reflect_document({"system_prompt": "角色"}, None, "提示") is None

    asyncio.run(run())


def test_generate_text_uses_an_explicit_current_request_without_model_lookup():
    async def run():
        runtime = AgentRuntime.__new__(AgentRuntime)
        request = SimpleNamespace(name="current request")
        captured = {}

        class Model:
            async def ainvoke(self, messages):
                captured["messages"] = messages
                return AIMessage(content="文本回复")

        def model_for(agent, current_request, *, text_only=False):
            captured.update(agent=agent, request=current_request, text_only=text_only)
            return Model()

        runtime.model_for = model_for
        agent = {"id": "developer", "model": "existing-model"}
        reply = await runtime.generate_text(agent, "系统说明", "任务", request=request)

        assert reply == "文本回复"
        assert captured["agent"] is agent
        assert captured["request"] is request
        assert captured["text_only"] is True
        assert [message.content for message in captured["messages"]] == ["系统说明", "任务"]

    asyncio.run(run())


def test_reflect_document_does_not_swallow_cancellation():
    async def run():
        runtime = AgentRuntime.__new__(AgentRuntime)

        async def cancelled(*args, **kwargs):
            raise asyncio.CancelledError

        runtime.generate_text = cancelled
        try:
            await runtime.reflect_document({"system_prompt": "角色"}, None, "提示")
        except asyncio.CancelledError:
            return
        raise AssertionError("cancellation should propagate")

    asyncio.run(run())
