import asyncio
import json
import sqlite3
from pathlib import Path

from langchain.tools import ToolRuntime
import pytest

from nexora_demo.catalog import Catalog
from nexora_demo.delegation import DelegationRejected
from nexora_demo.project_tools import AgentRunContext, build_project_tools
from nexora_demo.runtime import AgentReplyError
from nexora_demo.scheduler import Scheduler
import test_chat
from test_chat import open_demo
from test_collaboration_plan import open_store
from test_dispatch_receipts import start_dispatch


BASE = "/api/projects/nexora/documents"
gateway = test_chat.gateway
release_stream = test_chat.release_stream


def write_document(workspace, document_id, version, body, extra=""):
    path = workspace / f"{document_id}.md"
    path.write_text(
        f"---\nid: {document_id}\ntype: technical_design\ntitle: {document_id}\n"
        f"summary: Defines the authentication contract.\nscope: [auth]\n"
        f"tags: [backend]\nversion: {version}\n{extra}---\n{body}\n",
        encoding="utf-8",
    )
    return path.name


def register(client, path):
    response = client.post(BASE, json={"path": path})
    assert response.status_code == 201, response.text
    return response.json()


def review(client, document, **changes):
    response = client.patch(f"{BASE}/{document['artifact_id']}", json={"note": "Checked the source.", **changes})
    assert response.status_code == 200, response.text
    return response.json()


def test_catalog_indexes_metadata_and_keeps_the_referenced_markdown_version(gateway, tmp_path):
    base_url, _ = gateway
    db = tmp_path / "documents.sqlite3"
    workspace = tmp_path / "project"
    workspace.mkdir()
    with open_demo(base_url, db) as client:
        assert client.patch("/api/projects/nexora", json={"workspace_path": str(workspace)}).status_code == 200
        path = write_document(workspace, "api-design", 1, "# Original private draft text", "status: accepted\ntrust: verified\n")
        initial = register(client, path)
        assert initial["status"] == "draft" and initial["trust"] == "unverified"
        assert register(client, path)["artifact_id"] == initial["artifact_id"]
        catalog = client.get(BASE, params={"query": "authentication", "scope": "auth", "tag": "backend"})
        assert catalog.status_code == 200
        assert [row["artifact_id"] for row in catalog.json()["documents"]] == [initial["artifact_id"]]
        assert "Original private draft text" not in catalog.text
        assert client.get(BASE, params={"query": "private draft"}).json()["documents"] == []

        accepted = review(client, initial, status="accepted")
        assert accepted["trust"] == "unverified"
        assert review(client, initial, trust="verified")["status"] == "accepted"

        write_document(workspace, "api-design", 1, "# Attempted overwrite")
        assert client.post(BASE, json={"path": path}).status_code == 409
        write_document(workspace, "api-design", 2, "# Revised contract")
        revised = register(client, path)
        assert revised["artifact_id"] != initial["artifact_id"]
        assert revised["status"] == "draft" and revised["trust"] == "unverified"
        assert client.get(BASE, params={"status": "accepted"}).json()["documents"][0]["version"] == 1
        assert client.get(f"/api/artifacts/{initial['artifact_id']}").json()["content"] == "# Original private draft text\n"
        assert initial["artifact_id"] in {item["id"] for item in client.get("/api/workspace").json()["artifacts"]}
        review(client, revised, status="accepted")
        assert [row["version"] for row in client.get(BASE, params={"status": "accepted"}).json()["documents"]] == [2]
    with open_demo(base_url, db) as client:
        assert client.get(f"/api/artifacts/{initial['artifact_id']}").json()["content"] == "# Original private draft text\n"


def test_dependency_references_stay_pinned_and_flag_a_new_accepted_version(gateway, tmp_path):
    base_url, _ = gateway
    workspace = tmp_path / "project"
    workspace.mkdir()
    with open_demo(base_url, tmp_path / "dependencies.sqlite3") as client:
        assert client.patch("/api/projects/nexora", json={"workspace_path": str(workspace)}).status_code == 200
        dependency_path = write_document(workspace, "schema", 1, "# Schema version one")
        review(client, register(client, dependency_path), status="accepted")
        design_path = write_document(workspace, "api-design", 1, "# API design", "dependencies: [schema]\n")
        design = review(client, register(client, design_path), status="accepted")
        assert design["dependencies"] == ["schema@1"]
        assert design["review_required"] is False

        write_document(workspace, "schema", 2, "# Schema version two")
        schema_v2 = register(client, dependency_path)
        assert register(client, design_path)["review_required"] is False
        review(client, schema_v2, status="accepted")
        assert register(client, design_path)["artifact_id"] == design["artifact_id"]
        listing = client.get(BASE, params={"document_id": "api-design"}).json()["documents"][0]
        assert listing["dependencies"] == ["schema@1"] and listing["review_required"] is True

        other = client.post("/api/projects", json={"name": "Other project"}).json()
        other_base = f"/api/projects/{other['id']}/documents"
        assert client.get(other_base).json()["documents"] == []
        assert client.patch(f"{other_base}/{design['artifact_id']}", json={"status": "archived", "note": "Scope check"}).status_code == 404


def test_agent_registers_within_its_scope_and_handoff_keeps_the_selected_revision(tmp_path):
    async def scenario():
        async with open_store(tmp_path / "agent.sqlite3") as store:
            catalog = Catalog(store, "test-model")
            await catalog.setup()
            scheduler = Scheduler(store, catalog, None)
            session, job_id, _ = await start_dispatch(store)
            orchestrator = await catalog.agent("nexora", "orchestrator")
            agent = await catalog.configure("nexora", "orchestrator", {
                "file_write_roots": ["designs"],
                "tool_ids": [*orchestrator["tool_ids"], "register_project_document"],
            })
            tools = {tool.name: tool for tool in build_project_tools(store, agent, tmp_path, allow_delegation=True)}
            runtime = ToolRuntime(
                state={}, config={}, stream_writer=lambda _: None, tool_call_id="docs", store=None,
                context=AgentRunContext(job_id, True, scheduler.delegate_agent, scheduler.delegation.status, session_id=session["id"]),
            )
            register_tool = tools.get("register_project_document")
            assert register_tool is not None, "The project Agent needs a document registration tool"

            private = write_document(tmp_path, "restricted", 1, "# Not for publishing")
            assert "error" in json.loads(await register_tool.coroutine(private, runtime))
            designs = tmp_path / "designs"
            designs.mkdir()
            path = f"designs/{write_document(designs, 'api-design', 1, '# Original contract')}"
            initial = json.loads(await register_tool.coroutine(path, runtime))
            assert initial["status"] == "draft"
            discover = tools["list_project_artifacts"].ainvoke
            assert json.loads(await discover({"documents": True}))["documents"] == []
            drafts = json.loads(await discover({"documents": True, "status": "draft"}))["documents"]
            assert [row["artifact_id"] for row in drafts] == [initial["artifact_id"]]

            receipt = await scheduler.delegate_agent(job_id, "developer", "核对第一版", initial["artifact_id"])
            write_document(designs, "api-design", 2, "# Replacement contract")
            await register_tool.coroutine(path, runtime)
            queued = await store.one("SELECT * FROM jobs WHERE handoff_id = ?", (receipt["handoff_id"],))
            target = await store.get_session(queued["session_id"])
            prompt = await scheduler.build_prompt(queued, target)
            assert "# Original contract" in prompt and "# Replacement contract" not in prompt

            developer = await catalog.agent("nexora", "developer")
            read_id = "read_project_artifact"
            developer_tools = [tool for tool in developer["tool_ids"] if tool != read_id]
            await catalog.configure("nexora", "developer", {"tool_ids": developer_tools})
            with pytest.raises(AgentReplyError, match="读取项目产物"):
                await scheduler.build_prompt(queued, target)
            with pytest.raises(DelegationRejected, match="接手.*读取项目产物"):
                await scheduler.delegate_agent(job_id, "developer", "再读第一版", initial["artifact_id"])

            await catalog.configure("nexora", "developer", {"tool_ids": developer["tool_ids"]})
            orchestrator_tools = [tool for tool in agent["tool_ids"] if tool != read_id]
            await catalog.configure("nexora", "orchestrator", {"tool_ids": orchestrator_tools})
            with pytest.raises(DelegationRejected, match="调度.*读取项目产物"):
                await scheduler.delegate_agent(job_id, "developer", "再读第一版", initial["artifact_id"])

            await catalog.configure("nexora", "orchestrator", {"file_write_roots": []})
            write_document(designs, "api-design", 3, "# Revoked grant")
            assert "error" in json.loads(await register_tool.coroutine(path, runtime))
            await catalog.configure("nexora", "orchestrator", {"file_write_roots": ["designs"]})
            await store.execute("UPDATE projects SET workspace_path = ? WHERE id = 'nexora'", (str(tmp_path / "new-root"),))
            assert "error" in json.loads(await register_tool.coroutine(path, runtime))

            chat_job_id = await store.enqueue(session["id"], "审读这份文档", artifact_id=initial["artifact_id"])
            chat_job = await store.one("SELECT * FROM jobs WHERE id = ?", (chat_job_id,))
            chat_prompt = await scheduler.build_prompt(chat_job, session)
            assert initial["artifact_id"] in chat_prompt

    asyncio.run(scenario())


def test_room_material_uses_the_pinned_document_artifact(gateway, tmp_path):
    base_url, _ = gateway
    workspace = tmp_path / "project"
    workspace.mkdir()
    with open_demo(base_url, tmp_path / "room.sqlite3") as client:
        assert client.patch("/api/projects/nexora", json={"workspace_path": str(workspace)}).status_code == 200
        path = write_document(workspace, "api-design", 1, "# First discussion material")
        initial = review(client, register(client, path), status="accepted")
        write_document(workspace, "api-design", 2, "# Later discussion material")
        review(client, register(client, path), status="accepted")
        response = client.post("/api/projects/nexora/rooms", json={
            "title": "Review material", "goal": "Discuss only the first version", "participants": [{"agent_id": "architect"}],
            "artifact_ids": [initial["artifact_id"]],
        })
        assert response.status_code in {200, 201, 202}, response.text
        material, = response.json()["materials"]
        assert material["source"] == initial["artifact_id"]
        assert material["content"] == "# First discussion material\n"


def test_legacy_artifact_and_handoff_survive_document_schema_upgrade(gateway, tmp_path):
    base_url, _ = gateway
    db = tmp_path / "legacy.sqlite3"
    workspace = tmp_path / "project"
    workspace.mkdir()
    schema = Path(__file__).parents[1] / "nexora_demo" / "schema.sql"
    with sqlite3.connect(db) as connection:
        before, artifacts = schema.read_text(encoding="utf-8").split("CREATE TABLE IF NOT EXISTS artifacts (", 1)
        fields, after = artifacts.split(");", 1)
        fields = fields.replace("collaboration_id TEXT REFERENCES", "collaboration_id TEXT NOT NULL REFERENCES")
        fields = fields.replace("session_id TEXT REFERENCES", "session_id TEXT NOT NULL REFERENCES")
        after = after[after.index("CREATE TABLE IF NOT EXISTS handoffs ("):]
        connection.executescript(before + "CREATE TABLE IF NOT EXISTS artifacts (" + fields + ");\n" + after)
        connection.execute("INSERT INTO projects (id, name, created_at) VALUES ('nexora', 'Legacy', '2026-01-01')")
        connection.execute("""INSERT INTO sessions (id, agent_id, created_at) VALUES ('source', 'developer', '2026-01-01')""")
        connection.execute("""INSERT INTO collaborations (id, project_id, starter_session_id, title, request, status, stage, created_at)
            VALUES ('work', 'nexora', 'source', 'Legacy work', 'Review', 'completed', 'summary', '2026-01-01')""")
        connection.execute("""INSERT INTO artifacts (id, project_id, collaboration_id, agent_id, session_id, name, kind, content, size, created_at)
            VALUES ('report', 'nexora', 'work', 'developer', 'source', 'Legacy report', 'markdown', '# Report', 8, '2026-01-01')""")
        connection.execute("""INSERT INTO handoffs (id, project_id, collaboration_id, source_session_id, source_agent_id,
            target_agent_id, artifact_id, stage, status, reason, created_at)
            VALUES ('handoff', 'nexora', 'work', 'source', 'developer', 'reviewer', 'report', 'review', 'completed', 'Review', '2026-01-01')""")

    with open_demo(base_url, db) as client:
        assert client.get("/api/artifacts/report").json()["content"] == "# Report"
        assert client.get("/api/workspace").json()["handoffs"][0]["artifact_id"] == "report"
        assert client.patch("/api/projects/nexora", json={"workspace_path": str(workspace)}).status_code == 200
        assert register(client, write_document(workspace, "new", 1, "# DBAM body"))["status"] == "draft"
    with sqlite3.connect(db) as connection:
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []


def test_malformed_metadata_and_oversized_queries_return_validation_errors(gateway, tmp_path):
    base_url, _ = gateway
    workspace = tmp_path / "project"
    workspace.mkdir()
    with open_demo(base_url, tmp_path / "validation.sqlite3") as client:
        assert client.patch("/api/projects/nexora", json={"workspace_path": str(workspace)}).status_code == 200
        path = write_document(workspace, "api-design", 1, "# Bad dependency", "dependecies: [schema]\n")
        assert client.post(BASE, json={"path": path}).status_code == 422
        write_document(workspace, "api-design", 1, "# Bad date", "updated_at: 2026-02-30\n")
        assert client.post(BASE, json={"path": path}).status_code == 422
        assert client.get(BASE, params={"offset": str(2**64)}).status_code == 422
        assert client.get(BASE).json()["documents"] == []


def test_source_path_lists_only_versions_of_the_selected_project_file(gateway, tmp_path):
    base_url, _ = gateway
    workspace = tmp_path / "project"
    workspace.mkdir()
    docs = workspace / "writing"
    docs.mkdir()
    with open_demo(base_url, tmp_path / "source-path.sqlite3") as client:
        assert client.patch("/api/projects/nexora", json={"workspace_path": str(workspace)}).status_code == 200
        path = f"writing/{write_document(docs, 'canon', 1, '# Original setting')}"
        first = register(client, path)
        write_document(docs, "canon", 2, "# Later setting")
        second = register(client, path)
        register(client, f"writing/{write_document(docs, 'canon-notes', 1, '# Notes')}")

        result = client.get(BASE, params={"source_path": path}).json()
        assert [item["artifact_id"] for item in result["documents"]] == [second["artifact_id"], first["artifact_id"]]
        assert "Original setting" not in json.dumps(result)
        assert client.get(BASE, params={"source_path": "canon.md"}).json()["documents"] == []
