import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from io import BytesIO
import os
from pathlib import Path, PurePath
import stat
import unicodedata
from uuid import UUID, uuid4

from PIL import Image, UnidentifiedImageError

from .store import ChatStore, timestamp


__all__ = [
    "AttachmentError",
    "MAX_ATTACHMENTS",
    "MAX_IMAGE_BYTES",
    "attachment_ids_for_job",
    "attachment_path",
    "bind_attachments",
    "delete_pending_attachment",
    "get_attachment",
    "insert_attachment",
    "load_attachment",
    "save_attachment",
    "stage_attachment",
]

MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_IMAGE_PIXELS = 25_000_000
MAX_ATTACHMENTS = 4
ATTACHMENT_DIRECTORY = "chat-attachments"

_MIME_TYPES = {
    "PNG": "image/png",
    "JPEG": "image/jpeg",
    "WEBP": "image/webp",
}
_DIRECTORY_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_DIRECTORY", 0)
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NOFOLLOW", 0)
)
_FILE_FLAGS = (
    os.O_RDONLY
    | getattr(os, "O_CLOEXEC", 0)
    | getattr(os, "O_NOFOLLOW", 0)
)


class AttachmentError(ValueError):
    def __init__(self, message: str, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def public_attachment(row: dict, *, include_job_id: bool = False) -> dict:
    attachment = {
        "id": row["id"],
        "filename": row["filename"],
        "mime_type": row["mime_type"],
        "size": row["size"],
        "width": row["width"],
        "height": row["height"],
        "type": "image",
    }
    if include_job_id:
        attachment["job_id"] = row["job_id"]
    return attachment


@asynccontextmanager
async def stage_attachment(
    database: Path,
    session_id: str,
    *,
    filename: str,
    content: bytes,
) -> AsyncIterator[dict]:
    session_id = _canonical_uuid(session_id, "会话")
    display_name = _safe_filename(filename)
    if not isinstance(content, bytes):
        raise AttachmentError("图片内容无效。", 422)
    if not content:
        raise AttachmentError("图片内容不能为空。", 422)
    if len(content) > MAX_IMAGE_BYTES:
        raise AttachmentError("图片不能超过 5 MiB。", 413)
    attachment_id = str(uuid4())
    write_task = asyncio.create_task(
        asyncio.to_thread(
            _validate_and_write,
            database,
            session_id,
            attachment_id,
            content,
        )
    )
    written = False
    try:
        mime_type, width, height = await asyncio.shield(write_task)
        written = True
        yield {
            "id": attachment_id,
            "session_id": session_id,
            "filename": display_name,
            "mime_type": mime_type,
            "size": len(content),
            "width": width,
            "height": height,
        }
    except BaseException:
        try:
            if not write_task.cancelled():
                await write_task
                written = True
        except Exception:
            pass
        if written or write_task.done():
            try:
                await asyncio.to_thread(
                    _remove_attachment_files,
                    database,
                    session_id,
                    attachment_id,
                )
            except Exception:
                pass
        raise


async def insert_attachment(
    store: ChatStore, attachment: dict, *, job_id: int | None = None, position: int | None = None,
) -> None:
    await store.execute(
        """INSERT INTO chat_attachments
           (id, session_id, filename, mime_type, size, width, height, created_at, job_id, job_position)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            attachment["id"], attachment["session_id"], attachment["filename"], attachment["mime_type"],
            attachment["size"], attachment["width"], attachment["height"], timestamp(), job_id, position,
        ),
    )


async def save_attachment(
    store: ChatStore,
    database: Path,
    session_id: str,
    *,
    filename: str,
    content: bytes,
) -> dict:
    session_id = _canonical_uuid(session_id, "会话")
    if await store.one("SELECT id FROM sessions WHERE id = ?", (session_id,)) is None:
        raise AttachmentError("会话不存在。", 404)
    async with stage_attachment(database, session_id, filename=filename, content=content) as attachment:
        async with store.transaction():
            session = await store.one("SELECT deleted_at FROM sessions WHERE id = ?", (session_id,))
            if session and session["deleted_at"]:
                raise AttachmentError("会话已删除。", 409)
            await insert_attachment(store, attachment)
    return public_attachment(attachment)


async def get_attachment(
    store: ChatStore, session_id: str, attachment_id: str
) -> dict | None:
    row = await store.one(
        """SELECT id, filename, mime_type, size, width, height, job_id
           FROM chat_attachments WHERE id = ? AND session_id = ?""",
        (attachment_id, session_id),
    )
    return public_attachment(row, include_job_id=True) if row is not None else None


def attachment_path(database: Path, session_id: str, attachment_id: str) -> Path:
    session_id = _canonical_uuid(session_id, "会话")
    attachment_id = _canonical_uuid(attachment_id, "附件")
    root = _attachment_root(database)
    root_resolved = _validated_root_path(root, create=False)
    session_folder = root_resolved / session_id
    _validated_session_path(session_folder)
    session_resolved = session_folder.resolve(strict=False)
    if session_resolved.parent != root_resolved:
        raise AttachmentError("附件目录超出了安全范围。", 409)

    target = session_resolved / attachment_id
    _validated_attachment_path(target)
    target_resolved = target.resolve(strict=False)
    if target_resolved.parent != session_resolved:
        raise AttachmentError("附件路径超出了会话目录。", 409)
    return target_resolved


async def load_attachment(
    store: ChatStore,
    database: Path,
    session_id: str,
    attachment_id: str,
) -> tuple[dict, bytes]:
    metadata = await get_attachment(store, session_id, attachment_id)
    if metadata is None:
        raise FileNotFoundError("附件不存在。")
    content = await asyncio.to_thread(
        _read_attachment,
        database,
        session_id,
        attachment_id,
    )
    if len(content) != metadata["size"]:
        raise AttachmentError("附件文件不完整。", 409)
    return metadata, content


async def delete_pending_attachment(
    store: ChatStore,
    database: Path,
    session_id: str,
    attachment_id: str,
) -> None:
    session_id = _canonical_uuid(session_id, "会话")
    attachment_id = _canonical_uuid(attachment_id, "附件")
    async with store.transaction():
        row = await store.one(
            "SELECT job_id FROM chat_attachments WHERE id = ? AND session_id = ?",
            (attachment_id, session_id),
        )
        if row is None:
            return
        if row["job_id"] is not None:
            raise AttachmentError("附件已绑定到消息，不能删除。", 409)
        await store.execute(
            """DELETE FROM chat_attachments
               WHERE id = ? AND session_id = ? AND job_id IS NULL""",
            (attachment_id, session_id),
        )

    await asyncio.to_thread(
        _remove_attachment_files,
        database,
        session_id,
        attachment_id,
    )


async def bind_attachments(
    store: ChatStore,
    session_id: str,
    job_id: int,
    attachment_ids: list[str],
) -> None:
    if len(attachment_ids) != len(set(attachment_ids)):
        raise AttachmentError("同一条消息不能重复使用附件。", 422)
    if len(attachment_ids) > MAX_ATTACHMENTS:
        raise AttachmentError(f"每条消息最多包含 {MAX_ATTACHMENTS} 张图片。", 422)
    if not attachment_ids:
        return

    for attachment_id in attachment_ids:
        _canonical_uuid(attachment_id, "附件")
    job = await store.one("SELECT session_id FROM jobs WHERE id = ?", (job_id,))
    if job is None or job["session_id"] != session_id:
        raise AttachmentError("任务不存在或不属于该会话。", 404)

    placeholders = ", ".join("?" for _ in attachment_ids)
    rows = await store.all(
        f"""SELECT id, session_id, job_id FROM chat_attachments
            WHERE id IN ({placeholders})""",
        tuple(attachment_ids),
    )
    by_id = {row["id"]: row for row in rows}
    for attachment_id in attachment_ids:
        row = by_id.get(attachment_id)
        if row is None or row["session_id"] != session_id:
            raise AttachmentError("附件不存在或不属于该会话。", 404)
        if row["job_id"] is not None:
            raise AttachmentError("附件已绑定到其他消息。", 409)

    for position, attachment_id in enumerate(attachment_ids):
        await store.execute(
            """UPDATE chat_attachments
               SET job_id = ?, job_position = ?
               WHERE id = ? AND session_id = ? AND job_id IS NULL""",
            (job_id, position, attachment_id, session_id),
        )


async def attachment_ids_for_job(store: ChatStore, job_id: int) -> list[str]:
    rows = await store.all(
        """SELECT id FROM chat_attachments
           WHERE job_id = ? ORDER BY job_position, id""",
        (job_id,),
    )
    return [row["id"] for row in rows]


def _canonical_uuid(value: str, label: str) -> str:
    try:
        identifier = UUID(str(value))
    except (AttributeError, TypeError, ValueError) as error:
        raise AttachmentError(f"{label}标识无效。", 400) from error
    canonical = str(identifier)
    if canonical != value:
        raise AttachmentError(f"{label}标识无效。", 400)
    return canonical


def _safe_filename(filename: str) -> str:
    if not isinstance(filename, str):
        raise AttachmentError("文件名无效。", 422)
    normalized = unicodedata.normalize("NFKC", filename).replace("\\", "/")
    basename = normalized.rsplit("/", 1)[-1]
    cleaned = []
    for character in basename:
        if character in {"\n", "\r", "\t"}:
            cleaned.append(" ")
            continue
        if unicodedata.category(character).startswith("C"):
            continue
        cleaned.append(character)
    display_name = " ".join("".join(cleaned).split()).strip(" .")
    if not display_name:
        return "image"
    if len(display_name) <= 120:
        return display_name
    suffix = PurePath(display_name).suffix[:20]
    stem_length = max(1, 120 - len(suffix))
    return f"{display_name[:stem_length]}{suffix}"


def _attachment_root(database: Path) -> Path:
    try:
        database_directory = Path(database).parent.resolve()
    except OSError as error:
        raise AttachmentError("附件存储目录不可用。", 409) from error
    return database_directory / ATTACHMENT_DIRECTORY


def _validated_root_path(root: Path, *, create: bool) -> Path:
    try:
        mode = root.lstat().st_mode
    except FileNotFoundError:
        if create:
            try:
                root.mkdir(mode=0o700, parents=True)
                mode = root.lstat().st_mode
            except FileExistsError:
                mode = root.lstat().st_mode
            except OSError as error:
                raise AttachmentError("无法创建附件目录。", 409) from error
        else:
            return root.resolve(strict=False)
    except OSError as error:
        raise AttachmentError("附件存储目录不可用。", 409) from error

    if stat.S_ISLNK(mode):
        raise AttachmentError("附件目录不能是指向其他位置的符号链接。", 409)
    if not stat.S_ISDIR(mode):
        raise AttachmentError("附件存储位置不是目录。", 409)
    resolved = root.resolve()
    if not resolved.is_dir():
        raise AttachmentError("附件存储目录不可用。", 409)
    return resolved


def _validated_session_path(path: Path) -> None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return
    except OSError as error:
        raise AttachmentError("附件会话目录不可用。", 409) from error
    if stat.S_ISLNK(mode):
        raise AttachmentError("附件会话目录不能是指向其他位置的符号链接。", 409)
    if not stat.S_ISDIR(mode):
        raise AttachmentError("附件会话路径不是目录。", 409)


def _validated_attachment_path(path: Path) -> None:
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return
    except OSError as error:
        raise AttachmentError("附件路径不可用。", 409) from error
    if stat.S_ISLNK(mode):
        raise AttachmentError("附件文件不能是指向其他位置的符号链接。", 409)
    if not stat.S_ISREG(mode):
        raise AttachmentError("附件路径不是普通文件。", 409)


def _open_directory(path: Path, *, create: bool) -> int:
    try:
        return os.open(path, _DIRECTORY_FLAGS)
    except FileNotFoundError:
        if not create:
            raise
    except OSError as error:
        raise AttachmentError("附件目录不可用。", 409) from error

    root = _validated_root_path(path, create=True)
    try:
        return os.open(root, _DIRECTORY_FLAGS)
    except OSError as error:
        raise AttachmentError("附件目录不可用。", 409) from error


def _open_session(database: Path, session_id: str, *, create: bool) -> tuple[int, int]:
    root = _attachment_root(database)
    root_fd = _open_directory(root, create=create)
    try:
        try:
            session_fd = os.open(session_id, _DIRECTORY_FLAGS, dir_fd=root_fd)
        except FileNotFoundError:
            if not create:
                raise
            try:
                os.mkdir(session_id, mode=0o700, dir_fd=root_fd)
            except FileExistsError:
                pass
            except OSError as error:
                raise AttachmentError("无法创建附件会话目录。", 409) from error
            session_fd = os.open(session_id, _DIRECTORY_FLAGS, dir_fd=root_fd)
    except OSError as error:
        os.close(root_fd)
        if isinstance(error, FileNotFoundError):
            raise
        raise AttachmentError("附件会话目录不可用。", 409) from error
    return root_fd, session_fd


def _validate_and_write(
    database: Path,
    session_id: str,
    attachment_id: str,
    content: bytes,
) -> tuple[str, int, int]:
    mime_type, width, height = _inspect_image(content)
    _write_atomic(database, session_id, attachment_id, content)
    return mime_type, width, height


def _inspect_image(content: bytes) -> tuple[str, int, int]:
    try:
        with Image.open(BytesIO(content)) as image:
            format_name = image.format
            if format_name not in _MIME_TYPES:
                raise AttachmentError("只支持 PNG、JPEG 和 WebP 图片。", 415)
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > MAX_IMAGE_PIXELS:
                raise AttachmentError("图片尺寸超过安全限制。", 413)
            image.verify()

        with Image.open(BytesIO(content)) as verified:
            if verified.format != format_name or verified.size != (width, height):
                raise AttachmentError("图片格式不一致。", 422)
            verified.load()
    except AttachmentError:
        raise
    except UnidentifiedImageError as error:
        if _has_supported_image_signature(content):
            raise AttachmentError("图片文件损坏或不完整。", 422) from error
        raise AttachmentError("只支持 PNG、JPEG 和 WebP 图片。", 415) from error
    except Image.DecompressionBombError as error:
        raise AttachmentError("图片尺寸超过安全限制。", 413) from error
    except (OSError, SyntaxError, ValueError) as error:
        raise AttachmentError("图片文件损坏或不完整。", 422) from error
    return _MIME_TYPES[format_name], width, height


def _has_supported_image_signature(content: bytes) -> bool:
    return (
        content.startswith(b"\x89PNG\r\n\x1a\n")
        or content.startswith(b"\xff\xd8\xff")
        or (len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP")
    )


def _write_atomic(
    database: Path,
    session_id: str,
    attachment_id: str,
    content: bytes,
) -> None:
    root_fd, session_fd = _open_session(database, session_id, create=True)
    temporary_name = f".{attachment_id}.{uuid4().hex}.tmp"
    file_fd = -1
    try:
        file_fd = os.open(
            temporary_name,
            os.O_WRONLY
            | os.O_CREAT
            | os.O_EXCL
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NOFOLLOW", 0),
            0o600,
            dir_fd=session_fd,
        )
        remaining = memoryview(content)
        while remaining:
            written = os.write(file_fd, remaining)
            if written <= 0:
                raise OSError("incomplete attachment write")
            remaining = remaining[written:]
        os.fsync(file_fd)
        os.close(file_fd)
        file_fd = -1
        try:
            os.link(
                temporary_name,
                attachment_id,
                src_dir_fd=session_fd,
                dst_dir_fd=session_fd,
                follow_symlinks=False,
            )
        except FileExistsError as error:
            raise AttachmentError("附件标识冲突。", 409) from error
        os.fsync(session_fd)
    except AttachmentError:
        raise
    except OSError as error:
        raise AttachmentError("无法保存附件文件。", 500) from error
    finally:
        if file_fd >= 0:
            os.close(file_fd)
        try:
            os.unlink(temporary_name, dir_fd=session_fd)
        except FileNotFoundError:
            pass
        os.close(session_fd)
        os.close(root_fd)


def _remove_attachment_files(
    database: Path,
    session_id: str,
    attachment_id: str,
) -> None:
    try:
        root_fd, session_fd = _open_session(database, session_id, create=False)
    except FileNotFoundError:
        return
    try:
        try:
            os.unlink(attachment_id, dir_fd=session_fd)
        except FileNotFoundError:
            pass
        except OSError as error:
            raise AttachmentError("无法清理附件文件。", 500) from error
    finally:
        os.close(session_fd)
        try:
            os.rmdir(session_id, dir_fd=root_fd)
        except OSError:
            pass
        os.close(root_fd)


def _read_attachment(
    database: Path,
    session_id: str,
    attachment_id: str,
) -> bytes:
    session_id = _canonical_uuid(session_id, "会话")
    attachment_id = _canonical_uuid(attachment_id, "附件")
    try:
        root_fd, session_fd = _open_session(database, session_id, create=False)
    except FileNotFoundError as error:
        raise FileNotFoundError("附件文件不存在。") from error
    file_fd = -1
    try:
        try:
            file_fd = os.open(attachment_id, _FILE_FLAGS, dir_fd=session_fd)
        except FileNotFoundError as error:
            raise FileNotFoundError("附件文件不存在。") from error
        except OSError as error:
            raise AttachmentError("附件文件路径不安全。", 409) from error
        file_stat = os.fstat(file_fd)
        if not stat.S_ISREG(file_stat.st_mode):
            raise AttachmentError("附件路径不是普通文件。", 409)
        with os.fdopen(file_fd, "rb", closefd=False) as file:
            content = file.read(MAX_IMAGE_BYTES + 1)
        if len(content) > MAX_IMAGE_BYTES:
            raise AttachmentError("附件文件超过大小限制。", 409)
        return content
    finally:
        if file_fd >= 0:
            os.close(file_fd)
        os.close(session_fd)
        os.close(root_fd)
