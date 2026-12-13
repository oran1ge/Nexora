import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import aiosqlite
import pytest

from nexora_demo.collaboration_plan import (
    PlanRejected,
    TodoChange,
    read_plan,
    update_plan,
)
from nexora_demo.store import ChatStore


@asynccontextmanager
async def open_store(database: Path):
    connection = await aiosqlite.connect(database, isolation_level=None)
    connection.row_factory = aiosqlite.Row
    try:
        store = ChatStore(connection)
        await store.setup()
        yield store
    finally:
        await connection.close()


def run(scenario):
    asyncio.run(scenario())


async def orchestrator_session(store: ChatStore):
    return await store.create_session("nexora", "orchestrator")


async def read_locked(store: ChatStore, session_id: str):
    async with store.lock:
        return await read_plan(store, session_id)


def test_missing_plan_and_stable_ids_survive_a_database_reload(tmp_path):
    database = tmp_path / "plans.sqlite3"

    async def scenario():
        async with open_store(database) as store:
            session = await orchestrator_session(store)
            assert await read_locked(store, session["id"]) == {
                "session_id": session["id"],
                "revision": 0,
                "updated_at": None,
                "items": [],
            }
            async with store.transaction():
                created = await update_plan(
                    store,
                    session["id"],
                    0,
                    [
                        TodoChange(title="Inspect storage", status="in_progress"),
                        TodoChange(title="Implement plan writes"),
                    ],
                )

        assert created["revision"] == 1
        first_id = created["items"][0]["id"]
        second_id = created["items"][1]["id"]
        assert first_id != second_id
        assert [item["position"] for item in created["items"]] == [0, 1]

        async with open_store(database) as reloaded:
            stored = await read_locked(reloaded, session["id"])

        assert stored == created
        assert [item["id"] for item in stored["items"]] == [first_id, second_id]

    run(scenario)


def test_partial_updates_reorder_and_cancel_without_replacing_unmentioned_items(tmp_path):
    database = tmp_path / "plans.sqlite3"

    async def scenario():
        async with open_store(database) as store:
            session = await orchestrator_session(store)
            async with store.transaction():
                created = await update_plan(
                    store,
                    session["id"],
                    0,
                    [
                        TodoChange(title="Inspect", status="in_progress"),
                        TodoChange(title="Implement"),
                        TodoChange(title="Verify"),
                    ],
                )
            inspect_id, implement_id, verify_id = [
                item["id"] for item in created["items"]
            ]

            async with store.transaction():
                revised = await update_plan(
                    store,
                    session["id"],
                    1,
                    [
                        TodoChange(id=inspect_id, status="completed"),
                        TodoChange(id=implement_id, title="Implement persistence"),
                    ],
                )
            assert revised["revision"] == 2
            assert revised["items"] == [
                {
                    "id": inspect_id,
                    "title": "Inspect",
                    "status": "completed",
                    "position": 0,
                },
                {
                    "id": implement_id,
                    "title": "Implement persistence",
                    "status": "pending",
                    "position": 1,
                },
                {
                    "id": verify_id,
                    "title": "Verify",
                    "status": "pending",
                    "position": 2,
                },
            ]

            async with store.transaction():
                reordered = await update_plan(
                    store,
                    session["id"],
                    2,
                    [
                        TodoChange(id=verify_id, position=0),
                        TodoChange(id=inspect_id, position=2),
                        TodoChange(id=implement_id, status="cancelled"),
                    ],
                )
            assert reordered["revision"] == 3
            assert [
                (item["id"], item["title"], item["status"], item["position"])
                for item in reordered["items"]
            ] == [
                (verify_id, "Verify", "pending", 0),
                (implement_id, "Implement persistence", "cancelled", 1),
                (inspect_id, "Inspect", "completed", 2),
            ]

    run(scenario)


def test_concurrent_writes_with_the_same_revision_have_one_winner(tmp_path):
    database = tmp_path / "plans.sqlite3"

    async def scenario():
        async with open_store(database) as store:
            session = await orchestrator_session(store)
            async with store.transaction():
                created = await update_plan(
                    store, session["id"], 0, [TodoChange(title="Initial")]
                )
            item_id = created["items"][0]["id"]

            async def contend(title):
                try:
                    async with store.transaction():
                        return await update_plan(
                            store,
                            session["id"],
                            1,
                            [TodoChange(id=item_id, title=title)],
                        )
                except PlanRejected as error:
                    return error

            results = await asyncio.gather(contend("First"), contend("Second"))
            winners = [result for result in results if isinstance(result, dict)]
            rejected = [result for result in results if isinstance(result, PlanRejected)]
            assert len(winners) == len(rejected) == 1
            assert winners[0]["revision"] == 2

            current = await read_locked(store, session["id"])
            assert current == winners[0]
            assert current["items"][0]["title"] in {"First", "Second"}

    run(scenario)


def test_scheduler_plans_are_isolated_and_non_scheduler_writes_are_rejected(tmp_path):
    database = tmp_path / "plans.sqlite3"

    async def scenario():
        async with open_store(database) as store:
            first_session = await orchestrator_session(store)
            second_session = await orchestrator_session(store)
            daily_session = await store.create_session(None, "orchestrator")
            architect_session = await store.create_session("nexora", "architect")

            async with store.transaction():
                first = await update_plan(
                    store, first_session["id"], 0, [TodoChange(title="First plan")]
                )
            async with store.transaction():
                second = await update_plan(
                    store, second_session["id"], 0, [TodoChange(title="Second plan")]
                )

            assert first["session_id"] == first_session["id"]
            assert second["session_id"] == second_session["id"]
            assert [item["title"] for item in first["items"]] == ["First plan"]
            assert [item["title"] for item in second["items"]] == ["Second plan"]

            for session in (daily_session, architect_session):
                async with store.transaction():
                    with pytest.raises(PlanRejected):
                        await update_plan(
                            store,
                            session["id"],
                            0,
                            [TodoChange(title="Rejected plan")],
                        )

    run(scenario)


def test_failed_batches_leave_the_plan_unchanged_without_partial_writes(tmp_path):
    database = tmp_path / "plans.sqlite3"

    async def scenario():
        async with open_store(database) as store:
            owner = await orchestrator_session(store)
            other = await orchestrator_session(store)
            async with store.transaction():
                plan = await update_plan(
                    store, owner["id"], 0, [TodoChange(title="Keep this")]
                )
            owner_item = plan["items"][0]["id"]
            async with store.transaction():
                other_plan = await update_plan(
                    store, other["id"], 0, [TodoChange(title="Other session")]
                )
            foreign_item = other_plan["items"][0]["id"]
            original = plan

            async with store.transaction():
                with pytest.raises(PlanRejected):
                    await update_plan(
                        store,
                        owner["id"],
                        0,
                        [TodoChange(id=owner_item, status="completed")],
                    )
                assert await read_plan(store, owner["id"]) == original

            async with store.transaction():
                with pytest.raises(PlanRejected):
                    await update_plan(
                        store,
                        owner["id"],
                        original["revision"],
                        [
                            TodoChange(id=owner_item, status="completed"),
                            TodoChange(id=foreign_item, status="completed"),
                        ],
                    )
                assert await read_plan(store, owner["id"]) == original

            async with store.transaction():
                with pytest.raises(PlanRejected):
                    await update_plan(
                        store,
                        owner["id"],
                        original["revision"],
                        [
                            TodoChange(id=owner_item, status="completed"),
                            TodoChange(id=owner_item, status="blocked"),
                        ],
                    )
                assert await read_plan(store, owner["id"]) == original

    run(scenario)
