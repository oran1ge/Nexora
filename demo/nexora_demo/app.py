import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
import sys
from typing import Annotated, Literal, Self
from urllib.parse import quote
from uuid import UUID

import aiosqlite
from fastapi import FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from pydantic import BaseModel, Field, Json, StringConstraints, model_validator

from .attachments import (
    MAX_ATTACHMENTS,
    MAX_IMAGE_BYTES,
    AttachmentError,
    delete_pending_attachment,
    insert_attachment,
    load_attachment,
    save_attachment,
    stage_attachment,
)
from .branch_changes import (
    BranchChangeError,
    branch_changes,
    branch_file_diff,
    working_tree_changes,
    working_tree_file_diff,
)
from .catalog import Catalog
from .collaboration_plan import list_project_plans
from .config import DEMO_DIRECTORY, Settings
from .daily import DAILY_AGENT_ID, daily_folder
from .document_memory import (
    MAX_DOCUMENT_OFFSET, DocumentError, DocumentReview, RegisterDocument, list_document_versions, read_source,
    register_document, review_document,
)
from .library_drafts import LibraryDraftDecision, decide_library_draft, library_drafts_by_message
from .library_models import (
    AgentSettings, CreateAgent, CreateCombination, DailyAgentSettings, Name, Text, UpdateCombination, agent_changes,
    validate_plugins,
)
from .local_shell import workspace_directory
from .model_reasoning import ChatModelSelection
from .model_registry import ModelRegistry
from .model_settings_api import router as model_settings_router
from .project_files import (
    ProjectFileError,
    list_project_directory,
    preview_project_file,
)
from .project_workspace import FolderSelectionError, canonical_folder, pick_project_folder
from .rooms import RoomError, RoomService
from .runtime import AgentRuntime
from .scheduler import MessageDelivery, Scheduler, WorkflowConflict
from .session_references import referenced_tool_result
from .store import ChatStore, handoff_view
from .studio_api import open_from_job, request_from_job, router as studio_router
from .studio_jobs import StudioJobs
from .writing import WritingError, WritingService


MESSAGE_WAIT_SECONDS = 100.0


class CreateSession(BaseModel):
    agent_id: str
    project_id: str = "nexora"


class RenameSession(BaseModel):
    title: Name


class Prompt(BaseModel):
    content: Text
    artifact_id: str | None = None
    model_selection: ChatModelSelection | None = None


class SendMessage(Prompt):
    content: Annotated[str, StringConstraints(strip_whitespace=True, max_length=8000)] = ""
    attachment_ids: list[str] = Field(default_factory=list, max_length=MAX_ATTACHMENTS)
    wait: bool = True
    delivery: MessageDelivery = "queue"

    @model_validator(mode="after")
    def require_content(self) -> Self:
        if not self.content and not self.attachment_ids:
            raise ValueError("请输入文字或添加图片。")
        return self


class CreateProject(BaseModel):
    name: Name
    agent_ids: list[str] | None = Field(default=None, max_length=32)
    combination_id: str | None = None
    workspace_path: Annotated[str, StringConstraints(max_length=4096)] | None = None


class AddAgent(BaseModel):
    agent_id: str


class ProjectSettings(BaseModel):
    auto_add: bool | None = None
    workspace_path: Annotated[str, StringConstraints(max_length=4096)] | None = None

    @model_validator(mode="after")
    def validate_auto_add(self) -> Self:
        if "auto_add" in self.model_fields_set and self.auto_add is None:
            raise ValueError("自动补人必须为布尔值。")
        return self


class HandoffDecision(BaseModel):
    approve: bool


def required(item: dict | None, detail: str) -> dict:
    if item is None:
        raise HTTPException(status_code=404, detail=detail)
    return item


def create_app(settings: Settings | None = None) -> FastAPI:
    configuration = settings or Settings.load()
    web_directory = DEMO_DIRECTORY / "web" / "dist"

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        configuration.database.parent.mkdir(parents=True, exist_ok=True)
        async with (
            aiosqlite.connect(configuration.database, isolation_level=None) as connection,
            AsyncSqliteSaver.from_conn_string(str(configuration.database)) as checkpointer,
        ):
            connection.row_factory = aiosqlite.Row
            store = ChatStore(
                connection, context_experiment=configuration.context_experiment,
                handoff_context=configuration.handoff_context,
            )
            await store.setup()
            await checkpointer.setup()
            model_registry = ModelRegistry(store, configuration)
            await model_registry.setup()
            catalog = Catalog(
                store, configuration.model, configuration.mcp_connections, configuration.local_skill_roots,
                model_registry=model_registry,
            )
            await catalog.setup()
            runtime = AgentRuntime(configuration, store, checkpointer, catalog=catalog)
            scheduler = Scheduler(store, catalog, runtime)
            studio_jobs = StudioJobs(store)
            await studio_jobs.setup()
            rooms = RoomService(store, catalog, studio_jobs, runtime.generate_text)
            await rooms.setup()
            await store.attach_room_history()

            async def open_room(*args, **kwargs) -> dict:
                receipt = await open_from_job(store, rooms, *args, database=configuration.database, **kwargs)
                for session_id in {receipt.get("session_id"), receipt.get("requester_session_id")} - {None}:
                    scheduler.replies.refresh(session_id)
                return receipt

            async def request_room(*args, **kwargs) -> dict:
                receipt = await request_from_job(store, rooms, *args, database=configuration.database, **kwargs)
                scheduler.replies.refresh(receipt["session_id"])
                scheduler.wake()
                return receipt

            scheduler.room_opener = open_room
            scheduler.room_requester = request_room
            writing = WritingService(store, catalog, studio_jobs, rooms, runtime.generate_text)
            await writing.setup()

            async def room_finished(room: dict) -> None:
                origin = room["origin"] or {}
                for session_id in {origin.get("session_id"), origin.get("requester_session_id")} - {None}:
                    scheduler.replies.refresh(session_id)
                if origin.get("kind") == "session" and origin.get("job_id"):
                    session = await store.get_session(origin["session_id"])
                    if session and not session["deleted_at"]:
                        prompt = (
                            f"推演室回执\n{room['title']}\n\n讨论结论\n{room['summary']}\n\n"
                            "结合发起这次讨论的工作继续处理。请说明可以采用的结论和下一步。"
                        )
                        await store.enqueue(
                            session["id"], prompt, visible=False, report_failure=True,
                        )
                        scheduler.wake()

            rooms.on_finish = room_finished
            application.state.store = store
            application.state.catalog = catalog
            application.state.model_registry = model_registry
            application.state.scheduler = scheduler
            application.state.rooms = rooms
            application.state.writing = writing
            scheduler.start()
            studio_jobs.start()
            try:
                yield
            finally:
                await studio_jobs.close()
                await scheduler.close()

    application = FastAPI(title="Nexora 本地工作区", version="0.2.0", lifespan=lifespan)
    application.include_router(studio_router)
    application.include_router(model_settings_router)

    @application.exception_handler(WorkflowConflict)
    async def conflict(_request: Request, error: WorkflowConflict):
        return JSONResponse({"detail": str(error)}, status_code=409)

    @application.exception_handler(AttachmentError)
    async def attachment_error(_request: Request, error: AttachmentError):
        return JSONResponse({"detail": str(error)}, status_code=error.status_code)

    @application.exception_handler(FolderSelectionError)
    async def folder_error(_request: Request, error: FolderSelectionError):
        return JSONResponse({"detail": str(error)}, status_code=422)

    @application.exception_handler(WritingError)
    @application.exception_handler(RoomError)
    async def studio_error(_request: Request, error: WritingError | RoomError):
        return JSONResponse({"detail": str(error)}, status_code=error.status_code)

    async def session_or_404(session_id: str, *, active: bool = False) -> dict:
        session = required(await application.state.store.get_session(session_id), "会话不存在")
        if active and session.get("deleted_at"):
            raise WorkflowConflict("会话已删除。")
        return session

    async def daily_session_or_404(session_id: str) -> dict:
        session = await session_or_404(session_id, active=True)
        if session["project_id"] is not None:
            raise HTTPException(status_code=404, detail="日常对话不存在")
        return session

    def session_view(session: dict) -> dict:
        if session["project_id"] is not None:
            return session
        try:
            folder_available = daily_folder(configuration.database, session["id"]).is_dir()
        except (OSError, ValueError):
            folder_available = False
        return {**session, "folder_available": folder_available}

    async def transcript(session_id: str) -> dict:
        store = application.state.store
        async with store.lock:
            session = await session_or_404(session_id)
            messages = await store.messages(session_id)
            if session["project_id"] is None:
                drafts_by_message = await library_drafts_by_message(store, session_id)
                for message in messages:
                    if drafts := drafts_by_message.get(message["id"]):
                        message["library_drafts"] = drafts
            else:
                for room in await store.all(
                    """SELECT id, project_id, title, goal, status, summary,
                              CASE WHEN status = 'completed' THEN updated_at ELSE created_at END AS shown_at
                       FROM rooms WHERE project_id = ?
                       AND (json_extract(origin, '$.session_id') = ? OR json_extract(origin, '$.requester_session_id') = ?)
                       ORDER BY shown_at, id""",
                    (session["project_id"], session_id, session_id),
                ):
                    finished = room["status"] == "completed"
                    link = {key: room[key] for key in ("id", "title", "project_id")}
                    if not finished:
                        link["status"] = room["status"]
                    position = next((
                        index for index, message in enumerate(messages)
                        if message["created_at"] > room["shown_at"]
                    ), len(messages))
                    messages.insert(position, {
                        "id": f"room-{room['id']}", "role": "assistant",
                        "content": room["summary"] if finished else room["goal"],
                        "created_at": room["shown_at"], "artifact_id": None,
                        ("room_receipt" if finished else "room_session"): link,
                    })
            return {"session": session_view(session), "messages": messages}

    async def validate_templates(agent_ids: list[str]) -> None:
        for agent_id in dict.fromkeys(agent_ids):
            required(await application.state.catalog.template(agent_id), f"智能体不存在：{agent_id}")

    async def validate_artifact(project_id: str | None, artifact_id: str | None) -> None:
        if artifact_id:
            if project_id is None:
                raise WorkflowConflict("引用项目产物需要在对应的项目会话中发送。")
            required(
                await application.state.store.one(
                    "SELECT id FROM artifacts WHERE id = ? AND project_id = ?", (artifact_id, project_id)
                ),
                "该项目中找不到要引用的产物",
            )

    @application.get("/", include_in_schema=False)
    async def index():
        page = web_directory / "index.html"
        return FileResponse(page) if page.is_file() else RedirectResponse("/docs")

    @application.get("/api/workspace")
    async def workspace(project_id: str | None = None):
        store, catalog = application.state.store, application.state.catalog
        async with store.lock:
            projects = await catalog.projects()
            if project_id is not None:
                project = required(await catalog.project(project_id), "项目不存在")
            else:
                project = next((item for item in projects if item["id"] == "nexora"), projects[0] if projects else None)
                project_id = project["id"] if project else None
            sessions = await store.list_sessions(project_id) if project_id else []
            daily_sessions = await store.list_sessions(None)
            active = await store.active_orchestrator(project_id) if project_id else None
            busy = {session["agent_id"] for session in sessions if session["running"] or session["id"] == active}
            agents = await catalog.agents(project_id) if project_id else []
            model = await application.state.model_registry.workspace_view()
            return {
                "project": project,
                "projects": projects,
                "model": model,
                "daily": {
                    "agent": {
                        **(await catalog.daily_agent(default_model=model["id"])),
                        "running": any(s["running"] for s in daily_sessions),
                    },
                    "sessions": daily_sessions,
                },
                "agents": [{**agent, "running": agent["id"] in busy} for agent in agents],
                "sessions": sessions,
                "deleted_sessions": await store.list_deleted_sessions(project_id) if project_id else [],
                "collaborations": await store.all(
                    "SELECT * FROM collaborations WHERE project_id = ? ORDER BY rowid DESC", (project_id,)
                ),
                "plans": await list_project_plans(store, project_id) if project_id else [],
                "handoffs": [handoff_view(row) for row in await store.all(
                    """SELECT h.*, t.artifact_id AS result_artifact_id FROM handoffs h
                       LEFT JOIN jobs j ON j.handoff_id = h.id LEFT JOIN turns t ON t.job_id = j.id
                       WHERE h.project_id = ? ORDER BY h.rowid DESC""",
                    (project_id,),
                )],
                "artifacts": await store.all(
                    """SELECT id, name, kind, agent_id, session_id, collaboration_id, created_at, size
                       FROM artifacts WHERE project_id = ? ORDER BY rowid DESC""", (project_id,)
                ),
                "active_orchestrator_session_id": active,
                "archive_downloads": [{
                    "label": "下载历史写作资料",
                    "href": f"/api/projects/{quote(project_id, safe='')}/writing/archive",
                }] if project_id and await store.one(
                    "SELECT 1 FROM writing_works WHERE project_id = ?", (project_id,)
                ) else [],
            }

    @application.patch("/api/daily/agent")
    async def configure_daily_agent(data: DailyAgentSettings):
        store, catalog = application.state.store, application.state.catalog
        changes = validate_plugins(agent_changes(data), plugins=catalog.plugins)
        async with store.transaction():
            agent = await catalog.configure_daily_agent(changes)
            sessions = await store.list_sessions(None)
            return {**agent, "running": any(s["running"] for s in sessions)}

    @application.get("/api/library")
    async def library():
        async with application.state.store.lock:
            return await application.state.catalog.library()

    @application.get("/api/library/plugins/{plugin_id}")
    async def library_plugin(plugin_id: str):
        catalog = application.state.catalog
        return required(catalog.plugin_detail(plugin_id), "插件不存在")

    @application.post("/api/library/agents", status_code=201)
    async def create_library_agent(data: CreateAgent):
        catalog = application.state.catalog
        values = validate_plugins(data.model_dump(), plugins=catalog.plugins)
        async with application.state.store.transaction():
            return await catalog.create_template(values)

    @application.patch("/api/library/agents/{agent_id}")
    async def configure_library_agent(agent_id: str, data: AgentSettings):
        catalog = application.state.catalog
        changes = validate_plugins(agent_changes(data), agent_id=agent_id, plugins=catalog.plugins)
        async with application.state.store.transaction():
            return required(await catalog.configure_template(agent_id, changes), "智能体不存在")

    @application.delete("/api/library/agents/{agent_id}", status_code=204)
    async def delete_library_agent(agent_id: str):
        catalog = application.state.catalog
        async with application.state.store.transaction():
            template = required(await catalog.template(agent_id), "智能体不存在")
            if agent_id == "orchestrator":
                raise HTTPException(status_code=409, detail="调度 Agent 模板不能删除。")
            references = await catalog.template_references(agent_id)
            projects = [item["name"] for item in references["projects"] if item["deleted_at"] is None]
            combinations = [item["name"] for item in references["combinations"]]
            if projects or combinations:
                blockers = []
                if projects:
                    blockers.append("项目" + "、".join(f"「{name}」" for name in projects[:3]))
                if combinations:
                    blockers.append("组合" + "、".join(f"「{name}」" for name in combinations[:3]))
                raise HTTPException(
                    status_code=409,
                    detail=f"模板“{template['name']}”仍被{'；'.join(blockers)}引用，请先从项目和组合中移除后再删除。",
                )
            await catalog.delete_template(agent_id)
        return Response(status_code=204)

    @application.post("/api/library/combinations", status_code=201)
    async def create_combination(data: CreateCombination):
        catalog = application.state.catalog
        async with application.state.store.transaction():
            await validate_templates(data.agent_ids)
            combination = await catalog.create_combination(data.name, data.agent_ids)
            return await catalog.public_combination(combination)

    @application.patch("/api/library/combinations/{combination_id}")
    async def configure_combination(combination_id: str, data: UpdateCombination):
        catalog = application.state.catalog
        async with application.state.store.transaction():
            required(await catalog.combination(combination_id), "智能体组合不存在")
            await validate_templates(data.agent_ids)
            combination = required(await catalog.configure_combination(combination_id, data.agent_ids), "智能体组合不存在")
            return await catalog.public_combination(combination)

    @application.patch("/api/library/combinations/{combination_id}/agents/{agent_id}")
    async def configure_combination_member(combination_id: str, agent_id: str, data: AgentSettings):
        catalog = application.state.catalog
        changes = validate_plugins(agent_changes(data), agent_id=agent_id, plugins=catalog.plugins)
        async with application.state.store.transaction():
            return required(
                await catalog.configure_combination_member(combination_id, agent_id, changes),
                "组合里没有这个成员",
            )

    @application.delete("/api/library/combinations/{combination_id}", status_code=204)
    async def delete_combination(combination_id: str):
        catalog = application.state.catalog
        async with application.state.store.transaction():
            required(await catalog.combination(combination_id), "智能体组合不存在")
            await catalog.delete_combination(combination_id)
        return Response(status_code=204)

    @application.post("/api/projects", status_code=201)
    async def create_project(data: CreateProject):
        catalog = application.state.catalog
        workspace_path = canonical_folder(data.workspace_path)
        async with application.state.store.transaction():
            selected = data.agent_ids
            combination_id = data.combination_id if selected is None else None
            if combination_id:
                combination = required(await catalog.combination(combination_id), "智能体组合不存在")
                selected = combination["agent_ids"]
            await validate_templates(selected or [])
            return await catalog.create_project(
                data.name, selected or [], workspace_path=workspace_path, combination_id=combination_id,
            )

    async def active_project(project_id: str) -> dict:
        store, catalog = application.state.store, application.state.catalog
        async with store.lock:
            return required(await catalog.project(project_id), "项目不存在")

    def project_directory(project: dict) -> Path:
        configured = project["workspace_path"]
        return Path(configured) if configured else workspace_directory(configuration.database, project["id"])

    async def project_review_directory(project_id: str) -> Path:
        return project_directory(await active_project(project_id))

    @application.get("/api/projects/{project_id}/documents")
    async def project_documents(
        project_id: str, query: str = "", status: str = "", type: str = "", scope: str = "", tag: str = "",
        trust: str = "", document_id: str = "", source_path: str = "", offset: int = Query(0, ge=0, le=MAX_DOCUMENT_OFFSET),
        limit: int = Query(30, ge=1, le=100),
    ):
        await active_project(project_id)
        return await list_document_versions(
            application.state.store, project_id, query=query, status=status, type=type, scope=scope,
            tag=tag, trust=trust, document_id=document_id, source_path=source_path, offset=offset, limit=limit,
        )

    @application.post("/api/projects/{project_id}/documents", status_code=201)
    async def register_project_document(project_id: str, data: RegisterDocument):
        project = await active_project(project_id)
        workspace = project_directory(project)
        try:
            source = await asyncio.to_thread(read_source, workspace, data.path)
            return await register_document(
                application.state.store, project_id, source, workspace_path=project["workspace_path"],
            )
        except DocumentError as error:
            raise HTTPException(status_code=error.status_code, detail=str(error)) from error

    @application.patch("/api/projects/{project_id}/documents/{artifact_id}")
    async def decide_project_document(project_id: str, artifact_id: str, data: DocumentReview):
        try:
            return await review_document(application.state.store, project_id, artifact_id, data)
        except DocumentError as error:
            raise HTTPException(status_code=error.status_code, detail=str(error)) from error

    @application.get("/api/projects/{project_id}/branch-changes")
    async def project_branch_changes(project_id: str):
        directory = await project_review_directory(project_id)
        try:
            return await asyncio.to_thread(branch_changes, directory)
        except BranchChangeError as error:
            raise HTTPException(status_code=error.status_code, detail=str(error)) from error

    @application.get("/api/projects/{project_id}/branch-changes/file")
    async def project_branch_file_diff(project_id: str, path: str, revision: str | None = None):
        directory = await project_review_directory(project_id)
        try:
            return await asyncio.to_thread(branch_file_diff, directory, path, revision)
        except BranchChangeError as error:
            raise HTTPException(status_code=error.status_code, detail=str(error)) from error

    @application.get("/api/projects/{project_id}/working-tree-changes")
    async def project_working_tree_changes(project_id: str):
        directory = await project_review_directory(project_id)
        try:
            return await asyncio.to_thread(working_tree_changes, directory)
        except BranchChangeError as error:
            raise HTTPException(status_code=error.status_code, detail=str(error)) from error

    @application.get("/api/projects/{project_id}/working-tree-changes/file")
    async def project_working_tree_file_diff(project_id: str, path: str):
        directory = await project_review_directory(project_id)
        try:
            return await asyncio.to_thread(working_tree_file_diff, directory, path)
        except BranchChangeError as error:
            raise HTTPException(status_code=error.status_code, detail=str(error)) from error

    @application.get("/api/projects/{project_id}/files")
    async def project_files(project_id: str, directory: str = "."):
        workspace = await project_review_directory(project_id)
        try:
            return await asyncio.to_thread(list_project_directory, workspace, directory)
        except ProjectFileError as error:
            raise HTTPException(status_code=error.status_code, detail=str(error)) from error

    @application.get("/api/projects/{project_id}/files/preview")
    async def project_file_preview(project_id: str, path: str):
        workspace = await project_review_directory(project_id)
        try:
            return await asyncio.to_thread(preview_project_file, workspace, path)
        except ProjectFileError as error:
            raise HTTPException(status_code=error.status_code, detail=str(error)) from error

    @application.patch("/api/projects/{project_id}")
    async def configure_project(project_id: str, data: ProjectSettings):
        store, catalog = application.state.store, application.state.catalog
        changes = data.model_dump(exclude_unset=True)
        if "workspace_path" in changes:
            changes["workspace_path"] = canonical_folder(changes["workspace_path"])
        async with store.transaction():
            project = required(await catalog.project(project_id), "项目不存在")
            if changes:
                project.update(changes)
                await store.execute(
                    "UPDATE projects SET auto_add = ?, workspace_path = ? WHERE id = ?",
                    (int(project["auto_add"]), project["workspace_path"], project_id),
                )
        application.state.scheduler.wake()
        return project

    @application.delete("/api/projects/{project_id}")
    async def delete_project(project_id: str):
        return required(await application.state.scheduler.delete_project(project_id), "项目不存在")

    @application.post("/api/project-folders/pick")
    async def choose_project_folder(request: Request):
        if sys.platform != "darwin" or not request.client or request.client.host not in {"127.0.0.1", "::1"}:
            raise HTTPException(status_code=409, detail="请在运行 Nexora 的 Mac 上选择，或直接填写路径。")
        if request.headers.get("content-type", "").split(";", 1)[0] != "application/json":
            raise HTTPException(status_code=415, detail="请从 Nexora 的文件夹选择按钮打开。")
        return {"path": await pick_project_folder()}

    @application.post("/api/projects/{project_id}/agents", status_code=201)
    async def add_project_agent(project_id: str, data: AddAgent):
        catalog = application.state.catalog
        async with application.state.store.transaction():
            required(await catalog.project(project_id), "项目不存在")
            agent = required(await catalog.add_agent(project_id, data.agent_id), "智能体不存在")
        application.state.scheduler.wake()
        return agent

    @application.patch("/api/projects/{project_id}/agents/{agent_id}")
    async def configure_agent(project_id: str, agent_id: str, data: AgentSettings):
        catalog = application.state.catalog
        changes = validate_plugins(agent_changes(data), agent_id=agent_id, plugins=catalog.plugins)
        async with application.state.store.transaction():
            return required(
                await catalog.configure(project_id, agent_id, changes), "项目里的智能体不存在"
            )

    @application.post("/api/projects/{project_id}/agents/{agent_id}/sync-template")
    async def sync_project_agent(project_id: str, agent_id: str):
        catalog = application.state.catalog
        async with application.state.store.transaction():
            return required(
                await catalog.sync_from_template(project_id, agent_id), "找不到项目实例或对应模板。",
            )

    async def validate_project_session_target(project_id: str, agent_id: str) -> None:
        required(await application.state.catalog.agent(project_id, agent_id), "项目里的智能体不存在")
        if agent_id == "orchestrator" and await application.state.store.active_orchestrator(project_id):
            raise WorkflowConflict("调度 Agent 正在工作，请打开当前调度会话")

    @application.post("/api/sessions", status_code=201)
    async def create_session(data: CreateSession):
        store = application.state.store
        async with store.transaction():
            await validate_project_session_target(data.project_id, data.agent_id)
            return await store.create_session(data.project_id, data.agent_id)

    @application.post("/api/daily/sessions", status_code=201)
    async def create_daily_session():
        store = application.state.store
        async with store.transaction():
            return session_view(await store.create_session(None, DAILY_AGENT_ID))

    @application.post(
        "/api/sessions/first-message",
        status_code=201,
        max_body_size=MAX_ATTACHMENTS * MAX_IMAGE_BYTES + 128 * 1024,
        form_limits={"max_files": MAX_ATTACHMENTS, "max_fields": 7},
    )
    async def create_session_with_message(
        session_id: Annotated[UUID, Form()],
        content: Annotated[str, Form(max_length=8000)] = "",
        project_id: Annotated[str | None, Form()] = None,
        agent_id: Annotated[str | None, Form()] = None,
        mode: Annotated[Literal["chat", "collaboration"], Form()] = "chat",
        artifact_id: Annotated[str | None, Form()] = None,
        model_selection: Annotated[Json[ChatModelSelection] | None, Form()] = None,
        images: Annotated[list[UploadFile] | None, File()] = None,
    ):
        identifier = str(session_id)
        content = content.strip()
        images = images or []
        if not content and not images:
            raise HTTPException(status_code=422, detail="请输入文字或添加图片。")
        if mode == "collaboration":
            if project_id is None or images:
                raise HTTPException(status_code=422, detail="请在项目中使用文字发起协作。")
            agent_id = "orchestrator"
        elif project_id is None:
            agent_id = DAILY_AGENT_ID
        if agent_id is None:
            raise HTTPException(status_code=422, detail="请选择接收消息的智能体。")

        store = application.state.store
        scheduler = application.state.scheduler
        async with AsyncExitStack() as stack:
            attachments = []
            for image in images:
                data = await image.read(MAX_IMAGE_BYTES + 1)
                attachments.append(await stack.enter_async_context(stage_attachment(
                    configuration.database, identifier, filename=image.filename or "图片", content=data,
                )))
            async with store.transaction():
                if await store.get_session(identifier):
                    raise WorkflowConflict("首条消息已提交，请打开会话继续。")
                if project_id is not None:
                    await validate_project_session_target(project_id, agent_id)
                await validate_artifact(project_id, artifact_id)
                selection = await scheduler.validate_chat_model(model_selection)
                await store.create_session(
                    project_id, agent_id, title=None if content else "图片对话", session_id=identifier,
                )
                collaboration_id = None
                if mode == "collaboration":
                    collaboration_id = await scheduler.delegation.create_collaboration({
                        "project_id": project_id, "session_id": identifier, "prompt": content,
                    })
                job_id = await store.enqueue(
                    identifier, content, collaboration_id=collaboration_id,
                    artifact_id=artifact_id, report_failure=True, model_selection=selection,
                )
                for position, attachment in enumerate(attachments):
                    await insert_attachment(store, attachment, job_id=job_id, position=position)
        scheduler.wake()
        return await transcript(identifier)

    @application.patch("/api/daily/sessions/{session_id}/library-drafts/{draft_id}")
    async def decide_daily_library_draft(session_id: str, draft_id: str, decision: LibraryDraftDecision):
        await daily_session_or_404(session_id)
        return await decide_library_draft(
            application.state.store, application.state.catalog, session_id, draft_id, decision,
        )

    @application.post("/api/daily/sessions/{session_id}/open-folder")
    async def open_daily_folder(session_id: str, request: Request):
        await daily_session_or_404(session_id)
        if sys.platform != "darwin" or not request.client or request.client.host not in {"127.0.0.1", "::1"}:
            raise HTTPException(status_code=409, detail="请在运行 Nexora 的 Mac 上打开会话文件夹。")
        try:
            folder = daily_folder(configuration.database, session_id)
        except (OSError, ValueError):
            raise HTTPException(status_code=409, detail="会话文件夹不可用。") from None
        if not folder.is_dir():
            raise HTTPException(status_code=404, detail="这条会话还没有生成文件。")
        try:
            finder = await asyncio.create_subprocess_exec(
                "/usr/bin/open", str(folder), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
            )
            if await finder.wait() != 0:
                raise HTTPException(status_code=500, detail="无法在 Finder 中打开会话文件夹。")
        except OSError:
            raise HTTPException(status_code=500, detail="无法在 Finder 中打开会话文件夹。") from None
        return {"opened": True}

    @application.patch("/api/sessions/{session_id}")
    async def rename_session(session_id: str, data: RenameSession):
        store = application.state.store
        async with store.transaction():
            session = await session_or_404(session_id, active=True)
            await store.execute(
                "UPDATE sessions SET custom_title = ?, title_job_id = NULL WHERE id = ?", (data.title, session_id),
            )
        return session_view({**session, "title": data.title})

    @application.delete("/api/sessions/{session_id}")
    async def delete_session(session_id: str):
        deleted = await application.state.scheduler.delete_session(session_id)
        return session_view(required(deleted, "会话不存在"))

    @application.get("/api/sessions/{session_id}/messages")
    async def get_messages(session_id: str):
        return await transcript(session_id)

    @application.get("/api/sessions/{session_id}/handoffs/{handoff_id}/tool-results/{result_id}")
    async def get_referenced_tool_result(session_id: str, handoff_id: str, result_id: str):
        store = application.state.store
        async with store.lock:
            await session_or_404(session_id)
            result = await referenced_tool_result(store, session_id, result_id, handoff_id)
        return {"content": required(result, "交接中没有该工具结果")["content"]}

    @application.get("/api/sessions/{session_id}/changes/{job_id}")
    async def get_file_change(session_id: str, job_id: int, path: str):
        store = application.state.store
        async with store.lock:
            await session_or_404(session_id)
            job = await store.one("SELECT id, session_id FROM jobs WHERE id = ?", (job_id,))
            if job is None or job["session_id"] != session_id:
                raise HTTPException(status_code=404, detail="本轮变更不存在")
            diff = await store.file_diff(job_id, path)
        if diff is None:
            raise HTTPException(status_code=404, detail="该文件在本轮没有变更")
        return diff

    @application.get("/api/sessions/{session_id}/events")
    async def session_events(session_id: str):
        await session_or_404(session_id, active=True)
        return StreamingResponse(
            application.state.scheduler.replies.events(session_id),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @application.post(
        "/api/sessions/{session_id}/attachments",
        status_code=201,
        max_body_size=MAX_IMAGE_BYTES + 64 * 1024,
        form_limits={"max_files": 1, "max_fields": 0},
    )
    async def upload_chat_attachment(session_id: str, file: UploadFile):
        await session_or_404(session_id, active=True)
        if file.size is not None and file.size > MAX_IMAGE_BYTES:
            raise AttachmentError("图片不能超过 5 MiB。", 413)
        return await save_attachment(
            application.state.store, configuration.database, session_id,
            filename=file.filename or "图片", content=await file.read(MAX_IMAGE_BYTES + 1),
        )

    @application.get("/api/sessions/{session_id}/attachments/{attachment_id}")
    async def chat_attachment(session_id: str, attachment_id: str):
        try:
            attachment, content = await load_attachment(
                application.state.store, configuration.database, session_id, attachment_id,
            )
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="图片附件不存在。") from None
        return Response(
            content, media_type=attachment["mime_type"],
            headers={"Cache-Control": "private", "X-Content-Type-Options": "nosniff"},
        )

    @application.delete("/api/sessions/{session_id}/attachments/{attachment_id}", status_code=204)
    async def remove_pending_chat_attachment(session_id: str, attachment_id: str):
        await session_or_404(session_id, active=True)
        await delete_pending_attachment(application.state.store, configuration.database, session_id, attachment_id)
        return Response(status_code=204)

    @application.post("/api/sessions/{session_id}/messages")
    async def send_message(session_id: str, data: SendMessage):
        session = await session_or_404(session_id, active=True)
        await validate_artifact(session["project_id"], data.artifact_id)
        job_id = await application.state.scheduler.enqueue_chat(
            session, data.content, data.artifact_id,
            report_failure=not data.wait, attachment_ids=data.attachment_ids, delivery=data.delivery,
            model_selection=data.model_selection,
        )
        if data.wait:
            store = application.state.store
            deadline = asyncio.get_running_loop().time() + MESSAGE_WAIT_SECONDS
            while asyncio.get_running_loop().time() < deadline:
                async with store.lock:
                    job = await store.one("SELECT status, error FROM jobs WHERE id = ?", (job_id,))
                if job and job["status"] == "completed":
                    return await transcript(session_id)
                if job and job["status"] in {"failed", "cancelled"}:
                    raise HTTPException(status_code=502 if job["status"] == "failed" else 409, detail=job["error"])
                await asyncio.sleep(0.05)
            async with store.transaction():
                await store.execute("UPDATE jobs SET report_failure = 1 WHERE id = ?", (job_id,))
        return JSONResponse(await transcript(session_id), status_code=202)

    @application.post("/api/sessions/{session_id}/stop")
    async def stop_session(session_id: str, handoff_id: str | None = None):
        await session_or_404(session_id, active=True)
        status = await application.state.scheduler.stop_session(session_id, handoff_id=handoff_id)
        return {"stopped": status is not None, "paused": status == "paused"}

    @application.post("/api/sessions/{session_id}/collaborations", status_code=202)
    async def start_collaboration(session_id: str, data: Prompt):
        session = await session_or_404(session_id, active=True)
        await validate_artifact(session["project_id"], data.artifact_id)
        return await application.state.scheduler.start_collaboration(
            session, data.content, data.artifact_id, model_selection=data.model_selection,
        )

    @application.post("/api/collaborations/{collaboration_id}/stop")
    async def stop_collaboration(collaboration_id: str):
        return required(await application.state.scheduler.stop_collaboration(collaboration_id), "协作不存在")

    @application.post("/api/collaborations/{collaboration_id}/resume")
    async def resume_collaboration(collaboration_id: str):
        return required(await application.state.scheduler.resume(collaboration_id), "协作不存在")

    @application.post("/api/handoffs/{handoff_id}/decision")
    async def decide(handoff_id: str, data: HandoffDecision):
        return handoff_view(required(await application.state.scheduler.decide(handoff_id, data.approve), "交接不存在"))

    @application.post("/api/handoffs/{handoff_id}/resume")
    async def resume_handoff(handoff_id: str):
        return {"resumed": await application.state.scheduler.resume_handoff(handoff_id)}

    @application.get("/api/artifacts/{artifact_id}")
    async def artifact(artifact_id: str):
        return required(
            await application.state.store.one("SELECT * FROM artifacts WHERE id = ?", (artifact_id,)), "产物不存在"
        )

    if web_directory.is_dir():
        application.mount("/", StaticFiles(directory=web_directory, html=True), name="web")
    return application


app = create_app()
