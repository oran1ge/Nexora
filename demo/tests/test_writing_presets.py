import asyncio
import json

import aiosqlite

from nexora_demo.catalog import Catalog, normalize_agent, preset
from nexora_demo.plugins import (
    PROJECT_FILE_READ_TOOLS,
    PROJECT_FILE_WRITE_TOOLS,
    PROJECT_READ_TOOLS,
    plugin_detail,
)
from nexora_demo.store import ChatStore
from test_chat import gateway, open_demo, release_stream, send, wait_workspace


ROLE_SKILLS = {
    "story-planner": ("story-planning",),
    "scene-writer": ("scene-writing",),
    "continuity-editor": ("continuity-editing",),
    "literary-editor": ("literary-editing",),
    "character-actor": ("character-rehearsal",),
    "room-organizer": ("room-organization", "room-discussion"),
}
BACKBONE_MEMBERS = ["orchestrator", "architect", "developer", "reviewer"]
LONGFORM_MEMBERS = [
    "story-planner",
    "scene-writer",
    "continuity-editor",
    "literary-editor",
    "room-organizer",
]
CORE_SKILLS = (*{skill for skills in ROLE_SKILLS.values() for skill in skills},)


def test_longform_combination_works_through_normal_project_chat(gateway, tmp_path):
    base_url, _ = gateway
    folder = tmp_path / "book"
    folder.mkdir()
    with open_demo(base_url, tmp_path / "longform-project.sqlite3") as client:
        response = client.post("/api/projects", json={
            "name": "写作项目", "combination_id": "longform", "workspace_path": str(folder),
        })
        assert response.status_code == 201, response.text
        project_id = response.json()["id"]
        project = client.get("/api/workspace", params={"project_id": project_id}).json()
        assert [agent["id"] for agent in project["agents"]] == ["orchestrator", *LONGFORM_MEMBERS]
        coordinator, planner, writer = project["agents"][:3]
        assert "longform-workflow" in coordinator["skill_ids"]
        assert "longform-workflow" in coordinator["system_prompt"]
        assert "read_agent_skill" in coordinator["system_prompt"]
        assert "writing/manuscript.md" not in coordinator["system_prompt"]
        skill = client.get("/api/library/plugins/longform-workflow").json()
        assert "writing/manuscript.md" in skill["content"]
        assert "start_project_room" in coordinator["tool_ids"]
        assert planner["file_write_roots"] == ["writing/plans"]
        assert writer["file_write_roots"] == ["writing/drafts"]
        assert client.get(f"/api/projects/{project_id}/writing").json()["work"] is None

        session = client.post("/api/sessions", json={"agent_id": "orchestrator", "project_id": project_id})
        assert session.status_code == 201, session.text
        reply = send(client, session.json()["id"], "在项目里安排故事策划")
        assert reply.status_code == 200, reply.text
        state = wait_workspace(client, project_id, lambda result: any(
            collaboration["status"] == "completed" for collaboration in result["collaborations"]
        ))
        assert state["handoffs"][0]["target_agent_id"] == "story-planner"
        assert state["handoffs"][0]["status"] == "completed"
        assert (folder / "writing" / "plans" / "outline.md").read_text(encoding="utf-8") == "# 江岸大纲\n\n渡口发生了变化。"
        default = client.get("/api/workspace", params={"project_id": "nexora"}).json()["agents"][0]
        assert "longform-workflow" not in default["skill_ids"]


def test_longform_presets_stay_in_library_until_the_team_is_selected(tmp_path):
    async def scenario():
        database = tmp_path / "writing-presets.sqlite3"
        async with aiosqlite.connect(database, isolation_level=None) as connection:
            connection.row_factory = aiosqlite.Row
            store = ChatStore(connection)
            await store.setup()

            existing_developer = preset(
                "developer",
                "Developer",
                "既有项目角色",
                "保留这个项目里的自定义说明。",
                ["implementation"],
            )
            existing_character_actor = preset(
                "character-actor",
                "Character Actor",
                "用户加入的角色排练",
                "只依据用户提供的人物档案发言。",
                ["character-rehearsal"],
            )
            async with store.transaction():
                await store.execute(
                    "INSERT INTO projects (id, name, created_at) VALUES ('nexora', '既有项目', '2026-01-01')"
                )
                await store.execute(
                    "INSERT INTO library_agents VALUES ('developer', ?)",
                    (json.dumps(existing_developer, ensure_ascii=False),),
                )
                await store.execute(
                    "INSERT INTO library_agents VALUES ('character-actor', ?)",
                    (json.dumps(existing_character_actor, ensure_ascii=False),),
                )
                await store.execute(
                    "INSERT INTO project_agents VALUES ('nexora', 'developer', ?)",
                    (json.dumps(existing_developer, ensure_ascii=False),),
                )
                await store.execute(
                    "INSERT INTO project_agents VALUES ('nexora', 'character-actor', ?)",
                    (json.dumps(existing_character_actor, ensure_ascii=False),),
                )

            catalog = Catalog(store, "test-model")
            await catalog.setup()
            library = await catalog.library()
            agents = {agent["id"]: agent for agent in library["agents"]}

            for role_id, skill_ids in ROLE_SKILLS.items():
                agent = agents[role_id]
                assert tuple(agent["skill_ids"]) == skill_ids
                assert "execute" not in agent["tool_ids"]
                if role_id in {"story-planner", "scene-writer"}:
                    assert set(PROJECT_FILE_WRITE_TOOLS) <= set(agent["tool_ids"])
                    assert agent["file_write_roots"] == [
                        "writing/plans" if role_id == "story-planner" else "writing/drafts"
                    ]
                else:
                    assert set(agent["tool_ids"]).isdisjoint(PROJECT_FILE_WRITE_TOOLS)

            combination = await catalog.combination("longform")
            assert combination["agent_ids"] == LONGFORM_MEMBERS

            for skill_id in CORE_SKILLS:
                detail = plugin_detail(skill_id)
                assert detail is not None
                assert detail["kind"] == "skill"
                assert 20 <= len(detail["content"].splitlines()) <= 35

            project_agents = await catalog.agents("nexora")
            project_agent_ids = [agent["id"] for agent in project_agents]
            assert set(project_agent_ids) == {*BACKBONE_MEMBERS, "character-actor"}
            assert set(project_agent_ids).isdisjoint(LONGFORM_MEMBERS)
            assert (await catalog.template("developer"))["instruction"] == "保留这个项目里的自定义说明。"
            assert next(agent for agent in project_agents if agent["id"] == "developer")["instruction"] == (
                "保留这个项目里的自定义说明。"
            )

            work = await catalog.create_project("长篇作品", combination["agent_ids"])
            work_agent_ids = [agent["id"] for agent in await catalog.agents(work["id"])]
            assert work_agent_ids == ["orchestrator", *LONGFORM_MEMBERS]

            legacy = {
                "id": "story-planner",
                "name": "Story Planner",
                "role": "长篇故事策划",
                "instruction": "保留旧配置中的自定义策划说明。",
                "model": "",
                "reasoning": "default",
                "skill_ids": ["story-planning"],
                "mcp_ids": [],
                "tool_ids": [*PROJECT_READ_TOOLS, *PROJECT_FILE_READ_TOOLS],
            }
            normalized = normalize_agent(legacy)
            assert normalized["instruction"] == legacy["instruction"]
            assert normalized["subagents_enabled"] is True
            assert normalized["tool_ids"] == [*legacy["tool_ids"], "request_project_room"]
            upgraded = normalize_agent({
                **legacy, "instruction": agents["story-planner"]["instruction"],
            })
            assert upgraded["file_write_roots"] == ["writing/plans"]
            assert "write_project_file" in upgraded["tool_ids"]

    asyncio.run(scenario())


def test_default_developer_discovers_shared_markdown_by_path():
    from nexora_demo.catalog import PRESETS_BY_ID
    from nexora_demo.plugins import system_prompt

    for agent in PRESETS_BY_ID.values():
        assert "register_project_document" not in agent["tool_ids"]
    developer = PRESETS_BY_ID["developer"]
    orchestrator = PRESETS_BY_ID["orchestrator"]
    for agent in (developer, orchestrator):
        assert "list_shared_documents" in agent["tool_ids"]
        assert "read_project_file" in agent["tool_ids"]
        prompt = system_prompt(normalize_agent(agent))
        assert "list_shared_documents" in prompt
        assert "list_project_artifacts(documents=true)" not in prompt


def test_shared_markdown_tool_migrates_old_presets_and_respects_explicit_removal():
    legacy = preset(
        "developer",
        "Developer",
        "功能实现",
        "保留这个项目的既有说明。",
        ["implementation"],
    )
    legacy.pop("shared_documents_initialized")
    legacy["tool_ids"] = [
        tool_id for tool_id in legacy["tool_ids"] if tool_id != "list_shared_documents"
    ]

    upgraded = normalize_agent(legacy)
    assert "list_shared_documents" in upgraded["tool_ids"]
    assert upgraded["shared_documents_initialized"] is True

    explicit = {
        **upgraded,
        "tool_ids": [
            tool_id for tool_id in upgraded["tool_ids"] if tool_id != "list_shared_documents"
        ],
    }
    assert "list_shared_documents" not in normalize_agent(explicit)["tool_ids"]
