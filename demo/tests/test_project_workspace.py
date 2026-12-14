import sqlite3
import sys

import pytest
from fastapi.testclient import TestClient

from nexora_demo.local_shell import workspace_directory
from test_chat import gateway, open_demo, release_stream, wait_workspace


def test_project_folder_is_used_for_file_tools_after_switching_the_same_session(gateway, tmp_path):
    base_url, _ = gateway
    db = tmp_path / "demo.sqlite3"
    initial = tmp_path / "博客 工作目录"
    replacement = tmp_path / "第二个文件夹"
    initial.mkdir()
    replacement.mkdir()
    with open_demo(base_url, db) as client:
        response = client.post("/api/projects", json={
            "name": "博客", "agent_ids": ["developer"], "workspace_path": str(initial),
        })
        assert response.status_code == 201
        project = response.json()
        project_id = project["id"]
        assert project["workspace_path"] == str(initial.resolve())
        origin = client.post("/api/sessions", json={
            "project_id": project_id, "agent_id": "orchestrator",
        }).json()
        route = f"/api/sessions/{origin['id']}/collaborations"
        assert client.post(route, json={"content": "做一个可打开的博客"}).status_code == 202
        first = wait_workspace(client, project_id, lambda data: any(
            run["status"] == "completed" for run in data["collaborations"]
        ))
        worker_id = first["handoffs"][0]["target_session_id"]
        page = initial / "index.html"
        assert page.read_text(encoding="utf-8") == "<!doctype html><main>博客</main>"
        assert not workspace_directory(db, project_id).exists()

        updated = client.patch(f"/api/projects/{project_id}", json={"workspace_path": str(replacement)})
        assert updated.status_code == 200 and updated.json()["workspace_path"] == str(replacement.resolve())
        (replacement / "index.html").write_text(page.read_text(encoding="utf-8"), encoding="utf-8")
        follow_up = client.post(route, json={"content": "继续完善博客"})
        assert follow_up.status_code == 202
        finished = wait_workspace(client, project_id, lambda data: any(
            run["id"] == follow_up.json()["id"] and run["status"] == "completed" for run in data["collaborations"]
        ))
        assert {handoff["target_session_id"] for handoff in finished["handoffs"]} == {worker_id}
        assert (replacement / "index.html").read_text(encoding="utf-8") == "<!doctype html><main>博客与介绍</main>"
        assert page.read_text(encoding="utf-8") == "<!doctype html><main>博客</main>"

    with open_demo(base_url, db) as client:
        workspace = client.get("/api/workspace", params={"project_id": project_id}).json()
        assert workspace["project"]["workspace_path"] == str(replacement.resolve())


def test_project_folder_validation_and_independent_project_settings(gateway, tmp_path):
    base_url, _ = gateway
    folder = tmp_path / "actual"
    folder.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(folder, target_is_directory=True)
    document = tmp_path / "file.md"
    document.write_text("test", encoding="utf-8")
    with open_demo(base_url, tmp_path / "demo.sqlite3") as client:
        for invalid in (str(document), str(tmp_path / "missing"), "relative/path"):
            reply = client.post("/api/projects", json={"name": "无效配置", "workspace_path": invalid})
            assert reply.status_code == 422

        path = "/api/projects/nexora"
        assert client.patch(path, json={"workspace_path": str(alias)}).json()["workspace_path"] == str(folder.resolve())
        adding = client.patch(path, json={"auto_add": True}).json()
        assert adding["auto_add"] is True and adding["workspace_path"] == str(folder.resolve())
        rejected = client.patch(path, json={"workspace_path": str(document), "auto_add": False})
        assert rejected.status_code == 422
        current = client.get("/api/workspace").json()["project"]
        assert current["auto_add"] is True and current["workspace_path"] == str(folder.resolve())
        reset = client.patch(path, json={"workspace_path": None}).json()
        assert reset["workspace_path"] is None and reset["auto_add"] is True


def test_existing_projects_keep_their_managed_workspace(gateway, tmp_path):
    base_url, _ = gateway
    db = tmp_path / "legacy.sqlite3"
    with sqlite3.connect(db) as connection:
        connection.executescript("""
            CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, created_at TEXT NOT NULL);
            INSERT INTO projects VALUES ('nexora', '既有项目', '2026-11-22T00:00:00+00:00');
        """)
    with open_demo(base_url, db) as client:
        project = client.get("/api/workspace").json()["project"]
        assert project["name"] == "既有项目" and project["workspace_path"] is None


@pytest.mark.skipif(sys.platform != "darwin", reason="The native folder picker targets macOS")
def test_folder_picker_accepts_local_json_requests_and_reports_cancellation(monkeypatch, tmp_path):
    import nexora_demo.app as app_module
    from nexora_demo.config import Settings

    results = iter([str(tmp_path), None])

    async def choose():
        return next(results)

    monkeypatch.setattr(app_module, "pick_project_folder", choose)
    app = app_module.create_app(Settings("http://127.0.0.1:1/v1", "test", "test-model", tmp_path / "demo.sqlite3"))
    route = "/api/project-folders/pick"
    with TestClient(app, client=("127.0.0.1", 50000)) as client:
        assert client.post(route).status_code == 415
        assert client.post(route, json={}).json() == {"path": str(tmp_path)}
        assert client.post(route, json={}).json() == {"path": None}

    with TestClient(app, client=("192.0.2.10", 50000)) as remote:
        assert remote.post(route, json={}).status_code == 409
