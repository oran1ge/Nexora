from test_chat import gateway, open_demo, release_stream


def create_template(client, name):
    response = client.post("/api/library/agents", json={
        "name": name, "role": "测试角色", "instruction": "只用于删除与组合测试。",
    })
    assert response.status_code == 201, response.text
    return response.json()["id"]


def test_deleting_an_unused_template_removes_it_from_the_library(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "library-delete.sqlite3") as client:
        agent_id = create_template(client, "临时角色")
        assert client.delete(f"/api/library/agents/{agent_id}").status_code == 204
        listed = {agent["id"] for agent in client.get("/api/library").json()["agents"]}
        assert agent_id not in listed
        assert client.delete(f"/api/library/agents/{agent_id}").status_code == 404


def test_deleting_a_referenced_template_is_rejected_until_it_is_unreferenced(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "library-references.sqlite3") as client:
        agent_id = create_template(client, "被引用角色")
        project = client.post("/api/projects", json={"name": "引用项目", "agent_ids": [agent_id]}).json()
        combination = client.post("/api/library/combinations", json={
            "name": "引用组合", "agent_ids": [agent_id, "reviewer"],
        }).json()

        blocked = client.delete(f"/api/library/agents/{agent_id}")
        assert blocked.status_code == 409, blocked.text
        assert "引用项目" in blocked.json()["detail"]
        assert "引用组合" in blocked.json()["detail"]

        removed = client.patch(f"/api/library/combinations/{combination['id']}", json={"agent_ids": ["reviewer"]})
        assert removed.status_code == 200, removed.text
        project_only = client.delete(f"/api/library/agents/{agent_id}")
        assert project_only.status_code == 409
        assert "引用项目" in project_only.json()["detail"]
        assert "引用组合" not in project_only.json()["detail"]

        assert client.delete(f"/api/projects/{project['id']}").status_code == 200
        assert client.delete(f"/api/library/agents/{agent_id}").status_code == 204


def test_orchestrator_template_and_unknown_agents_cannot_be_deleted(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "library-guards.sqlite3") as client:
        assert client.delete("/api/library/agents/orchestrator").status_code == 409
        assert client.delete("/api/library/agents/missing").status_code == 404


def test_combination_members_can_be_removed_but_not_emptied(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "combination-members.sqlite3") as client:
        first = create_template(client, "成员甲")
        second = create_template(client, "成员乙")
        combination = client.post("/api/library/combinations", json={
            "name": "两人组合", "agent_ids": [first, second],
        }).json()
        assert [member["agent"]["name"] for member in combination["members"]] == ["成员甲", "成员乙"]

        updated = client.patch(f"/api/library/combinations/{combination['id']}", json={"agent_ids": [second]})
        assert updated.status_code == 200, updated.text
        assert updated.json()["agent_ids"] == [second]
        stored = next(
            item for item in client.get("/api/library").json()["combinations"]
            if item["id"] == combination["id"]
        )
        assert stored["agent_ids"] == [second]
        assert updated.json() == stored

        assert client.patch(
            f"/api/library/combinations/{combination['id']}", json={"agent_ids": []},
        ).status_code == 422
        assert client.patch(
            f"/api/library/combinations/{combination['id']}", json={"agent_ids": ["missing"]},
        ).status_code == 404
        assert client.patch(
            "/api/library/combinations/missing", json={"agent_ids": [second]},
        ).status_code == 404

        preset = client.patch(
            "/api/library/combinations/longform", json={"agent_ids": ["story-planner", "scene-writer"]},
        )
        assert preset.status_code == 200, preset.text
        assert preset.json()["agent_ids"] == ["story-planner", "scene-writer"]


def test_combinations_can_be_deleted(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "combination-delete.sqlite3") as client:
        combination = client.post("/api/library/combinations", json={
            "name": "待删组合", "agent_ids": ["reviewer"],
        }).json()

        assert client.delete(f"/api/library/combinations/{combination['id']}").status_code == 204
        listed = {item["id"] for item in client.get("/api/library").json()["combinations"]}
        assert combination["id"] not in listed
        assert client.delete(f"/api/library/combinations/{combination['id']}").status_code == 404
        assert client.delete("/api/library/combinations/missing").status_code == 404
        assert client.post("/api/projects", json={
            "name": "已删组合项目", "combination_id": combination["id"],
        }).status_code == 404


def test_combination_members_keep_their_own_configuration(gateway, tmp_path):
    base_url, _ = gateway
    with open_demo(base_url, tmp_path / "combination-config.sqlite3") as client:
        combination = client.post("/api/library/combinations", json={
            "name": "独立配置组合", "agent_ids": ["reviewer", "developer"],
        }).json()
        assert [member["agent_id"] for member in combination["members"]] == ["reviewer", "developer"]

        assert client.patch("/api/library/agents/reviewer", json={
            "instruction": "模板已改成另一套要求。",
        }).status_code == 200
        listed = next(
            item for item in client.get("/api/library").json()["combinations"]
            if item["id"] == combination["id"]
        )
        member = next(item for item in listed["members"] if item["agent_id"] == "reviewer")
        assert member["agent"]["instruction"] != "模板已改成另一套要求。"

        updated = client.patch(
            f"/api/library/combinations/{combination['id']}/agents/reviewer",
            json={"instruction": "组合内的专属要求。", "model": "trae-cn/member-model"},
        )
        assert updated.status_code == 200, updated.text
        assert updated.json()["instruction"] == "组合内的专属要求。"
        template = next(
            agent for agent in client.get("/api/library").json()["agents"] if agent["id"] == "reviewer"
        )
        assert template["instruction"] == "模板已改成另一套要求。"

        project = client.post("/api/projects", json={
            "name": "组合项目", "combination_id": combination["id"],
        }).json()
        agents = client.get("/api/workspace", params={"project_id": project["id"]}).json()["agents"]
        reviewer = next(agent for agent in agents if agent["id"] == "reviewer")
        assert reviewer["instruction"] == "组合内的专属要求。"
        assert reviewer["configured_model"] == "trae-cn/member-model"

        assert client.patch(
            f"/api/library/combinations/{combination['id']}/agents/architect",
            json={"instruction": "组合里没有这个成员。"},
        ).status_code == 404
        assert client.patch(
            "/api/library/combinations/missing/agents/reviewer",
            json={"instruction": "组合不存在。"},
        ).status_code == 404
