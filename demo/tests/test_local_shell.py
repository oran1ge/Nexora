import asyncio
from pathlib import Path
import shlex
from types import SimpleNamespace
from time import monotonic, sleep

import pytest
from deepagents.backends.protocol import SandboxBackendProtocol
from langchain.tools import ToolRuntime
from langchain_core.messages import ToolMessage
from pydantic import ValidationError

from nexora_demo.local_shell import (
    EXECUTE_TOOL_DESCRIPTION,
    DEFAULT_EXECUTE_TIMEOUT,
    MAX_EXECUTE_TIMEOUT,
    OUTPUT_STREAM_LIMIT,
    BashArguments,
    ProjectBashFilesystemMiddleware,
    ProjectBashBackend,
    ShellRisk,
    _TailBuffer,
    write_project_file,
)


def wait_for_file(path: Path, *, timeout: float = 3) -> None:
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if path.exists():
            return
        sleep(0.01)
    raise AssertionError(f"command did not create {path}")


def test_local_bash_runs_native_commands_in_a_fresh_shell_at_the_project_root(tmp_path):
    root = tmp_path / "workspace"
    shell = ProjectBashBackend(root)
    assert isinstance(shell, SandboxBackendProtocol)
    written = write_project_file(root, "notes/check.txt", "项目内容")
    assert written == "notes/check.txt"
    assert shell.execute("cat notes/check.txt").output == "项目内容"
    assert Path(shell.execute("pwd").output.strip()).resolve() == root.resolve()

    compound = shell.execute(
        "printf 'alpha\\n'\nprintf 'beta\\n'\nexport NEXORA_SHELL_STATE=present\npwd"
    )
    assert compound.exit_code == 0
    assert "alpha\nbeta\n" in compound.output
    assert str(root.resolve()) in compound.output
    assert shell.execute("printf '%s' \"${NEXORA_SHELL_STATE-unset}\"").output == "unset"
    assert shell.execute("python3 -c \"print('allowed')\"").output == "allowed\n"


def test_local_bash_preserves_stdout_stderr_and_nonzero_exit_status(tmp_path):
    shell = ProjectBashBackend(tmp_path / "workspace")
    result = shell.execute("printf 'stdout-value'; printf 'stderr-value' >&2; exit 7")
    assert result.exit_code == 7
    assert "stdout-value" in result.output
    assert "[stderr]\nstderr-value" in result.output
    assert "危险命令已标记" not in result.output


def test_local_bash_rejects_invalid_timeout_with_actionable_limits(tmp_path):
    shell = ProjectBashBackend(tmp_path / "workspace")
    assert DEFAULT_EXECUTE_TIMEOUT == 120
    assert MAX_EXECUTE_TIMEOUT == 600
    with pytest.raises(ValueError, match="command 必须是非空字符串"):
        shell.execute(" \n")
    with pytest.raises(ValueError, match="timeout 必须为正整数"):
        shell.execute("true", timeout=0)
    with pytest.raises(ValueError, match="最大 600 秒"):
        shell.execute("true", timeout=MAX_EXECUTE_TIMEOUT + 1)


def test_local_bash_timeout_kills_the_process_group_and_keeps_partial_output(tmp_path):
    root = tmp_path / "workspace"
    marker = root / "timeout-progress.txt"
    shell = ProjectBashBackend(root)
    script = (
        "import pathlib, time\n"
        "path = pathlib.Path('timeout-progress.txt')\n"
        "for index in range(200):\n"
        "    path.write_text(str(index), encoding='utf-8')\n"
        "    print(index, flush=True)\n"
        "    time.sleep(0.05)\n"
    )
    result = shell.execute(f"python3 -c {shlex.quote(script)}", timeout=1)
    assert result.exit_code == 124
    assert "timed out after 1 seconds" in result.output
    assert "0" in result.output
    wait_for_file(marker)
    first = marker.read_text(encoding="utf-8")
    sleep(0.25)
    assert marker.read_text(encoding="utf-8") == first


@pytest.mark.parametrize("asynchronous", [False, True])
def test_timeout_includes_output_drain_after_the_shell_has_exited(tmp_path, asynchronous):
    shell = ProjectBashBackend(tmp_path / "workspace")
    started = monotonic()
    if asynchronous:
        result = asyncio.run(shell.aexecute("/bin/sleep 2.8 & exit 0", timeout=1))
    else:
        result = shell.execute("/bin/sleep 2.8 & exit 0", timeout=1)
    elapsed = monotonic() - started
    assert result.exit_code == 124
    assert "timed out after 1 seconds" in result.output
    assert elapsed < 2.2


@pytest.mark.parametrize("asynchronous", [False, True])
def test_successful_shell_exit_reaps_live_process_group_members(tmp_path, asynchronous):
    root = tmp_path / "workspace"
    shell = ProjectBashBackend(root)
    command = (
        "(/bin/sleep 0.7 && printf 'late' > late.txt) "
        "</dev/null >/dev/null 2>&1 & exit 0"
    )
    started = monotonic()
    if asynchronous:
        result = asyncio.run(shell.aexecute(command, timeout=2))
    else:
        result = shell.execute(command, timeout=2)
    assert result.exit_code == 0
    assert monotonic() - started < 0.5
    sleep(0.8)
    assert not (root / "late.txt").exists()


def test_bash_start_failure_is_distinct_from_exit_127(tmp_path, monkeypatch):
    shell = ProjectBashBackend(tmp_path / "workspace")
    command_result = shell.execute("printf 'command-failed' >&2; exit 127")
    assert command_result.exit_code == 127
    assert "[stderr]\ncommand-failed" in command_result.output

    async def fail_to_start(self, command):
        raise FileNotFoundError("/private/deployment/bin/bash")

    monkeypatch.setattr(ProjectBashBackend, "_start_async_process", fail_to_start)
    with pytest.raises(NotImplementedError, match="无法启动 Bash") as error:
        shell.execute("true")
    assert "/private/deployment/bin/bash" not in str(error.value)


def test_local_bash_async_cancellation_kills_the_process_group(tmp_path):
    root = tmp_path / "workspace"
    marker = root / "cancel-progress.txt"
    shell = ProjectBashBackend(root)
    script = (
        "import pathlib, time\n"
        "path = pathlib.Path('cancel-progress.txt')\n"
        "for index in range(200):\n"
        "    path.write_text(str(index), encoding='utf-8')\n"
        "    time.sleep(0.05)\n"
    )

    async def cancel_running_command():
        task = asyncio.create_task(shell.aexecute(f"python3 -c {shlex.quote(script)}", timeout=10))
        deadline = monotonic() + 3
        while monotonic() < deadline and not marker.exists():
            await asyncio.sleep(0.01)
        assert marker.exists()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_running_command())
    first = marker.read_text(encoding="utf-8")
    sleep(0.25)
    assert marker.read_text(encoding="utf-8") == first


def test_async_cancellation_kills_descendants_after_the_shell_has_exited(tmp_path):
    root = tmp_path / "workspace"
    marker = root / "background-cancel.txt"
    shell = ProjectBashBackend(root)
    script = (
        "import pathlib, time\n"
        "path = pathlib.Path('background-cancel.txt')\n"
        "for index in range(200):\n"
        "    path.write_text(str(index), encoding='utf-8')\n"
        "    time.sleep(0.05)\n"
    )

    async def cancel_after_shell_exit():
        task = asyncio.create_task(
            shell.aexecute(f"python3 -c {shlex.quote(script)} & exit 0", timeout=10)
        )
        deadline = monotonic() + 3
        while monotonic() < deadline and not marker.exists():
            await asyncio.sleep(0.01)
        assert marker.exists()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_after_shell_exit())
    sleep(0.05)
    first = marker.read_text(encoding="utf-8")
    sleep(0.25)
    assert marker.read_text(encoding="utf-8") == first


def test_async_cancellation_during_spawn_cleans_a_published_process(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    marker = root / "spawn-cancel.txt"
    shell = ProjectBashBackend(root)
    original_start = shell._start_async_process
    script = (
        "import pathlib, time\n"
        "path = pathlib.Path('spawn-cancel.txt')\n"
        "for index in range(200):\n"
        "    path.write_text(str(index), encoding='utf-8')\n"
        "    time.sleep(0.05)\n"
    )

    async def delayed_start(command):
        process = await original_start(command)
        await asyncio.sleep(0.2)
        return process

    monkeypatch.setattr(shell, "_start_async_process", delayed_start)

    async def cancel_during_spawn():
        task = asyncio.create_task(shell.aexecute(f"python3 -c {shlex.quote(script)}", timeout=10))
        deadline = monotonic() + 3
        while monotonic() < deadline and not marker.exists():
            await asyncio.sleep(0.01)
        assert marker.exists()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_during_spawn())
    sleep(0.05)
    first = marker.read_text(encoding="utf-8")
    sleep(0.25)
    assert marker.read_text(encoding="utf-8") == first


def test_local_bash_uses_a_clean_environment_and_skips_bash_env(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    root.mkdir()
    poisoned = tmp_path / "poisoned.sh"
    poisoned.write_text("printf 'poisoned\\n'\n", encoding="utf-8")
    monkeypatch.setenv("NEXORA_API_KEY", "gateway-secret")
    monkeypatch.setenv("OPENAI_API_KEY", "gateway-secret")
    monkeypatch.setenv("BASH_ENV", str(poisoned))
    shell = ProjectBashBackend(root, path="/usr/local/bin:/usr/bin:/bin", locale="C.UTF-8")
    result = shell.execute(
        "printf 'PATH=%s\\n' \"$PATH\"; "
        "printf 'LANG=%s\\n' \"$LANG\"; "
        "printf 'NEXORA=%s\\n' \"${NEXORA_API_KEY-unset}\"; "
        "printf 'OPENAI=%s\\n' \"${OPENAI_API_KEY-unset}\"; "
        "printf 'BASH_ENV=%s\\n' \"${BASH_ENV-unset}\""
    )
    assert result.exit_code == 0
    assert "PATH=/usr/local/bin:/usr/bin:/bin" in result.output
    assert "LANG=C.UTF-8" in result.output
    assert "NEXORA=unset" in result.output
    assert "OPENAI=unset" in result.output
    assert "BASH_ENV=unset" in result.output
    assert "poisoned" not in result.output


def test_local_bash_keeps_only_the_tail_of_each_output_stream(tmp_path):
    shell = ProjectBashBackend(tmp_path / "workspace")
    result = shell.execute(
        "python3 -c \"import sys; sys.stdout.write('O' * 100000 + 'OUT-TAIL'); "
        "sys.stderr.write('E' * 100000 + 'ERR-TAIL')\""
    )
    assert result.exit_code == 0
    assert result.truncated
    assert "OUT-TAIL" in result.output
    assert "ERR-TAIL" in result.output
    assert "[stdout truncated" in result.output
    assert "[stderr truncated" in result.output
    assert len(result.output.encode("utf-8")) < OUTPUT_STREAM_LIMIT * 2 + 1_000


def test_tail_buffer_does_not_mark_one_exact_limit_chunk_as_truncated():
    tail = _TailBuffer(OUTPUT_STREAM_LIMIT)
    tail.append(b"x" * OUTPUT_STREAM_LIMIT)
    value, truncated = tail.value()
    assert len(value) == OUTPUT_STREAM_LIMIT
    assert not truncated

    tail.append(b"y")
    value, truncated = tail.value()
    assert len(value) == OUTPUT_STREAM_LIMIT
    assert value.startswith("x")
    assert value.endswith("y")
    assert truncated


def test_project_bash_middleware_exposes_only_strict_execute_schema(tmp_path):
    backend = ProjectBashBackend(tmp_path / "workspace")
    middleware = ProjectBashFilesystemMiddleware(backend)
    assert middleware.name == "FilesystemMiddleware"
    assert [tool.name for tool in middleware.tools] == ["execute"]
    execute_tool = middleware.tools[0]
    assert execute_tool.description == EXECUTE_TOOL_DESCRIPTION
    assert execute_tool.args_schema is BashArguments
    assert execute_tool.args["timeout"]["description"].startswith("可选 timeout")
    assert execute_tool.args["command"]["description"].startswith("在当前项目工作目录")

    for timeout in (True, "1", 1.5):
        with pytest.raises(ValidationError, match="timeout"):
            BashArguments(command="true", timeout=timeout)
    assert BashArguments(command="true", timeout=None).timeout is None
    assert BashArguments(command="true", timeout=0).timeout == 0
    assert BashArguments(command="true", timeout=MAX_EXECUTE_TIMEOUT + 1).timeout == MAX_EXECUTE_TIMEOUT + 1

    for timeout in (True, "1"):
        rejected = asyncio.run(execute_tool.arun(
            {"command": "true", "timeout": timeout},
            tool_call_id=f"invalid-timeout-{timeout}",
        ))
        assert isinstance(rejected, ToolMessage)
        assert rejected.status == "error"
        assert "timeout 必须是以秒为单位的整数" in rejected.content


def test_project_bash_middleware_keeps_dual_stream_tail_markers_inline(tmp_path):
    backend = ProjectBashBackend(tmp_path / "workspace")
    middleware = ProjectBashFilesystemMiddleware(backend)
    execute_tool = middleware.tools[0]
    runtime = ToolRuntime(
        state={},
        context=None,
        config={},
        stream_writer=lambda _event: None,
        tool_call_id="large-output",
        store=None,
        tools=middleware.tools,
    )
    command = (
        "python3 -c \"import sys; "
        "sys.stdout.write('O' * 100000 + 'OUT-TAIL'); "
        "sys.stderr.write('E' * 100000 + 'ERR-TAIL')\""
    )
    message = asyncio.run(execute_tool.coroutine(command=command, timeout=5, runtime=runtime))
    assert isinstance(message, ToolMessage)
    assert message.status == "success"
    assert message.artifact["exit_code"] == 0

    request = SimpleNamespace(
        tool_call={"name": "execute", "args": {"command": command}, "id": "large-output"},
        state={},
    )

    async def return_message(_request):
        return message

    inline = asyncio.run(middleware.awrap_tool_call(request, return_message))
    assert isinstance(inline, ToolMessage)
    assert inline.artifact == message.artifact
    assert "[stdout truncated; kept last 64000 bytes]" in inline.content
    assert "[stderr truncated; kept last 64000 bytes]" in inline.content
    assert "read_file" not in inline.content
    assert len(inline.content) > 128_000


def test_workspace_write_cannot_follow_an_outside_link(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("旧内容", encoding="utf-8")
    (root / "linked.txt").symlink_to(outside)
    try:
        write_project_file(root, "linked.txt", "另一条内容")
    except ShellRisk:
        pass
    else:
        raise AssertionError("outside link was accepted")
    assert outside.read_text(encoding="utf-8") == "旧内容"
