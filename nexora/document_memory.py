from datetime import date, datetime
from hashlib import sha256
import json
from pathlib import Path
from typing import Annotated, Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator
import yaml

from .catalog import normalize_agent
from .project_files import ProjectFileError, common_read_roots, preview_project_file, validate_project_file_path
from .store import ChatStore, timestamp


DocumentStatus = Literal["draft", "in_review", "accepted", "archived"]
DocumentTrust = Literal["unverified", "verified"]
DocumentKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_\-]{0,79}$")]
Dependency = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9_\-]{0,79}(@[1-9][0-9]{0,9})?$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]

MAX_FRONTMATTER_BYTES = 16 * 1024
MAX_DOCUMENT_OFFSET = 2**63 - 1
REGISTRATION_TOOLS = {"register_project_document", "read_project_file", "write_project_file"}
VERSION_FIELDS = """
    d.*, a.created_at, EXISTS (
        SELECT 1 FROM json_each(d.dependencies) AS dep
        WHERE NOT EXISTS (
            SELECT 1 FROM document_versions AS candidate
            WHERE candidate.project_id = d.project_id AND candidate.status = 'accepted'
              AND candidate.document_id = substr(dep.value, 1, instr(dep.value, '@') - 1)
              AND candidate.version = CAST(substr(dep.value, instr(dep.value, '@') + 1) AS INTEGER)
              AND NOT EXISTS (
                  SELECT 1 FROM document_versions AS newer
                  WHERE newer.project_id = candidate.project_id AND newer.document_id = candidate.document_id
                    AND newer.status = 'accepted' AND newer.version > candidate.version
              )
        )
    ) AS review_required
"""
VERSION_ROWS = f"SELECT {VERSION_FIELDS} FROM document_versions AS d JOIN artifacts AS a ON a.id = d.artifact_id"


class DocumentError(ValueError):
    def __init__(self, message: str, status_code: int = 422):
        super().__init__(message)
        self.status_code = status_code


class DocumentMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: DocumentKey
    type: DocumentKey
    title: Label
    summary: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]
    version: Annotated[int, Field(strict=True, ge=1, le=9_999_999_999)]
    owner: Label | None = None
    tags: list[Label] = Field(default_factory=list, max_length=24)
    scope: list[Label] = Field(default_factory=list, max_length=24)
    dependencies: list[Dependency] = Field(default_factory=list, max_length=32)
    updated_at: date | datetime | None = None


class RegisterDocument(BaseModel):
    path: Annotated[str, StringConstraints(min_length=1, max_length=4096)]


class DocumentReview(BaseModel):
    status: DocumentStatus | None = None
    trust: DocumentTrust | None = None
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1200)]

    @model_validator(mode="after")
    def require_decision(self) -> Self:
        if self.status is None and self.trust is None:
            raise ValueError("请选择处理后的采纳状态或验证状态。")
        return self


def read_source(workspace: Path, path: str, roots: list[str] | None = None) -> tuple[str, str, DocumentMetadata, str]:
    try:
        path = validate_project_file_path(workspace, path)
        if Path(path).suffix.lower() not in {".md", ".markdown"}:
            raise DocumentError("请选择 Markdown 文件。")
        source = preview_project_file(workspace, path, read_roots=roots)["content"]
    except ProjectFileError as error:
        raise DocumentError(str(error), error.status_code) from error
    lines = source.removeprefix("\ufeff").splitlines(keepends=True)
    if not lines or lines[0].rstrip("\r\n") != "---":
        raise DocumentError("文档开头需要由 --- 包围的 YAML 元数据。")
    end = next((index for index in range(1, len(lines)) if lines[index].rstrip("\r\n") == "---"), None)
    if end is None:
        raise DocumentError("请用 --- 结束 YAML 元数据。")
    frontmatter = "".join(lines[1:end])
    if len(frontmatter.encode("utf-8")) > MAX_FRONTMATTER_BYTES:
        raise DocumentError("YAML 元数据不能超过 16 KB。")
    try:
        raw_metadata = yaml.safe_load(frontmatter)
    except (yaml.YAMLError, ValueError, RecursionError) as error:
        raise DocumentError("请检查 YAML 元数据格式。") from error
    if isinstance(raw_metadata, dict):
        raw_metadata.pop("status", None)
        raw_metadata.pop("trust", None)
    try:
        metadata = DocumentMetadata.model_validate(raw_metadata)
    except ValidationError as error:
        fields = ", ".join(dict.fromkeys(".".join(map(str, issue["loc"])) or "YAML" for issue in error.errors()))
        raise DocumentError(f"请检查文档元数据中的这些字段：{fields}。") from error
    body = "".join(lines[end + 1:])
    if not body.strip():
        raise DocumentError("请在 YAML 元数据后添加 Markdown 正文。")
    return path, sha256(source.encode("utf-8")).hexdigest(), metadata, body


def version_view(row: dict) -> dict:
    return {
        **{key: value for key, value in row.items() if key not in {"project_id", "source_digest"}},
        **{key: json.loads(row[key]) for key in ("tags", "scope", "dependencies")},
        "review_required": bool(row["review_required"]),
    }


async def list_document_versions(
    store: ChatStore, project_id: str, *, query: str = "", status: str = "", type: str = "",
    scope: str = "", tag: str = "", trust: str = "", document_id: str = "", source_path: str = "",
    offset: int = 0, limit: int = 30,
) -> dict:
    filters = ["d.project_id = ?"]
    values = [project_id]
    for field, value in (
        ("status", status), ("type", type), ("trust", trust), ("document_id", document_id), ("source_path", source_path),
    ):
        if value:
            filters.append(f"d.{field} = ?")
            values.append(value)
    for field, value in (("scope", scope), ("tags", tag)):
        if value:
            filters.append(f"EXISTS (SELECT 1 FROM json_each(d.{field}) WHERE lower(value) = lower(?))")
            values.append(value)
    if query.strip():
        filters.append("instr(lower(d.title || ' ' || d.summary || ' ' || d.document_id), lower(?)) > 0")
        values.append(query.strip()[:200])
    if status == "accepted" and not document_id:
        filters.append("""NOT EXISTS (
            SELECT 1 FROM document_versions AS newer
            WHERE newer.project_id = d.project_id AND newer.document_id = d.document_id
              AND newer.status = 'accepted' AND newer.version > d.version
        )""")
    async with store.lock:
        rows = await store.all(
            f"{VERSION_ROWS} WHERE {' AND '.join(filters)} ORDER BY a.rowid DESC LIMIT ? OFFSET ?",
            (*values, limit + 1, min(max(offset, 0), MAX_DOCUMENT_OFFSET)),
        )
    return {"documents": [version_view(row) for row in rows[:limit]], "has_more": len(rows) > limit}


async def register_document(
    store: ChatStore, project_id: str, source: tuple[str, str, DocumentMetadata, str], *,
    workspace_path: str | None, agent_id: str = "user", session_id: str | None = None, job_id: int | None = None,
    read_roots: list[str] | None = None,
) -> dict:
    path, digest, metadata, body = source
    async with store.transaction():
        project = await store.one("SELECT workspace_path FROM projects WHERE id = ? AND deleted_at IS NULL", (project_id,))
        if project is None:
            raise DocumentError("项目不存在。", 404)
        if project["workspace_path"] != workspace_path:
            raise DocumentError("项目工作文件夹已发生变更，请重新登记。", 409)
        job = None
        if job_id is not None:
            job = await store.one(
                """SELECT j.collaboration_id, a.configuration FROM jobs AS j
                   JOIN sessions AS s ON s.id = j.session_id
                   JOIN project_agents AS a ON a.project_id = s.project_id AND a.agent_id = s.agent_id
                   WHERE j.id = ? AND j.session_id = ? AND j.status = 'running'
                     AND s.project_id = ? AND s.agent_id = ? AND s.deleted_at IS NULL""",
                (job_id, session_id, project_id, agent_id),
            )
            if job is None:
                raise DocumentError("只有正在执行的项目会话可以登记文档。", 409)
            agent = normalize_agent(json.loads(job["configuration"]))
            current_roots = common_read_roots([agent.get("file_read_roots"), agent.get("file_write_roots")])
            if not REGISTRATION_TOOLS <= set(agent["tool_ids"]) or current_roots != read_roots:
                raise DocumentError("登记文档的权限已发生变更，请重新登记。", 403)
        existing = await store.one(
            f"{VERSION_ROWS} WHERE d.project_id = ? AND d.document_id = ? AND d.version = ?",
            (project_id, metadata.id, metadata.version),
        )
        if existing:
            if existing["source_digest"] != digest:
                raise DocumentError("该文档版本已有不同内容。请提高 YAML 中的 version 后再登记。", 409)
            return version_view(existing)

        dependencies = []
        for reference in metadata.dependencies:
            dependency_id, _, version = reference.partition("@")
            if dependency_id == metadata.id:
                raise DocumentError("文档不能依赖自身。")
            if not version:
                adopted = await store.one(
                    """SELECT version FROM document_versions WHERE project_id = ? AND document_id = ?
                       AND status = 'accepted' ORDER BY version DESC LIMIT 1""", (project_id, dependency_id),
                )
                if adopted is None:
                    raise DocumentError(f"依赖 {dependency_id} 暂无已采纳版本，请写明版本（{dependency_id}@版本号）。")
                version = str(adopted["version"])
            dependencies.append(f"{dependency_id}@{version}")

        artifact_id = str(uuid4())
        await store.execute(
            """INSERT INTO artifacts (id, project_id, collaboration_id, agent_id, session_id, name, kind, content, size, created_at)
               VALUES (?, ?, ?, ?, ?, ?, 'markdown', ?, ?, ?)""",
            (artifact_id, project_id, job["collaboration_id"] if job else None, agent_id, session_id,
             f"{metadata.title} · v{metadata.version}", body, len(body.encode("utf-8")), timestamp()),
        )
        await store.execute(
            """INSERT INTO document_versions (artifact_id, project_id, document_id, version, title, type, owner,
               summary, tags, scope, dependencies, updated_at, source_path, source_digest)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (artifact_id, project_id, metadata.id, metadata.version, metadata.title, metadata.type, metadata.owner,
             metadata.summary, json.dumps(metadata.tags, ensure_ascii=False), json.dumps(metadata.scope, ensure_ascii=False),
             json.dumps(list(dict.fromkeys(dependencies))), metadata.updated_at.isoformat() if metadata.updated_at else None,
             path, digest),
        )
        row = await store.one(f"{VERSION_ROWS} WHERE d.artifact_id = ?", (artifact_id,))
        return version_view(row)


async def review_document(store: ChatStore, project_id: str, artifact_id: str, decision: DocumentReview) -> dict:
    async with store.transaction():
        query = f"""{VERSION_ROWS} WHERE d.project_id = ? AND d.artifact_id = ? AND EXISTS (
            SELECT 1 FROM projects AS p WHERE p.id = d.project_id AND p.deleted_at IS NULL
        )"""
        values = (project_id, artifact_id)
        current = await store.one(query, values)
        if current is None:
            raise DocumentError("在该项目中找不到此文档版本。", 404)
        status = decision.status or current["status"]
        trust = decision.trust or current["trust"]
        if (status, trust, decision.note) == (current["status"], current["trust"], current["review_note"]):
            return version_view(current)
        reviewed_at = timestamp()
        await store.execute(
            "UPDATE document_versions SET status = ?, trust = ?, review_note = ?, reviewed_at = ? WHERE artifact_id = ?",
            (status, trust, decision.note, reviewed_at, artifact_id),
        )
        await store.execute(
            "INSERT INTO document_reviews (artifact_id, status, trust, note, reviewed_at) VALUES (?, ?, ?, ?, ?)",
            (artifact_id, decision.status, decision.trust, decision.note, reviewed_at),
        )
        return version_view(await store.one(query, values))
