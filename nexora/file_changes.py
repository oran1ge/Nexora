from collections.abc import Iterable
from dataclasses import dataclass, field
from contextvars import ContextVar
import difflib


DIFF_MAX_BYTES = 128_000
MAX_PATCH_CHARS = 20_000
MAX_SUMMARY_FILES = 200
FILE_INVOCATION_ID: ContextVar[str | None] = ContextVar("nexora_file_invocation", default=None)


@dataclass(frozen=True)
class FileWriteEvent:
    path: str
    before: bytes | None
    after: bytes | None
    invocation_id: str | None = None


@dataclass
class FileChangeCapture:
    events: list[FileWriteEvent] = field(default_factory=list)

    def record(
        self, path: str, before: bytes | None, after: bytes | None, *, invocation_id: str | None = None,
    ) -> None:
        if before == after:
            return
        self.events.append(FileWriteEvent(path, before, after, invocation_id))


@dataclass(frozen=True)
class ComputedChange:
    path: str
    status: str
    additions: int
    deletions: int
    binary: bool
    patch: str
    truncated: bool


def _readable_text(data: bytes | None) -> str | None:
    if data is None:
        return ""
    if len(data) > DIFF_MAX_BYTES or b"\x00" in data:
        return None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _patch(before: str, after: str, path: str) -> tuple[str, bool]:
    before_lines = before.splitlines(keepends=True)
    after_lines = after.splitlines(keepends=True)
    diff = list(difflib.unified_diff(before_lines, after_lines, fromfile=path, tofile=path))
    if not diff:
        return "", False
    patch = "".join(line if line.endswith("\n") else line + "\n" for line in diff)
    truncated = len(patch) > MAX_PATCH_CHARS
    if truncated:
        patch = patch[:MAX_PATCH_CHARS]
    return patch, truncated


def _counts(before: str, after: str) -> tuple[int, int]:
    matcher = difflib.SequenceMatcher(None, before.splitlines(), after.splitlines())
    additions = deletions = 0
    for tag, first_start, first_end, second_start, second_end in matcher.get_opcodes():
        if tag == "replace":
            deletions += first_end - first_start
            additions += second_end - second_start
        elif tag == "delete":
            deletions += first_end - first_start
        elif tag == "insert":
            additions += second_end - second_start
    return additions, deletions


def _chains(events: list[FileWriteEvent]) -> list[list[FileWriteEvent]]:
    chains: list[list[FileWriteEvent]] = []
    current: list[FileWriteEvent] = []
    last_after: bytes | None = None
    for event in events:
        if not current or event.before == last_after:
            current.append(event)
        else:
            chains.append(current)
            current = [event]
        last_after = event.after
    if current:
        chains.append(current)
    return chains


def _change_for(before: bytes | None, after: bytes | None, path: str) -> ComputedChange | None:
    if before is None and after is None:
        return None
    if before is None:
        status = "added"
    elif after is None:
        status = "deleted"
    elif before == after:
        return None
    else:
        status = "modified"

    before_text = _readable_text(before)
    after_text = _readable_text(after)
    binary = (before is not None and before_text is None) or (after is not None and after_text is None)
    if binary:
        return ComputedChange(path, status, 0, 0, True, "", False)

    before_text = before_text or ""
    after_text = after_text or ""
    additions, deletions = _counts(before_text, after_text)
    patch, truncated = _patch(before_text, after_text, path)
    return ComputedChange(path, status, additions, deletions, False, patch, truncated)


def _merge_changes(path: str, changes: list[ComputedChange]) -> ComputedChange | None:
    if not changes:
        return None
    if len(changes) == 1:
        return changes[0]
    if changes[-1].status == "deleted":
        status = "deleted"
    elif changes[0].status == "added":
        status = "added"
    else:
        status = "modified"
    additions = sum(change.additions for change in changes)
    deletions = sum(change.deletions for change in changes)
    binary = any(change.binary for change in changes)
    if binary:
        return ComputedChange(path, status, additions, deletions, True, "", False)
    segments = [change.patch for change in changes if change.patch]
    patch = "\n".join(segments)
    truncated = any(change.truncated for change in changes) or len(patch) > MAX_PATCH_CHARS
    if truncated:
        patch = patch[:MAX_PATCH_CHARS]
    return ComputedChange(path, status, additions, deletions, False, patch, truncated)


def compute_changes(capture: FileChangeCapture, *, previous: Iterable[ComputedChange] = ()) -> list[ComputedChange]:
    previous_by_path = {change.path: change for change in previous}
    event_paths = [event.path for event in capture.events]
    ordered_paths = dict.fromkeys([*previous_by_path, *event_paths])
    changes: list[ComputedChange] = []
    for path in ordered_paths:
        events = [event for event in capture.events if event.path == path]
        path_changes = [
            change
            for chain in _chains(events)
            if (change := _change_for(chain[0].before, chain[-1].after, path)) is not None
        ]
        if path in previous_by_path:
            path_changes.insert(0, previous_by_path[path])
        if merged := _merge_changes(path, path_changes):
            changes.append(merged)
    return changes
