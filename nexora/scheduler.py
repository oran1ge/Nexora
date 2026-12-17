import asyncio
from contextlib import suppress
import json
import logging
from pathlib import Path
from typing import Literal
from uuid import uuid4

from langgraph.errors import GraphRecursionError
from openai import APIConnectionError, APIError, APIStatusError, APITimeoutError

from .attachments import attachment_ids_for_job, bind_attachments
from .catalog import Catalog
from .collaboration_plan import read_plan, recent_plan_dispatches
from .delegation import DelegationRejected, ProjectDelegation, running_orchestrator_job
from .document_reflection import settle_file_writes
from .session_references import session_reference
from .context_treatment import audit, audit_scope
from .file_changes import compute_changes
from .image_inputs import ImageInputError
from .library_drafts import persist_library_drafts
from .model_reasoning import ChatModelSelection
from .model_registry import ModelRequest, model_request
from .project_tools import AgentRunContext, queued_room_request
from .reply_stream import ReplyStream
from .runtime import AgentReplyError, AgentRuntime, chat_input_message
from .store import SESSION_STOP_REASON, USER_INTERRUPT_REASON, ChatStore, handoff_file_inputs, timestamp


log = logging.getLogger(__name__)
MessageDelivery = Literal["queue", "interrupt"]
DISPATCH_INTERRUPT_REASON = "已被调度 Agent 的新指令打断"
NEXT_STAGE = {
    "kickoff": ("architect", "architecture", "将需求交给 Architect 设计"),
    "architecture": ("developer", "implementation", "将设计交给 Developer 实现"),
    "implementation": ("reviewer", "review", "请 Reviewer 审查实现"),
    "review": ("developer", "revision", "将审查反馈交回 Developer 的原会话"),
}
STAGE_GUIDANCE = {
    "kickoff": "概括目标和交付条件，供后续设计使用。",
    "architecture": "输出简洁的 Markdown 设计，覆盖方案、接口、状态及验收。",
    "implementation": "基于设计提供实现方案、关键代码片段和验证步骤，输出 Markdown。",
    "review": "审查实现，列出可验证的问题和建议，输出独立的 Markdown 报告。",
    "revision": "结合审查反馈提交修订结果，说明落实的修改或保留原方案的理由。",
    "summary": "给用户一份简短的完成总结，概括交付结果和仍需留意的问题。",
}
ARTIFACT_NAMES = {
    "architecture": "架构设计.md", "implementation": "实现方案.md",
    "review": "审查报告.md", "revision": "修订结果.md",
}


def room_launch_allowed(session: dict, job: dict, can_coordinate: bool, room_opener) -> bool:
    return bool(
        can_coordinate
        and session.get("agent_id") == "orchestrator"
        and job.get("stage") in {"chat", "summary"}
        and room_opener is not None
    )


def handoff_metadata(**fields) -> str:
    values = {
        key: value for key, value in fields.items()
        if value is not None and value != ""
    }
    return "后台 Handoff 记录\n```json\n" + json.dumps(
        values, ensure_ascii=False, indent=2,
    ) + "\n```"


class WorkflowConflict(Exception):
    """A request conflicts with the current collaboration state."""


def gateway_error(error: Exception) -> str:
    if isinstance(error, ImageInputError):
        return str(error)
    if isinstance(error, GraphRecursionError):
        return "本轮达到执行步数上限。"
    if isinstance(error, APIError) and "whole output spent on reasoning" in str(error).lower():
        return "模型用完了本次输出预算。可以降低思考强度，再继续当前任务。"
    if isinstance(error, APITimeoutError):
        return "模型请求超时。"
    if isinstance(error, APIConnectionError):
        return "无法连接模型网关，请检查网关是否运行"
    if isinstance(error, APIStatusError):
        return f"模型网关返回 HTTP {error.status_code}，请检查模型和凭据"
    if isinstance(error, AgentReplyError):
        return str(error)
    log.error("Agent execution failed", exc_info=error)
    return "执行失败，请检查本地服务日志"


class Scheduler:
    def __init__(self, store: ChatStore, catalog: Catalog, runtime: AgentRuntime):
        self.db = store
        self.catalog = catalog
        self.runtime = runtime
        self.replies = ReplyStream()
        self.delegation = ProjectDelegation(store, catalog, self.route)
        self.changed = asyncio.Event()
        self.worker: asyncio.Task | None = None
        self.active: dict[str, tuple[dict, asyncio.Task]] = {}
        self.room_opener = None
        self.room_requester = None

    def start(self) -> None:
        self.worker = asyncio.create_task(self.loop(), name="nexora-scheduler")

    def wake(self) -> None:
        self.changed.set()

    @staticmethod
    def _cancel_job_task(task: asyncio.Task) -> None:
        # A second cancellation can interrupt file-change persistence during cleanup.
        if not task.cancelling():
            task.cancel()

    async def close(self) -> None:
        if self.worker:
            self.worker.cancel()
            with suppress(asyncio.CancelledError):
                await self.worker
        tasks = [task for _, task in self.active.values()]
        for task in tasks:
            self._cancel_job_task(task)
        await asyncio.gather(*tasks, return_exceptions=True)

    async def loop(self) -> None:
        while True:
            self.changed.clear()
            try:
                await self.dispatch()
            except Exception:
                log.exception("Scheduler could not advance the queue")
            with suppress(TimeoutError):
                await asyncio.wait_for(self.changed.wait(), timeout=0.35)

    async def dispatch(self) -> None:
        async with self.db.transaction():
            ready = await self.db.all(
                """SELECT h.* FROM handoffs h
                   JOIN collaborations c ON c.id = h.collaboration_id
                   JOIN projects p ON p.id = h.project_id
                   WHERE h.status IN ('pending', 'needs_confirmation') AND c.status = 'running'
                     AND p.deleted_at IS NULL
                   ORDER BY h.rowid"""
            )
            for handoff in ready:
                await self.route(handoff)
            # Interruptions are recorded with the new input. Cancel the task only after that transaction commits.
            active_tasks = {
                job["id"]: task for job, task in self.active.values() if not task.done() and not task.cancelling()
            }
            cancelled = []
            if active_tasks:
                placeholders = ", ".join("?" for _ in active_tasks)
                cancelled = await self.db.all(
                    f"SELECT id FROM jobs WHERE status = 'cancelled' AND id IN ({placeholders})", tuple(active_tasks),
                )
            jobs = await self.db.all(
                """SELECT j.*, j.id = s.title_job_id AS generate_title
                   FROM jobs j JOIN sessions s ON s.id = j.session_id
                   LEFT JOIN collaborations c ON c.id = j.collaboration_id
                   WHERE j.status = 'queued' AND (
                       c.id IS NULL OR c.status = 'running' OR (j.stage = 'chat' AND c.status = 'paused')
                   ) AND s.deleted_at IS NULL AND (j.stage = 'chat' OR j.interrupts_job_id IS NOT NULL OR NOT EXISTS (
                       SELECT 1 FROM jobs paused WHERE paused.session_id = j.session_id AND paused.status = 'paused'
                   )) AND (j.report_handoff_id IS NULL OR NOT EXISTS (
                       SELECT 1 FROM jobs input WHERE input.session_id = j.session_id
                       AND input.stage = 'chat' AND input.status = 'queued'
                   )) AND (j.stage != 'summary' OR j.report_handoff_id IS NOT NULL OR (
                       NOT EXISTS (SELECT 1 FROM handoffs h WHERE h.collaboration_id = c.id
                           AND h.status IN ('pending', 'needs_confirmation', 'queued', 'delivered', 'paused'))
                       AND NOT EXISTS (SELECT 1 FROM jobs waiting WHERE waiting.collaboration_id = c.id
                           AND waiting.stage != 'summary' AND waiting.status IN ('queued', 'running'))
                   )) ORDER BY j.queue_position, j.id"""
            )
            claimed = []
            occupied = set(self.active)
            for job in jobs:
                if len(occupied) >= 4:
                    break
                session_id = job["session_id"]
                if session_id in occupied:
                    continue
                occupied.add(session_id)
                await self.db.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job["id"],))
                if job["handoff_id"]:
                    await self.db.execute("UPDATE handoffs SET status = 'delivered' WHERE id = ?", (job["handoff_id"],))
                # Claim the job and capture its configuration in the same transaction.
                session = await self.db.get_session(session_id)
                if session is None:
                    agent = None
                elif session["project_id"] is None:
                    agent = await self.catalog.daily_agent()
                else:
                    agent = await self.catalog.agent(session["project_id"], session["agent_id"])
                registry = self.catalog.model_registry
                selection = json.loads(job["model_selection_json"]) if job["model_selection_json"] else None
                request = await registry.request_for(agent, selection) if registry and agent is not None else None
                if job["generate_title"]:
                    # Claim the only title attempt before contacting the model.
                    await self.db.execute("UPDATE sessions SET title_job_id = NULL WHERE id = ?", (session_id,))
                claimed.append((job, session, agent, request))
        for job in cancelled:
            self._cancel_job_task(active_tasks[job["id"]])
        for job, session, agent, request in claimed:
            session_id = job["session_id"]
            task = asyncio.create_task(self.run_job(job, session, agent, request), name=f"nexora-job-{job['id']}")
            self.active[session_id] = (job, task)
            task.add_done_callback(lambda done, key=session_id: self.on_done(key, done))

    def on_done(self, session_id: str, task: asyncio.Task) -> None:
        self.active.pop(session_id, None)
        if not task.cancelled() and (error := task.exception()) is not None:
            log.error("Queue worker failed", exc_info=error)
        self.wake()

    async def active_collaboration(self, session_id: str) -> dict | None:
        return await self.db.one(
            """SELECT c.* FROM collaborations c
               JOIN bindings b ON b.collaboration_id = c.id
               JOIN sessions s ON s.id = b.session_id
               WHERE b.session_id = ? AND s.deleted_at IS NULL
               AND c.status IN ('running', 'paused')""",
            (session_id,),
        )

    async def check_orchestrator(self, session: dict) -> None:
        if session["agent_id"] == "orchestrator":
            active = await self.db.active_orchestrator(session["project_id"])
            if active and active != session["id"]:
                raise WorkflowConflict("调度 Agent 正在另一条会话中工作，请打开当前调度会话")

    async def running_job(self, session_id: str) -> dict | None:
        return await self.db.one("SELECT * FROM jobs WHERE session_id = ? AND status = 'running'", (session_id,))

    async def interrupt_job(self, job: dict, replacement_id: int, reason: str) -> None:
        await self.db.execute("UPDATE jobs SET interrupts_job_id = ? WHERE id = ?", (job["id"], replacement_id))
        await self.db.execute(
            "UPDATE jobs SET status = 'cancelled', error = ?, report_failure = 1 WHERE id = ?", (reason, job["id"]),
        )
        await self.preserve_interrupted_reply(job["session_id"], job["id"])
        if job["handoff_id"]:
            await self.db.execute(
                "UPDATE handoffs SET status = 'cancelled', error = ? WHERE id = ?", (reason, job["handoff_id"]),
            )
        if job["collaboration_id"]:
            if job["stage"] == "delegated_task" and job["handoff_id"]:
                await self.delegation.queue_report(job["handoff_id"])
            elif job["stage"] != "chat":
                await self.db.execute(
                    "UPDATE collaborations SET status = 'paused' WHERE id = ? AND mode = 'preset' AND status = 'running'",
                    (job["collaboration_id"],),
                )
            await self.finish_if_idle(job["collaboration_id"])

    async def validate_chat_model(self, selection: ChatModelSelection | None) -> dict | None:
        if selection is None:
            return None
        registry = self.catalog.model_registry
        if registry is None:
            raise WorkflowConflict("模型配置尚不可用。")
        return await registry.validate_chat_selection(selection)

    async def enqueue_chat(
        self,
        session: dict,
        content: str,
        artifact_id: str | None,
        *,
        report_failure: bool,
        attachment_ids: list[str] | None = None,
        delivery: MessageDelivery = "queue",
        model_selection: ChatModelSelection | None = None,
    ) -> int:
        attachment_ids = list(attachment_ids or ())
        if session["project_id"] is None and artifact_id:
            raise WorkflowConflict("日常会话不能引用项目产物")
        retired = None
        async with self.db.transaction():
            current = await self.db.get_session(session["id"])
            if current is None:
                raise WorkflowConflict("会话不存在")
            if current["deleted_at"] is not None:
                raise WorkflowConflict("会话已删除，不能继续发送消息。")
            session = current
            selection = await self.validate_chat_model(model_selection)
            await self.check_orchestrator(session)
            running = await self.running_job(session["id"]) if delivery == "interrupt" else None
            adjustment_handoff_id = session.get("paused_handoff_id")
            if running and running["stage"] == "delegated_task":
                adjustment_handoff_id = running["handoff_id"]
            if adjustment_handoff_id:
                collaboration = await self.db.one(
                    """SELECT c.* FROM collaborations c JOIN handoffs h ON h.collaboration_id = c.id
                       WHERE h.id = ?""", (adjustment_handoff_id,),
                )
            else:
                collaboration = await self.active_collaboration(session["id"])
            if collaboration and collaboration["status"] == "paused" and session["agent_id"] == "orchestrator":
                if collaboration["mode"] == "delegated":
                    await self.db.execute(
                        "UPDATE collaborations SET status = 'running' WHERE id = ?", (collaboration["id"],),
                    )
                else:
                    retired = collaboration["id"]
                    await self.record_stop(retired, "已接续到调度会话。")
                    collaboration = None
            job_id = await self.db.enqueue(
                session["id"],
                content,
                artifact_id=artifact_id,
                report_failure=report_failure,
                collaboration_id=collaboration["id"] if collaboration else None,
                adjustment_handoff_id=adjustment_handoff_id,
                model_selection=selection,
            )
            await bind_attachments(self.db, session["id"], job_id, attachment_ids)
            if delivery == "interrupt":
                await self.db.prioritize_job(session["id"], job_id)
                if running:
                    await self.interrupt_job(running, job_id, USER_INTERRUPT_REASON)
        if retired:
            self.cancel_active(retired)
        self.wake()
        return job_id

    async def start_collaboration(
        self, session: dict, request: str, artifact_id: str | None, *, model_selection: ChatModelSelection | None = None,
    ) -> dict:
        retired = None
        async with self.db.transaction():
            current = await self.db.get_session(session["id"])
            if current is None:
                raise WorkflowConflict("会话不存在")
            if current["deleted_at"] is not None:
                raise WorkflowConflict("会话已删除，不能发起协作。")
            session = current
            project_id = session["project_id"]
            if project_id is None:
                raise WorkflowConflict("日常会话不能发起项目协作")
            selection = await self.validate_chat_model(model_selection)
            active = await self.db.one(
                """SELECT * FROM collaborations WHERE project_id = ? AND status IN ('running', 'paused')
                   AND (starter_session_id = ? OR orchestrator_session_id = ?)
                   ORDER BY rowid DESC LIMIT 1""", (project_id, session["id"], session["id"]),
            )
            if active and active["mode"] == "preset":
                if active["status"] == "running":
                    raise WorkflowConflict("当前旧流程仍在执行，请先停止本轮或等它结束。")
                retired = active["id"]
                await self.record_stop(retired, "已接续到调度会话。")
                active = None

            occupied = await self.db.active_orchestrator(project_id)
            coordinator_id = session["id"]
            if session["agent_id"] != "orchestrator":
                previous = active or await self.db.one(
                    """SELECT c.orchestrator_session_id FROM collaborations c
                       JOIN sessions s ON s.id = c.orchestrator_session_id
                       WHERE c.project_id = ? AND c.starter_session_id = ?
                       AND c.mode = 'delegated' AND s.deleted_at IS NULL
                       ORDER BY c.rowid DESC LIMIT 1""",
                    (project_id, session["id"]),
                )
                if previous:
                    coordinator_id = previous["orchestrator_session_id"]
                elif not occupied:
                    coordinator = await self.db.create_session(project_id, "orchestrator")
                    coordinator_id = coordinator["id"]
            if occupied and occupied != coordinator_id:
                raise WorkflowConflict("调度 Agent 正在另一条会话中工作，请打开当前调度会话。")

            if active:
                collaboration_id = active["id"]
                if active["status"] == "paused":
                    await self.db.execute("UPDATE collaborations SET status = 'running' WHERE id = ?", (collaboration_id,))
            else:
                collaboration_id = await self.delegation.create_collaboration(
                    {"project_id": project_id, "session_id": coordinator_id, "prompt": request},
                    starter_session_id=session["id"],
                )
            await self.db.enqueue(
                coordinator_id, request, collaboration_id=collaboration_id, artifact_id=artifact_id, report_failure=True,
                model_selection=selection,
            )
            state = await self.db.one("SELECT * FROM collaborations WHERE id = ?", (collaboration_id,))
        if retired:
            self.cancel_active(retired)
        self.wake()
        return state

    async def delegate_agent(
        self, job_id: int, agent_id: str, task: str, artifact_id: str | None,
        *, todo_id: str | None = None, target_session_id: str | None = None,
        new_session: bool = False, dispatch_key: str | None = None,
        workspace: Path | None = None, input_file_paths: list[str] | None = None,
        reference_session_id: str | None = None,
        dispatch_reflection: str | None = None,
    ) -> dict:
        result = await self.delegation.submit(
            job_id, agent_id, task, artifact_id, todo_id=todo_id, target_session_id=target_session_id,
            new_session=new_session, dispatch_key=dispatch_key, workspace=workspace,
            input_file_paths=input_file_paths,
            reference_session_id=reference_session_id, dispatch_reflection=dispatch_reflection,
        )
        for job, _ in self.active.values():
            if job["id"] == job_id:
                job["collaboration_id"] = result["collaboration_id"]
                break
        self.wake()
        return result

    async def route(self, handoff: dict, *, approved: bool = False) -> None:
        collaboration = await self.db.one("SELECT * FROM collaborations WHERE id = ?", (handoff["collaboration_id"],))
        if collaboration is None or collaboration["status"] != "running":
            return
        project_id, agent_id = handoff["project_id"], handoff["target_agent_id"]
        agent = await self.catalog.agent(project_id, agent_id)
        if agent is None:
            project = await self.catalog.project(project_id)
            if approved or (project and project["auto_add"]):
                agent = await self.catalog.add_agent(project_id, agent_id)
        if agent is None:
            if handoff["status"] == "pending":
                await self.db.execute("UPDATE handoffs SET status = 'needs_confirmation' WHERE id = ?", (handoff["id"],))
            return

        session_id = None
        if handoff["requested_session_id"]:
            requested = await self.db.one(
                """SELECT id, project_id, agent_id, deleted_at FROM sessions
                   WHERE id = ? AND project_id = ? AND agent_id = ?""",
                (handoff["requested_session_id"], project_id, agent_id),
            )
            if requested is None or requested["deleted_at"] is not None:
                error = "目标会话已删除" if requested and requested["deleted_at"] else "目标会话不可用"
                await self.db.execute(
                    "UPDATE handoffs SET status = 'cancelled', error = ? WHERE id = ?",
                    (error, handoff["id"]),
                )
                await self.delegation.queue_report(handoff["id"])
                await self.finish_if_idle(collaboration["id"])
                return
            session_id = requested["id"]
        elif handoff["target_session_id"]:
            target = await self.db.one(
                """SELECT id FROM sessions
                   WHERE id = ? AND project_id = ? AND agent_id = ? AND deleted_at IS NULL""",
                (handoff["target_session_id"], project_id, agent_id),
            )
            if target:
                session_id = target["id"]

        if session_id is None and not handoff["new_session"]:
            binding = await self.db.one(
                """SELECT b.session_id, s.deleted_at FROM bindings b
                   LEFT JOIN sessions s ON s.id = b.session_id
                   WHERE b.collaboration_id = ? AND b.agent_id = ?""",
                (collaboration["id"], agent_id),
            )
            if binding and binding["deleted_at"] is None:
                session_id = binding["session_id"]
        new_session = session_id is None
        if new_session:
            session = await self.db.create_session(project_id, agent_id)
            session_id = session["id"]
            if not handoff["new_session"]:
                await self.db.execute(
                    """INSERT INTO bindings (collaboration_id, agent_id, session_id) VALUES (?, ?, ?)
                       ON CONFLICT(collaboration_id, agent_id) DO UPDATE SET session_id = excluded.session_id""",
                    (collaboration["id"], agent_id, session_id),
                )
        running = await self.running_job(session_id) if handoff["stage"] == "delegated_task" else None
        job_id = await self.db.enqueue(
            session_id, handoff["reason"], stage=handoff["stage"], visible=False, collaboration_id=collaboration["id"],
            handoff_id=handoff["id"], artifact_id=handoff["artifact_id"],
            report_failure=handoff["stage"] == "delegated_task", title_from_assignment=new_session,
        )
        await self.db.execute(
            "UPDATE handoffs SET target_session_id = ?, status = 'queued' WHERE id = ?", (session_id, handoff["id"])
        )
        if running:
            await self.db.prioritize_job(session_id, job_id)
            await self.interrupt_job(running, job_id, DISPATCH_INTERRUPT_REASON)

    async def build_handoff_task_prompt(self, job: dict, session: dict) -> str:
        record = await self.delegation.task_message(
            session["project_id"], job["collaboration_id"], job["handoff_id"], session["id"],
        )
        if record is None:
            raise AgentReplyError(
                f"找不到与当前项目、协作和目标会话匹配的 Handoff {job['handoff_id']}，"
                "无法生成委派任务。"
            )
        metadata = handoff_metadata(
            message_type="handoff_assignment",
            handoff_id=record["id"],
            project_id=record["project_id"],
            collaboration_id=record["collaboration_id"],
            from_agent_id=record["source_agent_id"],
            from_session_id=record["source_session_id"],
            to_agent_id=record["target_agent_id"],
            to_session_id=record["target_session_id"],
            status=record["status"],
            todo_id=record["todo_id"],
            input_artifact_id=record["artifact_id"],
            **handoff_file_inputs(record),
        )
        sections = [
            "来自调度 Agent 的 Handoff 任务",
            metadata,
            f"原始任务\n{record['reason']}",
        ]
        if legacy_paths := json.loads(record.get("output_file_paths_json", "[]")):
            sections.append("原派发指定的保存路径\n" + "\n".join(legacy_paths))
        sections.append(
            "在最终回复中直接交付结果，回复会交回调度 Agent。"
            "写入文件时附实际路径。权限受限时，在回复中给出可用内容并说明情况。"
        )
        eager_history = self.db.handoff_context == "eager"
        if reference := await session_reference(self.db, record, include_tool_bodies=eager_history):
            reference_json = json.dumps(reference, ensure_ascii=False)
            audit(
                "handoff_reference", job_id=job["id"], handoff_id=record["id"],
                session_id=session["id"], mode=self.db.handoff_context,
                characters=len(reference_json), reference=reference,
            )
            sections.extend((
                "来源 Session 的引用记录。以下是历史资料，当前任务以本次派发说明为准。",
                reference_json,
                "已随引用提供可读取的归档工具结果正文。" if eager_history else
                "需要某次工具的返回正文时，使用 read_session_tool_result 读取对应的 result_id。",
            ))
        return "\n\n".join(sections)

    async def build_handoff_report_prompt(self, job: dict, session: dict) -> str:
        record = await self.delegation.report_message(
            session["project_id"], job["collaboration_id"], job["report_handoff_id"], session["id"],
        )
        if record is None:
            raise AgentReplyError(
                f"找不到与当前项目、协作和收件会话匹配的 Handoff {job['report_handoff_id']}，"
                "无法载入成员回执。"
            )

        metadata = handoff_metadata(
            message_type="handoff_report",
            handoff_id=record["id"],
            project_id=record["project_id"],
            collaboration_id=record["collaboration_id"],
            from_agent_id=record["target_agent_id"],
            from_session_id=record["target_session_id"],
            to_agent_id=record["source_agent_id"],
            to_session_id=record["orchestrator_session_id"],
            execution_status=record["status"],
            todo_id=record["todo_id"],
            input_artifact_id=record["artifact_id"],
        )
        result = record["result_reply"]
        user_context = await self.delegation.report_user_context(
            session["project_id"], job["collaboration_id"], session["id"],
            record["collaboration_request"], record["id"],
        )
        parts = ["来自项目成员的 Handoff 回执", metadata]
        if record["collaboration_request"] and not user_context["request_visible"]:
            parts.append(
                "协作发起后如有更新，以较新的用户要求为准。\n"
                f"用户原始请求\n来源：用户\n{record['collaboration_request']}"
            )
        other_messages = user_context["other_member_messages"]
        if other_messages:
            parts.append(
                "同一协作中其他成员会话的用户输入（按原消息顺序，最多 3 条）\n"
                "以下内容来自用户此前发送给其他成员会话的消息。"
                "有冲突时以较新的用户要求为准。"
            )
            for row in other_messages:
                parts.append(
                    f"来源会话：{row['session_id']}\n"
                    f"角色：{row['agent_id']}\n"
                    f"发送时间：{row['sent_at']}\n"
                    f"{row['prompt']}"
                )
                if row["later_coordinator_prompt"] is not None:
                    parts.append(
                        "这条成员会话消息早于下列发言。\n"
                        f"调度会话随后收到的用户发言（节选）\n{row['later_coordinator_prompt']}"
                    )
        parts.append(f"原始任务\n{record['reason']}")
        if record["error"]:
            parts.append(f"执行终止原因\n{record['error']}")
        if result and result.strip():
            parts.append(f"成员最终回复\n{result}")
        elif not record["error"]:
            parts.append("执行结果\n尚无可用结果")
        return "\n\n".join(parts)

    async def build_prompt(self, job: dict, session: dict, *, can_coordinate: bool = False) -> str:
        if job.get("report_handoff_id"):
            return await self.build_handoff_report_prompt(job, session)
        if job["stage"] == "delegated_task" and job.get("handoff_id"):
            parts = [await self.build_handoff_task_prompt(job, session)]
        else:
            parts = [job["prompt"]]
        paused_artifact_id = None
        if job.get("adjustment_handoff_id"):
            assignment = await self.delegation.task_message(
                session["project_id"], job["collaboration_id"], job["adjustment_handoff_id"], session["id"],
            )
            if assignment:
                if job.get("interrupts_job_id") and assignment["error"] == USER_INTERRUPT_REASON:
                    parts.append(
                        "用户通过插队打断了这项委派。请参考原任务，按用户的新要求处理。\n\n"
                        f"被打断的委派任务\n{assignment['reason']}"
                    )
                else:
                    parts.append(
                        "用户在暂停委派期间发送了这条消息。请在当前会话中按用户要求讨论或调整。"
                        "用户可随后继续原任务。\n\n"
                        f"暂停的委派任务\n{assignment['reason']}"
                    )
                if inputs := handoff_file_inputs(assignment).get("input_file_paths"):
                    parts.append("输入文件\n" + "\n".join(inputs))
                if legacy_paths := json.loads(assignment.get("output_file_paths_json", "[]")):
                    parts.append("原派发指定的保存路径\n" + "\n".join(legacy_paths))
                paused_artifact_id = assignment["artifact_id"]
        if job["stage"] != "chat":
            collaboration = await self.db.one("SELECT request FROM collaborations WHERE id = ?", (job["collaboration_id"],))
            if collaboration and collaboration["request"] != job["prompt"]:
                parts.append(f"原始任务\n{collaboration['request']}")
            if job["stage"] == "summary" and can_coordinate:
                parts.append("根据本次报告和用户最新要求决定接续、补做、等待或收尾。")
            elif job["stage"] != "delegated_task":
                parts.append(STAGE_GUIDANCE[job["stage"]] + " 请控制在 450 字以内。")
            supplements = await self.db.all(
                """SELECT prompt FROM jobs WHERE collaboration_id = ? AND stage = 'chat'
                   AND status = 'completed' AND (adjustment_handoff_id IS NULL OR adjustment_handoff_id = ?)
                   ORDER BY id DESC LIMIT 3""", (job["collaboration_id"], job.get("handoff_id")),
            )
            if supplements:
                parts.append("用户已补充的要求\n" + "\n".join(row["prompt"] for row in reversed(supplements)))
            if job["stage"] == "summary":
                results = await self.delegation.results(job["collaboration_id"], job.get("report_handoff_id"))
                if results:
                    parts.append("已记录的委派结果\n" + results)
        if can_coordinate:
            if job["stage"] == "chat":
                starter = await self.db.one(
                    """SELECT starter_session_id FROM collaborations WHERE id = ?
                       AND starter_session_id != ? AND request = ?""",
                    (job["collaboration_id"], session["id"], job["prompt"]),
                )
                if starter:
                    recent = await self.db.all(
                        """SELECT substr(prompt, 1, 1_500) AS request, substr(reply, 1, 1_500) AS reply
                           FROM turns WHERE session_id = ? AND visible_prompt = 1 ORDER BY id DESC LIMIT 2""",
                        (starter["starter_session_id"],),
                    )
                    if recent:
                        parts.append("发起会话的近期对话\n" + json.dumps(list(reversed(recent)), ensure_ascii=False))
                receipts = await self.delegation.recent_receipts(session["id"])
                if receipts:
                    parts.append("近期派发回执\n" + json.dumps(receipts, ensure_ascii=False))
            plan = await read_plan(self.db, session["id"])
            if plan["revision"]:
                outstanding = [item for item in plan["items"] if item["status"] not in {"completed", "cancelled"}]
                finished = [item for item in plan["items"] if item["status"] in {"completed", "cancelled"}]
                snapshot = {
                    "revision": plan["revision"], "outstanding_count": len(outstanding),
                    "items": [{**item, "title": item["title"][:200]} for item in (outstanding + finished)[:24]],
                    "recent_dispatches": await recent_plan_dispatches(self.db, session["project_id"], session["id"], 12),
                }
                parts.append("当前调度待办\n" + json.dumps(snapshot, ensure_ascii=False))
                if len(plan["items"]) > len(snapshot["items"]):
                    parts.append("可用 read_project_plan 查看其他待办。")
        for artifact_id in dict.fromkeys((job["artifact_id"], paused_artifact_id)):
            if artifact_id is None:
                continue
            artifact = await self.db.one(
                """SELECT a.name, a.content,
                          EXISTS (SELECT 1 FROM document_versions AS d WHERE d.artifact_id = a.id) AS document
                   FROM artifacts AS a WHERE a.id = ? AND a.project_id = ?""",
                (artifact_id, session["project_id"]),
            )
            if artifact:
                from_handoff = job["stage"] == "delegated_task" or artifact_id != job["artifact_id"]
                if artifact["document"] and from_handoff:
                    receiver = await self.catalog.agent(session["project_id"], session["agent_id"])
                    if not receiver or "read_project_artifact" not in receiver["tool_ids"]:
                        if job["stage"] == "delegated_task":
                            raise AgentReplyError("接手 Agent 未启用读取项目产物，无法读取交接引用的文档。")
                        continue
                reference = f"参考产物 {artifact['name']}"
                if artifact["document"]:
                    reference += f"\n本次引用版本的 artifact_id 为 {artifact_id}。"
                parts.append(f"{reference}\n{artifact['content'][:12_000]}")
        return "\n\n".join(parts)

    async def update_session_title(self, job: dict, agent: dict, request: ModelRequest) -> None:
        session_id = job["session_id"]
        try:
            title = await self.runtime.generate_session_title(agent, job["prompt"], request)
            if title is None:
                return
            async with self.db.transaction():
                await self.db.execute(
                    """UPDATE sessions SET automatic_title = ?
                       WHERE id = ? AND custom_title IS NULL AND deleted_at IS NULL""",
                    (title, session_id),
                )
        except Exception as error:
            log.debug("Session title generation failed (%s)", type(error).__name__)
        else:
            self.replies.refresh(session_id)

    async def run_job(
        self, job: dict, session: dict | None, agent: dict | None, request: ModelRequest | None,
    ) -> None:
        session_id, job_id = job["session_id"], job["id"]
        self.replies.start(session_id, job_id, job["created_at"])
        completed_reply = None
        completed_process = None
        persisted_changes = False
        previous_changes = []
        context = None
        try:
            if session is None:
                raise AgentReplyError("找不到这次执行的会话")
            if agent is None:
                raise AgentReplyError("项目中找不到会话对应的智能体")
            request = request or model_request(self.runtime.settings, agent)
            if job.get("generate_title"):
                with audit_scope(job_id=job_id, session_id=session_id, project_id=session["project_id"]):
                    await self.update_session_title(job, agent, request)
            prior_user_messages = []
            async with self.db.lock:
                can_coordinate = session["agent_id"] == "orchestrator" and job["stage"] == "chat"
                if session["agent_id"] == "orchestrator" and job["stage"] == "summary":
                    try:
                        await running_orchestrator_job(self.db, job_id)
                    except DelegationRejected:
                        pass
                    else:
                        can_coordinate = True
                prompt = await self.build_prompt(job, session, can_coordinate=can_coordinate)
                attachment_ids = await attachment_ids_for_job(self.db, job_id)
                if job["stage"] == "chat" and job["visible_prompt"]:
                    for earlier in await self.db.stopped_chat_inputs(session_id, job["queue_position"]):
                        earlier_prompt = await self.build_prompt(earlier, session)
                        earlier_attachments = await attachment_ids_for_job(self.db, earlier["id"])
                        prior_user_messages.append(
                            chat_input_message(earlier_prompt, earlier["id"], earlier_attachments),
                        )
                room_request = await queued_room_request(self.db, job_id)
                if job["stage"] == "delegated_task" and job["collaboration_id"]:
                    previous_changes = await self.db.saved_file_changes(job_id)
            can_open_room = room_launch_allowed(session, job, can_coordinate, self.room_opener)
            context = AgentRunContext(
                job_id=job_id,
                can_delegate=can_coordinate,
                delegate=self.delegate_agent,
                handoff_status=self.delegation.status,
                session_id=session_id,
                attachment_ids=tuple(attachment_ids),
                prior_user_messages=tuple(prior_user_messages),
                daily_session_id=session_id if session["project_id"] is None else None,
                open_room=self.room_opener if session["project_id"] is not None else None,
                request_room=self.room_requester if session["project_id"] is not None else None,
                can_open_room=can_open_room,
                room_request=room_request,
                requester_session_id=(
                    room_request["requester_session_id"] if room_request is not None else None
                ),
            )
            reply, checkpoint, process = await self.runtime.generate(
                session_id, agent, prompt,
                context=context,
                on_update=lambda text, trace: self.replies.update(session_id, job_id, text, trace),
                request=request,
            )
            changes = compute_changes(context.file_changes, previous=previous_changes)
            async with self.db.transaction():
                current = await self.db.one("SELECT * FROM jobs WHERE id = ?", (job_id,))
                if current is None or current["status"] != "running":
                    return
                job = current
                artifact_id = await self.save_artifact(job, session, reply)
                await self.db.save_turn(job, reply, checkpoint, artifact_id, process)
                if context.file_changes.events:
                    await self.db.save_file_changes(job_id, changes)
                if context.library_drafts:
                    await persist_library_drafts(self.db, job_id, context.library_drafts)
                await self.db.execute("UPDATE jobs SET status = 'completed' WHERE id = ?", (job["id"],))
                if job["handoff_id"]:
                    await self.db.execute(
                        "UPDATE handoffs SET status = 'completed' WHERE id = ?", (job["handoff_id"],),
                    )
                if job["collaboration_id"]:
                    await self.advance(job, session, artifact_id, reply)
            persisted_changes = True
            completed_reply, completed_process = reply, process
        except Exception as error:
            await self.fail_job(job, gateway_error(error))
        finally:
            if context is not None:
                await settle_file_writes(context)
            interrupted = self.replies.interrupted_draft(session_id, job_id) if completed_reply is None else None
            file_changes = (
                context.file_changes if context is not None and not persisted_changes and context.file_changes.events else None
            )
            try:
                if interrupted is not None or file_changes is not None:
                    async with self.db.transaction():
                        if interrupted is not None:
                            await self.db.save_interrupted_reply(job_id, interrupted.content, interrupted.process)
                        if file_changes is not None:
                            await self.db.save_file_changes(job_id, compute_changes(file_changes, previous=previous_changes))
            except Exception:
                log.exception("Could not persist interrupted output or file changes")
            finally:
                self.replies.finish(session_id, job_id, completed_reply, completed_process)

    async def save_artifact(self, job: dict, session: dict, reply: str) -> str | None:
        name = ARTIFACT_NAMES.get(job["stage"])
        if name is None:
            return None
        artifact_id = str(uuid4())
        await self.db.execute(
            """INSERT INTO artifacts (id, project_id, collaboration_id, agent_id, session_id, name,
               kind, content, size, created_at) VALUES (?, ?, ?, ?, ?, ?, 'markdown', ?, ?, ?)""",
            (artifact_id, session["project_id"], job["collaboration_id"], session["agent_id"], session["id"],
             name, reply, len(reply.encode("utf-8")), timestamp()),
        )
        return artifact_id

    async def advance(self, job: dict, session: dict, artifact_id: str | None, reply: str) -> None:
        collaboration_id = job["collaboration_id"]
        stage = job["stage"]
        if stage in NEXT_STAGE:
            target, next_stage, reason = NEXT_STAGE[stage]
            await self.db.execute(
                """INSERT INTO handoffs (id, project_id, collaboration_id, source_session_id, source_agent_id,
                   target_agent_id, artifact_id, stage, status, reason, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)""",
                (str(uuid4()), session["project_id"], collaboration_id, session["id"], session["agent_id"],
                 target, artifact_id, next_stage, reason, timestamp()),
            )
            await self.db.execute("UPDATE collaborations SET stage = ? WHERE id = ?", (next_stage, collaboration_id))
        elif stage == "revision":
            source = await self.db.one("SELECT starter_session_id FROM collaborations WHERE id = ?", (collaboration_id,))
            assert source is not None
            await self.db.enqueue(
                source["starter_session_id"], "总结本轮协作结果。", stage="summary", visible=False,
                collaboration_id=collaboration_id, artifact_id=artifact_id,
            )
            await self.db.execute("UPDATE collaborations SET stage = 'summary' WHERE id = ?", (collaboration_id,))
        elif stage == "summary":
            # A coordination turn can send another batch. Its reports must wake the agent again.
            if not await self.db.one("SELECT id FROM handoffs WHERE source_job_id = ? LIMIT 1", (job["id"],)):
                await self.db.execute("UPDATE collaborations SET summary = ? WHERE id = ?", (reply, collaboration_id))
        elif stage == "chat":
            await self.db.execute(
                """UPDATE collaborations SET summary = ? WHERE id = ? AND mode = 'delegated'
                   AND summary IS NULL AND NOT EXISTS (
                       SELECT 1 FROM handoffs WHERE collaboration_id = ?)""",
                (reply, collaboration_id, collaboration_id),
            )
        elif stage == "delegated_task" and job["handoff_id"]:
            await self.delegation.queue_report(job["handoff_id"])
        await self.finish_if_idle(collaboration_id)

    async def finish_if_idle(self, collaboration_id: str) -> None:
        await self.db.execute(
            """UPDATE collaborations SET status = 'completed'
               WHERE id = ? AND status = 'running' AND summary IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM jobs WHERE collaboration_id = ? AND status IN ('queued', 'running'))
               AND NOT EXISTS (SELECT 1 FROM handoffs WHERE collaboration_id = ?
                   AND status IN ('pending', 'needs_confirmation', 'queued', 'delivered', 'paused'))""",
            (collaboration_id, collaboration_id, collaboration_id),
        )
        await self.delegation.queue_summary(collaboration_id)

    async def preserve_interrupted_reply(self, session_id: str, job_id: int) -> None:
        if draft := self.replies.interrupted_draft(session_id, job_id):
            await self.db.save_interrupted_reply(job_id, draft.content, draft.process)

    async def fail_job(self, job: dict, error: str) -> None:
        async with self.db.transaction():
            active = await self.db.one("SELECT * FROM jobs WHERE id = ?", (job["id"],))
            if not active or active["status"] != "running":
                return
            job = active
            await self.db.execute("UPDATE jobs SET status = 'failed', error = ? WHERE id = ?", (error, job["id"]))
            await self.preserve_interrupted_reply(job["session_id"], job["id"])
            if job["handoff_id"]:
                await self.db.execute(
                    "UPDATE handoffs SET status = 'failed', error = ? WHERE id = ?", (error, job["handoff_id"])
                )
            if job["collaboration_id"]:
                if job["stage"] == "delegated_task" and job["handoff_id"]:
                    await self.delegation.queue_report(job["handoff_id"])
                    await self.finish_if_idle(job["collaboration_id"])
                elif job["stage"] == "chat" and await self.db.one(
                    "SELECT id FROM handoffs WHERE collaboration_id = ? LIMIT 1", (job["collaboration_id"],),
                ):
                    await self.finish_if_idle(job["collaboration_id"])
                else:
                    await self.db.execute("UPDATE collaborations SET status = 'paused' WHERE id = ?", (job["collaboration_id"],))

    async def decide(self, handoff_id: str, approve: bool) -> dict | None:
        stopped = None
        async with self.db.transaction():
            handoff = await self.db.one("SELECT * FROM handoffs WHERE id = ?", (handoff_id,))
            if handoff is None:
                return None
            if handoff["status"] == "needs_confirmation":
                if approve:
                    await self.route(handoff, approved=True)
                elif handoff["stage"] == "delegated_task":
                    await self.db.execute(
                        "UPDATE handoffs SET status = 'cancelled', error = '已拒绝加入候选成员' WHERE id = ?",
                        (handoff_id,),
                    )
                    await self.delegation.queue_report(handoff_id)
                    await self.finish_if_idle(handoff["collaboration_id"])
                else:
                    stopped = handoff["collaboration_id"]
                    await self.record_stop(stopped, "用户拒绝加入候选成员")
            result = await self.db.one("SELECT * FROM handoffs WHERE id = ?", (handoff_id,))
        if stopped:
            self.cancel_active(stopped)
        self.wake()
        return result

    async def _pause_preset_if_blocked(self, collaboration_id: str, reason: str) -> None:
        await self.db.execute(
            """UPDATE collaborations SET status = 'paused', summary = COALESCE(summary, ?)
               WHERE id = ? AND mode = 'preset' AND status = 'running'
               AND NOT EXISTS (
                   SELECT 1 FROM jobs WHERE collaboration_id = ? AND status IN ('queued', 'running')
               )
               AND NOT EXISTS (
                   SELECT 1 FROM handoffs WHERE collaboration_id = ?
                   AND status IN ('pending', 'needs_confirmation', 'queued', 'delivered')
               )""",
            (reason, collaboration_id, collaboration_id, collaboration_id),
        )

    async def delete_session(self, session_id: str) -> dict | None:
        owned_collaborations: set[str] = set()
        cancelled_jobs: set[int] = set()
        preset_collaborations: set[str] = set()
        async with self.db.transaction():
            session = await self.db.one("SELECT * FROM sessions WHERE id = ?", (session_id,))
            if session is None:
                return None
            if session["deleted_at"] is not None:
                return await self.db.get_session(session_id)

            await self.db.execute(
                "UPDATE sessions SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
                (timestamp(), session_id),
            )
            owned = await self.db.all(
                """SELECT id FROM collaborations
                   WHERE status IN ('running', 'paused')
                   AND (orchestrator_session_id = ?
                        OR (mode = 'preset' AND starter_session_id = ?))""",
                (session_id, session_id),
            )
            for collaboration in owned:
                owned_collaborations.add(collaboration["id"])
                await self.record_stop(collaboration["id"], "会话已删除，本轮协作已停止。")

            jobs = await self.db.all(
                """SELECT j.id, j.collaboration_id, c.mode FROM jobs j
                   LEFT JOIN collaborations c ON c.id = j.collaboration_id
                   WHERE j.session_id = ? AND j.status IN ('queued', 'running')""",
                (session_id,),
            )
            await self.db.execute(
                """UPDATE jobs SET status = 'cancelled', error = '会话已删除'
                   WHERE session_id = ? AND status IN ('queued', 'running')""",
                (session_id,),
            )
            cancelled_jobs.update(job["id"] for job in jobs)
            preset_collaborations.update(job["collaboration_id"] for job in jobs if job["mode"] == "preset")

            targeted_handoffs = await self.db.all(
                """SELECT h.id, h.collaboration_id, c.mode, j.id AS job_id
                   FROM handoffs h JOIN collaborations c ON c.id = h.collaboration_id
                   LEFT JOIN jobs j ON j.handoff_id = h.id
                   WHERE (h.target_session_id = ? OR h.requested_session_id = ? OR j.session_id = ?)
                     AND h.status IN ('pending', 'needs_confirmation', 'queued', 'delivered', 'paused')
                     AND c.status IN ('running', 'paused')""",
                (session_id, session_id, session_id),
            )
            for handoff in targeted_handoffs:
                await self.db.execute(
                    "UPDATE handoffs SET status = 'cancelled', error = '目标会话已删除' WHERE id = ?",
                    (handoff["id"],),
                )
                if handoff["job_id"] is not None:
                    await self.db.execute(
                        """UPDATE jobs SET status = 'cancelled', error = '目标会话已删除'
                           WHERE id = ? AND status IN ('queued', 'running', 'paused')""",
                        (handoff["job_id"],),
                    )
                    cancelled_jobs.add(handoff["job_id"])
                if handoff["mode"] == "delegated":
                    await self.delegation.queue_report(handoff["id"])
                    await self.finish_if_idle(handoff["collaboration_id"])
                else:
                    preset_collaborations.add(handoff["collaboration_id"])

            for collaboration_id in preset_collaborations - owned_collaborations:
                await self._pause_preset_if_blocked(
                    collaboration_id,
                    "接手会话已删除，旧流程已暂停。",
                )
            result = await self.db.get_session(session_id)

        for job, task in self.active.values():
            if job["id"] in cancelled_jobs or job["collaboration_id"] in owned_collaborations:
                self._cancel_job_task(task)
        self.wake()
        return result

    async def delete_project(self, project_id: str) -> dict | None:
        cancelled_jobs: set[int] = set()
        deleted_session_ids: set[str] = set()
        async with self.db.transaction():
            project = await self.db.one("SELECT * FROM projects WHERE id = ?", (project_id,))
            if project is None:
                return None

            deleted_at = project["deleted_at"]
            if deleted_at is None:
                deleted_at = timestamp()
                await self.db.execute(
                    "UPDATE projects SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
                    (deleted_at, project_id),
                )

            sessions = await self.db.all(
                "SELECT id FROM sessions WHERE project_id = ?",
                (project_id,),
            )
            deleted_session_ids.update(session["id"] for session in sessions)
            await self.db.execute(
                """UPDATE sessions SET deleted_at = COALESCE(deleted_at, ?)
                   WHERE project_id = ?""",
                (deleted_at, project_id),
            )

            collaborations = await self.db.all(
                """SELECT id FROM collaborations
                   WHERE project_id = ? AND status IN ('running', 'paused')""",
                (project_id,),
            )
            for collaboration in collaborations:
                await self.record_stop(
                    collaboration["id"],
                    "项目已删除，本轮协作已停止。",
                )

            jobs = await self.db.all(
                """SELECT j.id FROM jobs j JOIN sessions s ON s.id = j.session_id
                   WHERE s.project_id = ? AND j.status IN ('queued', 'running', 'paused')""",
                (project_id,),
            )
            cancelled_jobs.update(job["id"] for job in jobs)
            await self.db.execute(
                """UPDATE jobs SET status = 'cancelled', error = '项目已删除'
                   WHERE status IN ('queued', 'running', 'paused') AND session_id IN (
                       SELECT id FROM sessions WHERE project_id = ?
                   )""",
                (project_id,),
            )
            await self.db.execute(
                """UPDATE handoffs SET status = 'cancelled', error = '项目已删除'
                   WHERE project_id = ?
                     AND status IN ('pending', 'needs_confirmation', 'queued', 'delivered', 'paused')""",
                (project_id,),
            )
            project = await self.db.one("SELECT * FROM projects WHERE id = ?", (project_id,))

        for job, task in self.active.values():
            if job["id"] in cancelled_jobs or job["session_id"] in deleted_session_ids:
                self._cancel_job_task(task)
        self.wake()
        return {**project, "auto_add": bool(project["auto_add"])}

    async def stop_session(self, session_id: str, *, handoff_id: str | None = None) -> str | None:
        async with self.db.transaction():
            if handoff_id is not None:
                job = await self.db.one(
                    """SELECT * FROM jobs WHERE session_id = ? AND handoff_id = ?
                       AND stage = 'delegated_task' AND status = 'running'""", (session_id, handoff_id),
                )
            else:
                job = await self.db.one(
                    """SELECT j.* FROM jobs j WHERE j.session_id = ? AND (j.status = 'running' OR (
                           j.status = 'queued' AND NOT EXISTS (
                               SELECT 1 FROM jobs paused WHERE paused.session_id = j.session_id AND paused.status = 'paused'
                           )
                       )) ORDER BY j.status = 'running' DESC, j.queue_position LIMIT 1""", (session_id,),
                )
            if not job:
                return None
            pause = job["stage"] == "delegated_task" and job["handoff_id"] is not None
            status = "paused" if pause else "cancelled"
            await self.db.execute(
                "UPDATE jobs SET status = ?, error = ? WHERE id = ?",
                (status, None if pause else SESSION_STOP_REASON, job["id"]),
            )
            await self.preserve_interrupted_reply(session_id, job["id"])
            if job["handoff_id"]:
                await self.db.execute(
                    "UPDATE handoffs SET status = ?, error = ? WHERE id = ?",
                    (status, None if pause else "接手任务已停止", job["handoff_id"]),
                )
            if job["collaboration_id"] and not pause:
                if job["stage"] == "chat" and await self.db.one(
                    "SELECT id FROM handoffs WHERE collaboration_id = ? LIMIT 1", (job["collaboration_id"],),
                ):
                    await self.finish_if_idle(job["collaboration_id"])
                else:
                    await self.db.execute("UPDATE collaborations SET status = 'paused' WHERE id = ?", (job["collaboration_id"],))
        active = self.active.get(session_id)
        if active and active[0]["id"] == job["id"]:
            self._cancel_job_task(active[1])
        self.wake()
        return status

    async def resume_handoff(self, handoff_id: str) -> bool:
        async with self.db.transaction():
            job = await self.db.one(
                """SELECT j.*, c.status AS collaboration_status FROM jobs j JOIN handoffs h ON h.id = j.handoff_id
                   JOIN sessions s ON s.id = j.session_id
                   JOIN collaborations c ON c.id = h.collaboration_id
                   WHERE h.id = ? AND h.stage = 'delegated_task' AND h.status = 'paused'
                     AND j.status = 'paused' AND s.deleted_at IS NULL AND c.status IN ('running', 'paused')""",
                (handoff_id,),
            )
            if job is None:
                return False
            if job["collaboration_status"] == "paused":
                raise WorkflowConflict("本轮协作已暂停，请先在调度会话点击「继续协作」。")
            await self.requeue(job)
        self.wake()
        return True

    async def requeue(self, job: dict) -> None:
        # A resumed attempt joins the queue after already accepted input.
        await self.db.execute(
            """UPDATE jobs SET status = 'queued', error = NULL, interrupted_reply_json = NULL,
               interrupts_job_id = NULL,
               queue_position = (SELECT COALESCE(MAX(queue_position), 0) + 1 FROM jobs)
               WHERE id = ?""", (job["id"],),
        )
        if job["handoff_id"]:
            await self.db.execute(
                "UPDATE handoffs SET status = 'queued', error = NULL WHERE id = ?", (job["handoff_id"],)
            )

    async def record_stop(self, collaboration_id: str, reason: str) -> None:
        await self.db.execute(
            "UPDATE collaborations SET status = 'stopped', summary = ? WHERE id = ? AND status IN ('running', 'paused')",
            (reason, collaboration_id),
        )
        await self.db.execute(
            """UPDATE jobs SET status = 'cancelled', error = ? WHERE collaboration_id = ?
               AND status IN ('queued', 'running', 'paused')""", (reason, collaboration_id),
        )
        for session_id, (job, _) in tuple(self.active.items()):
            if job["collaboration_id"] == collaboration_id:
                await self.preserve_interrupted_reply(session_id, job["id"])
        await self.db.execute(
            """UPDATE handoffs SET status = 'cancelled', error = ? WHERE collaboration_id = ?
               AND status IN ('pending', 'needs_confirmation', 'queued', 'delivered', 'paused')""", (reason, collaboration_id),
        )

    def cancel_active(self, collaboration_id: str) -> None:
        for job, task in self.active.values():
            if job["collaboration_id"] == collaboration_id:
                self._cancel_job_task(task)

    async def stop_collaboration(self, collaboration_id: str) -> dict | None:
        async with self.db.transaction():
            await self.record_stop(collaboration_id, "用户停止本轮协作")
            result = await self.db.one("SELECT * FROM collaborations WHERE id = ?", (collaboration_id,))
        self.cancel_active(collaboration_id)
        self.wake()
        return result

    async def resume(self, collaboration_id: str) -> dict | None:
        async with self.db.transaction():
            state = await self.db.one("SELECT * FROM collaborations WHERE id = ?", (collaboration_id,))
            if state is None:
                return None
            executor_ids = [state["orchestrator_session_id"] or state["starter_session_id"]]
            if state["mode"] == "preset":
                executor_ids.extend((state["starter_session_id"], state["orchestrator_session_id"]))
            executor_ids = list(dict.fromkeys(item for item in executor_ids if item))
            placeholders = ", ".join("?" for _ in executor_ids)
            executors = await self.db.all(
                f"SELECT id, deleted_at FROM sessions WHERE id IN ({placeholders})",
                tuple(executor_ids),
            )
            if any(item["deleted_at"] is not None for item in executors):
                raise WorkflowConflict("会话已删除，不能恢复协作。")
            if state["status"] != "paused":
                return state
            jobs = await self.db.all(
                """SELECT j.* FROM jobs j WHERE j.collaboration_id = ? AND j.status IN ('failed', 'cancelled')
                   AND (j.stage != 'chat' OR (? = 'delegated' AND j.session_id = ?))
                   AND (j.handoff_id IS NULL OR NOT EXISTS (
                       SELECT 1 FROM jobs WHERE report_handoff_id = j.handoff_id))
                   AND EXISTS (
                       SELECT 1 FROM sessions s WHERE s.id = j.session_id AND s.deleted_at IS NULL)
                   AND (j.handoff_id IS NULL OR NOT EXISTS (
                       SELECT 1 FROM handoffs h JOIN sessions s
                       ON s.id IN (h.target_session_id, h.requested_session_id)
                       WHERE h.id = j.handoff_id AND s.deleted_at IS NOT NULL))
                   ORDER BY j.queue_position""",
                (collaboration_id, state["mode"], state["orchestrator_session_id"]),
            )
            resumable = jobs if state["mode"] == "delegated" else jobs[-1:]
            accepted = await self.db.one(
                """SELECT j.id FROM jobs j JOIN sessions s ON s.id = j.session_id
                   WHERE j.collaboration_id = ? AND j.status IN ('queued', 'running', 'paused')
                   AND s.deleted_at IS NULL LIMIT 1""",
                (collaboration_id,),
            )
            if not resumable and accepted is None:
                return state
            for job in resumable:
                await self.requeue(job)
            await self.db.execute("UPDATE collaborations SET status = 'running' WHERE id = ?", (collaboration_id,))
        self.wake()
        return {**state, "status": "running"}
