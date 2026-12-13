import subprocess

import pytest


def git(workspace, *args):
    return subprocess.run(
        ["git", "-C", str(workspace), *args],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ).stdout.decode("utf-8").strip()


def commit_all(workspace, message):
    git(workspace, "add", "-A")
    git(
        workspace,
        "-c", "user.name=Fixture",
        "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false",
        "commit", "-m", message,
    )


def test_branch_changes_compares_head_with_merge_base_and_sorts_files(tmp_path):
    git(tmp_path, "init", "-b", "main")
    (tmp_path / "修改 文件.txt").write_text("旧内容\n", encoding="utf-8")
    (tmp_path / "删除 文件.txt").write_text("删除我\n", encoding="utf-8")
    (tmp_path / "binary.dat").write_bytes(b"\x00old")
    git(tmp_path, "add", ".")
    git(
        tmp_path,
        "-c", "user.name=Fixture",
        "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false",
        "commit", "-m", "baseline",
    )

    git(tmp_path, "switch", "-c", "feature")
    (tmp_path / "修改 文件.txt").write_text("新内容\n", encoding="utf-8")
    (tmp_path / "删除 文件.txt").unlink()
    (tmp_path / "binary.dat").write_bytes(b"\x00new")
    (tmp_path / "新增 '文件'.txt").write_text("新增\n", encoding="utf-8")
    git(tmp_path, "add", "-A")
    git(
        tmp_path,
        "-c", "user.name=Fixture",
        "-c", "user.email=fixture@example.test",
        "-c", "commit.gpgsign=false",
        "commit", "-m", "feature",
    )
    head = git(tmp_path, "rev-parse", "HEAD")
    merge_base = git(tmp_path, "merge-base", "main", head)

    from nexora_demo.branch_changes import branch_changes

    summary = branch_changes(tmp_path)

    assert summary["available"] is True
    assert summary["base"] == "main"
    assert summary["branch"] == "feature"
    assert summary["revision"] != head
    assert merge_base in summary["revision"]
    assert head in summary["revision"]
    assert summary["files"] == [
        {"path": "binary.dat", "status": "modified", "additions": 0, "deletions": 0, "binary": True},
        {"path": "修改 文件.txt", "status": "modified", "additions": 1, "deletions": 1},
        {"path": "删除 文件.txt", "status": "deleted", "additions": 0, "deletions": 1},
        {"path": "新增 '文件'.txt", "status": "added", "additions": 1, "deletions": 0},
    ]
    assert summary["totals"] == {"files": 4, "additions": 2, "deletions": 2}


def test_branch_changes_excludes_commits_added_only_to_the_base_branch(tmp_path):
    git(tmp_path, "init", "-b", "main")
    (tmp_path / "shared.txt").write_text("共享\n", encoding="utf-8")
    commit_all(tmp_path, "shared baseline")
    git(tmp_path, "switch", "-c", "feature")
    (tmp_path / "feature.txt").write_text("分支\n", encoding="utf-8")
    commit_all(tmp_path, "feature work")
    git(tmp_path, "switch", "main")
    (tmp_path / "main-only.txt").write_text("仅默认分支\n", encoding="utf-8")
    commit_all(tmp_path, "base-only work")
    git(tmp_path, "switch", "feature")

    from nexora_demo.branch_changes import branch_changes

    summary = branch_changes(tmp_path)
    assert [file["path"] for file in summary["files"]] == ["feature.txt"]


def test_branch_file_diff_loads_only_the_requested_committed_patch(tmp_path):
    path = "文稿 '引号' 与空格.txt"
    other = "other.txt"
    git(tmp_path, "init", "-b", "main")
    (tmp_path / path).write_text("旧内容\n", encoding="utf-8")
    (tmp_path / other).write_text("其他旧内容\n", encoding="utf-8")
    commit_all(tmp_path, "baseline")
    git(tmp_path, "switch", "-c", "feature")
    (tmp_path / path).write_text("<article>新内容</article>\n", encoding="utf-8")
    (tmp_path / other).write_text("其他新内容\n", encoding="utf-8")
    commit_all(tmp_path, "feature")

    from nexora_demo.branch_changes import branch_changes, branch_file_diff

    summary = branch_changes(tmp_path)
    (tmp_path / path).write_text("尚未提交的内容\n", encoding="utf-8")
    detail = branch_file_diff(tmp_path, path, revision=summary["revision"])

    assert detail["path"] == path
    assert "-旧内容" in detail["patch"]
    assert "+<article>新内容</article>" in detail["patch"]
    assert "尚未提交的内容" not in detail["patch"]
    assert "其他旧内容" not in detail["patch"]
    assert "其他新内容" not in detail["patch"]


def test_branch_file_diff_rejects_a_stale_revision(tmp_path):
    git(tmp_path, "init", "-b", "main")
    path = "draft.txt"
    (tmp_path / path).write_text("基线\n", encoding="utf-8")
    commit_all(tmp_path, "baseline")
    git(tmp_path, "switch", "-c", "feature")
    (tmp_path / path).write_text("第一版\n", encoding="utf-8")
    commit_all(tmp_path, "first")

    from nexora_demo.branch_changes import BranchChangeError, branch_changes, branch_file_diff

    summary = branch_changes(tmp_path)
    (tmp_path / path).write_text("第二版\n", encoding="utf-8")
    commit_all(tmp_path, "second")

    with pytest.raises(BranchChangeError) as caught:
        branch_file_diff(tmp_path, path, revision=summary["revision"])

    assert caught.value.status_code == 409
    assert "刷新" in str(caught.value)


def test_branch_file_diff_rejects_revision_when_only_the_base_moves(tmp_path):
    git(tmp_path, "init", "-b", "main")
    path = "draft.txt"
    (tmp_path / path).write_text("基线\n", encoding="utf-8")
    commit_all(tmp_path, "baseline")
    git(tmp_path, "switch", "-c", "feature")
    (tmp_path / path).write_text("分支修改\n", encoding="utf-8")
    commit_all(tmp_path, "feature")
    head = git(tmp_path, "rev-parse", "HEAD")

    from nexora_demo.branch_changes import BranchChangeError, branch_changes, branch_file_diff

    summary = branch_changes(tmp_path)
    assert summary["files"][0]["path"] == path
    git(tmp_path, "branch", "-f", "main", "feature")
    assert git(tmp_path, "rev-parse", "HEAD") == head

    with pytest.raises(BranchChangeError) as caught:
        branch_file_diff(tmp_path, path, revision=summary["revision"])

    assert caught.value.status_code == 409
    refreshed = branch_changes(tmp_path)
    assert refreshed["revision"] != summary["revision"]
    assert refreshed["files"] == []


def test_branch_file_diff_checks_only_the_requested_path(tmp_path, monkeypatch):
    git(tmp_path, "init", "-b", "main")
    (tmp_path / "a.txt").write_text("baseline\n", encoding="utf-8")
    commit_all(tmp_path, "baseline")
    git(tmp_path, "switch", "-c", "feature")
    (tmp_path / "a.txt").write_text("changed\n", encoding="utf-8")
    (tmp_path / "a.txt.extra").write_text("also changed\n", encoding="utf-8")
    commit_all(tmp_path, "feature")

    from nexora_demo import branch_changes as branch_changes_module

    summary = branch_changes_module.branch_changes(tmp_path)

    def fail_full_scan(*_args, **_kwargs):
        raise AssertionError("branch file loading scanned every changed file")

    monkeypatch.setattr(branch_changes_module, "_changed_files", fail_full_scan)
    detail = branch_changes_module.branch_file_diff(tmp_path, "a.txt", revision=summary["revision"])
    assert detail["path"] == "a.txt"
    assert "+changed" in detail["patch"]
    assert "a.txt.extra" not in detail["patch"]


def test_branch_file_diff_supports_git_paths_with_newline_and_unicode(tmp_path):
    git(tmp_path, "init", "-b", "main")
    path = "文稿\n'引号'.txt"
    (tmp_path / path).write_text("旧内容\n", encoding="utf-8")
    commit_all(tmp_path, "baseline")
    git(tmp_path, "switch", "-c", "feature")
    (tmp_path / path).write_text("新内容\n", encoding="utf-8")
    commit_all(tmp_path, "feature")

    from nexora_demo.branch_changes import branch_changes, branch_file_diff

    summary = branch_changes(tmp_path)
    detail = branch_file_diff(tmp_path, path, revision=summary["revision"])
    assert detail["path"] == path
    assert "+新内容" in detail["patch"]


def test_branch_file_diff_rejects_unknown_paths_and_arbitrary_revisions(tmp_path):
    git(tmp_path, "init", "-b", "main")
    path = "draft.txt"
    (tmp_path / path).write_text("基线\n", encoding="utf-8")
    commit_all(tmp_path, "baseline")
    git(tmp_path, "switch", "-c", "feature")
    (tmp_path / path).write_text("修改\n", encoding="utf-8")
    commit_all(tmp_path, "feature")

    from nexora_demo.branch_changes import BranchChangeError, branch_changes, branch_file_diff

    summary = branch_changes(tmp_path)
    for invalid in ("missing.txt", "../draft.txt", str(tmp_path / path)):
        with pytest.raises(BranchChangeError) as caught:
            branch_file_diff(tmp_path, invalid, revision=summary["revision"])
        assert caught.value.status_code == 404

    with pytest.raises(BranchChangeError) as caught:
        branch_file_diff(tmp_path, path, revision="main")
    assert caught.value.status_code == 409


def test_project_inside_an_ancestor_repository_is_unavailable(tmp_path, monkeypatch):
    git(tmp_path, "init", "-b", "main")
    (tmp_path / "root.txt").write_text("ancestor\n", encoding="utf-8")
    commit_all(tmp_path, "baseline")
    managed = tmp_path / "managed project"
    managed.mkdir()
    (managed / "note.txt").write_text("project\n", encoding="utf-8")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / ".git"))
    monkeypatch.setenv("GIT_WORK_TREE", str(managed))

    from nexora_demo.branch_changes import BranchChangeError, branch_changes, branch_file_diff

    summary = branch_changes(managed)
    assert summary == {
        "available": False,
        "base": None,
        "branch": None,
        "revision": None,
        "files": [],
        "totals": {"files": 0, "additions": 0, "deletions": 0},
        "reason": "当前项目不是 Git 工作树根目录，分支比较不可用。",
    }
    with pytest.raises(BranchChangeError) as caught:
        branch_file_diff(managed, "note.txt")
    assert caught.value.status_code == 404


def test_origin_head_is_preferred_over_local_main(tmp_path):
    git(tmp_path, "init", "-b", "main")
    path = "draft.txt"
    (tmp_path / path).write_text("基线\n", encoding="utf-8")
    commit_all(tmp_path, "baseline")
    main_revision = git(tmp_path, "rev-parse", "HEAD")
    git(tmp_path, "switch", "-c", "feature")
    (tmp_path / path).write_text("分支修改\n", encoding="utf-8")
    commit_all(tmp_path, "feature")
    git(tmp_path, "update-ref", "refs/remotes/origin/main", main_revision)
    git(tmp_path, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")

    from nexora_demo.branch_changes import branch_changes

    summary = branch_changes(tmp_path)
    assert summary["base"] == "origin/main"
    assert summary["branch"] == "feature"


def test_current_default_branch_is_an_available_empty_comparison(tmp_path):
    git(tmp_path, "init", "-b", "main")
    (tmp_path / "draft.txt").write_text("基线\n", encoding="utf-8")
    commit_all(tmp_path, "baseline")

    from nexora_demo.branch_changes import branch_changes

    summary = branch_changes(tmp_path)
    assert summary["available"] is True
    assert summary["base"] == "main"
    assert summary["branch"] == "main"
    assert summary["files"] == []
    assert summary["totals"] == {"files": 0, "additions": 0, "deletions": 0}


def test_branch_file_diff_handles_added_deleted_and_binary_files(tmp_path):
    git(tmp_path, "init", "-b", "main")
    (tmp_path / "removed.txt").write_text("移除\n", encoding="utf-8")
    commit_all(tmp_path, "baseline")
    git(tmp_path, "switch", "-c", "feature")
    (tmp_path / "removed.txt").unlink()
    (tmp_path / "added.txt").write_text("加入\n", encoding="utf-8")
    (tmp_path / "binary.bin").write_bytes(b"\x00binary")
    commit_all(tmp_path, "feature")

    from nexora_demo.branch_changes import branch_changes, branch_file_diff

    revision = branch_changes(tmp_path)["revision"]
    added = branch_file_diff(tmp_path, "added.txt", revision=revision)
    removed = branch_file_diff(tmp_path, "removed.txt", revision=revision)
    binary = branch_file_diff(tmp_path, "binary.bin", revision=revision)

    assert "--- /dev/null" in added["patch"]
    assert "+加入" in added["patch"]
    assert "+++ /dev/null" in removed["patch"]
    assert "-移除" in removed["patch"]
    assert "Binary files" in binary["patch"]


def test_branch_results_are_bounded_and_do_not_run_configured_diff_helpers(tmp_path, monkeypatch):
    git(tmp_path, "init", "-b", "main")
    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).write_text("baseline\n", encoding="utf-8")
    (tmp_path / ".gitattributes").write_text("*.txt diff=untrusted\n", encoding="utf-8")
    commit_all(tmp_path, "baseline")
    git(tmp_path, "switch", "-c", "feature")
    for name in ("a.txt", "b.txt", "c.txt"):
        (tmp_path / name).write_text("changed " + "x" * 100 + "\n", encoding="utf-8")
    commit_all(tmp_path, "feature")

    marker = tmp_path / "diff-helper-ran"
    helper = tmp_path / "diff-helper.sh"
    helper.write_text(f"#!/bin/sh\n: > '{marker}'\n", encoding="utf-8")
    helper.chmod(0o755)
    git(tmp_path, "config", "diff.external", str(helper))
    git(tmp_path, "config", "diff.untrusted.textconv", str(helper))

    from nexora_demo import branch_changes as branch_changes_module

    monkeypatch.setattr(branch_changes_module, "_MAX_BRANCH_FILES", 2)
    monkeypatch.setattr(branch_changes_module, "_MAX_PATCH_BYTES", 24)
    summary = branch_changes_module.branch_changes(tmp_path)
    detail = branch_changes_module.branch_file_diff(tmp_path, "a.txt", revision=summary["revision"])

    assert summary["truncated"] is True
    assert [file["path"] for file in summary["files"]] == ["a.txt", "b.txt"]
    assert detail["truncated"] is True
    assert len(detail["patch"].encode("utf-8")) <= 24
    assert not marker.exists()


def test_branch_totals_include_changes_beyond_the_file_limit(tmp_path):
    from nexora_demo.branch_changes import _MAX_BRANCH_FILES, branch_changes

    git(tmp_path, "init", "-b", "main")
    (tmp_path / "z-removed.txt").write_text("old\nsecond\n", encoding="utf-8")
    commit_all(tmp_path, "baseline")
    git(tmp_path, "switch", "-c", "feature")
    visible_paths = [f"added-{index:03}.txt" for index in range(_MAX_BRANCH_FILES)]
    for path in visible_paths:
        (tmp_path / path).write_text("new\n", encoding="utf-8")
    (tmp_path / "z-extra.txt").write_text("new\nsecond\n", encoding="utf-8")
    (tmp_path / "z-removed.txt").unlink()
    (tmp_path / "z-binary.dat").write_bytes(b"\x00binary")
    commit_all(tmp_path, "feature")

    summary = branch_changes(tmp_path)

    assert summary["truncated"] is True
    assert [file["path"] for file in summary["files"]] == visible_paths
    assert summary["totals"] == {
        "files": _MAX_BRANCH_FILES + 3, "additions": _MAX_BRANCH_FILES + 2, "deletions": 2,
    }


@pytest.mark.parametrize("has_main", [False, True], ids=["missing-base", "unrelated-base"])
def test_unavailable_branch_totals_are_zero(tmp_path, has_main):
    from nexora_demo.branch_changes import branch_changes

    git(tmp_path, "init", "-b", "main" if has_main else "feature")
    if has_main:
        (tmp_path / "main.txt").write_text("baseline\n", encoding="utf-8")
        commit_all(tmp_path, "baseline")
        git(tmp_path, "switch", "--orphan", "feature")
    (tmp_path / "feature.txt").write_text("new\n", encoding="utf-8")
    commit_all(tmp_path, "feature")

    summary = branch_changes(tmp_path)

    assert summary["available"] is False
    assert summary["base"] == ("main" if has_main else None)
    assert summary["branch"] == "feature"
    assert summary["files"] == []
    assert summary["totals"] == {"files": 0, "additions": 0, "deletions": 0}


@pytest.mark.parametrize("has_head", [False, True], ids=["unborn", "head"])
def test_working_tree_totals_include_changes_beyond_the_file_limit(tmp_path, has_head):
    from nexora_demo.branch_changes import _MAX_BRANCH_FILES, working_tree_changes

    git(tmp_path, "init", "-b", "main")
    replacement = "z-replacement\n'quoted'.txt"
    if has_head:
        for path in ("z-tracked.txt", replacement, "z-unchanged.txt"):
            (tmp_path / path).write_text("old\n", encoding="utf-8")
        commit_all(tmp_path, "baseline")
        git(tmp_path, "rm", "--cached", replacement, "z-unchanged.txt")
        (tmp_path / replacement).write_text("new\nsecond\nthird\n", encoding="utf-8")
        (tmp_path / "z-tracked.txt").unlink()
    visible_paths = [f"added-{index:03}.txt" for index in range(_MAX_BRANCH_FILES)]
    for path in visible_paths:
        (tmp_path / path).write_text("new\n", encoding="utf-8")
    git(tmp_path, "add", visible_paths[0])
    (tmp_path / "z-binary.dat").write_bytes(b"\x00binary")
    (tmp_path / "z-extra.txt").write_text("new\nsecond\n", encoding="utf-8")
    (tmp_path / "z-link.txt").symlink_to(tmp_path / "z-extra.txt")
    (tmp_path / "z-reserved").mkdir()
    (tmp_path / "z-reserved" / ".env").write_text("SECRETS=hidden\n", encoding="utf-8")

    summary = working_tree_changes(tmp_path)

    assert summary["base"] == ("HEAD" if has_head else None)
    assert summary["truncated"] is True
    assert [file["path"] for file in summary["files"]] == visible_paths
    if has_head:
        assert summary["totals"] == {
            "files": _MAX_BRANCH_FILES + 4, "additions": _MAX_BRANCH_FILES + 5, "deletions": 2,
        }
    else:
        assert summary["totals"] == {
            "files": _MAX_BRANCH_FILES + 2, "additions": _MAX_BRANCH_FILES + 2, "deletions": 0,
        }


def test_working_tree_totals_count_only_binary_files_and_handle_no_changes(tmp_path):
    from nexora_demo.branch_changes import working_tree_changes

    assert working_tree_changes(tmp_path)["totals"] == {"files": 0, "additions": 0, "deletions": 0}
    git(tmp_path, "init", "-b", "main")
    empty = working_tree_changes(tmp_path)
    assert empty["available"] is True
    assert empty["files"] == []
    assert empty["totals"] == {"files": 0, "additions": 0, "deletions": 0}

    (tmp_path / "binary.dat").write_bytes(b"\x00binary")
    summary = working_tree_changes(tmp_path)
    assert summary["files"] == [{
        "path": "binary.dat", "status": "added", "additions": 0, "deletions": 0, "binary": True,
    }]
    assert summary["totals"] == {"files": 1, "additions": 0, "deletions": 0}
