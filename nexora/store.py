from asyncio import Lock
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import asdict
from datetime import UTC, datetime
import json
from pathlib import Path
from uuid import uuid4

import aiosqlite

from .file_changes import MAX_SUMMARY_FILES, ComputedChange
from .process import AgentProcess
from .session_references import handoff_receipt_text, session_reference


SESSION_QUERY = """
    SELECT s.*, COALESCE((SELECT CASE
            WHEN trim(t.prompt) = '' AND EXISTS (
                SELECT 1 FROM chat_attachments AS a
                WHERE a.session_id = t.session_id AND a.job_id = t.job_id
            ) THEN '图片对话'
            ELSE t.prompt
        END FROM turns AS t WHERE t.session_id = s.id
        AND t.visible_prompt = 1 ORDER BY t.id LIMIT 1),
        (SELECT j.prompt FROM jobs AS j WHERE j.session_id = s.id
        AND j.visible_prompt = 1 AND j.status IN ('queued', 'running')
        ORDER BY j.queue_position, j.id LIMIT 1)) AS first_prompt,
        (SELECT MAX(t.created_at) FROM turns AS t WHERE t.session_id = s.id) AS last_message_at,
        (SELECT count(*) FROM jobs WHERE session_id = s.id AND status = 'queued') AS queued,
        EXISTS (SELECT 1 FROM jobs WHERE session_id = s.id AND status = 'running') AS running,
        (SELECT handoff_id FROM jobs WHERE session_id = s.id AND stage = 'delegated_task'
            AND status = 'running') AS running_handoff_id,
        (SELECT handoff_id FROM jobs WHERE session_id = s.id AND status = 'paused') AS paused_handoff_id
    FROM sessions AS s
"""
DAILY_SCOPE = "__nexora_daily__"
SESSION_STOP_REASON = "用户停止执行"
USER_INTERRUPT_REASON = "已被用户的插队消息打断"


def timestamp() -> str:
    return datetime.now(UTC).isoformat()


def short_title(text: str) -> str:
    return " ".join(text.split())[:32] or "新对话"


def handoff_file_inputs(row: dict) -> dict[str, list[str]]:
    paths = json.loads(row["input_file_paths_json"])
    return {"input_file_paths": paths} if paths else {}


def handoff_view(row: dict) -> dict:
    view = {
        key: value for key, value in row.items()
        if key not in {
            "input_file_paths_json", "output_file_paths_json", "unwritable_output_file_paths_json",
            "file_change_summary", "reference_turn_ids_json",
        }
    }
    for key in ("result_artifact_id", "reference_session_id", "dispatch_reflection"):
        if view.get(key) is None:
            view.pop(key, None)
    return {**view, **handoff_file_inputs(row)}


class ChatStore:
    def __init__(
        self, connection: aiosqlite.Connection, *, context_experiment: str = "E",
        handoff_context: str = "progressive",
    ):
        self.connection = connection
        self.lock = Lock()
        self.context_experiment = context_experiment
        self.handoff_context = handoff_context

    async def setup(self) -> None:
        schema = Path(__file__).with_name("schema.sql").read_text(encoding="utf-8")
        await self.connection.executescript(schema)
        await self.allow_standalone_artifacts()
        # Extend the original local-demo database in place.
        for table, fields in {
            "projects": (
                ("auto_add", "INTEGER NOT NULL DEFAULT 0"),
                ("workspace_path", "TEXT"),
                ("deleted_at", "TEXT"),
            ),
            "collaborations": (("mode", "TEXT NOT NULL DEFAULT 'preset'"),),
            "handoffs": (
                ("source_job_id", "INTEGER"),
                ("todo_id", "TEXT"),
                ("requested_session_id", "TEXT REFERENCES sessions(id)"),
                ("new_session", "INTEGER NOT NULL DEFAULT 0"),
                ("dispatch_key", "TEXT"),
                ("input_file_paths_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("reference_session_id", "TEXT"),
                ("reference_turn_ids_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("dispatch_reflection", "TEXT"),
            ),
            "sessions": (
                ("project_id", "TEXT NOT NULL DEFAULT 'nexora'"),
                ("custom_title", "TEXT"),
                ("automatic_title", "TEXT"),
                ("title_job_id", "INTEGER"),
                ("deleted_at", "TEXT"),
            ),
            "combinations": (("members", "TEXT"),),
            "turns": (
                ("job_id", "INTEGER"),
                ("visible_prompt", "INTEGER NOT NULL DEFAULT 1"),
                ("artifact_id", "TEXT"),
                ("process_json", "TEXT"),
            ),
            "jobs": (
                ("report_failure", "INTEGER NOT NULL DEFAULT 0"),
                ("queue_position", "INTEGER NOT NULL DEFAULT 0"),
                ("report_handoff_id", "TEXT REFERENCES handoffs(id)"),
                ("adjustment_handoff_id", "TEXT REFERENCES handoffs(id)"),
                ("interrupts_job_id", "INTEGER REFERENCES jobs(id)"),
                ("interrupted_reply_json", "TEXT"),
                ("model_selection_json", "TEXT"),
            ),
        }.items():
            columns = {row["name"] for row in await self.all(f"PRAGMA table_info({table})")}
            for name, declaration in fields:
                if name not in columns:
                    await self.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
        await self.execute("CREATE UNIQUE INDEX IF NOT EXISTS turns_by_job ON turns(job_id)")
        # Older jobs that failed the former file check retain their final reply in the snapshot.
        await self.execute("""CREATE TEMP VIEW IF NOT EXISTS handoff_replies AS
            SELECT j.id AS job_id, j.handoff_id,
                   (SELECT artifact_id FROM turns WHERE job_id = j.id) AS artifact_id,
                   COALESCE((SELECT reply FROM turns WHERE job_id = j.id),
                      CASE WHEN j.status = 'failed'
                      AND j.error GLOB '要求交付的文件 * 未通过检查。*'
                      THEN json_extract(j.interrupted_reply_json, '$.content') END) AS reply
            FROM jobs j WHERE j.handoff_id IS NOT NULL""")
        await self.execute("CREATE INDEX IF NOT EXISTS sessions_by_project ON sessions(project_id)")
        await self.execute("CREATE INDEX IF NOT EXISTS handoffs_by_source_job ON handoffs(source_job_id)")
        await self.execute("""CREATE INDEX IF NOT EXISTS handoffs_by_todo
            ON handoffs(source_session_id, todo_id) WHERE todo_id IS NOT NULL""")
        await self.execute("""CREATE UNIQUE INDEX IF NOT EXISTS handoffs_by_dispatch_key
            ON handoffs(source_job_id, dispatch_key) WHERE dispatch_key IS NOT NULL""")
        await self.execute("UPDATE jobs SET queue_position = id WHERE queue_position = 0")
        await self.execute("CREATE INDEX IF NOT EXISTS jobs_by_queue ON jobs(status, queue_position)")
        await self.execute("""CREATE UNIQUE INDEX IF NOT EXISTS jobs_by_report_handoff
            ON jobs(report_handoff_id) WHERE report_handoff_id IS NOT NULL""")
        await self.execute("UPDATE jobs SET status = 'queued' WHERE status = 'running'")
        await self.execute("""UPDATE handoffs SET status = 'queued' WHERE status = 'delivered' AND EXISTS
            (SELECT 1 FROM jobs WHERE handoff_id = handoffs.id AND status = 'queued')""")
        await self.execute("""UPDATE jobs SET report_failure = 1
            WHERE stage = 'chat' AND visible_prompt = 0
            AND status IN ('failed', 'cancelled')
            AND prompt LIKE '推演室回执%'""")

    async def allow_standalone_artifacts(self) -> None:
        columns = await self.all("PRAGMA table_info(artifacts)")
        if not any(column["name"] == "collaboration_id" and column["notnull"] for column in columns):
            return
        # Document versions can be registered outside any session. Rebuild the old table
        # without rewriting the artifact IDs already referenced by jobs and handoffs.
        await self.execute("PRAGMA foreign_keys = OFF")
        try:
            async with self.transaction():
                await self.execute("""CREATE TABLE artifacts_migrated (
                    id TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(id),
                    collaboration_id TEXT REFERENCES collaborations(id),
                    agent_id TEXT NOT NULL,
                    session_id TEXT REFERENCES sessions(id),
                    name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    content TEXT NOT NULL,
                    size INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                )""")
                fields = "id, project_id, collaboration_id, agent_id, session_id, name, kind, content, size, created_at"
                await self.execute(f"INSERT INTO artifacts_migrated ({fields}) SELECT {fields} FROM artifacts ORDER BY rowid")
                await self.execute("DROP TABLE artifacts")
                await self.execute("ALTER TABLE artifacts_migrated RENAME TO artifacts")
        finally:
            await self.execute("PRAGMA foreign_keys = ON")

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        async with self.lock:
            await self.execute("BEGIN IMMEDIATE")
            try:
                yield
                await self.connection.commit()
            except BaseException:
                await self.connection.rollback()
                raise

    async def all(self, statement: str, values: tuple = ()) -> list[dict]:
        return [dict(row) for row in await self.connection.execute_fetchall(statement, values)]

    async def one(self, statement: str, values: tuple = ()) -> dict | None:
        async with self.connection.execute(statement, values) as cursor:
            row = await cursor.fetchone()
        return dict(row) if row is not None else None

    async def execute(self, statement: str, values: tuple = ()) -> int:
        async with self.connection.execute(statement, values) as cursor:
            return cursor.lastrowid or 0

    @staticmethod
    def describe_session(row: dict) -> dict:
        return {
            "id": row["id"],
            "project_id": None if row["project_id"] == DAILY_SCOPE else row["project_id"],
            "agent_id": row["agent_id"],
            "created_at": row["created_at"],
            "last_message_at": row["last_message_at"],
            "title": row["custom_title"] or row["automatic_title"] or short_title(row["first_prompt"] or ""),
            "deleted_at": row["deleted_at"],
            "running": bool(row["running"]),
            "queued": row["queued"],
            "running_handoff_id": row["running_handoff_id"],
            "paused_handoff_id": row["paused_handoff_id"],
        }

    async def list_sessions(self, project_id: str | None) -> list[dict]:
        scope = DAILY_SCOPE if project_id is None else project_id
        rows = await self.all(
            SESSION_QUERY
            + " WHERE s.project_id = ? AND s.deleted_at IS NULL ORDER BY s.rowid DESC",
            (scope,),
        )
        return [self.describe_session(row) for row in rows]

    async def list_deleted_sessions(self, project_id: str | None) -> list[dict]:
        scope = DAILY_SCOPE if project_id is None else project_id
        rows = await self.all(
            SESSION_QUERY
            + """ WHERE s.project_id = ? AND s.deleted_at IS NOT NULL
                  ORDER BY s.deleted_at DESC, s.rowid DESC""",
            (scope,),
        )
        return [self.describe_session(row) for row in rows]

    async def get_session(self, session_id: str) -> dict | None:
        row = await self.one(SESSION_QUERY + " WHERE s.id = ?", (session_id,))
        return self.describe_session(row) if row else None

    async def create_session(
        self, project_id: str | None, agent_id: str, title: str | None = None, *, session_id: str | None = None,
    ) -> dict:
        session_id = session_id or str(uuid4())
        created_at = timestamp()
        scope = DAILY_SCOPE if project_id is None else project_id
        await self.execute(
            "INSERT INTO sessions (id, project_id, agent_id, custom_title, created_at) VALUES (?, ?, ?, ?, ?)",
            (session_id, scope, agent_id, title, created_at),
        )
        return {
            "id": session_id, "project_id": project_id, "agent_id": agent_id,
            "created_at": created_at, "last_message_at": None,
            "title": title or "新对话", "deleted_at": None,
            "running": False, "queued": 0,
            "running_handoff_id": None, "paused_handoff_id": None,
        }

    async def attach_room_history(self) -> None:
        """Give rooms created by the former project page a link in their own project."""
        async with self.transaction():
            projects = await self.all(
                """SELECT DISTINCT p.id FROM rooms r JOIN projects p ON p.id = r.project_id
                   WHERE p.deleted_at IS NULL AND json_extract(r.origin, '$.session_id') IS NULL"""
            )
            for project in projects:
                session = await self.one(
                    """SELECT id FROM sessions WHERE project_id = ? AND agent_id = 'orchestrator'
                       AND custom_title = '推演记录' AND deleted_at IS NULL ORDER BY rowid LIMIT 1""",
                    (project["id"],),
                )
                if session is None:
                    session = await self.create_session(project["id"], "orchestrator", "推演记录")
                await self.execute(
                    """UPDATE rooms
                       SET origin = json_set(CASE WHEN json_type(origin) = 'object' THEN origin ELSE '{}' END,
                                             '$.session_id', ?)
                       WHERE project_id = ? AND json_extract(origin, '$.session_id') IS NULL""",
                    (session["id"], project["id"]),
                )

    async def active_orchestrator(self, project_id: str) -> str | None:
        collaboration = await self.one(
            """SELECT c.orchestrator_session_id AS id FROM collaborations c
               JOIN sessions s ON s.id = c.orchestrator_session_id
               WHERE c.project_id = ? AND s.deleted_at IS NULL
               AND c.status IN ('running', 'paused')""",
            (project_id,),
        )
        if collaboration:
            return collaboration["id"]
        queued = await self.one(
            """SELECT s.id FROM sessions s JOIN jobs j ON j.session_id = s.id
               WHERE s.project_id = ? AND s.agent_id = 'orchestrator' AND s.deleted_at IS NULL
               AND j.status IN ('queued', 'running') ORDER BY j.queue_position LIMIT 1""",
            (project_id,),
        )
        return queued["id"] if queued else None

    async def last_checkpoint(self, session_id: str) -> str | None:
        row = await self.one(
            "SELECT checkpoint_id FROM turns WHERE session_id = ? ORDER BY id DESC LIMIT 1",
            (session_id,),
        )
        return row["checkpoint_id"] if row else None

    async def stopped_chat_inputs(self, session_id: str, before_position: int) -> list[dict]:
        # A completed visible chat already carried earlier stopped inputs into its checkpoint.
        # Hidden follow-ups can finish out of queue order, so they do not advance this boundary.
        return await self.all(
            """SELECT * FROM jobs WHERE session_id = ? AND stage = 'chat' AND visible_prompt = 1
               AND status = 'cancelled' AND error IN (?, ?) AND queue_position < ?
               AND queue_position > (
                   SELECT COALESCE(MAX(committed.queue_position), 0)
                   FROM turns t JOIN jobs committed ON committed.id = t.job_id
                   WHERE t.session_id = ? AND t.visible_prompt = 1 AND committed.stage = 'chat'
               )
               ORDER BY queue_position, id""",
            (session_id, SESSION_STOP_REASON, USER_INTERRUPT_REASON, before_position, session_id),
        )

    async def prioritize_job(self, session_id: str, job_id: int) -> None:
        # The new job already has a fresh position. Move just this session's waiting jobs behind it.
        await self.execute(
            """WITH waiting AS MATERIALIZED (
                   SELECT id, (SELECT queue_position FROM jobs WHERE id = ?)
                       + ROW_NUMBER() OVER (ORDER BY queue_position, id) AS new_position
                   FROM jobs WHERE session_id = ? AND status = 'queued' AND id != ?
               )
               UPDATE jobs SET queue_position = waiting.new_position FROM waiting WHERE jobs.id = waiting.id""",
            (job_id, session_id, job_id),
        )

    async def enqueue(
        self, session_id: str, prompt: str, *, stage: str = "chat", visible: bool = True,
        collaboration_id: str | None = None, handoff_id: str | None = None, artifact_id: str | None = None,
        report_failure: bool = False, report_handoff_id: str | None = None, title_from_assignment: bool = False,
        adjustment_handoff_id: str | None = None, model_selection: dict | None = None,
    ) -> int:
        job_id = await self.execute(
            """INSERT INTO jobs (session_id, prompt, stage, visible_prompt, collaboration_id, handoff_id,
               report_handoff_id, adjustment_handoff_id, artifact_id, report_failure, model_selection_json,
               status, created_at, queue_position)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, (SELECT COALESCE(MAX(queue_position), 0) + 1 FROM jobs))""",
            (session_id, prompt, stage, int(visible), collaboration_id, handoff_id,
             report_handoff_id, adjustment_handoff_id, artifact_id, int(report_failure),
             json.dumps(model_selection) if model_selection else None, timestamp()),
        )
        if prompt.strip() and (title_from_assignment or (visible and stage == "chat")):
            await self.execute(
                """UPDATE sessions SET automatic_title = ?, title_job_id = ?
                   WHERE id = ? AND custom_title IS NULL AND automatic_title IS NULL
                   AND NOT EXISTS (SELECT 1 FROM turns WHERE session_id = sessions.id AND visible_prompt = 1)
                   AND NOT EXISTS (SELECT 1 FROM jobs WHERE session_id = sessions.id
                                   AND visible_prompt = 1 AND id < ?)""",
                (short_title(prompt), job_id, session_id, job_id),
            )
        return job_id

    async def save_turn(
        self, job: dict, reply: str, checkpoint: str, artifact_id: str | None, process: AgentProcess | None = None
    ) -> None:
        evidence = json.dumps(asdict(process), ensure_ascii=False) if process is not None else None
        await self.execute(
            """INSERT INTO turns (session_id, prompt, reply, checkpoint_id, created_at, job_id,
               visible_prompt, artifact_id, process_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (job["session_id"], job["prompt"], reply, checkpoint, timestamp(),
             job["id"], job["visible_prompt"], artifact_id, evidence),
        )

    async def save_interrupted_reply(self, job_id: int, content: str, process: AgentProcess) -> None:
        snapshot = json.dumps({"content": content, "process": asdict(process)}, ensure_ascii=False)
        await self.execute(
            """UPDATE jobs SET interrupted_reply_json = ? WHERE id = ? AND status IN ('failed', 'cancelled', 'paused')""",
            (snapshot, job_id),
        )

    async def save_read_reflection(self, job_id: int, content: str) -> str:
        reflection_id = f"reflection-{uuid4().hex}"
        async with self.lock:
            await self.execute(
                "INSERT INTO session_read_reflections (id, job_id, content, created_at) VALUES (?, ?, ?, ?)",
                (reflection_id, job_id, content, timestamp()),
            )
        return reflection_id

    async def saved_file_changes(self, job_id: int) -> list[ComputedChange]:
        rows = await self.all(
            """SELECT path, status, additions, deletions, binary, patch, truncated
               FROM file_changes WHERE job_id = ? ORDER BY position""", (job_id,),
        )
        return [ComputedChange(**{**row, "binary": bool(row["binary"]), "truncated": bool(row["truncated"])}) for row in rows]

    async def save_file_changes(self, job_id: int, changes: list[ComputedChange]) -> None:
        await self.execute("DELETE FROM file_changes WHERE job_id = ?", (job_id,))
        for position, change in enumerate(changes):
            await self.execute(
                """INSERT INTO file_changes
                   (job_id, path, status, additions, deletions, binary, patch, truncated, position)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    job_id, change.path, change.status, change.additions, change.deletions,
                    int(change.binary), change.patch, int(change.truncated), position,
                ),
            )

    @staticmethod
    def _file_change_item(row: dict) -> dict:
        item = {
            "path": row["path"],
            "status": row["status"],
            "additions": row["additions"],
            "deletions": row["deletions"],
        }
        if row["binary"]:
            item["binary"] = True
        return item

    @classmethod
    def _file_change_summary(cls, job_id: int, rows: list[dict]) -> dict:
        summary = rows[0] if rows else {}
        totals = {
            "files": summary.get("total_files", 0),
            "additions": summary.get("total_additions", 0),
            "deletions": summary.get("total_deletions", 0),
        }
        return {
            "job_id": job_id,
            "files": [cls._file_change_item(row) for row in rows],
            "truncated": totals["files"] > MAX_SUMMARY_FILES,
            "totals": totals,
        }

    async def file_changes_by_session(self, session_id: str) -> dict[int, dict]:
        rows = await self.all(
            """WITH ranked_changes AS (
                   SELECT fc.job_id, fc.path, fc.status, fc.additions, fc.deletions, fc.binary,
                          ROW_NUMBER() OVER changes AS summary_rank,
                          COUNT(*) OVER changes AS total_files,
                          SUM(CASE WHEN fc.binary = 0 THEN fc.additions ELSE 0 END) OVER changes AS total_additions,
                          SUM(CASE WHEN fc.binary = 0 THEN fc.deletions ELSE 0 END) OVER changes AS total_deletions
                   FROM file_changes AS fc
                   JOIN jobs AS j ON j.id = fc.job_id
                   WHERE j.session_id = ?
                   WINDOW changes AS (
                       PARTITION BY fc.job_id ORDER BY fc.position
                       ROWS BETWEEN UNBOUNDED PRECEDING AND UNBOUNDED FOLLOWING
                   )
               )
               SELECT * FROM ranked_changes WHERE summary_rank <= ? ORDER BY job_id, summary_rank""",
            (session_id, MAX_SUMMARY_FILES),
        )
        grouped: dict[int, list[dict]] = {}
        for row in rows:
            grouped.setdefault(row["job_id"], []).append(row)
        return {
            job_id: self._file_change_summary(job_id, items)
            for job_id, items in grouped.items()
        }

    async def file_diff(self, job_id: int, path: str) -> dict | None:
        row = await self.one(
            """SELECT path, patch, truncated FROM file_changes
               WHERE job_id = ? AND path = ? ORDER BY position LIMIT 1""",
            (job_id, path),
        )
        if row is None:
            return None
        return {"path": row["path"], "patch": row["patch"], "truncated": bool(row["truncated"])}

    async def messages(self, session_id: str) -> list[dict]:
        turns = await self.all(
            """SELECT t.*, j.created_at AS sent_at, j.artifact_id AS referenced_artifact,
                      j.queue_position, j.handoff_id, j.report_handoff_id, j.model_selection_json
               FROM turns t LEFT JOIN jobs j ON t.job_id = j.id WHERE t.session_id = ? ORDER BY t.id""",
            (session_id,),
        )
        jobs = await self.all(
            """SELECT j.* FROM jobs j WHERE j.session_id = ?
               AND (
                    ((j.visible_prompt = 1 OR j.report_handoff_id IS NOT NULL OR EXISTS (
                        SELECT 1 FROM handoffs h WHERE h.id = j.handoff_id AND h.stage = 'delegated_task'))
                     AND j.status IN ('queued', 'running', 'paused'))
                    OR (j.status IN ('failed', 'cancelled')
                        AND (j.report_failure = 1 OR j.interrupted_reply_json IS NOT NULL))
               )
               ORDER BY id""",
            (session_id,),
        )
        dispatches = {
            row["id"]: row for row in await self.all(
                """SELECT h.*, sent.queue_position AS dispatch_position,
                          received.job_id AS received_job_id, received.reply AS report,
                          received.artifact_id AS report_artifact
                   FROM handoffs h
                   LEFT JOIN jobs sent ON sent.id = h.source_job_id
                   LEFT JOIN handoff_replies received ON received.handoff_id = h.id
                   WHERE h.stage = 'delegated_task' AND (h.source_session_id = ? OR h.target_session_id = ?)
                   ORDER BY h.rowid""", (session_id, session_id),
            )
        }
        references = {}
        for handoff in dispatches.values():
            if handoff["target_session_id"] == session_id and handoff["reference_session_id"]:
                references[handoff["id"]] = await session_reference(self, handoff)
        dispatched_jobs = {
            handoff["source_job_id"] for handoff in dispatches.values()
            if handoff["source_session_id"] == session_id and handoff["received_job_id"] is not None
        }
        attachment_rows = await self.all(
            """SELECT a.id, a.filename, a.mime_type, a.size, a.width, a.height, a.job_id
               FROM chat_attachments AS a
               JOIN jobs AS j ON j.id = a.job_id
               WHERE a.session_id = ? AND j.session_id = ?
               ORDER BY a.job_id, a.job_position, a.id""",
            (session_id, session_id),
        )
        from .attachments import public_attachment

        attachments_by_job: dict[int, list[dict]] = {}
        for row in attachment_rows:
            attachments_by_job.setdefault(row["job_id"], []).append(
                public_attachment(row)
            )
        file_changes = await self.file_changes_by_session(session_id)
        read_reflections = await self.all(
            """SELECT r.id, r.content, r.created_at, j.queue_position
               FROM session_read_reflections r JOIN jobs j ON j.id = r.job_id
               WHERE j.session_id = ? ORDER BY j.queue_position, r.rowid""", (session_id,),
        )
        archived_reflection_ids = {row["id"] for row in read_reflections}
        timeline = [
            (1, row["queue_position"], 1, reflection_message(row["id"], row["content"], row["created_at"]))
            for row in read_reflections
        ]
        for handoff in dispatches.values():
            if handoff["source_session_id"] == session_id and handoff["dispatch_position"] is not None:
                timeline.append((1, handoff["dispatch_position"], 1, {
                    "id": f"dispatch-{handoff['id']}", "role": "assistant", "content": handoff["reason"],
                    "created_at": handoff["created_at"], "artifact_id": handoff["artifact_id"],
                    "coordination": {
                        **delivery_link(handoff, "dispatch"), "status": handoff["status"],
                    },
                    **({"dispatch_reflection": handoff["dispatch_reflection"]} if handoff["dispatch_reflection"] else {}),
                }))
        for turn in turns:
            order = (1, turn["queue_position"]) if turn["queue_position"] is not None else (0, turn["id"])
            key = f"job-{turn['job_id']}" if turn["job_id"] is not None else f"turn-{turn['id']}"
            report = dispatches.get(turn["report_handoff_id"])
            assignment = dispatches.get(turn["handoff_id"])
            if turn["visible_prompt"] or assignment or report:
                user_message = {
                    "id": f"{key}-user", "role": "user", "content": turn["prompt"],
                    "created_at": turn["sent_at"] or turn["created_at"], "artifact_id": turn["referenced_artifact"],
                }
                if turn["model_selection_json"]:
                    user_message["model_selection"] = json.loads(turn["model_selection_json"])
                if attachments := attachments_by_job.get(turn["job_id"]):
                    user_message["attachments"] = [dict(item) for item in attachments]
                attach_delivery(user_message, assignment, report, references)
                timeline.append((*order, 0, user_message))
            assistant_message = {
                "id": f"{key}-assistant", "role": "assistant", "content": turn["reply"],
                "created_at": turn["created_at"], "artifact_id": turn["artifact_id"],
                **({"process": json.loads(turn["process_json"])} if turn["process_json"] else {}),
            }
            if turn["job_id"] is not None:
                assistant_message["file_changes"] = (
                    file_changes.get(turn["job_id"]) or self._file_change_summary(turn["job_id"], [])
                )
            timeline.extend(
                (*order, 1, message) for message in take_read_reflections(assistant_message, archived_reflection_ids)
            )
            timeline.append((*order, 2, assistant_message))
        for job in jobs:
            delivery = dispatches.get(job["handoff_id"])
            report = dispatches.get(job["report_handoff_id"])
            show_prompt = job["visible_prompt"] or delivery is not None or report is not None
            if show_prompt:
                user_message = {
                    "id": f"job-{job['id']}-user", "role": "user", "content": job["prompt"],
                    "created_at": job["created_at"], "status": job["status"], "error": job["error"],
                    "artifact_id": job["artifact_id"],
                }
                if job["model_selection_json"]:
                    user_message["model_selection"] = json.loads(job["model_selection_json"])
                if job["status"] == "failed" and job["id"] in dispatched_jobs:
                    user_message["has_dispatch"] = True
                if attachments := attachments_by_job.get(job["id"]):
                    user_message["attachments"] = [dict(item) for item in attachments]
                attach_delivery(user_message, delivery, report, references)
                timeline.append((1, job["queue_position"], 0, user_message))

            snapshot = job["interrupted_reply_json"]
            changes = file_changes.get(job["id"])
            if show_prompt and not snapshot and not changes:
                continue
            assistant_message = {
                "id": f"job-{job['id']}-assistant", "role": "assistant", "content": "",
                "created_at": job["created_at"],
            }
            if snapshot:
                assistant_message.update(json.loads(snapshot), status=job["status"])
            if changes or job["status"] in {"failed", "cancelled"}:
                assistant_message["file_changes"] = changes or self._file_change_summary(job["id"], [])
            if not show_prompt:
                assistant_message.update(status=job["status"], error=job["error"] or (
                    "本轮执行已停止。" if job["status"] == "cancelled" else "本轮执行未完成。"
                ))
            timeline.extend(
                (1, job["queue_position"], 1, message)
                for message in take_read_reflections(assistant_message, archived_reflection_ids)
            )
            timeline.append((1, job["queue_position"], 2, assistant_message))
        return [item[-1] for item in sorted(timeline, key=lambda item: item[:3])]


def delivery_link(handoff: dict, kind: str) -> dict:
    side = "source" if kind == "assignment" else "target"
    return {
        "kind": kind, "handoff_id": handoff["id"],
        "agent_id": handoff[f"{side}_agent_id"], "session_id": handoff[f"{side}_session_id"],
    }


def attach_delivery(message: dict, assignment: dict | None, report: dict | None, references: dict) -> None:
    if assignment:
        message["coordination"] = delivery_link(assignment, "assignment")
        if reference := references.get(assignment["id"]):
            message["session_reference"] = reference
    elif report:
        message.update(
            content=handoff_receipt_text(report["report"], report["error"]),
            artifact_id=report["report_artifact"],
            coordination={**delivery_link(report, "report"), "status": report["status"]},
        )


def reflection_message(reflection_id: str, content: str, created_at: str) -> dict:
    return {
        "id": reflection_id, "role": "assistant", "reflection": "tool_result",
        "content": content, "created_at": created_at,
    }


def take_read_reflections(message: dict, archived_ids: set[str]) -> list[dict]:
    process = message.get("process")
    if not process:
        return []
    activities = process.get("activities", [])
    reflections = [activity for activity in activities if activity["kind"] == "reflection"]
    if reflections:
        process["activities"] = [activity for activity in activities if activity["kind"] != "reflection"]
    return [
        reflection_message(f"{message['id']}-{activity['id']}", activity["detail"], message["created_at"])
        for activity in reflections if activity["id"] not in archived_ids
    ]
