import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
import json
import logging
from pathlib import Path
import sqlite3
from time import monotonic
from uuid import uuid4

from langchain.agents.middleware import AgentMiddleware
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.config import get_stream_writer
from langgraph.types import Command

from .catalog import Catalog
from .context_treatment import audit
from .collaboration_plan import PlanRejected, TodoChange, read_plan, recent_plan_dispatches, update_plan
from .delegation import DelegationRejected, check_for_new_user_input, running_orchestrator_job
from .document_memory import REGISTRATION_TOOLS, DocumentError, list_document_versions, read_source, register_document
from .file_changes import FileChangeCapture
from .local_shell import RISK_MARKER
from .local_skills import LocalSkill
from .mcp_connections import MCP_TOOL_LABELS
from .plugins import COORDINATION_TOOLS, CURATED_SKILLS, PROJECT_TOOLS, TOOL_DETAILS, skill_content
from .process import Activity, ActivityStatus
from .project_files import build_project_file_tools, common_read_roots
from .rooms import RoomError
from .session_references import (
    RESULT_PREVIEW_CHARS,
    SESSION_RESULT_REFLECTION_CHARS,
    archive_tool_result,
    referenced_tool_result,
)
from .store import ChatStore, handoff_file_inputs
from .studio_api import TemporaryRoomParticipant


ARTIFACT_DEFAULT_CHARS = 12_000
ARTIFACT_MAX_PAGE_CHARS = 20_000
HANDOFF_DEFAULT_LIMIT = 20
HANDOFF_MAX_LIMIT = 50
HANDOFF_TASK_CHARS = 500
HANDOFF_RESULT_CHARS = 1_200
SKILL_PAGE_CHARS = 20_000
log = logging.getLogger(__name__)


def bounded_integer(value, *, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(value)
    except (TypeError, ValueError):
        value = default
    return min(max(value, minimum), maximum)


def bounded_page_size(value, *, default: int, maximum: int) -> int:
    try:
        value = int(value)
    except (TypeError, ValueError):
        return default
    if value <= 0:
        return default
    return min(value, maximum)


DAILY_TOOL_LABELS = {
    "search_library": "搜索智能体库",
    "read_library_agent": "读取模板配置",
    "read_library_combination": "读取组合配置",
    "list_library_options": "查看可用配置",
    "draft_agent_template": "起草新模板",
    "draft_agent_template_update": "起草模板变更",
    "draft_agent_combination": "起草智能体组合",
    "write_daily_file": "写入会话文件",
}


@dataclass(frozen=True)
class AgentRunContext:
    job_id: int
    can_delegate: bool
    delegate: Callable[..., Awaitable[dict]]
    handoff_status: Callable[[str, str], Awaitable[dict]]
    session_id: str | None = None
    attachment_ids: tuple[str, ...] = ()
    daily_session_id: str | None = None
    library_drafts: list[dict] = field(default_factory=list)
    pending_handoff_checks: set[str] = field(default_factory=set)
    open_room: Callable[..., Awaitable[dict]] | None = None
    request_room: Callable[..., Awaitable[dict]] | None = None
    can_open_room: bool = False
    loaded_skills: set[str] = field(default_factory=set)
    room_request: dict | None = None
    requester_session_id: str | None = None
    file_changes: FileChangeCapture = field(default_factory=FileChangeCapture)
    file_write_tasks: set[asyncio.Task] = field(default_factory=set)
    reflected_document_paths: set[str] = field(default_factory=set)
    prior_user_messages: tuple[HumanMessage, ...] = ()


def build_skill_reader(skill_ids: list[str], local_skills: dict[str, LocalSkill] | None = None) -> BaseTool | None:
    local_skills = local_skills or {}
    enabled_skills = set(skill_ids) & (CURATED_SKILLS.keys() | local_skills.keys())
    if not enabled_skills:
        return None

    @tool(parse_docstring=True)
    def read_agent_skill(
        skill_id: str, path: str = "SKILL.md", offset: int = 0,
        runtime: ToolRuntime[AgentRunContext] = None,
    ) -> str:
        """Read text from an enabled Skill. Follow the continuation offset if one is returned.

        A single read of the complete nonblank `SKILL.md` from offset 0 records the Skill as loaded for this run.

        Args:
            skill_id: Exact ID from the enabled Skills listed for this Agent.
            path: Defaults to `SKILL.md`. For a local Skill, this can also be a relative text reference from the manifest.
            offset: Zero-based offset in characters, default 0. A page contains up to 20,000 characters.
        """
        if skill_id not in enabled_skills:
            return "该技能尚未在此智能体启用。"
        if offset < 0:
            return "请使用非负的字符偏移量。"
        if local := local_skills.get(skill_id):
            content = local.read(path)
        else:
            content = skill_content(skill_id) if path == "SKILL.md" else None
        if content is None:
            return "无法读取该技能文件，请核对技能内的相对引用。"
        end = offset + SKILL_PAGE_CHARS
        page = content[offset:end]
        if (
            runtime is not None
            and path == "SKILL.md"
            and offset == 0
            and end >= len(content)
            and page.strip()
        ):
            runtime.context.loaded_skills.add(skill_id)
        return page + (f"\n\n[继续读取时使用 offset={end}]" if end < len(content) else "")

    return read_agent_skill


async def queued_room_request(store: ChatStore, job_id: int) -> dict | None:
    row = await store.one(
        """SELECT id, title, goal, participant_ids_json, materials_json, note,
                  requester_session_id
           FROM room_requests WHERE scheduler_job_id = ?""",
        (job_id,),
    )
    if row is None:
        return None
    return {
        "id": row["id"],
        "title": row["title"],
        "goal": row["goal"],
        "participant_ids": json.loads(row["participant_ids_json"]),
        "materials": json.loads(row["materials_json"]),
        "note": row["note"],
        "requester_session_id": row["requester_session_id"],
    }


def build_project_tools(
    store: ChatStore, agent: dict, workspace: Path, *, allow_delegation: bool,
    local_skills: dict[str, LocalSkill] | None = None,
    catalog: Catalog | None = None,
    create_workspace: bool = True,
    allow_room_open: bool = True,
    include_session_reader: bool = False,
    eager_documents: bool = False,
    reflect_session_result: Callable[[dict], Awaitable[str | None]] | None = None,
) -> list:
    project_id = agent["project_id"]
    local_skills = local_skills or {}
    enabled_skills = set(agent["skill_ids"]) & (CURATED_SKILLS.keys() | local_skills.keys())
    enabled_tools = set(agent["tool_ids"])
    is_orchestrator = agent["id"] == "orchestrator"
    can_open_room = (
        allow_room_open and is_orchestrator
        and "room-launch" in enabled_skills and "start_project_room" in enabled_tools
    )

    @tool
    async def project_overview() -> str:
        """Read this project's name, workspace path, member Agent IDs and roles, and artifact count.

        When delegation is available, `library_candidates` lists templates that can be requested as project members.
        """
        async with store.lock:
            project = await store.one(
                "SELECT name FROM projects WHERE id = ?", (project_id,)
            )
            members = await store.all(
                """SELECT agent_id AS id, json_extract(configuration, '$.name') AS name,
                          json_extract(configuration, '$.role') AS role
                   FROM project_agents WHERE project_id = ? ORDER BY rowid""",
                (project_id,),
            )
            count = await store.one(
                "SELECT count(*) AS total FROM artifacts WHERE project_id = ?", (project_id,)
            )
            available = await store.all(
                """SELECT l.id, json_extract(l.configuration, '$.name') AS name,
                          json_extract(l.configuration, '$.role') AS role FROM library_agents l
                   WHERE NOT EXISTS (SELECT 1 FROM project_agents p WHERE p.project_id = ? AND p.agent_id = l.id)
                   ORDER BY l.rowid LIMIT 32""",
                (project_id,),
            ) if allow_delegation else []
        return json.dumps(
            {"project": project["name"] if project else None, "members": members, "workspace_path": str(workspace),
             "library_candidates": available, "artifacts": count["total"] if count else 0},
            ensure_ascii=False,
        )

    @tool(parse_docstring=True)
    async def list_project_artifacts(
        query: str = "", documents: bool = False, status: str = "accepted", type: str = "",
        scope: str = "", tag: str = "", trust: str = "", document_id: str = "", offset: int = 0,
    ) -> str:
        """Find stored project artifacts or discover registered document versions by metadata.

        Document mode returns up to 12 version records and `has_more`. Use a record's `artifact_id`
        to read, delegate, or attach that fixed version. Use `list_shared_documents` to find live Markdown and its YAML.

        Args:
            query: Case-insensitive substring of an artifact name, or of the title, summary, or document ID in document mode.
                Empty matches all names or metadata.
            documents: Set true for registered document metadata. The default false returns up to 12 artifacts by name.
            status: Document mode only. Default `accepted` selects the latest accepted version per document, or all accepted
                versions for a specified document_id. Also accepts `draft`, `in_review`, `archived`, or an empty string for all.
            type: Document mode only. Exact YAML type to filter on, or empty for any type.
            scope: Document mode only. Match a YAML scope label, or leave empty for any scope.
            tag: Document mode only. Match a YAML tag, or leave empty for any tag.
            trust: Document mode only. Filter by `unverified` or `verified`, or leave empty for either.
            document_id: Document mode only. Exact YAML id from a document's metadata, or empty for all documents.
            offset: Document mode only. Number of results to skip, starting at 0. Advance by 12 while `has_more` is true.
        """
        if documents:
            page = await list_document_versions(
                store, project_id, query=query, status=status, type=type, scope=scope, tag=tag, trust=trust,
                document_id=document_id, offset=max(0, offset), limit=12,
            )
            return json.dumps(page, ensure_ascii=False)
        async with store.lock:
            rows = await store.all(
                """SELECT id, name, kind, size, created_at FROM artifacts
                   WHERE project_id = ? AND instr(lower(name), lower(?)) > 0
                   ORDER BY rowid DESC LIMIT 12""",
                (project_id, query.strip()[:120]),
            )
        return json.dumps(rows, ensure_ascii=False)

    @tool(parse_docstring=True)
    async def register_project_document(path: str, runtime: ToolRuntime[AgentRunContext]) -> str:
        """Register the current Markdown body as a fixed project artifact. A new version starts as `draft` and `unverified`.

        Returns version metadata including `artifact_id`. The user controls adoption and verification in the project file
        preview. Registering identical content again returns the existing version. Increment the YAML version for changed content.

        Args:
            path: Project-relative Markdown path in both your read and write scopes. Begin the file with YAML frontmatter
                containing id, type, title, summary, and a positive integer version, followed by a nonempty Markdown body.
                Optional keys are owner, tags, scope, updated_at, and dependencies. Use document-id@version to pin a dependency.
        """
        if not REGISTRATION_TOOLS <= enabled_tools:
            return json.dumps({"error": "登记文档需要读取和写入项目文件的权限。"}, ensure_ascii=False)
        try:
            roots = common_read_roots([agent.get("file_read_roots"), agent.get("file_write_roots")])
            source = await asyncio.to_thread(read_source, workspace, path, roots)
            result = await register_document(
                store, project_id, source, agent_id=agent["id"], session_id=runtime.context.session_id,
                job_id=runtime.context.job_id, workspace_path=None if create_workspace else str(workspace), read_roots=roots,
            )
        except DocumentError as error:
            result = {"error": str(error)}
        return json.dumps(result, ensure_ascii=False)

    @tool(parse_docstring=True)
    async def read_project_artifact(artifact_id: str, offset: int = 0, limit: int = 0) -> str:
        """Read one page of a fixed current-project artifact, including the Markdown body of a registered version.

        Continue with `next_offset` when `has_more` is true. Use `read_project_file` for the live workspace copy.

        Args:
            artifact_id: Exact ID from `list_project_artifacts` or `register_project_document`, or a handoff's `result_artifact_id`.
            offset: Zero-based character offset. Start at 0 or pass the previous page's `next_offset`.
            limit: Characters per page. Defaults to 12,000 when omitted or non-positive and is capped at 20,000.
        """
        async with store.lock:
            artifact = await store.one(
                "SELECT name, content FROM artifacts WHERE project_id = ? AND id = ?", (project_id, artifact_id)
            )
        if artifact is None:
            return "当前项目中找不到该产物。"
        content = artifact["content"]
        total = len(content)
        start = min(bounded_integer(offset, default=0, minimum=0, maximum=total), total)
        page_limit = bounded_page_size(
            limit, default=ARTIFACT_DEFAULT_CHARS, maximum=ARTIFACT_MAX_PAGE_CHARS
        )
        end = min(start + page_limit, total)
        return json.dumps(
            {
                **artifact,
                "content": content[start:end],
                "offset": start,
                "limit": page_limit,
                "total_characters": total,
                "next_offset": end if end < total else None,
                "has_more": end < total,
            },
            ensure_ascii=False,
        )

    @tool(parse_docstring=True)
    async def list_project_handoffs(collaboration_id: str = "", limit: int = 0) -> str:
        """List recent project handoffs with their status, result summaries, file paths, and result artifact IDs when available.

        Args:
            collaboration_id: Exact collaboration ID from a dispatch receipt or handoff. Empty lists across the project.
            limit: Number of handoffs. Defaults to 20 when omitted or non-positive and is capped at 50.
        """
        page_limit = bounded_page_size(
            limit, default=HANDOFF_DEFAULT_LIMIT, maximum=HANDOFF_MAX_LIMIT
        )
        collaboration_id = str(collaboration_id or "").strip()[:200]
        async with store.lock:
            if collaboration_id and await store.one(
                "SELECT id FROM collaborations WHERE project_id = ? AND id = ?",
                (project_id, collaboration_id),
            ) is None:
                return json.dumps(
                    {
                        "handoffs": [],
                        "count": 0,
                        "limit": page_limit,
                        "has_more": False,
                        "collaboration_id": collaboration_id,
                        "error": "当前项目中找不到该协作。",
                    },
                    ensure_ascii=False,
                )
            statement = """SELECT h.id AS handoff_id, h.collaboration_id, h.todo_id, h.source_agent_id,
                                  h.target_agent_id, h.target_session_id, h.status, h.reason, h.error,
                                  t.reply, a.id AS result_artifact_id, h.input_file_paths_json
                           FROM handoffs h
                           LEFT JOIN handoff_replies t ON t.handoff_id = h.id
                           LEFT JOIN artifacts a ON a.id = t.artifact_id AND a.project_id = h.project_id
                           WHERE h.project_id = ?"""
            values: tuple = (project_id,)
            if collaboration_id:
                statement += " AND h.collaboration_id = ?"
                values += (collaboration_id,)
            statement += " ORDER BY h.rowid DESC LIMIT ?"
            rows = await store.all(statement, (*values, page_limit + 1))
        has_more = len(rows) > page_limit
        handoffs = []
        for row in rows[:page_limit]:
            result_summary = (row["reply"] or row["error"] or "").strip()
            handoffs.append(
                {
                    "handoff_id": row["handoff_id"],
                    "collaboration_id": row["collaboration_id"],
                    "todo_id": row["todo_id"],
                    "source_agent_id": row["source_agent_id"],
                    "target_agent_id": row["target_agent_id"],
                    "target_session_id": row["target_session_id"],
                    "status": row["status"],
                    "task_summary": row["reason"].strip()[:HANDOFF_TASK_CHARS],
                    "result_summary": result_summary[:HANDOFF_RESULT_CHARS] or None,
                    **handoff_file_inputs(row),
                    **({"result_artifact_id": row["result_artifact_id"]} if row["result_artifact_id"] else {}),
                }
            )
        payload = {
            "handoffs": handoffs,
            "count": len(handoffs),
            "limit": page_limit,
            "has_more": has_more,
        }
        if collaboration_id:
            payload["collaboration_id"] = collaboration_id
        return json.dumps(payload, ensure_ascii=False)

    @tool(parse_docstring=True)
    async def read_session_tool_result(
        result_id: str, runtime: ToolRuntime[AgentRunContext], offset: int = 0, limit: int = ARTIFACT_DEFAULT_CHARS,
    ) -> str:
        """Read an excerpt of an archived tool result accessible through the current Handoff.

        The result includes the tool name, content, and a `next_offset` for any remaining text.

        Args:
            result_id: Exact archived tool result ID from the session reference in the Handoff.
            offset: Zero-based character offset, default 0. Continue with the previous page's `next_offset`.
            limit: Characters per page. Defaults to 12,000 when omitted or non-positive and is capped at 20,000.
        """
        context = runtime.context
        async with store.lock:
            result = await referenced_tool_result(store, context.session_id or "", result_id)
            if result is None:
                return json.dumps({"error": "当前交接没有这个历史工具结果。"}, ensure_ascii=False)
            task = await store.one("SELECT prompt FROM jobs WHERE id = ?", (context.job_id,))

        total_characters = result["characters"]
        offset = bounded_integer(offset, default=0, minimum=0, maximum=total_characters)
        limit = bounded_page_size(limit, default=ARTIFACT_DEFAULT_CHARS, maximum=ARTIFACT_MAX_PAGE_CHARS)
        content = result["content"][offset:offset + limit]
        next_offset = offset + len(content)
        response = {
            "result_id": result_id, "tool_name": result["tool_name"], "content": content,
            "total_characters": total_characters,
            "next_offset": next_offset if next_offset < total_characters else None,
        }
        if (
            reflect_session_result and result["source_session_id"] != context.session_id
            and len(content) > SESSION_RESULT_REFLECTION_CHARS
        ):
            note = await reflect_session_result({
                "task": task["prompt"][:2_000] if task else "",
                "source_session_id": result["source_session_id"],
                "result_id": result_id,
                "tool_name": result["tool_name"],
                "arguments": json.loads(result["arguments_json"]),
                "returned_characters": len(content),
                "result_excerpt": content[:RESULT_PREVIEW_CHARS],
            })
            if note:
                reflection_id = await store.save_read_reflection(context.job_id, note)
                response["reflection"] = note
                runtime.stream_writer(Activity(
                    reflection_id, "reflection", "跨会话读取反思", "completed", note,
                ))
        return json.dumps(response, ensure_ascii=False)

    @tool(parse_docstring=True)
    async def delegate_project_agent(
        agent_id: str, task: str, runtime: ToolRuntime[AgentRunContext], artifact_id: str | None = None,
        todo_id: str | None = None, target_session_id: str | None = None, new_session: bool = False,
        dispatch_key: str | None = None, input_file_paths: list[str] | None = None,
        reference_session_id: str | None = None,
        dispatch_reflection: str | None = None,
    ) -> str:
        """Dispatch a real task and return a receipt with `handoff_id` and status. `queued` means the task is scheduled.
        Dispatching to a busy session interrupts its current turn so the new task can run first.
        Use `new_session` for independent work that can run in parallel.
        `needs_confirmation` means adding the target member awaits user approval.
        The member's final reply is delivered to this session in a later turn.
        Finish independent work, then call `wait_for_handoff_report` on its own when the next step depends on a report.

        Args:
            agent_id: Target Agent ID from the members or library candidates in `project_overview`.
            task: Work for the member, up to 8,000 characters. Include a destination path here if a specific file is requested.
            artifact_id: Optional exact ID of a fixed current-project artifact to attach.
            todo_id: Optional saved item ID from this coordinator session's `read_project_plan`.
            target_session_id: Existing session of the chosen Agent, from `list_project_agent_sessions` or an earlier receipt.
                Omit when new_session is true.
            new_session: Set true to open a separate session. If both session options are omitted, a matching prior session can be reused.
            dispatch_key: Optional 1 to 128 character key within this turn. Reuse it with the same inputs for retries.
                Use a distinct key for an intentional repeat.
            input_file_paths: Absolute paths within the project workspace to pass as live inputs.
            reference_session_id: Optional same-project session ID whose recent turns provide background when session references are enabled.
            dispatch_reflection: Optional handoff rationale used when dispatch reflection is enabled, capped at 1,000 characters.
        """
        try:
            result = await runtime.context.delegate(
                runtime.context.job_id, agent_id, task, artifact_id, todo_id=todo_id,
                target_session_id=target_session_id, new_session=new_session, dispatch_key=dispatch_key,
                workspace=workspace, input_file_paths=input_file_paths,
                reference_session_id=reference_session_id, dispatch_reflection=dispatch_reflection,
            )
        except DelegationRejected as error:
            result = {"error": str(error)}
        return json.dumps(result, ensure_ascii=False)

    @tool(return_direct=True)
    async def wait_for_handoff_report(runtime: ToolRuntime[AgentRunContext]) -> str:
        """End this coordinator turn when further work depends on a handoff report.

        Call on its own after finishing independent work. It returns immediately with the waiting state for
        this collaboration, including when there is no pending report. A member report resumes the session in a later turn.
        """
        async with store.lock:
            job = await running_orchestrator_job(store, runtime.context.job_id)
            handoff = await store.one(
                """SELECT h.status, r.id IS NOT NULL AS report_queued FROM handoffs h
                   JOIN collaborations c ON c.id = h.collaboration_id AND c.project_id = h.project_id
                   LEFT JOIN jobs r ON r.report_handoff_id = h.id AND r.session_id = h.source_session_id
                     AND r.status = 'queued'
                   WHERE h.collaboration_id = ? AND h.project_id = ? AND h.source_session_id = ?
                     AND h.stage = 'delegated_task' AND c.mode = 'delegated' AND c.status = 'running'
                     AND c.orchestrator_session_id = h.source_session_id
                     AND (h.status IN ('queued', 'delivered', 'paused', 'needs_confirmation') OR r.id IS NOT NULL)
                   ORDER BY report_queued DESC, h.status = 'needs_confirmation' LIMIT 1""",
                (job["collaboration_id"], project_id, job["session_id"]),
            )
        if handoff is None:
            return "当前调度会话没有待接收的成员回执。"
        if handoff["report_queued"]:
            return "成员回执已入队，当前会话接下来会处理。"
        if handoff["status"] == "needs_confirmation":
            return "派发正在等待确认。确认后，成员的回执会自动送回当前会话。"
        if handoff["status"] == "paused":
            return "成员任务已暂停，继续任务并完成后，回执会自动送回当前会话。"
        return "任务已派发，成员的回执会自动送回当前会话。"

    @tool
    async def read_project_plan(runtime: ToolRuntime[AgentRunContext]) -> str:
        """Read this coordinator session's saved items and IDs, current revision, and recent task dispatch receipts.

        A new plan has revision 0. Pass the returned revision to `update_project_plan`.
        """
        session_id = runtime.context.session_id
        async with store.lock:
            plan = await read_plan(store, session_id)
            receipts = await recent_plan_dispatches(store, project_id, session_id, 30)
        return json.dumps({**plan, "recent_dispatches": receipts}, ensure_ascii=False)

    @tool(parse_docstring=True)
    async def update_project_plan(
        expected_revision: int, changes: list[TodoChange], runtime: ToolRuntime[AgentRunContext],
    ) -> str:
        """Save one batch of changes to this coordinator session's plan and return the new revision and items.

        If the revision is stale, call `read_project_plan` again and apply the intended changes to the latest plan.

        Args:
            expected_revision: The revision returned by `read_project_plan`, or 0 when creating a plan.
            changes: To add an item, supply title and omit id. Its default status is pending. To edit an item,
                supply its saved id and only the fields to change. Position is zero-based.
                Set status to cancelled to keep the item and its dispatch history.
        """
        try:
            async with store.transaction():
                job = await running_orchestrator_job(store, runtime.context.job_id)
                await check_for_new_user_input(store, job)
                result = await update_plan(store, job["session_id"], expected_revision, changes)
        except (PlanRejected, DelegationRejected) as error:
            result = {"error": str(error)}
        return json.dumps(result, ensure_ascii=False)

    @tool(parse_docstring=True)
    async def list_project_agent_sessions(agent_id: str, query: str = "") -> str:
        """Find current-project sessions for an Agent, including user-created sessions.

        Returns up to 20 sessions. Narrow the query if `has_more` is true.

        Args:
            agent_id: Exact project member ID from `project_overview`.
            query: Case-insensitive substring of a session title or ID. Empty matches all sessions for the Agent.
        """
        needle = query.strip().casefold()
        async with store.lock:
            sessions = await store.list_sessions(project_id)
        matches = [session for session in sessions if session["agent_id"] == agent_id and (
            needle in session["title"].casefold() or needle in session["id"].casefold()
        )]
        return json.dumps({"sessions": matches[:20], "has_more": len(matches) > 20}, ensure_ascii=False)

    @tool(parse_docstring=True)
    async def get_project_handoff(handoff_id: str, runtime: ToolRuntime[AgentRunContext]) -> str:
        """Check a handoff's status and get the member's final reply when available.

        Reports return automatically. Use `wait_for_handoff_report` when the next step depends on a pending report.

        Args:
            handoff_id: Exact ID from a dispatch receipt, a plan's recent dispatches, or `list_project_handoffs`.
        """
        context = runtime.context
        result = await context.handoff_status(project_id, handoff_id)
        if allow_delegation:
            if (
                result.get("stage") == "delegated_task"
                and result.get("source_session_id") == context.session_id
                and result.get("status") in {"queued", "delivered", "paused"}
            ):
                context.pending_handoff_checks.add(handoff_id)
            else:
                context.pending_handoff_checks.discard(handoff_id)
        return json.dumps(result, ensure_ascii=False)

    @tool(parse_docstring=True)
    async def list_project_room_skills(temporary_template_ids: list[str] | None = None) -> str:
        """List project members and the Room Organizer with their enabled Skill IDs and descriptions.

        Use the options for each role to select participants and Skills for the current discussion.

        Args:
            temporary_template_ids: Optional exact library template IDs to inspect for temporary participants.
        """
        async with store.lock:
            members = await catalog.agents(project_id)
            organizer = await catalog.room_organizer(project_id)
            templates = []
            for template_id in dict.fromkeys(temporary_template_ids or []):
                if template := await catalog.template(template_id):
                    templates.append(await catalog.public_agent(template))

        def role_options(member: dict) -> dict:
            return {
                "id": member["id"], "name": member["name"], "role": member["role"],
                "skills": [
                    {"id": skill_id, "description": catalog.plugins[skill_id]["description"]}
                    for skill_id in member["skill_ids"]
                ],
            }

        return json.dumps({
            "members": [role_options(member) for member in members],
            "organizer": role_options(organizer) if organizer is not None else None,
            "temporary_templates": [role_options(template) for template in templates],
        }, ensure_ascii=False)

    @tool(parse_docstring=True)
    async def start_project_room(
        title: str, goal: str, participant_agent_ids: list[str], runtime: ToolRuntime[AgentRunContext],
        artifact_ids: list[str] | None = None, file_paths: list[str] | None = None,
        materials: list[dict] | None = None,
        participant_skill_ids: dict[str, list[str]] | None = None,
        organizer_skill_ids: list[str] | None = None,
        temporary_participants: list[TemporaryRoomParticipant] | None = None,
    ) -> str:
        """Open a discussion room as the project scheduler. You must first successfully call
        `read_agent_skill(skill_id='room-launch')` and read the complete `SKILL.md` from offset 0 in the same run.
        Returns a receipt with `room_id` and status. The conclusion returns in a later turn.

        Args:
            title: Short room title.
            goal: Discussion question and the decision or deliverable the room should produce.
            participant_agent_ids: Exact project member IDs from `list_project_room_skills`.
                Pass an empty list for a room made up of temporary participants.
            artifact_ids: Optional exact IDs of fixed current-project artifacts or registered versions to attach.
            file_paths: Optional readable project-relative file paths to snapshot for the discussion.
                Use an excerpt in materials for a file over 20,000 characters.
            materials: Optional inline materials with title and content, plus optional source and path.
            participant_skill_ids: Map each invited Agent ID to the Skill IDs you choose for this discussion.
                Use that Agent's enabled options from `list_project_room_skills`.
                An empty or omitted selection uses the room discussion Skill alone.
            organizer_skill_ids: Skill IDs you choose from the `room-organizer` options for this discussion.
                An empty or omitted selection uses the room organization Skill alone.
            temporary_participants: Optional room-only roles. Each has a library template ID, display name,
                role-specific instruction, and Skill IDs chosen from that template's enabled options.
                Provide `instruction_paths` for the project files used to prepare each role's instruction.
        """
        context = runtime.context
        if agent["id"] != "orchestrator" or not context.can_open_room:
            return json.dumps({"error": "当前执行入口不能发起项目推演室。"}, ensure_ascii=False)
        if "room-launch" not in context.loaded_skills:
            return json.dumps(
                {"error": "请先通过 read_agent_skill(skill_id='room-launch') 成功读取开房 Skill。"},
                ensure_ascii=False,
            )
        if context.open_room is None:
            return json.dumps({"error": "当前执行入口不支持开设推演室。"}, ensure_ascii=False)
        if artifact_ids and "read_project_artifact" not in agent["tool_ids"]:
            return json.dumps({"error": "读取项目产物的权限尚未启用。"}, ensure_ascii=False)
        if file_paths and "read_project_file" not in agent["tool_ids"]:
            return json.dumps({"error": "读取项目文件的权限尚未启用。"}, ensure_ascii=False)
        if context.room_request:
            combined = [*(context.room_request.get("materials") or []), *(materials or [])]
            materials = list({
                (item.get("title"), item.get("source"), item.get("content"), item.get("path")): item for item in combined
            }.values())
        try:
            receipt = await context.open_room(
                context.job_id, title, goal, participant_agent_ids, artifact_ids or [],
                file_paths=file_paths or [], materials=materials or [],
                requester_session_id=context.requester_session_id,
                request_id=context.room_request["id"] if context.room_request else None,
                participant_skill_ids=participant_skill_ids,
                organizer_skill_ids=organizer_skill_ids,
                temporary_participants=temporary_participants,
            )
        except RoomError as error:
            receipt = {"error": str(error)}
        return json.dumps(receipt, ensure_ascii=False)

    @tool(parse_docstring=True)
    async def request_project_room(
        title: str, goal: str, runtime: ToolRuntime[AgentRunContext],
        participant_agent_ids: list[str] | None = None, artifact_ids: list[str] | None = None,
        file_paths: list[str] | None = None, materials: list[dict] | None = None,
        note: str | None = None,
    ) -> str:
        """Submit a room proposal to the project's scheduling Agent for a decision.

        Returns a request receipt with `request_id` and request status, normally `queued`. The scheduler handles launch.

        Args:
            title: Short title for the proposed room.
            goal: Discussion question and the decision or deliverable the room should produce.
            participant_agent_ids: Optional suggested project member IDs from `project_overview`.
            artifact_ids: Optional exact IDs of fixed current-project artifacts or registered versions to propose as materials.
            file_paths: Optional readable project-relative file paths to snapshot for the proposal.
                Use an excerpt in materials for a file over 20,000 characters.
            materials: Optional inline materials with title and content, plus optional source and path.
            note: Optional context for the scheduler's decision.
        """
        context = runtime.context
        if agent["id"] == "orchestrator":
            return json.dumps({"error": "调度 Agent 应直接准备并使用开房工具。"}, ensure_ascii=False)
        if context.request_room is None:
            return json.dumps({"error": "当前执行入口不支持提交开房请求。"}, ensure_ascii=False)
        if artifact_ids and "read_project_artifact" not in agent["tool_ids"]:
            return json.dumps({"error": "读取项目产物的权限尚未启用。"}, ensure_ascii=False)
        if file_paths and "read_project_file" not in agent["tool_ids"]:
            return json.dumps({"error": "读取项目文件的权限尚未启用。"}, ensure_ascii=False)
        try:
            receipt = await context.request_room(
                context.job_id, title, goal, participant_agent_ids or [], artifact_ids or [],
                file_paths=file_paths or [], materials=materials or [], note=note or "",
            )
        except RoomError as error:
            receipt = {"error": str(error)}
        return json.dumps(receipt, ensure_ascii=False)

    candidates = [
        project_overview,
        list_project_artifacts,
        read_project_artifact,
        register_project_document,
        list_project_handoffs,
        *build_project_file_tools(
            workspace,
            create_workspace=create_workspace,
            read_roots=agent.get("file_read_roots"),
            write_roots=agent.get("file_write_roots"),
        ),
    ]
    if can_open_room:
        candidates.append(start_project_room)
    if allow_room_open and not is_orchestrator:
        candidates.append(request_project_room)
    if is_orchestrator:
        candidates.append(get_project_handoff)
        if allow_delegation:
            candidates.extend((delegate_project_agent, read_project_plan, update_project_plan, list_project_agent_sessions))
    tools = [registered for registered in candidates if registered.name in enabled_tools]
    if eager_documents:
        tools = [
            registered.model_copy(update={
                "description": registered.description.replace(
                    " Use `list_shared_documents` to find live Markdown and its YAML.", "",
                ),
            }) if registered.name == "list_project_artifacts" else registered
            for registered in tools if registered.name != "list_shared_documents"
        ]
    if can_open_room and catalog is not None:
        tools.append(list_project_room_skills)
    if include_session_reader and not is_orchestrator:
        tools.append(read_session_tool_result)
    if any(registered.name == "delegate_project_agent" for registered in tools):
        tools.append(wait_for_handoff_report)
    if (skill_reader := build_skill_reader(agent["skill_ids"], local_skills)) is not None:
        tools.append(skill_reader)
    return tools


class HandoffPollingMiddleware(AgentMiddleware):
    async def awrap_model_call(self, request, handler):
        response = await handler(request)
        pending = request.runtime.context.pending_handoff_checks
        if not pending or len(response.result) != 1:
            return response
        message = response.result[0]
        if isinstance(message, AIMessage) and message.tool_calls and not message.invalid_tool_calls and all(
            call["name"] == "get_project_handoff"
            and isinstance(call["args"].get("handoff_id"), str)
            and call["args"]["handoff_id"] in pending
            for call in message.tool_calls
        ):
            return AIMessage(content="任务已派发，成员的回执会自动送回当前会话。")
        return response


class ToolActivityMiddleware(AgentMiddleware):
    def __init__(self, store: ChatStore | None = None):
        self.store = store

    async def awrap_tool_call(self, request, handler):
        key = request.tool_call["name"]
        label = {
            "read_agent_skill": "读取启用的 Skill", "task": "子代理", "wait_for_handoff_report": "等待成员回执",
            "read_session_tool_result": "读取历史工具结果",
            "list_project_room_skills": "查看推演室可选 Skill",
        }.get(key, PROJECT_TOOLS.get(key))
        label = DAILY_TOOL_LABELS.get(key, label)
        label = MCP_TOOL_LABELS.get(key, label)
        if label is None:
            return await handler(request)

        call_id = f"tool-{uuid4().hex}"
        detail = TOOL_DETAILS.get(key, "")
        if key == "read_agent_skill":
            detail = "读取智能体已启用的技能指引。"
        if key == "task":
            description = request.tool_call["args"].get("description")
            detail = description.strip()[:240] if isinstance(description, str) else "执行已分配的子任务。"
        if key in MCP_TOOL_LABELS:
            server_id = request.tool_call["args"].get("server_id")
            if isinstance(server_id, str) and server_id:
                detail = f"MCP 服务 {server_id[:63]}"
            else:
                detail = "读取已启用的 MCP 服务。"
        writer = get_stream_writer()
        started = monotonic()
        writer(Activity(call_id, "tool", label, "running", detail))
        status: ActivityStatus = "failed"
        result_id = None
        try:
            result = await handler(request)
            message = result if isinstance(result, ToolMessage) else None
            if isinstance(result, Command) and isinstance(result.update, dict):
                message = next((
                    item for item in result.update.get("messages", ())
                    if isinstance(item, ToolMessage) and item.tool_call_id == request.tool_call["id"]
                ), None)
            if message is None or message.status != "error":
                status = "completed"
            if message is not None and isinstance(message.content, str):
                if key == "execute":
                    if message.status == "error":
                        status = "failed"
                        detail = message.content.strip()[:240] or "Bash 调用失败。"
                    elif isinstance(message.artifact, dict):
                        exit_code = message.artifact.get("exit_code")
                        if isinstance(exit_code, int):
                            status = "completed" if exit_code == 0 else "failed"
                            detail = f"Bash 退出码 {exit_code}"
                elif key == "write_daily_file" and RISK_MARKER in message.content:
                    status, detail = "failed", "危险命令或路径已标记，执行已停止。"
                elif key in {
                    "delegate_project_agent", "get_project_handoff", "list_project_handoffs",
                    "start_project_room", "request_project_room",
                } or (
                    key in DAILY_TOOL_LABELS or key in COORDINATION_TOOLS
                ):
                    try:
                        receipt = json.loads(message.content)
                    except ValueError:
                        receipt = {}
                    if isinstance(receipt, dict):
                        if receipt.get("status") == "error":
                            status, detail = "failed", "工具输入或结果校验失败。"
                        elif receipt.get("error") and not receipt.get("status"):
                            status, detail = "failed", receipt["error"]
                        elif receipt.get("status") == "needs_confirmation":
                            detail = "项目成员加入申请正在等待用户确认。"
                        elif key == "delegate_project_agent":
                            detail = "已登记交接，任务将由目标会话执行。"
            context = getattr(request.runtime, "context", None)
            if context is not None:
                audit(
                    "tool_result", job_id=context.job_id, session_id=context.session_id,
                    tool_name=key, tool_call_id=call_id, status=status,
                    arguments=request.tool_call["args"], result=message.content if message is not None else None,
                )
            if (
                self.store is not None and context is not None and message is not None
                and key != "read_session_tool_result"
            ):
                content = (
                    message.content if isinstance(message.content, str)
                    else json.dumps(message.content, ensure_ascii=False)
                )
                try:
                    await archive_tool_result(
                        self.store, context.job_id, call_id, key, request.tool_call["args"], content, status,
                    )
                    result_id = call_id
                except sqlite3.Error:
                    log.exception("Could not archive tool result for job %s", context.job_id)
            return result
        finally:
            writer(Activity(call_id, "tool", label, status, detail, round((monotonic() - started) * 1000), result_id))
