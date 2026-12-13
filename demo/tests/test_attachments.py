from asyncio import CancelledError, create_task, run, to_thread, wait_for
from contextlib import asynccontextmanager
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from threading import Event
from time import sleep
from uuid import UUID, uuid4

import aiosqlite
from PIL import Image
import pytest

from nexora_demo import attachments as attachments_module
from nexora_demo.attachments import (
    MAX_ATTACHMENTS,
    MAX_IMAGE_BYTES,
    AttachmentError,
    attachment_ids_for_job,
    attachment_path,
    bind_attachments,
    delete_pending_attachment,
    get_attachment,
    load_attachment,
    save_attachment,
)
from nexora_demo.store import ChatStore


@asynccontextmanager
async def open_store(database: Path):
    async with aiosqlite.connect(database, isolation_level=None) as connection:
        connection.row_factory = aiosqlite.Row
        store = ChatStore(connection)
        await store.setup()
        yield store


def run_scenario(tmp_path, scenario):
    async def execute():
        async with open_store(tmp_path / "nexora.sqlite3") as store:
            await scenario(store)

    run(execute())


def encoded_image(format_name: str, size=(3, 2), mode="RGB") -> bytes:
    output = BytesIO()
    color = 0 if mode == "1" else (20, 40, 60)
    Image.new(mode, size, color).save(output, format=format_name)
    return output.getvalue()


def public_keys():
    return {"id", "filename", "mime_type", "size", "width", "height", "type"}


async def save_png(store, database, session_id, filename="sample.png", size=(3, 2)) -> dict:
    return await save_attachment(
        store,
        database,
        session_id,
        filename=filename,
        content=encoded_image("PNG", size),
    )


def test_save_attachment_verifies_content_and_uses_server_owned_path(tmp_path):
    database = tmp_path / "nexora.sqlite3"
    content = encoded_image("PNG", size=(7, 5))

    async def scenario(store):
        session = await store.create_session("nexora", "architect")
        saved = await save_attachment(
            store,
            database,
            session["id"],
            filename="../\x00\r\nphoto.webp",
            content=content,
        )

        assert set(saved) == public_keys()
        assert str(UUID(saved["id"])) == saved["id"]
        assert saved["filename"] == "photo.webp"
        assert saved["mime_type"] == "image/png"
        assert saved["size"] == len(content)
        assert (saved["width"], saved["height"]) == (7, 5)
        assert saved["type"] == "image"

        path = attachment_path(database, session["id"], saved["id"])
        assert path == database.parent / "chat-attachments" / session["id"] / saved["id"]
        assert path.read_bytes() == content
        assert saved["id"] not in saved["filename"]

        stored = await get_attachment(store, session["id"], saved["id"])
        assert stored == {**saved, "job_id": None}
        metadata, loaded = await load_attachment(
            store, database, session["id"], saved["id"]
        )
        assert metadata == stored
        assert loaded == content

        columns = {
            row["name"]
            for row in await store.all("PRAGMA table_info(chat_attachments)")
        }
        assert "content" not in columns
        assert "path" not in columns
        assert "bytes" not in json.dumps({"attachment": saved})

    run_scenario(tmp_path, scenario)


@pytest.mark.parametrize(
    ("format_name", "mime_type"),
    [
        ("PNG", "image/png"),
        ("JPEG", "image/jpeg"),
        ("WEBP", "image/webp"),
    ],
)
def test_save_attachment_uses_detected_mime_instead_of_filename(tmp_path, format_name, mime_type):
    database = tmp_path / "nexora.sqlite3"
    content = encoded_image(format_name, size=(5, 4))

    async def scenario(store):
        session = await store.create_session("nexora", "architect")
        saved = await save_attachment(
            store,
            database,
            session["id"],
            filename="declared-as-tiff.bin",
            content=content,
        )
        assert saved["mime_type"] == mime_type
        assert (saved["width"], saved["height"]) == (5, 4)

    run_scenario(tmp_path, scenario)


def test_save_attachment_rejects_invalid_types_and_damaged_images(tmp_path):
    database = tmp_path / "nexora.sqlite3"
    valid = encoded_image("PNG", size=(8, 8))

    async def scenario(store):
        session = await store.create_session("nexora", "architect")
        for filename, content, status_code in (
            ("plain.txt", b"definitely not an image", 415),
            ("damaged.png", valid[: len(valid) // 2], 422),
        ):
            with pytest.raises(AttachmentError) as rejected:
                await save_attachment(
                    store,
                    database,
                    session["id"],
                    filename=filename,
                    content=content,
                )
            assert rejected.value.status_code == status_code
        assert await store.one("SELECT id FROM chat_attachments") is None
        assert not any((database.parent / "chat-attachments").rglob("*"))

    run_scenario(tmp_path, scenario)


def test_save_attachment_enforces_byte_and_pixel_limits_before_persistence(tmp_path):
    database = tmp_path / "nexora.sqlite3"
    oversized_pixels = encoded_image("PNG", size=(6000, 5000), mode="1")

    async def scenario(store):
        session = await store.create_session("nexora", "architect")
        for content, status_code in (
            (b"x" * (MAX_IMAGE_BYTES + 1), 413),
            (oversized_pixels, 413),
        ):
            with pytest.raises(AttachmentError) as rejected:
                await save_attachment(
                    store,
                    database,
                    session["id"],
                    filename="too-large.png",
                    content=content,
                )
            assert rejected.value.status_code == status_code
        assert await store.one("SELECT id FROM chat_attachments") is None
        assert not any((database.parent / "chat-attachments").rglob("*"))

    run_scenario(tmp_path, scenario)


def test_save_attachment_removes_the_file_when_metadata_insert_fails(
    tmp_path, monkeypatch
):
    database = tmp_path / "nexora.sqlite3"

    async def scenario(store):
        session = await store.create_session("nexora", "architect")
        original_execute = store.execute

        async def fail_metadata_insert(statement, values=()):
            if statement.lstrip().startswith("INSERT INTO chat_attachments"):
                raise sqlite3.OperationalError("test insert failure")
            return await original_execute(statement, values)

        monkeypatch.setattr(store, "execute", fail_metadata_insert)
        with pytest.raises(sqlite3.OperationalError):
            await save_png(store, database, session["id"])

        session_folder = database.parent / "chat-attachments" / session["id"]
        assert not session_folder.exists() or not any(session_folder.iterdir())

    run_scenario(tmp_path, scenario)


def test_save_attachment_inserts_metadata_under_the_store_lock(tmp_path, monkeypatch):
    database = tmp_path / "nexora.sqlite3"

    async def scenario(store):
        session = await store.create_session("nexora", "architect")
        original_execute = store.execute
        insert_was_locked = False

        async def inspect_metadata_insert(statement, values=()):
            nonlocal insert_was_locked
            if statement.lstrip().startswith("INSERT INTO chat_attachments"):
                insert_was_locked = store.lock.locked()
            return await original_execute(statement, values)

        monkeypatch.setattr(store, "execute", inspect_metadata_insert)
        await save_png(store, database, session["id"])
        assert insert_was_locked

    run_scenario(tmp_path, scenario)


def test_cancelled_upload_waits_for_validation_then_cleans_up_file(
    tmp_path, monkeypatch
):
    database = tmp_path / "nexora.sqlite3"

    async def scenario(store):
        session = await store.create_session("nexora", "architect")
        validation_started = Event()
        original_validate_and_write = attachments_module._validate_and_write

        def slow_validate_and_write(*args):
            validation_started.set()
            sleep(0.1)
            return original_validate_and_write(*args)

        monkeypatch.setattr(
            attachments_module,
            "_validate_and_write",
            slow_validate_and_write,
        )
        upload = create_task(
            save_png(store, database, session["id"], filename="cancelled.png")
        )
        assert await wait_for(to_thread(validation_started.wait, 1), 1)
        upload.cancel()
        with pytest.raises(CancelledError):
            await upload

        assert await store.one("SELECT id FROM chat_attachments") is None
        session_folder = database.parent / "chat-attachments" / session["id"]
        assert not session_folder.exists() or not any(session_folder.iterdir())

    run_scenario(tmp_path, scenario)


def test_bind_attachments_retains_order_and_rejects_duplicates_scope_and_rebinding(
    tmp_path,
):
    database = tmp_path / "nexora.sqlite3"

    async def scenario(store):
        first = await store.create_session("nexora", "architect")
        second = await store.create_session("nexora", "reviewer")
        attachments = [
            await save_png(store, database, first["id"], filename=f"{index}.png")
            for index in range(4)
        ]
        ids = [item["id"] for item in attachments]
        selected = [ids[2], ids[0], ids[3]]

        first_job = await store.enqueue(first["id"], "with images")
        async with store.transaction():
            await bind_attachments(store, first["id"], first_job, selected)
        assert await attachment_ids_for_job(store, first_job) == selected
        assert (await get_attachment(store, first["id"], selected[0]))["job_id"] == first_job

        second_job = await store.enqueue(first["id"], "other job")
        with pytest.raises(AttachmentError) as rebound:
            async with store.transaction():
                await bind_attachments(store, first["id"], second_job, selected[:1])
        assert rebound.value.status_code == 409
        assert await attachment_ids_for_job(store, second_job) == []

        other_job = await store.enqueue(second["id"], "wrong session")
        with pytest.raises(AttachmentError) as wrong_scope:
            async with store.transaction():
                await bind_attachments(store, second["id"], other_job, ids[:1])
        assert wrong_scope.value.status_code == 404

        duplicate_job = await store.enqueue(first["id"], "duplicate")
        with pytest.raises(AttachmentError) as duplicate:
            async with store.transaction():
                await bind_attachments(
                    store, first["id"], duplicate_job, [ids[0], ids[0]]
                )
        assert duplicate.value.status_code == 422

    run_scenario(tmp_path, scenario)


def test_bind_attachments_enforces_the_four_image_limit(tmp_path):
    database = tmp_path / "nexora.sqlite3"

    async def scenario(store):
        session = await store.create_session("nexora", "architect")
        attachments = [
            await save_png(store, database, session["id"], filename=f"{index}.png")
            for index in range(MAX_ATTACHMENTS + 1)
        ]
        job_id = await store.enqueue(session["id"], "too many images")
        with pytest.raises(AttachmentError) as rejected:
            async with store.transaction():
                await bind_attachments(
                    store,
                    session["id"],
                    job_id,
                    [item["id"] for item in attachments],
                )
        assert rejected.value.status_code == 422
        assert await attachment_ids_for_job(store, job_id) == []
        stored = [
            await get_attachment(store, session["id"], item["id"])
            for item in attachments
        ]
        assert all(item["job_id"] is None for item in stored)

    run_scenario(tmp_path, scenario)


def test_pending_attachment_deletion_is_scoped_and_refuses_bound_files(tmp_path):
    database = tmp_path / "nexora.sqlite3"

    async def scenario(store):
        owner = await store.create_session("nexora", "architect")
        other = await store.create_session("nexora", "reviewer")
        pending = await save_png(store, database, owner["id"])
        bound = await save_png(store, database, owner["id"], filename="bound.png")
        job_id = await store.enqueue(owner["id"], "bound image")
        async with store.transaction():
            await bind_attachments(store, owner["id"], job_id, [bound["id"]])

        await delete_pending_attachment(
            store, database, other["id"], pending["id"]
        )
        assert await get_attachment(store, owner["id"], pending["id"]) is not None

        with pytest.raises(AttachmentError) as rejected:
            await delete_pending_attachment(
                store, database, owner["id"], bound["id"]
            )
        assert rejected.value.status_code == 409
        assert attachment_path(database, owner["id"], bound["id"]).is_file()

        await delete_pending_attachment(
            store, database, owner["id"], pending["id"]
        )
        assert await get_attachment(store, owner["id"], pending["id"]) is None
        assert not attachment_path(database, owner["id"], pending["id"]).exists()
        await delete_pending_attachment(
            store, database, owner["id"], pending["id"]
        )

    run_scenario(tmp_path, scenario)


def test_attachment_paths_and_reads_reject_symlink_escapes(tmp_path):
    database = tmp_path / "nexora.sqlite3"
    outside = tmp_path / "outside"
    outside.mkdir()

    async def scenario(store):
        session = await store.create_session("nexora", "architect")
        root = database.parent / "chat-attachments"
        root.symlink_to(outside, target_is_directory=True)
        with pytest.raises(AttachmentError) as rejected:
            attachment_path(database, session["id"], str(uuid4()))
        assert rejected.value.status_code == 409
        with pytest.raises(AttachmentError):
            await save_png(store, database, session["id"])
        assert not any(outside.iterdir())

    run_scenario(tmp_path, scenario)
    (tmp_path / "chat-attachments").unlink()

    second_database = tmp_path / "second.sqlite3"

    async def linked_file_scenario(store):
        session = await store.create_session("nexora", "architect")
        saved = await save_png(store, second_database, session["id"])
        path = attachment_path(second_database, session["id"], saved["id"])
        secret = tmp_path / "secret.png"
        secret.write_bytes(b"outside")
        path.unlink()
        path.symlink_to(secret)
        with pytest.raises(AttachmentError) as rejected:
            await load_attachment(store, second_database, session["id"], saved["id"])
        assert rejected.value.status_code == 409

    async def execute_second():
        async with open_store(second_database) as store:
            await linked_file_scenario(store)

    run(execute_second())


def test_attachment_path_rejects_consumer_supplied_path_components(tmp_path):
    database = tmp_path / "nexora.sqlite3"

    async def scenario(store):
        session = await store.create_session("nexora", "architect")
        saved = await save_png(store, database, session["id"])
        with pytest.raises(AttachmentError) as invalid_attachment:
            attachment_path(database, session["id"], "../../outside.png")
        assert invalid_attachment.value.status_code == 400
        with pytest.raises(AttachmentError) as invalid_session:
            attachment_path(database, "../outside", saved["id"])
        assert invalid_session.value.status_code == 400
        assert not (tmp_path / "outside.png").exists()

    run_scenario(tmp_path, scenario)


def test_messages_include_scoped_attachment_metadata_for_every_visible_job_state(
    tmp_path,
):
    database = tmp_path / "nexora.sqlite3"

    async def scenario(store):
        session = await store.create_session("nexora", "architect")
        other = await store.create_session("nexora", "reviewer")

        completed_attachment = await save_png(
            store, database, session["id"], filename="completed.png"
        )
        completed_job = await store.enqueue(session["id"], "completed prompt")
        async with store.transaction():
            await bind_attachments(
                store, session["id"], completed_job, [completed_attachment["id"]]
            )
        await store.execute(
            "UPDATE jobs SET status = 'running' WHERE id = ?", (completed_job,)
        )
        job = await store.one("SELECT * FROM jobs WHERE id = ?", (completed_job,))
        async with store.transaction():
            await store.save_turn(job, "completed reply", "checkpoint", None)
            await store.execute(
                "UPDATE jobs SET status = 'completed' WHERE id = ?", (completed_job,)
            )

        queued_attachment = await save_png(
            store, database, session["id"], filename="queued.png"
        )
        queued_job = await store.enqueue(session["id"], "queued prompt")
        async with store.transaction():
            await bind_attachments(
                store, session["id"], queued_job, [queued_attachment["id"]]
            )

        failed_attachment = await save_png(
            store, database, session["id"], filename="failed.png"
        )
        failed_job = await store.enqueue(
            session["id"], "failed prompt", report_failure=True
        )
        async with store.transaction():
            await bind_attachments(
                store, session["id"], failed_job, [failed_attachment["id"]]
            )
            await store.execute(
                "UPDATE jobs SET status = 'failed', error = 'test' WHERE id = ?",
                (failed_job,),
            )

        other_attachment = await save_png(
            store, database, other["id"], filename="other.png"
        )
        other_job = await store.enqueue(other["id"], "other prompt")
        async with store.transaction():
            await bind_attachments(
                store, other["id"], other_job, [other_attachment["id"]]
            )

        messages = await store.messages(session["id"])
        user_messages = {
            message["content"]: message
            for message in messages
            if message["role"] == "user"
        }
        for prompt, attachment, status in (
            ("completed prompt", completed_attachment, None),
            ("queued prompt", queued_attachment, "queued"),
            ("failed prompt", failed_attachment, "failed"),
        ):
            message = user_messages[prompt]
            assert message["attachments"] == [attachment]
            if status is not None:
                assert message["status"] == status
        assert "other prompt" not in user_messages
        assert all("job_id" not in item for item in user_messages["queued prompt"]["attachments"])

    run_scenario(tmp_path, scenario)


def test_image_only_completed_first_turn_titles_the_session_without_changing_legacy_titles(
    tmp_path,
):
    database = tmp_path / "nexora.sqlite3"

    async def scenario(store):
        image_session = await store.create_session("nexora", "architect")
        attachment = await save_png(store, database, image_session["id"])
        job_id = await store.enqueue(image_session["id"], "")
        async with store.transaction():
            await bind_attachments(store, image_session["id"], job_id, [attachment["id"]])
        assert (await store.get_session(image_session["id"]))["title"] == "新对话"
        await store.execute(
            "UPDATE jobs SET status = 'running' WHERE id = ?", (job_id,)
        )
        job = await store.one("SELECT * FROM jobs WHERE id = ?", (job_id,))
        async with store.transaction():
            await store.save_turn(job, "图片回复", "checkpoint", None)
            await store.execute(
                "UPDATE jobs SET status = 'completed' WHERE id = ?", (job_id,)
            )
        assert (await store.get_session(image_session["id"]))["title"] == "图片对话"

        empty_session = await store.create_session("nexora", "architect")
        empty_job = await store.enqueue(empty_session["id"], "")
        await store.execute(
            "UPDATE jobs SET status = 'running' WHERE id = ?", (empty_job,)
        )
        empty = await store.one("SELECT * FROM jobs WHERE id = ?", (empty_job,))
        async with store.transaction():
            await store.save_turn(empty, "没有图片", "checkpoint", None)
            await store.execute(
                "UPDATE jobs SET status = 'completed' WHERE id = ?", (empty_job,)
            )
        assert (await store.get_session(empty_session["id"]))["title"] == "新对话"

        legacy_session = await store.create_session(
            "nexora", "architect", title="保留旧标题"
        )
        assert (await store.get_session(legacy_session["id"]))["title"] == "保留旧标题"

    run_scenario(tmp_path, scenario)


def test_unavailable_attachment_reads_fail_without_leaking_other_sessions(tmp_path):
    database = tmp_path / "nexora.sqlite3"

    async def scenario(store):
        owner = await store.create_session("nexora", "architect")
        other = await store.create_session("nexora", "reviewer")
        saved = await save_png(store, database, owner["id"])

        assert await get_attachment(store, other["id"], saved["id"]) is None
        with pytest.raises(FileNotFoundError):
            await load_attachment(store, database, other["id"], saved["id"])

        path = attachment_path(database, owner["id"], saved["id"])
        path.unlink()
        with pytest.raises(FileNotFoundError):
            await load_attachment(store, database, owner["id"], saved["id"])

    run_scenario(tmp_path, scenario)
