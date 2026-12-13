import asyncio
import subprocess
from threading import Event
from time import monotonic, sleep

from nexora_demo.runtime import AgentRuntime
from nexora_demo.studio_api import file_materials
from nexora_demo.studio_jobs import StudioJobs
from test_chat import (
    REHEARSAL_CARDS, REHEARSAL_REQUEST, REHEARSAL_SCENE, REHEARSAL_SUMMARY,
    gateway, open_demo, release_stream, send, start_session,
)


def await_state(client, path, matches):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        response = client.get(path)
        assert response.status_code == 200, response.text
        state = response.json()
        if matches(state):
            return state
        sleep(0.02)
    raise AssertionError(state)


def test_waiting_studio_requests_resolve_model_inheritance_at_execution(gateway, tmp_path, monkeypatch):
    gateway_url, calls = gateway
    run = StudioJobs.run
    resume = Event()

    async def hold(self, job):
        assert await asyncio.to_thread(resume.wait, 8)
        await run(self, job)

    monkeypatch.setattr(StudioJobs, "run", hold)
    with open_demo(gateway_url, tmp_path / "studio-model.sqlite3") as client:
        try:
            project = "/api/projects/nexora"
            writing = project + "/writing"
            assert client.put(writing, json={
                "title": "模型继承测试大纲", "premise": "渡口传闻", "outline": "", "canon": "", "expected_revision": 0,
            }).status_code == 200
            assert client.post(writing + "/plan", json={"expected_revision": 1}).status_code == 200
            rooms = project + "/rooms"
            room = {"title": "模型继承测试推演", "goal": "核对模型", "participants": [{"agent_id": "architect"}]}
            inherited = client.post(rooms, json=room)
            explicit = client.post(rooms, json={**room, "title": "模型继承测试推演固定模型", "organizer_model": "legacy-fixed"})
            assert inherited.status_code == explicit.status_code == 200

            assert client.post("/api/settings/providers", json={
                "id": "studio", "name": "Studio", "base_url": gateway_url + "/studio",
            }).status_code == 201
            assert client.post("/api/settings/models", json={"provider_id": "studio", "model_id": "new-model"}).status_code == 201
            assert client.put("/api/settings/default-model", json={"model_id": "studio/new-model"}).status_code == 200
        finally:
            resume.set()

        await_state(client, writing, lambda state: state["work"]["job"]["status"] == "completed")
        for created in (inherited, explicit):
            await_state(client, rooms + "/" + created.json()["id"], lambda state: state["status"] == "completed")
        assert sorted((path, body["model"]) for path, _, body in calls) == [
            ("/v1/chat/completions", "legacy-fixed"),
            ("/v1/studio/chat/completions", "new-model"),
            ("/v1/studio/chat/completions", "new-model"),
        ]


def test_legacy_writing_can_be_downloaded_from_the_project(tmp_path):
    base = "/api/projects/nexora/writing"
    with open_demo("http://127.0.0.1:9/v1", tmp_path / "legacy-writing.sqlite3") as client:
        assert client.put(base, json={
            "title": "旧江岸", "premise": "渡口传闻", "outline": "开篇见信", "canon": "雨天停船", "expected_revision": 0,
        }).status_code == 200
        scene = client.post(base + "/scenes", json={"chapter": "第一章", "title": "渡口", "brief": "收信"}).json()["scenes"][0]
        path = base + "/scenes/" + scene["id"]
        first = client.put(path + "/draft", json={
            "content": "原来的手稿。", "expected_revision": 1, "context_version": scene["context_version"],
        }).json()["scenes"][0]
        assert client.post(path + "/approve", json={"draft_id": first["draft"]["id"]}).status_code == 200
        second = client.put(path + "/draft", json={
            "content": "新增的候选稿。", "expected_revision": 1, "draft_id": first["draft"]["id"],
            "context_version": first["context_version"],
        })
        assert second.status_code == 200, second.text
        archive = client.get("/api/workspace").json()["archive_downloads"][0]
        download = client.get(archive["href"])
        assert download.status_code == 200, download.text
        assert "attachment" in download.headers["content-disposition"]
        assert all(text in download.text for text in (
            "渡口传闻", "开篇见信", "雨天停船", "原来的手稿。", "新增的候选稿。",
        ))


def test_writing_review_returns_to_its_draft_and_export_uses_approved_text(tmp_path, monkeypatch):
    organizer_calls = 0
    prompts = []
    allow_finish = Event()

    async def generate(_self, agent, system, prompt, **_kwargs):
        nonlocal organizer_calls
        prompts.append((agent["id"], system, prompt))
        if agent["id"] == "story-planner":
            return "## 第一章\n从末班渡船开始。"
        if agent["id"] == "scene-writer":
            return "末班渡船到了。"
        if agent["id"] == "room-organizer":
            organizer_calls += 1
            if organizer_calls == 1:
                return "@p1\n核对小舟是否符合设定。"
            assert await asyncio.to_thread(allow_finish.wait, 5)
            return "/finish\n渡船与设定一致。"
        return "候选稿遵循末班渡船的设定。"

    monkeypatch.setattr(AgentRuntime, "generate_text", generate, raising=False)
    database = tmp_path / "writing.sqlite3"
    base = "/api/projects/nexora/writing"
    with open_demo("http://127.0.0.1:9/v1", database) as client:
        work = {"title": "江岸", "premise": "寻找失踪的渡工", "outline": "", "canon": "全城仅有一班末班渡船。"}
        created = client.put(base, json={**work, "expected_revision": 0})
        assert created.status_code == 200, created.text
        assert client.post(base + "/plan", json={"expected_revision": 1}).status_code == 200
        planned = await_state(client, base, lambda state: state["work"]["job"]["status"] == "completed")
        assert "从末班渡船开始" in planned["work"]["outline"]
        scene = client.post(base + "/scenes", json={"chapter": "第一章", "title": "江面", "brief": "登船"}).json()["scenes"][0]
        path = base + "/scenes/" + scene["id"]
        assert client.post(path + "/draft", json={"expected_revision": scene["revision"]}).status_code == 200
        drafted = await_state(client, path, lambda value: value["draft"] is not None)
        assert drafted["draft"]["content"] == "末班渡船到了。"
        draft_id = drafted["draft"]["id"]
        opened = client.post(path + "/review", json={"draft_id": draft_id})
        assert opened.status_code == 200, opened.text
        assert client.post(path + "/approve", json={"draft_id": draft_id}).status_code == 409
        allow_finish.set()
        reviewed = await_state(client, path, lambda value: value["review"]["status"] == "completed")
        assert reviewed["review"]["summary"] == "渡船与设定一致。"
        assert client.post(path + "/approve", json={"draft_id": draft_id}).status_code == 200
        chapter_review = client.post(base + "/chapters/review", json={"chapter": "第一章"})
        assert chapter_review.status_code == 200, chapter_review.text
        completed = await_state(client, base, lambda state: state["chapter_reviews"]["第一章"]["status"] == "completed")
        chapter_room = completed["chapter_reviews"]["第一章"]
        room = client.get("/api/projects/nexora/rooms/" + chapter_room["id"]).json()
        assert any(item["content"] == "末班渡船到了。" and item["source"] == draft_id for item in room["materials"])
        export = client.get(base + "/export")
        assert export.status_code == 200
        assert "末班渡船到了。" in export.text
        assert "渡船与设定一致" not in export.text
        assert any("全城仅有一班末班渡船" in prompt for _, _, prompt in prompts)

    with open_demo("http://127.0.0.1:9/v1", database) as client:
        assert client.get(path).json()["approved"]["id"] == draft_id
        updated = client.put(base, json={
            **work, "outline": planned["work"]["outline"], "canon": "渡船已经停航。",
            "expected_revision": planned["work"]["revision"],
        })
        assert updated.status_code == 200, updated.text
        assert updated.json()["scenes"][0]["approved"]["stale"] is True
        assert updated.json()["chapter_reviews"]["第一章"]["stale"] is True
        assert client.get(base + "/export").status_code == 409


def test_orchestrator_loads_room_skill_and_exposes_the_room_during_discussion(gateway, tmp_path, monkeypatch):
    base_url, requests = gateway
    finish = Event()
    room_skills = {}

    async def generate(_self, agent, system, prompt, **_kwargs):
        if agent["id"] == "room-organizer":
            room_skills["organizer"] = agent["skill_ids"]
            if "仅房间可见的发言" in prompt:
                assert await asyncio.to_thread(finish.wait, 6)
                return "/finish\n复用同一任务标识。"
            return "@p1\n请解释恢复行为。"
        room_skills["participant"] = agent["skill_ids"]
        return "仅房间可见的发言。"

    monkeypatch.setattr(AgentRuntime, "generate_text", generate)
    with open_demo(base_url, tmp_path / "room-receipt.sqlite3") as client:
        project_id = client.post("/api/projects", json={
            "name": "恢复项目", "agent_ids": ["developer", "reviewer", "room-organizer"],
        }).json()["id"]
        scope = f"/api/projects/{project_id}"
        organizer = client.patch(scope + "/agents/room-organizer", json={
            "skill_ids": ["room-organization", "room-discussion", "review"],
        })
        assert organizer.status_code == 200, organizer.text
        coordinator = client.patch(scope + "/agents/orchestrator", json={"tool_ids": ["start_project_room"]})
        assert coordinator.status_code == 200, coordinator.text
        configured = client.patch(scope + "/agents/developer", json={"tool_ids": ["start_project_room"]})
        assert configured.status_code == 422, configured.text
        source = client.post("/api/sessions", json={"project_id": project_id, "agent_id": "orchestrator"}).json()["id"]
        response = send(client, source, "请开个推演室讨论恢复行为")
        assert response.status_code == 200, response.text
        messages_path = f"/api/sessions/{source}/messages"
        ongoing = await_state(client, messages_path, lambda data: any(
            item.get("room_session") for item in data["messages"]
        ))
        links = [item["room_session"] for item in ongoing["messages"] if item.get("room_session")]
        assert len(links) == 1 and links[0]["status"] == "running" and links[0]["project_id"] == project_id
        room_id = links[0]["id"]
        assert client.get(f"/api/projects/nexora/rooms/{room_id}").status_code == 404
        finish.set()
        detail = await_state(client, f"{scope}/rooms/{room_id}", lambda room: room["status"] == "completed")
        assert detail["messages"][0]["content"] == "仅房间可见的发言。"
        assert detail["origin"]["session_id"] == source
        messages = await_state(
            client, messages_path,
            lambda data: any(item["content"] == "已接续原会话。" for item in data["messages"]),
        )["messages"]
        assert [item["room_receipt"]["id"] for item in messages if item.get("room_receipt")] == [room_id]
        assert "仅房间可见的发言" not in str(messages)
        assert "仅房间可见的发言" not in str(requests)
        assert room_skills == {
            "organizer": ["review", "room-organization"],
            "participant": ["implementation", "room-discussion"],
        }


def test_member_request_returns_the_coordinator_room_link(gateway, tmp_path, monkeypatch):
    base_url, _ = gateway

    async def generate(_self, agent, system, prompt, **_kwargs):
        return "/finish\n复用同一任务标识。"

    monkeypatch.setattr(AgentRuntime, "generate_text", generate)
    with open_demo(base_url, tmp_path / "room-requests.sqlite3") as client:
        project = client.post("/api/projects", json={
            "name": "接口项目", "agent_ids": ["developer", "reviewer"],
        }).json()
        session = client.post("/api/sessions", json={"project_id": project["id"], "agent_id": "developer"}).json()
        response = send(client, session["id"], "请把推演建议交给项目调度")
        assert response.status_code == 200, response.text
        path = f"/api/projects/{project['id']}/rooms"
        rooms = await_state(client, path, lambda items: bool(items) and items[0]["status"] == "completed")
        assert len(rooms) == 1
        room = rooms[0]
        assert room["origin"]["requester_session_id"] == session["id"]
        assert room["origin"]["session_id"] != session["id"]
        for source in (session["id"], room["origin"]["session_id"]):
            transcript = client.get(f"/api/sessions/{source}/messages").json()
            assert transcript["session"]["project_id"] == project["id"]
            assert [item["room_receipt"]["id"] for item in transcript["messages"] if item.get("room_receipt")] == [room["id"]]
        assert client.get(f"/api/projects/nexora/rooms/{room['id']}").status_code == 404


def test_project_chat_rehearses_a_scene_with_temporary_characters(gateway, tmp_path, monkeypatch):
    base_url, _ = gateway
    workspace = tmp_path / "novel"
    profiles = {"顾舟": "顾舟偷偷把信藏在船底。", "林岚": "林岚只认得两盏灯的暗号。"}
    scene = "雨夜，渡口的水已经淹上石阶。"
    files = {REHEARSAL_SCENE: scene, **{path: profiles[name] for name, path in REHEARSAL_CARDS.items()}}
    for relative, content in files.items():
        path = workspace / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")

    responses = {"顾舟": "船得再等一等。", "林岚": "一盏灯也没有，今晚走不了。"}
    prompts = {}

    async def generate(_self, agent, system, prompt, **_kwargs):
        if agent["id"] == "room-organizer":
            if responses["林岚"] in prompt:
                return f"/finish\n{REHEARSAL_SUMMARY}"
            if responses["顾舟"] in prompt:
                return "@p2\n请按林岚的身份回应顾舟。"
            return "@p1\n请按顾舟的身份作出回应。"
        assert agent["id"] == "character-actor"
        name = agent["name"]
        prompts[name] = (system, prompt)
        return responses[name]

    monkeypatch.setattr(AgentRuntime, "generate_text", generate)
    with open_demo(base_url, tmp_path / "chat-rehearsal.sqlite3") as client:
        project = client.post("/api/projects", json={
            "name": "渡口小说", "combination_id": "longform", "workspace_path": str(workspace),
        })
        assert project.status_code == 201, project.text
        project_id = project.json()["id"]
        session = client.post("/api/sessions", json={"project_id": project_id, "agent_id": "orchestrator"})
        assert session.status_code == 201, session.text
        source = session.json()["id"]
        reply = send(client, source, REHEARSAL_REQUEST)
        assert reply.status_code == 200, reply.text
        assert "人物排演已开房" in reply.text
        transcript = await_state(client, f"/api/sessions/{source}/messages", lambda state: any(
            "已收回人物排演记录" in message["content"] for message in state["messages"]
        ))
        receipt = next(message["room_receipt"] for message in transcript["messages"] if message.get("room_receipt"))
        room = client.get(f"/api/projects/{project_id}/rooms/{receipt['id']}").json()
        assert room["summary"] == REHEARSAL_SUMMARY
        assert [(message["speaker_name"], message["content"]) for message in room["messages"]] == list(responses.items())
        assert [(material["title"], material["content"]) for material in room["materials"]] == [(REHEARSAL_SCENE, scene)]
        for name, (system, prompt) in prompts.items():
            assert "技能正文 character-rehearsal" in system
            assert profiles[name] in system and scene in prompt
            assert all(profile not in system + prompt for actor, profile in profiles.items() if actor != name)
        assert responses["顾舟"] in prompts["林岚"][1]
        members = client.get("/api/workspace", params={"project_id": project_id}).json()["agents"]
        assert "character-actor" not in {agent["id"] for agent in members}


def test_preexisting_room_without_source_has_a_chat_link_after_restart(tmp_path, monkeypatch):
    async def generate(_self, agent, system, prompt, **_kwargs):
        return "/finish\n保留的推演记录。"

    monkeypatch.setattr(AgentRuntime, "generate_text", generate)
    database = tmp_path / "older-room.sqlite3"
    base = "/api/projects/nexora/rooms"
    with open_demo("http://127.0.0.1:9/v1", database) as client:
        response = client.post(base, json={
            "title": "旧房间", "goal": "验证升级后的入口", "participants": [{"agent_id": "developer"}],
        })
        assert response.status_code == 200, response.text
        room_path = f"{base}/{response.json()['id']}"
        old = await_state(client, room_path, lambda room: room["status"] == "completed")
        assert old["origin"] is None
    with open_demo("http://127.0.0.1:9/v1", database) as client:
        archived = client.get(room_path).json()
        transcript = client.get(f"/api/sessions/{archived['origin']['session_id']}/messages").json()
        assert transcript["session"]["title"] == "推演记录"
        assert transcript["messages"][0]["room_receipt"]["id"] == archived["id"]
        assert transcript["messages"][0]["content"] == "保留的推演记录。"


def test_development_room_records_the_diff_of_the_captured_files(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-C", str(tmp_path), *args], stderr=subprocess.DEVNULL).decode().strip()

    git("init")
    (tmp_path / "draft.txt").write_text("原稿\n", encoding="utf-8")
    git("add", "draft.txt")
    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.test", "-c", "commit.gpgsign=false", "commit", "-m", "baseline")
    baseline = git("rev-parse", "HEAD")
    (tmp_path / "draft.txt").write_text("修改稿\n", encoding="utf-8")
    (tmp_path / "new.txt").write_text("新文件\n", encoding="utf-8")
    materials = file_materials(tmp_path, ["draft.txt", "new.txt"])
    (tmp_path / "draft.txt").write_text("后来又改了\n", encoding="utf-8")

    assert materials[0]["content"] == "修改稿\n"
    assert baseline in materials[0]["source"]
    diff = materials[-1]["content"]
    assert "-原稿" in diff and "+修改稿" in diff and "+新文件" in diff
    assert "后来又改了" not in diff


def test_writing_submits_plain_text_to_the_configured_gateway(gateway, tmp_path):
    base_url, requests = gateway
    base = "/api/projects/nexora/writing"
    with open_demo(base_url, tmp_path / "writing-gateway.sqlite3") as client:
        assert client.put(base, json={"title": "河边", "premise": "写一场渡船上的相遇", "expected_revision": 0}).status_code == 200
        assert client.post(base + "/plan", json={"expected_revision": 1}).status_code == 200
        planned = await_state(client, base, lambda data: data["work"]["job"]["status"] != "queued" and data["work"]["job"]["status"] != "running")
        assert planned["work"]["job"]["status"] == "completed"
        assert planned["work"]["outline"]
    request = requests[-1][2]
    assert "tools" not in request
    assert "response_format" not in request
    assert "写一场渡船上的相遇" in request["messages"][-1]["content"]


def test_manual_room_file_scope_and_duplicate_request(tmp_path, monkeypatch):
    async def generate(_self, agent, system, prompt, **_kwargs):
        return "/finish\n审读完毕。"

    monkeypatch.setattr(AgentRuntime, "generate_text", generate)
    workspace = tmp_path / "work"
    (workspace / "chapters").mkdir(parents=True)
    (workspace / "chapters" / "one.md").write_text("可见的第一场", encoding="utf-8")
    (workspace / "private.md").write_text("作者草案", encoding="utf-8")
    base = "/api/projects/nexora"
    with open_demo("http://127.0.0.1:9/v1", tmp_path / "manual.sqlite3") as client:
        assert client.patch(base, json={"workspace_path": str(workspace)}).status_code == 200
        assert client.patch(base + "/agents/reviewer", json={"file_read_roots": ["chapters"]}).status_code == 200
        source = start_session(client, "reviewer")
        data = {
            "title": "审读", "goal": "阅读第一场", "participants": [{"agent_id": "reviewer"}],
            "source_session_id": source, "request_id": "review-request-1",
        }
        denied = client.post(base + "/rooms", json={**data, "file_paths": ["private.md"]})
        assert denied.status_code == 422

        data["file_paths"] = ["chapters/one.md"]
        first = client.post(base + "/rooms", json=data)
        assert first.status_code == 200, first.text
        (workspace / "chapters" / "one.md").write_text("新一版", encoding="utf-8")
        second = client.post(base + "/rooms", json=data)
        assert second.json()["id"] == first.json()["id"]
        assert second.json()["materials"][0]["content"] == "可见的第一场"
        assert client.post(base + "/rooms", json={**data, "title": "别的主题"}).status_code == 409
        messages = await_state(client, f"/api/sessions/{source}/messages", lambda state: bool(state["messages"]))
        assert len(messages["messages"]) == 1
        assert messages["messages"][0]["room_receipt"]["id"] == first.json()["id"]


def test_author_can_approve_after_organizer_pauses(tmp_path, monkeypatch):
    async def generate(_self, agent, system, prompt, **_kwargs):
        return "请告诉我下一步。"

    monkeypatch.setattr(AgentRuntime, "generate_text", generate)
    base = "/api/projects/nexora/writing"
    with open_demo("http://127.0.0.1:9/v1", tmp_path / "paused.sqlite3") as client:
        assert client.put(base, json={"title": "岸", "expected_revision": 0}).status_code == 200
        scene = client.post(base + "/scenes", json={"title": "场景", "chapter": "第一章", "brief": ""}).json()["scenes"][0]
        path = base + "/scenes/" + scene["id"]
        context = scene.get("context_version", "pre-change")
        draft = client.put(path + "/draft", json={
            "content": "作者手写。", "expected_revision": 1, "context_version": context,
        }).json()["scenes"][0]["draft"]
        assert client.post(path + "/review", json={"draft_id": draft["id"]}).status_code == 200
        await_state(client, path, lambda state: state["review"]["status"] == "paused")
        approved = client.post(path + "/approve", json={"draft_id": draft["id"]})
        assert approved.status_code == 200, approved.text
        assert approved.json()["scenes"][0]["approved"]["id"] == draft["id"]
        assert client.put(base, json={"title": "岸", "canon": "更新设定", "expected_revision": 1}).status_code == 200
        stale_edit = client.put(path + "/draft", json={
            "content": "按原设定保存。", "expected_revision": 1, "draft_id": draft["id"], "context_version": context,
        })
        assert stale_edit.status_code == 409


def test_interrupted_scene_generation_resumes_without_duplicate_drafts(tmp_path, monkeypatch):
    started = Event()
    restarting = True

    async def generate(_self, agent, system, prompt, **_kwargs):
        if restarting:
            started.set()
            await asyncio.Future()
        return "从同一份材料继续写出的正文。"

    monkeypatch.setattr(AgentRuntime, "generate_text", generate)
    database = tmp_path / "scene-restart.sqlite3"
    base = "/api/projects/nexora/writing"
    with open_demo("http://127.0.0.1:9/v1", database) as client:
        assert client.put(base, json={"title": "作品", "expected_revision": 0}).status_code == 200
        scene = client.post(base + "/scenes", json={"title": "场景", "chapter": "第一章", "brief": "启程"}).json()["scenes"][0]
        path = base + "/scenes/" + scene["id"]
        assert client.post(path + "/draft", json={"expected_revision": 1}).status_code == 200
        assert started.wait(5)
    restarting = False
    with open_demo("http://127.0.0.1:9/v1", database) as client:
        result = await_state(client, path, lambda state: state["job"]["status"] == "completed")
        assert [(draft["version"], draft["content"]) for draft in result["drafts"]] == [
            (1, "从同一份材料继续写出的正文。"),
        ]
