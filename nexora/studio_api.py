import asyncio
from difflib import unified_diff
from hashlib import sha256
import json
from pathlib import Path
import subprocess
from typing import Annotated
from urllib.parse import quote
from uuid import uuid4

from fastapi import APIRouter, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, StringConstraints, ValidationError

from .library_models import Name
from .local_shell import workspace_directory
from .project_files import build_project_file_tools, common_read_roots
from .rooms import RoomError, normalize_room_skill_ids
from .store import short_title, timestamp


router = APIRouter(prefix="/api/projects/{project_id}")
Brief = Annotated[str, StringConstraints(strip_whitespace=True, max_length=16_000)]
DraftBody = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=35_000)]
NonemptyBrief = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=16_000)]
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
ModelId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
ProjectFilePath = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4096)]


class Revision(BaseModel):
    expected_revision: int = Field(ge=0)


class WorkInput(Revision):
    title: Name
    premise: Brief = ""
    outline: Brief = ""
    canon: Brief = ""


class SceneInput(BaseModel):
    chapter: Name
    title: Name
    brief: Brief


class SceneUpdate(SceneInput, Revision):
    pass


class DraftRequest(Revision):
    note: Brief = ""
    rehearsal_room_id: Identifier | None = None


class DraftEdit(Revision):
    content: DraftBody
    draft_id: Identifier | None = None
    context_version: Identifier


class DraftSelection(BaseModel):
    draft_id: Identifier


class ReviewRequest(DraftSelection):
    organizer_model: ModelId | None = None


class ChapterReviewRequest(BaseModel):
    chapter: Name
    organizer_model: ModelId | None = None


class Character(BaseModel):
    name: Name
    instruction: NonemptyBrief


class RehearsalRequest(Revision):
    characters: list[Character] = Field(min_length=1, max_length=12)
    organizer_model: ModelId | None = None


class Participant(BaseModel):
    agent_id: Identifier
    name: Name | None = None
    instruction: Brief | None = None
    template: bool = False


class TemporaryRoomParticipant(BaseModel):
    template_id: Identifier = Field(description="Exact library template ID from list_project_room_skills.")
    name: Name = Field(description="Display name for this participant in this room.")
    instruction: NonemptyBrief = Field(description="Role instructions included in this participant's model context.")
    instruction_paths: list[ProjectFilePath] = Field(
        default_factory=list, max_length=12,
        description="Project-relative files used to prepare these instructions. Access is checked for this role.",
    )
    skill_ids: list[Identifier] = Field(
        default_factory=list, max_length=32, description="Enabled template Skill IDs selected for this participant.",
    )


class Material(BaseModel):
    title: Name
    content: NonemptyBrief
    source: Brief | None = None
    path: ProjectFilePath | None = None


class CreateRoom(BaseModel):
    title: Name
    goal: NonemptyBrief
    participants: list[Participant] = Field(min_length=1, max_length=16)
    materials: list[Material] = Field(default_factory=list, max_length=12)
    artifact_ids: list[Identifier] = Field(default_factory=list, max_length=12)
    file_paths: list[ProjectFilePath] = Field(default_factory=list, max_length=12)
    source_session_id: Identifier | None = None
    organizer_model: ModelId | None = None
    request_id: Identifier | None = None


class RoomRequest(BaseModel):
    title: Name
    goal: NonemptyBrief
    participants: list[Participant] = Field(default_factory=list, max_length=16)
    materials: list[Material] = Field(default_factory=list, max_length=12)
    artifact_ids: list[Identifier] = Field(default_factory=list, max_length=12)
    file_paths: list[ProjectFilePath] = Field(default_factory=list, max_length=12)
    note: Brief = ""


class Direction(BaseModel):
    content: NonemptyBrief


async def _room_artifact(store, project_id: str, artifact_id: str, *, include_content: bool) -> dict:
    columns = "name, content" if include_content else "name"
    artifact = await store.one(
        f"SELECT {columns} FROM artifacts WHERE id = ? AND project_id = ?", (artifact_id, project_id),
    )
    if artifact is None:
        raise RoomError("找不到选中的项目产物。", 404)
    return artifact


async def artifact_materials(store, project_id: str, artifact_ids: list[str]) -> list[dict]:
    materials = []
    for artifact_id in dict.fromkeys(artifact_ids):
        artifact = await _room_artifact(store, project_id, artifact_id, include_content=True)
        materials.append({
            "title": artifact["name"], "content": artifact["content"] or "（空产物）", "source": artifact_id,
        })
    return materials


def _material_values(values: list) -> list[dict]:
    if len(values) > 12:
        raise RoomError("一次最多附带 12 份材料。", 422)
    result = []
    try:
        for value in values:
            material = value if isinstance(value, Material) else Material.model_validate(value)
            result.append(material.model_dump())
    except (TypeError, ValidationError):
        raise RoomError("材料需要包含标题、正文和可选来源。", 422) from None
    return result


async def _source_from_job_locked(store, job_id: int, *, orchestrator_only: bool = False) -> dict:
    role_filter = " AND s.agent_id = 'orchestrator'" if orchestrator_only else ""
    source = await store.one(
        f"""SELECT j.id AS job_id, s.id, s.project_id, s.agent_id, p.workspace_path,
                  a.configuration AS agent_configuration
           FROM jobs j
           JOIN sessions s ON s.id = j.session_id
           JOIN projects p ON p.id = s.project_id
           LEFT JOIN project_agents a ON a.project_id = s.project_id AND a.agent_id = s.agent_id
           WHERE j.id = ? AND j.status = 'running' AND s.deleted_at IS NULL AND p.deleted_at IS NULL{role_filter}""",
        (job_id,),
    )
    if source is None:
        if orchestrator_only:
            raise RoomError("只有项目调度 Agent 的正在执行会话可以发起推演室。", 403)
        raise RoomError("推演室需要一个正在执行的项目会话。")
    try:
        source["agent"] = json.loads(source.pop("agent_configuration"))
    except (TypeError, ValueError):
        source["agent"] = {}
    return source


async def _room_participant_configurations(catalog, project_id: str, participants: list[Participant]) -> list[dict]:
    configurations = []
    for agent_id, template in dict.fromkeys((item.agent_id, item.template) for item in participants):
        agent = await (catalog.template(agent_id) if template else catalog.agent(project_id, agent_id))
        if agent is None:
            message = f"模板 {agent_id} 不存在。" if template else f"项目中没有 Agent {agent_id}。"
            raise RoomError(message, 404)
        configurations.append(agent)
    return configurations


async def _source_snapshot_root(rooms, source: dict, database) -> Path:
    source_tools = set(source["agent"].get("tool_ids", ()))
    if "read_project_file" not in source_tools:
        raise RoomError("来源 Agent 未启用读取项目文件，不能附带文件快照。", 403)
    project = await rooms.catalog.project(source["project_id"])
    if project is None:
        raise RoomError("项目不存在", 404)
    if project["workspace_path"]:
        return Path(project["workspace_path"])
    if database is not None:
        return workspace_directory(Path(database), source["project_id"])
    raise RoomError("项目没有可读取的工作目录。", 422)


async def _snapshot_settings(rooms, source: dict, participants: list[Participant], database) -> tuple[Path, list[str] | None]:
    root = await _source_snapshot_root(rooms, source, database)
    scopes = [source["agent"].get("file_read_roots")]
    organizer = await rooms.catalog.agent(source["project_id"], "room-organizer")
    if organizer is None:
        organizer = await rooms.catalog.template("room-organizer")
    if organizer is not None:
        scopes.append(organizer.get("file_read_roots"))
    for participant in await _room_participant_configurations(rooms.catalog, source["project_id"], participants):
        if "read_project_file" not in set(participant.get("tool_ids", ())):
            raise RoomError(f"参与者 {participant['id']} 未启用读取项目文件。", 403)
        scopes.append(participant.get("file_read_roots"))
    return root, common_read_roots(scopes)


async def _validate_artifact_access(
    rooms, source: dict, participants: list[Participant], artifact_ids: list[str],
) -> None:
    if not artifact_ids:
        return
    if "read_project_artifact" not in set(source["agent"].get("tool_ids", ())):
        raise RoomError("来源 Agent 未启用读取项目产物，不能附带产物。", 403)
    for participant in await _room_participant_configurations(rooms.catalog, source["project_id"], participants):
        if "read_project_artifact" not in set(participant.get("tool_ids", ())):
            raise RoomError(f"参与者 {participant['id']} 未启用读取项目产物。", 403)


def _validate_material_paths(root: Path, paths: list[str], read_roots: list[str] | None) -> None:
    if not paths:
        return
    tools = build_project_file_tools(root, create_workspace=False, read_roots=read_roots)
    tool = next(reader for reader in tools if reader.name == "read_project_file")
    for path in dict.fromkeys(paths):
        try:
            raw = tool.invoke({"path": path, "limit": 1})
            entry = json.loads(raw)
        except Exception as error:
            raise RoomError(f"来源 Agent 或参与者不能读取材料「{path}」。", 403) from error
        if (
            not isinstance(entry, dict)
            or entry.get("path") != path
            or not isinstance(entry.get("content"), str)
            or not isinstance(entry.get("total_characters"), int)
        ):
            raise RoomError(f"来源 Agent 或参与者不能读取材料「{path}」。", 403)


async def _validate_instruction_sources(
    rooms, source: dict, profiles: list[TemporaryRoomParticipant], database,
) -> None:
    file_backed = [profile for profile in profiles if profile.instruction_paths]
    if not file_backed:
        return
    root = await _source_snapshot_root(rooms, source, database)
    for profile in file_backed:
        template = await rooms.catalog.template(profile.template_id)
        if template is None:
            raise RoomError(f"模板 {profile.template_id} 不存在。", 404)
        if "read_project_file" not in template.get("tool_ids", ()):
            raise RoomError(f"临时参与者 {profile.name} 的模板未启用读取项目文件。", 403)
        scopes = common_read_roots([source["agent"].get("file_read_roots"), template.get("file_read_roots")])
        _validate_material_paths(root, profile.instruction_paths, scopes)


async def _existing_room_for_dispatch(
    store, project_id: str, job_id: int, dispatch_key: str, skill_selection_key: str, *, allow_legacy: bool,
) -> dict | None:
    return await store.one(
        """SELECT id, status, title, origin FROM rooms WHERE project_id = ?
           AND json_extract(origin, '$.job_id') = ? AND json_extract(origin, '$.dispatch_key') = ?
           AND (json_extract(origin, '$.skill_selection_key') = ?
                OR (? AND json_extract(origin, '$.skill_selection_key') IS NULL))
           ORDER BY json_extract(origin, '$.skill_selection_key') IS NULL DESC LIMIT 1""",
        (project_id, job_id, dispatch_key, skill_selection_key, allow_legacy),
    )


async def _request_for_open_locked(store, request_id: str, source: dict) -> dict:
    request = await store.one(
        """SELECT id, project_id, requester_session_id, scheduler_session_id,
                  status, room_id, artifact_ids_json
           FROM room_requests WHERE id = ?""",
        (request_id,),
    )
    if (
        request is None or request["project_id"] != source["project_id"]
        or request["scheduler_session_id"] != source["id"]
    ):
        raise RoomError("开房请求与当前调度会话不匹配。", 404)
    return request


async def _replay_opened_request(rooms, request: dict, skill_selection_key: str, *, allow_legacy: bool) -> dict:
    if not request["room_id"]:
        raise RoomError("已处理的开房请求缺少房间记录。")
    room = await rooms.get_locked(request["project_id"], request["room_id"])
    if room is None:
        raise RoomError("已处理请求对应的房间不存在。", 404)
    saved_key = (room["origin"] or {}).get("skill_selection_key")
    if saved_key != skill_selection_key and not (saved_key is None and allow_legacy):
        raise RoomError("此请求已经开房。重试请沿用开房时的 Skill 选择和临时参与者配置。")
    return room


def _room_receipt(room: dict, source: dict, requester_session_id: str | None) -> dict:
    room_id = room.get("room_id") or room.get("id")
    return {
        "room_id": room_id,
        "status": room["status"],
        "title": room["title"],
        "session_id": source["id"],
        **({"requester_session_id": requester_session_id} if requester_session_id else {}),
    }


async def open_from_job(
    store, rooms, job_id: int, title: str, goal: str, participant_ids: list[str], artifact_ids: list[str],
    *, file_paths: list[str] | None = None, materials: list | None = None,
    database: str | Path | None = None, requester_session_id: str | None = None,
    request_id: str | None = None, organizer_model: str | None = None,
    participant_skill_ids: dict[str, list[str]] | None = None,
    organizer_skill_ids: list[str] | None = None,
    temporary_participants: list[TemporaryRoomParticipant] | None = None,
) -> dict:
    try:
        members = [Participant(agent_id=value) for value in dict.fromkeys(participant_ids)]
        profiles = [TemporaryRoomParticipant.model_validate(value) for value in temporary_participants or []]
        temporary = [{
            "agent_id": profile.template_id, "name": profile.name,
            "instruction": profile.instruction, "template": True,
            "skill_ids": normalize_room_skill_ids(profile.skill_ids),
        } for profile in profiles]
        data = CreateRoom(
            title=title, goal=goal,
            participants=[*members, *temporary],
            artifact_ids=artifact_ids, file_paths=file_paths or [],
            materials=materials or [], organizer_model=organizer_model, request_id=request_id,
        )
    except ValidationError:
        raise RoomError("请提供房间标题、议题及至少一位有效参与者。临时参与者需要模板 ID、姓名和角色指令。", 422) from None
    allow_legacy = not temporary and participant_skill_ids is None and organizer_skill_ids is None
    requested_skills = {} if participant_skill_ids is None else participant_skill_ids
    if not isinstance(requested_skills, dict) or any(not isinstance(item, str) for item in requested_skills):
        raise RoomError("参与者 Skill 需要按 Agent ID 提供 Skill ID 列表。", 422)
    invited_agent_ids = [item.agent_id for item in members]
    if uninvited := requested_skills.keys() - set(invited_agent_ids):
        agents = "、".join(sorted(uninvited))
        raise RoomError(f"无法为未受邀的 Agent {agents} 选择 Skill。", 422)
    selected_skills = {}
    for agent_id, skill_ids in requested_skills.items():
        if selection := normalize_room_skill_ids(skill_ids):
            selected_skills[agent_id] = selection
    organizer_skill_ids = normalize_room_skill_ids([] if organizer_skill_ids is None else organizer_skill_ids)
    instruction_paths = [sorted(set(profile.instruction_paths)) for profile in profiles]
    skill_selection_key = sha256(json.dumps({
        "participants": selected_skills, "organizer": organizer_skill_ids,
        **({"temporary_participants": temporary} if temporary else {}),
        **({"instruction_paths": instruction_paths} if any(instruction_paths) else {}),
    }, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    explicit_materials = _material_values(data.materials)
    launch_artifact_ids = list(dict.fromkeys(data.artifact_ids))
    # The request ID already binds the pinned artifacts for dispatch deduplication.
    dispatch_key = sha256(json.dumps({
        "title": data.title, "goal": data.goal,
        "participants": invited_agent_ids,
        "artifacts": launch_artifact_ids,
        "files": list(dict.fromkeys(data.file_paths)),
        "materials": explicit_materials,
        "requester_session_id": requester_session_id,
        "request_id": request_id,
    }, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    async with store.lock:
        source = await _source_from_job_locked(store, job_id, orchestrator_only=True)
        existing = await _existing_room_for_dispatch(
            store, source["project_id"], job_id, dispatch_key, skill_selection_key, allow_legacy=allow_legacy,
        )
        if existing:
            requester = requester_session_id or (json.loads(existing["origin"] or "{}")).get("requester_session_id")
            room = await rooms.get_locked(source["project_id"], existing["id"])
            return _room_receipt(room, source, requester)
        if requester_session_id:
            requester = await store.get_session(requester_session_id)
            if (
                requester is None or requester["deleted_at"] is not None
                or requester["project_id"] != source["project_id"]
            ):
                raise RoomError("请求来源会话不属于当前项目或已删除。", 404)
        if request_id:
            request = await _request_for_open_locked(store, request_id, source)
            requester_session_id = request["requester_session_id"]
            if request["status"] == "opened":
                room = await _replay_opened_request(rooms, request, skill_selection_key, allow_legacy=allow_legacy)
                return _room_receipt(room, source, requester_session_id)
            pinned_artifact_ids = json.loads(request["artifact_ids_json"])
            launch_artifact_ids = list(dict.fromkeys(pinned_artifact_ids + launch_artifact_ids))
        await _validate_artifact_access(
            rooms, source, data.participants, launch_artifact_ids,
        )

    material_paths = [item.path for item in data.materials if item.path]
    snapshot = None
    files = []
    if data.file_paths or material_paths:
        snapshot = await _snapshot_settings(
            rooms, source, data.participants, database,
        )
        _validate_material_paths(snapshot[0], material_paths, snapshot[1])
        if data.file_paths:
            files = await asyncio.to_thread(file_materials, snapshot[0], data.file_paths, snapshot[1])

    async with store.transaction():
        source = await _source_from_job_locked(store, job_id, orchestrator_only=True)
        request = None
        if request_id:
            request = await _request_for_open_locked(store, request_id, source)
            requester_session_id = request["requester_session_id"]
            if request["status"] == "opened":
                room = await _replay_opened_request(rooms, request, skill_selection_key, allow_legacy=allow_legacy)
                await store.execute(
                    "UPDATE room_requests SET updated_at = ? WHERE id = ?",
                    (timestamp(), request_id),
                )
                return _room_receipt(room, source, requester_session_id)
        await _validate_artifact_access(
            rooms, source, data.participants, launch_artifact_ids,
        )
        existing = await _existing_room_for_dispatch(
            store, source["project_id"], job_id, dispatch_key, skill_selection_key, allow_legacy=allow_legacy,
        )
        if existing:
            room = await rooms.get_locked(source["project_id"], existing["id"])
            return _room_receipt(room, source, requester_session_id)
        if snapshot and await _snapshot_settings(
            rooms, source, data.participants, database,
        ) != snapshot:
            raise RoomError("项目工作目录或参与者读权限已变化，请重新准备材料。")
        await _validate_instruction_sources(rooms, source, profiles, database)
        participants = [
            {**item.model_dump(), "skill_ids": selected_skills.get(item.agent_id, [])}
            for item in members
        ]
        room = await rooms.create_locked(
            source["project_id"], title=data.title, goal=data.goal,
            participants=[*participants, *temporary],
            materials=[
                *explicit_materials,
                *files,
                *await artifact_materials(store, source["project_id"], launch_artifact_ids),
            ],
            organizer_model=data.organizer_model,
            organizer_skill_ids=organizer_skill_ids,
            origin={
                "kind": "session", "session_id": source["id"], "job_id": job_id,
                "dispatch_key": dispatch_key, "skill_selection_key": skill_selection_key,
                **({"requester_session_id": requester_session_id} if requester_session_id else {}),
                **({"request_id": request_id} if request_id else {}),
            },
        )
        if request_id:
            await store.execute(
                """UPDATE room_requests SET status = 'opened', room_id = ?, updated_at = ?
                   WHERE id = ?""",
                (room["id"], timestamp(), request_id),
            )
        return _room_receipt(room, source, requester_session_id)


def _request_prompt(
    data: RoomRequest, source: dict, request_id: str, materials: list[dict], artifact_names: dict[str, str],
) -> str:
    participant_text = "、".join(item.agent_id for item in data.participants) or "未指定，由调度 Agent 判断"
    material_lines = []
    for item in materials:
        content = item.get("content") or ""
        material_lines.append(
            f"## {item['title']}\n来源：{item.get('source') or '未标注'}\n{content[:6_000]}"
        )
    sections = [
        "项目成员请求发起推演室",
        json.dumps({
            "request_id": request_id,
            "project_id": source["project_id"],
            "requester_session_id": source["id"],
            "requester_agent_id": source["agent_id"],
        }, ensure_ascii=False, indent=2),
        f"议题\n{data.title}",
        f"交付目标\n{data.goal}",
        f"建议参与者\n{participant_text}",
        f"请求说明\n{data.note or '无'}",
        "材料快照\n" + ("\n\n".join(material_lines) if material_lines else "未附带材料快照。"),
    ]
    if artifact_names:
        sections.append("项目产物\n" + "\n".join(
            f"- {name}（ID：{artifact_id}）" for artifact_id, name in artifact_names.items()
        ))
    sections.append(
        "先调用 read_agent_skill(skill_id='room-launch') 并确认读取成功，再核对当前项目。"
        "根据议题、目标、参与者和材料决定是否发起推演室。开房时沿用本次请求的 requester_session_id。"
    )
    return "\n\n".join(sections)


async def request_from_job(
    store, rooms, job_id: int, title: str, goal: str, participant_ids: list[str], artifact_ids: list[str],
    *, file_paths: list[str] | None = None, materials: list | None = None,
    database: str | Path | None = None, note: str = "", organizer_model: str | None = None,
) -> dict:
    try:
        data = RoomRequest(
            title=title, goal=goal,
            participants=[Participant(agent_id=value) for value in dict.fromkeys(participant_ids)],
            artifact_ids=artifact_ids, file_paths=file_paths or [],
            materials=materials or [], note=note,
        )
    except ValidationError:
        raise RoomError("请提供开房议题和交付目标。", 422) from None
    explicit_materials = _material_values(data.materials)
    pinned_artifact_ids = list(dict.fromkeys(data.artifact_ids))

    async with store.lock:
        source = await _source_from_job_locked(store, job_id)
        if source["agent_id"] == "orchestrator":
            raise RoomError("调度 Agent 应直接准备并使用开房工具。")
        await _validate_artifact_access(
            rooms, source, data.participants, data.artifact_ids,
        )
    snapshot = None
    files = []
    material_paths = [item.path for item in data.materials if item.path]
    if data.file_paths or material_paths:
        snapshot = await _snapshot_settings(
            rooms, source, data.participants, database,
        )
        _validate_material_paths(snapshot[0], material_paths, snapshot[1])
        if data.file_paths:
            files = await asyncio.to_thread(file_materials, snapshot[0], data.file_paths, snapshot[1])
    attached_materials = [*explicit_materials, *files]
    request_key = sha256(json.dumps({
        "job_id": job_id, "title": data.title, "goal": data.goal,
        "participants": [item.agent_id for item in data.participants],
        "artifacts": pinned_artifact_ids,
        "files": list(dict.fromkeys(data.file_paths)),
        "materials": explicit_materials, "note": data.note,
    }, ensure_ascii=False, sort_keys=True).encode()).hexdigest()

    async with store.transaction():
        source = await _source_from_job_locked(store, job_id)
        await _validate_artifact_access(
            rooms, source, data.participants, data.artifact_ids,
        )
        artifact_names = {}
        for artifact_id in pinned_artifact_ids:
            artifact = await _room_artifact(store, source["project_id"], artifact_id, include_content=False)
            artifact_names[artifact_id] = artifact["name"]
        existing = await store.one(
            """SELECT id, scheduler_session_id, status, title FROM room_requests
               WHERE project_id = ? AND request_key = ?""",
            (source["project_id"], request_key),
        )
        if existing:
            return {
                "request_id": existing["id"], "session_id": existing["scheduler_session_id"],
                "status": existing["status"], "title": existing["title"], "duplicate": True,
            }
        if snapshot and await _snapshot_settings(
            rooms, source, data.participants, database,
        ) != snapshot:
            raise RoomError("项目工作目录或参与者读权限已变化，请重新准备材料。")

        active_orchestrator = await store.active_orchestrator(source["project_id"])
        scheduler_session = {"id": active_orchestrator} if active_orchestrator else None
        if scheduler_session is None:
            scheduler_session = await store.one(
                """SELECT s.id FROM sessions s
                   WHERE s.project_id = ? AND s.agent_id = 'orchestrator' AND s.deleted_at IS NULL
                   ORDER BY EXISTS (
                       SELECT 1 FROM collaborations c WHERE c.project_id = s.project_id
                       AND c.orchestrator_session_id = s.id AND c.status IN ('running', 'paused')
                   ) DESC,
                   COALESCE((SELECT max(j.id) FROM jobs j WHERE j.session_id = s.id), 0) DESC,
                   s.rowid DESC LIMIT 1""",
                (source["project_id"],),
            )
        if scheduler_session is None:
            scheduler_session = await store.create_session(
                source["project_id"], "orchestrator", short_title(f"推演请求：{data.title}"),
            )
        scheduler_session_id = scheduler_session["id"]
        request_id = str(uuid4())
        scheduler_job_id = await store.enqueue(
            scheduler_session_id,
            _request_prompt(data, source, request_id, attached_materials, artifact_names),
            visible=False,
        )
        created_at = timestamp()
        await store.execute(
            """INSERT INTO room_requests
               (id, project_id, requester_session_id, requester_job_id, request_key,
                title, goal, participant_ids_json, materials_json, artifact_ids_json, note, status,
                scheduler_session_id, scheduler_job_id, room_id, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?, NULL, ?, ?)""",
            (
                request_id, source["project_id"], source["id"], job_id, request_key,
                data.title, data.goal,
                json.dumps([item.agent_id for item in data.participants], ensure_ascii=False),
                json.dumps(attached_materials, ensure_ascii=False),
                json.dumps(pinned_artifact_ids, ensure_ascii=False), data.note,
                scheduler_session_id, scheduler_job_id, created_at, created_at,
            ),
        )
        return {
            "request_id": request_id, "session_id": scheduler_session_id,
            "status": "queued", "title": data.title, "duplicate": False,
        }


def git_text(root: Path, *args: str) -> str | None:
    try:
        return subprocess.check_output(
            ["git", "--no-optional-locks", "-C", str(root), *args], stderr=subprocess.DEVNULL, timeout=2,
        ).decode("utf-8")
    except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
        return None


def file_materials(root: Path, paths: list[str], read_roots: list[str] | None = None) -> list[dict]:
    tools = build_project_file_tools(root, create_workspace=False, read_roots=read_roots)
    tool = next(tool for tool in tools if tool.name == "read_project_file")
    baseline = (git_text(root, "rev-parse", "--verify", "HEAD") or "").strip()
    prefix = (git_text(root, "rev-parse", "--show-prefix") or "").rstrip("\n") if baseline else ""
    materials = []
    diffs = []
    for path in dict.fromkeys(paths):
        # Capture a single stable read. The project tool validates the path and opens with O_NOFOLLOW.
        raw = tool.invoke({"path": path, "limit": 20_000})
        try:
            entry = json.loads(raw)
        except (TypeError, ValueError):
            raise RoomError(f"无法读取项目文件「{path}」：{raw}", 422) from None
        content = entry["content"]
        if entry["next_offset"] is not None:
            raise RoomError(f"项目文件「{path}」超过 20,000 字符，请附上要讨论的片段。", 422)
        source = "项目文件快照 · SHA-256 " + sha256(content.encode()).hexdigest()
        if baseline:
            source += f" · Git 基线 {baseline}"
            relative_path = entry["path"]
            original = git_text(root, "show", f"{baseline}:{prefix}{relative_path}")
            diffs.extend(unified_diff(
                (original or "").splitlines(), content.splitlines(),
                fromfile=f"a/{relative_path}" if original is not None else "/dev/null",
                tofile=f"b/{relative_path}", lineterm="",
            ))
        materials.append({
            "title": entry["path"], "content": content or "（空文件）", "source": source,
            "path": entry["path"],
        })
    if diffs:
        materials.append({"title": "工作区差异", "content": "\n".join(diffs), "source": f"Git 基线 {baseline}"})
    return materials


async def file_snapshot_settings(
    app, project_id: str, participants: list[Participant], source_session_id: str | None = None,
) -> tuple[Path, list[str] | None]:
    project = await app.catalog.project(project_id)
    if project is None:
        raise RoomError("项目不存在", 404)
    root = Path(project["workspace_path"]) if project["workspace_path"] else workspace_directory(
        app.scheduler.runtime.settings.database, project_id,
    )
    organizer = await app.catalog.agent(project_id, "room-organizer") or await app.catalog.template("room-organizer")
    scopes = [organizer.get("file_read_roots")] if organizer else []
    if source_session_id:
        session = await app.store.get_session(source_session_id)
        if session is None or session["deleted_at"] or session["project_id"] != project_id:
            raise RoomError("来源会话不属于当前项目或已删除。", 404)
        source_agent = await app.catalog.agent(project_id, session["agent_id"])
        if source_agent is None or "read_project_file" not in set(source_agent.get("tool_ids", ())):
            raise RoomError("来源 Agent 未启用读取项目文件，不能附带文件快照。", 403)
        scopes.append(source_agent.get("file_read_roots"))
    for participant in participants:
        agent = await (
            app.catalog.template(participant.agent_id) if participant.template
            else app.catalog.agent(project_id, participant.agent_id)
        )
        if agent is None:
            raise RoomError("所选参与者已不可用。", 404)
        if "read_project_file" not in set(agent.get("tool_ids", ())):
            raise RoomError(f"参与者 {participant.agent_id} 未启用读取项目文件。", 403)
        scopes.append(agent.get("file_read_roots"))
    return root, common_read_roots(scopes)


async def existing_manual_room(app, project_id: str, request_id: str | None, payload_hash: str) -> dict | None:
    if not request_id:
        return None
    record = await app.store.one(
        "SELECT * FROM room_creation_requests WHERE project_id = ? AND request_id = ?", (project_id, request_id),
    )
    if record is None:
        return None
    if record["payload_hash"] != payload_hash:
        raise RoomError("这条建房请求已用于其他材料或议题。")
    return await app.rooms.get_locked(project_id, record["room_id"])


@router.get("/writing")
async def writing_state(request: Request, project_id: str):
    return await request.app.state.writing.state(project_id)


@router.put("/writing")
async def update_work(request: Request, project_id: str, data: WorkInput):
    return await request.app.state.writing.save_work(
        project_id, data.model_dump(exclude={"expected_revision"}), data.expected_revision,
    )


@router.post("/writing/plan")
async def plan_work(request: Request, project_id: str, data: Revision):
    return await request.app.state.writing.plan(project_id, data.expected_revision)


@router.post("/writing/scenes")
async def add_scene(request: Request, project_id: str, data: SceneInput):
    return await request.app.state.writing.add_scene(project_id, data.model_dump())


@router.get("/writing/scenes/{scene_id}")
async def scene_detail(request: Request, project_id: str, scene_id: str):
    return await request.app.state.writing.detail(project_id, scene_id)


@router.patch("/writing/scenes/{scene_id}")
async def update_scene(request: Request, project_id: str, scene_id: str, data: SceneUpdate):
    return await request.app.state.writing.save_scene(
        project_id, scene_id, data.model_dump(exclude={"expected_revision"}), data.expected_revision,
    )


@router.post("/writing/scenes/{scene_id}/draft")
async def draft_scene(request: Request, project_id: str, scene_id: str, data: DraftRequest):
    return await request.app.state.writing.draft(
        project_id, scene_id, data.expected_revision, data.note, data.rehearsal_room_id,
    )


@router.put("/writing/scenes/{scene_id}/draft")
async def edit_draft(request: Request, project_id: str, scene_id: str, data: DraftEdit):
    return await request.app.state.writing.save_draft(
        project_id, scene_id, data.expected_revision, data.content, data.draft_id, data.context_version,
    )


@router.post("/writing/scenes/{scene_id}/review")
async def review_scene(request: Request, project_id: str, scene_id: str, data: ReviewRequest):
    return await request.app.state.writing.start_room(
        project_id, scene_id, draft_id=data.draft_id, organizer_model=data.organizer_model,
    )


@router.post("/writing/scenes/{scene_id}/rehearse")
async def rehearse_scene(request: Request, project_id: str, scene_id: str, data: RehearsalRequest):
    return await request.app.state.writing.start_room(
        project_id, scene_id, expected=data.expected_revision, organizer_model=data.organizer_model,
        characters=[actor.model_dump() for actor in data.characters],
    )


@router.post("/writing/scenes/{scene_id}/approve")
async def approve_scene(request: Request, project_id: str, scene_id: str, data: DraftSelection):
    return await request.app.state.writing.approve(project_id, scene_id, data.draft_id)


@router.post("/writing/chapters/review")
async def review_chapter(request: Request, project_id: str, data: ChapterReviewRequest):
    return await request.app.state.writing.start_chapter_review(project_id, data.chapter, data.organizer_model)


@router.get("/writing/export")
async def export_writing(request: Request, project_id: str):
    title, content = await request.app.state.writing.export(project_id)
    return markdown_download(title, content)


@router.get("/writing/archive")
async def archive_writing(request: Request, project_id: str):
    title, content = await request.app.state.writing.archive(project_id)
    return markdown_download(title, content)


def markdown_download(title: str, content: str) -> Response:
    filename = quote(title + ".md", safe="")
    return Response(content, media_type="text/markdown", headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{filename}",
    })


@router.get("/rooms")
async def list_rooms(request: Request, project_id: str):
    return await request.app.state.rooms.list(project_id)


@router.post("/rooms")
async def create_room(request: Request, project_id: str, data: CreateRoom):
    app = request.app.state
    payload_hash = sha256(data.model_dump_json(exclude={"request_id"}).encode()).hexdigest()
    files = []
    snapshot = None
    needs_file_scope = bool(data.file_paths or any(item.path for item in data.materials))
    async with app.store.lock:
        if existing := await existing_manual_room(app, project_id, data.request_id, payload_hash):
            return existing
        if data.source_session_id:
            source = await app.store.get_session(data.source_session_id)
            if source is None or source["deleted_at"] or source["project_id"] != project_id:
                raise RoomError("来源会话不属于当前项目或已删除。", 404)
        if needs_file_scope:
            snapshot = await file_snapshot_settings(
                app, project_id, data.participants, data.source_session_id,
            )
    if snapshot:
        explicit_paths = [item.path for item in data.materials if item.path]
        _validate_material_paths(snapshot[0], explicit_paths, snapshot[1])
        files = await asyncio.to_thread(file_materials, snapshot[0], data.file_paths, snapshot[1])

    async with app.store.transaction():
        if existing := await existing_manual_room(app, project_id, data.request_id, payload_hash):
            return existing
        if snapshot and await file_snapshot_settings(
            app, project_id, data.participants, data.source_session_id,
        ) != snapshot:
            raise RoomError("项目工作目录或参与者读权限已变化，请重新准备材料。")
        origin = None
        if data.source_session_id:
            session = await app.store.get_session(data.source_session_id)
            if session is None or session["deleted_at"] or session["project_id"] != project_id:
                raise RoomError("来源会话不属于当前项目或已删除。", 404)
            origin = {"kind": "session", "session_id": session["id"]}
        materials = [item.model_dump() for item in data.materials] + files
        materials.extend(await artifact_materials(app.store, project_id, data.artifact_ids))
        room = await app.rooms.create_locked(
            project_id, title=data.title, goal=data.goal, participants=[item.model_dump() for item in data.participants],
            materials=materials, organizer_model=data.organizer_model, origin=origin,
        )
        if data.request_id:
            await app.store.execute(
                "INSERT INTO room_creation_requests VALUES (?, ?, ?, ?)",
                (project_id, data.request_id, payload_hash, room["id"]),
            )
        return room


@router.get("/rooms/{room_id}")
async def room_detail(request: Request, project_id: str, room_id: str):
    room = await request.app.state.rooms.get(project_id, room_id)
    if room is None:
        raise RoomError("推演室不存在。", 404)
    return room


@router.get("/rooms/{room_id}/events")
async def room_events(request: Request, project_id: str, room_id: str):
    events = await request.app.state.rooms.reply_events(project_id, room_id)
    return StreamingResponse(
        events, media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/rooms/{room_id}/direct")
async def direct_room(request: Request, project_id: str, room_id: str, data: Direction):
    return await request.app.state.rooms.direct(project_id, room_id, data.content)


@router.post("/rooms/{room_id}/pause")
async def pause_room(request: Request, project_id: str, room_id: str):
    return await request.app.state.rooms.pause(project_id, room_id)


@router.post("/rooms/{room_id}/resume")
async def resume_room(request: Request, project_id: str, room_id: str):
    return await request.app.state.rooms.resume(project_id, room_id)
