import json

import pytest
from pydantic import ValidationError

from nexora_demo import project_files
from nexora_demo.library_models import AgentSettings, CreateAgent
from nexora_demo.project_tools import build_project_tools


def tools_for(workspace, **scopes):
    return {
        tool.name: tool
        for tool in project_files.build_project_file_tools(workspace, **scopes)
    }


def call(tool, **args):
    return tool.invoke({
        "type": "tool_call",
        "name": tool.name,
        "id": tool.name,
        "args": args,
    })


def result(tool, **args):
    message = call(tool, **args)
    assert message.status == "success", message.content
    return json.loads(message.content)


def test_scope_models_accept_none_and_empty_and_reject_unsafe_roots():
    settings = AgentSettings()
    assert settings.file_read_roots is None
    assert settings.file_write_roots is None

    configured = AgentSettings(file_read_roots=[], file_write_roots=["src/generated", "."])
    assert configured.file_read_roots == []
    assert configured.file_write_roots == ["src/generated", "."]

    agent = CreateAgent(
        name="实现者",
        role="开发",
        instruction="实现项目。",
        file_read_roots=["src"],
        file_write_roots=[],
    )
    assert agent.file_read_roots == ["src"]
    assert agent.file_write_roots == []

    for unsafe in ("../outside", "/tmp", "C:\\project", ".git", ".env.local", "src/../secret", "~/src"):
        with pytest.raises(ValidationError):
            AgentSettings(file_write_roots=[unsafe])


def test_read_scope_matches_path_components_and_blocks_project_root_enumeration(tmp_path):
    (tmp_path / "src" / "nested").mkdir(parents=True)
    (tmp_path / "src" / "nested" / "allowed.txt").write_text("needle", encoding="utf-8")
    (tmp_path / "src2").mkdir()
    (tmp_path / "src2" / "sibling.txt").write_text("needle", encoding="utf-8")
    (tmp_path / "public.txt").write_text("needle", encoding="utf-8")
    tools = tools_for(tmp_path, read_roots=["src"], write_roots=[])

    assert result(tools["read_project_file"], path="src/nested/allowed.txt")["content"] == "needle"
    assert result(tools["list_project_files"], directory="src")["entries"] == [
        {"name": "nested", "type": "directory"},
    ]
    assert result(tools["search_project_files"], query="needle", directory="src")["matches"] == [{
        "path": "src/nested/allowed.txt",
        "line": 1,
        "column": 1,
        "text": "needle",
    }]

    for path in ("src2/sibling.txt", "public.txt"):
        assert call(tools["read_project_file"], path=path).status == "error"
    assert call(tools["list_project_files"]).status == "error"
    assert call(tools["list_project_files"], directory="src2").status == "error"
    assert call(tools["search_project_files"], query="needle").status == "error"
    assert call(tools["search_project_files"], query="needle", directory="src2").status == "error"


def test_write_scope_blocks_outside_and_edit_also_requires_read_scope(tmp_path):
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "note.txt").write_text("before", encoding="utf-8")
    (tmp_path / "src").mkdir()
    tools = tools_for(tmp_path, read_roots=["src"], write_roots=["docs"])

    assert result(tools["write_project_file"], path="docs/new.txt", content="ok")["path"] == "docs/new.txt"
    assert call(tools["write_project_file"], path="src/new.txt", content="blocked").status == "error"
    assert call(tools["edit_project_file"], path="docs/note.txt", old_text="before", new_text="after").status == "error"
    assert (tmp_path / "docs" / "note.txt").read_text(encoding="utf-8") == "before"
    assert not (tmp_path / "src" / "new.txt").exists()

    editable = tools_for(tmp_path, read_roots=["docs"], write_roots=["docs"])
    assert result(
        editable["edit_project_file"],
        path="docs/note.txt",
        old_text="before",
        new_text="after",
    )["path"] == "docs/note.txt"
    assert (tmp_path / "docs" / "note.txt").read_text(encoding="utf-8") == "after"


def test_empty_scope_denies_operations_while_none_keeps_full_project_scope(tmp_path):
    (tmp_path / "note.txt").write_text("before", encoding="utf-8")
    unrestricted = tools_for(tmp_path, read_roots=None, write_roots=None)
    denied = tools_for(tmp_path, read_roots=[], write_roots=[])

    assert result(unrestricted["read_project_file"], path="note.txt")["content"] == "before"
    assert result(unrestricted["edit_project_file"], path="note.txt", old_text="before", new_text="after")["path"]
    for name in ("list_project_files", "read_project_file", "search_project_files", "write_project_file"):
        args = {
            "list_project_files": {},
            "read_project_file": {"path": "note.txt"},
            "search_project_files": {"query": "after"},
            "write_project_file": {"path": "blocked.txt", "content": "blocked"},
        }[name]
        assert call(denied[name], **args).status == "error"
    assert call(
        denied["edit_project_file"],
        path="note.txt",
        old_text="after",
        new_text="blocked",
    ).status == "error"
    assert not (tmp_path / "blocked.txt").exists()


def test_scope_hints_are_used_in_descriptions_and_denial_errors(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "allowed.txt").write_text("ok", encoding="utf-8")
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "secret.txt").write_text("hidden", encoding="utf-8")
    tools = tools_for(tmp_path, read_roots=["src"], write_roots=["docs"])

    for name in ("list_project_files", "read_project_file", "search_project_files"):
        assert "src" in tools[name].description
        assert "子目录" in tools[name].description
    for name in ("write_project_file", "edit_project_file"):
        assert "docs" in tools[name].description
        assert "子目录" in tools[name].description

    denied = call(tools["read_project_file"], path="private/secret.txt")
    assert denied.status == "error"
    assert "src" in denied.content
    assert "子目录" in denied.content
    assert "private" not in denied.content


def test_configured_symlink_root_never_escapes_the_project(tmp_path):
    outside = tmp_path / "outside"
    workspace = tmp_path / "workspace"
    outside.mkdir()
    workspace.mkdir()
    (outside / "secret.txt").write_text("private", encoding="utf-8")
    (workspace / "link").symlink_to(outside, target_is_directory=True)
    tools = tools_for(workspace, read_roots=["link"], write_roots=["link"])

    assert call(tools["read_project_file"], path="link/secret.txt").status == "error"
    assert call(tools["list_project_files"], directory="link").status == "error"
    assert call(tools["search_project_files"], directory="link", query="private").status == "error"
    assert call(tools["write_project_file"], path="link/new.txt", content="blocked").status == "error"
    assert not (outside / "new.txt").exists()


def test_build_project_tools_forwards_agent_file_scopes(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "readable.txt").write_text("visible", encoding="utf-8")
    (tmp_path / "private.txt").write_text("hidden", encoding="utf-8")
    agent = {
        "id": "developer",
        "project_id": "project",
        "skill_ids": [],
        "tool_ids": ["read_project_file", "list_project_files"],
        "file_read_roots": ["src"],
        "file_write_roots": [],
    }
    tools = {tool.name: tool for tool in build_project_tools(
        None,
        agent,
        tmp_path,
        allow_delegation=False,
    )}

    assert result(tools["read_project_file"], path="src/readable.txt")["content"] == "visible"
    assert call(tools["read_project_file"], path="private.txt").status == "error"
    assert call(tools["list_project_files"]).status == "error"
