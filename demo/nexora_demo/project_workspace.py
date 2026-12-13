import asyncio
from contextlib import suppress
from pathlib import Path


class FolderSelectionError(ValueError):
    pass


def canonical_folder(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    try:
        path = Path(value).expanduser()
        if not path.is_absolute():
            raise FolderSelectionError("请输入工作文件夹的绝对路径。")
        resolved = path.resolve(strict=True)
        if not resolved.is_dir():
            raise FolderSelectionError("请选择一个文件夹。")
    except (OSError, RuntimeError) as error:
        raise FolderSelectionError("找不到或无法访问这个工作文件夹。") from error
    except ValueError as error:
        if isinstance(error, FolderSelectionError):
            raise
        raise FolderSelectionError("工作文件夹路径无效。") from error
    return str(resolved)


async def pick_project_folder() -> str | None:
    try:
        process = await asyncio.create_subprocess_exec(
            "/usr/bin/osascript",
            "-e", 'try\nreturn POSIX path of (choose folder with prompt "选择 Nexora 项目文件夹")\n'
                  'on error number -128\nreturn ""\nend try',
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError as error:
        raise FolderSelectionError("无法打开文件夹选择器，请直接填写路径。") from error
    try:
        output, _ = await process.communicate()
    except asyncio.CancelledError:
        with suppress(ProcessLookupError):
            process.terminate()
        await process.wait()
        raise
    if process.returncode:
        raise FolderSelectionError("无法打开文件夹选择器，请直接填写路径。")
    try:
        return canonical_folder(output.decode("utf-8").removesuffix("\n"))
    except UnicodeDecodeError as error:
        raise FolderSelectionError("无法读取选中的文件夹路径。") from error
