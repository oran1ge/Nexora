from collections.abc import Awaitable, Callable
import json
from pathlib import Path
from uuid import uuid4

from .catalog import Catalog
from .collaboration_plan import read_plan
from .project_files import ProjectFileError, absolute_project_file_path
from .session_references import latest_reference_turn_ids
from .store import ChatStore, handoff_file_inputs, handoff_view, short_title, timestamp


class DelegationRejected(ValueError):
    pass


async def running_orchestrator_job(store: ChatStore, job_id: int) -> dict:
    job = await store.one(
        """SELECT j.*, s.project_id
           FROM jobs j JOIN sessions s ON s.id = j.session_id
           LEFT JOIN collaborations c ON c.id = j.collaboration_id
           WHERE j.id = ? AND s.agent_id = 'orchestrator' AND s.deleted_at IS NULL
             AND j.status = 'running'
             AND (j.stage = 'chat' OR (j.stage = 'summary' AND c.mode = 'delegated'
                  AND c.orchestrator_session_id = s.id))""",
        (job_id,),
    )
    if job is None:
        raise DelegationRejected("这个操作需要正在执行的调度回合。")
    return job


async def check_for_new_user_input(store: ChatStore, job: dict) -> None:
    if await store.one(
        """SELECT id FROM jobs WHERE session_id = ? AND id > ? AND stage = 'chat'
           AND visible_prompt = 1 AND status = 'queued' LIMIT 1""",
        (job["session_id"], job["id"]),
    ):
        raise DelegationRejected("当前会话收到了新的用户消息。请读取补充后再做决定。")


class ProjectDelegation:
    def __init__(
        self,
        store: ChatStore,
        catalog: Catalog,
        route: Callable[[dict], Awaitable[None]],
    ):
        self.db = store
        self.catalog = catalog
        self.route = route

    async def submit(
        self, job_id: int, agent_id: str, task: str, artifact_id: str | None,
        *, todo_id: str | None = None, target_session_id: str | None = None,
        new_session: bool = False, dispatch_key: str | None = None,
        workspace: Path | None = None, input_file_paths: list[str] | None = None,
        reference_session_id: str | None = None,
        dispatch_reflection: str | None = None,
    ) -> dict:
        task = task.strip()
        agent_id = agent_id.strip()
        reference_session_id = (reference_session_id or "").strip() or None
        dispatch_reflection = (dispatch_reflection or "").strip()[:1_000] or None
        if self.db.context_experiment == "A":
            reference_session_id = None
        if self.db.context_experiment not in {"D", "E"}:
            dispatch_reflection = None
        if not task or len(task) > 8000:
            raise DelegationRejected("请提供一条具体的委派任务。")
        if agent_id == "orchestrator":
            raise DelegationRejected("请选择负责接手任务的项目角色。")
        if target_session_id and new_session:
            raise DelegationRejected("请指定已有会话或新建会话。")
        if dispatch_key is not None:
            dispatch_key = dispatch_key.strip()
            if not dispatch_key or len(dispatch_key) > 128:
                raise DelegationRejected("派发键需要是 1 到 128 字符的标识。")

        if workspace is None and input_file_paths:
            raise DelegationRejected("找不到交接文件所属的项目工作目录。")
        try:
            inputs = dict.fromkeys(absolute_project_file_path(workspace, path) for path in input_file_paths or ())
        except ProjectFileError as error:
            raise DelegationRejected(str(error)) from error
        input_paths = json.dumps(list(inputs), ensure_ascii=False)

        async with self.db.transaction():
            job = await running_orchestrator_job(self.db, job_id)
            target = await self.catalog.template(agent_id)
            if target is None:
                raise DelegationRejected("找不到目标智能体。请使用项目概况提供的智能体 ID。")
            if artifact_id:
                artifact = await self.db.one(
                    """SELECT EXISTS (SELECT 1 FROM document_versions AS d WHERE d.artifact_id = a.id) AS document
                       FROM artifacts AS a WHERE a.id = ? AND a.project_id = ?""",
                    (artifact_id, job["project_id"]),
                )
                if artifact is None:
                    raise DelegationRejected("引用产物必须属于当前项目。")
                if artifact["document"]:
                    source = await self.catalog.agent(job["project_id"], "orchestrator")
                    receiver = await self.catalog.agent(job["project_id"], agent_id) or target
                    if not source or "read_project_artifact" not in source["tool_ids"]:
                        raise DelegationRejected("调度 Agent 需要启用读取项目产物才能引用文档版本。")
                    if "read_project_artifact" not in receiver["tool_ids"]:
                        raise DelegationRejected("接手 Agent 需要启用读取项目产物才能接收文档版本。")
            if target_session_id:
                target_session = await self.db.one(
                    "SELECT id, project_id, agent_id, deleted_at FROM sessions WHERE id = ?",
                    (target_session_id,),
                )
                if target_session and target_session["deleted_at"] is not None:
                    raise DelegationRejected("目标会话已删除，不能继续派发。")
                if (
                    target_session is None
                    or target_session["project_id"] != job["project_id"]
                    or target_session["agent_id"] != agent_id
                ):
                    raise DelegationRejected("目标会话必须属于当前项目和所选智能体。")
            if todo_id is not None:
                plan = await read_plan(self.db, job["session_id"])
                if not any(item["id"] == todo_id for item in plan["items"]):
                    raise DelegationRejected("待办不属于当前调度会话。")

            fields = (
                agent_id, task, artifact_id, todo_id, target_session_id, int(new_session), input_paths,
                reference_session_id,
            )
            if dispatch_key is not None:
                existing = await self.db.one(
                    "SELECT * FROM handoffs WHERE source_job_id = ? AND dispatch_key = ?", (job_id, dispatch_key),
                )
                if existing and fields != tuple(existing[key] for key in (
                    "target_agent_id", "reason", "artifact_id", "todo_id", "requested_session_id", "new_session",
                    "input_file_paths_json", "reference_session_id",
                )):
                    raise DelegationRejected("这个派发键已用于不同的请求。")
            else:
                existing = await self.db.one(
                    """SELECT * FROM handoffs WHERE source_job_id = ? AND target_agent_id = ?
                       AND reason = ? AND artifact_id IS ? AND todo_id IS ? AND requested_session_id IS ?
                       AND new_session = ? AND input_file_paths_json = ?
                       AND reference_session_id IS ? AND dispatch_key IS NULL""",
                    (job_id, *fields),
                )
            if existing:
                return receipt(existing)

            await check_for_new_user_input(self.db, job)
            collaboration = await self.db.one(
                """SELECT * FROM collaborations WHERE orchestrator_session_id = ?
                   AND status IN ('running', 'paused')""",
                (job["session_id"],),
            )
            if collaboration is None:
                collaboration_id = await self.create_collaboration(job)
            else:
                if collaboration["mode"] == "preset":
                    raise DelegationRejected("请在调度会话中接续工作后再派发。当前仍有旧流程的执行记录。")
                if collaboration["status"] != "running":
                    raise DelegationRejected("协作已暂停。继续协作后再派发。")
                collaboration_id = collaboration["id"]
            await self.db.execute(
                "UPDATE collaborations SET summary = NULL, stage = 'delegated_task' WHERE id = ?", (collaboration_id,),
            )
            selected_session = target_session_id
            if not selected_session and not new_session:
                previous = await self.db.all(
                    """SELECT DISTINCT h.target_session_id FROM handoffs h
                       JOIN sessions s ON s.id = h.target_session_id
                       WHERE h.source_session_id = ? AND h.target_agent_id = ?
                       AND h.target_session_id IS NOT NULL AND s.deleted_at IS NULL
                       AND (h.todo_id = ? OR (? IS NULL AND h.collaboration_id = ?)) LIMIT 2""",
                    (job["session_id"], agent_id, todo_id, todo_id, collaboration_id),
                )
                if len(previous) > 1:
                    raise DelegationRejected("已有多条接手会话。请按交付回执指定目标 Session，或明确新建会话。")
                if previous:
                    selected_session = previous[0]["target_session_id"]
            reference_turn_ids = await latest_reference_turn_ids(
                self.db, job["project_id"], reference_session_id,
            ) if reference_session_id else []
            await self.db.execute("UPDATE jobs SET collaboration_id = ? WHERE id = ?", (collaboration_id, job_id))
            handoff_id = str(uuid4())
            await self.db.execute(
                """INSERT INTO handoffs (id, project_id, collaboration_id, source_session_id, source_agent_id,
                   target_agent_id, target_session_id, artifact_id, stage, status, reason, created_at, source_job_id,
                   todo_id, requested_session_id, new_session, dispatch_key, input_file_paths_json,
                   reference_session_id, reference_turn_ids_json, dispatch_reflection)
                   VALUES (?, ?, ?, ?, 'orchestrator', ?, ?, ?, 'delegated_task', 'pending',
                           ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (handoff_id, job["project_id"], collaboration_id, job["session_id"], agent_id, selected_session, artifact_id,
                 task, timestamp(), job_id, todo_id, target_session_id, int(new_session), dispatch_key, input_paths,
                 reference_session_id, json.dumps(reference_turn_ids), dispatch_reflection),
            )
            handoff = await self.db.one("SELECT * FROM handoffs WHERE id = ?", (handoff_id,))
            assert handoff is not None
            await self.route(handoff)
            handoff = await self.db.one("SELECT * FROM handoffs WHERE id = ?", (handoff_id,))
            assert handoff is not None
            return receipt(handoff)

    async def create_collaboration(self, job: dict, *, starter_session_id: str | None = None) -> str:
        collab_id = str(uuid4())
        session = job["session_id"]
        await self.db.execute(
            """INSERT INTO collaborations (id, project_id, starter_session_id, orchestrator_session_id,
               title, request, status, stage, created_at, mode)
               VALUES (?, ?, ?, ?, ?, ?, 'running', 'coordination', ?, 'delegated')""",
            (collab_id, job["project_id"], starter_session_id or session, session,
             short_title(job["prompt"]), job["prompt"], timestamp()),
        )
        await self.db.execute("INSERT INTO bindings VALUES (?, 'orchestrator', ?)", (collab_id, session))
        return collab_id

    async def queue_summary(self, collaboration_id: str) -> None:
        ready = await self.db.one(
            """SELECT c.orchestrator_session_id FROM collaborations c
               JOIN sessions s ON s.id = c.orchestrator_session_id
               WHERE c.id = ? AND s.deleted_at IS NULL
               AND c.mode = 'delegated' AND c.status = 'running' AND c.summary IS NULL
               AND NOT EXISTS (SELECT 1 FROM jobs WHERE collaboration_id = c.id
                   AND status IN ('queued', 'running'))
               AND EXISTS (SELECT 1 FROM handoffs WHERE collaboration_id = c.id AND stage = 'delegated_task')
               AND NOT EXISTS (SELECT 1 FROM handoffs WHERE collaboration_id = c.id
                   AND status IN ('pending', 'needs_confirmation', 'queued', 'delivered', 'paused'))""",
            (collaboration_id,),
        )
        if ready:
            await self.db.enqueue(
                ready["orchestrator_session_id"], "汇总本轮委派结果。", stage="summary",
                collaboration_id=collaboration_id, visible=False,
            )
            await self.db.execute("UPDATE collaborations SET stage = 'summary' WHERE id = ?", (collaboration_id,))

    async def queue_report(self, handoff_id: str) -> None:
        handoff = await self.db.one(
            """SELECT h.*, c.orchestrator_session_id FROM handoffs h
               JOIN collaborations c ON c.id = h.collaboration_id
               JOIN sessions s ON s.id = c.orchestrator_session_id
               WHERE h.id = ? AND c.mode = 'delegated' AND c.status IN ('running', 'paused')
                 AND s.deleted_at IS NULL
                 AND c.orchestrator_session_id = h.source_session_id
                 AND h.status IN ('completed', 'failed', 'cancelled')
                 AND NOT EXISTS (SELECT 1 FROM jobs WHERE report_handoff_id = h.id)""",
            (handoff_id,),
        )
        if handoff:
            await self.db.enqueue(
                handoff["orchestrator_session_id"], "处理项目成员的 Handoff 回执。", stage="summary",
                collaboration_id=handoff["collaboration_id"], report_handoff_id=handoff_id,
                visible=False, report_failure=True,
            )
            await self.db.execute(
                "UPDATE collaborations SET stage = 'summary' WHERE id = ?", (handoff["collaboration_id"],),
            )

    async def task_message(
        self, project_id: str, collaboration_id: str, handoff_id: str, target_session_id: str,
    ) -> dict | None:
        return await self.db.one(
            """SELECT h.*
               FROM handoffs h
               JOIN collaborations c ON c.id = h.collaboration_id
               WHERE h.id = ? AND h.project_id = ? AND h.collaboration_id = ?
                 AND h.stage = 'delegated_task' AND h.target_session_id = ?
                 AND c.project_id = h.project_id""",
            (handoff_id, project_id, collaboration_id, target_session_id),
        )

    async def report_message(
        self, project_id: str, collaboration_id: str, handoff_id: str, recipient_session_id: str,
    ) -> dict | None:
        return await self.db.one(
            """SELECT h.*, c.orchestrator_session_id, c.request AS collaboration_request,
                      received.reply AS result_reply
               FROM handoffs h
               JOIN collaborations c ON c.id = h.collaboration_id
               LEFT JOIN handoff_replies received ON received.handoff_id = h.id
               WHERE h.id = ? AND h.project_id = ? AND h.collaboration_id = ?
                 AND h.stage = 'delegated_task'
                 AND h.source_session_id = ? AND c.orchestrator_session_id = ?
                 AND c.project_id = h.project_id""",
            (handoff_id, project_id, collaboration_id, recipient_session_id, recipient_session_id),
        )

    async def report_user_context(
        self,
        project_id: str,
        collaboration_id: str,
        recipient_session_id: str,
        collaboration_request: str,
        handoff_id: str,
    ) -> dict:
        request_turn = await self.db.one(
            """SELECT t.id
               FROM turns t
               JOIN jobs j ON j.id = t.job_id
               JOIN sessions s ON s.id = t.session_id
               WHERE t.session_id = ? AND j.session_id = ?
                 AND j.collaboration_id = ? AND s.project_id = ?
                 AND j.stage = 'chat' AND j.visible_prompt = 1 AND j.status = 'completed'
                 AND t.visible_prompt = 1
                 AND t.checkpoint_id IS NOT NULL AND trim(t.checkpoint_id) != ''
                 AND t.prompt = ?
               LIMIT 1""",
            (
                recipient_session_id, recipient_session_id, collaboration_id,
                project_id, collaboration_request,
            ),
        )
        recent = await self.db.all(
            """WITH user_chats AS (
                   SELECT j.id, t.prompt, t.session_id, s.agent_id, j.created_at AS sent_at
                   FROM turns t
                   JOIN jobs j ON j.id = t.job_id AND j.session_id = t.session_id
                   JOIN sessions s ON s.id = t.session_id
                   WHERE j.collaboration_id = ? AND s.project_id = ? AND j.stage = 'chat'
                     AND j.visible_prompt = 1 AND t.visible_prompt = 1 AND j.status = 'completed'
                     AND t.checkpoint_id IS NOT NULL AND trim(t.checkpoint_id) != ''
                     AND (j.adjustment_handoff_id IS NULL OR j.adjustment_handoff_id = ?)
               )
               SELECT member_chat.prompt, member_chat.session_id, member_chat.agent_id, member_chat.sent_at,
                      (SELECT substr(later_chat.prompt, 1, 160) FROM user_chats later_chat
                       WHERE later_chat.session_id = ? AND later_chat.id > member_chat.id
                         AND trim(later_chat.prompt) != ''
                       ORDER BY later_chat.id LIMIT 1) AS later_coordinator_prompt
               FROM user_chats member_chat
               WHERE member_chat.session_id != ? AND trim(member_chat.prompt) != ''
               ORDER BY member_chat.id DESC LIMIT 3""",
            (collaboration_id, project_id, handoff_id, recipient_session_id, recipient_session_id),
        )
        return {
            "request_visible": request_turn is not None,
            "other_member_messages": list(reversed(recent)),
        }

    async def recent_receipts(self, session_id: str, limit: int = 12) -> list[dict]:
        rows = await self.db.all(
            """SELECT h.id AS handoff_id, h.todo_id, h.target_agent_id, h.target_session_id,
                      substr(h.reason, 1, 240) AS task, h.status, t.artifact_id AS result_artifact_id,
                      h.input_file_paths_json
               FROM handoffs h JOIN collaborations c ON c.id = h.collaboration_id
               LEFT JOIN jobs j ON j.handoff_id = h.id LEFT JOIN turns t ON t.job_id = j.id
               WHERE h.source_session_id = ? OR (c.orchestrator_session_id = ? AND c.mode = 'preset')
               ORDER BY h.rowid DESC LIMIT ?""",
            (session_id, session_id, limit),
        )
        return [handoff_view(row) for row in rows]

    async def results(self, collaboration_id: str, handoff_id: str | None = None) -> str:
        rows = await self.db.all(
            """SELECT h.id, h.target_agent_id, h.target_session_id, h.todo_id, h.status, h.error, h.reason,
                      t.reply, t.artifact_id
               FROM handoffs h LEFT JOIN handoff_replies t ON t.handoff_id = h.id
               WHERE h.collaboration_id = ? AND h.stage = 'delegated_task' AND (? IS NULL OR h.id = ?)
               ORDER BY h.rowid DESC LIMIT 12""",
            (collaboration_id, handoff_id, handoff_id),
        )
        return "\n\n".join(
            f"派发 {row['id']} · 角色 {row['target_agent_id']} · {row['status']}\n"
            + (f"待办 {row['todo_id']}\n" if row["todo_id"] else "")
            + (f"目标会话 {row['target_session_id']}\n" if row["target_session_id"] else "")
            + f"任务 {row['reason'][:500]}\n"
            f"结果 {(row['reply'] or row['error'] or '尚无结果')[:2500]}"
            + (f"\n执行终止原因 {row['error']}" if row["reply"] and row["error"] else "")
            + (f"\n产物 ID {row['artifact_id']}" if row["artifact_id"] else "")
            for row in reversed(rows)
        )

    async def status(self, project_id: str, handoff_id: str) -> dict:
        async with self.db.lock:
            row = await self.db.one(
                """SELECT h.*, t.reply, t.artifact_id AS result_artifact_id FROM handoffs h
                   LEFT JOIN handoff_replies t ON t.handoff_id = h.id
                   WHERE h.project_id = ? AND h.id = ?""",
                (project_id, handoff_id),
            )
        if not row:
            return {"error": "当前项目中找不到该交接。"}
        return {
            **receipt(row), "stage": row["stage"], "task": row["reason"], "error": row["error"],
            "result": row["reply"] or "",
            **({"result_artifact_id": row["result_artifact_id"]} if row["result_artifact_id"] else {}),
        }


def receipt(handoff: dict) -> dict:
    return {
        "handoff_id": handoff["id"], "collaboration_id": handoff["collaboration_id"],
        "todo_id": handoff["todo_id"], "source_session_id": handoff["source_session_id"],
        "agent_id": handoff["target_agent_id"], "session_id": handoff["target_session_id"],
        "status": handoff["status"], "created_at": handoff["created_at"], "artifact_id": handoff["artifact_id"],
        **({"reference_session_id": handoff["reference_session_id"]} if handoff["reference_session_id"] else {}),
        **handoff_file_inputs(handoff),
    }
