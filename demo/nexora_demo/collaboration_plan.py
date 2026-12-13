import json
import sqlite3
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel

from .store import DAILY_SCOPE, ChatStore, handoff_view, timestamp


class TodoChange(BaseModel):
    id: str | None = None
    title: str | None = None
    status: Literal[
        "pending", "in_progress", "blocked", "completed", "cancelled"
    ] | None = None
    position: int | None = None


class PlanRejected(ValueError):
    pass


def _empty_plan(session_id: str) -> dict:
    return {
        "session_id": session_id,
        "revision": 0,
        "updated_at": None,
        "items": [],
    }


def _public_items(items: list[dict]) -> list[dict]:
    public = [
        {
            "id": item["id"],
            "title": item["title"],
            "status": item["status"],
            "position": item["position"],
        }
        for item in items
    ]
    return sorted(public, key=lambda item: (item["position"], item["id"]))


async def read_plan(store: ChatStore, session_id: str) -> dict:
    row = await store.one(
        """SELECT session_id, revision, updated_at, items_json
           FROM orchestrator_plans WHERE session_id = ?""",
        (session_id,),
    )
    return _public_plan(row) if row else _empty_plan(session_id)


async def list_project_plans(store: ChatStore, project_id: str) -> list[dict]:
    rows = await store.all(
        """SELECT p.* FROM orchestrator_plans p JOIN sessions s ON p.session_id = s.id
           WHERE s.project_id = ? AND s.agent_id = 'orchestrator' ORDER BY p.updated_at DESC""",
        (project_id,),
    )
    return [_public_plan(row) for row in rows]


async def recent_plan_dispatches(store: ChatStore, project_id: str, session_id: str, limit: int) -> list[dict]:
    rows = await store.all(
        """SELECT h.id AS handoff_id, h.todo_id, h.target_agent_id, h.target_session_id,
                  h.status, h.error, t.artifact_id AS result_artifact_id,
                  h.input_file_paths_json
           FROM handoffs h LEFT JOIN jobs j ON j.handoff_id = h.id
           LEFT JOIN turns t ON t.job_id = j.id
           WHERE h.project_id = ? AND h.source_session_id = ? AND h.todo_id IS NOT NULL
           ORDER BY h.rowid DESC LIMIT ?""",
        (project_id, session_id, limit),
    )
    return [handoff_view(row) for row in rows]


def _public_plan(row: dict) -> dict:
    return {
        "session_id": row["session_id"],
        "revision": row["revision"],
        "updated_at": row["updated_at"],
        "items": _public_items(json.loads(row["items_json"])),
    }


def _validate_change(change: TodoChange) -> None:
    if change.title is not None and not change.title.strip():
        raise PlanRejected("待办标题不能为空。")
    if change.position is not None and change.position < 0:
        raise PlanRejected("待办位置不能为负数。")


def _ordered_items(
    items: dict[str, dict],
    base_order: list[str],
    placed: list[tuple[int, int, str]],
) -> list[dict]:
    if not items:
        return []

    placed_ids = {item_id for _, _, item_id in placed}
    remaining = [item_id for item_id in base_order if item_id not in placed_ids]
    total = len(items)
    slots: dict[int, list[str]] = {}
    for position, _, item_id in sorted(
        placed, key=lambda entry: (min(entry[0], total - 1), entry[1])
    ):
        slots.setdefault(min(position, total - 1), []).append(item_id)

    final_order: list[str] = []
    remaining_index = 0
    for position in range(total):
        if position in slots:
            final_order.extend(slots[position])
        elif remaining_index < len(remaining):
            final_order.append(remaining[remaining_index])
            remaining_index += 1
    final_order.extend(remaining[remaining_index:])

    ordered = []
    for position, item_id in enumerate(final_order):
        item = dict(items[item_id])
        item["position"] = position
        ordered.append(item)
    return ordered


async def update_plan(
    store: ChatStore,
    session_id: str,
    expected_revision: int,
    changes: list[TodoChange],
) -> dict:
    session = await store.one(
        "SELECT project_id, agent_id FROM sessions WHERE id = ?",
        (session_id,),
    )
    if (
        session is None
        or session["project_id"] == DAILY_SCOPE
        or session["agent_id"] != "orchestrator"
    ):
        raise PlanRejected("只有项目调度会话可以保存计划。")
    if (
        not isinstance(expected_revision, int)
        or isinstance(expected_revision, bool)
        or expected_revision < 0
    ):
        raise PlanRejected("计划修订号无效。")
    if not isinstance(changes, list) or any(
        not isinstance(change, TodoChange) for change in changes
    ):
        raise PlanRejected("计划变更格式无效。")

    seen_ids: set[str] = set()
    for change in changes:
        _validate_change(change)
        if change.id is not None:
            if change.id in seen_ids:
                raise PlanRejected("同一待办不能在一批变更中更新多次。")
            seen_ids.add(change.id)

    row = await store.one(
        """SELECT revision, items_json
           FROM orchestrator_plans WHERE session_id = ?""",
        (session_id,),
    )
    current_revision = row["revision"] if row is not None else 0
    if expected_revision != current_revision:
        raise PlanRejected("计划已被其他更新修改，请重新读取。")

    current_items = json.loads(row["items_json"]) if row is not None else []
    items = {item["id"]: dict(item) for item in current_items}
    base_order = [item["id"] for item in current_items]
    placed: list[tuple[int, int, str]] = []

    for sequence, change in enumerate(changes):
        if change.id is None:
            if change.title is None:
                raise PlanRejected("新增待办需要标题。")
            item_id = str(uuid4())
            items[item_id] = {
                "id": item_id,
                "title": change.title,
                "status": change.status or "pending",
                "position": len(base_order),
            }
            if change.position is None:
                base_order.append(item_id)
            else:
                placed.append((change.position, sequence, item_id))
            continue

        item = items.get(change.id)
        if item is None:
            raise PlanRejected("待办不属于当前计划。")
        if change.title is not None:
            item["title"] = change.title
        if change.status is not None:
            item["status"] = change.status
        if change.position is not None:
            placed.append((change.position, sequence, change.id))

    ordered = _ordered_items(items, base_order, placed)
    revision = current_revision + 1
    updated_at = timestamp()
    if row is None:
        try:
            await store.execute(
                """INSERT INTO orchestrator_plans
                   (session_id, revision, items_json, updated_at)
                   VALUES (?, ?, ?, ?)""",
                (
                    session_id,
                    revision,
                    json.dumps(ordered, ensure_ascii=False),
                    updated_at,
                ),
            )
        except sqlite3.IntegrityError as error:
            raise PlanRejected("计划已被其他更新创建，请重新读取。") from error
    else:
        saved = await store.one(
            """UPDATE orchestrator_plans
               SET revision = ?, items_json = ?, updated_at = ?
               WHERE session_id = ? AND revision = ?
               RETURNING revision""",
            (
                revision,
                json.dumps(ordered, ensure_ascii=False),
                updated_at,
                session_id,
                current_revision,
            ),
        )
        if saved is None:
            raise PlanRejected("计划已被其他更新修改，请重新读取。")

    return {
        "session_id": session_id,
        "revision": revision,
        "updated_at": updated_at,
        "items": _public_items(ordered),
    }
