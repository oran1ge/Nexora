from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import HumanMessage

from .project_files import read_project_markdown


PRELOAD_MARKER = "本轮预载的项目 Markdown（供参考，原任务以用户或派发说明为准）"
AUDIT_SCOPE: ContextVar[dict] = ContextVar("nexora_audit_scope", default={})
DOCUMENT_CONTEXT: ContextVar[str] = ContextVar("nexora_eager_documents", default="")


def audit(event: str, **fields: object) -> None:
    path = os.getenv("NEXORA_EXPERIMENT_AUDIT")
    if not path:
        return
    row = {
        "event": event, "time_utc": datetime.now(UTC).isoformat(),
        **AUDIT_SCOPE.get(), **fields,
    }
    with open(path, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(row, ensure_ascii=False) + "\n")


@contextmanager
def audit_scope(**fields: object):
    token = AUDIT_SCOPE.set({**AUDIT_SCOPE.get(), **fields})
    try:
        yield
    finally:
        AUDIT_SCOPE.reset(token)


def preload_documents(
    database: Path, workspace: Path, read_roots: list[str] | None, job_id: int,
) -> str:
    identity = {"workspace": str(workspace), "read_roots": read_roots}
    directory = database.with_name(f".nexora-{database.name}-document-context")
    path = directory / f"{job_id}.json"
    persistent = str(database) != ":memory:"
    reused = persistent and path.is_file()
    if reused:
        saved = json.loads(path.read_text(encoding="utf-8"))
        if saved["identity"] != identity:
            raise ValueError("任务的项目目录或文档读取授权已更改")
        documents = saved["documents"]
    else:
        documents = read_project_markdown(workspace, read_roots)
        if persistent:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=directory, delete=False) as stream:
                try:
                    json.dump({"identity": identity, "documents": documents}, stream, ensure_ascii=False)
                    stream.flush()
                    os.replace(stream.name, path)
                finally:
                    Path(stream.name).unlink(missing_ok=True)
    audit("document_preload", job_id=job_id, reused=reused, documents=documents)
    return PRELOAD_MARKER + "\n" + json.dumps(documents, ensure_ascii=False)


class EagerDocumentMiddleware(AgentMiddleware):
    async def awrap_model_call(self, request, handler):
        if not (preload := DOCUMENT_CONTEXT.get()):
            return await handler(request)
        messages = list(request.messages)
        for index in range(len(messages) - 1, -1, -1):
            message = messages[index]
            if not isinstance(message, HumanMessage):
                continue
            if isinstance(message.content, str):
                content = f"{message.content}\n\n{preload}"
            else:
                content = [*message.content, {"type": "text", "text": preload}]
            # Only the provider request gets a copy. Committed messages keep the original task.
            messages[index] = message.model_copy(update={"content": content})
            return await handler(request.override(messages=messages))
        return await handler(request)
