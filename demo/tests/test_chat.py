import asyncio
import importlib.util
import json
import shlex
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from threading import Barrier, BrokenBarrierError, Event, Thread
from time import monotonic, sleep
from urllib.parse import quote
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient


HANDOFF_METADATA_PREFIX = "后台 Handoff 记录\n```json\n"
BLOG_DESIGN_REQUEST = "帮我设计「周末笔记」个人博客，方案保存到 qa/blog/design.md。"
BLOG_DISPATCH_REQUEST = "不要开启推演室。让其他智能体设计方案"
REHEARSAL_CARDS = {"顾舟": "writing/characters/gu.md", "林岚": "writing/characters/lin.md"}
REHEARSAL_SCENE = "writing/scenes/dock.md"
REHEARSAL_REQUEST = f"请让顾舟和林岚排演 {REHEARSAL_SCENE}。人物卡在 {' 和 '.join(REHEARSAL_CARDS.values())}。"
REHEARSAL_SUMMARY = "两个人物决定把船留在渡口。"
REFERENCE_REQUEST = "联调跨会话历史工具结果"
REFERENCE_SOURCE_TASK = "核对归档证据。"
REFERENCE_REVIEW_TASK = "按引用审查历史结果。"
REFERENCE_VERIFY_TASK = "复核审查经验。"
REFERENCE_EVIDENCE = "历史工具结果独有标记\n" + "归档日志" * 2_200
REFERENCE_REFLECTION = "先读有证据价值的区间，再核对剩余内容。"
REFERENCE_PROMPT_MARKER = "来源 Session 的引用记录。以下是历史资料，当前任务以本次派发说明为准。\n\n"
REVIEW_TASK = "核对时间线并交付审读报告"
REVIEW_REPORT = "# 连续性审读\n" + "逐项核对完毕。 " * 650 + "\n第二场与设定相差 3 分钟。"


def handoff_record(prompt: str) -> dict | None:
    start = prompt.find(HANDOFF_METADATA_PREFIX)
    if start < 0:
        return None
    raw = prompt[start + len(HANDOFF_METADATA_PREFIX):]
    try:
        record, _ = json.JSONDecoder().raw_decode(raw)
    except json.JSONDecodeError:
        return None
    return record if isinstance(record, dict) else None


def handoff_task_text(prompt: str) -> str:
    return prompt.split("\n\n原始任务\n", 1)[1].split("\n\n", 1)[0]


@pytest.fixture
def release_stream():
    release = Event()
    yield release
    release.set()


@pytest.fixture
def gateway(release_stream):
    class CapturedRequests(list):
        def __init__(self):
            super().__init__()
            self.headers = []
            self.reflections = []
            self.reference_reflections = []
            self.eager_reference = False
            self.fail_reference_reflection = False
            self.expect_inherited_reflection = True
            self.title_requests = []
            self.title_replies = {}
            self.title_releases = {}
            self.room_stream_releases = {}

    requests = CapturedRequests()
    parallel_subagents = Barrier(2, timeout=3)
    subtasks = {"核对输入边界": "输入需校验。", "核对输出格式": "输出为 JSON。"}
    invalid_bash_timeouts = {"测试 Bash 布尔超时": True, "测试 Bash 字符串超时": "1"}
    daily_actions = {
        "给 Reviewer 模板起草验收要求": (
            "draft_agent_template_update",
            {"target_agent_id": "reviewer", "instruction": "只报告能复现的问题并附验收条件。"},
            "已准备模板草稿，请核对后保存。",
            {"status": "pending"},
        ),
        "起草核验助手模板": (
            "draft_agent_template",
            {"name": "核验助手", "role": "结果核验", "instruction": "按验收条件核验输出。"},
            "已准备新模板草稿。",
            {"status": "pending"},
        ),
        "起草核验组合": (
            "draft_agent_combination",
            {"name": "核验组合", "agent_ids": ["architect", "reviewer"]},
            "已准备组合草稿。",
            {"status": "pending"},
        ),
        "生成会话笔记": (
            "write_daily_file", {"path": "notes.txt", "content": "日常会话笔记"}, "已生成会话笔记。",
            {"path": "notes.txt"},
        ),
    }

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            user_content = [message["content"] for message in body["messages"] if message["role"] == "user"]
            inputs = [
                content if isinstance(content, str) else "".join(
                    block["text"] for block in content if block["type"] == "text"
                ) for content in user_content
            ]
            images = [
                block["image_url"]["url"] for content in user_content if isinstance(content, list)
                for block in content if block["type"] == "image_url"
            ]
            systems = [
                message["content"] for message in body["messages"]
                if message["role"] == "system" and isinstance(message["content"], str)
            ]
            if systems and systems[0].startswith("生成会话标题"):
                requests.title_requests.append(body)
                source = json.loads(inputs[-1])["source"]
                if release := requests.title_releases.get(source):
                    release.wait(5)
                answer = requests.title_replies.get(source, "")
                if answer is None:
                    self.respond(503, {"error": {"message": "Title service unavailable"}})
                    return
                if isinstance(answer, dict):
                    answer = json.dumps(answer, ensure_ascii=False)
                self.respond(200, {
                    "id": "nexora-test-title",
                    "object": "chat.completion",
                    "created": 1,
                    "model": body["model"],
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": answer},
                        "finish_reason": "stop",
                    }],
                })
                return
            requests.headers.append(self.headers)
            requests.append((self.path, self.headers.get("Authorization"), body))
            if any(text.startswith("跨会话工具结果读取反思") for text in systems):
                requests.reference_reflections.append(body)
                if requests.fail_reference_reflection:
                    self.respond(503, {"error": {"message": "Read reflection unavailable"}})
                    return
                self.respond(200, {
                    "id": "nexora-test-read-reflection",
                    "object": "chat.completion",
                    "created": 1,
                    "model": body["model"],
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": REFERENCE_REFLECTION},
                        "finish_reason": "stop",
                    }],
                    "usage": {"prompt_tokens": 20, "completion_tokens": 9, "total_tokens": 29},
                })
                return
            if any("内部文档自查" in content for content in systems):
                requests.reflections.append(body)
                answer = "保留原样。"
                self.respond(200, {
                    "id": "nexora-test-reflection",
                    "object": "chat.completion",
                    "created": 1,
                    "model": body["model"],
                    "choices": [{
                        "index": 0,
                        "message": {"role": "assistant", "content": answer},
                        "finish_reason": "stop",
                    }],
                })
                return
            if inputs[-1].startswith("耗时请求") or inputs[-1] == "等待后故障":
                sleep(0.2)
            if inputs[-1] in {"模拟一次网关故障", "等待后故障"}:
                self.respond(503, {"error": {"message": "Service unavailable", "type": "server_error"}})
                return
            if inputs[-1] == "上次的项目代号是什么？":
                answer = "雪松" if "项目代号是雪松。" in inputs[:-1] else "这里没有项目代号。"
            elif inputs[-1] == "继续核对验证说明":
                answer = "验证说明已继续核对。"
            elif inputs[-1] == "统计会话用量":
                if not any(message["role"] == "tool" for message in body["messages"]):
                    self.respond_tool_call(body["model"], usage=(
                        {"prompt_tokens": 8000, "completion_tokens": 300, "prompt_cache_hit_tokens": 6000}
                        if body.get("stream_options", {}).get("include_usage") else None
                    ))
                    return
                self.respond_stream(body["model"], "已核对项目。", False, usage=(
                    {"prompt_tokens": 14500, "completion_tokens": 400, "prompt_tokens_details": {"cached_tokens": 0}}
                    if body.get("stream_options", {}).get("include_usage") else None
                ))
                return
            elif inputs[-1] in {"兼容无流式用量的模型", "再次请求旧模型"}:
                if body.get("stream_options"):
                    self.respond(400, {"error": {"message": "Unsupported parameter: stream_options"}})
                    return
                answer = "已收到，模型仍可回复。"
            elif "模型继承测试推演" in inputs[-1]:
                answer = "/finish\n模型继承验证完成。"
            elif "房间流式测试" in inputs[-1]:
                if systems[0].startswith("你是讨论参与者 "):
                    phase, answer, reasoning = "participant", "参与者给出完整发言。", "参与者正在判断。"
                elif "参与者给出完整发言。" in inputs[-1]:
                    phase, answer, reasoning = "finish", "/finish\n推演已完成。", "组织者汇总结论。"
                else:
                    phase, answer, reasoning = "invite", "@p1\n核对房间目标。", "组织者正在选择参与者。"
                if body.get("stream"):
                    self.respond_stream(
                        body["model"], answer, requests.room_stream_releases.get(phase, False), reasoning=reasoning,
                    )
                    return
            elif images:
                answer = "已收到图片内容。"
            else:
                answer = "收到，继续讨论项目。"
            if inputs[-1] == "测试本机 Bash 执行":
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                tool_messages = [
                    item for item in body["messages"][last_user:] if item["role"] == "tool"
                ]
                if not tool_messages:
                    self.respond_tool_call(body["model"], "execute", {
                        "command": (
                            "printf 'first\\n'\n"
                            "printf 'second\\n'\n"
                            "printf 'stderr-value' >&2\n"
                            "exit 4"
                        ),
                        "timeout": 5,
                    })
                    return
                assert "first\nsecond" in tool_messages[-1]["content"]
                assert "[stderr]\nstderr-value" in tool_messages[-1]["content"]
                assert "Command failed with exit code 4" in tool_messages[-1]["content"]
                answer = "Bash 的复合命令已执行并返回了退出码。"
            if inputs[-1] == "测试 Bash 普通输出":
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                tool_messages = [
                    item for item in body["messages"][last_user:] if item["role"] == "tool"
                ]
                if not tool_messages:
                    self.respond_tool_call(body["model"], "execute", {
                        "command": "printf '危险命令已标记\\n'",
                    })
                    return
                assert tool_messages[-1]["content"] == "危险命令已标记\n\n[Command succeeded with exit code 0]"
                answer = "普通输出包含这段文字，但命令成功。"
            if inputs[-1] == "测试 Bash 无效 timeout":
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                tool_messages = [
                    item for item in body["messages"][last_user:] if item["role"] == "tool"
                ]
                if not tool_messages:
                    self.respond_tool_call(body["model"], "execute", {
                        "command": "true",
                        "timeout": 601,
                    })
                    return
                assert "timeout 最大 600 秒" in tool_messages[-1]["content"]
                answer = "无效 timeout 已作为参数错误返回。"
            if inputs[-1] == "测试 Bash 启动失败":
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                tool_messages = [
                    item for item in body["messages"][last_user:] if item["role"] == "tool"
                ]
                if not tool_messages:
                    self.respond_tool_call(body["model"], "execute", {"command": "true"})
                    return
                assert tool_messages[-1]["content"].startswith("Error: Execution not available. 无法启动 Bash")
                assert "/private/deployment/bin/bash" not in tool_messages[-1]["content"]
                answer = "Bash 启动失败已作为工具错误返回。"
            if inputs[-1] in invalid_bash_timeouts or inputs[-1] == "测试 Bash 长输出":
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                tool_messages = [item for item in body["messages"][last_user:] if item["role"] == "tool"]
                if inputs[-1] in invalid_bash_timeouts:
                    if not tool_messages:
                        self.respond_tool_call(body["model"], "execute", {
                            "command": "printf 'ran' > invalid-timeout.txt",
                            "timeout": invalid_bash_timeouts[inputs[-1]],
                        })
                        return
                    result = tool_messages[-1]["content"]
                    assert "timeout" in result and ("整数" in result or "integer" in result)
                    answer = "超时参数必须是整数。"
                else:
                    if not tool_messages:
                        script = (
                            "import sys\n"
                            "sys.stdout.write('a' * 60000 + 'STDOUT-END')\n"
                            "sys.stderr.write('b' * 60000 + 'STDERR-END')"
                        )
                        self.respond_tool_call(body["model"], "execute", {"command": f"python3 -c {shlex.quote(script)}"})
                        return
                    result = tool_messages[-1]["content"]
                    assert "STDOUT-END" in result and "STDERR-END" in result
                    assert "large_tool_results" not in result
                    answer = "已收到标准输出和标准错误的尾部。"
            if inputs[-1] == "发现 MCP 服务":
                tool_messages = [item for item in body["messages"] if item["role"] == "tool"]
                if not tool_messages:
                    self.respond_tool_call(body["model"], "list_mcp_tools", {})
                    return
                assert "openai-developer-docs" in tool_messages[-1]["content"]
                answer = "已核对 MCP 服务。"
            if inputs[-1] == "核对本机技能参考资料":
                assert any("local-fixture-check" in item["content"] for item in body["messages"] if item["role"] == "system")
                tool_messages = [item for item in body["messages"] if item["role"] == "tool"]
                if not tool_messages:
                    self.respond_tool_call(body["model"], "read_agent_skill", {
                        "skill_id": "local-fixture-check", "path": "references/example.md",
                    })
                    return
                assert tool_messages[-1]["content"] == "约定用例：仅在成功写入后报告交付。\n"
                answer = "已读取本机技能的参考资料。"
            dispatch_prompts = {"叫 Architect 给接口意见": "architect", "叫 Reviewer 检查接口": "reviewer"}
            latest = inputs[-1]
            if latest == "请开个推演室讨论恢复行为":
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                results = [item for item in body["messages"][last_user:] if item["role"] == "tool"]
                if len(results) == 1:
                    assert json.loads(results[0]["content"])["error"]
                    self.respond_tool_call(body["model"], "read_agent_skill", {"skill_id": "room-launch"})
                    return
                if len(results) == 2:
                    assert "推演" in results[-1]["content"]
                    self.respond_tool_call(body["model"], "list_project_room_skills")
                    return
                if len(results) in {0, 3}:
                    if results:
                        options = json.loads(results[-1]["content"])
                        developer = next(item for item in options["members"] if item["id"] == "developer")
                        assert developer["skills"][0]["id"] == "implementation"
                        assert developer["skills"][0]["description"]
                        assert "review" in {skill["id"] for skill in options["organizer"]["skills"]}
                    self.respond_tool_call(body["model"], "start_project_room", {
                        "title": "恢复方案", "goal": "讨论重试时如何避免重复执行",
                        "participant_agent_ids": ["developer", "reviewer"],
                        "participant_skill_ids": {"developer": ["implementation"], "reviewer": []},
                        "organizer_skill_ids": ["review"],
                    })
                    return
                assert json.loads(results[-1]["content"])["room_id"]
                answer = "已开房。"
            elif latest == REHEARSAL_REQUEST:
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                results = [item["content"] for item in body["messages"][last_user:] if item["role"] == "tool"]
                preparation = [
                    ("read_agent_skill", {"skill_id": "longform-workflow"}),
                    ("read_agent_skill", {"skill_id": "room-launch"}),
                    ("list_project_room_skills", {"temporary_template_ids": ["character-actor"]}),
                    *(("read_project_file", {"path": path}) for path in REHEARSAL_CARDS.values()),
                ]
                if len(results) < len(preparation):
                    name, arguments = preparation[len(results)]
                    self.respond_tool_call(body["model"], name, arguments)
                    return
                if len(results) == len(preparation):
                    options = json.loads(results[2]).get("temporary_templates", [])
                    if not any(item["id"] == "character-actor" and any(
                        skill["id"] == "character-rehearsal" for skill in item["skills"]
                    ) for item in options):
                        self.respond_stream(body["model"], "没有可用的人物扮演模板。", False)
                        return
                    self.respond_tool_call(body["model"], "start_project_room", {
                        "title": "雨夜渡口排演", "goal": "推演两个人物是否出船",
                        "participant_agent_ids": [], "file_paths": [REHEARSAL_SCENE],
                        "temporary_participants": [
                            {"template_id": "character-actor", "name": name,
                             "instruction": json.loads(profile)["content"], "instruction_paths": [path],
                             "skill_ids": ["character-rehearsal"]}
                            for (name, path), profile in zip(REHEARSAL_CARDS.items(), results[3:], strict=True)
                        ],
                    })
                    return
                answer = "人物排演已开房。" if json.loads(results[-1]).get("room_id") else "人物排演开房失败。"
            elif latest == "请把推演建议交给项目调度":
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                results = [item for item in body["messages"][last_user:] if item["role"] == "tool"]
                if not results:
                    self.respond_tool_call(body["model"], "request_project_room", {
                        "title": "接口约束评估", "goal": "核对失败状态能否被调用方区分",
                        "participant_agent_ids": ["developer", "reviewer"],
                    })
                    return
                assert json.loads(results[-1]["content"])["request_id"]
                answer = "已把推演建议交给调度。"
            elif latest.startswith("推演室回执\n"):
                if REHEARSAL_SUMMARY in latest:
                    answer = "已收回人物排演记录。"
                else:
                    assert "复用同一任务标识" in latest
                    answer = "已接续原会话。"
            elif "接口约束评估" in latest and "核对失败状态能否被调用方区分" in latest:
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                results = [item for item in body["messages"][last_user:] if item["role"] == "tool"]
                if not results:
                    self.respond_tool_call(body["model"], "read_agent_skill", {"skill_id": "room-launch"})
                    return
                if len(results) == 1:
                    self.respond_tool_call(body["model"], "start_project_room", {
                        "title": "接口约束评估", "goal": "核对失败状态能否被调用方区分",
                        "participant_agent_ids": ["developer", "reviewer"],
                    })
                    return
                assert json.loads(results[-1]["content"])["room_id"]
                answer = "已按请求开房。"
            handoff = handoff_record(latest)
            handoff_kind = handoff.get("message_type") if handoff else None
            handoff_task = handoff_task_text(latest) if handoff else None
            requested_path = None
            if handoff_task:
                handoff_task, _, requested_path = handoff_task.partition("\n保存路径 ")
            if latest.startswith(REFERENCE_REQUEST) or handoff_task in {
                REFERENCE_SOURCE_TASK, REFERENCE_REVIEW_TASK, REFERENCE_VERIFY_TASK,
            }:
                self.respond_session_reference(body, latest, handoff, handoff_task)
                return
            if latest in {"派发后重复查询", "派发后模型报错", "派发后等待回执"}:
                tool_messages = [item for item in body["messages"] if item["role"] == "tool"]
                if not tool_messages:
                    self.respond_tool_call(body["model"], "delegate_project_agent", {
                        "agent_id": "architect", "task": "等待测试信号后提交接口意见。",
                    })
                elif latest == "派发后模型报错":
                    self.respond(503, {"error": {"message": "Service unavailable", "type": "server_error"}})
                elif latest == "派发后等待回执":
                    names = {item["function"]["name"] for item in body["tools"]}
                    if "wait_for_handoff_report" in names and len(tool_messages) == 1:
                        self.respond_tool_call(body["model"], "wait_for_handoff_report")
                    else:
                        self.respond(400, {"error": {"message": "缺少等待工具或等待后再次调用了模型"}})
                elif len(tool_messages) == 2:
                    self.respond_tool_call(body["model"], "project_overview")
                else:
                    receipt = json.loads(tool_messages[0]["content"])
                    self.respond_tool_call(body["model"], "get_project_handoff", {"handoff_id": receipt["handoff_id"]})
                return
            if latest == "在项目里安排故事策划":
                tool_results = [item for item in body["messages"] if item["role"] == "tool"]
                if not tool_results:
                    self.respond_tool_call(body["model"], "delegate_project_agent", {
                        "agent_id": "story-planner", "task": "用普通项目会话保存小说大纲",
                    })
                    return
                answer = "大纲任务已派给 Story Planner。"
            elif handoff_task == "用普通项目会话保存小说大纲":
                if handoff_kind == "handoff_assignment":
                    tool_results = [item for item in body["messages"] if item["role"] == "tool"]
                    if not tool_results:
                        self.respond_tool_call(body["model"], "write_project_file", {
                            "path": "writing/plans/outline.md", "content": "# 江岸大纲\n\n渡口发生了变化。",
                        })
                        return
                    assert json.loads(tool_results[-1]["content"])["path"] == "writing/plans/outline.md"
                    answer = "大纲保存在 writing/plans/outline.md。"
                else:
                    assert "大纲保存在 writing/plans/outline.md" in latest
                    answer = "已收到故事策划的大纲。"
            elif latest == BLOG_DISPATCH_REQUEST:
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                if any(item["role"] == "tool" for item in body["messages"][last_user:]):
                    answer = "已派发博客设计任务。"
                elif BLOG_DESIGN_REQUEST in inputs[:-1]:
                    self.respond_tool_call(body["model"], "delegate_project_agent", {
                        "agent_id": "architect", "task": BLOG_DESIGN_REQUEST,
                    })
                    return
                else:
                    answer = "缺少博客设计需求。"
            elif handoff_task == BLOG_DESIGN_REQUEST:
                answer = "已核对博客设计需求。"
            elif latest.startswith("做一个可打开的博客") or latest.startswith("继续完善博客"):
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                tool_results = [json.loads(item["content"]) for item in body["messages"][last_user:] if item["role"] == "tool"]
                if not tool_results:
                    options = {"agent_id": "developer", "task": "交付一份博客初稿"}
                    if "\n文件交接 " in latest:
                        options.update(json.loads(latest.split("\n文件交接 ", 1)[1].splitlines()[0]))
                    if latest.startswith("继续完善博客"):
                        snapshot = json.loads(latest.split("近期派发回执\n", 1)[1].splitlines()[0])
                        options.update(task="给原博客补上介绍", target_session_id=snapshot[0]["target_session_id"])
                    self.respond_tool_call(body["model"], "delegate_project_agent", options)
                    return
                assert tool_results[-1]["session_id"]
                answer = "已发给项目成员。"
            elif handoff_kind == "handoff_assignment" and handoff_task == REVIEW_TASK:
                answer = REVIEW_REPORT
            elif handoff_kind == "handoff_report" and handoff_task == REVIEW_TASK:
                answer = "已收到审读回执。"
            elif (
                handoff_kind == "handoff_report"
                and handoff_task in {"交付一份博客初稿", "给原博客补上介绍"}
            ) or (
                latest.startswith("汇总本轮委派结果")
                and ("交付一份博客初稿" in latest or "给原博客补上介绍" in latest)
            ):
                if handoff_kind != "handoff_report" or handoff_record(latest)["execution_status"] == "completed":
                    assert "博客报告" in latest
                assert "delegate_project_agent" in {item["function"]["name"] for item in body["tools"]}
                if handoff_kind == "handoff_report" and "\n已写入 " in latest:
                    reported_path = latest.rsplit("\n已写入 ", 1)[1]
                    if body["messages"][-1]["role"] != "tool":
                        self.respond_tool_call(body["model"], "read_project_file", {"path": reported_path})
                        return
                    assert json.loads(body["messages"][-1]["content"])["content"] == "# 验证说明"
                answer = "已核对当前派发的博客交付。"
            elif (
                handoff_kind == "handoff_assignment"
                and handoff_task in {"交付一份博客初稿", "给原博客补上介绍"}
            ) or latest.startswith("交付一份博客初稿") or latest.startswith("给原博客补上介绍"):
                task = handoff_task or latest
                revised = task == "给原博客补上介绍"
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                tool_results = [json.loads(item["content"]) for item in body["messages"][last_user:] if item["role"] == "tool"]
                paths = handoff_record(latest) or {}
                references = paths.get("input_file_paths", [])
                output = requested_path or "index.html"
                if len(tool_results) < len(references):
                    self.respond_tool_call(body["model"], "read_project_file", {"path": references[len(tool_results)]})
                    return
                if references and len(tool_results) == len(references):
                    assert all(item["content"] == "仅通过读取工具获取的设计正文" for item in tool_results)
                    self.respond_tool_call(body["model"], "write_project_file", {"path": output, "content": "# 验证说明"})
                    return
                if not tool_results:
                    if revised:
                        self.respond_tool_call(body["model"], "edit_project_file", {
                            "path": "index.html", "old_text": "<main>博客</main>",
                            "new_text": "<main>博客与介绍</main>",
                        })
                    else:
                        self.respond_tool_call(body["model"], "write_project_file", {
                            "path": "index.html", "content": "<!doctype html><main>博客</main>",
                        })
                    return
                assert tool_results[-1]["path"] == output
                answer = "博客报告：首页内容已整理。"
                if requested_path:
                    answer += f"\n已写入 {output}"
            elif latest.startswith("为双会话安排待办 "):
                prompt = latest
                target_ids = json.loads(prompt.split("为双会话安排待办 ", 1)[1].splitlines()[0])
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                tool_results = [json.loads(item["content"]) for item in body["messages"][last_user:] if item["role"] == "tool"]
                names = {item["function"]["name"] for item in body.get("tools", [])}
                if not {"update_project_plan", "delegate_project_agent"} <= names:
                    self.respond(400, {"error": {"message": "缺少调度待办或委派工具"}})
                    return
                if prompt.startswith("为双会话安排待办 "):
                    if not tool_results:
                        self.respond_tool_call(body["model"], "update_project_plan", {
                            "expected_revision": 0, "changes": [{"title": "核对登录接口", "status": "in_progress"}],
                        })
                        return
                    if len(tool_results) == 1 and "items" in tool_results[0]:
                        todo_id = tool_results[0]["items"][0]["id"]
                        self.respond_tool_calls(body["model"], [
                            ("delegate_project_agent", {
                                "agent_id": "developer", "task": "检查登录接口并提交核对结果。",
                                "todo_id": todo_id, "target_session_id": target_id,
                            }) for target_id in target_ids
                        ], "两个会话独立核对。")
                        return
                    answer = "两份核对已派发。"
            elif (
                handoff_kind == "handoff_report"
                and handoff_task == "检查登录接口并提交核对结果。"
            ) or (
                latest.startswith("汇总本轮委派结果") and "为双会话安排待办 " in latest
            ):
                last_user = max(index for index, item in enumerate(body["messages"]) if item["role"] == "user")
                tool_results = [json.loads(item["content"]) for item in body["messages"][last_user:] if item["role"] == "tool"]
                names = {item["function"]["name"] for item in body.get("tools", [])}
                if not {"read_project_plan", "update_project_plan", "delegate_project_agent"} <= names:
                    self.respond(400, {"error": {"message": "回执处理缺少现有状态工具"}})
                    return
                dispatch_snapshot = next(
                    (item for item in reversed(tool_results) if "recent_dispatches" in item),
                    None,
                )
                if dispatch_snapshot is None:
                    self.respond_tool_call(body["model"], "read_project_plan")
                    return
                plan = next(item for item in reversed(tool_results) if "items" in item)
                recent = dispatch_snapshot["recent_dispatches"]
                terminal = [item for item in recent if item["status"] in {"completed", "failed", "cancelled"}]
                todo = plan["items"][0]
                if len(recent) == 2 and len(terminal) == 2 and todo["status"] != "completed":
                    self.respond_tool_call(body["model"], "update_project_plan", {
                        "expected_revision": plan["revision"],
                        "changes": [{"id": todo["id"], "status": "completed"}],
                    })
                    return
                dispatched = any(
                    "source_session_id" in item and "handoff_id" in item
                    for item in tool_results
                )
                if len(recent) == 2 and todo["status"] == "completed" and not dispatched:
                    target_session_id = recent[-1]["target_session_id"]
                    self.respond_tool_call(body["model"], "delegate_project_agent", {
                        "agent_id": "developer", "task": "补写验证结论。",
                        "todo_id": todo["id"], "target_session_id": target_session_id,
                    })
                    return
                answer = "根据本次回执更新了待办。"
            elif inputs[-1] in dispatch_prompts:
                tool_messages = [item for item in body["messages"] if item["role"] == "tool"]
                names = {item["function"]["name"] for item in body.get("tools", [])}
                if not tool_messages and "delegate_project_agent" in names:
                    self.respond_tool_call(
                        body["model"], "delegate_project_agent",
                        {"agent_id": dispatch_prompts[inputs[-1]], "task": "核对接口并提交两条意见。"},
                        reasoning="需要发给项目角色处理。",
                    )
                    return
                if tool_messages:
                    receipt = json.loads(tool_messages[-1]["content"])
                    if receipt.get("status") not in {"queued", "needs_confirmation", "delivered", "completed"}:
                        self.respond(400, {"error": {"type": "invalid_delegate_receipt"}})
                        return
                    answer = "已委派，等项目成员提交结果。"
            elif handoff_kind == "handoff_report" or "汇总本轮委派结果" in inputs[-1]:
                assert any(text in inputs[-1] for text in (
                    "目标 Agent 实际提交了接口意见", "补充验证结论", "已拒绝",
                ))
                answer = "这是根据真实交接结果生成的总结。"
            elif handoff_task == "补写验证结论。":
                answer = "补充验证结论：登录接口已复核。"
            elif handoff_task == "等待测试信号后提交接口意见。":
                release_stream.wait(5)
                answer = "目标 Agent 实际提交了接口意见。"
            elif handoff_task == "核对接口并提交两条意见。" or inputs[-1].startswith("核对接口并提交两条意见。"):
                answer = "目标 Agent 实际提交了接口意见。"
            if inputs[-1] in {"仅返回思考测试", "输出上限空回复测试"}:
                self.respond_stream(
                    body["model"], "", False, reasoning="模拟只有推理的回复。",
                    finish_reason="length" if inputs[-1] == "输出上限空回复测试" else "stop",
                )
                return
            if inputs[-1] == "模型请求超时测试":
                sleep(1.3)
            if inputs[-1] == "查看当前项目的工具联调" and body.get("tools"):
                tool_results = [message for message in body["messages"] if message["role"] == "tool"]
                if not tool_results:
                    self.respond_tool_call(body["model"])
                    return
                tool_request = next(message for message in body["messages"] if message.get("tool_calls"))
                if tool_request.get("reasoning_content") != "需要先读取项目。" or "Nexora Demo" not in tool_results[-1]["content"]:
                    self.respond(400, {"error": {"type": "invalid_tool_history", "message": "missing tool context"}})
                    return
                answer = "已经读取了项目概况。"
            if inputs[-1] == "停止时保留过程":
                tool_results = [message for message in body["messages"] if message["role"] == "tool"]
                if not tool_results:
                    self.respond_tool_call(body["model"], "write_project_file", {
                        "path": "notes/stop-check.md", "content": "确认文件变更保留。",
                    })
                    return
                answer = "已经写入验证记录。"
            if inputs[-1] == "并行核对独立子任务":
                tool_results = [message for message in body["messages"] if message["role"] == "tool"]
                tool_names = {item["function"]["name"] for item in body.get("tools", [])}
                if not tool_results and "task" in tool_names:
                    self.respond_tool_calls(body["model"], [
                        ("task", {"description": task, "subagent_type": "general-purpose"})
                        for task in subtasks
                    ], "两项核对可以同时进行。")
                    return
                if tool_results:
                    answer = "\n".join(message["content"] for message in tool_results)
            elif inputs[-1] in subtasks:
                tool_results = [message for message in body["messages"] if message["role"] == "tool"]
                if not tool_results:
                    try:
                        parallel_subagents.wait()
                    except BrokenBarrierError:
                        self.respond(503, {"error": {"message": "Subagents did not run concurrently"}})
                        return
                    if inputs[-1] == "核对输入边界":
                        self.respond_tool_call(body["model"], "get_project_handoff", {"handoff_id": "absent"})
                    else:
                        self.respond_tool_call(body["model"], "project_overview")
                    return
                answer = subtasks[inputs[-1]]
            if inputs[-1] in daily_actions:
                tool_name, arguments, answer, expected = daily_actions[inputs[-1]]
                last_user = max(
                    index for index, message in enumerate(body["messages"]) if message["role"] == "user"
                )
                tool_results = [message for message in body["messages"][last_user:] if message["role"] == "tool"]
                if not tool_results:
                    names = {item["function"]["name"] for item in body.get("tools", [])}
                    assert tool_name in names
                    self.respond_tool_call(body["model"], tool_name, arguments)
                    return
                result = json.loads(tool_results[-1]["content"])
                assert expected.items() <= result.items(), result
            if body.get("stream"):
                self.respond_stream(
                    body["model"], answer, inputs[-1] in {"增量输出测试", "停止时保留过程", BLOG_DESIGN_REQUEST},
                )
                return
            self.respond(200, {
                "id": "nexora-test-completion",
                "object": "chat.completion",
                "created": 1,
                "model": body["model"],
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": answer},
                    "finish_reason": "stop",
                }],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            })

        def respond_session_reference(self, body, latest, handoff, task):
            model = body["model"]
            last_user = max(i for i, message in enumerate(body["messages"]) if message["role"] == "user")
            tools = [message for message in body["messages"][last_user:] if message["role"] == "tool"]
            if handoff is None or handoff["message_type"] == "handoff_report":
                next_task = {
                    None: ("developer", REFERENCE_SOURCE_TASK),
                    REFERENCE_SOURCE_TASK: ("reviewer", REFERENCE_REVIEW_TASK),
                    REFERENCE_REVIEW_TASK: ("architect", REFERENCE_VERIFY_TASK),
                }.get(task)
                if next_task and not tools:
                    agent_id, task = next_task
                    args = {"agent_id": agent_id, "task": task}
                    if handoff:
                        args.update(
                            reference_session_id=handoff["from_session_id"],
                            dispatch_reflection="回执和下一步任务相关，附带来源会话供接手核对。",
                        )
                    self.respond_tool_call(model, "delegate_project_agent", args)
                else:
                    self.respond_stream(model, "已处理协作回执。", False)
                return

            if task == REFERENCE_SOURCE_TASK:
                if not tools:
                    self.respond_tool_call(model, "read_project_file", {"path": "evidence.txt"}, "历史私有推理标记")
                else:
                    self.respond_stream(model, "源会话已核对证据。", False)
                return

            if REFERENCE_PROMPT_MARKER not in latest:
                self.respond(400, {"error": {"message": "没有收到来源会话引用"}})
                return
            reference, _ = json.JSONDecoder().raw_decode(latest.split(REFERENCE_PROMPT_MARKER, 1)[1])
            records = [record for turn in reference["turns"] for record in turn["records"]]
            if task == REFERENCE_VERIFY_TASK:
                inherited = any(record.get("text") == REFERENCE_REFLECTION for record in records)
                if inherited != requests.expect_inherited_reflection:
                    self.respond(400, {"error": {"message": "跨会话反思的可见性与实验组不符"}})
                    return
                self.respond_stream(model, "已复用 Reviewer 的读取经验。" if inherited else "已完成独立核验。", False)
                return
            if requests.eager_reference:
                content = next(
                    record["content"] for record in records
                    if record.get("name") == "read_project_file" and "content" in record
                )
                assert json.loads(content)["content"] == REFERENCE_EVIDENCE
                assert "历史私有推理标记" not in json.dumps(reference, ensure_ascii=False)
                assert "read_session_tool_result" not in {tool["function"]["name"] for tool in body["tools"]}
                self.respond_stream(model, "工具证据全文已核对。", False)
                return
            result_id = next((
                record["result_id"] for record in records
                if record.get("name") == "read_project_file" and record.get("result_id")
            ), None)
            if not result_id:
                self.respond(400, {"error": {"message": "引用未提供工具结果 ID"}})
                return
            if len(tools) < 2:
                args = {"result_id": result_id, "limit": 80} if not tools else {"result_id": result_id}
                self.respond_tool_call(model, "read_session_tool_result", args)
                return
            self.respond_stream(model, "工具证据已核对。", False)

        def respond_stream(self, model, answer, pause, *, reasoning=None, finish_reason="stop", usage=None):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()

            def chunk(delta, finish_reason=None):
                packet = {
                    "id": "nexora-test-completion",
                    "object": "chat.completion.chunk",
                    "created": 1,
                    "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
                }
                self.wfile.write(f"data: {json.dumps(packet)}\n\n".encode())
                self.wfile.flush()

            if reasoning or pause:
                chunk({"role": "assistant", "reasoning_content": reasoning or "测试内部数据"})
            chunk({"role": "assistant", "content": answer[:3]})
            if pause:
                (release_stream if pause is True else pause).wait(5)
            if usage is not None:
                sleep(0.04)
            if answer[3:]:
                chunk({"content": answer[3:]})
            chunk({}, finish_reason)
            self.finish_stream(model, usage)

        def respond_tool_call(self, model, name="project_overview", args=None, reasoning="需要先读取项目。", *, usage=None):
            self.respond_tool_calls(model, [(name, args or {})], reasoning, usage=usage)

        def respond_tool_calls(self, model, calls, reasoning, *, usage=None):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for delta, finish in (
                ({"role": "assistant", "reasoning_content": reasoning}, None),
                ({"content": "我先核对项目。"}, None),
                ({"tool_calls": [{
                    "index": index, "id": f"test-call-{len(requests)}-{index}", "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
                } for index, (name, args) in enumerate(calls)]}, None),
                ({}, "tool_calls"),
            ):
                packet = {
                    "id": "nexora-tool-completion", "object": "chat.completion.chunk",
                    "created": 1, "model": model,
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
                }
                self.wfile.write(f"data: {json.dumps(packet)}\n\n".encode())
                self.wfile.flush()
            self.finish_stream(model, usage)

        def finish_stream(self, model, usage):
            if usage is not None:
                usage = {"total_tokens": usage["prompt_tokens"] + usage["completion_tokens"], **usage}
                packet = {
                    "id": "nexora-test-completion", "object": "chat.completion.chunk",
                    "created": 1, "model": model, "choices": [], "usage": usage,
                }
                self.wfile.write(f"data: {json.dumps(packet)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()

        def respond(self, status, body):
            encoded = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", requests
        finally:
            server.shutdown()
            worker.join()


def open_demo(
    base_url, database, model="trae-cn/test-model", *, local_skill_roots=(), context_experiment="E",
    document_context="progressive", handoff_context="progressive",
):
    assert importlib.util.find_spec("nexora_demo"), "Demo 应提供可启动的 FastAPI 应用"
    from nexora_demo.app import create_app
    from nexora_demo.config import Settings

    settings = Settings(
        base_url=base_url,
        api_key="test-credential",
        model=model,
        database=database,
        local_skill_roots=local_skill_roots,
        context_experiment=context_experiment,
        document_context=document_context,
        handoff_context=handoff_context,
    )
    return TestClient(create_app(settings))


def start_session(client, agent_id):
    response = client.post("/api/sessions", json={"agent_id": agent_id})
    assert response.status_code == 201, response.text
    return response.json()["id"]


def send(client, session_id, content):
    return client.post(f"/api/sessions/{session_id}/messages", json={"content": content})


@pytest.mark.parametrize(("group", "fail_reflection"), [
    ("B", False), ("C", False), ("D", False), ("E", False), ("E", True),
])
def test_cross_session_tool_result_reflection_workflow(gateway, tmp_path, group, fail_reflection):
    from nexora_demo.local_shell import workspace_directory

    base_url, requests = gateway
    requests.fail_reference_reflection = fail_reflection
    requests.expect_inherited_reflection = group == "E" and not fail_reflection
    database = tmp_path / "session-reference-flow.sqlite3"
    workspace = workspace_directory(database, "nexora")
    workspace.mkdir(parents=True)
    (workspace / "evidence.txt").write_text(REFERENCE_EVIDENCE, encoding="utf-8")

    with open_demo(base_url, database, context_experiment=group) as client:
        coordinator = start_session(client, "orchestrator")
        launched = client.post(
            f"/api/sessions/{coordinator}/collaborations", json={"content": REFERENCE_REQUEST},
        )
        assert launched.status_code == 202, launched.text
        completed = wait_workspace(client, "nexora", lambda data: any(
            handoff["reason"] == REFERENCE_VERIFY_TASK and handoff["status"] == "completed"
            for handoff in data["handoffs"]
        ))
        source, review, following = (
            next(handoff for handoff in completed["handoffs"] if handoff["reason"] == task)
            for task in (REFERENCE_SOURCE_TASK, REFERENCE_REVIEW_TASK, REFERENCE_VERIFY_TASK)
        )
        source_id, review_id, next_id = (
            handoff["target_session_id"] for handoff in (source, review, following)
        )
        reviewer = client.get(f"/api/sessions/{review_id}/messages").json()["messages"]
        origin = client.get(f"/api/sessions/{source_id}/messages").json()["messages"]
        assignment = next(message for message in reviewer if message.get("session_reference"))
        reference = assignment["session_reference"]
        assert reference["session_id"] == source_id
        assert "历史工具结果独有标记" not in json.dumps(reference, ensure_ascii=False)
        assert "历史私有推理标记" not in json.dumps(reference, ensure_ascii=False)
        tool_call = next(
            record for turn in reference["turns"] for record in turn["records"]
            if record["kind"] == "tool" and record["name"] == "read_project_file"
        )
        assert tool_call["arguments"]["path"] == "evidence.txt"
        expected_dispatch = "回执和下一步任务相关，附带来源会话供接手核对。" if group in {"D", "E"} else None
        assert review.get("dispatch_reflection") == expected_dispatch
        reviewer_reflections = [message for message in reviewer if message.get("reflection") == "tool_result"]
        expected_reflections = [REFERENCE_REFLECTION] if group != "B" and not fail_reflection else []
        assert [message["content"] for message in reviewer_reflections] == expected_reflections
        assert all(message.get("reflection") is None for message in origin)
        expected_reflection_calls = int(group != "B")
        assert len(requests.reference_reflections) == expected_reflection_calls
        for request in requests.reference_reflections:
            assert len(request["messages"][-1]["content"]) < len(REFERENCE_EVIDENCE)

        following_messages = client.get(f"/api/sessions/{next_id}/messages").json()["messages"]
        expected_result = "已复用 Reviewer 的读取经验。" if requests.expect_inherited_reflection else "已完成独立核验。"
        assert following_messages[-1]["content"] == expected_result
        result_path = f"/api/sessions/{review_id}/handoffs/{review['id']}/tool-results/{tool_call['result_id']}"
        result = client.get(result_path)
        assert result.status_code == 200, result.text
        archived_content = result.json()["content"]
        assert json.loads(archived_content)["content"] == REFERENCE_EVIDENCE
        assert archived_content in [
            message["content"]
            for _, _, body in requests for message in body["messages"]
            if message["role"] == "tool"
        ]
        assert len(requests.reference_reflections) == expected_reflection_calls


def test_eager_document_and_handoff_context_reaches_provider(gateway, tmp_path):
    from nexora_demo.context_treatment import PRELOAD_MARKER
    from nexora_demo.local_shell import workspace_directory

    base_url, requests = gateway
    requests.eager_reference = True
    requests.expect_inherited_reflection = False
    database = tmp_path / "eager.sqlite3"
    workspace = workspace_directory(database, "nexora")
    workspace.mkdir(parents=True)
    (workspace / "evidence.txt").write_text(REFERENCE_EVIDENCE, encoding="utf-8")
    (workspace / "plain.md").write_text("预载的普通文档", encoding="utf-8")
    (workspace / "registered.md").write_text("---\ntitle: 雾河\n---\n预载的标记文档", encoding="utf-8")
    (workspace / ".git").mkdir()
    (workspace / ".git" / "hidden.md").write_text("保留目录中的文档", encoding="utf-8")

    with open_demo(base_url, database, document_context="eager", handoff_context="eager") as client:
        coordinator = start_session(client, "orchestrator")
        response = client.post(f"/api/sessions/{coordinator}/collaborations", json={"content": REFERENCE_REQUEST})
        assert response.status_code == 202, response.text
        finished = wait_workspace(client, "nexora", lambda data: any(
            handoff["reason"] == REFERENCE_VERIFY_TASK and handoff["status"] == "completed"
            for handoff in data["handoffs"]
        ))
        review = next(handoff for handoff in finished["handoffs"] if handoff["reason"] == REFERENCE_REVIEW_TASK)
        messages = client.get(f"/api/sessions/{review['target_session_id']}/messages").json()["messages"]
        assert messages[-1]["content"] == "工具证据全文已核对。"
        assert all(PRELOAD_MARKER not in message["content"] for message in messages)
        payloads = [body for _, _, body in requests if body.get("tools")]
        assert payloads
        for body in payloads:
            schemas = {tool["function"]["name"] for tool in body["tools"]}
            assert not schemas.intersection({"list_shared_documents", "read_session_tool_result"})
            inputs = [message["content"] for message in body["messages"] if message["role"] == "user"]
            assert sum(PRELOAD_MARKER in content for content in inputs) == 1
            assert "预载的普通文档" in inputs[-1] and "预载的标记文档" in inputs[-1]
            assert "保留目录中的文档" not in inputs[-1]
        assert not requests.reference_reflections


def test_document_preload_honors_read_scope_and_pins_the_current_job(tmp_path):
    from nexora_demo.context_treatment import preload_documents

    workspace = tmp_path / "story"
    public = workspace / "readable" / "chapters"
    public.mkdir(parents=True)
    outside = workspace / "private.md"
    outside.write_text("其他范围的原文", encoding="utf-8")
    chapter = public / "chapter.md"
    chapter.write_text("当前原文", encoding="utf-8")
    (public / "other.md").symlink_to(outside)
    database = tmp_path / "data" / "experiment.sqlite3"
    scope = ["readable/chapters"]

    first = preload_documents(database, workspace, scope, 1)
    assert "当前原文" in first
    assert "其他范围的原文" not in first
    assert "other.md" not in first
    chapter.write_text("后续修改", encoding="utf-8")
    assert preload_documents(database, workspace, scope, 1) == first
    assert "后续修改" in preload_documents(database, workspace, scope, 2)
    with pytest.raises(ValueError, match="授权已更改"):
        preload_documents(database, workspace, [], 1)


def test_first_message_creates_a_titled_project_session_with_its_image(gateway, tmp_path):
    from PIL import Image

    base_url, _ = gateway
    buffer = BytesIO()
    Image.new("RGB", (8, 8), "blue").save(buffer, "PNG")
    session_id = str(uuid4())
    fields = {"session_id": session_id, "project_id": "nexora", "agent_id": "architect"}
    with open_demo(base_url, tmp_path / "first-message.sqlite3") as client:
        rejected = client.post("/api/sessions/first-message", data={**fields, "content": "设计首页"}, files=[
            ("images", ("reference.png", buffer.getvalue(), "image/png")),
            ("images", ("invalid.png", b"invalid", "image/png")),
        ])
        assert rejected.status_code == 415, rejected.text
        assert client.get("/api/workspace", params={"project_id": "nexora"}).json()["sessions"] == []
        assert not (tmp_path / "chat-attachments" / session_id).exists()

        accepted = client.post("/api/sessions/first-message", data=fields, files={
            "images": ("reference.png", buffer.getvalue(), "image/png"),
        })
        assert accepted.status_code == 201, accepted.text
        data = accepted.json()
        assert data["session"]["id"] == session_id
        assert data["session"]["title"] == "图片对话"
        assert data["session"]["agent_id"] == "architect"
        attachment, = data["messages"][0]["attachments"]
        assert attachment["filename"] == "reference.png"
        assert client.get(f"/api/sessions/{session_id}/attachments/{attachment['id']}").content == buffer.getvalue()

        repeated = client.post("/api/sessions/first-message", data={**fields, "content": "重复提交"})
        assert repeated.status_code == 409
        visible = client.get(f"/api/sessions/{session_id}/messages").json()["messages"]
        assert [message["content"] for message in visible if message["role"] == "user"] == [""]


def test_first_message_in_collaboration_opens_only_the_coordinator_session(gateway, tmp_path):
    base_url, _ = gateway
    session_id = str(uuid4())
    fields = {
        "session_id": session_id, "project_id": "nexora", "agent_id": "architect", "mode": "collaboration",
    }
    with open_demo(base_url, tmp_path / "first-collaboration.sqlite3") as client:
        empty = client.post("/api/sessions/first-message", data=fields)
        assert empty.status_code == 422
        response = client.post("/api/sessions/first-message", data={**fields, "content": "整理项目交付目标"})
        assert response.status_code == 201, response.text
        assert response.json()["session"]["agent_id"] == "orchestrator"
        workspace = client.get("/api/workspace", params={"project_id": "nexora"}).json()
        assert [session["id"] for session in workspace["sessions"]] == [session_id]
        collaboration, = workspace["collaborations"]
        assert collaboration["request"] == "整理项目交付目标"
        assert collaboration["orchestrator_session_id"] == session_id


@pytest.mark.parametrize("project_id", ["nexora", None])
def test_first_message_title_is_generated_once_outside_the_conversation(gateway, tmp_path, project_id):
    base_url, requests = gateway
    first_prompt = "帮我整理新用户需要完成的入门步骤和常见问题"
    followup_prompt = "继续核对验证说明"
    requests.title_replies[first_prompt] = {"title": "「新用户入门指南」"}
    session_id = str(uuid4())
    fields = {"session_id": session_id, "content": first_prompt}
    if project_id:
        fields.update(project_id=project_id, agent_id="architect")
    database = tmp_path / "title.sqlite3"
    with open_demo(base_url, database) as client:
        opened = client.post("/api/sessions/first-message", data=fields)
        assert opened.status_code == 201, opened.text
        reply = send(client, session_id, followup_prompt)
        assert reply.status_code == 200, reply.text
        assert reply.json()["session"]["title"] == "新用户入门指南"
        assert [
            (message["role"], message["content"]) for message in reply.json()["messages"]
        ] == [
            ("user", first_prompt),
            ("assistant", "收到，继续讨论项目。"),
            ("user", followup_prompt),
            ("assistant", "验证说明已继续核对。"),
        ]
    with open_demo(base_url, database) as client:
        assert client.get(f"/api/sessions/{session_id}/messages").json()["session"]["title"] == "新用户入门指南"

    title_call, = requests.title_requests
    assert [message["role"] for message in title_call["messages"]] == ["system", "user"]
    assert json.loads(title_call["messages"][-1]["content"]) == {"source": first_prompt}
    assert not title_call.get("tools")
    assert all(
        "新用户入门指南" not in message["content"] and "生成会话标题" not in message["content"]
        for message in requests[-1][2]["messages"]
        if isinstance(message["content"], str)
    )


def test_manual_rename_wins_while_first_message_title_is_being_generated(gateway, tmp_path):
    base_url, requests = gateway
    prompt = "梳理后台接口的访问限制"
    release_title = Event()
    requests.title_releases[prompt] = release_title
    requests.title_replies[prompt] = {"title": "接口权限边界"}
    session_id = str(uuid4())
    with open_demo(base_url, tmp_path / "rename.sqlite3") as client:
        opened = client.post("/api/sessions/first-message", data={
            "session_id": session_id, "project_id": "nexora", "agent_id": "architect", "content": prompt,
        })
        assert opened.status_code == 201, opened.text
        try:
            assert opened.json()["session"]["last_message_at"] is None
            state = wait_workspace(client, "nexora", lambda _: bool(requests.title_requests))
            assert state["sessions"][0]["title"] == prompt
            assert not requests
            # Saving the same provisional title still counts as an explicit manual choice.
            rename = client.patch(f"/api/sessions/{session_id}", json={"title": prompt})
            assert rename.status_code == 200, rename.text
            assert rename.json()["last_message_at"] is None
        finally:
            release_title.set()
        state = wait_workspace(client, "nexora", lambda state: not state["sessions"][0]["running"])
        assert state["sessions"][0]["title"] == prompt
    assert len(requests.title_requests) == 1


@pytest.mark.parametrize("unusable_title", [
    None,
    "1) 执行状态：当前环境无法访问终端，因此无法完成初始化提交。",
    {"title": "这一段话同时描述执行结果、失败原因和后续交付要求，超过了标题长度。"},
], ids=["gateway-error", "task-reply", "overlong-title"])
def test_unusable_title_keeps_the_first_message_title_and_continues_chat(gateway, tmp_path, unusable_title):
    base_url, requests = gateway
    prompt = "梳理接口降级策略"
    requests.title_replies[prompt] = unusable_title
    with open_demo(base_url, tmp_path / "title-failure.sqlite3") as client:
        session_id = start_session(client, "architect")
        first = send(client, session_id, prompt)
        assert first.status_code == 200, first.text
        assert first.json()["session"]["title"] == prompt
        followup = send(client, session_id, "继续核对验证说明")
        assert followup.status_code == 200, followup.text
        assert followup.json()["session"]["title"] == prompt
    title_call, = requests.title_requests
    assert json.loads(title_call["messages"][-1]["content"]) == {"source": prompt}


def test_gateway_reply_is_persisted_and_separate_sessions_stay_isolated(gateway, tmp_path):
    base_url, requests = gateway
    database = tmp_path / "nexora.sqlite3"

    with open_demo(base_url, database) as client:
        created = client.post("/api/sessions", json={"agent_id": "architect"})
        assert created.status_code == 201, created.text
        assert created.json()["last_message_at"] is None
        first = created.json()["id"]
        reply = send(client, first, "项目代号是雪松。")
        assert reply.status_code == 200, reply.text
        assert reply.json()["messages"][-1]["content"] == "收到，继续讨论项目。"
        first_message_at = reply.json()["messages"][-1]["created_at"]
        assert reply.json()["session"]["last_message_at"] == first_message_at

    with open_demo(base_url, database) as client:
        history = client.get(f"/api/sessions/{first}/messages").json()
        transcript = history["messages"]
        assert [message["role"] for message in transcript] == ["user", "assistant"]
        assert transcript[0]["content"] == "项目代号是雪松。"
        assert history["session"]["last_message_at"] == first_message_at
        follow_up = send(client, first, "上次的项目代号是什么？")
        assert follow_up.status_code == 200, follow_up.text
        assert follow_up.json()["messages"][-1]["content"] == "雪松"
        first_latest_at = follow_up.json()["messages"][-1]["created_at"]
        assert first_latest_at > first_message_at
        assert follow_up.json()["session"]["last_message_at"] == first_latest_at

        second = start_session(client, "reviewer")
        empty = start_session(client, "architect")
        isolated = send(client, second, "上次的项目代号是什么？")
        assert isolated.status_code == 200, isolated.text
        assert isolated.json()["messages"][-1]["content"] == "这里没有项目代号。"
        second_latest_at = isolated.json()["messages"][-1]["created_at"]
        assert second_latest_at > first_latest_at
        assert isolated.json()["session"]["last_message_at"] == second_latest_at
        empty_history = client.get(f"/api/sessions/{empty}/messages").json()
        assert empty_history["session"]["last_message_at"] is None
        workspace = client.get("/api/workspace").json()
        assert {session["id"]: session["last_message_at"] for session in workspace["sessions"]} == {
            first: first_latest_at, second: second_latest_at, empty: None,
        }

    assert len(requests) == 3
    assert all(path == "/v1/chat/completions" for path, _, _ in requests)
    assert all(auth == "Bearer test-credential" and body["model"] == "trae-cn/test-model" for _, auth, body in requests)


def test_daily_chat_commits_library_drafts_and_applies_review_edits(gateway, tmp_path):
    base_url, _ = gateway
    database = tmp_path / "daily.sqlite3"
    with open_demo(base_url, database, "trae-cn/deepseek-v4.1-flash") as client:
        session = client.post("/api/daily/sessions").json()
        assert session["project_id"] is None
        assert session["last_message_at"] is None
        assert session["folder_available"] is False
        before = next(agent for agent in client.get("/api/library").json()["agents"] if agent["id"] == "reviewer")
        response = send(client, session["id"], "给 Reviewer 模板起草验收要求")
        assert response.status_code == 200, response.text
        draft, = response.json()["messages"][-1]["library_drafts"]
        assert draft["status"] == "pending"
        assert draft["before"]["instruction"] == before["instruction"]
        assert draft["payload"] == {"instruction": "只报告能复现的问题并附验收条件。"}
        assert before in client.get("/api/library").json()["agents"]
        assert not (database.parent / "daily-chats" / session["id"]).exists()

        edited = {"instruction": "报告可复现的问题，附上验证步骤。"}
        decision = {"action": "save", "payload": edited}
        url = f"/api/daily/sessions/{session['id']}/library-drafts/{draft['id']}"
        saved = client.patch(url, json=decision)
        assert saved.status_code == 200, saved.text
        assert client.patch(url, json=decision).json() == saved.json()
        assert saved.json()["status"] == "applied"
        assert saved.json()["payload"] == edited
        after = next(agent for agent in client.get("/api/library").json()["agents"] if agent["id"] == "reviewer")
        assert after["instruction"] == edited["instruction"]
        project = next(agent for agent in client.get("/api/workspace").json()["agents"] if agent["id"] == "reviewer")
        assert project["instruction"] == before["instruction"]

        generated = send(client, session["id"], "生成会话笔记")
        assert generated.status_code == 200, generated.text
        assert generated.json()["session"]["folder_available"] is True
        assert (database.parent / "daily-chats" / session["id"] / "notes.txt").read_text() == "日常会话笔记"

    with open_demo(base_url, database) as client:
        history = client.get(f"/api/sessions/{session['id']}/messages").json()
        assert history["messages"][1]["library_drafts"] == [saved.json()]
        assert history["session"]["folder_available"] is True
        last_message_at = history["messages"][-1]["created_at"]
        assert history["session"]["last_message_at"] == last_message_at
        daily_session, = client.get("/api/workspace").json()["daily"]["sessions"]
        assert daily_session["last_message_at"] == last_message_at


def test_daily_chat_creates_templates_and_combinations_only_after_save(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "daily-library-create.sqlite3") as client:
        session = client.post("/api/daily/sessions").json()
        for prompt, kind, collection, name in (
            ("起草核验助手模板", "create_agent", "agents", "核验助手"),
            ("起草核验组合", "create_combination", "combinations", "核验组合"),
        ):
            response = send(client, session["id"], prompt)
            assert response.status_code == 200, response.text
            draft, = response.json()["messages"][-1]["library_drafts"]
            assert draft["status"] == "pending" and draft["kind"] == kind
            assert all(item["name"] != name for item in client.get("/api/library").json()[collection])
            url = f"/api/daily/sessions/{session['id']}/library-drafts/{draft['id']}"
            saved = client.patch(url, json={"action": "save"})
            assert saved.status_code == 200, saved.text
            assert saved.json()["status"] == "applied"
            assert any(item["name"] == name for item in client.get("/api/library").json()[collection])


def test_chat_images_use_session_scope_and_remain_visible_after_restart(gateway, tmp_path):
    from PIL import Image

    buffer = BytesIO()
    Image.new("RGB", (24, 16), "blue").save(buffer, "PNG")
    image = buffer.getvalue()
    base_url, requests = gateway
    database = tmp_path / "image-chat.sqlite3"
    model = "trae-cn/deepseek-v4.1-flash"
    with open_demo(base_url, database, model) as client:
        daily = client.post("/api/daily/sessions").json()["id"]
        project = start_session(client, "architect")
        oversized = client.post(
            f"/api/sessions/{daily}/attachments",
            content=bytes(6 * 1024 * 1024),
            headers={"Content-Type": "multipart/form-data; boundary=oversized-test"},
        )
        assert oversized.status_code == 413

        for session, other, content in ((daily, project, ""), (project, daily, "核对测试图片")):
            url = f"/api/sessions/{session}/attachments"
            upload = client.post(url, files={"file": ("test.png", image, "application/octet-stream")})
            assert upload.status_code == 201, upload.text
            attachment = upload.json()
            assert attachment["mime_type"] == "image/png"
            assert (attachment["width"], attachment["height"]) == (24, 16)

            wrong_session = client.post(f"/api/sessions/{other}/messages", json={
                "content": "跨会话引用", "attachment_ids": [attachment["id"]],
            })
            assert wrong_session.status_code == 404

            sent = client.post(f"/api/sessions/{session}/messages", json={
                "content": content, "attachment_ids": [attachment["id"]],
            })
            assert sent.status_code == 200, sent.text
            assert sent.json()["messages"][0]["attachments"][0]["id"] == attachment["id"]
            assert sent.json()["messages"][-1]["content"] == "已收到图片内容。"
            saved = client.get(f"{url}/{attachment['id']}")
            assert saved.content == image
            assert saved.headers["content-type"] == "image/png"
            assert client.get(f"/api/sessions/{other}/attachments/{attachment['id']}").status_code == 404

    with open_demo(base_url, database, model) as client:
        response = send(client, daily, "继续核对原图")
        assert response.status_code == 200, response.text
        assert response.json()["messages"][-1]["content"] == "已收到图片内容。"
        assert response.json()["messages"][0]["attachments"][0]["filename"] == "test.png"
        user_content = [message["content"] for message in requests[-1][2]["messages"] if message["role"] == "user"]
        assert any(block["type"] == "image_url" for block in user_content[0])


def test_failed_request_keeps_the_last_successful_conversation(gateway, tmp_path):
    base_url, requests = gateway
    with open_demo(base_url, tmp_path / "nexora.sqlite3") as client:
        session = start_session(client, "architect")
        assert send(client, session, "项目代号是雪松。").status_code == 200
        failed = send(client, session, "模拟一次网关故障")
        assert failed.status_code == 502, failed.text
        assert "test-credential" not in failed.text

        history = client.get(f"/api/sessions/{session}/messages").json()["messages"]
        assert len(history) == 2
        assert history[0]["content"] == "项目代号是雪松。"

        retried = send(client, session, "上次的项目代号是什么？")
        assert retried.status_code == 200, retried.text
        assert retried.json()["messages"][-1]["content"] == "雪松"
        final_prompt = requests[-1][2]["messages"]
        assert not any(message["content"] == "模拟一次网关故障" for message in final_prompt)


def wait_workspace(client, project_id, predicate):
    deadline = monotonic() + 6
    while monotonic() < deadline:
        data = client.get("/api/workspace", params={"project_id": project_id}).json()
        if predicate(data):
            return data
        sleep(0.035)
    pytest.fail(f"collaboration did not reach the expected state: {data.get('collaborations')}")


def seed_legacy_preset(client, session, content, stage, status="running"):
    from nexora_demo.store import timestamp

    async def seed():
        store = client.app.state.store
        collaboration_id = str(uuid4())
        coordinator = session["id"] if session["agent_id"] == "orchestrator" else None
        async with store.transaction():
            await store.execute(
                """INSERT INTO collaborations
                   (id, project_id, starter_session_id, orchestrator_session_id, title, request, status, stage, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (collaboration_id, session["project_id"], session["id"], coordinator, content, content, status, stage, timestamp()),
            )
            await store.execute("INSERT INTO bindings VALUES (?, ?, ?)", (collaboration_id, session["agent_id"], session["id"]))
            await store.enqueue(session["id"], content, stage=stage, collaboration_id=collaboration_id)
        client.app.state.scheduler.wake()
        return collaboration_id

    return client.portal.call(seed)


@pytest.mark.parametrize("isolated", [False, True])
def test_new_member_session_gets_a_title_from_its_assignment(gateway, tmp_path, isolated):
    base_url, requests = gateway
    request = "做一个可打开的博客"
    if isolated:
        request += '\n文件交接 {"new_session": true}'
    requests.title_replies[request] = {"title": "博客页面规划"}
    requests.title_replies["交付一份博客初稿"] = {"title": "实现博客初稿"}
    origin = str(uuid4())
    with open_demo(base_url, tmp_path / "member-title.sqlite3") as client:
        started = client.post("/api/sessions/first-message", data={
            "session_id": origin, "project_id": "nexora", "agent_id": "orchestrator",
            "mode": "collaboration", "content": request,
        })
        assert started.status_code == 201, started.text
        state = wait_workspace(client, "nexora", lambda state: any(
            item["status"] == "completed" for item in state["collaborations"]
        ))
        handoff, = state["handoffs"]
        worker = handoff["target_session_id"]
        assert {session["id"]: session["title"] for session in state["sessions"]} == {
            origin: "博客页面规划", worker: "实现博客初稿",
        }
        messages = client.get(f"/api/sessions/{worker}/messages").json()["messages"]
        assignment, reply = messages
        assert assignment["content"] == "交付一份博客初稿"
        assert reply["content"].startswith("博客报告")

        continued = send(client, origin, "继续完善博客")
        assert continued.status_code == 200, continued.text
        state = wait_workspace(client, "nexora", lambda state: len(state["handoffs"]) == 2 and all(
            item["status"] == "completed" for item in state["collaborations"]
        ))
        assert {item["target_session_id"] for item in state["handoffs"]} == {worker}
        assert next(session for session in state["sessions"] if session["id"] == worker)["title"] == "实现博客初稿"

    assert [json.loads(call["messages"][-1]["content"]) for call in requests.title_requests] == [
        {"source": request}, {"source": "交付一份博客初稿"},
    ]


def test_collaboration_entry_dispatches_visible_tasks_and_returns_reports_to_the_same_coordinator(gateway, tmp_path):
    from nexora_demo.local_shell import workspace_directory

    base_url, requests = gateway
    database = tmp_path / "coordinated.sqlite3"
    with open_demo(base_url, database) as client:
        origin = start_session(client, "orchestrator")
        path = f"/api/sessions/{origin}/collaborations"
        start = client.post(path, json={"content": "做一个可打开的博客"})
        assert start.status_code == 202
        assert start.json()["mode"] == "delegated"
        first = wait_workspace(client, "nexora", lambda state: any(c["status"] == "completed" for c in state["collaborations"]))
        (receipt,) = first["handoffs"]
        worker = receipt["target_session_id"]
        assert receipt["target_agent_id"] == "developer"
        assert {session["id"] for session in first["sessions"]} == {origin, worker}
        page = workspace_directory(database, "nexora") / "index.html"
        assert page.read_text(encoding="utf-8") == "<!doctype html><main>博客</main>"

        target_messages = client.get(f"/api/sessions/{worker}/messages").json()["messages"]
        task, result = target_messages
        assert task["content"] == "交付一份博客初稿"
        assert task["coordination"] == {
            "kind": "assignment", "handoff_id": receipt["id"], "agent_id": "orchestrator", "session_id": origin,
        }
        assert result["content"].startswith("博客报告")
        source_messages = client.get(f"/api/sessions/{origin}/messages").json()["messages"]
        outbound, report = [message for message in source_messages if "coordination" in message]
        assert outbound["coordination"]["kind"] == "dispatch"
        assert report["coordination"]["kind"] == "report"
        assert outbound["coordination"]["session_id"] == report["coordination"]["session_id"] == worker
        assert report["content"] == result["content"]
        assert report["artifact_id"] is None and result["artifact_id"] is None
        assert first["artifacts"] == []

        model_messages = [
            (handoff_record(prompt), prompt, call)
            for _, _, call in requests
            for prompt in [
                next(
                    message["content"]
                    for message in reversed(call["messages"])
                    if message["role"] == "user"
                )
            ]
            if handoff_record(prompt)
        ]
        assignment_record, assignment_prompt, _ = next(
            item for item in model_messages if item[0]["message_type"] == "handoff_assignment"
        )
        report_record, report_prompt, report_call = next(
            item for item in model_messages if item[0]["message_type"] == "handoff_report"
        )
        assert assignment_prompt.startswith("来自调度 Agent 的 Handoff 任务")
        assert assignment_record == {
            **assignment_record,
            "handoff_id": receipt["id"],
            "project_id": "nexora",
            "collaboration_id": receipt["collaboration_id"],
            "from_agent_id": "orchestrator",
            "from_session_id": origin,
            "to_agent_id": "developer",
            "to_session_id": worker,
        }
        assert "task" not in assignment_record
        assert not {"source_job_id", "requested_session_id", "target_job_status"} & set(assignment_record)
        assert handoff_task_text(assignment_prompt) == "交付一份博客初稿"
        assert assignment_prompt.count("交付一份博客初稿") == 1
        assert assignment_prompt.count(receipt["id"]) == 1
        assert assignment_prompt.count(origin) == 1
        assert assignment_prompt.count(worker) == 1
        assert report_prompt.startswith("来自项目成员的 Handoff 回执")
        assert report_record == {
            **report_record,
            "handoff_id": receipt["id"],
            "project_id": "nexora",
            "collaboration_id": receipt["collaboration_id"],
            "from_agent_id": "developer",
            "from_session_id": worker,
            "to_agent_id": "orchestrator",
            "to_session_id": origin,
            "execution_status": "completed",
        }
        assert "result_artifact_id" not in report_record
        assert "task" not in report_record
        assert not {"source_job_id", "requested_session_id", "target_job_status"} & set(report_record)
        assert handoff_task_text(report_prompt) == "交付一份博客初稿"
        assert report_prompt.count("交付一份博客初稿") == 1
        assert report_prompt.count(receipt["id"]) == 1
        assert report_prompt.count(origin) == 1
        assert report_prompt.count(worker) == 1
        assert report_prompt.endswith(f"成员最终回复\n{report['content']}")
        assert not report_prompt.startswith("汇总本轮委派结果")
        assert "已记录的委派结果" not in report_prompt
        assert "当前调度待办\n" not in report_prompt
        assert {
            "delegate_project_agent", "get_project_handoff", "read_project_plan", "update_project_plan",
        } <= {tool["function"]["name"] for tool in report_call["tools"]}

        follow_up = client.post(path, json={"content": "继续完善博客"})
        assert follow_up.status_code == 202
        next_id = follow_up.json()["id"]
        final = wait_workspace(client, "nexora", lambda state: any(
            c["id"] == next_id and c["status"] == "completed" for c in state["collaborations"]
        ))
        assert len(final["handoffs"]) == 2
        assert {handoff["target_session_id"] for handoff in final["handoffs"]} == {worker}
        assert {session["id"] for session in final["sessions"]} == {origin, worker}
        assert page.read_text(encoding="utf-8") == "<!doctype html><main>博客与介绍</main>"


def test_architect_can_deliver_after_more_than_thirty_execution_steps(gateway, tmp_path):
    base_url, _ = gateway
    workspace = tmp_path.resolve() / "project"
    workspace.mkdir()
    references = [workspace / f"reference-{index}.md" for index in range(16)]
    for reference in references:
        reference.write_text("仅通过读取工具获取的设计正文", encoding="utf-8")
    report = workspace / "docs" / "report.md"
    handoff_options = {
        "agent_id": "architect",
        "task": f"交付一份博客初稿\n保存路径 {report}",
        "input_file_paths": [str(reference) for reference in references],
    }

    with open_demo(base_url, tmp_path / "long-handoff.sqlite3") as client:
        assert client.patch("/api/projects/nexora", json={"workspace_path": str(workspace)}).status_code == 200
        project = client.get("/api/workspace", params={"project_id": "nexora"}).json()
        architect = next(agent for agent in project["agents"] if agent["id"] == "architect")
        configured = client.patch("/api/projects/nexora/agents/architect", json={
            "tool_ids": [*architect["tool_ids"], "write_project_file"],
        })
        assert configured.status_code == 200, configured.text
        coordinator = start_session(client, "orchestrator")
        started = client.post(f"/api/sessions/{coordinator}/collaborations", json={
            "content": "做一个可打开的博客\n文件交接 " + json.dumps(handoff_options, ensure_ascii=False),
        })
        assert started.status_code == 202, started.text
        collaboration_id = started.json()["id"]
        state = wait_workspace(client, "nexora", lambda current: any(
            run["id"] == collaboration_id and run["status"] == "completed" for run in current["collaborations"]
        ))
        (handoff,) = state["handoffs"]
        assert handoff["target_agent_id"] == "architect"
        assert handoff["status"] == "completed", handoff.get("error")
        assert report.read_text(encoding="utf-8") == "# 验证说明"
        messages = client.get(f"/api/sessions/{coordinator}/messages").json()["messages"]
        (receipt,) = [message for message in messages if message.get("coordination", {}).get("kind") == "report"]
        assert receipt["coordination"]["status"] == "completed"
        assert receipt["content"] == f"博客报告：首页内容已整理。\n已写入 {report}"


def test_read_only_member_returns_its_full_final_reply(gateway, tmp_path):
    base_url, requests = gateway
    workspace = tmp_path.resolve() / "project"
    workspace.mkdir()
    review_path = workspace / "reviews" / "continuity.md"
    options = {
        "agent_id": "reviewer",
        "task": f"{REVIEW_TASK}\n保存路径 {review_path}",
    }

    with open_demo(base_url, tmp_path / "text-report.sqlite3") as client:
        assert client.patch("/api/projects/nexora", json={"workspace_path": str(workspace)}).status_code == 200
        origin = start_session(client, "orchestrator")
        started = client.post(f"/api/sessions/{origin}/collaborations", json={
            "content": "做一个可打开的博客\n文件交接 " + json.dumps(options, ensure_ascii=False),
        })
        assert started.status_code == 202, started.text
        state = wait_workspace(client, "nexora", lambda current: any(
            run["status"] == "completed" for run in current["collaborations"]
        ))
        (handoff,) = state["handoffs"]
        assert handoff["status"] == "completed", handoff.get("error")
        assert not review_path.exists()

        report_prompt = next(
            prompt for _, _, request in requests
            if isinstance(prompt := request["messages"][-1]["content"], str)
            and (record := handoff_record(prompt)) and record["message_type"] == "handoff_report"
        )
        assert report_prompt.endswith(f"成员最终回复\n{REVIEW_REPORT}")
        messages = client.get(f"/api/sessions/{origin}/messages").json()["messages"]
        (receipt,) = [message for message in messages if message.get("coordination", {}).get("kind") == "report"]
        assert receipt["coordination"]["status"] == "completed"
        assert receipt["content"] == REVIEW_REPORT
        dispatch_schema = next(
            tool["function"]["parameters"]
            for _, _, request in requests for tool in request.get("tools", [])
            if tool["function"]["name"] == "delegate_project_agent"
        )
        assert "output_file_paths" not in dispatch_schema["properties"]


@pytest.mark.parametrize("legacy_paths", [False, True])
def test_coordinator_reads_file_from_final_reply(gateway, tmp_path, legacy_paths):
    base_url, requests = gateway
    workspace = tmp_path.resolve() / "project"
    workspace.mkdir()
    reference = workspace / "design.md"
    reference.write_text("仅通过读取工具获取的设计正文", encoding="utf-8")
    report = workspace / "docs" / "report.md"
    options = {
        "task": f"交付一份博客初稿\n保存路径 {report}",
        "input_file_paths": [str(reference)],
    }
    if legacy_paths:
        options["output_file_paths"] = [str(workspace / "docs" / "missing.md")]

    with open_demo(base_url, tmp_path / "files.sqlite3") as client:
        assert client.patch("/api/projects/nexora", json={"workspace_path": str(workspace)}).status_code == 200
        origin = start_session(client, "orchestrator")
        started = client.post(f"/api/sessions/{origin}/collaborations", json={
            "content": "做一个可打开的博客\n文件交接 " + json.dumps(options, ensure_ascii=False),
        })
        assert started.status_code == 202
        state = wait_workspace(client, "nexora", lambda current: any(
            run["status"] == "completed" for run in current["collaborations"]
        ))
        (handoff,) = state["handoffs"]
        assert handoff["status"] == "completed", handoff.get("error")
        assert handoff["input_file_paths"] == [str(reference)]
        assert report.read_text(encoding="utf-8") == "# 验证说明"

        messages = client.get(f"/api/sessions/{origin}/messages").json()["messages"]
        (receipt,) = [message for message in messages if message.get("coordination", {}).get("kind") == "report"]
        assert receipt["content"] == f"博客报告：首页内容已整理。\n已写入 {report}"
        assert messages[-1]["content"] == "已核对当前派发的博客交付。"

        report_calls = [
            request for _, _, request in requests
            if any(
                message["role"] == "user" and isinstance(message["content"], str)
                and message["content"].startswith("来自项目成员的 Handoff 回执")
                for message in request["messages"]
            )
        ]
        report_prompt = report_calls[0]["messages"][-1]["content"]
        assert report_prompt.endswith(f"成员最终回复\n{receipt['content']}")
        assert "output_file_paths" not in handoff_record(report_prompt)
        read_result = json.loads(report_calls[1]["messages"][-1]["content"])
        assert read_result["path"] == str(report)
        assert read_result["content"] == "# 验证说明"

        (write_reflection,) = requests.reflections
        assert "写入路径：docs/report.md" in write_reflection["messages"][-1]["content"]


def test_collaboration_approval_reuses_developers_session_and_releases_orchestrator(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "nexora.sqlite3") as client:
        project = client.post("/api/projects", json={
            "name": "登录工作",
            "agent_ids": ["architect", "developer"],
        })
        assert project.status_code == 201
        project = project.json()
        source = client.post("/api/sessions", json={"project_id": project["id"], "agent_id": "orchestrator"}).json()
        run_id = seed_legacy_preset(client, source, "设计登录功能", "kickoff")

        waiting = wait_workspace(client, project["id"], lambda snapshot: any(
            handoff["status"] == "needs_confirmation" for handoff in snapshot["handoffs"]
        ))
        handoff = next(item for item in waiting["handoffs"] if item["status"] == "needs_confirmation")
        assert handoff["target_agent_id"] == "reviewer"
        assert waiting["active_orchestrator_session_id"] == source["id"]
        assert client.post("/api/sessions", json={"project_id": project["id"], "agent_id": "orchestrator"}).status_code == 409

        assert client.post(f"/api/handoffs/{handoff['id']}/decision", json={"approve": True}).status_code == 200
        completed = wait_workspace(client, project["id"], lambda snapshot: any(
            item["id"] == run_id and item["status"] == "completed" for item in snapshot["collaborations"]
        ))
        developer_handoffs = [item for item in completed["handoffs"] if item["target_agent_id"] == "developer"]
        assert len(developer_handoffs) == 2
        assert len({item["target_session_id"] for item in developer_handoffs}) == 1
        assert completed["active_orchestrator_session_id"] is None
        assert len([agent for agent in completed["agents"] if agent["id"] == "reviewer"]) == 1
        assert client.get(f"/api/artifacts/{completed['artifacts'][0]['id']}").json()["content"]
        assert client.post("/api/sessions", json={"project_id": project["id"], "agent_id": "orchestrator"}).status_code == 201

        developer_session = developer_handoffs[0]["target_session_id"]
        history = client.get(f"/api/sessions/{developer_session}/messages").json()["messages"]
        assert [message["role"] for message in history] == ["assistant", "assistant"]


def test_new_collaboration_in_a_paused_legacy_session_uses_the_new_route(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "transition.sqlite3") as client:
        coordinator = client.post("/api/sessions", json={"agent_id": "orchestrator"}).json()
        old_id = seed_legacy_preset(client, coordinator, "旧流程", "kickoff", status="paused")
        path = f"/api/sessions/{coordinator['id']}/collaborations"
        result = client.post(path, json={"content": "说明后续有哪些选项"})
        assert result.status_code == 202
        new_id = result.json()["id"]
        finished = wait_workspace(client, "nexora", lambda data: any(
            c["id"] == new_id and c["status"] == "completed" for c in data["collaborations"]
        ))
        entries = {c["id"]: c for c in finished["collaborations"]}
        assert entries[old_id]["status"] == "stopped"
        assert entries[new_id]["orchestrator_session_id"] == coordinator["id"]
        assert not finished["handoffs"]
        assert [session["id"] for session in finished["sessions"]] == [coordinator["id"]]


def test_auto_add_applies_to_the_project_and_instance_edits_leave_the_library_intact(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "nexora.sqlite3") as client:
        project = client.post("/api/projects", json={"name": "自动补人", "agent_ids": ["developer"]}).json()
        assert client.patch(f"/api/projects/{project['id']}", json={"auto_add": True}).json()["auto_add"] is True
        session = client.post("/api/sessions", json={"project_id": project["id"], "agent_id": "developer"}).json()
        assert client.post(f"/api/sessions/{session['id']}/collaborations", json={"content": "叫 Reviewer 检查接口"}).status_code == 202
        completed = wait_workspace(client, project["id"], lambda snapshot: any(
            item["status"] == "completed" for item in snapshot["collaborations"]
        ))
        (run,) = completed["collaborations"]
        coordinator_id = run["orchestrator_session_id"]
        assert run["starter_session_id"] == session["id"] and coordinator_id != session["id"]
        messages = client.get(f"/api/sessions/{coordinator_id}/messages").json()["messages"]
        assert any(message.get("coordination", {}).get("kind") == "report" for message in messages)
        reviewer = next(agent for agent in completed["agents"] if agent["id"] == "reviewer")
        library = client.get("/api/library").json()
        template = next(agent for agent in library["agents"] if agent["id"] == "reviewer")
        assert reviewer["mcp_ids"] == template["mcp_ids"] and reviewer["mcp_ids"]
        patched = client.patch(f"/api/projects/{project['id']}/agents/reviewer", json={"mcp_ids": []}).json()
        assert patched["mcp_ids"] == []
        other_project = client.get("/api/workspace").json()
        assert not other_project["project"]["auto_add"]
        assert next(agent for agent in other_project["agents"] if agent["id"] == "reviewer")["mcp_ids"] == template["mcp_ids"]


def test_async_messages_keep_fifo_and_report_failed_jobs(gateway, tmp_path):
    base_url, requests = gateway
    with open_demo(base_url, tmp_path / "nexora.sqlite3") as client:
        session = start_session(client, "architect")
        uri = f"/api/sessions/{session}/messages"
        for text in ("耗时请求", "模拟一次网关故障", "排队的最后一条"):
            assert client.post(uri, json={"content": text, "wait": False}).status_code == 202

        deadline = monotonic() + 5
        while monotonic() < deadline:
            messages = client.get(uri).json()["messages"]
            if len(messages) == 5 and messages[-1]["role"] == "assistant":
                break
            sleep(0.025)
        else:
            pytest.fail(f"queue did not finish: {messages}")
        assert [message["content"] for message in messages if message["role"] == "user"] == [
            "耗时请求", "模拟一次网关故障", "排队的最后一条",
        ]
        assert next(message for message in messages if message.get("status") == "failed")["content"] == "模拟一次网关故障"

    assert [
        [message["content"] for message in body["messages"] if message["role"] == "user"][-1]
        for _, _, body in requests
    ] == ["耗时请求", "模拟一次网关故障", "排队的最后一条"]


@pytest.mark.parametrize("daily", [False, True])
def test_interrupt_message_cancels_the_running_turn_and_runs_before_queued_messages(
    gateway, tmp_path, monkeypatch, daily,
):
    from nexora_demo.process import AgentProcess
    from nexora_demo.runtime import AgentRuntime

    started, cancelled = Event(), Event()
    inputs = []

    async def generate(self, session_id, agent, prompt, *, context, on_update, request):
        if prompt == "需要调整的请求":
            on_update("已经生成的内容", AgentProcess(phase="writing"))
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                raise
        inputs.append((prompt, [message.content for message in context.prior_user_messages]))
        return "已处理", str(context.job_id), AgentProcess(phase="completed")

    monkeypatch.setattr(AgentRuntime, "generate", generate)
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "insert.sqlite3") as client:
        session = client.post("/api/daily/sessions").json()["id"] if daily else start_session(client, "developer")
        uri = f"/api/sessions/{session}/messages"
        assert client.post(uri, json={"content": "需要调整的请求", "wait": False}).status_code == 202
        assert started.wait(3)
        for prompt in ("原先排队一", "原先排队二"):
            assert client.post(uri, json={"content": prompt, "wait": False}).status_code == 202

        rejected = client.post(uri, json={
            "content": "附件无效的消息", "delivery": "interrupt", "wait": False, "attachment_ids": [str(uuid4())],
        })
        assert rejected.status_code == 404
        assert client.get(uri).json()["session"]["running"]

        assert client.post(uri, json={"content": "调整工作方向", "delivery": "interrupt", "wait": False}).status_code == 202
        assert cancelled.wait(2), "插队消息没有取消当前执行"
        deadline = monotonic() + 4
        while monotonic() < deadline:
            transcript = client.get(uri).json()
            if not transcript["session"]["running"] and not transcript["session"]["queued"]:
                break
            sleep(0.02)
        else:
            pytest.fail(f"插队后的队列没有执行完：{transcript}")

        messages = transcript["messages"]
        assert [message["content"] for message in messages if message["role"] == "user"] == [
            "需要调整的请求", "调整工作方向", "原先排队一", "原先排队二",
        ]
        assert messages[0]["status"] == "cancelled"
        assert messages[1]["content"] == "已经生成的内容"
        assert messages[1]["process"]["phase"] == "interrupted"
        assert inputs == [("调整工作方向", ["需要调整的请求"]), ("原先排队一", []), ("原先排队二", [])]


def test_dispatch_to_busy_member_interrupts_and_reports_the_previous_handoff(gateway, tmp_path, monkeypatch):
    from nexora_demo.process import AgentProcess
    from nexora_demo.runtime import AgentRuntime

    dispatch_replacement = asyncio.Event()
    started, cancelled = Event(), Event()
    target = None

    async def generate(self, session_id, agent, prompt, *, context, on_update, request):
        if prompt.startswith("派发并替换工作"):
            await context.delegate(context.job_id, "developer", "最初的委派", None, target_session_id=target)
            await dispatch_replacement.wait()
            await context.delegate(context.job_id, "developer", "新的委派", None, target_session_id=target)
        elif session_id == target and prompt.startswith("来自调度 Agent 的 Handoff 任务"):
            if handoff_task_text(prompt) == "最初的委派":
                started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cancelled.set()
                    raise
        return "已处理", str(context.job_id), AgentProcess(phase="completed")

    monkeypatch.setattr(AgentRuntime, "generate", generate)
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "dispatch-interrupt.sqlite3") as client:
        origin = start_session(client, "orchestrator")
        target = start_session(client, "developer")
        uri = f"/api/sessions/{target}/messages"
        assert client.post(f"/api/sessions/{origin}/collaborations", json={"content": "派发并替换工作"}).status_code == 202
        assert started.wait(3)
        assert client.post(uri, json={"content": "成员会话里的排队消息", "wait": False}).status_code == 202
        client.portal.call(dispatch_replacement.set)
        assert cancelled.wait(2), "新的委派没有取消正在运行的旧委派"

        workspace = wait_workspace(client, "nexora", lambda state: (
            len(state["handoffs"]) == 2 and not any(
                session["running"] or session["queued"] for session in state["sessions"]
            )
        ))
        first, second = sorted(workspace["handoffs"], key=lambda handoff: handoff["created_at"])
        assert (first["status"], second["status"]) == ("cancelled", "completed")
        messages = client.get(uri).json()["messages"]
        assert [message["content"] for message in messages if message["role"] == "user"] == [
            "最初的委派", "新的委派", "成员会话里的排队消息",
        ]
        reports = [
            message["coordination"] for message in client.get(f"/api/sessions/{origin}/messages").json()["messages"]
            if message.get("coordination", {}).get("kind") == "report"
        ]
        assert {report["handoff_id"]: report["status"] for report in reports} == {
            first["id"]: "cancelled", second["id"]: "completed",
        }


def test_failed_hidden_room_followup_stays_visible_without_leaking_its_prompt(
    gateway, tmp_path,
):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "room-followup.sqlite3") as client:
        session = start_session(client, "orchestrator")

        async def fail_followup():
            store = client.app.state.store
            job_id = await store.enqueue(
                session,
                "推演室回执\n测试房间\n\n讨论结论\n内部报告正文",
                visible=False,
                report_failure=True,
            )
            await store.execute(
                "UPDATE jobs SET status = 'failed', error = ? WHERE id = ?",
                ("本轮达到执行步数上限。", job_id),
            )
            return job_id

        job_id = client.portal.call(fail_followup)
        messages = client.get(f"/api/sessions/{session}/messages").json()["messages"]
        failed = next(message for message in messages if message.get("status") == "failed")
        assert failed["id"] == f"job-{job_id}-assistant"
        assert failed["role"] == "assistant"
        assert failed["content"] == ""
        assert failed["error"] == "本轮达到执行步数上限。"
        assert all("内部报告正文" not in message["content"] for message in messages)


def test_running_job_keeps_claim_time_config_while_other_jobs_use_latest(gateway, tmp_path, monkeypatch):
    import asyncio

    from nexora_demo.scheduler import Scheduler

    first_claimed = Event()
    release_first = Event()
    original_run_job = Scheduler.run_job

    async def gate_first_run(self, job, *args, **kwargs):
        if job["prompt"] == "配置快照前":
            first_claimed.set()
            while not release_first.is_set():
                await asyncio.sleep(0.01)
        return await original_run_job(self, job, *args, **kwargs)

    monkeypatch.setattr(Scheduler, "run_job", gate_first_run)
    base_url, requests = gateway
    with open_demo(base_url, tmp_path / "claim-config.sqlite3") as client:
        try:
            session_a = start_session(client, "architect")
            session_b = start_session(client, "architect")
            config_url = "/api/projects/nexora/agents/architect"
            old_instruction = "旧实例配置：先核对输入边界。"
            old_model = "trae-cn/instance-old"
            old_config = client.patch(config_url, json={
                "instruction": old_instruction,
                "model": old_model,
                "subagents_enabled": True,
            })
            assert old_config.status_code == 200

            first_url = f"/api/sessions/{session_a}/messages"
            assert client.post(first_url, json={"content": "配置快照前", "wait": False}).status_code == 202
            assert first_claimed.wait(5), "the first job was not claimed"
            assert client.post(first_url, json={"content": "配置快照后的排队消息", "wait": False}).status_code == 202

            new_instruction = "新实例配置：直接给出验收结论。"
            new_model = "trae-cn/instance-new"
            new_config = client.patch(config_url, json={
                "instruction": new_instruction,
                "model": new_model,
                "subagents_enabled": False,
            })
            assert new_config.status_code == 200

            other = send(client, session_b, "其他会话使用新配置")
            assert other.status_code == 200, other.text
        finally:
            release_first.set()

        deadline = monotonic() + 5
        while monotonic() < deadline:
            messages = client.get(f"/api/sessions/{session_a}/messages").json()["messages"]
            if len([message for message in messages if message["role"] == "assistant"]) == 2:
                break
            sleep(0.025)
        else:
            pytest.fail(f"queued jobs did not finish: {messages}")

    def gateway_request(content):
        return next(
            body for _, _, body in requests
            if [message["content"] for message in body["messages"] if message["role"] == "user"][-1] == content
        )

    first = gateway_request("配置快照前")
    other = gateway_request("其他会话使用新配置")
    queued = gateway_request("配置快照后的排队消息")
    assert first["model"] == old_model
    assert old_instruction in next(message["content"] for message in first["messages"] if message["role"] == "system")
    assert "task" in {item["function"]["name"] for item in first["tools"]}
    for request in (other, queued):
        assert request["model"] == new_model
        assert new_instruction in next(message["content"] for message in request["messages"] if message["role"] == "system")
        assert "task" not in {item["function"]["name"] for item in request["tools"]}


def test_legacy_session_and_messages_are_preserved(gateway, tmp_path):
    import sqlite3

    base_url, _ = gateway
    database = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.executescript("""
            CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL);
            INSERT INTO projects VALUES ('nexora', '旧项目', '2026-11-22T00:00:00+00:00');
            CREATE TABLE sessions (id TEXT PRIMARY KEY, agent_id TEXT NOT NULL, created_at TEXT NOT NULL);
            CREATE TABLE turns (
                id INTEGER PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id),
                prompt TEXT NOT NULL, reply TEXT NOT NULL, checkpoint_id TEXT NOT NULL, created_at TEXT NOT NULL
            );
            INSERT INTO sessions VALUES ('old-session', 'developer', '2026-11-22T00:00:00+00:00');
            INSERT INTO turns VALUES (
                1, 'old-session', '已有项目记录', '已有回复', 'old-checkpoint', '2026-11-22T00:00:01+00:00'
            );
            INSERT INTO turns VALUES (
                2, 'old-session', '早先的项目记录', '早先的回复', 'earlier-checkpoint', '2026-11-22T00:00:00.123456+00:00'
            );
        """)
    with open_demo(base_url, database) as client:
        workspace = client.get("/api/workspace").json()
        assert workspace["project"]["auto_add"] is False
        assert any(agent["id"] == "developer" for agent in workspace["agents"])
        old_session = next(session for session in workspace["sessions"] if session["id"] == "old-session")
        assert old_session["project_id"] == "nexora"
        assert old_session["last_message_at"] == "2026-11-22T00:00:01+00:00"
        history = client.get("/api/sessions/old-session/messages").json()
        assert history["session"]["last_message_at"] == "2026-11-22T00:00:01+00:00"
        assert [message["content"] for message in history["messages"]] == [
            "已有项目记录", "已有回复", "早先的项目记录", "早先的回复",
        ]


def test_write_failure_releases_the_session(gateway, tmp_path, monkeypatch):
    import sqlite3
    from nexora_demo.store import ChatStore

    original = ChatStore.save_turn

    async def fail_one_turn(self, job, reply, checkpoint, artifact_id, process=None):
        if job["prompt"] == "模拟写入失败":
            raise sqlite3.OperationalError("test write error")
        return await original(self, job, reply, checkpoint, artifact_id, process)

    monkeypatch.setattr(ChatStore, "save_turn", fail_one_turn)
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "nexora.sqlite3") as client:
        session = start_session(client, "architect")
        uri = f"/api/sessions/{session}/messages"
        assert client.post(uri, json={"content": "模拟写入失败", "wait": False}).status_code == 202
        deadline = monotonic() + 2
        while monotonic() < deadline:
            if any(item.get("status") == "failed" for item in client.get(uri).json()["messages"]):
                break
            sleep(0.025)
        else:
            pytest.fail("failed persistence did not release the session")
        assert send(client, session, "新的请求").status_code == 200


def test_timed_out_wait_keeps_late_failure_visible(gateway, tmp_path, monkeypatch):
    import importlib

    app_module = importlib.import_module("nexora_demo.app")
    monkeypatch.setattr(app_module, "MESSAGE_WAIT_SECONDS", 0.05, raising=False)

    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "nexora.sqlite3") as client:
        session = start_session(client, "architect")
        uri = f"/api/sessions/{session}/messages"
        assert client.post(uri, json={"content": "等待后故障"}).status_code == 202
        deadline = monotonic() + 2
        while monotonic() < deadline:
            messages = client.get(uri).json()["messages"]
            if messages and messages[0].get("status") == "failed":
                break
            sleep(0.025)
        else:
            pytest.fail("asynchronous result was lost after first request timed out")
        assert messages[0]["content"] == "等待后故障"


def test_resuming_a_stopped_collaboration_waits_behind_queued_supplement(gateway, tmp_path, monkeypatch):
    import asyncio
    from threading import Event

    from nexora_demo.runtime import AgentRuntime
    from nexora_demo.scheduler import Scheduler

    dispatch_blocked = Event()
    original_dispatch = Scheduler.dispatch
    original_generate = AgentRuntime.generate
    first_stage = True

    async def gate_dispatch(self):
        if not dispatch_blocked.is_set():
            await original_dispatch(self)

    async def hold_initial_run(self, session_id, agent, prompt, **kwargs):
        nonlocal first_stage
        if first_stage and prompt.startswith("演示协作"):
            first_stage = False
            await asyncio.Future()
        return await original_generate(self, session_id, agent, prompt, **kwargs)

    monkeypatch.setattr(Scheduler, "dispatch", gate_dispatch)
    monkeypatch.setattr(AgentRuntime, "generate", hold_initial_run)
    base_url, requests = gateway
    with open_demo(base_url, tmp_path / "nexora.sqlite3") as client:
        project = client.post("/api/projects", json={"name": "恢复排队", "agent_ids": ["developer"]}).json()
        session = client.post("/api/sessions", json={"project_id": project["id"], "agent_id": "developer"}).json()
        run_id = seed_legacy_preset(client, session, "演示协作", "implementation")
        wait_workspace(client, project["id"], lambda state: any(s["running"] for s in state["sessions"]))
        dispatch_blocked.set()
        assert client.post(f"/api/sessions/{session['id']}/stop").json()["stopped"]
        assert client.post(f"/api/sessions/{session['id']}/messages", json={
            "content": "补充要求：说明空输入。", "wait": False,
        }).status_code == 202
        assert client.post(f"/api/collaborations/{run_id}/resume").json()["status"] == "running"
        dispatch_blocked.clear()
        wait_workspace(client, project["id"], lambda state: any(
            item["status"] == "needs_confirmation" for item in state["handoffs"]
        ))

    prompts = [[m["content"] for m in body["messages"] if m["role"] == "user"][-1] for _, _, body in requests]
    assert prompts[0] == "补充要求：说明空输入。"
    assert prompts[1].startswith("演示协作")
    assert "用户已补充的要求" in prompts[1] and "补充要求：说明空输入。" in prompts[1]


def test_model_usage_counts_tool_round_trip_and_survives_reload(gateway, tmp_path):
    model_url, requests = gateway
    database = tmp_path / "model-usage.sqlite3"
    model = "trae-cn/deepseek-v4.1-flash"
    with open_demo(model_url, database, model) as client:
        session = start_session(client, "architect")
        response = send(client, session, "统计会话用量")
        assert response.status_code == 200, response.text
        usage = response.json()["messages"][-1]["process"]["model_usage"]
        assert usage["steps"] == 2
        calls = usage["samples"]
        assert [(call["input_tokens"], call["output_tokens"], call["cached_input_tokens"]) for call in calls] == [
            (8000, 300, 6000), (14500, 400, 0),
        ]
        assert calls[-1]["model"] == model
        assert calls[-1]["context_window"] == 1_048_576
        assert calls[-1]["decode_ms"] > 0
        assert len(requests) == 2
        assert all(body["stream_options"] == {"include_usage": True} for _, _, body in requests)

    with open_demo(model_url, database, model) as client:
        messages = client.get(f"/api/sessions/{session}/messages").json()["messages"]
        assert messages[-1]["process"]["model_usage"] == usage


def test_gateway_keeps_streaming_if_provider_rejects_usage_option(gateway, tmp_path):
    model_url, requests = gateway
    with open_demo(model_url, tmp_path / "legacy-stream.sqlite3") as client:
        session = start_session(client, "architect")
        for prompt in ("兼容无流式用量的模型", "再次请求旧模型"):
            response = send(client, session, prompt)
            assert response.status_code == 200, response.text
            reply = response.json()["messages"][-1]
            assert reply["content"] == "已收到，模型仍可回复。"
            assert reply["process"]["model_usage"] == {"steps": 1, "samples": []}
        assert [body.get("stream_options") for _, _, body in requests] == [{"include_usage": True}, None, None]


def test_stream_exposes_actual_partial_text_before_reply_is_persisted(gateway, release_stream, tmp_path):
    import socket

    import httpx
    import uvicorn

    from nexora_demo.app import create_app
    from nexora_demo.config import Settings

    model_url, requests = gateway
    settings = Settings(model_url, "test-credential", "trae-cn/test-model", tmp_path / "streaming.sqlite3")
    server = uvicorn.Server(uvicorn.Config(create_app(settings), log_level="error", timeout_graceful_shutdown=2))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = monotonic() + 5
            while not server.started and thread.is_alive() and monotonic() < deadline:
                sleep(0.01)
            assert server.started

            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=4, trust_env=False) as client:
                session_id = start_session(client, "architect")
                messages_url = f"/api/sessions/{session_id}/messages"
                assert client.post(messages_url, json={"content": "增量输出测试", "wait": False}).status_code == 202
                try:
                    with client.stream("GET", f"/api/sessions/{session_id}/events") as stream:
                        assert stream.status_code == 200
                        assert stream.headers["content-type"].startswith("text/event-stream")
                        for line in stream.iter_lines():
                            if not line.startswith("data:"):
                                continue
                            packet = json.loads(line[5:])
                            if packet and packet["content"]:
                                assert packet["status"] == "running"
                                assert packet["content"] == "收到，"
                                trace = packet["process"]
                                assert trace["phase"] == "writing"
                                assert any(
                                    event["kind"] == "thinking" and event["detail"] == "测试内部数据"
                                    for event in trace["activities"]
                                )
                                break
                        else:
                            pytest.fail("stream ended without a partial reply")
                        assert requests[-1][2]["stream"] is True
                        transcript = client.get(messages_url).json()
                        assert transcript["session"]["title"] == "增量输出测试"
                        history = transcript["messages"]
                        assert [message["role"] for message in history] == ["user"]
                finally:
                    release_stream.set()

                deadline = monotonic() + 4
                while monotonic() < deadline:
                    history = client.get(messages_url).json()["messages"]
                    if history[-1]["role"] == "assistant":
                        break
                    sleep(0.025)
                assert history[-1]["role"] == "assistant"
                assert history[-1]["content"] == "收到，继续讨论项目。"
        finally:
            server.should_exit = True
            thread.join(timeout=4)


@pytest.mark.parametrize("stop_scope", ["session", "collaboration"])
def test_stop_preserves_streamed_process_and_partial_reply(gateway, release_stream, tmp_path, stop_scope):
    base_url, requests = gateway
    database = tmp_path / "stopped-process.sqlite3"
    model = "trae-cn/deepseek-v4.1-flash"
    with open_demo(base_url, database, model) as client:
        session = start_session(client, "orchestrator")
        history_url = f"/api/sessions/{session}/messages"
        assert send(client, session, "已完成的上一轮").status_code == 200
        stop_url = f"/api/sessions/{session}/stop"
        if stop_scope == "collaboration":
            started = client.post(f"/api/sessions/{session}/collaborations", json={"content": "停止时保留过程"})
            assert started.status_code == 202
            stop_url = f"/api/collaborations/{started.json()['id']}/stop"
        else:
            from PIL import Image

            buffer = BytesIO()
            Image.new("RGB", (24, 16), "blue").save(buffer, "PNG")
            upload = client.post(
                f"/api/sessions/{session}/attachments", files={"file": ("reference.png", buffer.getvalue(), "image/png")},
            )
            assert upload.status_code == 201, upload.text
            assert client.post(history_url, json={
                "content": "停止时保留过程", "wait": False, "attachment_ids": [upload.json()["id"]],
            }).status_code == 202

        try:
            async def current_draft():
                return client.app.state.scheduler.replies.drafts.get(session)

            deadline = monotonic() + 4
            while monotonic() < deadline:
                draft = client.portal.call(current_draft)
                if draft and draft.content == "已经写":
                    break
                sleep(0.01)
            else:
                pytest.fail("未收到待停止的增量回复")
            assert any(step.kind == "tool" and step.status == "completed" for step in draft.process.activities)
            assert any(step.kind == "thinking" and step.detail for step in draft.process.activities)
            stopped = client.post(stop_url)
            assert stopped.status_code == 200
            assert stopped.json().get("stopped") or stopped.json().get("status") == "stopped"

            assistant_id = f"job-{draft.job_id}-assistant"
            history = client.get(history_url).json()["messages"]
            replies = [item for item in history if item["id"] == assistant_id]
            assert len(replies) == 1, history
            reply = replies[0]
            assert reply["content"] == draft.content
            assert reply["status"] == "cancelled"
            assert reply["process"]["phase"] == "interrupted"
            assert {item["detail"] for item in reply["process"]["activities"] if item["kind"] == "thinking"} == {
                step.detail for step in draft.process.activities if step.kind == "thinking"
            }
            assert any(item["kind"] == "tool" and item["status"] == "completed" for item in reply["process"]["activities"])
        finally:
            release_stream.set()

    with open_demo(base_url, database, model) as client:
        history = client.get(history_url).json()["messages"]
        (persisted,) = [item for item in history if item["id"] == assistant_id]
        assert persisted["content"] == reply["content"]
        assert persisted["process"] == reply["process"]
        assert persisted["file_changes"]["files"][0]["path"] == "notes/stop-check.md"
        assert send(client, session, "继续下一轮").status_code == 200
        model_messages = requests[-1][2]["messages"]
        prompts = [message["content"] for message in model_messages if message["role"] == "user"]
        if stop_scope == "session":
            previous, stopped_prompt, latest = prompts
            assert previous == "已完成的上一轮" and latest == "继续下一轮"
            assert [block["text"] for block in stopped_prompt if block["type"] == "text"] == ["停止时保留过程"]
            assert any(block["type"] == "image_url" for block in stopped_prompt)
        else:
            assert prompts == ["已完成的上一轮", "继续下一轮"]
        assert not any(message["role"] == "tool" or message.get("tool_calls") for message in model_messages)
        assert not any(message["content"] == reply["content"] for message in model_messages)


def test_stopped_blog_request_reaches_architect_after_collaboration_followups(gateway, release_stream, tmp_path):
    base_url, requests = gateway
    with open_demo(base_url, tmp_path / "stopped-blog.sqlite3") as client:
        session = start_session(client, "orchestrator")
        started = client.post(f"/api/sessions/{session}/collaborations", json={"content": BLOG_DESIGN_REQUEST})
        assert started.status_code == 202
        try:
            deadline = monotonic() + 4
            while not requests:
                assert monotonic() < deadline, "初始博客需求没有到达模型"
                sleep(0.01)
            stopped = client.post(f"/api/sessions/{session}/stop")
            assert stopped.json()["stopped"] is True
        finally:
            release_stream.set()

        followup = "发起协作模式"
        assert send(client, session, followup).status_code == 200
        assert [message["content"] for message in requests[-1][2]["messages"] if message["role"] == "user"] == [
            BLOG_DESIGN_REQUEST, followup,
        ]
        assert send(client, session, BLOG_DISPATCH_REQUEST).status_code == 200
        state = wait_workspace(client, "nexora", lambda state: any(h["status"] == "completed" for h in state["handoffs"]))
        (handoff,) = state["handoffs"]
        assert handoff["target_agent_id"] == "architect"

        prompts = [
            [message["content"] for message in body["messages"] if message["role"] == "user"]
            for _, _, body in requests
        ]
        assert [BLOG_DESIGN_REQUEST, followup, BLOG_DISPATCH_REQUEST] in prompts
        assignment = next(messages[-1] for messages in prompts if messages[-1].startswith("来自调度 Agent 的 Handoff 任务"))
        assert handoff_task_text(assignment) == BLOG_DESIGN_REQUEST


def test_repeated_collaboration_stop_records_the_write_in_progress(gateway, tmp_path, monkeypatch):
    from nexora_demo import project_files

    base_url, requests = gateway
    database = tmp_path / "stopped-write.sqlite3"
    entered, release = Event(), Event()
    replace_file = project_files._replace_file

    def pause_replacement(directory_fd, name, data, original):
        if name == "stop-check.md":
            entered.set()
            assert release.wait(5)
        return replace_file(directory_fd, name, data, original)

    monkeypatch.setattr(project_files, "_replace_file", pause_replacement)
    with open_demo(base_url, database) as client:
        session = start_session(client, "orchestrator")
        response = client.post(f"/api/sessions/{session}/collaborations", json={"content": "停止时保留过程"})
        assert response.status_code == 202, response.text
        stop_url = f"/api/collaborations/{response.json()['id']}/stop"

        async def running_job():
            return client.app.state.scheduler.active[session]

        try:
            assert entered.wait(4)
            job, task = client.portal.call(running_job)
            for _ in range(3):
                stopped = client.post(stop_url)
                assert stopped.status_code == 200
                assert stopped.json()["status"] == "stopped"

            async def cancellation_count():
                return task.cancelling()

            assert client.portal.call(cancellation_count) == 1
        finally:
            release.set()

        async def wait_for_job_cleanup():
            done, _ = await asyncio.wait({task}, timeout=4)
            assert task in done

        client.portal.call(wait_for_job_cleanup)
        with sqlite3.connect(database) as connection:
            changes = connection.execute(
                "SELECT path, status FROM file_changes WHERE job_id = ?", (job["id"],),
            ).fetchall()
        assert changes == [("notes/stop-check.md", "added")]
        assert not requests.reflections


def test_tool_activity_and_reasoning_survive_in_a_single_answer(gateway, tmp_path):
    base_url, requests = gateway
    database = tmp_path / "process.sqlite3"
    model = "trae-cn/deepseek-v4.1-flash"
    with open_demo(base_url, database, model) as client:
        session = start_session(client, "architect")
        response = send(client, session, "查看当前项目的工具联调")
        assert response.status_code == 200, response.text
        answer = response.json()["messages"][-1]
        assert answer["content"] == "已经读取了项目概况。"
        assert answer["process"]["phase"] == "completed"
        activities = answer["process"]["activities"]
        assert any(item["kind"] == "thinking" and item["detail"] == "需要先读取项目。" for item in activities)
        assert any(item["kind"] == "note" and item["detail"] == "我先核对项目。" for item in activities)
        tool = next(item for item in activities if item["kind"] == "tool")
        assert tool["label"] == "查看项目概况" and tool["status"] == "completed"
        assert tool["elapsed_ms"] is not None

    with open_demo(base_url, database, model) as client:
        history = client.get(f"/api/sessions/{session}/messages").json()["messages"]
        assert [item["role"] for item in history] == ["user", "assistant"]
        assert history[-1]["process"] == answer["process"]
    assert len(requests) == 2


def test_editable_system_prompt_and_pinned_skill_source(gateway, tmp_path):
    base_url, requests = gateway
    with open_demo(base_url, tmp_path / "prompt.sqlite3") as client:
        library = client.get("/api/library").json()
        skill = next(entry for entry in library["plugins"] if entry["id"] == "frontend-design")
        assert skill["source_url"].startswith("https://github.com/anthropics/skills/")
        assert "frontend-design" in client.get("/api/library/plugins/frontend-design").json()["content"]

        edited = client.patch("/api/projects/nexora/agents/architect", json={
            "instruction": "请优先写出输入限制和验收条件。",
            "skill_ids": ["frontend-design"],
            "tool_ids": ["project_overview"],
        })
        assert edited.status_code == 200
        agent = edited.json()
        assert "请优先写出输入限制和验收条件。" in agent["system_prompt"]
        assert "frontend-design" in agent["system_prompt"]
        assert agent["tool_ids"] == ["project_overview"]
        session = start_session(client, "architect")
        assert send(client, session, "你好").status_code == 200
        system = next(m["content"] for m in requests[-1][2]["messages"] if m["role"] == "system")
        assert "请优先写出输入限制和验收条件。" in system
        assert {item["function"]["name"] for item in requests[-1][2]["tools"]} == {
            "project_overview", "read_agent_skill", "task",
        }


def test_local_skill_can_be_previewed_enabled_and_used_in_the_same_session(gateway, tmp_path):
    base_url, requests = gateway
    root = tmp_path / "skills"
    local_skill = root / "fixture-check"
    (local_skill / "references").mkdir(parents=True)
    manifest = "---\nname: fixture-check\ndescription: 核对交付证据。\n---\n参见 references/example.md。\n"
    (local_skill / "SKILL.md").write_text(manifest, encoding="utf-8")
    (local_skill / "references/example.md").write_text("约定用例：仅在成功写入后报告交付。\n", encoding="utf-8")
    with open_demo(base_url, tmp_path / "local-skill.sqlite3", local_skill_roots=(root,)) as client:
        plugin_id = "local-fixture-check"
        inventory = client.get("/api/library").json()["plugins"]
        entry = next(item for item in inventory if item["id"] == plugin_id)
        assert entry["source_label"] == "本机 Skills"
        assert client.get(f"/api/library/plugins/{plugin_id}").json()["content"] == manifest
        assert str(local_skill) not in str(entry)

        path = "/api/projects/nexora/agents/architect"
        session_id = start_session(client, "architect")
        assert client.patch(path, json={"skill_ids": [plugin_id]}).status_code == 200
        enabled = send(client, session_id, "核对本机技能参考资料")
        assert enabled.status_code == 200, enabled.text
        assert enabled.json()["messages"][-1]["content"] == "已读取本机技能的参考资料。"

        assert client.patch(path, json={"skill_ids": []}).status_code == 200
        assert send(client, session_id, "继续").status_code == 200
        request = requests[-1][2]
        assert "read_agent_skill" not in {item["function"]["name"] for item in request["tools"]}
        assert all(plugin_id not in item["content"] for item in request["messages"] if item["role"] == "system")


def test_mcp_selection_changes_tools_in_the_same_project_session(gateway, tmp_path):
    base_url, requests = gateway
    plugin_id = "openai-developer-docs"
    mcp_tools = {"list_mcp_tools", "call_mcp_tool"}
    with open_demo(base_url, tmp_path / "mcp.sqlite3") as client:
        plugins = {item["id"]: item for item in client.get("/api/library").json()["plugins"]}
        assert plugin_id in plugins
        assert plugins[plugin_id]["kind"] == "mcp"
        assert client.get(f"/api/library/plugins/{plugin_id}").status_code == 200

        session = start_session(client, "architect")
        config_url = "/api/projects/nexora/agents/architect"
        assert send(client, session, "查看工具").status_code == 200
        assert not mcp_tools.intersection(item["function"]["name"] for item in requests[-1][2]["tools"])

        for selected in ([plugin_id], []):
            edited = client.patch(config_url, json={"mcp_ids": selected}).json()
            assert edited["mcp_ids"] == selected
            assert send(client, session, "查看更新后的工具").status_code == 200
            names = {item["function"]["name"] for item in requests[-1][2]["tools"]}
            assert names.intersection(mcp_tools) == (mcp_tools if selected else set())
            assert "read_project_artifact" in names
            if selected:
                report = send(client, session, "发现 MCP 服务")
                assert report.status_code == 200
                reply = report.json()["messages"][-1]
                assert any(
                    activity["label"] == "查看 MCP 工具" and activity["status"] == "completed"
                    for activity in reply["process"]["activities"]
                )


def test_chat_model_selection_uses_registered_route_and_validates_effort(gateway, tmp_path):
    base_url, calls = gateway
    with open_demo(base_url, tmp_path / "chat-model.sqlite3") as client:
        provider = client.post("/api/settings/providers", json={"id": "alt", "name": "替代网关", "base_url": base_url + "/alt"})
        assert provider.status_code == 201, provider.text
        model = client.post("/api/settings/models", json={"provider_id": "alt", "model_id": "gpt-6.1-sol"})
        assert model.status_code == 201, model.text
        session = start_session(client, "architect")
        path = f"/api/sessions/{session}/messages"
        selection = {"model_id": "alt/gpt-6.1-sol", "effort": "max"}

        response = client.post(path, json={"content": "切换到另一个模型", "model_selection": selection})
        assert response.status_code == 200, response.text
        request_path, _, request = calls[-1]
        assert request_path == "/v1/alt/chat/completions"
        assert request["model"] == "gpt-6.1-sol" and request["reasoning_effort"] == "max"
        assert "thinking" not in request

        invalid = client.post(path, json={"content": "档位不适用", "model_selection": {**selection, "effort": "none"}})
        assert invalid.status_code == 422
        assert len(calls) == 1
        options = client.get("/api/workspace").json()["model"]["options"]
        assert next(item for item in options if item["id"] == selection["model_id"])["reasoning_efforts"] == [
            "low", "medium", "high", "xhigh", "max",
        ]

        assert send(client, session, "使用智能体设置").status_code == 200
        assert calls[-1][2]["model"] == "trae-cn/test-model"


def test_queued_first_and_daily_messages_keep_selected_model_and_effort(gateway, release_stream, tmp_path):
    base_url, calls = gateway
    with open_demo(base_url, tmp_path / "queued-model.sqlite3", "deepseek-flash") as client:
        session = str(uuid4())
        path = f"/api/sessions/{session}/messages"
        first = client.post("/api/sessions/first-message", data={
            "session_id": session,
            "content": "增量输出测试",
            "model_selection": json.dumps({"model_id": "deepseek-flash", "effort": "max"}),
        })
        assert first.status_code == 201, first.text
        try:
            second = client.post(path, json={
                "content": "排队时选择关闭思考", "wait": False,
                "model_selection": {"model_id": "deepseek-flash", "effort": "none"},
            })
            assert second.status_code == 202, second.text
            deadline = monotonic() + 4
            while not calls and monotonic() < deadline:
                sleep(0.02)
            assert len(calls) == 1
            assert calls[0][2]["reasoning_effort"] == "max"
            assert calls[0][2]["thinking"] == {"type": "enabled"}
        finally:
            release_stream.set()

        deadline = monotonic() + 4
        while len(calls) < 2 and monotonic() < deadline:
            sleep(0.02)
        assert len(calls) == 2
        assert calls[1][2]["thinking"] == {"type": "disabled"}
        assert "reasoning_effort" not in calls[1][2]


@pytest.mark.parametrize(("model", "can_switch_thinking"), [
    ("deepseek/deepseek-flash", True),
    ("trae-cn/deepseek-v4.1-flash", False),
])
def test_model_options_reach_next_request_in_the_same_session_and_reset(gateway, tmp_path, model, can_switch_thinking):
    base_url, calls = gateway
    with open_demo(base_url, tmp_path / "model-options.sqlite3", model) as client:
        session = start_session(client, "architect")
        url = "/api/projects/nexora/agents/architect"
        assert send(client, session, "查看当前项目的工具联调").status_code == 200
        before = calls[-1][2]
        default_cap = 4096
        assert before["max_tokens"] == default_cap and before["reasoning_effort"] == "low"
        assert before["thinking"] == {"type": "enabled"}

        options = {"max_output_tokens": 8192, "request_timeout_seconds": 1, "thinking_mode": "disabled"}
        edited = client.patch(url, json=options)
        assert edited.status_code == 200
        assert {key: edited.json().get(key) for key in options} == options
        for key, invalid in (("max_output_tokens", 0), ("request_timeout_seconds", False), ("thinking_mode", "unknown")):
            assert client.patch(url, json={key: invalid}).status_code == 422

        assert send(client, session, "核对关闭思考后的模型请求").status_code == 200
        after = calls[-1][2]
        assert after["max_tokens"] == 8192
        assert after["thinking"] == {"type": "disabled" if can_switch_thinking else "enabled"}
        assert after.get("reasoning_effort") == (None if can_switch_thinking else "low")
        assert any(message.get("reasoning_content") == "需要先读取项目。" for message in after["messages"]) is not can_switch_thinking
        timeout = send(client, session, "模型请求超时测试")
        assert timeout.status_code == 502
        assert timeout.json()["detail"] == "模型请求超时。"

        reset = client.patch(url, json=dict.fromkeys(options))
        assert reset.status_code == 200
        assert all(reset.json().get(key) is None for key in options)
        assert send(client, session, "核对恢复默认后的模型请求").status_code == 200
        restored = calls[-1][2]
        assert restored["max_tokens"] == default_cap and restored["reasoning_effort"] == "low"
        assert restored["thinking"] == {"type": "enabled"}
        assert any(message.get("reasoning_content") == "需要先读取项目。" for message in restored["messages"])


def test_workspace_model_settings_route_and_refresh_agent_and_daily_requests(gateway, tmp_path, monkeypatch):
    base_url, calls = gateway
    model_id, wire_id = "studio/vendor/deepseek-flash", "vendor/deepseek-flash"
    model_url = f"/api/settings/models/{quote(model_id, safe='')}"
    provider_url = "/api/settings/providers/studio"
    database = tmp_path / "registered-models.sqlite3"
    fallback = "trae-cn/deepseek-v4.1-flash"
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-env-key")

    with open_demo(base_url, database, fallback) as client:
        settings = client.get("/api/settings/models")
        assert settings.status_code == 200, settings.text
        assert settings.json()["default_model_id"] == settings.json()["fallback_model_id"] == fallback
        built_in = settings.json()["models"][0]
        assert built_in["built_in"] and built_in["default_max_output_tokens"] == 4096
        assert client.patch(f"/api/settings/models/{quote(fallback, safe='')}", json={"name": "Trae"}).status_code == 200
        assert client.delete(f"/api/settings/models/{quote(fallback, safe='')}").status_code == 409

        created = client.post("/api/settings/providers", json={
            "id": "studio", "name": "Studio", "base_url": f"{base_url}/studio/", "api_key": "studio-secret",
        })
        assert created.status_code == 201, created.text
        provider = created.json()["providers"][1]
        assert provider["has_api_key"] and provider["base_url"] == f"{base_url}/studio"
        assert "studio-secret" not in created.text and "test-credential" not in created.text
        assert client.patch(provider_url, json={"name": "Studio gateway"}).json()["providers"][1]["has_api_key"]

        model = client.post("/api/settings/models", json={
            "provider_id": "studio", "model_id": wire_id, "name": "Studio Flash",
            "max_output_tokens": 7777, "reasoning": "medium", "request_timeout_seconds": 3,
        })
        assert model.status_code == 201, model.text
        assert model.json()["models"][1]["id"] == model_id
        session = start_session(client, "architect")
        daily = client.post("/api/daily/sessions").json()["id"]
        assert send(client, session, "核对之前的网关").status_code == 200
        assert calls[-1][1] == "Bearer test-credential" and calls[-1][2]["model"] == fallback

        chosen = client.put("/api/settings/default-model", json={"model_id": model_id})
        assert chosen.status_code == 200 and chosen.json()["default_model_id"] == model_id
        workspace = client.get("/api/workspace").json()
        assert workspace["model"]["id"] == workspace["daily"]["agent"]["model"] == model_id
        assert {("Studio Flash", model_id, wire_id), ("Trae", fallback, fallback)} == {
            (entry["name"], entry["id"], entry["model_id"]) for entry in workspace["model"]["options"]
        }
        assert next(agent for agent in client.get("/api/library").json()["agents"] if agent["id"] == "architect")["model"] == model_id

        assert send(client, session, "核对新默认模型").status_code == 200
        path, auth, body = calls[-1]
        assert (path, auth, body["model"], body["max_tokens"], body["reasoning_effort"]) == (
            "/v1/studio/chat/completions", "Bearer studio-secret", wire_id, 7777, "medium",
        )
        assert send(client, daily, "核对日常助手默认模型").status_code == 200
        assert calls[-1][2]["model"] == wire_id and calls[-1][2]["max_tokens"] == 7777

        agent_url = "/api/projects/nexora/agents/architect"
        assert client.patch(agent_url, json={"max_output_tokens": 2222, "reasoning": "high"}).status_code == 200
        assert client.patch(model_url, json={"thinking_mode": "disabled", "max_output_tokens": 5555}).status_code == 200
        assert send(client, session, "核对智能体优先级").status_code == 200
        assert calls[-1][2]["max_tokens"] == 2222 and calls[-1][2]["thinking"] == {"type": "disabled"}
        assert "reasoning_effort" not in calls[-1][2]
        assert client.patch(agent_url, json={"thinking_mode": "enabled"}).status_code == 200
        assert send(client, session, "核对智能体思考设置").status_code == 200
        assert calls[-1][2]["thinking"] == {"type": "enabled"} and calls[-1][2]["reasoning_effort"] == "high"

    with open_demo(base_url, database, fallback) as client:
        assert client.get("/api/settings/models").json()["default_model_id"] == model_id
        assert send(client, session, "核对重启后的模型配置").status_code == 200
        assert calls[-1][1] == "Bearer studio-secret" and calls[-1][2]["model"] == wire_id
        changed = client.patch(provider_url, json={"base_url": f"{base_url}/next"})
        assert changed.status_code == 200 and not changed.json()["providers"][1]["has_api_key"]
        assert send(client, session, "核对新地址和清除的凭据").status_code == 200
        assert calls[-1][:2] == ("/v1/next/chat/completions", None)
        assert client.patch(provider_url, json={"api_key": "replacement-key"}).status_code == 200
        assert send(client, session, "核对新凭据").status_code == 200
        assert calls[-1][1] == "Bearer replacement-key"
        assert client.patch(provider_url, json={"api_key": None}).status_code == 200
        assert send(client, session, "核对显式清除凭据").status_code == 200
        assert calls[-1][1] is None

        assert client.put("/api/settings/default-model", json={"model_id": None}).status_code == 200
        assert send(client, daily, "核对日常助手恢复默认").status_code == 200
        assert calls[-1][2]["model"] == fallback
        assert client.patch(agent_url, json={"model": "trae-cn/legacy/manual-model"}).status_code == 200
        assert send(client, session, "核对旧的手填模型").status_code == 200
        assert calls[-1][1] == "Bearer test-credential" and calls[-1][2]["model"] == "trae-cn/legacy/manual-model"


def test_model_settings_protect_references_and_reject_invalid_provider_input(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(f"{base_url}?key=legacy-query-secret", tmp_path / "model-refs.sqlite3") as client:
        model_url = "/api/settings/models/relay%2Fmodel"
        provider_url = "/api/settings/providers/relay"
        settings = {"id": "relay", "name": "Relay", "base_url": base_url}
        configured = client.get("/api/settings/models")
        assert configured.json()["providers"][0]["base_url"] == base_url
        assert "legacy-query-secret" not in configured.text
        rejected = client.post("/api/settings/providers", json={**settings, "api_key": {"key": "hidden-key"}})
        assert rejected.status_code == 422 and "hidden-key" not in rejected.text
        rejected = client.post("/api/settings/providers", json={**settings, "base_url": "https://user:secret@example.org/v1"})
        assert rejected.status_code == 422 and "secret" not in rejected.text
        assert client.post("/api/settings/providers", json=settings).status_code == 201
        assert client.post("/api/settings/providers", json=settings).status_code == 409
        assert client.patch("/api/settings/providers/workspace", json={"name": "External"}).status_code == 409
        assert client.delete("/api/settings/providers/workspace").status_code == 409

        agent_url = "/api/projects/nexora/agents/architect"
        model = {"provider_id": "relay", "model_id": "model"}
        assert client.patch(agent_url, json={"model": "relay/model"}).status_code == 200
        assert client.post("/api/settings/models", json=model).status_code == 409
        assert client.patch(agent_url, json={"model": ""}).status_code == 200
        assert client.post("/api/settings/models", json={**model, "max_output_tokens": 0}).status_code == 422
        assert client.post("/api/settings/models", json=model).status_code == 201
        assert client.delete(provider_url).status_code == 409
        assert client.put("/api/settings/default-model", json={"model_id": "relay/missing"}).status_code == 404
        assert client.put("/api/settings/default-model", json={"model_id": "relay/model"}).status_code == 200
        assert client.delete(model_url).status_code == 409
        assert client.put("/api/settings/default-model", json={"model_id": None}).status_code == 200
        template = "/api/library/agents/reviewer"
        assert client.patch(template, json={"model": "relay/model"}).status_code == 200
        assert client.delete(model_url).status_code == 409
        assert client.patch(template, json={"model": ""}).status_code == 200
        assert client.patch(agent_url, json={"model": "relay/model"}).status_code == 200
        assert client.delete(model_url).status_code == 409
        assert client.patch(agent_url, json={"model": ""}).status_code == 200
        assert client.delete(model_url).status_code == 200
        assert client.delete(provider_url).status_code == 200


def test_registered_provider_uses_only_its_credentials_and_configured_output_field(gateway, tmp_path, monkeypatch):
    base_url, calls = gateway
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-env-key")
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "authorization: Bearer ambient\nX-API-Key: unrelated-header-key")
    monkeypatch.setenv("OPENAI_PROJECT_ID", "unrelated-project")
    with open_demo(base_url, tmp_path / "provider-headers.sqlite3") as client:
        assert client.post("/api/settings/providers", json={
            "id": "bridge", "name": "Bridge", "base_url": base_url, "api_key": "provider-key",
        }).status_code == 201
        assert client.post("/api/settings/models", json={
            "provider_id": "bridge", "model_id": "standard-chat", "max_output_tokens": 2410,
        }).status_code == 201
        assert client.put("/api/settings/default-model", json={"model_id": "bridge/standard-chat"}).status_code == 200
        session = start_session(client, "architect")
        assert send(client, session, "核对该提供商的凭据").status_code == 200
        assert calls[-1][1] == "Bearer provider-key"
        assert calls.headers[-1].get("X-API-Key") is None and calls.headers[-1].get("OpenAI-Project") is None
        assert calls[-1][2]["max_completion_tokens"] == 2410

        assert client.patch("/api/settings/providers/bridge", json={"api_key": None}).status_code == 200
        assert client.patch("/api/settings/models/bridge%2Fstandard-chat", json={
            "output_token_parameter": "max_tokens",
        }).status_code == 200
        assert send(client, session, "核对该提供商的无密钥旧接口").status_code == 200
        assert calls[-1][1] is None
        assert calls.headers[-1].get("X-API-Key") is None and calls.headers[-1].get("OpenAI-Project") is None
        assert calls[-1][2]["max_tokens"] == 2410 and "max_completion_tokens" not in calls[-1][2]


@pytest.mark.parametrize(("prompt", "error"), [
    ("仅返回思考测试", "模型只返回思考内容，未生成正文。"),
    ("输出上限空回复测试", "模型达到输出长度上限，尚未生成正文。"),
])
def test_empty_model_replies_explain_the_observed_failure(gateway, tmp_path, prompt, error):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "empty-reply.sqlite3", "trae-cn/deepseek-v4.1-flash") as client:
        session = start_session(client, "architect")
        response = send(client, session, prompt)
        assert response.status_code == 502
        assert response.json()["detail"] == error


def test_library_agent_patch_updates_only_template_and_copies_to_new_instances(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "library-config.sqlite3") as client:
        initial_library = client.get("/api/library").json()["agents"]
        initial_template = next(agent for agent in initial_library if agent["id"] == "reviewer")
        initial_workspace = client.get("/api/workspace").json()["agents"]
        initial_instance = next(agent for agent in initial_workspace if agent["id"] == "reviewer")

        instruction = "模板配置：只检查可复现的正确性问题。"
        patched = client.patch("/api/library/agents/reviewer", json={
            "instruction": instruction,
            "model": "",
            "reasoning": "high",
            "max_output_tokens": 12288,
            "request_timeout_seconds": 120,
            "thinking_mode": "disabled",
            "subagents_enabled": False,
            "skill_ids": ["frontend-design"],
            "mcp_ids": [],
            "tool_ids": ["project_overview"],
        })
        assert patched.status_code == 200, patched.text
        updated = patched.json()
        assert updated["instruction"] == instruction
        assert updated["model"] == "trae-cn/test-model"
        assert updated["configured_model"] == ""
        assert updated["reasoning"] == "high"
        assert updated["max_output_tokens"] == 12288
        assert updated["request_timeout_seconds"] == 120
        assert updated["thinking_mode"] == "disabled"
        assert updated["subagents_enabled"] is False
        assert updated["skill_ids"] == ["frontend-design"]
        assert updated["mcp_ids"] == []
        assert updated["tool_ids"] == ["project_overview"]

        library = client.get("/api/library").json()["agents"]
        assert next(agent for agent in library if agent["id"] == "reviewer") == updated

        existing = client.get("/api/workspace").json()["agents"]
        existing_instance = next(agent for agent in existing if agent["id"] == "reviewer")
        assert existing_instance["instruction"] == initial_instance["instruction"]
        assert existing_instance["system_prompt"] == initial_instance["system_prompt"]
        assert existing_instance["model"] == initial_template["model"]
        assert existing_instance.get("max_output_tokens") is None
        assert existing_instance["subagents_enabled"] is True

        new_project = client.post("/api/projects", json={
            "name": "复制新模板", "agent_ids": ["reviewer"],
        }).json()
        new_project_agent = next(
            agent for agent in client.get(
                "/api/workspace", params={"project_id": new_project["id"]}
            ).json()["agents"]
            if agent["id"] == "reviewer"
        )
        for field in (
            "instruction", "model", "reasoning", "subagents_enabled",
            "max_output_tokens", "request_timeout_seconds", "thinking_mode",
            "skill_ids", "mcp_ids", "tool_ids", "system_prompt",
        ):
            assert new_project_agent[field] == updated[field]

        future_project = client.post("/api/projects", json={
            "name": "未来添加成员", "agent_ids": ["developer"],
        }).json()
        added = client.post(f"/api/projects/{future_project['id']}/agents", json={"agent_id": "reviewer"})
        assert added.status_code == 201
        for field in (
            "instruction", "model", "reasoning", "subagents_enabled",
            "max_output_tokens", "request_timeout_seconds", "thinking_mode",
            "skill_ids", "mcp_ids", "tool_ids", "system_prompt",
        ):
            assert added.json()[field] == updated[field]

        project_only = client.patch(
            f"/api/projects/{new_project['id']}/agents/reviewer",
            json={"instruction": "只属于这个项目实例。", "model": "trae-cn/project-only", "subagents_enabled": True},
        )
        assert project_only.status_code == 200
        assert project_only.json()["instruction"] == "只属于这个项目实例。"
        assert project_only.json()["configured_model"] == "trae-cn/project-only"
        assert client.get("/api/library").json()["agents"] == library


def test_library_agent_patch_validates_fields_and_normalizes_legacy_config(gateway, tmp_path):
    import sqlite3

    base_url, _ = gateway
    database = tmp_path / "legacy-template.sqlite3"
    legacy = {
        "id": "legacy-template",
        "name": "Legacy Agent",
        "role": "核对遗留配置",
        "instruction": "旧模板说明。",
        "model": "",
        "reasoning": "default",
        "skill_ids": [],
        "mcp_ids": [],
    }
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE library_agents (id TEXT PRIMARY KEY, configuration TEXT NOT NULL)")
        connection.execute(
            "INSERT INTO library_agents VALUES (?, ?)",
            (legacy["id"], json.dumps(legacy, ensure_ascii=False)),
        )

    with open_demo(base_url, database) as client:
        assert client.patch("/api/library/agents/missing", json={"instruction": "不存在"}).status_code == 404
        invalid_tools = client.patch("/api/library/agents/reviewer", json={
            "tool_ids": ["delegate_project_agent"],
        })
        assert invalid_tools.status_code == 422
        assert invalid_tools.json()["detail"] == "委派工具由项目调度 Agent 使用"

        updated = client.patch("/api/library/agents/legacy-template", json={
            "instruction": "更新旧模板说明。",
            "model": "",
            "reasoning": None,
        })
        assert updated.status_code == 200, updated.text
        normalized = updated.json()
        assert normalized["instruction"] == "更新旧模板说明。"
        assert normalized["model"] == "trae-cn/test-model"
        assert normalized["subagents_enabled"] is True
        assert normalized["tool_ids"] == []
        assert normalized["name"] == legacy["name"]
        assert normalized["role"] == legacy["role"]

        unchanged = client.patch("/api/library/agents/legacy-template", json={
            "id": "replacement-id",
            "name": "Replacement Name",
            "role": "Replacement Role",
            "instruction": None,
        })
        assert unchanged.status_code == 200
        assert unchanged.json() == normalized

    with sqlite3.connect(database) as connection:
        stored = json.loads(connection.execute(
            "SELECT configuration FROM library_agents WHERE id = 'legacy-template'"
        ).fetchone()[0])
    assert stored["id"] == legacy["id"]
    assert stored["name"] == legacy["name"]
    assert stored["role"] == legacy["role"]
    assert stored["subagents_enabled"] is True
    assert stored["tool_ids"] == []


def test_agent_config_controls_subagent_tool_on_following_runs(gateway, tmp_path):
    base_url, requests = gateway
    with open_demo(base_url, tmp_path / "subagent-config.sqlite3") as client:
        session = start_session(client, "architect")
        config_url = "/api/projects/nexora/agents/architect"
        agent = next(agent for agent in client.get("/api/workspace").json()["agents"] if agent["id"] == "architect")
        assert agent.get("subagents_enabled") is True

        for enabled in (True, False, True):
            updated = client.patch(config_url, json={"subagents_enabled": enabled})
            assert updated.status_code == 200
            assert updated.json().get("subagents_enabled") is enabled
            assert send(client, session, "查看任务权限").status_code == 200
            names = {item["function"]["name"] for item in requests[-1][2]["tools"]}
            assert ("task" in names) is enabled

        library = client.get("/api/library").json()
        template = next(agent for agent in library["agents"] if agent["id"] == "architect")
        assert template.get("subagents_enabled") is True


def test_library_agent_subagent_setting_is_copied_to_project(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "subagent-template.sqlite3") as client:
        draft = {"name": "验证 Agent", "role": "核对输入输出", "instruction": "给出核对结果。"}
        assert client.post("/api/library/agents", json=draft).json().get("subagents_enabled") is True
        disabled = client.post("/api/library/agents", json={**draft, "subagents_enabled": False})
        assert disabled.status_code == 201
        assert disabled.json().get("subagents_enabled") is False
        agent_id = disabled.json()["id"]
        project = client.post("/api/projects", json={"name": "配置继承", "agent_ids": [agent_id]}).json()
        workspace = client.get("/api/workspace", params={"project_id": project["id"]}).json()
        agent = next(agent for agent in workspace["agents"] if agent["id"] == agent_id)
        assert agent.get("subagents_enabled") is False


def test_parallel_subagents_inherit_configuration_and_return_results(gateway, tmp_path):
    base_url, requests = gateway
    with open_demo(base_url, tmp_path / "parallel-subagents.sqlite3") as client:
        candidate = client.post("/api/library/agents", json={
            "name": "备用核对角色", "role": "核对配置", "instruction": "核对结果。",
        })
        assert candidate.status_code == 201
        instruction = "核对提交约束并交付可执行结论。"
        model = "trae-cn/deepseek-v4.1-flash"
        updated = client.patch("/api/projects/nexora/agents/orchestrator", json={
            "instruction": instruction,
            "model": model,
            "reasoning": "high",
            "skill_ids": ["verification-before-completion"],
        })
        assert updated.status_code == 200
        session = start_session(client, "orchestrator")
        response = send(client, session, "并行核对独立子任务")
        assert response.status_code == 200, response.text
        reply = response.json()["messages"][-1]
        assert set(reply["content"].splitlines()) == {"输入需校验。", "输出为 JSON。"}
        subagent_activities = [activity for activity in reply["process"]["activities"] if activity["label"] == "子代理"]
        assert len(subagent_activities) == 2
        assert all(activity["status"] == "completed" for activity in subagent_activities)
        with sqlite3.connect(tmp_path / "parallel-subagents.sqlite3") as database:
            results = [database.execute(
                "SELECT content FROM session_tool_results WHERE id = ?", (activity["result_id"],),
            ).fetchone() for activity in subagent_activities]
        assert set(results) == {("输入需校验。",), ("输出为 JSON。",)}

        workspace = client.get("/api/workspace").json()
        assert [item["id"] for item in workspace["sessions"]] == [session]
        assert workspace["handoffs"] == []

    parent = requests[0][2]
    parent_tools = {item["function"]["name"] for item in parent["tools"]}
    assert {"task", "delegate_project_agent", "wait_for_handoff_report", "get_project_handoff", "read_agent_skill"} <= parent_tools
    children = [body for _, _, body in requests if any(
        message["role"] == "user" and message["content"] in {"核对输入边界", "核对输出格式"}
        for message in body["messages"]
    )]
    assert len(children) == 4
    for body in children:
        assert body["model"] == model
        assert body["reasoning_effort"] == "high"
        system = next(message["content"] for message in body["messages"] if message["role"] == "system")
        assert instruction in system and "verification-before-completion" in system
        assert {item["function"]["name"] for item in body["tools"]} == parent_tools - {
            "task", "delegate_project_agent", "read_project_plan", "update_project_plan", "list_project_agent_sessions",
            "wait_for_handoff_report",
        }
    tool_results = [
        json.loads(message["content"]) for body in children
        for message in body["messages"] if message["role"] == "tool"
    ]
    assert {"error": "当前项目中找不到该交接。"} in tool_results
    overview = next(result for result in tool_results if result.get("project") == "Nexora Demo")
    assert overview["library_candidates"] == []


def test_orchestrator_delegates_in_normal_chat_and_receives_the_real_result(gateway, tmp_path):
    base_url, calls = gateway
    with open_demo(base_url, tmp_path / "delegate.sqlite3", "trae-cn/deepseek-v4.1-flash") as client:
        origin = start_session(client, "orchestrator")
        receipt = send(client, origin, "叫 Architect 给接口意见")
        assert receipt.status_code == 200, receipt.text
        workspace = wait_workspace(client, "nexora", lambda state: any(
            item["status"] == "completed" for item in state["collaborations"]
        ))
        assert len(workspace["handoffs"]) == 1
        handoff = workspace["handoffs"][0]
        assert handoff["source_session_id"] == origin and handoff["target_agent_id"] == "architect"
        target = handoff["target_session_id"]
        assert target != origin and handoff["status"] == "completed"
        target_history = client.get(f"/api/sessions/{target}/messages").json()["messages"]
        assignment, delivery = target_history
        assert assignment["coordination"]["kind"] == "assignment" and assignment["content"] == "核对接口并提交两条意见。"
        assert delivery["content"] == "目标 Agent 实际提交了接口意见。"
        history = client.get(f"/api/sessions/{origin}/messages").json()["messages"]
        assert history[-1]["content"] == "这是根据真实交接结果生成的总结。"
        assert workspace["active_orchestrator_session_id"] is None
        assert any(
            message["role"] == "system" and "Architect" in message["content"]
            for _, _, body in calls for message in body["messages"]
        )


@pytest.mark.parametrize("text", ["派发后重复查询", "派发后模型报错", "派发后等待回执"])
def test_dispatch_is_preserved_when_the_coordinator_waits(gateway, release_stream, tmp_path, text):
    base_url, calls = gateway
    with open_demo(base_url, tmp_path / "dispatch-wait.sqlite3", "trae-cn/deepseek-v4.1-flash") as client:
        origin = start_session(client, "orchestrator")
        uri = f"/api/sessions/{origin}/messages"
        assert client.post(uri, json={"content": text, "wait": False}).status_code == 202
        try:
            deadline = monotonic() + 4
            while monotonic() < deadline:
                messages = client.get(uri).json()["messages"]
                if messages and (
                    messages[0].get("status") == "failed"
                    or any(message["role"] == "assistant" and "coordination" not in message for message in messages)
                ):
                    break
                sleep(0.02)
            else:
                pytest.fail("调度回合在成员回复前没有结束")

            dispatch = next(message["coordination"] for message in messages if "coordination" in message)
            assert dispatch["kind"] == "dispatch" and dispatch["status"] in {"queued", "delivered"}
            if text == "派发后模型报错":
                assert messages[0]["status"] == "failed" and messages[0]["has_dispatch"] is True
                assert "HTTP 503" in messages[0]["error"]
            else:
                assert "error" not in messages[0]
                assert "任务已派发" in messages[-1]["content"] and "自动" in messages[-1]["content"]
                activity_label = "等待成员回执" if text == "派发后等待回执" else "查看项目概况"
                assert activity_label in {activity["label"] for activity in messages[-1]["process"]["activities"]}
                if text == "派发后等待回执":
                    followup = send(client, origin, "补充：接口需要兼容旧数据。")
                    assert followup.status_code == 200, followup.text
        finally:
            release_stream.set()

        workspace = wait_workspace(client, "nexora", lambda state: any(
            item["status"] == "completed" for item in state["collaborations"]
        ))
        assert len(workspace["handoffs"]) == 1
        history = client.get(uri).json()["messages"]
        (report,) = [message for message in history if message.get("coordination", {}).get("kind") == "report"]
        assert report["coordination"]["handoff_id"] == dispatch["handoff_id"]
        assert report["content"] == "目标 Agent 实际提交了接口意见。"
        if text != "派发后模型报错":
            report_call = next(body for _, _, body in calls if any(
                message["role"] == "user" and message["content"].startswith("来自项目成员的 Handoff 回执")
                for message in body["messages"]
            ))
            tool_names = [
                call["function"]["name"] for message in report_call["messages"]
                for call in message.get("tool_calls", [])
            ]
            if text == "派发后等待回执":
                assert tool_names.count("wait_for_handoff_report") == 1
                assert "get_project_handoff" not in tool_names
                assert any(
                    message["role"] == "user" and message["content"].split("\n\n", 1)[0] == "补充：接口需要兼容旧数据。"
                    for message in report_call["messages"]
                )
            else:
                assert tool_names.count("get_project_handoff") == 1


def test_paused_delegation_accepts_adjustments_and_reports_after_resume(gateway, release_stream, tmp_path):
    base_url, calls = gateway
    database = tmp_path / "paused-delegation.sqlite3"
    assignment = "等待测试信号后提交接口意见。"
    adjustment = "调整：优先核对接口兼容性。"
    with open_demo(base_url, database) as client:
        origin = start_session(client, "orchestrator")
        start = client.post(f"/api/sessions/{origin}/collaborations", json={"content": "派发后等待回执"})
        assert start.status_code == 202, start.text
        state = wait_workspace(client, "nexora", lambda state: any(
            handoff["status"] == "delivered" for handoff in state["handoffs"]
        ) and any(session["id"] == origin and not session["running"] for session in state["sessions"]))
        handoff, = state["handoffs"]
        target = handoff["target_session_id"]
        target_url = f"/api/sessions/{target}"
        coordinator_url = f"/api/sessions/{origin}/messages"
        try:
            assert client.post(f"{target_url}/stop").json()["stopped"] is True
            paused = client.get("/api/workspace", params={"project_id": "nexora"}).json()
            paused_handoff, = paused["handoffs"]
            assert paused_handoff["id"] == handoff["id"]
            assert (paused_handoff["status"], paused_handoff["error"]) == ("paused", None)
            assert paused["collaborations"][0]["status"] == "running"
            with sqlite3.connect(database) as connection:
                assert connection.execute("SELECT id FROM jobs WHERE report_handoff_id = ?", (handoff["id"],)).fetchall() == []
        finally:
            release_stream.set()

    with open_demo(base_url, database) as client:
        transcript = client.get(f"{target_url}/messages").json()
        assert transcript["session"]["paused_handoff_id"] == handoff["id"]
        assert transcript["messages"][0]["status"] == "paused"
        adjusted = send(client, target, adjustment)
        assert adjusted.status_code == 200, adjusted.text
        assert adjusted.json()["session"]["paused_handoff_id"] == handoff["id"]
        assert any(message["content"] == adjustment for message in adjusted.json()["messages"])
        adjustment_prompt = calls[-1][2]["messages"][-1]["content"]
        assert adjustment in adjustment_prompt and assignment in adjustment_prompt
        assert not any(message.get("coordination", {}).get("kind") == "report"
                       for message in client.get(coordinator_url).json()["messages"])

        resume_url = f"/api/handoffs/{handoff['id']}/resume"
        assert client.post(resume_url).json() == {"resumed": True}
        assert client.post(resume_url).json() == {"resumed": False}
        finished = wait_workspace(client, "nexora", lambda state: state["collaborations"][0]["status"] == "completed")
        delivered, = finished["handoffs"]
        assert delivered["id"] == handoff["id"] and delivered["status"] == "completed"
        report, = [message for message in client.get(coordinator_url).json()["messages"]
                   if message.get("coordination", {}).get("kind") == "report"]
        assert report["coordination"]["handoff_id"] == handoff["id"]
        assert report["content"] == "目标 Agent 实际提交了接口意见。"

    resumed_inputs = next(
        [message["content"] for message in body["messages"] if message["role"] == "user"]
        for _, _, body in reversed(calls)
        if (handoff_record(body["messages"][-1]["content"]) or {}).get("message_type") == "handoff_assignment"
    )
    assert any(adjustment in prompt for prompt in resumed_inputs[:-1])


def test_orchestrator_resumes_a_persisted_todo_across_three_exact_session_dispatches(gateway, tmp_path):
    base_url, calls = gateway
    database = tmp_path / "todo-workflow.sqlite3"
    with open_demo(base_url, database) as client:
        origin = start_session(client, "orchestrator")
        first = start_session(client, "developer")
        second = start_session(client, "developer")
        response = send(client, origin, f"为双会话安排待办 {json.dumps([first, second])}")
        assert response.status_code == 200, response.text

        workspace = wait_workspace(client, "nexora", lambda state: any(
            item["status"] == "completed" for item in state["collaborations"]
        ))
        (plan,) = workspace["plans"]
        (todo,) = plan["items"]
        assert plan["session_id"] == origin and plan["revision"] == 2
        assert todo["status"] == "completed"
        receipts = workspace["handoffs"]
        assert len(receipts) == 3
        assert len({item["collaboration_id"] for item in receipts}) == 1
        assert {item["todo_id"] for item in receipts} == {todo["id"]}
        assert [item["target_session_id"] for item in receipts].count(first) == 2
        assert [item["target_session_id"] for item in receipts].count(second) == 1
        assert all(not item.get("result_artifact_id") and item["status"] == "completed" for item in receipts)

    with open_demo(base_url, database) as restarted:
        assert restarted.get("/api/workspace").json()["plans"] == [plan]
        assert send(restarted, origin, "查看待办的回执").status_code == 200
        prompt = next(item["content"] for item in reversed(calls[-1][2]["messages"]) if item["role"] == "user")
        snapshot = json.loads(prompt.split("当前调度待办\n", 1)[1].splitlines()[0])
        assert snapshot["revision"] == 2
        assert {item["target_session_id"] for item in snapshot["recent_dispatches"]} == {first, second}


def test_orchestrator_delegation_to_missing_member_waits_for_project_approval(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "approval.sqlite3", "trae-cn/deepseek-v4.1-flash") as client:
        project = client.post("/api/projects", json={"name": "交接审批", "agent_ids": ["architect"]}).json()
        origin = client.post("/api/sessions", json={
            "project_id": project["id"], "agent_id": "orchestrator",
        }).json()["id"]
        assert send(client, origin, "叫 Reviewer 检查接口").status_code == 200
        state = wait_workspace(client, project["id"], lambda snapshot: any(
            item["status"] == "needs_confirmation" for item in snapshot["handoffs"]
        ))
        handoff = state["handoffs"][0]
        assert handoff["target_session_id"] is None
        assert client.post(f"/api/handoffs/{handoff['id']}/decision", json={"approve": True}).status_code == 200
        state = wait_workspace(client, project["id"], lambda snapshot: any(
            item["status"] == "completed" for item in snapshot["collaborations"]
        ))
        assert state["handoffs"][0]["status"] == "completed"
        assert any(agent["id"] == "reviewer" for agent in state["agents"])


def enable_architect_bash(client):
    architect = next(agent for agent in client.get("/api/workspace").json()["agents"] if agent["id"] == "architect")
    patched = client.patch(
        "/api/projects/nexora/agents/architect",
        json={"tool_ids": [*architect["tool_ids"], "execute"]},
    )
    assert patched.status_code == 200, patched.text


def test_architect_can_enable_native_bash_and_activity_uses_exit_code(gateway, tmp_path):
    base_url, calls = gateway
    with open_demo(base_url, tmp_path / "bash.sqlite3") as client:
        session = start_session(client, "architect")
        assert send(client, session, "普通对话").status_code == 200
        assert "execute" not in {item["function"]["name"] for item in calls[-1][2].get("tools", [])}
        enable_architect_bash(client)
        response = send(client, session, "测试本机 Bash 执行")
        assert response.status_code == 200, response.text

        execute_tool = next(
            item for item in calls[-1][2]["tools"] if item["function"]["name"] == "execute"
        )["function"]
        description = execute_tool["description"]
        assert "bash -c" in description
        assert "全新的 shell" in description
        assert "64000" in description
        assert "缺省 120" in description
        assert "最大 600" in description

        trace = response.json()["messages"][-1]["process"]["activities"]
        bash = next(item for item in trace if item["kind"] == "tool" and item["label"] == "本机 Bash")
        assert bash["status"] == "failed"
        assert "退出码 4" in bash["detail"]

        response = send(client, session, "测试 Bash 普通输出")
        assert response.status_code == 200, response.text
        trace = response.json()["messages"][-1]["process"]["activities"]
        successful = [
            item for item in trace if item["kind"] == "tool" and item["label"] == "本机 Bash"
        ][-1]
        assert successful["status"] == "completed"
        assert "退出码 0" in successful["detail"]

        response = send(client, session, "测试 Bash 无效 timeout")
        assert response.status_code == 200, response.text
        trace = response.json()["messages"][-1]["process"]["activities"]
        invalid = [
            item for item in trace if item["kind"] == "tool" and item["label"] == "本机 Bash"
        ][-1]
        assert invalid["status"] == "failed"
        assert "timeout 最大 600 秒" in invalid["detail"]

        plugin = client.get("/api/library/plugins/execute").json()
        assert "启动全新 Bash" in plugin["description"]


@pytest.mark.parametrize("prompt", ["测试 Bash 布尔超时", "测试 Bash 字符串超时"])
def test_bash_rejects_coercible_noninteger_timeouts_before_launch(gateway, tmp_path, prompt):
    from nexora_demo.local_shell import workspace_directory

    base_url, _ = gateway
    database = tmp_path / "bash-strict-timeout.sqlite3"
    with open_demo(base_url, database) as client:
        session = start_session(client, "architect")
        enable_architect_bash(client)
        response = send(client, session, prompt)
        assert not (workspace_directory(database, "nexora") / "invalid-timeout.txt").exists()
        assert response.status_code == 200, response.text
        activities = response.json()["messages"][-1]["process"]["activities"]
        assert any(item["label"] == "本机 Bash" and item["status"] == "failed" for item in activities)


def test_model_receives_both_bash_output_tails(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "bash-long-output.sqlite3") as client:
        session = start_session(client, "architect")
        enable_architect_bash(client)
        response = send(client, session, "测试 Bash 长输出")
        assert response.status_code == 200, response.text
        assert response.json()["messages"][-1]["content"] == "已收到标准输出和标准错误的尾部。"


def test_bash_start_failure_surfaces_as_sdk_tool_error(gateway, tmp_path, monkeypatch):
    from nexora_demo.local_shell import ProjectBashBackend

    async def fail_to_start(self, command):
        raise FileNotFoundError("/private/deployment/bin/bash")

    monkeypatch.setattr(ProjectBashBackend, "_start_async_process", fail_to_start)
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "bash-start-error.sqlite3") as client:
        session = start_session(client, "architect")
        enable_architect_bash(client)
        response = send(client, session, "测试 Bash 启动失败")
        assert response.status_code == 200, response.text
        trace = response.json()["messages"][-1]["process"]["activities"]
        bash = next(item for item in trace if item["kind"] == "tool" and item["label"] == "本机 Bash")
        assert bash["status"] == "failed"
        assert "无法启动 Bash" in bash["detail"]
        assert "/private/deployment/bin/bash" not in bash["detail"]
