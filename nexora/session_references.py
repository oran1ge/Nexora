import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .store import ChatStore


SESSION_RESULT_REFLECTION_CHARS = 8_000
RESULT_PREVIEW_CHARS = 1_200
TOOL_KEY_ARGUMENTS = {
    "agent_id", "artifact_id", "command", "directory", "dispatch_key", "handoff_id", "limit", "new_session",
    "offset", "path", "pattern", "query", "reference_session_id", "result_id", "root", "server_id",
    "target_session_id", "timeout", "todo_id", "tool_name",
}


async def archive_tool_result(
    store: "ChatStore", job_id: int, result_id: str, name: str, arguments: dict, content: str, status: str,
) -> None:
    key_arguments = {
        key: value[:240] if isinstance(value, str) else value
        for key, value in arguments.items()
        if key in TOOL_KEY_ARGUMENTS and isinstance(value, (str, int, float, bool))
    }
    async with store.lock:
        await store.execute(
            """INSERT INTO session_tool_results (id, job_id, tool_name, arguments_json, content, characters, status)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (result_id, job_id, name, json.dumps(key_arguments, ensure_ascii=False), content, len(content), status),
        )


async def referenced_tool_result(
    store: "ChatStore", session_id: str, result_id: str, handoff_id: str | None = None,
) -> dict | None:
    return await store.one(
        """SELECT r.*, t.session_id AS source_session_id FROM session_tool_results r
           JOIN turns t ON t.job_id = r.job_id
           JOIN sessions s ON s.id = t.session_id
           JOIN handoffs h ON h.reference_session_id = s.id AND h.project_id = s.project_id
           WHERE r.id = ? AND h.target_session_id = ? AND h.status <> 'cancelled' AND (? IS NULL OR h.id = ?)
             AND t.id IN (SELECT value FROM json_each(h.reference_turn_ids_json))
             AND EXISTS (
                 SELECT 1 FROM json_each(t.process_json, '$.activities') AS a
                 WHERE json_extract(a.value, '$.kind') = 'tool' AND json_extract(a.value, '$.result_id') = r.id
             ) LIMIT 1""",
        (result_id, session_id, handoff_id, handoff_id),
    )


async def latest_reference_turn_ids(store: "ChatStore", project_id: str, session_id: str) -> list[int]:
    rows = await store.all(
        """SELECT t.id FROM turns t JOIN sessions s ON s.id = t.session_id
           WHERE s.id = ? AND s.project_id = ? AND s.deleted_at IS NULL
           ORDER BY t.id DESC LIMIT 2""",
        (session_id, project_id),
    )
    return [row["id"] for row in reversed(rows)]


def handoff_receipt_text(reply: str | None, error: str | None) -> str:
    return "\n\n".join(part for part in (error, reply) if part and part.strip()) or "本次派发已结束。"


async def session_reference(store: "ChatStore", handoff: dict, *, include_tool_bodies: bool = False) -> dict | None:
    if store.context_experiment == "A" or handoff["status"] == "cancelled":
        return None
    if not (session_id := handoff["reference_session_id"]):
        return None
    reference = {"session_id": session_id, "turns": []}
    source = await store.one(
        "SELECT agent_id, deleted_at FROM sessions WHERE id = ? AND project_id = ?",
        (session_id, handoff["project_id"]),
    )
    if source is None:
        return reference
    reference["agent_id"] = source["agent_id"]
    if source["deleted_at"] is not None:
        reference["source_deleted"] = True
    turns = await store.all(
        """SELECT t.id, t.job_id, t.prompt, t.reply, t.visible_prompt, t.process_json, j.stage,
                  incoming.id AS receipt_id, incoming.error AS receipt_error, member_turn.reply AS receipt_reply
           FROM turns t LEFT JOIN jobs j ON j.id = t.job_id
           LEFT JOIN handoffs incoming ON incoming.id = j.report_handoff_id
           LEFT JOIN handoff_replies member_turn ON member_turn.handoff_id = incoming.id
           WHERE t.session_id = ? AND t.id IN (SELECT value FROM json_each(?)) ORDER BY t.id""",
        (session_id, handoff["reference_turn_ids_json"]),
    )
    tool_results = {row["id"]: row for row in await store.all(
        """SELECT r.id, r.tool_name, r.arguments_json, r.characters, r.status
           FROM session_tool_results r JOIN turns t ON t.job_id = r.job_id
           WHERE t.session_id = ? AND t.id IN (SELECT value FROM json_each(?))""",
        (session_id, handoff["reference_turn_ids_json"]),
    )}
    dispatch_notes: dict[int, list[str]] = {}
    read_notes: dict[int, dict[str, str]] = {}
    inherit_reflections = store.context_experiment == "E"
    if inherit_reflections:
        for row in await store.all(
            """SELECT t.id, h.dispatch_reflection FROM handoffs h JOIN turns t ON t.job_id = h.source_job_id
               WHERE t.session_id = ? AND t.id IN (SELECT value FROM json_each(?))
                 AND h.dispatch_reflection IS NOT NULL ORDER BY h.rowid""",
            (session_id, handoff["reference_turn_ids_json"]),
        ):
            dispatch_notes.setdefault(row["id"], []).append(row["dispatch_reflection"])
        for row in await store.all(
            """SELECT r.id, r.content, t.id AS turn_id FROM session_read_reflections r JOIN turns t ON t.job_id = r.job_id
               WHERE t.session_id = ? AND t.id IN (SELECT value FROM json_each(?)) ORDER BY r.rowid""",
            (session_id, handoff["reference_turn_ids_json"]),
        ):
            read_notes.setdefault(row["turn_id"], {})[row["id"]] = row["content"]
    for turn in turns:
        records = []
        if turn["receipt_id"]:
            records.append({"kind": "receipt", "text": handoff_receipt_text(turn["receipt_reply"], turn["receipt_error"])})
        elif turn["visible_prompt"]:
            records.append({"kind": "user", "text": turn["prompt"]})
        elif turn["stage"] == "delegated_task":
            records.append({"kind": "assignment", "text": turn["prompt"]})
        process = json.loads(turn["process_json"]) if turn["process_json"] else {}
        activities = process.get("activities", [])
        current_activity_ids = {activity["id"] for activity in activities}
        records.extend(
            {"kind": "reflection", "text": note}
            for reflection_id, note in read_notes.get(turn["id"], {}).items()
            if reflection_id not in current_activity_ids
        )
        for activity in activities:
            if activity["kind"] == "note" or (activity["kind"] == "reflection" and inherit_reflections):
                records.append({"kind": activity["kind"], "text": activity["detail"]})
            elif activity["kind"] == "tool":
                result = tool_results.get(activity.get("result_id"))
                if result is None:
                    records.append({"kind": "tool", "name": activity["label"], "status": activity["status"]})
                else:
                    record = {
                        "kind": "tool", "name": result["tool_name"],
                        "arguments": json.loads(result["arguments_json"]), "result_id": result["id"],
                        "characters": result["characters"], "status": result["status"],
                    }
                    if include_tool_bodies:
                        full_result = await referenced_tool_result(
                            store, handoff["target_session_id"], result["id"], handoff["id"],
                        )
                        if full_result is not None:
                            record["content"] = full_result["content"]
                    records.append(record)
        records.extend(
            {"kind": "reflection", "text": note} for note in dispatch_notes.get(turn["id"], ())
        )
        records.append({"kind": "reply", "text": turn["reply"]})
        reference["turns"].append({"turn_id": turn["id"], "records": records})
    return reference
