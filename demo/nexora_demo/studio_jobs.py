import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
from dataclasses import dataclass
import json
import logging
from uuid import uuid4

from .scheduler import gateway_error
from .store import ChatStore, timestamp


log = logging.getLogger(__name__)


@dataclass(frozen=True)
class StudioJob:
    id: str
    kind: str
    project_id: str
    subject_id: str
    payload: dict


class StudioJobs:
    def __init__(self, store: ChatStore):
        self.db = store
        self.changed = asyncio.Event()
        self.handlers: dict[str, tuple[
            Callable[[StudioJob], Awaitable[None]],
            Callable[[StudioJob, str], Awaitable[None]],
        ]] = {}
        self.active: dict[str, asyncio.Task] = {}
        self.worker: asyncio.Task | None = None

    async def setup(self) -> None:
        await self.db.connection.executescript("""
            CREATE TABLE IF NOT EXISTS studio_jobs (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL REFERENCES projects(id),
                kind TEXT NOT NULL,
                subject_id TEXT NOT NULL,
                payload TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
                error TEXT,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS studio_jobs_by_status ON studio_jobs(status, created_at);
            UPDATE studio_jobs SET status = 'queued' WHERE status = 'running';
        """)

    def register(self, kind: str, handler, failed) -> None:
        self.handlers[kind] = (handler, failed)

    async def add(self, kind: str, project_id: str, subject_id: str, payload: dict) -> str:
        if kind not in self.handlers:
            raise ValueError(f"Unknown studio job kind: {kind}")
        job_id = str(uuid4())
        await self.db.execute(
            """INSERT INTO studio_jobs (id, project_id, kind, subject_id, payload, status, created_at)
               VALUES (?, ?, ?, ?, ?, 'queued', ?)""",
            (job_id, project_id, kind, subject_id, json.dumps(payload, ensure_ascii=False), timestamp()),
        )
        self.changed.set()
        return job_id

    async def cancel(self, job_id: str | None) -> None:
        if job_id:
            await self.db.execute(
                "UPDATE studio_jobs SET status = 'cancelled' WHERE id = ? AND status IN ('queued', 'running')",
                (job_id,),
            )
            self.changed.set()

    def start(self) -> None:
        self.worker = asyncio.create_task(self.loop(), name="nexora-studio-jobs")

    async def close(self) -> None:
        if self.worker:
            self.worker.cancel()
            with suppress(asyncio.CancelledError):
                await self.worker
        tasks = list(self.active.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def loop(self) -> None:
        while True:
            self.changed.clear()
            try:
                await self.dispatch()
            except Exception:
                log.exception("Studio queue could not advance")
            with suppress(TimeoutError):
                await asyncio.wait_for(self.changed.wait(), timeout=0.4)

    async def dispatch(self) -> None:
        async with self.db.transaction():
            await self.db.execute(
                """UPDATE studio_jobs SET status = 'cancelled' WHERE status IN ('queued', 'running')
                   AND project_id IN (SELECT id FROM projects WHERE deleted_at IS NOT NULL)"""
            )
            cancelled = await self.db.all(
                "SELECT id FROM studio_jobs WHERE status = 'cancelled' AND id IN ("
                + ",".join("?" for _ in self.active) + ")",
                tuple(self.active),
            ) if self.active else []
            rows = await self.db.all(
                "SELECT * FROM studio_jobs WHERE status = 'queued' ORDER BY rowid LIMIT ?",
                (max(0, 4 - len(self.active)),),
            )
            for row in rows:
                await self.db.execute("UPDATE studio_jobs SET status = 'running' WHERE id = ?", (row["id"],))
        for row in cancelled:
            active = self.active.get(row["id"])
            if active:
                active.cancel()
        for row in rows:
            job = StudioJob(row["id"], row["kind"], row["project_id"], row["subject_id"], json.loads(row["payload"]))
            task = asyncio.create_task(self.run(job), name=f"nexora-studio-{job.kind}")
            self.active[job.id] = task
            task.add_done_callback(lambda done, job_id=job.id: self.done(job_id, done))

    def done(self, job_id: str, task: asyncio.Task) -> None:
        self.active.pop(job_id, None)
        if not task.cancelled() and (error := task.exception()) is not None:
            log.error("Could not record studio job completion", exc_info=error)
        self.changed.set()

    async def run(self, job: StudioJob) -> None:
        callbacks = self.handlers.get(job.kind)
        if callbacks is None:
            async with self.db.transaction():
                await self.db.execute(
                    """UPDATE studio_jobs SET status = 'failed', error = ? WHERE id = ? AND status = 'running'""",
                    ("当前版本不能执行此任务。", job.id),
                )
            return
        handler, failed = callbacks
        try:
            await handler(job)
        except Exception as error:
            message = gateway_error(error)
            async with self.db.transaction():
                current = await self.db.one("SELECT status FROM studio_jobs WHERE id = ?", (job.id,))
                if current and current["status"] == "running":
                    await self.db.execute(
                        "UPDATE studio_jobs SET status = 'failed', error = ? WHERE id = ?", (message, job.id),
                    )
                    await failed(job, message)
        else:
            async with self.db.transaction():
                await self.db.execute(
                    "UPDATE studio_jobs SET status = 'completed' WHERE id = ? AND status = 'running'", (job.id,),
                )
