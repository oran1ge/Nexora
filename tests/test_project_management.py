from test_chat import gateway, open_demo, release_stream, send, start_session


def test_sync_instance_uses_the_latest_template_in_an_existing_session(gateway, tmp_path):
    base_url, requests = gateway
    db = tmp_path / "sync.sqlite3"
    with open_demo(base_url, db) as client:
        other = client.post("/api/projects", json={"name": "隔离实例", "agent_ids": ["reviewer"]}).json()
        session_id = start_session(client, "reviewer")
        assert send(client, session_id, "配置同步前的会话").status_code == 200
        instance_url = "/api/projects/nexora/agents/reviewer"
        assert client.patch(instance_url, json={
            "instruction": "此项目之前的配置", "model": "trae-cn/local-override", "tool_ids": ["project_overview"],
        }).status_code == 200
        template_url = "/api/library/agents/reviewer"
        updated = client.patch(template_url, json={
            "instruction": "最新模板要求核对交付证据。",
            "model": "",
            "reasoning": "high",
            "subagents_enabled": False,
            "skill_ids": ["verification-before-completion"],
            "tool_ids": ["read_project_file"],
            "mcp_ids": [],
        })
        assert updated.status_code == 200

        result = client.post(f"{instance_url}/sync-template")
        assert result.status_code == 200, result.text
        synced = result.json()
        assert synced["id"] == "reviewer" and synced["project_id"] == "nexora"
        for field in (
            "instruction", "model", "configured_model", "reasoning", "subagents_enabled",
            "skill_ids", "tool_ids", "mcp_ids", "system_prompt",
        ):
            assert synced[field] == updated.json()[field]

        untouched = next(
            agent for agent in client.get("/api/workspace", params={"project_id": other["id"]}).json()["agents"]
            if agent["id"] == "reviewer"
        )
        assert untouched["instruction"] != synced["instruction"]
        response = send(client, session_id, "配置同步后的同一会话")
        assert response.status_code == 200
        history = response.json()["messages"]
        assert any(message["content"] == "配置同步前的会话" for message in history)
        request = requests[-1][2]
        assert request["model"] == "trae-cn/test-model"
        assert any("最新模板要求核对交付证据" in message["content"] for message in request["messages"] if message["role"] == "system")
        assert {tool["function"]["name"] for tool in request["tools"]} == {"read_project_file", "read_agent_skill"}

        assert client.post(f"/api/projects/{other['id']}/agents/developer/sync-template").status_code == 404
    with open_demo(base_url, db) as restarted:
        agent = next(item for item in restarted.get("/api/workspace").json()["agents"] if item["id"] == "reviewer")
        assert agent["instruction"] == synced["instruction"]


def test_deleting_default_and_last_project_preserves_daily_chat_and_does_not_recreate_demo(gateway, tmp_path):
    base_url, _ = gateway
    db = tmp_path / "deletion.sqlite3"
    with open_demo(base_url, db) as client:
        other = client.post("/api/projects", json={"name": "下一个项目"}).json()
        daily = client.post("/api/daily/sessions").json()
        project_session = start_session(client, "developer")
        first = client.delete("/api/projects/nexora")
        assert first.status_code == 200 and first.json()["deleted_at"]
        assert client.delete("/api/projects/nexora").json() == first.json()
        assert client.get("/api/workspace", params={"project_id": "nexora"}).status_code == 404
        assert client.post("/api/projects/nexora/agents/developer/sync-template").status_code == 404
        assert client.post("/api/sessions", json={"agent_id": "developer", "project_id": "nexora"}).status_code == 404
        assert send(client, project_session, "旧项目不能再发起执行").status_code == 409
        assert client.get("/api/workspace").json()["project"]["id"] == other["id"]
        assert client.delete(f"/api/projects/{other['id']}").status_code == 200
        empty = client.get("/api/workspace").json()
        assert empty["project"] is None and empty["projects"] == []
        assert empty["agents"] == [] and empty["sessions"] == []
        assert [session["id"] for session in empty["daily"]["sessions"]] == [daily["id"]]

    with open_demo(base_url, db) as restarted:
        assert restarted.get("/api/workspace").json()["project"] is None
        assert send(restarted, daily["id"], "项目清空后仍能日常对话").status_code == 200
        new = restarted.post("/api/projects", json={"name": "重新开始"}).json()
        assert restarted.get("/api/workspace").json()["project"]["id"] == new["id"]
