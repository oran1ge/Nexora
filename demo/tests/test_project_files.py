from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
from threading import Event

import pytest

from nexora_demo import project_files


def tools_for(workspace):
    return {tool.name: tool for tool in project_files.build_project_file_tools(workspace)}


def call(tool, **args):
    return tool.invoke({"type": "tool_call", "name": tool.name, "id": tool.name, "args": args})


def result(tool, **args):
    message = call(tool, **args)
    assert message.status == "success", message.content
    return json.loads(message.content)


def test_list_reports_names_and_types_from_a_relative_directory(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "note.txt").touch()
    (tmp_path / "根.txt").touch()
    tools = tools_for(tmp_path)
    assert set(tools) == {
        "list_project_files", "read_project_file", "search_project_files", "write_project_file", "edit_project_file",
        "delete_project_file", "list_shared_documents",
    }
    listing = tools["list_project_files"]
    assert result(listing)["entries"] == [
        {"name": "src", "type": "directory"}, {"name": "根.txt", "type": "file"},
    ]
    assert result(listing, directory="src")["entries"] == [{"name": "note.txt", "type": "file"}]
    first = result(listing, directory="", limit=1)
    assert len(first["entries"]) == 1 and first["truncated"]


def test_read_pages_use_character_offsets_and_preserve_line_endings(tmp_path):
    (tmp_path / "note.txt").write_bytes("甲🙂\r\n乙".encode())
    read = tools_for(tmp_path)["read_project_file"]
    first = result(read, path="note.txt", limit=2)
    assert first == {
        "path": "note.txt", "content": "甲🙂", "offset": 0, "total_characters": 5, "next_offset": 2,
    }
    tail = result(read, path="note.txt", offset=first["next_offset"], limit=10)
    assert tail["content"] == "\r\n乙" and tail["next_offset"] is None
    assert result(read, path="note.txt", offset=99)["content"] == ""


def test_absolute_file_paths_obey_project_and_role_scopes(tmp_path):
    workspace = tmp_path.resolve() / "project"
    outside = tmp_path.resolve() / "outside.md"
    outside.write_text("outside", encoding="utf-8")
    tools = {tool.name: tool for tool in project_files.build_project_file_tools(
        workspace, read_roots=["docs"], write_roots=["docs"],
    )}
    path = str(workspace / "docs" / "review.md")
    write, read, edit = (tools[name] for name in ("write_project_file", "read_project_file", "edit_project_file"))
    assert result(write, path=path, content="draft")["path"] == path
    assert result(edit, path=path, old_text="draft", new_text="reviewed")["path"] == path
    assert result(read, path=path)["content"] == "reviewed"
    assert call(read, path=str(outside)).status == "error"
    assert call(write, path=str(workspace / "private.md"), content="unscoped").status == "error"


def test_write_creates_nested_text_files_and_prevents_stale_edits_after_replacement(tmp_path):
    root = tmp_path / "workspace"
    tools = tools_for(root)
    target = "site/index.html"
    write = tools["write_project_file"]
    assert result(write, path=target, content="<main>博客</main>")["path"] == target
    assert result(tools["read_project_file"], path=target)["content"] == "<main>博客</main>"
    result(write, path=target, content="<main>已更新</main>")
    assert call(tools["edit_project_file"], path=target, old_text="博客", new_text="旧稿编辑").status == "error"
    assert (root / target).read_text(encoding="utf-8") == "<main>已更新</main>"
    assert call(write, path="../outside.txt", content="outside").status == "error"
    assert not (tmp_path / "outside.txt").exists()


def test_delete_file_obeys_write_scope_and_is_idempotent(tmp_path):
    workspace = tmp_path.resolve() / "project"
    docs = workspace / "docs"
    docs.mkdir(parents=True)
    allowed = docs / "obsolete.md"
    allowed.write_text("可删除", encoding="utf-8")
    denied = workspace / "outside-docs.md"
    denied.write_text("保留", encoding="utf-8")
    tools = {tool.name: tool for tool in project_files.build_project_file_tools(
        workspace, read_roots=[], write_roots=["docs"],
    )}
    delete = tools["delete_project_file"]

    assert result(delete, path=str(allowed)) == {"path": str(allowed), "deleted": True}
    assert not allowed.exists()
    assert result(delete, path="docs/obsolete.md") == {"path": "docs/obsolete.md", "deleted": False}
    assert result(delete, path="docs/missing/obsolete.md")["deleted"] is False
    assert not (docs / "missing").exists()
    assert call(delete, path=str(docs)).status == "error"
    assert docs.is_dir()
    assert call(delete, path=str(denied)).status == "error"
    assert denied.read_text(encoding="utf-8") == "保留"


def test_search_returns_literal_hits_with_project_relative_locations(tmp_path):
    folder = tmp_path / "src" / "nested"
    folder.mkdir(parents=True)
    (folder / "note.txt").write_bytes("axb\r\n甲 a.b tail\r\na.b a.b".encode())
    (tmp_path / "outside-scope.txt").write_text("a.b", encoding="utf-8")
    search = tools_for(tmp_path)["search_project_files"]
    found = result(search, query="a.b", directory="src")
    assert found["matches"] == [
        {"path": "src/nested/note.txt", "line": 2, "column": 3, "text": "甲 a.b tail"},
        {"path": "src/nested/note.txt", "line": 3, "column": 1, "text": "a.b a.b"},
    ]
    assert not found["truncated"]


def test_edit_replaces_one_snippet_and_preserves_other_bytes_and_permissions(tmp_path):
    path = tmp_path / "script.txt"
    path.write_bytes("首行\r\nbefore\r\nend".encode())
    path.chmod(0o750)
    edit = tools_for(tmp_path)["edit_project_file"]
    expected = "首行\r\n更新\r\nend".encode()
    assert result(edit, path=path.name, old_text="before", new_text="更新") == {
        "path": path.name, "bytes": len(expected),
    }
    assert path.read_bytes() == expected
    assert path.stat().st_mode & 0o777 == 0o750


@pytest.mark.parametrize("old_text", ["absent", "aa", ""])
def test_edit_rejects_missing_ambiguous_or_empty_expected_text(tmp_path, old_text):
    path = tmp_path / "note.txt"
    path.write_bytes(b"aaa\r\n")
    edit = tools_for(tmp_path)["edit_project_file"]
    assert call(edit, path=path.name, old_text=old_text, new_text="x").status == "error"
    assert path.read_bytes() == b"aaa\r\n"


def test_same_file_edits_serialize_across_tool_builds(tmp_path, monkeypatch):
    path = tmp_path / "note.txt"
    path.write_text("original", encoding="utf-8")
    first_edit = tools_for(tmp_path)["edit_project_file"]
    second_edit = tools_for(tmp_path)["edit_project_file"]
    first_writing = Event()
    release_first = Event()
    second_started = Event()
    replace = os.replace

    def pause_first_replace(source, destination, **kwargs):
        if Path(destination).name == path.name and not first_writing.is_set():
            first_writing.set()
            assert release_first.wait(timeout=5)
        return replace(source, destination, **kwargs)

    def run_second():
        second_started.set()
        return call(second_edit, path=path.name, old_text="original", new_text="second")

    monkeypatch.setattr(os, "replace", pause_first_replace)
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(call, first_edit, path=path.name, old_text="original", new_text="first")
        try:
            assert first_writing.wait(timeout=5)
            second = executor.submit(run_second)
            assert second_started.wait(timeout=5)
            with pytest.raises(TimeoutError):
                second.result(timeout=0.2)
        finally:
            release_first.set()
        assert first.result(timeout=5).status == "success"
        assert second.result(timeout=5).status == "error"
    assert path.read_bytes() == b"first"


def test_failed_atomic_replace_leaves_original_and_cleans_up(tmp_path, monkeypatch):
    path = tmp_path / "note.txt"
    path.write_bytes(b"original")
    edit = tools_for(tmp_path)["edit_project_file"]

    def fail_replace(*args, **kwargs):
        raise OSError("write failed")

    monkeypatch.setattr(os, "replace", fail_replace)
    assert call(edit, path=path.name, old_text="original", new_text="changed").status == "error"
    assert path.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [path]


def test_tools_reject_other_projects_reserved_paths_and_link_aliases(tmp_path):
    workspace = tmp_path / "project"
    other = tmp_path / "other"
    (workspace / ".git").mkdir(parents=True)
    other.mkdir()
    secrets = [other / "secret.txt", workspace / ".env", workspace / ".env.local", workspace / ".git/config"]
    for path in secrets:
        path.write_bytes(b"private")
    (workspace / "link").symlink_to(other, target_is_directory=True)
    (workspace / "alias").symlink_to(workspace / ".env")
    os.link(other / "secret.txt", workspace / "hard-link")
    (workspace / "safe.txt").touch()
    tools = tools_for(workspace)
    listing, read, search, edit, delete = (tools[name] for name in (
        "list_project_files", "read_project_file", "search_project_files", "edit_project_file", "delete_project_file",
    ))
    for directory in ("../other", "link", ".git", str(workspace), "C:\\project"):
        assert call(listing, directory=directory).status == "error"
        assert call(search, directory=directory, query="private").status == "error"

    for path in (
        "../other/secret.txt", "link/secret.txt", "alias", "hard-link", ".env", ".env.local",
        ".ENV", ".git/config", str(other / "secret.txt"), str(workspace / "link" / "secret.txt"),
        str(workspace / "alias"), str(workspace / "hard-link"), str(workspace / ".env.local"),
    ):
        assert call(read, path=path).status == "error"
        assert call(edit, path=path, old_text="private", new_text="leaked").status == "error"
        assert call(delete, path=path).status == "error"
    assert result(read, path=str(workspace / "safe.txt"))["content"] == ""
    assert result(listing)["entries"] == [{"name": "safe.txt", "type": "file"}]
    assert result(search, query="private")["matches"] == []
    assert all(path.read_bytes() == b"private" for path in secrets)


def test_read_stays_in_project_if_workspace_ancestor_changes_after_validation(tmp_path, monkeypatch):
    parent = tmp_path / "workspaces"
    workspace = parent / "project"
    workspace.mkdir(parents=True)
    (workspace / "note.txt").write_text("original", encoding="utf-8")
    other = tmp_path / "other" / "project"
    other.mkdir(parents=True)
    (other / "note.txt").write_text("private", encoding="utf-8")
    read = tools_for(workspace)["read_project_file"]
    workspace_path = project_files.workspace_path

    def move_parent_after_validation(root, path):
        target = workspace_path(root, path)
        parent.rename(tmp_path / "moved")
        parent.symlink_to(other.parent, target_is_directory=True)
        return target

    monkeypatch.setattr(project_files, "workspace_path", move_parent_after_validation)
    assert call(read, path="note.txt").status == "error"


def test_missing_root_is_empty_and_explicit_missing_paths_are_errors(tmp_path):
    workspace = tmp_path / "uncreated"
    tools = tools_for(workspace)
    assert result(tools["list_project_files"])["entries"] == []
    assert result(tools["search_project_files"], query="needle")["matches"] == []
    assert call(tools["list_project_files"], directory="missing").status == "error"
    assert call(tools["search_project_files"], directory="missing", query="needle").status == "error"
    assert call(tools["read_project_file"], path="missing/note.txt").status == "error"
    assert call(tools["edit_project_file"], path="missing/note.txt", old_text="a", new_text="b").status == "error"
    assert not workspace.exists()


def test_file_bounds_and_invalid_utf8_are_handled(tmp_path):
    path = tmp_path / "limit.txt"
    path.write_bytes(b"a" * 128_000)
    (tmp_path / "large.txt").write_bytes(b"needle" + b"a" * 128_000)
    (tmp_path / "binary.txt").write_bytes(b"needle\xff")
    tools = tools_for(tmp_path)
    read, search, edit = (tools[name] for name in ("read_project_file", "search_project_files", "edit_project_file"))
    page = result(read, path=path.name, limit=1_000_000)
    assert len(page["content"]) == page["next_offset"] == 20_000
    assert call(read, path=path.name, offset=-1).status == "error"
    assert call(read, path=path.name, limit=0).status == "error"
    assert call(read, path="large.txt").status == "error"
    assert call(read, path="binary.txt").status == "error"
    assert result(search, query="needle")["matches"] == []
    assert call(edit, path=path.name, old_text="a" * 128_000, new_text="a" * 128_001).status == "error"
    assert path.read_bytes() == b"a" * 128_000


def test_search_bounds_hits_line_excerpts_and_files_scanned(tmp_path):
    (tmp_path / "long.txt").write_text("x" * 2_000 + " hit\nhit", encoding="utf-8")
    search = tools_for(tmp_path)["search_project_files"]
    found = result(search, query="hit", limit=1)
    assert len(found["matches"]) == 1 and found["truncated"]
    match = found["matches"][0]
    assert match["column"] == 2_002 and "hit" in match["text"] and len(match["text"]) <= 320
    for index in range(130):
        (tmp_path / f"empty-{index}.txt").touch()
    bounded = result(search, query="absent")
    assert bounded["matches"] == [] and bounded["truncated"] and bounded["scanned_files"] == 128
    assert call(search, query="").status == "error"


def test_list_shared_documents_finds_free_form_yaml_breadth_first(tmp_path):
    (tmp_path / "a" / "deep").mkdir(parents=True)
    (tmp_path / "b").mkdir()
    (tmp_path / "a" / "deep" / "notes.md").write_text(
        "---\nextra: [one, two]\n---\n正文\n", encoding="utf-8",
    )
    (tmp_path / "b" / "notes.markdown").write_text(
        "---\n自由字段: {completed: true}\n---\n正文\n", encoding="utf-8",
    )
    (tmp_path / "ordinary.md").write_text("# 普通 Markdown\n", encoding="utf-8")
    (tmp_path / "invalid.md").write_text("---\nx: [\n---\n正文\n", encoding="utf-8")
    (tmp_path / "empty.md").write_text("---\nname: 空正文\n---\n \n", encoding="utf-8")
    tool = tools_for(tmp_path)["list_shared_documents"]

    assert result(tool) == {"documents": [
        {"path": "b/notes.markdown", "yaml": "自由字段: {completed: true}\n"},
        {"path": "a/deep/notes.md", "yaml": "extra: [one, two]\n"},
    ]}
    assert result(tool, root="a") == {"documents": [
        {"path": "a/deep/notes.md", "yaml": "extra: [one, two]\n"},
    ]}


def test_shared_documents_yaml_accepts_empty_yaml_but_requires_body():
    from nexora_demo import shared_documents

    assert shared_documents.is_markdown_file("notes.MD")
    assert shared_documents.is_markdown_file("notes.markdown")
    assert not shared_documents.is_markdown_file("notes.txt")
    assert shared_documents.shared_document_yaml(["---\n", "---\n", "正文\n"]) == ""
    assert shared_documents.shared_document_yaml(["---\n", "\n", "---\n", "正文\n"]) == "\n"
    assert shared_documents.shared_document_yaml(["---\n", "value: 1\n", "---\n", " \n"]) is None
    assert shared_documents.shared_document_yaml(["---\n", "value: [\n", "---\n", "正文\n"]) is None
    assert shared_documents.shared_document_yaml(["# 普通 Markdown\n"]) is None


def test_list_shared_documents_uses_read_scope_without_root_enumeration(tmp_path):
    (tmp_path / "one" / "deep").mkdir(parents=True)
    (tmp_path / "two").mkdir()
    (tmp_path / "one" / "deep" / "notes.md").write_text(
        "---\nowner: one\n---\n正文\n", encoding="utf-8",
    )
    (tmp_path / "two" / "notes.md").write_text(
        "---\nowner: two\n---\n正文\n", encoding="utf-8",
    )
    (tmp_path / "private").mkdir()
    (tmp_path / "private" / "notes.md").write_text(
        "---\nowner: private\n---\n正文\n", encoding="utf-8",
    )
    tool = {
        item.name: item for item in project_files.build_project_file_tools(
            tmp_path, read_roots=["one/deep", "two"], write_roots=[],
        )
    }["list_shared_documents"]

    assert result(tool) == {"documents": [
        {"path": "two/notes.md", "yaml": "owner: two\n"},
        {"path": "one/deep/notes.md", "yaml": "owner: one\n"},
    ]}
    assert result(tool, root="one") == {"documents": [
        {"path": "one/deep/notes.md", "yaml": "owner: one\n"},
    ]}
    assert call(tool, root="private").status == "error"


def test_list_shared_documents_preserves_bom_crlf_and_does_not_page(tmp_path):
    for index in range(13):
        (tmp_path / f"doc-{index:02d}.md").write_bytes(
            b"\xef\xbb\xbf---\r\nname: doc\r\nvalue: [one, two]\r\n---\r\nbody\r\n"
        )
    tool = tools_for(tmp_path)["list_shared_documents"]

    documents = result(tool)["documents"]
    assert len(documents) == 13
    assert documents[0] == {
        "path": "doc-00.md", "yaml": "name: doc\r\nvalue: [one, two]\r\n",
    }


def test_list_shared_documents_ignores_read_cap_for_large_markdown(tmp_path):
    large = tmp_path / "large.md"
    large.write_bytes(
        b"---\nname: large\n---\nbody\n" + b"x" * 130_000
    )
    tools = tools_for(tmp_path)

    assert result(tools["list_shared_documents"]) == {"documents": [
        {"path": "large.md", "yaml": "name: large\n"},
    ]}
    assert call(tools["read_project_file"], path="large.md").status == "error"


def test_shared_documents_directory_entries_skip_non_markdown_and_disappeared_entries(
    tmp_path, monkeypatch,
):
    (tmp_path / "folder").mkdir()
    (tmp_path / "kept.md").write_text("---\nname: kept\n---\nbody\n", encoding="utf-8")
    (tmp_path / "ordinary.txt").write_text("ignored", encoding="utf-8")
    (tmp_path / "vanished.md").write_text("---\nname: vanished\n---\nbody\n", encoding="utf-8")
    original_entry_type = project_files._entry_type

    def disappearing_entry_type(entry):
        if entry.name == "vanished.md":
            raise FileNotFoundError(entry.name)
        return original_entry_type(entry)

    monkeypatch.setattr(project_files, "_entry_type", disappearing_entry_type)
    entries = list(project_files.shared_directory_entries(tmp_path, ()))
    assert [(name, kind) for name, kind, _ in entries] == [("folder", "directory"), ("kept.md", "file")]
    assert result(tools_for(tmp_path)["list_shared_documents"]) == {"documents": [
        {"path": "kept.md", "yaml": "name: kept\n"},
    ]}


def test_list_shared_documents_skips_unreadable_descendants_but_not_the_requested_root(
    tmp_path, monkeypatch,
):
    (tmp_path / "blocked").mkdir()
    (tmp_path / "kept.md").write_text("---\nname: kept\n---\nbody\n", encoding="utf-8")
    original_entries = project_files.shared_directory_entries

    def unreadable_descendant(workspace, directory):
        if directory == ("blocked",):
            raise PermissionError("descendant is unreadable")
        return original_entries(workspace, directory)

    monkeypatch.setattr(project_files, "shared_directory_entries", unreadable_descendant)
    tool = tools_for(tmp_path)["list_shared_documents"]

    assert result(tool) == {"documents": [
        {"path": "kept.md", "yaml": "name: kept\n"},
    ]}
    assert call(tool, root="blocked").status == "error"


def test_shared_documents_scope_hint_describes_limited_listing(tmp_path):
    (tmp_path / "docs").mkdir()
    tool = {
        item.name: item for item in project_files.build_project_file_tools(
            tmp_path, read_roots=["docs"], write_roots=[],
        )
    }["list_shared_documents"]

    assert "默认 root='.'" in tool.description
    assert "已授权子树" in tool.description
    assert "项目根目录无读取权限" not in tool.description


def test_list_shared_documents_rejects_unsafe_roots_links_and_unreadable_roots(
    tmp_path, monkeypatch,
):
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    (workspace / ".git").mkdir(parents=True)
    outside.mkdir()
    (outside / "notes.md").write_text("---\nsecret: true\n---\n正文\n", encoding="utf-8")
    (workspace / "link").symlink_to(outside, target_is_directory=True)
    tool = tools_for(workspace)["list_shared_documents"]

    for root in ("../outside", ".git", "link", str(outside), "C:\\project"):
        assert call(tool, root=root).status == "error"

    def unreadable(*_args):
        raise PermissionError("not readable")

    monkeypatch.setattr(project_files, "shared_directory_entries", unreadable)
    assert call(tool).status == "error"


def test_list_shared_documents_missing_default_root_is_empty(tmp_path):
    workspace = tmp_path / "uncreated"
    tool = tools_for(workspace)["list_shared_documents"]

    assert result(tool) == {"documents": []}
    assert call(tool, root="missing").status == "error"
    assert not workspace.exists()
