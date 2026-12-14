from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager, suppress
import fcntl
from itertools import islice
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
from stat import S_ISREG
from typing import Any
from uuid import uuid4

from langchain.tools import ToolRuntime, tool
from langchain_core.tools import ToolException

from .file_changes import FILE_INVOCATION_ID, FileChangeCapture
from .local_shell import ShellRisk, workspace_path
from .shared_documents import is_markdown_file, shared_document_yaml


MAX_PROJECT_FILE_BYTES = 128_000
_MAX_FILE_BYTES = MAX_PROJECT_FILE_BYTES
_MAX_LIST_RESULTS = 100
_MAX_PAGE_CHARS = 20_000
_MAX_SEARCH_RESULTS = 50
_MAX_SCAN_ENTRIES = 1_024
_MAX_SEARCH_FILES = 128
_MAX_SEARCH_DEPTH = 16
_MAX_LINE_CHARS = 320
_TEMP_PREFIX = ".nexora-"
_DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_Roots = tuple[tuple[str, ...], ...] | None


class ProjectFileError(Exception):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def _reserved(name: str) -> bool:
    name = name.casefold()
    return name in {".env", ".git"} or name.startswith((".env.", _TEMP_PREFIX))


def _relative_parts(workspace: Path, value: str, *, directory: bool = False) -> tuple[str, ...]:
    if directory and value == "":
        value = "."
    if len(value) > 4_096 or PureWindowsPath(value).anchor:
        raise ToolException("请使用项目工作目录中的相对路径。")
    parts = Path(value).parts
    if ".." in parts:
        raise ToolException("请使用项目工作目录中的相对路径。")
    if any(_reserved(part) for part in parts):
        raise ToolException("该路径属于项目的保留配置。")
    if not directory and not parts:
        raise ToolException("请指定具体的文件名。")
    try:
        workspace_path(workspace, value)
    except ShellRisk as error:
        raise ToolException(str(error)) from error
    except RuntimeError as error:
        raise ToolException("无法解析该项目路径。") from error
    return parts


def _file_parts(workspace: Path, value: str) -> tuple[str, ...]:
    path = Path(value)
    if path.is_absolute():
        try:
            value = path.relative_to(workspace).as_posix()
        except ValueError as error:
            raise ToolException("该路径超出了项目工作目录。") from error
    return _relative_parts(workspace, value)


def _file_result_path(workspace: Path, requested: str, parts: tuple[str, ...]) -> str:
    return (workspace.joinpath(*parts) if Path(requested).is_absolute() else Path(*parts)).as_posix()


def _compile_roots(values: list[str] | None) -> _Roots:
    if values is None:
        return None
    roots = []
    for value in values:
        if not isinstance(value, str):
            raise ToolException("项目文件目录配置无效。")
        normalized = value.strip()
        posix = PurePosixPath(normalized)
        windows = PureWindowsPath(normalized)
        if (
            not normalized
            or normalized.startswith("~")
            or "\x00" in value
            or "\\" in value
            or posix.is_absolute()
            or windows.anchor
            or ".." in posix.parts
            or ".." in windows.parts
            or any(_reserved(part) for part in posix.parts)
        ):
            raise ToolException("项目文件目录必须是项目内不含保留配置的相对路径。")
        parts = tuple(posix.parts)
        if parts not in roots:
            roots.append(parts)
    return tuple(roots)


def _in_scope(scope: _Roots, parts: tuple[str, ...]) -> bool:
    return scope is None or any(parts[:len(root)] == root for root in scope)


def common_read_roots(scopes: list[list[str] | None]) -> list[str] | None:
    allowed = None
    for values in scopes:
        roots = _compile_roots(values)
        if roots is None:
            continue
        if allowed is None:
            allowed = roots
        else:
            allowed = tuple(dict.fromkeys(
                [root for root in allowed if _in_scope(roots, root)]
                + [root for root in roots if _in_scope(allowed, root)]
            ))
    return None if allowed is None else sorted(PurePosixPath(*root).as_posix() for root in allowed)


def _roots_label(scope: _Roots) -> str:
    if scope is None:
        return "项目全部目录"
    if not scope:
        return "无"
    return "、".join(Path(*root).as_posix() if root else "." for root in scope)


def _scope_hint(scope: _Roots, action: str) -> str:
    if scope is None:
        return f"未限制{action}目录，可访问项目全部目录。请从具体子目录开始。"
    if not scope:
        return f"未授权任何{action}目录。"
    return (
        f"允许{action}目录：{_roots_label(scope)}。"
        f"请从这些子目录开始；项目根目录无{action}权限，直接使用上述子目录。"
    )


def _require_scope(scope: _Roots, parts: tuple[str, ...], action: str) -> None:
    if not _in_scope(scope, parts):
        raise ToolException(f"该路径不在允许的{action}目录中。{_scope_hint(scope, action)}")


@contextmanager
def _tool_errors() -> Iterator[None]:
    try:
        yield
    except ShellRisk as error:
        raise ToolException(str(error)) from error
    except FileNotFoundError as error:
        raise ToolException("该项目路径不存在。") from error
    except NotADirectoryError as error:
        raise ToolException("项目目录无效，路径不能包含符号链接。") from error
    except OSError as error:
        raise ToolException("无法访问或更新该项目文件。") from error


@contextmanager
def _open_directory(
    workspace: Path, parts: tuple[str, ...], *, missing_root_ok: bool = False, create: bool = False,
    create_workspace: bool = True,
) -> Iterator[int | None]:
    # Guard both the workspace's ancestors and the requested directory components.
    anchor, *workspace_parts = workspace.parts
    fd = os.open(anchor, _DIRECTORY_FLAGS)
    try:
        for index, part in enumerate((*workspace_parts, *parts)):
            try:
                child = os.open(part, _DIRECTORY_FLAGS, dir_fd=fd)
            except FileNotFoundError:
                if create and (create_workspace or index >= len(workspace_parts)):
                    with suppress(FileExistsError):
                        os.mkdir(part, dir_fd=fd)
                    child = os.open(part, _DIRECTORY_FLAGS, dir_fd=fd)
                elif missing_root_ok and not parts:
                    yield None
                    return
                else:
                    raise
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


def _regular_file(info: os.stat_result) -> bool:
    return S_ISREG(info.st_mode) and info.st_nlink == 1


def _read_text(directory_fd: int, name: str) -> tuple[str, os.stat_result]:
    if not _regular_file(os.stat(name, dir_fd=directory_fd, follow_symlinks=False)):
        raise ToolException("请指定项目中的普通文件。")
    with os.fdopen(os.open(name, _FILE_FLAGS, dir_fd=directory_fd), "rb") as file:
        info = os.fstat(file.fileno())
        if not _regular_file(info):
            raise ToolException("请指定项目中的普通文件。")
        if info.st_size > _MAX_FILE_BYTES:
            raise ToolException("单个文本文件限 128 KB。")
        data = file.read(_MAX_FILE_BYTES + 1)
    if len(data) > _MAX_FILE_BYTES:
        raise ToolException("单个文本文件限 128 KB。")
    if b"\x00" in data:
        raise ToolException("只支持 UTF-8 文本文件。")
    try:
        return data.decode("utf-8"), info
    except UnicodeDecodeError as error:
        raise ToolException("只支持 UTF-8 文本文件。") from error


def _entry_type(entry: os.DirEntry) -> str | None:
    if _reserved(entry.name):
        return None
    if entry.is_dir(follow_symlinks=False):
        return "directory"
    if entry.is_file(follow_symlinks=False) and _regular_file(entry.stat(follow_symlinks=False)):
        return "file"
    return None


def shared_directory_entries(
    workspace: Path, directory: tuple[str, ...],
) -> Iterator[tuple[str, str, str | None]]:
    with _open_directory(workspace, directory) as fd:
        with os.scandir(fd) as entries:
            ordered = sorted(entries, key=lambda entry: entry.name)
            for entry in ordered:
                try:
                    kind = _entry_type(entry)
                except OSError:
                    continue
                if kind == "directory":
                    yield entry.name, kind, None
                    continue
                if kind != "file" or not is_markdown_file(entry.name):
                    continue
                try:
                    file = os.fdopen(
                        os.open(entry.name, _FILE_FLAGS, dir_fd=fd),
                        "r",
                        encoding="utf-8-sig",
                        newline="",
                    )
                except OSError:
                    continue
                with file:
                    try:
                        info = os.fstat(file.fileno())
                        if not _regular_file(info):
                            continue
                        frontmatter = shared_document_yaml(file)
                    except (OSError, UnicodeError):
                        continue
                yield entry.name, kind, frontmatter


def read_project_markdown(workspace: Path, read_roots: list[str] | None) -> list[dict[str, str]]:
    """Read each live Markdown in the same scope as the project read tool."""
    scope = _compile_roots(read_roots)
    pending: deque[tuple[str, ...]] = deque([()])
    documents = []
    while pending:
        directory = pending.popleft()
        if not _in_scope(scope, directory):
            children = {
                allowed[len(directory)] for allowed in (scope or ())
                if allowed[:len(directory)] == directory and len(allowed) > len(directory)
            }
            pending.extend((*directory, name) for name in sorted(children))
            continue
        try:
            with _open_directory(workspace, directory) as fd, os.scandir(fd) as entries:
                for entry in entries:
                    kind = _entry_type(entry)
                    parts = (*directory, entry.name)
                    if kind == "directory":
                        pending.append(parts)
                    elif kind == "file" and is_markdown_file(entry.name):
                        _require_scope(scope, parts, "读取")
                        content, _ = _read_text(fd, entry.name)
                        documents.append({"path": Path(*parts).as_posix(), "content": content})
        except (FileNotFoundError, NotADirectoryError):
            # An authorized subtree may be absent, or a symlink rejected by the safe opener.
            continue
    return sorted(documents, key=lambda document: document["path"])


def _line_matches(path: str, content: str, query: str) -> Iterator[dict]:
    for number, line in enumerate(content.splitlines(), 1):
        column = line.find(query)
        if column >= 0:
            start = max(0, column - min(80, _MAX_LINE_CHARS - len(query)))
            yield {
                "path": path, "line": number, "column": column + 1,
                "text": line[start:start + _MAX_LINE_CHARS],
            }


def _search(
    workspace: Path, parts: tuple[str, ...], query: str, limit: int, *, missing_root_ok: bool,
) -> tuple[list[dict], int, bool]:
    pending = [(parts, 0)]
    matches = []
    scanned_entries = scanned_files = 0
    truncated = False
    while pending:
        directory, depth = pending.pop()
        try:
            with _open_directory(workspace, directory, missing_root_ok=missing_root_ok) as fd:
                if fd is None:
                    break
                with os.scandir(fd) as entries:
                    for entry in entries:
                        if scanned_entries == _MAX_SCAN_ENTRIES:
                            return matches, scanned_files, True
                        scanned_entries += 1
                        kind = _entry_type(entry)
                        if kind == "directory":
                            if depth == _MAX_SEARCH_DEPTH:
                                truncated = True
                            else:
                                pending.append(((*directory, entry.name), depth + 1))
                        if kind != "file":
                            continue
                        if scanned_files == _MAX_SEARCH_FILES:
                            return matches, scanned_files, True
                        scanned_files += 1
                        try:
                            content, _ = _read_text(fd, entry.name)
                        except (OSError, ToolException):
                            continue
                        path = Path(*directory, entry.name).as_posix()
                        matches.extend(islice(_line_matches(path, content, query), limit + 1 - len(matches)))
                        if len(matches) > limit:
                            return matches[:limit], scanned_files, True
        except OSError:
            if depth == 0:
                raise
    return matches, scanned_files, truncated


def _version(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_nlink, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _file_info(directory_fd: int, name: str) -> os.stat_result | None:
    try:
        return os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _raw_before(directory_fd: int, name: str, info: os.stat_result | None) -> bytes | None:
    if info is None:
        return None
    if not _regular_file(info) or info.st_size > _MAX_FILE_BYTES:
        return b"\x00"
    try:
        with os.fdopen(os.open(name, _FILE_FLAGS, dir_fd=directory_fd), "rb") as file:
            data = file.read(_MAX_FILE_BYTES + 1)
    except OSError:
        return b"\x00"
    return data if len(data) <= _MAX_FILE_BYTES else b"\x00"


def _record_write(runtime: ToolRuntime | None, path: str, before: bytes | None, after: bytes) -> None:
    if runtime is None:
        return
    capture = getattr(runtime.context, "file_changes", None)
    if isinstance(capture, FileChangeCapture):
        capture.record(path, before, after, invocation_id=FILE_INVOCATION_ID.get())


def _capture_for(runtime: ToolRuntime | None) -> FileChangeCapture | None:
    if runtime is None:
        return None
    capture = getattr(runtime.context, "file_changes", None)
    return capture if isinstance(capture, FileChangeCapture) else None


def _replace_file(directory_fd: int, name: str, data: bytes, original: os.stat_result | None) -> None:
    temporary = f"{_TEMP_PREFIX}{uuid4().hex}"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=directory_fd)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(data)
            file.flush()
            if original is not None:
                os.fchmod(file.fileno(), original.st_mode & 0o777)
        current = _file_info(directory_fd, name)
        if (current is None) != (original is None) or (
            current is not None and original is not None and _version(current) != _version(original)
        ):
            raise ToolException("项目文件已更新，请重新读取后再编辑。")
        os.replace(temporary, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory_fd)
        raise


def _page_limit(value: int, maximum: int) -> int:
    if value < 1:
        raise ToolException("limit 必须是正整数。")
    return min(value, maximum)


def _text_bytes(content: str) -> bytes:
    try:
        data = content.encode("utf-8")
    except UnicodeEncodeError as error:
        raise ToolException("只支持 UTF-8 文本文件。") from error
    if len(data) > _MAX_FILE_BYTES:
        raise ToolException("单个文本文件限 128 KB。")
    if b"\x00" in data:
        raise ToolException("只支持 UTF-8 文本文件。")
    return data


def _public_workspace(workspace: Path) -> Path:
    workspace = Path(os.path.abspath(workspace))
    return workspace.parent.resolve() / workspace.name


def is_reserved_project_path(path: str) -> bool:
    return any(_reserved(part) for part in PurePosixPath(path).parts)


def list_project_directory(workspace: Path, directory: str = ".") -> dict:
    """Return immediate project entries without exposing reserved or linked files."""
    root = _public_workspace(workspace)
    try:
        parts = _relative_parts(root, directory, directory=True)
    except ToolException as error:
        raise ProjectFileError(str(error)) from error

    listed = []
    truncated = False
    try:
        with _open_directory(root, parts, missing_root_ok=True) as fd:
            if fd is not None:
                with os.scandir(fd) as entries:
                    for scanned, entry in enumerate(entries, 1):
                        if scanned > _MAX_SCAN_ENTRIES:
                            truncated = True
                            break
                        kind = _entry_type(entry)
                        if kind is None:
                            continue
                        if len(listed) == _MAX_LIST_RESULTS:
                            truncated = True
                            break
                        path = Path(*parts, entry.name).as_posix()
                        listed.append({"path": path, "name": entry.name, "type": kind})
    except FileNotFoundError as error:
        raise ProjectFileError("该项目目录不存在。", 404) from error
    except NotADirectoryError as error:
        raise ProjectFileError("该项目路径不是目录。") from error
    except OSError as error:
        raise ProjectFileError("无法访问该项目目录。") from error

    listed.sort(key=lambda item: item["name"])
    return {
        "directory": Path(*parts).as_posix(),
        "entries": listed,
        "truncated": truncated,
    }


def read_project_file_bytes(workspace: Path, path: str) -> tuple[bytes, bool]:
    """Read a bounded regular project file without following links."""
    root = _public_workspace(workspace)
    try:
        parts = _file_parts(root, path)
    except ToolException as error:
        raise ProjectFileError(str(error)) from error
    try:
        with _open_directory(root, parts[:-1]) as fd:
            name = parts[-1]
            if not _regular_file(os.stat(name, dir_fd=fd, follow_symlinks=False)):
                raise ProjectFileError("请指定项目中的普通文件。")
            with os.fdopen(os.open(name, _FILE_FLAGS, dir_fd=fd), "rb") as file:
                info = os.fstat(file.fileno())
                if not _regular_file(info):
                    raise ProjectFileError("请指定项目中的普通文件。")
                data = file.read(_MAX_FILE_BYTES + 1)
    except FileNotFoundError as error:
        raise ProjectFileError("该项目文件不存在。", 404) from error
    except NotADirectoryError as error:
        raise ProjectFileError("该项目路径无效，路径不能包含符号链接。") from error
    except PermissionError as error:
        raise ProjectFileError("没有权限读取该项目文件。") from error
    except OSError as error:
        raise ProjectFileError("无法访问该项目文件。") from error
    truncated = len(data) > _MAX_FILE_BYTES or info.st_size > _MAX_FILE_BYTES
    return data[:_MAX_FILE_BYTES], truncated


def validate_project_file_path(workspace: Path, path: str) -> str:
    """Validate a project-relative path without reading or following its target."""
    root = _public_workspace(workspace)
    try:
        parts = _relative_parts(root, path)
    except ToolException as error:
        raise ProjectFileError(str(error)) from error
    return Path(*parts).as_posix()


def absolute_project_file_path(workspace: Path, path: str) -> str:
    """Validate a handoff file reference and keep it absolute."""
    if not Path(path).is_absolute():
        raise ProjectFileError("交接文件必须使用项目内的绝对路径。")
    root = _public_workspace(workspace)
    try:
        return root.joinpath(*_file_parts(root, path)).as_posix()
    except ToolException as error:
        raise ProjectFileError(str(error)) from error


def preview_project_file(workspace: Path, path: str, *, read_roots: list[str] | None = None) -> dict:
    """Return a complete UTF-8 source file within the workspace text cap."""
    if read_roots is not None:
        try:
            _require_scope(_compile_roots(read_roots), _file_parts(_public_workspace(workspace), path), "读取")
        except ToolException as error:
            raise ProjectFileError(str(error), 403) from error
    data, truncated = read_project_file_bytes(workspace, path)
    if truncated:
        raise ProjectFileError("单个文本文件限 128 KB。")
    if b"\x00" in data:
        raise ProjectFileError("只支持 UTF-8 文本文件。")
    try:
        content = data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise ProjectFileError("只支持 UTF-8 文本文件。") from error
    return {"path": Path(path).as_posix(), "content": content}


def build_project_file_tools(
    workspace: Path, *, create_workspace: bool = True,
    read_roots: list[str] | None = None, write_roots: list[str] | None = None,
) -> list:
    """Build opt-in tools restricted to the supplied project workspace."""
    workspace = _public_workspace(workspace)
    read_scope = _compile_roots(read_roots)
    write_scope = _compile_roots(write_roots)
    read_hint = _scope_hint(read_scope, "读取")
    write_hint = _scope_hint(write_scope, "写入")
    shared_read_hint = (
        "未限制读取目录。默认 root='.' 会即时列出项目中的共享文档，也可用 root 缩小范围。"
        if read_scope is None
        else "未授权任何读取目录。"
        if not read_scope
        else (
            f"允许读取目录：{_roots_label(read_scope)}。"
            "默认 root='.' 会列出这些已授权子树下的共享文档，也可直接用其中一个目录作为 root。"
        )
    )

    @tool(parse_docstring=True)
    def list_shared_documents(root: str = ".") -> str:
        """Find live Markdown files with YAML frontmatter beneath a project-relative directory.

        Returns project-relative paths and raw YAML between the delimiters. Use `read_project_file` for
        the current body or `list_project_artifacts(documents=True)` to discover registered versions.

        Args:
            root: Project-relative starting directory. The default `.` scans the authorized subtrees.
        """
        with _tool_errors():
            start = _relative_parts(workspace, root, directory=True)
            pending = deque([start])
            documents = []
            while pending:
                directory = pending.popleft()
                if not _in_scope(read_scope, directory):
                    names = {
                        allowed[len(directory)]
                        for allowed in (read_scope or ())
                        if allowed[:len(directory)] == directory and len(allowed) > len(directory)
                    }
                    if not names:
                        _require_scope(read_scope, directory, "读取")
                    pending.extend((*directory, name) for name in sorted(names))
                    continue
                try:
                    entries = shared_directory_entries(workspace, directory)
                    for name, kind, frontmatter in entries:
                        path = (*directory, name)
                        if kind == "directory":
                            pending.append(path)
                        elif frontmatter is not None:
                            documents.append({"path": Path(*path).as_posix(), "yaml": frontmatter})
                except FileNotFoundError:
                    if directory == start and not start and create_workspace:
                        break
                    if directory == start:
                        raise
                except NotADirectoryError:
                    if directory == start:
                        raise
                except OSError:
                    if directory == start:
                        raise
            return json.dumps({"documents": documents}, ensure_ascii=False)

    @tool(parse_docstring=True)
    def list_project_files(directory: str = ".", limit: int = _MAX_LIST_RESULTS) -> str:
        """List immediate live workspace entries by name and type. Use a narrower directory if `truncated` is true.

        Args:
            directory: Readable project-relative directory. Defaults to `.` (the project root).
            limit: Positive number of entries to return, default and maximum 100.
        """
        with _tool_errors():
            parts = _relative_parts(workspace, directory, directory=True)
            _require_scope(read_scope, parts, "读取")
            limit = _page_limit(limit, _MAX_LIST_RESULTS)
            listed = []
            truncated = False
            with _open_directory(workspace, parts, missing_root_ok=create_workspace) as fd:
                if fd is not None:
                    with os.scandir(fd) as entries:
                        for scanned, entry in enumerate(entries, 1):
                            if scanned > _MAX_SCAN_ENTRIES:
                                truncated = True
                                break
                            kind = _entry_type(entry)
                            if kind is None:
                                continue
                            if len(listed) == limit:
                                truncated = True
                                break
                            listed.append({"name": entry.name, "type": kind})
            listed.sort(key=lambda item: item["name"])
            return json.dumps({
                "directory": Path(*parts).as_posix(), "entries": listed, "truncated": truncated,
            }, ensure_ascii=False)

    @tool(parse_docstring=True)
    def read_project_file(path: str, offset: int = 0, limit: int = 12_000) -> str:
        """Read a page of a live UTF-8 workspace file up to 128,000 bytes. Use `read_project_artifact` for a stored version.

        Args:
            path: Project-relative or in-workspace absolute file path in your read scope.
            offset: Zero-based character offset. Start at 0 or use the returned `next_offset` when it is present.
            limit: Positive number of characters per page, default 12,000 and maximum 20,000.
        """
        with _tool_errors():
            parts = _file_parts(workspace, path)
            _require_scope(read_scope, parts, "读取")
            if offset < 0:
                raise ToolException("offset 必须是非负整数。")
            limit = _page_limit(limit, _MAX_PAGE_CHARS)
            with _open_directory(workspace, parts[:-1]) as fd:
                content, _ = _read_text(fd, parts[-1])
            start = min(offset, len(content))
            end = min(start + limit, len(content))
            return json.dumps({
                "path": _file_result_path(workspace, path, parts), "content": content[start:end], "offset": start,
                "total_characters": len(content), "next_offset": end if end < len(content) else None,
            }, ensure_ascii=False)

    @tool(parse_docstring=True)
    def search_project_files(query: str, directory: str = ".", limit: int = _MAX_SEARCH_RESULTS) -> str:
        """Search live UTF-8 workspace files recursively. Returns matching lines with project-relative paths,
        1-based line and first match column, and excerpts. Narrow the directory if `truncated` is true.

        Args:
            query: Nonempty, literal, case-sensitive single line of up to 320 characters.
            directory: Readable project-relative starting directory. Defaults to `.` (the project root).
            limit: Positive number of matching lines to return, default and maximum 50.
        """
        with _tool_errors():
            if not query or len(query) > _MAX_LINE_CHARS or query.splitlines() != [query] or "\x00" in query:
                raise ToolException("请提供不超过 320 个字符的单行搜索文本。")
            parts = _relative_parts(workspace, directory, directory=True)
            _require_scope(read_scope, parts, "读取")
            limit = _page_limit(limit, _MAX_SEARCH_RESULTS)
            matches, scanned_files, truncated = _search(workspace, parts, query, limit, missing_root_ok=create_workspace)
            return json.dumps({
                "directory": Path(*parts).as_posix(), "matches": matches,
                "scanned_files": scanned_files, "truncated": truncated,
            }, ensure_ascii=False)

    @tool(parse_docstring=True)
    def write_project_file(path: str, content: str, runtime: ToolRuntime[Any] = None) -> str:
        """Write a live project file immediately. Creates missing parent directories and overwrites an existing file
        at the path. Returns the path and byte count. Use `edit_project_file` for a targeted replacement.

        Args:
            path: Project-relative or in-workspace absolute file path in your write scope.
            content: Complete new file contents, up to 128,000 bytes when encoded as UTF-8.
        """
        with _tool_errors():
            parts = _file_parts(workspace, path)
            _require_scope(write_scope, parts, "写入")
            data = _text_bytes(content)
            with _open_directory(workspace, parts[:-1], create=True, create_workspace=create_workspace) as fd:
                fcntl.flock(fd, fcntl.LOCK_EX)
                original = _file_info(fd, parts[-1])
                if original is not None and not _regular_file(original):
                    raise ToolException("请指定项目中的普通文件。")
                capture = _capture_for(runtime)
                before = _raw_before(fd, parts[-1], original) if capture is not None else None
                _replace_file(fd, parts[-1], data, original)
                if capture is not None:
                    capture.record(
                        Path(*parts).as_posix(), before, data,
                        invocation_id=FILE_INVOCATION_ID.get(),
                    )
            return json.dumps({"path": _file_result_path(workspace, path, parts), "bytes": len(data)}, ensure_ascii=False)

    @tool(parse_docstring=True)
    def edit_project_file(path: str, old_text: str, new_text: str, runtime: ToolRuntime[Any] = None) -> str:
        """Apply one exact replacement immediately to a live UTF-8 project file. Returns the path and resulting size
        in bytes. If the match fails, read the current file again and choose a unique excerpt.

        Args:
            path: Project-relative or in-workspace absolute file path in both your read and write scopes.
            old_text: Nonempty literal text copied from the current file, including whitespace. It must occur exactly once.
            new_text: Replacement text. Use an empty string to remove the snippet. The resulting file is capped at 128,000 UTF-8 bytes.
        """
        with _tool_errors():
            parts = _file_parts(workspace, path)
            _require_scope(read_scope, parts, "读取")
            _require_scope(write_scope, parts, "写入")
            if not old_text:
                raise ToolException("请提供非空的预期原文。")
            if len(new_text) > _MAX_FILE_BYTES:
                raise ToolException("单个文本文件限 128 KB。")
            with _open_directory(workspace, parts[:-1]) as fd:
                # Lock the directory since replacing a file changes its inode.
                fcntl.flock(fd, fcntl.LOCK_EX)
                original, info = _read_text(fd, parts[-1])
                start = original.find(old_text)
                if start < 0 or original.find(old_text, start + 1) >= 0:
                    raise ToolException("预期原文必须在当前文件中恰好出现一次，请重新读取后再编辑。")
                updated = original[:start] + new_text + original[start + len(old_text):]
                data = _text_bytes(updated)
                if updated != original:
                    _replace_file(fd, parts[-1], data, info)
                    _record_write(runtime, Path(*parts).as_posix(), original.encode("utf-8"), data)
            return json.dumps({"path": _file_result_path(workspace, path, parts), "bytes": len(data)}, ensure_ascii=False)

    @tool(parse_docstring=True)
    def delete_project_file(path: str, runtime: ToolRuntime[Any] = None) -> str:
        """Delete one regular file from the live project workspace immediately. Returns `deleted=true` on removal
        or `deleted=false` if the file is already absent.

        Args:
            path: Project-relative or in-workspace absolute path to a regular file in your write scope.
        """
        with _tool_errors():
            parts = _file_parts(workspace, path)
            _require_scope(write_scope, parts, "写入")
            name = parts[-1]
            deleted = False
            try:
                with _open_directory(workspace, parts[:-1]) as fd:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                    original = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if not _regular_file(original):
                        raise ToolException("请指定项目中的普通文件。")
                    capture = _capture_for(runtime)
                    before = _raw_before(fd, name, original) if capture is not None else None
                    current = os.stat(name, dir_fd=fd, follow_symlinks=False)
                    if _version(current) != _version(original):
                        raise ToolException("项目文件已更新，请核实后再删除。")
                    os.unlink(name, dir_fd=fd)
                    if capture is not None:
                        capture.record(
                            Path(*parts).as_posix(), before, None,
                            invocation_id=FILE_INVOCATION_ID.get(),
                        )
                    deleted = True
            except FileNotFoundError:
                pass
            return json.dumps({"path": _file_result_path(workspace, path, parts), "deleted": deleted}, ensure_ascii=False)

    tools = [
        list_shared_documents, list_project_files, read_project_file, search_project_files,
        write_project_file, edit_project_file, delete_project_file,
    ]
    for project_tool in tools:
        project_tool.handle_tool_error = True
        project_tool.handle_validation_error = "项目文件工具的参数无效。"
        hints = []
        if project_tool.name == "list_shared_documents":
            hints.append(shared_read_hint)
        elif project_tool.name in {"list_project_files", "read_project_file", "search_project_files"}:
            hints.append(read_hint)
        if project_tool.name in {"write_project_file", "edit_project_file", "delete_project_file"}:
            hints.append(write_hint)
        if project_tool.name == "edit_project_file":
            hints.insert(0, read_hint)
        project_tool.description = f"{project_tool.description}\n\n{' '.join(hints)}"
    return tools
