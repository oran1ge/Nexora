from __future__ import annotations

from copy import deepcopy
import json
from typing import Any, Literal
from uuid import uuid4

from fastapi import HTTPException
from langchain.tools import ToolRuntime, tool
from pydantic import BaseModel, ValidationError

from .catalog import Catalog
from .library_models import (
    AgentSettings,
    CreateAgent,
    CreateCombination,
    Name,
    Reasoning,
    Text,
    agent_changes,
    validate_plugins,
)
from .plugins import ORCHESTRATOR_TOOLS
from .project_tools import AgentRunContext
from .store import ChatStore, timestamp


DRAFT_KINDS = {"create_agent", "update_agent", "create_combination"}
REASONING_OPTIONS = ["default", "low", "medium", "high", "xhigh"]


class LibraryDraftDecision(BaseModel):
    action: Literal["save", "discard"]
    payload: dict[str, Any] | None = None


def _json_result(value: dict) -> str:
    return json.dumps(value, ensure_ascii=False)


def _tool_error(detail: Any) -> str:
    return _json_result({"status": "error", "detail": detail})


def _daily_session(runtime: ToolRuntime[AgentRunContext]) -> str | None:
    session_id = getattr(runtime.context, "daily_session_id", None)
    return session_id if isinstance(session_id, str) and session_id else None


def _daily_state(runtime: ToolRuntime[AgentRunContext]) -> list[dict] | None:
    drafts = getattr(runtime.context, "library_drafts", None)
    if _daily_session(runtime) is None or not isinstance(drafts, list):
        return None
    return drafts


def _validation_error(error: ValidationError) -> HTTPException:
    return HTTPException(status_code=422, detail=error.errors(include_url=False))


def _validated_create_agent(catalog: Catalog, values: dict) -> dict:
    try:
        agent = CreateAgent.model_validate(values)
    except ValidationError as error:
        raise _validation_error(error) from error
    return validate_plugins(agent.model_dump(), plugins=catalog.plugins)


def _validated_agent_settings(catalog: Catalog, values: dict, *, agent_id: str) -> dict:
    try:
        settings = AgentSettings.model_validate(values)
    except ValidationError as error:
        raise _validation_error(error) from error
    return validate_plugins(agent_changes(settings), agent_id=agent_id, plugins=catalog.plugins)


def _validated_combination(values: dict) -> dict:
    try:
        combination = CreateCombination.model_validate(values)
    except ValidationError as error:
        raise _validation_error(error) from error
    payload = combination.model_dump()
    payload["agent_ids"] = list(dict.fromkeys(payload["agent_ids"]))
    return payload


async def _require_agents(catalog: Catalog, agent_ids: list[str]) -> None:
    for agent_id in agent_ids:
        if await catalog.template(agent_id) is None:
            raise HTTPException(status_code=404, detail=f"智能体不存在：{agent_id}")


def _new_draft(
    *,
    kind: str,
    target_agent_id: str | None,
    title: str,
    payload: dict,
    before: dict | None,
) -> dict:
    return {
        "id": str(uuid4()),
        "kind": kind,
        "target_agent_id": target_agent_id,
        "title": title,
        "payload": payload,
        "before": deepcopy(before),
        "status": "pending",
    }


def _decode_json(value: str | None) -> Any:
    return json.loads(value) if value is not None else None


def _public_draft(row: dict) -> dict:
    return {
        "id": row["id"],
        "kind": row["kind"],
        "target_agent_id": row["target_agent_id"],
        "title": row["title"],
        "payload": _decode_json(row["payload"]),
        "before": _decode_json(row["before"]),
        "status": row["status"],
    }


def build_library_tools(store: ChatStore, catalog: Catalog) -> list:
    @tool(parse_docstring=True)
    async def search_library(
        runtime: ToolRuntime[AgentRunContext], query: str = ""
    ) -> str:
        """Find exact IDs for library agent templates, combinations, and plugin options. Returns up to 30 items.

        Args:
            query: Case-insensitive substring of an ID, name, agent role or instruction, or item description.
                Defaults to an empty search for all item types. Narrow the query to find a specific item.
        """
        if _daily_session(runtime) is None:
            return _tool_error("该工具仅在每日助理会话中可用。")
        needle = query.strip().lower()[:160]
        async with store.lock:
            library = await catalog.library()
        items = []
        for agent in library["agents"]:
            searchable = " ".join(
                str(agent.get(key) or "") for key in ("id", "name", "role", "instruction")
            ).lower()
            if not needle or needle in searchable:
                items.append({
                    "type": "agent",
                    "id": agent["id"],
                    "name": agent["name"],
                    "role": agent["role"],
                })
        for combination in library["combinations"]:
            searchable = " ".join(
                str(combination.get(key) or "")
                for key in ("id", "name", "description")
            ).lower()
            if not needle or needle in searchable:
                items.append({
                    "type": "combination",
                    "id": combination["id"],
                    "name": combination["name"],
                    "description": combination["description"],
                })
        for option in library["plugins"]:
            searchable = " ".join(
                str(option.get(key) or "") for key in ("id", "name", "description")
            ).lower()
            if not needle or needle in searchable:
                items.append({
                    "type": "option",
                    "kind": option["kind"],
                    "id": option["id"],
                    "name": option["name"],
                })
        return _json_result({"status": "ok", "items": items[:30]})

    @tool(parse_docstring=True)
    async def read_library_agent(
        agent_id: str, runtime: ToolRuntime[AgentRunContext]
    ) -> str:
        """Read a saved library agent template, including its configured model and enabled capability IDs.

        Args:
            agent_id: Exact library agent ID from `search_library` or a combination's member list.
        """
        if _daily_session(runtime) is None:
            return _tool_error("该工具仅在每日助理会话中有效。")
        async with store.lock:
            agent = await catalog.template(agent_id)
        if agent is None:
            return _tool_error(f"智能体不存在：{agent_id}")
        return _json_result({"status": "ok", "agent": agent})

    @tool(parse_docstring=True)
    async def read_library_combination(
        combination_id: str, runtime: ToolRuntime[AgentRunContext]
    ) -> str:
        """Read a saved library combination and its member agent IDs.

        Args:
            combination_id: Exact ID of a combination from `search_library`.
        """
        if _daily_session(runtime) is None:
            return _tool_error("该工具仅在每日助理会话中可用。")
        async with store.lock:
            combination = await catalog.combination(combination_id)
        if combination is None:
            return _tool_error(f"智能体组合不存在：{combination_id}")
        return _json_result({"status": "ok", "combination": combination})

    @tool
    async def list_library_options(runtime: ToolRuntime[AgentRunContext]) -> str:
        """List valid Skill, MCP, and tool IDs, and the supported reasoning values for library drafts.

        Options report their kind and whether they are restricted to the project scheduler.
        """
        if _daily_session(runtime) is None:
            return _tool_error("该工具仅在每日助理会话中可用。")
        async with store.lock:
            library = await catalog.library()
        options = [
            {
                "id": option["id"],
                "name": option["name"],
                "kind": option["kind"],
                "description": option["description"],
                "orchestrator_only": option["id"] in ORCHESTRATOR_TOOLS,
            }
            for option in library["plugins"]
        ]
        return _json_result({
            "status": "ok",
            "options": options,
            "reasoning": REASONING_OPTIONS,
        })

    @tool(parse_docstring=True)
    async def draft_agent_template(
        name: Name,
        role: Name,
        instruction: Text,
        runtime: ToolRuntime[AgentRunContext],
        model: str = "",
        reasoning: Reasoning = "default",
        subagents_enabled: bool = True,
        skill_ids: list[str] | None = None,
        mcp_ids: list[str] | None = None,
        tool_ids: list[str] | None = None,
    ) -> str:
        """Prepare a new library agent template for user review in the daily chat.

        Returns a draft ID with status `pending`. The template enters the library when the user saves the draft.
        If the tool returns `error`, review its detail and correct the proposal.

        Args:
            name: Display name of the proposed template.
            role: Short description of the template's responsibility.
            instruction: Instructions for the Agent to follow when using the template.
            model: Exact model ID, or an empty string to inherit the default model.
            reasoning: Reasoning level from `list_library_options`. Defaults to `default`.
            subagents_enabled: Enable subagents for this template. Defaults to true.
            skill_ids: Exact Skill IDs from `list_library_options`. Omit for no Skills.
            mcp_ids: Exact MCP server IDs from `list_library_options`. Omit for no servers.
            tool_ids: Exact tool IDs from `list_library_options`. Omit for no project tools.
        """
        drafts = _daily_state(runtime)
        if drafts is None:
            return _tool_error("该工具仅在带有草稿存储的每日助理会话中可用。")
        values = {
            "name": name,
            "role": role,
            "instruction": instruction,
            "model": model,
            "reasoning": reasoning,
            "subagents_enabled": subagents_enabled,
        }
        for key, value in (
            ("skill_ids", skill_ids),
            ("mcp_ids", mcp_ids),
            ("tool_ids", tool_ids),
        ):
            if value is not None:
                values[key] = value
        try:
            payload = _validated_create_agent(catalog, values)
        except HTTPException as error:
            return _tool_error(error.detail)
        draft = _new_draft(
            kind="create_agent",
            target_agent_id=None,
            title=f"新建智能体：{payload['name']}",
            payload=payload,
            before=None,
        )
        drafts.append(draft)
        return _json_result({"id": draft["id"], "status": "pending"})

    @tool(parse_docstring=True)
    async def draft_agent_template_update(
        target_agent_id: str,
        runtime: ToolRuntime[AgentRunContext],
        instruction: Text | None = None,
        model: str | None = None,
        reasoning: Reasoning | None = None,
        subagents_enabled: bool | None = None,
        skill_ids: list[str] | None = None,
        mcp_ids: list[str] | None = None,
        tool_ids: list[str] | None = None,
    ) -> str:
        """Prepare settings changes for an existing library template. Use `read_library_agent` to inspect the target.

        Returns a draft ID with status `pending`. Changes apply when the user saves the draft. Omit any setting you
        want to keep. If the tool returns `error`, review its detail and correct the proposal.

        Args:
            target_agent_id: Exact saved template ID from `search_library` or `read_library_agent`.
            instruction: Complete replacement instructions for the template.
            model: Exact replacement model ID. Pass an empty string to inherit the default model.
            reasoning: Replacement reasoning level from `list_library_options`.
            subagents_enabled: Set true to enable subagents or false to disable them.
            skill_ids: Replacement list of Skill IDs from `list_library_options`. Pass an empty list to clear it.
            mcp_ids: Replacement list of MCP server IDs from `list_library_options`. Pass an empty list to clear it.
            tool_ids: Replacement list of tool IDs from `list_library_options`. Pass an empty list to clear it.
        """
        drafts = _daily_state(runtime)
        if drafts is None:
            return _tool_error("该工具仅在带有草稿存储的每日助理会话中可用。")
        async with store.lock:
            before = await catalog.template(target_agent_id)
        if before is None:
            return _tool_error(f"智能体不存在：{target_agent_id}")
        values = {
            "instruction": instruction,
            "model": model,
            "reasoning": reasoning,
            "subagents_enabled": subagents_enabled,
            "skill_ids": skill_ids,
            "mcp_ids": mcp_ids,
            "tool_ids": tool_ids,
        }
        changes = {key: value for key, value in values.items() if value is not None}
        try:
            payload = _validated_agent_settings(catalog, changes, agent_id=target_agent_id)
        except HTTPException as error:
            return _tool_error(error.detail)
        draft = _new_draft(
            kind="update_agent",
            target_agent_id=target_agent_id,
            title=f"更新智能体：{before['name']}",
            payload=payload,
            before=before,
        )
        drafts.append(draft)
        return _json_result({"id": draft["id"], "status": "pending"})

    @tool(parse_docstring=True)
    async def draft_agent_combination(
        name: Name,
        agent_ids: list[str],
        runtime: ToolRuntime[AgentRunContext],
    ) -> str:
        """Prepare a combination of existing library agents for user review in the daily chat.

        Returns a draft ID with status `pending`. The combination enters the library when the user saves the draft.

        Args:
            name: Display name of the proposed combination.
            agent_ids: List of 1 to 32 exact library agent IDs from `search_library`. Duplicate IDs are merged.
        """
        drafts = _daily_state(runtime)
        if drafts is None:
            return _tool_error("该工具仅在带有草稿存储的每日助理会话中可用。")
        try:
            payload = _validated_combination({"name": name, "agent_ids": agent_ids})
            async with store.lock:
                await _require_agents(catalog, payload["agent_ids"])
        except HTTPException as error:
            return _tool_error(error.detail)
        draft = _new_draft(
            kind="create_combination",
            target_agent_id=None,
            title=f"新建组合：{payload['name']}",
            payload=payload,
            before=None,
        )
        drafts.append(draft)
        return _json_result({"id": draft["id"], "status": "pending"})

    return [
        search_library,
        read_library_agent,
        read_library_combination,
        list_library_options,
        draft_agent_template,
        draft_agent_template_update,
        draft_agent_combination,
    ]


async def persist_library_drafts(
    store: ChatStore, job_id: int, drafts: list[dict]
) -> int:
    """Persist pending drafts inside the caller's successful-turn transaction."""
    if not drafts:
        return 0
    job = await store.one("SELECT session_id FROM jobs WHERE id = ?", (job_id,))
    if job is None:
        raise ValueError(f"找不到任务：{job_id}")
    created_at = timestamp()
    persisted = 0
    for draft in drafts:
        kind = draft.get("kind")
        status = draft.get("status")
        payload = draft.get("payload")
        before = draft.get("before")
        if (
            kind not in DRAFT_KINDS
            or status != "pending"
            or not isinstance(payload, dict)
            or (before is not None and not isinstance(before, dict))
        ):
            raise ValueError("库变更草稿格式无效")
        await store.execute(
            """INSERT OR IGNORE INTO library_drafts
               (id, session_id, job_id, kind, target_agent_id, title, payload, before, status, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                str(draft["id"]),
                job["session_id"],
                job_id,
                kind,
                draft.get("target_agent_id"),
                str(draft["title"]),
                json.dumps(payload, ensure_ascii=False),
                json.dumps(before, ensure_ascii=False) if before is not None else None,
                status,
                created_at,
            ),
        )
        persisted += 1
    return persisted


async def library_drafts_by_message(store: ChatStore, session_id: str) -> dict[str, list[dict]]:
    """Group committed draft records by their assistant message ID without taking the store lock."""
    rows = await store.all(
        """SELECT d.id, d.kind, d.target_agent_id, d.title, d.payload, d.before, d.status,
                  t.job_id
           FROM turns AS t
           JOIN jobs AS j
             ON j.id = t.job_id AND j.session_id = t.session_id AND j.status = 'completed'
           JOIN library_drafts AS d
             ON d.job_id = t.job_id AND d.session_id = t.session_id
           WHERE t.session_id = ?
           ORDER BY t.id, d.rowid""",
        (session_id,),
    )
    by_message: dict[str, list[dict]] = {}
    for row in rows:
        key = f"job-{row['job_id']}-assistant"
        by_message.setdefault(key, []).append(_public_draft(row))
    return by_message


async def _load_owned_draft(
    store: ChatStore, session_id: str, draft_id: str
) -> dict | None:
    return await store.one(
        """SELECT d.*
           FROM library_drafts AS d
           JOIN jobs AS j
             ON j.id = d.job_id AND j.session_id = d.session_id AND j.status = 'completed'
           WHERE d.id = ? AND d.session_id = ?""",
        (draft_id, session_id),
    )


def _finalized_decision(row: dict, action: str) -> dict | None:
    if row["status"] == "pending":
        return None
    expected = "save" if row["status"] == "applied" else "discard"
    if action == expected:
        return _public_draft(row)
    raise HTTPException(status_code=409, detail="该草稿已完成其他决定")


async def decide_library_draft(
    store: ChatStore,
    catalog: Catalog,
    session_id: str,
    draft_id: str,
    decision: LibraryDraftDecision,
) -> dict:
    """Finalize one owned draft, applying catalog changes only for an explicit save."""
    async with store.transaction():
        session = await store.one("SELECT deleted_at FROM sessions WHERE id = ?", (session_id,))
        if session and session["deleted_at"]:
            raise HTTPException(status_code=409, detail="会话已删除。")
        row = await _load_owned_draft(store, session_id, draft_id)
        if row is None:
            raise HTTPException(status_code=404, detail="草稿不存在")
        finalized = _finalized_decision(row, decision.action)
        if finalized is not None:
            return finalized

        if decision.action == "discard":
            await store.execute(
                "UPDATE library_drafts SET status = 'discarded', finalized_at = ? WHERE id = ?",
                (timestamp(), draft_id),
            )
            row["status"] = "discarded"
            return _public_draft(row)

        payload = decision.payload if decision.payload is not None else _decode_json(row["payload"])
        if not isinstance(payload, dict):
            raise HTTPException(status_code=422, detail="草稿 payload 必须是对象")

        if row["kind"] == "create_agent":
            validated = _validated_create_agent(catalog, payload)
            await catalog.create_template(validated)
        elif row["kind"] == "update_agent":
            target_agent_id = row["target_agent_id"]
            if not isinstance(target_agent_id, str) or not target_agent_id:
                raise HTTPException(status_code=422, detail="更新草稿缺少目标智能体")
            changes = _validated_agent_settings(catalog, payload, agent_id=target_agent_id)
            current = await catalog.template(target_agent_id)
            if current is None:
                raise HTTPException(
                    status_code=404, detail=f"智能体不存在：{target_agent_id}"
                )
            before = _decode_json(row["before"])
            if not isinstance(before, dict):
                raise HTTPException(status_code=409, detail="更新草稿缺少版本基线")
            missing = object()
            for field in changes:
                if current.get(field, missing) != before.get(field, missing):
                    raise HTTPException(
                        status_code=409,
                        detail=f"字段已在草稿创建后更新：{field}",
                    )
            updated = await catalog.configure_template(target_agent_id, changes)
            if updated is None:
                raise HTTPException(
                    status_code=404, detail=f"智能体不存在：{target_agent_id}"
                )
            validated = changes
        elif row["kind"] == "create_combination":
            validated = _validated_combination(payload)
            await _require_agents(catalog, validated["agent_ids"])
            await catalog.create_combination(
                validated["name"], validated["agent_ids"]
            )
        else:
            raise HTTPException(status_code=409, detail="不支持该草稿类型")

        encoded_payload = json.dumps(validated, ensure_ascii=False)
        await store.execute(
            """UPDATE library_drafts
               SET payload = ?, status = 'applied', finalized_at = ?
               WHERE id = ? AND status = 'pending'""",
            (encoded_payload, timestamp(), draft_id),
        )
        row["payload"] = encoded_payload
        row["status"] = "applied"
        return _public_draft(row)
