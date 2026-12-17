from collections.abc import Iterator
import difflib
from io import BytesIO
from itertools import batched
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import subprocess

from .project_files import (
    MAX_PROJECT_FILE_BYTES,
    ProjectFileError,
    is_reserved_project_path,
    read_project_file_bytes,
    validate_project_file_path,
)


_GIT_TIMEOUT_SECONDS = 3
_MAX_BRANCH_FILES = 500
_MAX_PATCH_BYTES = 200_000
_BLOB_BATCH_SIZE = 32
_REVISION_PATTERN = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
_REVISION = re.compile(_REVISION_PATTERN)
_REVISION_TOKEN = re.compile(f"{_REVISION_PATTERN}:{_REVISION_PATTERN}")


class BranchChangeError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def _unavailable(reason: str, *, base: str | None = None, branch: str | None = None) -> dict:
    return {
        "available": False,
        "base": base,
        "branch": branch,
        "revision": None,
        "files": [],
        "reason": reason,
        "totals": {"files": 0, "additions": 0, "deletions": 0},
    }


def _git(workspace: Path, *args: str, input_data: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    environment = os.environ.copy()
    for name in (
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "GIT_COMMON_DIR",
        "GIT_CONFIG_COUNT",
        "GIT_CONFIG_PARAMETERS",
        "GIT_DIR",
        "GIT_INDEX_FILE",
        "GIT_OBJECT_DIRECTORY",
        "GIT_PREFIX",
        "GIT_WORK_TREE",
    ):
        environment.pop(name, None)
    environment.update({
        "GIT_EXTERNAL_DIFF": "",
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_PAGER": "cat",
        "GIT_TERMINAL_PROMPT": "0",
        "LC_ALL": "C",
    })
    try:
        return subprocess.run(
            ["git", "--no-optional-locks", "-C", str(workspace), *args],
            stdin=subprocess.DEVNULL if input_data is None else None,
            input=input_data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=_GIT_TIMEOUT_SECONDS,
            env=environment,
            check=False,
        )
    except subprocess.TimeoutExpired as error:
        raise BranchChangeError("读取 Git 分支信息超时，请稍后重试。") from error
    except OSError as error:
        raise BranchChangeError("无法读取该项目的 Git 分支信息。") from error


def _workspace_root(workspace: Path) -> Path:
    try:
        root = Path(workspace).resolve(strict=True)
    except (OSError, RuntimeError):
        raise BranchChangeError("项目目录不存在或无法访问。", 404) from None
    if not root.is_dir():
        raise BranchChangeError("项目目录不存在或无法访问。", 404)
    top_level = _git(root, "rev-parse", "--show-toplevel")
    if top_level.returncode:
        raise BranchChangeError("当前项目不是可用的 Git 工作树。", 404)
    try:
        git_root = Path(os.fsdecode(top_level.stdout.rstrip(b"\n"))).resolve(strict=True)
    except (OSError, RuntimeError):
        raise BranchChangeError("当前项目不是可用的 Git 工作树。", 404) from None
    if git_root != root:
        raise BranchChangeError("当前项目不是 Git 工作树根目录，分支比较不可用。", 404)
    return root


def _commit(workspace: Path, ref: str) -> str | None:
    result = _git(workspace, "rev-parse", "--verify", f"{ref}^{{commit}}")
    if result.returncode:
        return None
    revision = result.stdout.decode("ascii", errors="ignore").strip()
    return revision if _REVISION.fullmatch(revision) else None


def _head(workspace: Path) -> str:
    revision = _commit(workspace, "HEAD")
    if revision is None:
        raise BranchChangeError("当前项目尚无已提交版本，分支比较不可用。", 404)
    return revision


def _branch(workspace: Path) -> str:
    result = _git(workspace, "symbolic-ref", "--quiet", "--short", "HEAD")
    branch = result.stdout.decode("utf-8", errors="replace").strip()
    if result.returncode or not branch:
        return "detached HEAD"
    return branch


def _base(workspace: Path) -> tuple[str, str] | None:
    candidates: list[str] = []
    origin_head = _git(workspace, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    if not origin_head.returncode:
        name = origin_head.stdout.decode("utf-8", errors="replace").strip()
        if name:
            candidates.append(name)
    candidates.extend(("main", "master", "origin/main", "origin/master"))
    seen = set()
    for name in candidates:
        if name in seen:
            continue
        seen.add(name)
        base_commit = _commit(workspace, name)
        if base_commit is None:
            continue
        return name, base_commit
    return None


def _path(value: bytes) -> str:
    return value.decode("utf-8", errors="replace")


def _worktree_config_args(workspace: Path) -> tuple[str, ...]:
    result = _git(workspace, "config", "--null", "--name-only", "--list")
    if result.returncode:
        raise BranchChangeError("无法读取 Git 项目配置。")
    overrides = {
        os.fsdecode(key)
        for key in result.stdout.split(b"\0")
        if key
    }
    arguments = ["-c", "core.fsmonitor=false"]
    for key in sorted(overrides):
        if not key.startswith("filter."):
            continue
        if key.endswith((".clean", ".process")):
            arguments.extend(("-c", f"{key}="))
        elif key.endswith(".required"):
            arguments.extend(("-c", f"{key}=false"))
    return tuple(arguments)


def _revision_token(merge_base: str, head: str) -> str:
    return f"{merge_base}:{head}"


def _validate_path(value: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 4_096
        or "\x00" in value
        or PurePosixPath(value).is_absolute()
        or PureWindowsPath(value).anchor
        or ".." in PurePosixPath(value).parts
    ):
        raise BranchChangeError("文件路径无效或不在当前分支变更中。", 404)
    return value


def _diff_rows(statuses_output: bytes, numbers_output: bytes) -> list[dict]:
    statuses = statuses_output.split(b"\0")
    status_by_path = {}
    for index in range(0, len(statuses) - 1, 2):
        status = statuses[index][:1].decode("ascii", errors="ignore")
        if statuses[index + 1]:
            status_by_path[_path(statuses[index + 1])] = status

    rows = []
    numbered_paths = set()
    for record in numbers_output.split(b"\0"):
        if not record:
            continue
        fields = record.split(b"\t", 2)
        if len(fields) != 3:
            continue
        added, deleted, path = fields
        binary = added == b"-" and deleted == b"-"
        try:
            additions = 0 if binary else int(added)
            deletions = 0 if binary else int(deleted)
        except ValueError:
            continue
        decoded_path = _path(path)
        status = status_by_path.get(decoded_path, "M")
        row = {
            "path": decoded_path,
            "status": {"A": "added", "D": "deleted"}.get(status, "modified"),
            "additions": additions,
            "deletions": deletions,
        }
        if binary:
            row["binary"] = True
        rows.append(row)
        numbered_paths.add(decoded_path)

    for path, status in status_by_path.items():
        if path not in numbered_paths:
            rows.append({
                "path": path,
                "status": {"A": "added", "D": "deleted"}.get(status, "modified"),
                "additions": 0,
                "deletions": 0,
            })
    rows.sort(key=lambda row: row["path"])
    return rows


def _changed_files(workspace: Path, base_commit: str, head: str) -> list[dict]:
    common = (
        "-z",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        base_commit,
        head,
    )
    statuses_result = _git(workspace, "diff", "--name-status", *common)
    numbers_result = _git(workspace, "diff", "--numstat", *common)
    if statuses_result.returncode or numbers_result.returncode:
        raise BranchChangeError("无法读取 Git 分支变更。")
    return _diff_rows(statuses_result.stdout, numbers_result.stdout)


def _path_status(workspace: Path, base_commit: str, head: str, path: str) -> str | None:
    result = _git(
        workspace,
        "--literal-pathspecs",
        "diff",
        "--name-status",
        "-z",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        base_commit,
        head,
        "--",
        path,
    )
    if result.returncode:
        raise BranchChangeError("无法读取该文件的分支状态。")
    records = result.stdout.split(b"\0")
    for index in range(0, len(records) - 1, 2):
        if records[index + 1] and _path(records[index + 1]) == path:
            return records[index][:1].decode("ascii", errors="ignore") or None
    return None


def _worktree_path_status(
    workspace: Path, head: str, path: str, config_args: tuple[str, ...],
) -> str | None:
    result = _git(
        workspace,
        *config_args,
        "--literal-pathspecs",
        "diff",
        "--name-status",
        "-z",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        head,
        "--",
        path,
    )
    if result.returncode:
        raise BranchChangeError("无法读取该文件的工作树状态。")
    records = result.stdout.split(b"\0")
    for index in range(0, len(records) - 1, 2):
        if records[index + 1] and _path(records[index + 1]) == path:
            return records[index][:1].decode("ascii", errors="ignore") or None
    return None


def _list_git_paths(
    workspace: Path, config_args: tuple[str, ...], *arguments: str,
) -> list[str]:
    result = _git(workspace, *config_args, *arguments)
    if result.returncode:
        raise BranchChangeError("无法读取 Git 工作树文件列表。")
    return sorted({_path(path) for path in result.stdout.split(b"\0") if path})


def _bounded_text(data: bytes, truncated: bool) -> str | None:
    if b"\x00" in data:
        return None
    try:
        return data.decode("utf-8", errors="strict" if not truncated else "ignore")
    except UnicodeDecodeError:
        return None


def _untracked_row(workspace: Path, path: str) -> dict | None:
    try:
        data, truncated = read_project_file_bytes(workspace, path)
    except ProjectFileError:
        return None
    content = _bounded_text(data, truncated)
    if content is None:
        return {
            "path": path,
            "status": "added",
            "additions": 0,
            "deletions": 0,
            "binary": True,
        }
    return {
        "path": path,
        "status": "added",
        "additions": len(content.splitlines()),
        "deletions": 0,
    }


def _worktree_changed_files(workspace: Path, head: str, config_args: tuple[str, ...]) -> list[dict]:
    common = (
        "-z",
        "--no-renames",
        "--no-ext-diff",
        "--no-textconv",
        head,
    )
    statuses_result = _git(
        workspace, *config_args, "--literal-pathspecs", "diff", "--name-status", *common,
    )
    numbers_result = _git(
        workspace, *config_args, "--literal-pathspecs", "diff", "--numstat", *common,
    )
    if statuses_result.returncode or numbers_result.returncode:
        raise BranchChangeError("无法读取 Git 工作树变更。")
    return _diff_rows(statuses_result.stdout, numbers_result.stdout)


def _untracked_paths(workspace: Path, config_args: tuple[str, ...]) -> list[str]:
    return _list_git_paths(
        workspace, config_args, "ls-files", "--others", "--exclude-standard", "-z",
    )


def _unborn_paths(workspace: Path, config_args: tuple[str, ...]) -> list[str]:
    staged = _list_git_paths(workspace, config_args, "ls-files", "--cached", "-z")
    return sorted(set(staged) | set(_untracked_paths(workspace, config_args)))


def _batch_blob_contents(workspace: Path, sizes: dict[bytes, int]) -> dict[bytes, bytes]:
    if not sizes:
        return {}
    result = _git(workspace, "cat-file", "--batch", input_data=b"\n".join(sizes) + b"\n")
    if result.returncode:
        raise BranchChangeError("无法读取该文件的已提交版本。")
    contents = {}
    with BytesIO(result.stdout) as stream:
        for object_id, size in sizes.items():
            if stream.readline() != b"%s blob %d\n" % (object_id, size):
                raise BranchChangeError("无法读取该文件的已提交版本。")
            contents[object_id] = stream.read(size)
            if stream.read(1) != b"\n":
                raise BranchChangeError("无法读取该文件的已提交版本。")
    return contents


def _head_blobs(workspace: Path, head: str, paths: list[str]) -> Iterator[tuple[bytes, bool] | None]:
    # 分批读取已删除后重建的文件，保持 Git 命令的参数与输出有界。
    for batch in batched(paths, _BLOB_BATCH_SIZE):
        tree = _git(workspace, "--literal-pathspecs", "ls-tree", "-l", "-z", head, "--", *batch)
        if tree.returncode:
            raise BranchChangeError("无法读取该文件的已提交版本。")
        objects_by_path = {}
        for record in tree.stdout.split(b"\0"):
            metadata, separator, recorded_path = record.partition(b"\t")
            fields = metadata.split()
            if not separator or len(fields) != 4 or fields[1] != b"blob":
                continue
            try:
                size = int(fields[3])
            except ValueError as error:
                raise BranchChangeError("无法读取该文件的已提交版本。") from error
            objects_by_path[_path(recorded_path)] = (fields[2], size)
        contents = _batch_blob_contents(workspace, {
            object_id: size for object_id, size in objects_by_path.values() if size <= MAX_PROJECT_FILE_BYTES
        })
        for path in batch:
            entry = objects_by_path.get(path)
            if entry is None:
                yield None
                continue
            object_id, size = entry
            yield (b"", True) if size > MAX_PROJECT_FILE_BYTES else (contents[object_id], False)


def _text_counts(before: str, after: str) -> tuple[int, int]:
    additions = deletions = 0
    for tag, first_start, first_end, second_start, second_end in difflib.SequenceMatcher(
        None, before.splitlines(), after.splitlines(),
    ).get_opcodes():
        if tag in {"replace", "delete"}:
            deletions += first_end - first_start
        if tag in {"replace", "insert"}:
            additions += second_end - second_start
    return additions, deletions


def _replacement_row(
    workspace: Path, path: str, fallback: dict, committed: tuple[bytes, bool] | None,
) -> dict | None:
    try:
        current, current_truncated = read_project_file_bytes(workspace, path)
    except ProjectFileError as error:
        return fallback if error.status_code == 404 else None
    if committed is None:
        return fallback
    before, before_truncated = committed
    if before_truncated or current_truncated:
        return {
            "path": path,
            "status": "modified",
            "additions": 0,
            "deletions": 0,
            "binary": True,
        }
    before_text = _bounded_text(before, truncated=False)
    after_text = _bounded_text(current, truncated=False)
    if before_text is None or after_text is None:
        return {
            "path": path,
            "status": "modified",
            "additions": 0,
            "deletions": 0,
            "binary": True,
        }
    if before_text == after_text:
        return None
    additions, deletions = _text_counts(before_text, after_text)
    return {
        "path": path,
        "status": "modified",
        "additions": additions,
        "deletions": deletions,
    }


def _bounded_worktree_rows(
    workspace: Path, head: str | None, config_args: tuple[str, ...],
) -> tuple[list[dict], dict[str, int], bool]:
    if head is None:
        tracked = {}
        untracked = set(_unborn_paths(workspace, config_args))
    else:
        tracked = {row["path"]: row for row in _worktree_changed_files(workspace, head, config_args)}
        untracked = set(_untracked_paths(workspace, config_args))
    candidates = sorted(set(tracked) | untracked)
    replacements = _head_blobs(workspace, head, [
        path for path in candidates if path in tracked and path in untracked and not is_reserved_project_path(path)
    ]) if head is not None else iter(())
    inspect_limit = _MAX_BRANCH_FILES + 1
    rows = []
    totals = {"files": 0, "additions": 0, "deletions": 0}
    for position, path in enumerate(candidates):
        if is_reserved_project_path(path):
            continue
        tracked_row = tracked.get(path)
        if tracked_row is not None and path in untracked:
            row = _replacement_row(workspace, path, tracked_row, next(replacements))
        elif tracked_row is not None:
            row = tracked_row
        else:
            row = _untracked_row(workspace, path)
        if row is None:
            continue
        totals["files"] += 1
        totals["additions"] += row["additions"]
        totals["deletions"] += row["deletions"]
        if position < inspect_limit:
            rows.append(row)
    truncated = len(candidates) > inspect_limit or len(rows) > _MAX_BRANCH_FILES
    return rows[:_MAX_BRANCH_FILES], totals, truncated


def working_tree_changes(workspace: Path) -> dict:
    try:
        root = _workspace_root(workspace)
    except BranchChangeError as error:
        if error.status_code == 404:
            return _unavailable(str(error))
        raise
    branch = _branch(root)
    config_args = _worktree_config_args(root)
    head = _commit(root, "HEAD")
    rows, totals, truncated = _bounded_worktree_rows(root, head, config_args)
    summary = {
        "available": True,
        "base": "HEAD" if head is not None else None,
        "branch": branch,
        "revision": None,
        "files": rows,
        "totals": totals,
    }
    if truncated:
        summary["truncated"] = True
    return summary


def _patch_name(path: str) -> str:
    escaped = path.replace("\\", "\\\\").replace('"', '\\"')
    escaped = escaped.replace("\t", "\\t").replace("\r", "\\r").replace("\n", "\\n")
    return f'"{escaped}"' if escaped != path else path


def _patch_detail(path: str, patch: bytes, *, input_truncated: bool = False) -> dict:
    truncated = input_truncated or len(patch) > _MAX_PATCH_BYTES
    detail = {
        "path": path,
        "patch": patch[:_MAX_PATCH_BYTES].decode("utf-8", errors="replace"),
    }
    if truncated:
        detail["truncated"] = True
    return detail


def _unified_patch(path: str, before: str, after: str, *, creation: bool = False) -> str:
    patch_path = _patch_name(path)
    lines = difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile="/dev/null" if creation else f"a/{patch_path}",
        tofile=f"b/{patch_path}",
        lineterm="",
    )
    text = "".join(line if line.endswith("\n") else line + "\n" for line in lines)
    if text:
        return text
    if creation:
        return f"--- /dev/null\n+++ b/{patch_path}\n"
    return f"--- a/{patch_path}\n+++ b/{patch_path}\n"


def _untracked_patch(workspace: Path, path: str) -> dict:
    try:
        data, truncated = read_project_file_bytes(workspace, path)
    except ProjectFileError as error:
        raise BranchChangeError(str(error), error.status_code) from error
    content = _bounded_text(data, truncated)
    patch_path = _patch_name(path)
    if content is None:
        return _patch_detail(
            path,
            f"Binary files /dev/null and b/{patch_path} differ\n".encode("utf-8"),
        )
    text = _unified_patch(path, "", content, creation=True)
    return _patch_detail(path, text.encode("utf-8"), input_truncated=truncated)


def _replacement_patch(workspace: Path, head: str, path: str) -> dict:
    try:
        current, current_truncated = read_project_file_bytes(workspace, path)
    except ProjectFileError as error:
        raise BranchChangeError(str(error), error.status_code) from error
    committed = next(_head_blobs(workspace, head, [path]))
    if committed is None:
        raise BranchChangeError("无法读取该文件的已提交版本。", 404)
    before, before_truncated = committed
    if before_truncated:
        raise BranchChangeError("该文件的已提交版本超过 128 KB，无法生成工作树差异。")
    before_text = _bounded_text(before, truncated=False)
    after_text = _bounded_text(current, current_truncated)
    patch_path = _patch_name(path)
    if before_text is None or after_text is None:
        return _patch_detail(
            path,
            f"Binary files a/{patch_path} and b/{patch_path} differ\n".encode("utf-8"),
        )
    if before_text == after_text and not current_truncated:
        raise BranchChangeError("文件内容与 HEAD 相同，不在当前工作树变更中。", 404)
    return _patch_detail(
        path,
        _unified_patch(path, before_text, after_text).encode("utf-8"),
        input_truncated=current_truncated,
    )


def working_tree_file_diff(workspace: Path, path: str) -> dict:
    root = _workspace_root(workspace)
    try:
        path = validate_project_file_path(root, path)
    except ProjectFileError as error:
        raise BranchChangeError(str(error), error.status_code) from error
    path = _validate_path(path)
    config_args = _worktree_config_args(root)
    head = _commit(root, "HEAD")
    if head is None:
        if path not in _unborn_paths(root, config_args):
            raise BranchChangeError("文件不在当前工作树变更中。", 404)
        return _untracked_patch(root, path)

    untracked = path in _untracked_paths(root, config_args)
    status = _worktree_path_status(root, head, path, config_args)
    if status is not None and untracked:
        return _replacement_patch(root, head, path)
    if status is not None:
        if status != "D":
            try:
                read_project_file_bytes(root, path)
            except ProjectFileError as error:
                raise BranchChangeError(str(error), error.status_code) from error
        result = _git(
            root,
            *config_args,
            "--literal-pathspecs",
            "diff",
            "--no-ext-diff",
            "--no-textconv",
            "--no-color",
            "--no-renames",
            "--full-index",
            "--unified=3",
            head,
            "--",
            path,
        )
        if result.returncode:
            raise BranchChangeError("无法读取该文件的工作树差异。")
        return _patch_detail(path, result.stdout)

    if not untracked:
        raise BranchChangeError("文件不在当前工作树变更中。", 404)
    return _untracked_patch(root, path)


def branch_changes(workspace: Path) -> dict:
    try:
        root = _workspace_root(workspace)
        head = _head(root)
    except BranchChangeError as error:
        if error.status_code == 404:
            return _unavailable(str(error))
        raise
    branch = _branch(root)
    selected_base = _base(root)
    if selected_base is None:
        return _unavailable("未找到可比较的本地默认分支。", branch=branch)
    base, base_commit = selected_base
    merge_base = _git(root, "merge-base", base_commit, head)
    if merge_base.returncode:
        return _unavailable("当前分支与默认分支没有共同提交。", base=base, branch=branch)
    merge_base_revision = merge_base.stdout.decode("ascii", errors="ignore").strip()
    if not _REVISION.fullmatch(merge_base_revision):
        raise BranchChangeError("无法确定 Git 分支的共同提交。")

    files = _changed_files(root, merge_base_revision, head)
    summary = {
        "available": True,
        "base": base,
        "branch": branch,
        "revision": _revision_token(merge_base_revision, head),
        "files": files[:_MAX_BRANCH_FILES],
        "totals": {
            "files": len(files),
            "additions": sum(row["additions"] for row in files),
            "deletions": sum(row["deletions"] for row in files),
        },
    }
    if len(files) > _MAX_BRANCH_FILES:
        summary["truncated"] = True
    return summary


def branch_file_diff(workspace: Path, path: str, revision: str | None = None) -> dict:
    root = _workspace_root(workspace)
    head = _head(root)
    if revision is not None and (not isinstance(revision, str) or not _REVISION_TOKEN.fullmatch(revision)):
        raise BranchChangeError("分支版本无效，请刷新变更列表后重试。", 409)
    path = _validate_path(path)
    selected_base = _base(root)
    if selected_base is None:
        raise BranchChangeError("未找到可比较的本地默认分支。", 404)
    _, base_commit = selected_base
    merge_base = _git(root, "merge-base", base_commit, head)
    if merge_base.returncode:
        raise BranchChangeError("当前分支与默认分支没有共同提交。", 404)
    merge_base_revision = merge_base.stdout.decode("ascii", errors="ignore").strip()
    if not _REVISION.fullmatch(merge_base_revision):
        raise BranchChangeError("无法确定 Git 分支的共同提交。")
    token = _revision_token(merge_base_revision, head)
    if revision is not None and revision != token:
        raise BranchChangeError("Git 分支已更新，请刷新变更列表后重试。", 409)
    if _path_status(root, merge_base_revision, head, path) is None:
        raise BranchChangeError("文件不在当前分支变更中。", 404)

    result = _git(
        root,
        "--literal-pathspecs",
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
        "--no-renames",
        "--full-index",
        "--unified=3",
        merge_base_revision,
        head,
        "--",
        path,
    )
    if result.returncode:
        raise BranchChangeError("无法读取该文件的分支差异。")
    patch_bytes = result.stdout
    detail = {
        "path": path,
        "patch": patch_bytes[:_MAX_PATCH_BYTES].decode("utf-8", errors="replace"),
    }
    if len(patch_bytes) > _MAX_PATCH_BYTES:
        detail["truncated"] = True
    return detail
