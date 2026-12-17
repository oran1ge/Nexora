from dataclasses import dataclass, replace
from time import monotonic
from typing import Literal

from .model_usage import ModelUsage, ModelUsageTrace


ActivityStatus = Literal["running", "completed", "failed"]
Phase = Literal["waiting", "thinking", "tool", "writing", "completed", "interrupted"]


@dataclass(frozen=True, slots=True)
class Activity:
    id: str
    kind: Literal["thinking", "tool", "note", "reflection"]
    label: str
    status: ActivityStatus
    detail: str = ""
    elapsed_ms: int | None = None
    result_id: str | None = None


@dataclass(frozen=True, slots=True)
class AgentProcess:
    phase: Phase = "waiting"
    activities: tuple[Activity, ...] = ()
    elapsed_ms: int | None = None
    model_usage: ModelUsage | None = None


class ProcessTrace:
    def __init__(self) -> None:
        self.started = monotonic()
        self.phase: Phase = "waiting"
        self.activities: dict[str, Activity] = {}
        self.content = ""
        self.message_id: str | None = None
        self.thinking_id: str | None = None
        self.usage = ModelUsageTrace()

    def snapshot(self, *, finished: bool = False) -> AgentProcess:
        if finished:
            self.end_thinking()
        return AgentProcess(
            phase="completed" if finished else self.phase,
            activities=tuple(self.activities.values()),
            elapsed_ms=round((monotonic() - self.started) * 1000) if finished else None,
            model_usage=self.usage.snapshot,
        )

    def end_thinking(self) -> None:
        if self.thinking_id:
            step = self.activities[self.thinking_id]
            self.activities[self.thinking_id] = replace(step, status="completed")
            self.thinking_id = None

    def keep_public_note(self) -> None:
        if self.content.strip():
            key = f"note-{len(self.activities)}"
            self.activities[key] = Activity(key, "note", "阶段说明", "completed", self.content.strip())
        self.content = ""

    def model_chunk(self, message_id: str | None, reasoning: str, text: str) -> None:
        if message_id != self.message_id:
            self.end_thinking()
            self.keep_public_note()
            self.message_id = message_id
        if reasoning:
            if self.thinking_id is None:
                self.thinking_id = f"thinking-{len(self.activities)}"
                self.activities[self.thinking_id] = Activity(self.thinking_id, "thinking", "模型思考", "running")
            step = self.activities[self.thinking_id]
            # The full provider field stays in the model checkpoint for tool continuation.
            detail = (step.detail + reasoning)[:6000]
            self.activities[self.thinking_id] = replace(step, detail=detail)
            self.phase = "thinking"
        if text:
            self.end_thinking()
            self.content += text
            self.phase = "writing"

    def tool_event(self, activity: Activity) -> None:
        self.end_thinking()
        if activity.status == "running":
            self.keep_public_note()
        self.activities[activity.id] = activity
        active_tool = any(item.kind == "tool" and item.status == "running" for item in self.activities.values())
        self.phase = "tool" if active_tool else "waiting"
