import json
import sqlite3
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest

from nexora_demo import model_registry
from nexora_demo.library_models import MAX_MODEL_ID_LENGTH
from test_chat import open_demo


@pytest.fixture
def model_list_server():
    calls = []
    replies = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append((self.path, self.headers.get("Authorization")))
            status, payload = replies.pop(0) if replies else (500, {"error": {"message": "Unexpected request"}})
            encoded = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", calls, replies
        finally:
            server.shutdown()
            worker.join()


def test_return_model_list_imports_all_pages_and_preserves_existing_settings(model_list_server, tmp_path):
    base_url, calls, replies = model_list_server
    replies.extend([
        (200, {"data": [{"id": "zeta"}, {"id": "manual-model"}, {"id": "page-cursor"}], "has_more": True, "last_id": "page-cursor"}),
        (200, {"data": [{"id": "page-cursor"}, {"id": "alpha"}, {"id": "alpha"}], "has_more": False}),
    ])
    with open_demo(base_url, tmp_path / "discover-workspace.sqlite3") as client:
        existing = client.post("/api/settings/models", json={
            "provider_id": "workspace", "model_id": "manual-model", "name": "保留名称",
            "max_output_tokens": 8192, "reasoning": "high", "request_timeout_seconds": 123,
        })
        assert existing.status_code == 201

        response = client.post("/api/settings/providers/workspace/models")
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["returned_count"] == 4 and result["added_count"] == 3
        models = {model["id"]: model for model in result["settings"]["models"]}
        assert {"zeta", "manual-model", "page-cursor", "alpha", "trae-cn/test-model"} <= models.keys()
        assert models["manual-model"]["name"] == "保留名称"
        assert models["manual-model"]["max_output_tokens"] == 8192
        assert models["manual-model"]["reasoning"] == "high"
        assert models["manual-model"]["request_timeout_seconds"] == 123
        assert result["settings"]["default_model_id"] == "trae-cn/test-model"
        assert calls == [
            ("/v1/models", "Bearer test-credential"),
            ("/v1/models?after=page-cursor", "Bearer test-credential"),
        ]


def test_return_model_list_uses_custom_credentials_and_does_not_change_on_failure(model_list_server, tmp_path, monkeypatch):
    base_url, calls, replies = model_list_server
    monkeypatch.setenv("OPENAI_CUSTOM_HEADERS", "authorization: Bearer ambient\nX-API-Key: ambient-key")
    with open_demo(base_url, tmp_path / "discover-custom.sqlite3") as client:
        created = client.post("/api/settings/providers", json={
            "id": "bridge", "name": "Bridge", "base_url": base_url + "/studio", "api_key": "provider-key",
        })
        assert created.status_code == 201
        replies.append((401, {"error": {"message": "provider-secret-detail"}}))
        failed = client.post("/api/settings/providers/bridge/models")
        assert failed.status_code == 502
        assert "HTTP 401" in failed.json()["detail"]
        assert "provider-secret-detail" not in failed.text
        assert calls == [("/v1/studio/models", "Bearer provider-key")]
        assert not client.get("/api/settings/models").json()["models"][1:]

        replies.append((200, {"data": [{"id": "wire/model"}]}))
        response = client.post("/api/settings/providers/bridge/models")
        assert response.status_code == 200, response.text
        model = response.json()["settings"]["models"][1]
        assert model["id"] == "bridge/wire/model" and model["provider_id"] == "bridge"
        assert response.json()["returned_count"] == response.json()["added_count"] == 1
        assert calls[-1] == ("/v1/studio/models", "Bearer provider-key")


def test_return_model_list_rejects_incomplete_pagination_without_writing(model_list_server, tmp_path):
    base_url, calls, replies = model_list_server
    replies.extend([
        (200, {"data": [{"id": "first"}], "has_more": True, "last_id": "first"}),
        (200, {"data": [{"id": "second"}], "has_more": True, "last_id": "first"}),
    ])
    with open_demo(base_url, tmp_path / "discover-cycle.sqlite3") as client:
        response = client.post("/api/settings/providers/workspace/models")
        assert response.status_code == 502
        assert len(calls) == 2
        assert not client.get("/api/settings/models").json()["models"][1:]


def stored_model_ids(database):
    model_database = database.with_name(f".nexora-{database.name}-models")
    with closing(sqlite3.connect(f"{model_database.as_uri()}?mode=ro", uri=True)) as connection:
        return [row[0] for row in connection.execute("SELECT id FROM models ORDER BY id")]


@pytest.mark.parametrize(("provider_id", "prefix"), [("workspace", ""), ("bridge", "bridge/")])
def test_preview_provider_models_is_sorted_and_read_only(model_list_server, tmp_path, provider_id, prefix):
    base_url, calls, replies = model_list_server
    replies.append((200, {"data": [{"id": "zeta"}, {"id": "manual-model"}, {"id": "alpha/wire"}]}))
    database = tmp_path / "preview.sqlite3"
    with open_demo(base_url, database) as client:
        if provider_id == "bridge":
            created = client.post("/api/settings/providers", json={
                "id": "bridge", "name": "Bridge", "base_url": base_url + "/studio", "api_key": "provider-key",
            })
            assert created.status_code == 201
        assert client.post("/api/settings/models", json={
            "provider_id": provider_id, "model_id": "manual-model",
        }).status_code == 201
        before_rows = stored_model_ids(database)
        before_settings = client.get("/api/settings/models").json()

        response = client.post(f"/api/settings/providers/{provider_id}/models/preview")

        assert response.status_code == 200, response.text
        assert response.json() == {"provider_id": provider_id, "models": [
            {"model_id": prefix + "alpha/wire", "wire_id": "alpha/wire", "name": "alpha/wire", "already_added": False},
            {"model_id": prefix + "manual-model", "wire_id": "manual-model", "name": "manual-model", "already_added": True},
            {"model_id": prefix + "zeta", "wire_id": "zeta", "name": "zeta", "already_added": False},
        ]}
        assert stored_model_ids(database) == before_rows == [prefix + "manual-model"]
        assert client.get("/api/settings/models").json() == before_settings
        assert calls == [
            ("/v1/studio/models", "Bearer provider-key") if provider_id == "bridge"
            else ("/v1/models", "Bearer test-credential")
        ]


@pytest.mark.parametrize(("provider_id", "prefix"), [("workspace", ""), ("bridge", "bridge/")])
def test_preview_provider_models_skips_overlong_ids(model_list_server, tmp_path, provider_id, prefix):
    base_url, _, replies = model_list_server
    longest_supported_id = "a" * (MAX_MODEL_ID_LENGTH - len(prefix))
    replies.append((200, {"data": [
        {"id": "x" * (MAX_MODEL_ID_LENGTH + 1)},
        {"id": longest_supported_id + "b"},
        {"id": longest_supported_id},
    ]}))
    database = tmp_path / "preview-overlong.sqlite3"
    with open_demo(base_url, database) as client:
        if provider_id == "bridge":
            assert client.post("/api/settings/providers", json={
                "id": "bridge", "name": "Bridge", "base_url": base_url,
            }).status_code == 201

        response = client.post(f"/api/settings/providers/{provider_id}/models/preview")

        assert response.status_code == 200, response.text
        assert [item["model_id"] for item in response.json()["models"]] == [prefix + longest_supported_id]
        assert stored_model_ids(database) == []


@pytest.mark.parametrize(("action", "body"), [("preview", None), ("add", {"model_ids": []})])
def test_model_list_actions_reject_unknown_provider(model_list_server, tmp_path, action, body):
    base_url, calls, _ = model_list_server
    with open_demo(base_url, tmp_path / "unknown-provider.sqlite3") as client:
        response = client.post(f"/api/settings/providers/missing/models/{action}", json=body)

        assert response.status_code == 404
        assert response.json() == {"detail": "提供商不存在。"}
        assert calls == []


@pytest.mark.parametrize(("suffix", "body"), [("", None), ("/preview", None), ("/add", {"model_ids": ["bridge/alpha"]})])
def test_model_list_actions_reject_a_list_from_changed_provider(model_list_server, tmp_path, monkeypatch, suffix, body):
    base_url, _, replies = model_list_server
    replies.append((200, {"data": [{"id": "alpha"}]}))
    database = tmp_path / "changed-provider.sqlite3"
    with open_demo(base_url, database) as client:
        assert client.post("/api/settings/providers", json={
            "id": "bridge", "name": "Bridge", "base_url": base_url,
        }).status_code == 201
        fetch_model_ids = model_registry.fetch_model_ids

        async def fetch_then_change_provider(*args, **kwargs):
            model_ids = await fetch_model_ids(*args, **kwargs)
            registry = client.app.state.model_registry
            await registry.update_provider("bridge", {"base_url": base_url + "/changed"})
            return model_ids

        monkeypatch.setattr(model_registry, "fetch_model_ids", fetch_then_change_provider)
        response = client.post(f"/api/settings/providers/bridge/models{suffix}", json=body)

        assert response.status_code == 409, response.text
        assert stored_model_ids(database) == []


def test_preview_and_add_skip_models_in_use_by_local_gateway(model_list_server, tmp_path):
    base_url, _, replies = model_list_server
    replies.extend([(200, {"data": [{"id": "in-use"}, {"id": "alpha"}]})] * 2)
    database = tmp_path / "local-model-in-use.sqlite3"
    with open_demo(base_url, database) as client:
        assert client.post("/api/settings/providers", json={
            "id": "bridge", "name": "Bridge", "base_url": base_url,
        }).status_code == 201
        assert client.patch("/api/projects/nexora/agents/architect", json={"model": "bridge/in-use"}).status_code == 200

        preview = client.post("/api/settings/providers/bridge/models/preview")
        assert preview.status_code == 200, preview.text
        assert [item["model_id"] for item in preview.json()["models"]] == ["bridge/alpha"]
        response = client.post("/api/settings/providers/bridge/models/add", json={
            "model_ids": ["bridge/in-use", "bridge/alpha"],
        })

        assert response.status_code == 200, response.text
        assert response.json()["returned_count"] == 2
        assert response.json()["added_count"] == 1
        assert stored_model_ids(database) == ["bridge/alpha"]


@pytest.mark.parametrize(("provider_id", "prefix"), [("workspace", ""), ("bridge", "bridge/")])
def test_add_provider_models_only_adds_selected_ids_once(model_list_server, tmp_path, provider_id, prefix):
    base_url, calls, replies = model_list_server
    replies.append((200, {"data": [{"id": "chosen/wire"}, {"id": "not-chosen"}]}))
    database = tmp_path / "add-selected.sqlite3"
    with open_demo(base_url, database) as client:
        if provider_id == "bridge":
            assert client.post("/api/settings/providers", json={
                "id": "bridge", "name": "Bridge", "base_url": base_url,
            }).status_code == 201
        assert client.post("/api/settings/models", json={
            "provider_id": provider_id, "model_id": "saved", "name": "保留名称", "reasoning": "high",
        }).status_code == 201
        url = f"/api/settings/providers/{provider_id}/models/add"
        selection = {"model_ids": [prefix + "chosen/wire", prefix + "saved", prefix + "chosen/wire"]}

        response = client.post(url, json=selection)

        assert response.status_code == 200, response.text
        result = response.json()
        assert result == {"settings": client.get("/api/settings/models").json(), "returned_count": 3, "added_count": 1}
        models = {row["id"]: row for row in result["settings"]["models"]}
        assert set(models) == {"trae-cn/test-model", prefix + "chosen/wire", prefix + "saved"}
        assert models[prefix + "chosen/wire"]["provider_id"] == provider_id
        assert models[prefix + "chosen/wire"]["model_id"] == "chosen/wire"
        assert models[prefix + "saved"]["name"] == "保留名称"
        assert models[prefix + "saved"]["reasoning"] == "high"
        assert stored_model_ids(database) == [prefix + "chosen/wire", prefix + "saved"]

        repeated = client.post(url, json=selection)
        assert repeated.status_code == 200, repeated.text
        assert repeated.json() == {"settings": result["settings"], "returned_count": 3, "added_count": 0}
        assert len(calls) == 1


def test_add_provider_models_accepts_empty_selection_without_fetching(model_list_server, tmp_path):
    base_url, calls, _ = model_list_server
    database = tmp_path / "add-empty.sqlite3"
    with open_demo(base_url, database) as client:
        before = client.get("/api/settings/models").json()
        response = client.post("/api/settings/providers/workspace/models/add", json={"model_ids": []})

        assert response.status_code == 200, response.text
        assert response.json() == {"settings": before, "returned_count": 0, "added_count": 0}
        assert calls == []
        assert stored_model_ids(database) == []


@pytest.mark.parametrize(("provider_id", "selected", "invalid"), [
    ("bridge", "bridge/chosen", "other/model"),
    ("bridge", "bridge/chosen", "bridge/fabricated"),
    ("workspace", "chosen", "other/model"),
])
def test_add_provider_models_rejects_ids_outside_provider_list(model_list_server, tmp_path, provider_id, selected, invalid):
    base_url, _, replies = model_list_server
    replies.append((200, {"data": [{"id": "chosen"}]}))
    database = tmp_path / "add-invalid-provider-model.sqlite3"
    with open_demo(base_url, database) as client:
        for provider in ("bridge", "other"):
            assert client.post("/api/settings/providers", json={
                "id": provider, "name": provider, "base_url": base_url,
            }).status_code == 201
        assert client.post("/api/settings/models", json={"provider_id": "other", "model_id": "model"}).status_code == 201

        response = client.post(f"/api/settings/providers/{provider_id}/models/add", json={
            "model_ids": [selected, invalid],
        })

        assert response.status_code == 422, response.text
        assert stored_model_ids(database) == ["other/model"]


def test_add_rejects_a_registered_id_owned_by_another_provider(model_list_server, tmp_path):
    base_url, _, replies = model_list_server
    replies.append((200, {"data": [{"id": "chosen"}, {"id": "bridge/saved"}]}))
    database = tmp_path / "add-already-owned.sqlite3"
    with open_demo(base_url, database) as client:
        assert client.post("/api/settings/providers", json={
            "id": "bridge", "name": "Bridge", "base_url": base_url,
        }).status_code == 201
        assert client.post("/api/settings/models", json={
            "provider_id": "bridge", "model_id": "saved",
        }).status_code == 201

        response = client.post("/api/settings/providers/workspace/models/add", json={
            "model_ids": ["chosen", "bridge/saved"],
        })

        assert response.status_code == 422, response.text
        assert stored_model_ids(database) == ["bridge/saved"]


def test_preview_and_add_reserve_the_environment_default_for_the_local_gateway(model_list_server, tmp_path):
    base_url, _, replies = model_list_server
    replies.extend([(200, {"data": [{"id": "fallback"}, {"id": "alpha"}]})] * 2)
    database = tmp_path / "add-fallback-conflict.sqlite3"
    with open_demo(base_url, database, model="bridge/fallback") as client:
        assert client.post("/api/settings/providers", json={
            "id": "bridge", "name": "Bridge", "base_url": base_url,
        }).status_code == 201

        preview = client.post("/api/settings/providers/bridge/models/preview")
        response = client.post("/api/settings/providers/bridge/models/add", json={
            "model_ids": ["bridge/fallback", "bridge/alpha"],
        })

        assert preview.status_code == 200, preview.text
        assert [item["model_id"] for item in preview.json()["models"]] == ["bridge/alpha"]
        assert response.status_code == 200, response.text
        assert response.json()["returned_count"] == 2
        assert response.json()["added_count"] == 1
        assert stored_model_ids(database) == ["bridge/alpha"]


def test_add_provider_models_rejects_overlong_ids_before_writing(model_list_server, tmp_path):
    base_url, calls, _ = model_list_server
    database = tmp_path / "add-overlong.sqlite3"
    with open_demo(base_url, database) as client:
        response = client.post("/api/settings/providers/workspace/models/add", json={
            "model_ids": ["chosen", "x" * (MAX_MODEL_ID_LENGTH + 1)],
        })

        assert response.status_code == 422, response.text
        assert calls == []
        assert stored_model_ids(database) == []


@pytest.mark.parametrize(("wire_length", "status_code"), [
    (MAX_MODEL_ID_LENGTH, 422), (MAX_MODEL_ID_LENGTH + 1, 502),
])
def test_legacy_model_discovery_keeps_its_overlong_id_errors(model_list_server, tmp_path, wire_length, status_code):
    base_url, _, replies = model_list_server
    replies.append((200, {"data": [{"id": "valid"}, {"id": "x" * wire_length}]}))
    database = tmp_path / "legacy-overlong.sqlite3"
    with open_demo(base_url, database) as client:
        assert client.post("/api/settings/providers", json={
            "id": "bridge", "name": "Bridge", "base_url": base_url,
        }).status_code == 201

        response = client.post("/api/settings/providers/bridge/models")

        assert response.status_code == status_code, response.text
        assert stored_model_ids(database) == []
