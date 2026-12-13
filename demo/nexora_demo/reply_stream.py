import asyncio
from collections.abc import AsyncIterator
from dataclasses import asdict, dataclass, field, replace
import json
from typing import Literal

from .process import AgentProcess


@dataclass(frozen=True)
class ReplyDraft:
    job_id: int | str
    content: str
    created_at: str
    status: Literal["running", "completed", "interrupted"] = "running"
    process: AgentProcess = field(default_factory=AgentProcess)

    def as_interrupted(self) -> "ReplyDraft":
        activities = tuple(
            replace(step, status="failed") if step.status == "running" else step
            for step in self.process.activities
        )
        return replace(
            self, status="interrupted", process=replace(self.process, phase="interrupted", activities=activities),
        )


class ReplyStream:
    """Publish cumulative drafts, with room only for the latest update per viewer."""

    def __init__(self) -> None:
        self.drafts: dict[str, ReplyDraft] = {}
        self.viewers: dict[str, set[asyncio.Queue[ReplyDraft | Literal["refresh"] | None]]] = {}

    def publish(self, session_id: str, draft: ReplyDraft | Literal["refresh"]) -> None:
        for mailbox in self.viewers.get(session_id, ()):
            if mailbox.full():
                mailbox.get_nowait()
            mailbox.put_nowait(draft)

    def refresh(self, session_id: str) -> None:
        self.publish(session_id, "refresh")

    def start(self, session_id: str, job_id: int | str, created_at: str) -> None:
        draft = ReplyDraft(job_id, "", created_at)
        self.drafts[session_id] = draft
        self.publish(session_id, draft)

    def update(self, session_id: str, job_id: int | str, text: str, process: AgentProcess) -> None:
        draft = self.drafts.get(session_id)
        if draft is not None and draft.job_id == job_id and (draft.content != text or draft.process != process):
            draft = replace(draft, content=text, process=process)
            self.drafts[session_id] = draft
            self.publish(session_id, draft)

    def interrupted_draft(self, session_id: str, job_id: int) -> ReplyDraft | None:
        draft = self.drafts.get(session_id)
        if draft is not None and draft.job_id == job_id and (
            draft.content or draft.process.activities or draft.process.model_usage is not None
        ):
            return draft.as_interrupted()
        return None

    def finish(
        self, session_id: str, job_id: int, reply: str | None, process: AgentProcess | None
    ) -> None:
        draft = self.drafts.get(session_id)
        if draft is None or draft.job_id != job_id:
            return
        del self.drafts[session_id]
        terminal = draft.as_interrupted() if reply is None else replace(
            draft, content=reply, status="completed", process=process or draft.process,
        )
        self.publish(session_id, terminal)

    def discard(self, session_id: str, job_id: str) -> bool:
        draft = self.drafts.get(session_id)
        if draft is None or draft.job_id != job_id:
            return False
        del self.drafts[session_id]
        self.refresh(session_id)
        return True

    async def events(self, session_id: str) -> AsyncIterator[str]:
        mailbox: asyncio.Queue[ReplyDraft | Literal["refresh"] | None] = asyncio.Queue(maxsize=1)
        viewers = self.viewers.setdefault(session_id, set())
        viewers.add(mailbox)
        mailbox.put_nowait(self.drafts.get(session_id))
        try:
            while True:
                try:
                    draft = await asyncio.wait_for(mailbox.get(), timeout=15)
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue
                if draft == "refresh":
                    yield "event: refresh\ndata: {}\n\n"
                    continue
                payload = asdict(draft) if draft is not None else None
                yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
        finally:
            viewers.remove(mailbox)
            if not viewers:
                del self.viewers[session_id]
