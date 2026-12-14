from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic

from langchain_core.messages import AIMessageChunk


@dataclass(frozen=True, slots=True)
class UsageSample:
    model: str
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int | None
    context_window: int | None
    decode_ms: float | None
    sampled_at: str


@dataclass(frozen=True, slots=True)
class ModelUsage:
    steps: int
    samples: tuple[UsageSample, ...]


@dataclass(slots=True)
class _Step:
    first_output: float | None = None
    last_output: float | None = None
    sample: UsageSample | None = None


class ModelUsageTrace:
    """Record one usage sample per model invocation, keyed by its graph step and message."""

    def __init__(self) -> None:
        self.steps: dict[tuple[int | None, str | None], _Step] = {}
        self.snapshot: ModelUsage | None = None

    def observe(
        self, step_id: tuple[int | None, str | None], message: AIMessageChunk, *, has_output: bool,
    ) -> bool:
        step = self.steps.get(step_id)
        changed = step is None
        if step is None:
            self.steps[step_id] = step = _Step()
        if has_output:
            observed_at = monotonic()
            if step.first_output is None:
                step.first_output = observed_at
            step.last_output = observed_at

        if (usage := message.usage_metadata) is not None:
            cached = usage.get("input_token_details", {}).get("cache_read")
            window = message.response_metadata.get("context_window")
            decode_ms = None
            if step.first_output is not None and step.last_output is not None and step.last_output > step.first_output:
                decode_ms = (step.last_output - step.first_output) * 1000
            step.sample = UsageSample(
                model=message.response_metadata.get("usage_model", ""),
                input_tokens=usage["input_tokens"],
                output_tokens=usage["output_tokens"],
                cached_input_tokens=cached if type(cached) is int and 0 <= cached <= usage["input_tokens"] else None,
                context_window=window if type(window) is int and window > 0 else None,
                decode_ms=decode_ms,
                sampled_at=datetime.now(UTC).isoformat(),
            )
            changed = True

        if changed:
            self.snapshot = ModelUsage(len(self.steps), tuple(value.sample for value in self.steps.values() if value.sample))
        return changed
