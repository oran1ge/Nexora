import asyncio
from collections import deque
import concurrent.futures
from hashlib import sha256
import os
from pathlib import Path
import signal
from tempfile import NamedTemporaryFile
import threading
from uuid import uuid4

from deepagents.backends import FilesystemBackend
from deepagents.backends.protocol import ExecuteResponse, SandboxBackendProtocol
from deepagents.middleware.filesystem import FilesystemMiddleware
from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field, StrictInt, ValidationError


RISK_MARKER = "危险命令已标记"
DEFAULT_EXECUTE_TIMEOUT = 120
MAX_EXECUTE_TIMEOUT = 600
OUTPUT_STREAM_LIMIT = 64_000
BASH_RESULT_TOKEN_LIMIT = 33_000
CLEANUP_TIMEOUT_SECONDS = 2.0
DEFAULT_BASH_PATH = os.pathsep.join((
    "/opt/homebrew/bin", "/usr/local/bin", str(Path.home() / ".local/bin"), "/usr/bin", "/bin",
))
DEFAULT_BASH_LOCALE = "C.UTF-8"
EXECUTE_TOOL_DESCRIPTION = (
    "在当前项目工作目录用 `bash -c` 执行一次前台 Bash 命令。每次调用都会启动全新的 shell，"
    "`cd`、`export` 和 shell 变量只在本次调用生效。标准输入已关闭。支持复合命令、多行脚本、"
    "安装、构建和测试。stderr 用 `[stderr]` 标注。stdout 和 stderr 各自保留最后 64000 字节，"
    "超出时会明确标记截断。结果末尾标注退出状态。"
    "timeout 使用秒，缺省 120 秒，调用级最大 600 秒。"
    "超时会触发进程组清理并返回退出码 124。无效 timeout 会返回参数错误。"
)


class BashArguments(BaseModel):
    """Strict model-facing arguments for the project Bash execute tool."""

    command: str = Field(
        description=(
            "在当前项目工作目录中传给 `bash -c` 的原命令。"
            "支持复合命令、多行脚本、安装、构建和测试。"
        ),
    )
    timeout: StrictInt | None = Field(
        default=None,
        description=(
            "可选 timeout，单位为秒。必须是整数。"
            "省略时使用 120 秒，调用级上限为 600 秒。"
            "0 或大于 600 的值会由 Bash 后端返回明确错误。"
        ),
    )


def _format_bash_validation_error(error: ValidationError) -> str:
    fields = sorted({
        str(item["loc"][0])
        for item in error.errors()
        if item.get("loc")
    })
    field_text = "、".join(fields) or "参数"
    return (
        f"Invalid Bash arguments: {field_text} 格式无效。"
        "command 必须是字符串，timeout 必须是以秒为单位的整数或省略。"
    )


class ShellRisk(ValueError):
    pass


def workspace_directory(database: Path, project_id: str) -> Path:
    key = sha256(project_id.encode()).hexdigest()[:24]
    return database.parent.resolve() / "workspaces" / key


def workspace_path(root: Path, value: str) -> Path:
    if not value or value.startswith("~") or "\x00" in value:
        raise ShellRisk("请使用项目工作目录中的路径。")
    target = (root / value).resolve()
    if not target.is_relative_to(root):
        raise ShellRisk("该路径超出了项目工作目录。")
    relative = target.relative_to(root)
    if any(part == ".git" or part == ".env" or part.startswith(".env.") for part in relative.parts):
        raise ShellRisk("该路径属于项目的保留配置。")
    return target


def write_project_file(root: Path, path: str, content: str) -> str:
    encoded = content.encode("utf-8")
    if len(encoded) > 128_000:
        raise ShellRisk("单个文本文件限 128 KB。")
    target = workspace_path(root, path)
    if target == root:
        raise ShellRisk("请指定具体的文件名。")
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=target.parent, prefix=".nexora-", delete=False) as file:
            temporary = Path(file.name)
            file.write(encoded)
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    return target.relative_to(root).as_posix()


class ProjectBashBackend(FilesystemBackend, SandboxBackendProtocol):
    """Run foreground Bash commands with the project filesystem backend."""

    def __init__(
        self,
        root: Path,
        *,
        create_root: bool = True,
        path: str | None = None,
        locale: str | None = None,
    ):
        root = root.resolve(strict=not create_root)
        if create_root:
            root.mkdir(parents=True, exist_ok=True)
        super().__init__(root_dir=root, virtual_mode=True)
        self.root = root
        self._sandbox_id = f"local-bash-{uuid4().hex[:8]}"
        self.environment = self._clean_environment(path=path, locale=locale)

    @property
    def id(self) -> str:
        return self._sandbox_id

    @staticmethod
    def _clean_environment(*, path: str | None, locale: str | None) -> dict[str, str]:
        environment = {
            "PATH": path or DEFAULT_BASH_PATH,
            "LANG": locale or DEFAULT_BASH_LOCALE,
            "LC_ALL": locale or DEFAULT_BASH_LOCALE,
            "NO_COLOR": "1",
            "TERM": "dumb",
            "PAGER": "cat",
            "GIT_PAGER": "cat",
        }
        for key in ("HOME", "USER", "TMPDIR"):
            value = os.environ.get(key)
            if value:
                environment[key] = value
        return environment

    @staticmethod
    def _command_value(command: str) -> str:
        if not isinstance(command, str) or not command.strip():
            raise ValueError("command 必须是非空字符串。")
        return command

    @staticmethod
    def _timeout_value(timeout: int | None) -> int:
        if timeout is None:
            return DEFAULT_EXECUTE_TIMEOUT
        if isinstance(timeout, bool) or not isinstance(timeout, int) or timeout <= 0:
            raise ValueError(
                f"timeout 必须为正整数秒，收到 {timeout!r}；请使用 1 到 {MAX_EXECUTE_TIMEOUT} 的秒数。"
            )
        if timeout > MAX_EXECUTE_TIMEOUT:
            raise ValueError(
                f"timeout 最大 {MAX_EXECUTE_TIMEOUT} 秒，收到 {timeout} 秒；请缩短命令或拆成多次调用。"
            )
        return timeout

    @staticmethod
    def _render_output(
        stdout: str,
        stderr: str,
        *,
        stdout_truncated: bool,
        stderr_truncated: bool,
        timed_out: bool,
        timeout: int,
        terminated: bool = True,
    ) -> str:
        output = stdout
        if stderr:
            if output and not output.endswith("\n"):
                output += "\n"
            output += f"[stderr]\n{stderr}"
        if not output:
            output = "(no output)"

        notices: list[str] = []
        if stdout_truncated:
            notices.append(f"[stdout truncated; kept last {OUTPUT_STREAM_LIMIT} bytes]")
        if stderr_truncated:
            notices.append(f"[stderr truncated; kept last {OUTPUT_STREAM_LIMIT} bytes]")
        if timed_out:
            notices.append(
                f"[timed out after {timeout} seconds; process group termina"
                f"{'ted' if terminated else 'tion could not be confirmed'}. "
                "Increase timeout up to 600 seconds or narrow the command.]"
            )
        if notices:
            if not output.endswith("\n"):
                output += "\n"
            output += "\n".join(notices)
        return output

    @staticmethod
    async def _terminate_async_process(process: asyncio.subprocess.Process) -> bool:
        try:
            if hasattr(os, "killpg"):
                os.killpg(process.pid, signal.SIGKILL)
            else:
                process.kill()
        except ProcessLookupError:
            return True
        except OSError:
            try:
                process.kill()
            except ProcessLookupError:
                return True
            except OSError:
                return False
        return True

    @staticmethod
    def _process_group_has_members(process: asyncio.subprocess.Process) -> bool:
        if not hasattr(os, "killpg"):
            return process.returncode is None
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    async def _cleanup_finished_process_group(self, process: asyncio.subprocess.Process) -> None:
        if not self._process_group_has_members(process):
            return
        await self._terminate_async_process(process)
        for _ in range(5):
            await asyncio.sleep(0.01)
            if not self._process_group_has_members(process):
                return

    @staticmethod
    async def _drain_async_stream(stream: asyncio.StreamReader, tail: "_TailBuffer") -> None:
        while chunk := await stream.read(65_536):
            tail.append(chunk)

    async def _start_async_process(self, command: str) -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            "bash",
            "-c",
            command,
            cwd=self.root,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=self.environment,
            start_new_session=hasattr(os, "killpg"),
        )

    @staticmethod
    async def _settle_cancelled_spawn(
        spawn_task: asyncio.Task[asyncio.subprocess.Process],
    ) -> asyncio.subprocess.Process | None:
        if spawn_task.done():
            try:
                return spawn_task.result()
            except (asyncio.CancelledError, OSError):
                return None
        try:
            return await asyncio.wait_for(
                spawn_task,
                timeout=CLEANUP_TIMEOUT_SECONDS,
            )
        except (TimeoutError, asyncio.CancelledError, OSError):
            spawn_task.cancel()
            await asyncio.gather(spawn_task, return_exceptions=True)
            return None

    async def _cleanup_async_process(
        self,
        process: asyncio.subprocess.Process,
        tasks: list[asyncio.Task],
    ) -> bool:
        terminated = await self._terminate_async_process(process)
        pending = [task for task in tasks if not task.done()]
        if pending:
            _, still_pending = await asyncio.wait(
                pending,
                timeout=CLEANUP_TIMEOUT_SECONDS,
                return_when=asyncio.ALL_COMPLETED,
            )
            if still_pending:
                terminated = False
                for task in still_pending:
                    task.cancel()
                await asyncio.gather(*still_pending, return_exceptions=True)
        return terminated and process.returncode is not None

    async def _execute_async(self, command: str, timeout: int) -> ExecuteResponse:
        loop = asyncio.get_running_loop()
        started = loop.time()
        spawn_task = asyncio.create_task(self._start_async_process(command))
        try:
            process = await asyncio.shield(spawn_task)
        except asyncio.CancelledError:
            process = await self._settle_cancelled_spawn(spawn_task)
            if process is not None:
                stdout_tail = _TailBuffer(OUTPUT_STREAM_LIMIT)
                stderr_tail = _TailBuffer(OUTPUT_STREAM_LIMIT)
                tasks = [
                    asyncio.create_task(process.wait()),
                    asyncio.create_task(self._drain_async_stream(process.stdout, stdout_tail)),
                    asyncio.create_task(self._drain_async_stream(process.stderr, stderr_tail)),
                ]
                await self._cleanup_async_process(process, tasks)
            raise
        except OSError:
            raise NotImplementedError(
                "无法启动 Bash。请确认项目目录可用，且 NEXORA_BASH_PATH 包含可执行的 bash。"
            ) from None

        stdout_tail = _TailBuffer(OUTPUT_STREAM_LIMIT)
        stderr_tail = _TailBuffer(OUTPUT_STREAM_LIMIT)
        process_task = asyncio.create_task(process.wait())
        stdout_task = asyncio.create_task(self._drain_async_stream(process.stdout, stdout_tail))
        stderr_task = asyncio.create_task(self._drain_async_stream(process.stderr, stderr_tail))
        tasks = [process_task, stdout_task, stderr_task]
        remaining = max(0.0, timeout - (loop.time() - started))
        timed_out = False
        terminated = True
        try:
            _, pending = await asyncio.wait(
                tasks,
                timeout=remaining,
                return_when=asyncio.ALL_COMPLETED,
            )
            if pending:
                timed_out = True
                terminated = await self._cleanup_async_process(process, tasks)
            else:
                await self._cleanup_finished_process_group(process)
        except asyncio.CancelledError:
            await self._cleanup_async_process(process, tasks)
            raise

        stdout, stdout_truncated = stdout_tail.value()
        stderr, stderr_truncated = stderr_tail.value()
        return ExecuteResponse(
            output=self._render_output(
                stdout,
                stderr,
                stdout_truncated=stdout_truncated,
                stderr_truncated=stderr_truncated,
                timed_out=timed_out,
                timeout=timeout,
                terminated=terminated,
            ),
            exit_code=124 if timed_out else process.returncode,
            truncated=stdout_truncated or stderr_truncated,
        )

    @staticmethod
    def _run_sync(coroutine):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(coroutine)

        result: concurrent.futures.Future = concurrent.futures.Future()

        def run() -> None:
            try:
                result.set_result(asyncio.run(coroutine))
            except BaseException as error:
                result.set_exception(error)

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        return result.result()

    def execute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        command = self._command_value(command)
        effective_timeout = self._timeout_value(timeout)
        return self._run_sync(self._execute_async(command, effective_timeout))

    async def aexecute(self, command: str, *, timeout: int | None = None) -> ExecuteResponse:
        command = self._command_value(command)
        effective_timeout = self._timeout_value(timeout)
        return await self._execute_async(command, effective_timeout)


class ProjectBashFilesystemMiddleware(FilesystemMiddleware):
    """Replace SDK filesystem defaults for the project Bash backend."""

    @property
    def name(self) -> str:
        return "FilesystemMiddleware"

    def __init__(self, backend: ProjectBashBackend):
        super().__init__(
            backend=backend,
            tools=["read_file", "execute"],
            custom_tool_descriptions={"execute": EXECUTE_TOOL_DESCRIPTION},
            tool_token_limit_before_evict=BASH_RESULT_TOKEN_LIMIT,
        )
        # The SDK constructor requires read_file, but Nexora registers its own file tools.
        self.tools = [tool for tool in self.tools if tool.name == "execute"]

    def _create_execute_tool(self):
        execute_tool = super()._create_execute_tool()
        if not isinstance(execute_tool, StructuredTool):
            raise TypeError("SDK execute tool must be a StructuredTool")
        return execute_tool.model_copy(update={
            "args_schema": BashArguments,
            "handle_validation_error": _format_bash_validation_error,
        })


class _TailBuffer:
    """Retain a bounded byte tail without reading an unbounded stream into memory."""

    def __init__(self, limit: int):
        self.limit = limit
        self.size = 0
        self.chunks: deque[bytes] = deque()
        self.truncated = False

    def append(self, chunk: bytes) -> None:
        if len(chunk) >= self.limit:
            self.truncated = self.truncated or self.size > 0 or len(chunk) > self.limit
            self.chunks.clear()
            self.chunks.append(chunk[-self.limit:])
            self.size = self.limit
            return
        self.chunks.append(chunk)
        self.size += len(chunk)
        while self.size > self.limit:
            self.truncated = True
            excess = self.size - self.limit
            first = self.chunks[0]
            if len(first) <= excess:
                self.chunks.popleft()
                self.size -= len(first)
            else:
                self.chunks[0] = first[excess:]
                self.size -= excess

    def value(self) -> tuple[str, bool]:
        return b"".join(self.chunks).decode("utf-8", errors="replace"), self.truncated
