import os
import stat
from dataclasses import dataclass, field, replace
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import SecretStr

from .config import LOCAL_API_KEY, Settings
from .gateway import OutputTokenParameter, deepseek_thinking_model
from .library_models import MAX_MODEL_ID_LENGTH
from .model_discovery import fetch_model_ids
from .model_reasoning import ChatModelSelection, reasoning_profile
from .store import ChatStore


WORKSPACE_PROVIDER = "workspace"


def _registry_model_id(provider_id: str, wire_id: str) -> str:
    return wire_id if provider_id == WORKSPACE_PROVIDER else f"{provider_id}/{wire_id}"


def default_output_limit(model: str, *, text_only: bool = False) -> int:
    return 4096 if text_only or deepseek_thinking_model(model) else 1536


@dataclass(frozen=True)
class ModelRequest:
    model: str
    base_url: str
    api_key: str | None = field(repr=False)
    custom_provider: bool
    max_output_tokens: int | None
    output_token_parameter: OutputTokenParameter | None
    request_timeout_seconds: int | None
    thinking_mode: str | None
    reasoning: str


def model_request(settings: Settings, agent: dict, registered: dict | None = None) -> ModelRequest:
    stored = registered or {}
    custom_provider = stored.get("base_url") is not None
    reasoning = agent.get("reasoning", "default")
    return ModelRequest(
        model=stored.get("model_id", agent["model"]),
        base_url=stored["base_url"] if custom_provider else settings.base_url,
        api_key=stored["api_key"] if custom_provider else settings.api_key,
        custom_provider=custom_provider,
        max_output_tokens=agent.get("max_output_tokens") or stored.get("max_output_tokens"),
        output_token_parameter=stored.get("output_token_parameter"),
        request_timeout_seconds=agent.get("request_timeout_seconds") or stored.get("request_timeout_seconds"),
        thinking_mode=agent.get("thinking_mode") or stored.get("thinking_mode"),
        reasoning=stored.get("reasoning", "default") if reasoning == "default" else reasoning,
    )


class ModelRegistry:
    def __init__(self, store: ChatStore, settings: Settings):
        self.db = store
        self.settings = settings

    async def setup(self) -> None:
        database = self.settings.database
        if str(database) == ":memory:":
            filename = ":memory:"
        else:
            # Keep provider credentials in an owner-only file reserved by the project file tools.
            filename = str(database.with_name(f".nexora-{database.name}-models"))
            descriptor = os.open(filename, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            try:
                if not stat.S_ISREG(os.fstat(descriptor).st_mode):
                    raise ValueError("模型配置数据库必须是普通文件。")
                os.fchmod(descriptor, 0o600)
            finally:
                os.close(descriptor)
        await self.db.execute("ATTACH DATABASE ? AS model_config", (filename,))
        await self.db.connection.executescript("""
            PRAGMA model_config.secure_delete = ON;
            CREATE TABLE IF NOT EXISTS model_config.providers (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                base_url TEXT NOT NULL,
                api_key TEXT
            );
            CREATE TABLE IF NOT EXISTS model_config.models (
                id TEXT PRIMARY KEY,
                provider_id TEXT REFERENCES providers(id),
                model_id TEXT NOT NULL,
                name TEXT,
                max_output_tokens INTEGER,
                output_token_parameter TEXT,
                request_timeout_seconds INTEGER,
                thinking_mode TEXT,
                reasoning TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS model_config.workspace_default (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                model_id TEXT NOT NULL REFERENCES models(id)
            );
        """)
        if self.settings.model:
            fallback = await self._model(self.settings.model)
            if fallback is not None and fallback["provider_id"] is not None:
                raise ValueError("NEXORA_MODEL 与已注册的提供商模型 ID 冲突，请为环境默认配置使用网关本身的模型 ID。")

    async def default_id(self) -> str:
        row = await self.db.one("SELECT model_id FROM model_config.workspace_default WHERE id = 1")
        return row["model_id"] if row else self.settings.model

    async def validate_chat_selection(self, selection: ChatModelSelection | None) -> dict | None:
        if selection is None:
            return None
        if selection.effort is not None:
            registered = await self._model(selection.model_id)
            model = registered["model_id"] if registered else selection.model_id
            if selection.effort not in reasoning_profile(model).efforts:
                raise HTTPException(422, "当前模型不支持所选思考强度。")
        return selection.model_dump()

    async def request_for(self, agent: dict, selection: dict | None = None) -> ModelRequest:
        if selection and selection["model_id"] != agent["model"]:
            # Model-specific agent settings belong to the configured model.
            agent = {"model": selection["model_id"]}
        row = await self.db.one("""SELECT m.model_id, m.max_output_tokens, m.output_token_parameter, m.request_timeout_seconds,
                m.thinking_mode, m.reasoning, p.base_url, p.api_key
            FROM model_config.models AS m LEFT JOIN model_config.providers AS p ON p.id = m.provider_id
            WHERE m.id = ?""", (agent["model"],))
        request = model_request(self.settings, agent, row)
        if selection and (effort := selection.get("effort")) is not None:
            thinking_mode = None
            if reasoning_profile(request.model).thinking_switch:
                thinking_mode = "disabled" if effort == "none" else "enabled"
            request = replace(request, reasoning=effort, thinking_mode=thinking_mode)
        return request

    async def _model(self, model_id: str) -> dict | None:
        return await self.db.one("SELECT * FROM model_config.models WHERE id = ?", (model_id,))

    async def _models(self) -> list[dict]:
        rows = await self.db.all("SELECT * FROM model_config.models ORDER BY rowid")
        fallback = self.settings.model
        if not fallback:
            return list(rows)
        default_model = next((row for row in rows if row["id"] == fallback), None)
        if default_model is None:
            default_model = {
                "id": fallback, "model_id": fallback, "provider_id": None, "name": None,
                "max_output_tokens": None, "output_token_parameter": None,
                "request_timeout_seconds": None, "thinking_mode": None,
                "reasoning": "default",
            }
        return [default_model, *(row for row in rows if row["id"] != fallback)]

    async def workspace_view(self) -> dict:
        return {
            "id": await self.default_id(),
            "options": [
                {"id": row["id"], "name": row["name"] or row["model_id"], "model_id": row["model_id"],
                 "reasoning_efforts": reasoning_profile(row["model_id"]).efforts}
                for row in await self._models()
            ],
        }

    async def view(self) -> dict:
        providers = await self.db.all("""SELECT id, name, base_url, api_key IS NOT NULL AS has_api_key
            FROM model_config.providers ORDER BY rowid""")
        built_in: list[dict] = []
        if self.settings.base_url:
            endpoint = urlsplit(self.settings.base_url)
            display_url = endpoint._replace(netloc=endpoint.netloc.rsplit("@", 1)[-1], query="", fragment="").geturl()
            built_in = [{"id": WORKSPACE_PROVIDER, "name": "环境配置网关", "base_url": display_url,
                         "has_api_key": bool(self.settings.api_key and self.settings.api_key != LOCAL_API_KEY),
                         "built_in": True}]
        return {
            "default_model_id": await self.default_id(),
            "fallback_model_id": self.settings.model,
            "providers": [
                *built_in,
                *({**row, "has_api_key": bool(row["has_api_key"]), "built_in": False} for row in providers),
            ],
            "models": [
                {**row, "name": row["name"] or row["model_id"], "provider_id": row["provider_id"] or WORKSPACE_PROVIDER,
                 "default_max_output_tokens": default_output_limit(row["model_id"]),
                 "reasoning_efforts": reasoning_profile(row["model_id"]).efforts,
                 "built_in": row["id"] == self.settings.model}
                for row in await self._models()
            ],
        }

    async def _provider(self, provider_id: str) -> dict | None:
        return await self.db.one("SELECT * FROM model_config.providers WHERE id = ?", (provider_id,))

    async def _editable_provider(self, provider_id: str) -> dict:
        if provider_id == WORKSPACE_PROVIDER:
            raise HTTPException(409, "环境配置中的网关为只读。")
        row = await self._provider(provider_id)
        if row is None:
            raise HTTPException(404, "提供商不存在。")
        return row

    async def add_provider(self, provider_id: str, name: str, base_url: str, api_key: SecretStr | None) -> dict:
        async with self.db.transaction():
            if provider_id == WORKSPACE_PROVIDER or await self._provider(provider_id):
                raise HTTPException(409, "提供商 ID 已存在。")
            await self.db.execute("INSERT INTO model_config.providers (id, name, base_url, api_key) VALUES (?, ?, ?, ?)",
                                  (provider_id, name, base_url, api_key.get_secret_value() if api_key else None))
            return await self.view()

    async def update_provider(self, provider_id: str, changes: dict) -> dict:
        async with self.db.transaction():
            current = await self._editable_provider(provider_id)
            base_url = changes.get("base_url", current["base_url"])
            if "api_key" in changes:
                api_key = changes["api_key"]
                key_value = api_key.get_secret_value() if api_key else None
            else:
                key_value = current["api_key"] if base_url == current["base_url"] else None
            await self.db.execute("UPDATE model_config.providers SET name = ?, base_url = ?, api_key = ? WHERE id = ?",
                                  (changes.get("name", current["name"]), base_url, key_value, provider_id))
            return await self.view()

    async def delete_provider(self, provider_id: str) -> dict:
        async with self.db.transaction():
            await self._editable_provider(provider_id)
            if await self.db.one("SELECT 1 FROM model_config.models WHERE provider_id = ? LIMIT 1", (provider_id,)):
                raise HTTPException(409, "请先删除此提供商下的模型。")
            await self.db.execute("DELETE FROM model_config.providers WHERE id = ?", (provider_id,))
            return await self.view()

    async def _model_list_credentials(
        self, provider_id: str, *, expected: tuple[str, str | None] | None = None,
    ) -> tuple[str, str | None]:
        if provider_id == WORKSPACE_PROVIDER:
            credentials = (self.settings.base_url, self.settings.api_key)
        else:
            provider = await self._provider(provider_id)
            credentials = (provider["base_url"], provider["api_key"]) if provider is not None else None
        if expected is not None and credentials != expected:
            raise HTTPException(409, "提供商配置已更改，请重新返回模型列表。")
        if credentials is None:
            raise HTTPException(404, "提供商不存在。")
        return credentials

    @staticmethod
    async def _fetch_discovered_models(
        provider_id: str, credentials: tuple[str, str | None], *, skip_overlong_ids: bool = False,
    ) -> dict[str, str]:
        wire_ids = await fetch_model_ids(*credentials, skip_overlong_ids=skip_overlong_ids)
        return {_registry_model_id(provider_id, wire_id): wire_id for wire_id in wire_ids}

    async def _registered_model_providers(self) -> dict[str, str]:
        rows = await self.db.all("SELECT id, provider_id FROM model_config.models")
        return {row["id"]: row["provider_id"] or WORKSPACE_PROVIDER for row in rows}

    async def _discovered_model_conflicts(
        self, provider_id: str, model_id: str, *, reserve_fallback: bool = True,
    ) -> bool:
        if provider_id == WORKSPACE_PROVIDER:
            return False
        return (reserve_fallback and model_id == self.settings.model) or await self._model_is_referenced(model_id)

    async def _insert_discovered_models(
        self, provider_id: str, models: dict[str, str], registered: dict[str, str], *, reserve_fallback: bool = True,
    ) -> int:
        added = 0
        for model_id, wire_id in models.items():
            if len(model_id) > MAX_MODEL_ID_LENGTH:
                raise HTTPException(422, "服务商返回的模型 ID 超过 Nexora 支持的长度。")
            if model_id in registered:
                continue
            if await self._discovered_model_conflicts(provider_id, model_id, reserve_fallback=reserve_fallback):
                continue
            await self.db.execute(
                """INSERT INTO model_config.models (id, provider_id, model_id, reasoning)
                   VALUES (?, ?, ?, 'default')""",
                (model_id, None if provider_id == WORKSPACE_PROVIDER else provider_id, wire_id),
            )
            added += 1
        return added

    async def _discovery_result(self, returned_count: int, added_count: int) -> dict:
        return {"settings": await self.view(), "returned_count": returned_count, "added_count": added_count}

    async def discover_models(self, provider_id: str) -> dict:
        async with self.db.lock:
            credentials = await self._model_list_credentials(provider_id)
        models = await self._fetch_discovered_models(provider_id, credentials)
        async with self.db.transaction():
            await self._model_list_credentials(provider_id, expected=credentials)
            registered = await self._registered_model_providers()
            added = await self._insert_discovered_models(provider_id, models, registered, reserve_fallback=False)
            return await self._discovery_result(len(models), added)

    async def preview_models(self, provider_id: str) -> dict:
        async with self.db.lock:
            credentials = await self._model_list_credentials(provider_id)
        models = await self._fetch_discovered_models(provider_id, credentials, skip_overlong_ids=True)
        async with self.db.lock:
            await self._model_list_credentials(provider_id, expected=credentials)
            registered = await self._registered_model_providers()
            choices = []
            for model_id, wire_id in sorted(models.items()):
                if len(model_id) > MAX_MODEL_ID_LENGTH:
                    continue
                already_added = model_id in registered
                if not already_added and await self._discovered_model_conflicts(provider_id, model_id):
                    continue
                choices.append({
                    "model_id": model_id, "wire_id": wire_id, "name": wire_id, "already_added": already_added,
                })
            return {"provider_id": provider_id, "models": choices}

    @staticmethod
    def _pending_model_ids(provider_id: str, requested: list[str], registered: dict[str, str]) -> list[str]:
        prefix = "" if provider_id == WORKSPACE_PROVIDER else f"{provider_id}/"
        pending = []
        for model_id in requested:
            owner = registered.get(model_id)
            if not model_id.startswith(prefix) or (owner is not None and owner != provider_id):
                raise HTTPException(422, "所选模型不属于此提供商。")
            if owner is None:
                pending.append(model_id)
        return pending

    async def add_discovered_models(self, provider_id: str, model_ids: list[str]) -> dict:
        requested = list(dict.fromkeys(model_ids))
        async with self.db.lock:
            credentials = await self._model_list_credentials(provider_id)
            registered = await self._registered_model_providers()
            if not self._pending_model_ids(provider_id, requested, registered):
                return await self._discovery_result(len(model_ids), 0)

        models = await self._fetch_discovered_models(provider_id, credentials, skip_overlong_ids=True)
        async with self.db.transaction():
            await self._model_list_credentials(provider_id, expected=credentials)
            registered = await self._registered_model_providers()
            pending = self._pending_model_ids(provider_id, requested, registered)
            if any(model_id not in models for model_id in pending):
                raise HTTPException(422, "所选模型不在此提供商返回的模型列表中。")
            selected = {model_id: models[model_id] for model_id in pending}
            added = await self._insert_discovered_models(provider_id, selected, registered)
            return await self._discovery_result(len(model_ids), added)

    async def _model_is_referenced(self, model_id: str) -> bool:
        row = await self.db.one("""SELECT 1 FROM library_agents WHERE json_extract(configuration, '$.model') = ?1
            UNION ALL SELECT 1 FROM daily_agent_settings
                WHERE json_extract(configuration, '$.model') = ?1
            UNION ALL SELECT 1 FROM project_agents AS a JOIN projects AS p ON p.id = a.project_id
                WHERE p.deleted_at IS NULL AND json_extract(a.configuration, '$.model') = ?1
            UNION ALL SELECT 1 FROM library_drafts AS d JOIN sessions AS s ON s.id = d.session_id
                WHERE d.status = 'pending' AND s.deleted_at IS NULL AND json_extract(d.payload, '$.model') = ?1
            UNION ALL SELECT 1 FROM rooms AS r JOIN projects AS p ON p.id = r.project_id
                WHERE p.deleted_at IS NULL AND r.status != 'completed'
                AND COALESCE(json_extract(r.organizer_json, '$.configured_model'), json_extract(r.organizer_json, '$.model')) = ?1
            UNION ALL SELECT 1 FROM room_participants AS a JOIN rooms AS r ON r.id = a.room_id
                JOIN projects AS p ON p.id = r.project_id
                WHERE p.deleted_at IS NULL AND r.status != 'completed'
                AND COALESCE(json_extract(a.agent_json, '$.configured_model'), json_extract(a.agent_json, '$.model')) = ?1
            UNION ALL SELECT 1 FROM studio_jobs AS j JOIN projects AS p ON p.id = j.project_id
                WHERE p.deleted_at IS NULL AND j.status IN ('queued', 'running')
                AND COALESCE(json_extract(j.payload, '$.agent.configured_model'), json_extract(j.payload, '$.agent.model')) = ?1
            UNION ALL SELECT 1 FROM jobs AS j JOIN sessions AS s ON s.id = j.session_id
                WHERE s.deleted_at IS NULL AND j.status IN ('queued', 'running', 'paused')
                AND json_extract(j.model_selection_json, '$.model_id') = ?1
            LIMIT 1""", (model_id,))
        return row is not None

    async def _save_model(self, model_id: str, provider_id: str | None, wire_id: str, values: dict) -> None:
        await self.db.execute("""INSERT INTO model_config.models
            (id, provider_id, model_id, name, max_output_tokens, output_token_parameter,
             request_timeout_seconds, thinking_mode, reasoning)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET name = excluded.name, max_output_tokens = excluded.max_output_tokens,
            output_token_parameter = excluded.output_token_parameter,
            request_timeout_seconds = excluded.request_timeout_seconds, thinking_mode = excluded.thinking_mode,
            reasoning = excluded.reasoning""",
            (model_id, provider_id, wire_id, values.get("name"), values.get("max_output_tokens"), values.get("output_token_parameter"),
             values.get("request_timeout_seconds"), values.get("thinking_mode"), values.get("reasoning", "default")),
        )

    async def add_model(self, provider_id: str, wire_id: str, values: dict) -> dict:
        custom_provider = provider_id != WORKSPACE_PROVIDER
        model_id = _registry_model_id(provider_id, wire_id)
        if len(model_id) > MAX_MODEL_ID_LENGTH:
            raise HTTPException(422, f"提供商 ID 与模型 ID 组成的标识不能超过 {MAX_MODEL_ID_LENGTH} 个字符。")
        async with self.db.transaction():
            if custom_provider and await self._provider(provider_id) is None:
                raise HTTPException(404, "提供商不存在。")
            if model_id == self.settings.model or await self._model(model_id):
                raise HTTPException(409, "模型 ID 已存在。")
            if custom_provider and await self._model_is_referenced(model_id):
                raise HTTPException(409, "此标识已作为本地网关模型使用，请为提供商选一个不同的 ID。")
            await self._save_model(model_id, provider_id if custom_provider else None, wire_id, values)
            return await self.view()

    async def update_model(self, model_id: str, changes: dict) -> dict:
        async with self.db.transaction():
            current = await self._model(model_id)
            if current is None and model_id != self.settings.model:
                raise HTTPException(404, "模型不存在。")
            provider_id = current["provider_id"] if current else None
            wire_id = current["model_id"] if current else model_id
            await self._save_model(model_id, provider_id, wire_id, {**(current or {}), **changes})
            return await self.view()

    async def delete_model(self, model_id: str) -> dict:
        async with self.db.transaction():
            if model_id == self.settings.model or model_id == await self.default_id():
                raise HTTPException(409, "默认模型不能删除。")
            if await self._model(model_id) is None:
                raise HTTPException(404, "模型不存在。")
            if await self._model_is_referenced(model_id):
                raise HTTPException(409, "此模型仍被智能体、草稿或任务使用，请先移除引用。")
            await self.db.execute("DELETE FROM model_config.models WHERE id = ?", (model_id,))
            return await self.view()

    async def set_default(self, model_id: str | None) -> dict:
        async with self.db.transaction():
            if model_id is None or model_id == self.settings.model:
                await self.db.execute("DELETE FROM model_config.workspace_default WHERE id = 1")
            else:
                if await self._model(model_id) is None:
                    raise HTTPException(404, "模型不存在。")
                await self.db.execute("""INSERT INTO model_config.workspace_default (id, model_id) VALUES (1, ?)
                    ON CONFLICT(id) DO UPDATE SET model_id = excluded.model_id""", (model_id,))
            return await self.view()
