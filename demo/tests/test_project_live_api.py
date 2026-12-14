import os
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from nexora_demo.app import create_app
from nexora_demo.config import Settings
from nexora_demo.local_shell import workspace_directory


def git(workspace: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(workspace), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).stdout.decode("utf-8").strip()


def commit(workspace: Path, message: str) -> None:
    git(
        workspace,
        "-c", "user.name=Fixture",
        "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false",
        "commit", "-m", message,
    )


def open_client(database: Path) -> TestClient:
    settings = Settings(
        base_url="http://127.0.0.1:1/v1",
        api_key="test-credential",
        model="test-model",
        database=database,
    )
    return TestClient(create_app(settings), client=("127.0.0.1", 50000))


def configure_workspace(client: TestClient, workspace: Path) -> None:
    response = client.patch("/api/projects/nexora", json={"workspace_path": str(workspace)})
    assert response.status_code == 200, response.text


def test_working_tree_endpoints_cover_mixed_changes_and_preserve_git_state(tmp_path):
    workspace = tmp_path / "git-project"
    workspace.mkdir()
    git(workspace, "init", "-b", "main")
    (workspace / ".gitignore").write_text(
        "ignored.txt\nunsafe-helper.sh\n*-ran\n",
        encoding="utf-8",
    )
    (workspace / ".gitattributes").write_text(
        "filtered.txt filter=Draft diff=untrusted\n",
        encoding="utf-8",
    )
    (workspace / "modified.txt").write_text("first\nsecond\n", encoding="utf-8")
    (workspace / "staged.txt").write_text("before\n", encoding="utf-8")
    (workspace / "deleted.txt").write_text("removed\n", encoding="utf-8")
    (workspace / "filtered.txt").write_text("old\n", encoding="utf-8")
    (workspace / "replacement.txt").write_text("before replacement\n", encoding="utf-8")
    (workspace / "binary.bin").write_bytes(b"\x00old")
    git(workspace, "add", "-A")
    commit(workspace, "baseline")
    head_before = git(workspace, "rev-parse", "HEAD")

    (workspace / "modified.txt").write_text("first\nsecond changed\n", encoding="utf-8")
    (workspace / "staged.txt").write_text("staged\n", encoding="utf-8")
    git(workspace, "add", "staged.txt")
    (workspace / "deleted.txt").unlink()
    (workspace / "filtered.txt").write_text("raw draft\n", encoding="utf-8")
    git(workspace, "rm", "--cached", "replacement.txt")
    (workspace / "replacement.txt").write_text("after replacement\n", encoding="utf-8")
    (workspace / "binary.bin").write_bytes(b"\x00new")
    untracked = "未跟踪 空白.txt"
    (workspace / untracked).write_bytes("第一行  \n第二行\t\n".encode("utf-8"))
    (workspace / "untracked.bin").write_bytes(b"\x00untracked")
    (workspace / "ignored.txt").write_text("ignored\n", encoding="utf-8")
    (workspace / ".env").write_text("SECRET=must-not-leak\n", encoding="utf-8")
    helper = workspace / "unsafe-helper.sh"
    helper.write_text(
        "#!/bin/sh\n"
        ": > \"$1\"\n"
        "printf 'transformed\\n'\n",
        encoding="utf-8",
    )
    helper.chmod(0o755)
    git(workspace, "config", "filter.Draft.clean", f"{helper} {workspace / 'clean-ran'}")
    git(workspace, "config", "filter.Draft.process", f"{helper} {workspace / 'process-ran'}")
    git(workspace, "config", "filter.Draft.required", "true")
    git(workspace, "config", "diff.untrusted.textconv", f"{helper} {workspace / 'textconv-ran'}")
    git(workspace, "config", "diff.external", f"{helper} {workspace / 'diff-ran'}")
    git(workspace, "config", "core.fsmonitor", f"{helper} {workspace / 'fsmonitor-ran'}")
    index_before = (workspace / ".git" / "index").read_bytes()

    with open_client(tmp_path / "live.sqlite3") as client:
        configure_workspace(client, workspace)
        response = client.get("/api/projects/nexora/working-tree-changes")
        assert response.status_code == 200, response.text
        summary = response.json()

        assert summary["available"] is True
        assert summary["base"] == "HEAD"
        assert summary["branch"] == "main"
        assert summary["revision"] is None
        assert summary["totals"] == {"files": 8, "additions": 6, "deletions": 5}
        assert summary["files"] == [
            {
                "path": "binary.bin", "status": "modified",
                "additions": 0, "deletions": 0, "binary": True,
            },
            {
                "path": "deleted.txt", "status": "deleted",
                "additions": 0, "deletions": 1,
            },
            {
                "path": "filtered.txt", "status": "modified",
                "additions": 1, "deletions": 1,
            },
            {
                "path": "modified.txt", "status": "modified",
                "additions": 1, "deletions": 1,
            },
            {
                "path": "replacement.txt", "status": "modified",
                "additions": 1, "deletions": 1,
            },
            {
                "path": "staged.txt", "status": "modified",
                "additions": 1, "deletions": 1,
            },
            {
                "path": "untracked.bin", "status": "added",
                "additions": 0, "deletions": 0, "binary": True,
            },
            {
                "path": untracked, "status": "added",
                "additions": 2, "deletions": 0,
            },
        ]
        paths = [file["path"] for file in summary["files"]]
        assert len(paths) == len(set(paths))
        assert ".env" not in paths

        modified = client.get(
            "/api/projects/nexora/working-tree-changes/file",
            params={"path": "modified.txt"},
        )
        assert modified.status_code == 200, modified.text
        assert "-second" in modified.json()["patch"]
        assert "+second changed" in modified.json()["patch"]

        filtered = client.get(
            "/api/projects/nexora/working-tree-changes/file",
            params={"path": "filtered.txt"},
        )
        assert filtered.status_code == 200, filtered.text
        assert "+raw draft" in filtered.json()["patch"]
        assert "transformed" not in filtered.json()["patch"]

        staged = client.get(
            "/api/projects/nexora/working-tree-changes/file",
            params={"path": "staged.txt"},
        )
        assert staged.status_code == 200, staged.text
        assert "-before" in staged.json()["patch"]
        assert "+staged" in staged.json()["patch"]

        replacement = client.get(
            "/api/projects/nexora/working-tree-changes/file",
            params={"path": "replacement.txt"},
        )
        assert replacement.status_code == 200, replacement.text
        assert "-before replacement" in replacement.json()["patch"]
        assert "+after replacement" in replacement.json()["patch"]

        deleted = client.get(
            "/api/projects/nexora/working-tree-changes/file",
            params={"path": "deleted.txt"},
        )
        assert deleted.status_code == 200, deleted.text
        assert "+++ /dev/null" in deleted.json()["patch"]
        assert "-removed" in deleted.json()["patch"]

        untracked_diff = client.get(
            "/api/projects/nexora/working-tree-changes/file",
            params={"path": untracked},
        )
        assert untracked_diff.status_code == 200, untracked_diff.text
        patch = untracked_diff.json()["patch"]
        assert "--- /dev/null" in patch
        assert f"+++ b/{untracked}" in patch
        assert "+第一行  " in patch
        assert "+第二行\t" in patch

        binary = client.get(
            "/api/projects/nexora/working-tree-changes/file",
            params={"path": "binary.bin"},
        )
        assert binary.status_code == 200, binary.text
        assert "Binary files" in binary.json()["patch"]

        ignored = client.get(
            "/api/projects/nexora/working-tree-changes/file",
            params={"path": "ignored.txt"},
        )
        assert ignored.status_code == 404
        reserved = client.get(
            "/api/projects/nexora/working-tree-changes/file",
            params={"path": ".env"},
        )
        assert reserved.status_code == 400
        assert "must-not-leak" not in reserved.text

    assert (workspace / ".git" / "index").read_bytes() == index_before
    assert git(workspace, "rev-parse", "HEAD") == head_before
    assert sorted(path.name for path in workspace.glob("*-ran")) == []


def test_unborn_repository_reports_non_ignored_untracked_files(tmp_path):
    workspace = tmp_path / "unborn"
    workspace.mkdir()
    git(workspace, "init", "-b", "feature")
    (workspace / ".git" / "info" / "exclude").write_text("ignored.txt\n", encoding="utf-8")
    path = "草稿 空 格.txt"
    (workspace / path).write_bytes("  前导空白\n第二行\t\n".encode("utf-8"))
    (workspace / "ignored.txt").write_text("ignored\n", encoding="utf-8")
    index_before = (workspace / ".git" / "index").read_bytes() if (workspace / ".git" / "index").exists() else None

    with open_client(tmp_path / "unborn.sqlite3") as client:
        configure_workspace(client, workspace)
        response = client.get("/api/projects/nexora/working-tree-changes")
        assert response.status_code == 200, response.text
        assert response.json() == {
            "available": True,
            "base": None,
            "branch": "feature",
            "revision": None,
            "files": [{
                "path": path,
                "status": "added",
                "additions": 2,
                "deletions": 0,
            }],
            "totals": {"files": 1, "additions": 2, "deletions": 0},
        }
        detail = client.get(
            "/api/projects/nexora/working-tree-changes/file",
            params={"path": path},
        )
        assert detail.status_code == 200, detail.text
        assert "+  前导空白" in detail.json()["patch"]

    index_after = (workspace / ".git" / "index").read_bytes() if (workspace / ".git" / "index").exists() else None
    assert index_after == index_before


def test_working_tree_summary_reads_each_untracked_file_once_and_returns_the_sorted_prefix(tmp_path, monkeypatch):
    workspace = tmp_path / "many-untracked"
    workspace.mkdir()
    git(workspace, "init", "-b", "main")
    for index in range(510):
        (workspace / f"untracked-{index:03}.txt").write_text(f"{index}\n", encoding="utf-8")

    from nexora_demo import branch_changes as branch_changes_module

    reads = []
    read_project_file_bytes = branch_changes_module.read_project_file_bytes

    def counted_read(root, path):
        reads.append(path)
        return read_project_file_bytes(root, path)

    monkeypatch.setattr(branch_changes_module, "read_project_file_bytes", counted_read)
    summary = branch_changes_module.working_tree_changes(workspace)

    assert reads == [f"untracked-{index:03}.txt" for index in range(510)]
    assert len(summary["files"]) == 500
    assert summary["truncated"] is True
    assert summary["files"][0]["path"] == "untracked-000.txt"
    assert summary["files"][-1]["path"] == "untracked-499.txt"
    assert summary["totals"] == {"files": 510, "additions": 510, "deletions": 0}


def test_project_file_listing_and_preview_apply_read_guardrails(tmp_path):
    workspace = tmp_path / "plain-project"
    workspace.mkdir()
    (workspace / "src").mkdir()
    (workspace / "note.txt").write_text("你好\n第二行", encoding="utf-8")
    (workspace / "src" / "inner.py").write_text("print('ok')\n", encoding="utf-8")
    (workspace / ".env").write_text("SECRET=value\n", encoding="utf-8")
    (workspace / ".git").mkdir()
    (workspace / ".git" / "config").write_text("secret", encoding="utf-8")
    outside = tmp_path / "outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (workspace / "link.txt").symlink_to(outside)
    os.link(outside, workspace / "hard-link.txt")
    (workspace / "binary.dat").write_bytes(b"text\x00tail")
    (workspace / "large.txt").write_bytes(b"a" * 128_001)

    with open_client(tmp_path / "files.sqlite3") as client:
        configure_workspace(client, workspace)
        listing = client.get("/api/projects/nexora/files")
        assert listing.status_code == 200, listing.text
        payload = listing.json()
        assert payload["directory"] == "."
        assert payload["truncated"] is False
        assert payload["entries"] == [
            {"path": "binary.dat", "name": "binary.dat", "type": "file"},
            {"path": "large.txt", "name": "large.txt", "type": "file"},
            {"path": "note.txt", "name": "note.txt", "type": "file"},
            {"path": "src", "name": "src", "type": "directory"},
        ]

        nested = client.get("/api/projects/nexora/files", params={"directory": "src"})
        assert nested.status_code == 200, nested.text
        assert nested.json()["entries"] == [
            {"path": "src/inner.py", "name": "inner.py", "type": "file"},
        ]

        preview = client.get("/api/projects/nexora/files/preview", params={"path": "note.txt"})
        assert preview.status_code == 200, preview.text
        assert preview.json() == {"path": "note.txt", "content": "你好\n第二行"}

        assert client.get(
            "/api/projects/nexora/files/preview", params={"path": "missing.txt"},
        ).status_code == 404
        for path in (
            "binary.dat", "large.txt", "link.txt", "hard-link.txt", ".env",
            "../outside.txt", str(outside),
        ):
            response = client.get("/api/projects/nexora/files/preview", params={"path": path})
            assert response.status_code == 400, (path, response.text)
            assert response.json()["detail"]

        assert client.get(
            "/api/projects/nexora/files", params={"directory": "../outside"},
        ).status_code == 400

        project = client.post("/api/projects", json={"name": "尚无工作目录"})
        assert project.status_code == 201, project.text
        managed = workspace_directory(tmp_path / "files.sqlite3", project.json()["id"])
        assert not managed.exists()
        empty = client.get(f"/api/projects/{project.json()['id']}/files")
        assert empty.status_code == 200, empty.text
        assert empty.json() == {"directory": ".", "entries": [], "truncated": False}
