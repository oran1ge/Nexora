import asyncio
import base64
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread
from types import SimpleNamespace

import httpx
from langchain.agents.middleware.types import ModelRequest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from openai import APIStatusError
import pytest

from nexora_demo.gateway import GatewayChatOpenAI
from nexora_demo import image_inputs
from nexora_demo.image_inputs import (
    JOB_ID_KEY,
    MESSAGE_ATTACHMENT_IDS_KEY,
    ImageInputError,
    ImageInputMiddleware,
)


PNG_BYTES = b"\x89PNG\r\n\x1a\nnexora-test-image"


def run(scenario):
    asyncio.run(scenario)


def image_result(attachment_id: str, data: bytes = PNG_BYTES):
    return (
        {
            "mime_type": "image/png",
            "filename": f"{attachment_id}.png",
            "size": len(data),
        },
        data,
    )


def patch_attachment_loading(monkeypatch, loader, *, sizes=None):
    sizes = sizes or {}

    async def metadata(store, session_id, attachment_id):
        size = sizes.get(attachment_id, len(PNG_BYTES))
        return {
            "mime_type": "image/png",
            "filename": f"{attachment_id}.png",
            "size": size,
        }

    monkeypatch.setattr(image_inputs, "get_attachment", metadata)
    monkeypatch.setattr(image_inputs, "load_attachment", loader)


def user_message(*attachment_ids: str, content: str, job_id: int) -> HumanMessage:
    return HumanMessage(
        content=content,
        additional_kwargs={
            MESSAGE_ATTACHMENT_IDS_KEY: list(attachment_ids),
            JOB_ID_KEY: job_id,
        },
    )


def request_for(messages, *, job_id: int, session_id: str = "session-1", profile=None):
    model = GatewayChatOpenAI(
        model="deepseek-chat",
        base_url="http://127.0.0.1:1/v1",
        api_key="local-test-key",
        use_responses_api=False,
        profile=profile,
    )
    return ModelRequest(
        model=model,
        messages=messages,
        runtime=SimpleNamespace(context=SimpleNamespace(job_id=job_id, session_id=session_id)),
    )


def test_middleware_emits_text_and_standard_image_blocks(tmp_path, monkeypatch):
    calls = []

    async def load(store, database, session_id, attachment_id):
        calls.append((store, database, session_id, attachment_id))
        return image_result(attachment_id)

    patch_attachment_loading(monkeypatch, load)
    middleware = ImageInputMiddleware(store=object(), database=tmp_path / "demo.sqlite3")
    request = request_for([user_message("image-1", content="请检查这张图", job_id=7)], job_id=7)
    captured = {}

    async def scenario():
        async def handler(modified):
            captured["request"] = modified
            return AIMessage(content="已检查")

        result = await middleware.awrap_model_call(request, handler)
        assert result.content == "已检查"

    run(scenario())
    modified = captured["request"]
    assert modified.messages is not request.messages
    assert modified.messages[0].content[0] == {"type": "text", "text": "请检查这张图"}
    assert modified.messages[0].content[1]["type"] == "image"
    assert modified.messages[0].content[1]["source"] == {
        "type": "base64",
        "media_type": "image/png",
        "data": base64.b64encode(PNG_BYTES).decode("ascii"),
    }
    assert calls == [(middleware.store, tmp_path / "demo.sqlite3", "session-1", "image-1")]

    payload = modified.model._get_request_payload(modified.messages)
    outbound = payload["messages"][0]["content"]
    assert outbound[0] == {"type": "text", "text": "请检查这张图"}
    assert outbound[1] == {
        "type": "image_url",
        "image_url": {"url": f"data:image/png;base64,{base64.b64encode(PNG_BYTES).decode('ascii')}"},
    }
    assert isinstance(request.messages[0].content, str)


def test_attachment_only_prompt_keeps_every_image(tmp_path, monkeypatch):
    async def load(store, database, session_id, attachment_id):
        return image_result(attachment_id)

    patch_attachment_loading(monkeypatch, load)
    middleware = ImageInputMiddleware(store=None, database=tmp_path / "demo.sqlite3")
    request = request_for(
        [user_message("image-1", "image-2", content="", job_id=8)],
        job_id=8,
    )
    captured = {}

    async def scenario():
        async def handler(modified):
            captured["request"] = modified
            return AIMessage(content="已查看两张图片")

        await middleware.awrap_model_call(request, handler)

    run(scenario())
    blocks = captured["request"].messages[0].content
    assert blocks[0] == {"type": "text", "text": "请查看随消息附上的图片。"}
    assert [block["type"] for block in blocks[1:]] == ["image", "image"]


def test_profile_false_fails_current_images_before_gateway(tmp_path, monkeypatch):
    async def load(store, database, session_id, attachment_id):
        raise AssertionError("profile rejection must happen before attachment loading")

    patch_attachment_loading(monkeypatch, load)
    middleware = ImageInputMiddleware(store=None, database=tmp_path / "demo.sqlite3")
    request = request_for(
        [user_message("image-1", content="看图", job_id=9)],
        job_id=9,
        profile={"image_inputs": False},
    )
    called = False

    async def scenario():
        nonlocal called

        async def handler(modified):
            nonlocal called
            called = True
            return AIMessage(content="不应执行")

        with pytest.raises(ImageInputError, match="image_inputs=False"):
            await middleware.awrap_model_call(request, handler)

    run(scenario())
    assert called is False


def test_missing_current_file_has_actionable_error(tmp_path, monkeypatch):
    async def load(store, database, session_id, attachment_id):
        raise FileNotFoundError("missing on disk")

    patch_attachment_loading(monkeypatch, load)
    middleware = ImageInputMiddleware(store=None, database=tmp_path / "demo.sqlite3")
    request = request_for(
        [user_message("image-1", content="看图", job_id=9)],
        job_id=9,
    )

    async def scenario():
        async def handler(modified):
            raise AssertionError("missing current image must not reach the gateway")

        with pytest.raises(ImageInputError, match="附件文件不存在") as rejected:
            await middleware.awrap_model_call(request, handler)
        assert "image-1.png" in str(rejected.value)

    run(scenario())


def test_profile_false_keeps_historical_text_with_omission_marker(tmp_path, monkeypatch):
    async def load(store, database, session_id, attachment_id):
        raise AssertionError("text-only history must not load image bytes")

    patch_attachment_loading(monkeypatch, load)
    middleware = ImageInputMiddleware(store=None, database=tmp_path / "demo.sqlite3")
    request = request_for(
        [user_message("older-image", content="之前的图说明了约束", job_id=1)],
        job_id=2,
        profile={"image_inputs": False},
    )
    captured = {}

    async def scenario():
        async def handler(modified):
            captured["request"] = modified
            return AIMessage(content="已理解文字约束")

        await middleware.awrap_model_call(request, handler)

    run(scenario())
    blocks = captured["request"].messages[0].content
    assert blocks[0] == {"type": "text", "text": "之前的图说明了约束"}
    assert any("较早图片已省略" in block["text"] for block in blocks if block["type"] == "text")
    assert all(block["type"] != "image" for block in blocks)


def test_follow_up_reloads_historical_image(tmp_path, monkeypatch):
    loaded = []

    async def load(store, database, session_id, attachment_id):
        loaded.append(attachment_id)
        return image_result(attachment_id)

    patch_attachment_loading(monkeypatch, load)
    middleware = ImageInputMiddleware(store=None, database=tmp_path / "demo.sqlite3")
    request = request_for(
        [
            user_message("older-image", content="原图", job_id=1),
            AIMessage(content="已查看"),
            user_message(content="请继续比较", job_id=2),
        ],
        job_id=2,
    )
    captured = {}

    async def scenario():
        async def handler(modified):
            captured["request"] = modified
            return AIMessage(content="比较结果")

        await middleware.awrap_model_call(request, handler)

    run(scenario())
    historical_blocks = captured["request"].messages[0].content
    current_blocks = captured["request"].messages[2].content
    assert [block["type"] for block in historical_blocks] == ["text", "image"]
    assert current_blocks == "请继续比较"
    assert loaded == ["older-image"]


def test_multimodal_gateway_4xx_on_historical_image_is_actionable(tmp_path, monkeypatch):
    async def load(store, database, session_id, attachment_id):
        return image_result(attachment_id)

    patch_attachment_loading(monkeypatch, load)
    middleware = ImageInputMiddleware(store=None, database=tmp_path / "demo.sqlite3")
    request = request_for(
        [
            user_message("older-image", content="原图", job_id=1),
            AIMessage(content="已查看"),
            user_message(content="请继续比较", job_id=2),
        ],
        job_id=2,
    )

    async def scenario():
        async def handler(modified):
            upstream = httpx.Request("POST", "http://127.0.0.1:1/v1/chat/completions")
            response = httpx.Response(
                400,
                request=upstream,
                json={"error": {"message": "provider-secret-marker"}},
            )
            raise APIStatusError(
                "provider rejected image",
                response=response,
                body={"error": {"message": "provider-secret-marker"}},
            )

        with pytest.raises(ImageInputError, match="HTTP 400") as rejected:
            await middleware.awrap_model_call(request, handler)
        assert "provider-secret-marker" not in str(rejected.value)

    run(scenario())


@pytest.mark.parametrize("status_code", [401, 429])
def test_non_payload_gateway_statuses_are_preserved(tmp_path, monkeypatch, status_code):
    async def load(store, database, session_id, attachment_id):
        return image_result(attachment_id)

    patch_attachment_loading(monkeypatch, load)
    middleware = ImageInputMiddleware(store=None, database=tmp_path / "demo.sqlite3")
    request = request_for(
        [user_message("image-1", content="看图", job_id=1)],
        job_id=1,
    )

    async def scenario():
        async def handler(modified):
            upstream = httpx.Request("POST", "http://127.0.0.1:1/v1/chat/completions")
            response = httpx.Response(status_code, request=upstream, json={"error": {"message": "upstream"}})
            raise APIStatusError(
                "upstream status",
                response=response,
                body={"error": {"message": "upstream"}},
            )

        with pytest.raises(APIStatusError) as rejected:
            await middleware.awrap_model_call(request, handler)
        assert rejected.value.status_code == status_code

    run(scenario())


def test_current_four_5mib_images_fit_and_override_recent_history(tmp_path, monkeypatch):
    image_data = b"x" * (5 * 1024 * 1024)
    loaded = []

    async def load(store, database, session_id, attachment_id):
        loaded.append(attachment_id)
        return image_result(attachment_id, image_data)

    image_size = 5 * 1024 * 1024
    patch_attachment_loading(
        monkeypatch,
        load,
        sizes={
            "old-image": image_size,
            "new-1": image_size,
            "new-2": image_size,
            "new-3": image_size,
            "new-4": image_size,
        },
    )
    middleware = ImageInputMiddleware(store=None, database=tmp_path / "demo.sqlite3")
    request = request_for(
        [
            user_message("old-image", content="旧图", job_id=1),
            AIMessage(content="旧图已查看"),
            user_message("new-1", "new-2", "new-3", "new-4", content="四张新图", job_id=2),
        ],
        job_id=2,
    )
    captured = {}

    async def scenario():
        async def handler(modified):
            captured["request"] = modified
            return AIMessage(content="已查看")

        await middleware.awrap_model_call(request, handler)

    run(scenario())
    current_blocks = captured["request"].messages[2].content
    historical_blocks = captured["request"].messages[0].content
    assert [block["type"] for block in current_blocks].count("image") == 4
    assert all(block["type"] != "image" for block in historical_blocks)
    assert any("超出本次图片请求预算" in block["text"] for block in historical_blocks)
    assert loaded == ["new-1", "new-2", "new-3", "new-4"]


def test_over_budget_current_images_are_rejected_before_reading(tmp_path, monkeypatch):
    image_size = 5 * 1024 * 1024

    async def load(store, database, session_id, attachment_id):
        raise AssertionError("over-budget current images must be rejected before file reads")

    patch_attachment_loading(
        monkeypatch,
        load,
        sizes={f"image-{index}": image_size for index in range(1, 6)},
    )
    middleware = ImageInputMiddleware(store=None, database=tmp_path / "demo.sqlite3")
    request = request_for(
        [user_message(*(f"image-{index}" for index in range(1, 6)), content="五张图", job_id=1)],
        job_id=1,
    )

    async def scenario():
        async def handler(modified):
            raise AssertionError("over-budget current images must not reach the gateway")

        with pytest.raises(ImageInputError, match="超过单次 24 MiB"):
            await middleware.awrap_model_call(request, handler)

    run(scenario())


@dataclass(frozen=True)
class GraphContext:
    job_id: int
    session_id: str


def test_deep_agent_checkpoint_keeps_refs_and_replays_image_on_follow_up(tmp_path, monkeypatch):
    from deepagents import create_deep_agent

    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            requests.append(body)
            user_contents = [
                message["content"]
                for message in body["messages"]
                if message.get("role") == "user"
            ]
            assert any(
                any(block.get("type") == "image_url" for block in content)
                for content in user_contents
                if isinstance(content, list)
            )
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for delta, finish_reason in (
                    ({"role": "assistant", "content": "已收到图片"}, None),
                    ({}, "stop"),
                ):
                    packet = {
                        "id": "image-test",
                        "object": "chat.completion.chunk",
                        "created": 1,
                        "model": body["model"],
                        "choices": [{
                            "index": 0,
                            "delta": delta,
                            "finish_reason": finish_reason,
                        }],
                    }
                    self.wfile.write(f"data: {json.dumps(packet, ensure_ascii=False)}\n\n".encode())
                    self.wfile.flush()
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()
                return

            encoded = json.dumps({
                "id": "image-test",
                "object": "chat.completion",
                "created": 1,
                "model": body["model"],
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": "已收到图片"},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *args):
            pass

    async def load(store, database, session_id, attachment_id):
        assert session_id == "graph-session"
        return image_result(attachment_id)

    patch_attachment_loading(monkeypatch, load)
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            model = GatewayChatOpenAI(
                model="deepseek-chat",
                base_url=f"http://127.0.0.1:{server.server_port}/v1",
                api_key="local-test-key",
                use_responses_api=False,
            )
            graph = create_deep_agent(
                model=model,
                tools=[],
                middleware=[ImageInputMiddleware(store=None, database=tmp_path / "demo.sqlite3")],
                context_schema=GraphContext,
                checkpointer=InMemorySaver(),
            )
            config = {"configurable": {"thread_id": "graph-thread"}}

            async def scenario():
                await graph.ainvoke(
                    {"messages": [user_message("graph-image", content="先看这张图", job_id=1)]},
                    config=config,
                    context=GraphContext(job_id=1, session_id="graph-session"),
                )
                await graph.ainvoke(
                    {"messages": [HumanMessage(content="图里有什么？")]},
                    config=config,
                    context=GraphContext(job_id=2, session_id="graph-session"),
                )
                return await graph.aget_state(config)

            snapshot = asyncio.run(scenario())
        finally:
            server.shutdown()
            worker.join()

    human_messages = [
        message for message in snapshot.values["messages"] if isinstance(message, HumanMessage)
    ]
    first = human_messages[0]
    assert first.content == "先看这张图"
    assert first.additional_kwargs[MESSAGE_ATTACHMENT_IDS_KEY] == ["graph-image"]
    assert "base64" not in str(snapshot.values)
    assert len(requests) == 2
    assert all(
        any(
            isinstance(message.get("content"), list)
            and any(block.get("type") == "image_url" for block in message["content"])
            for message in body["messages"]
            if message.get("role") == "user"
        )
        for body in requests
    )


def test_enqueue_chat_binds_attachments_inside_queue_transaction(monkeypatch):
    from nexora_demo import scheduler as scheduler_module
    from nexora_demo.scheduler import Scheduler

    events = []

    class Store:
        def __init__(self):
            self.in_transaction = False

        class Transaction:
            def __init__(self, store):
                self.store = store

            async def __aenter__(self):
                self.store.in_transaction = True
                events.append("transaction-enter")

            async def __aexit__(self, exc_type, exc, traceback):
                events.append("transaction-exit")
                self.store.in_transaction = False

        def transaction(self):
            return self.Transaction(self)

        async def one(self, statement, values=()):
            assert statement.lstrip().startswith("SELECT c.*")
            return None

        async def get_session(self, session_id):
            assert self.in_transaction
            return {"id": session_id, "project_id": "nexora", "agent_id": "architect", "deleted_at": None}

        async def enqueue(self, session_id, content, **kwargs):
            assert self.in_transaction
            assert session_id == "session-1"
            assert content == "带图请求"
            assert "attachment_ids" not in kwargs
            events.append("enqueue")
            return 42

    async def bind_attachments(store, session_id, job_id, attachment_ids):
        assert store.in_transaction
        assert (session_id, job_id, attachment_ids) == ("session-1", 42, ["image-1"])
        events.append("bind")

    monkeypatch.setattr(scheduler_module, "bind_attachments", bind_attachments)
    scheduler = Scheduler(Store(), catalog=None, runtime=None)
    session = {"id": "session-1", "project_id": "nexora", "agent_id": "architect"}

    job_id = asyncio.run(
        scheduler.enqueue_chat(
            session,
            "带图请求",
            None,
            report_failure=True,
            attachment_ids=["image-1"],
        )
    )

    assert job_id == 42
    assert events == ["transaction-enter", "enqueue", "bind", "transaction-exit"]


def test_attachment_exports_keep_the_shared_error_and_loader_contract():
    assert issubclass(image_inputs.AttachmentError, ValueError)
    assert image_inputs.attachment_ids_for_job.__name__ == "attachment_ids_for_job"
    assert image_inputs.load_attachment.__name__ == "load_attachment"
