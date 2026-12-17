from typing import Annotated, Self
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import AfterValidator, BaseModel, ConfigDict, SecretStr, StringConstraints, model_validator

from .gateway import OutputTokenParameter
from .library_models import MAX_MODEL_ID_LENGTH, AgentModelOptions, Name, Reasoning
from .model_discovery import ModelDiscoveryError
from .model_registry import ModelRegistry


def api_base_url(value: str) -> str:
    try:
        url = urlsplit(value)
        if (
            url.scheme in {"http", "https"} and url.hostname and url.port != 0 and url.username is None
            and url.password is None and not any(ch in value for ch in "?#\\")
            and not any(ch.isspace() or not ch.isprintable() for ch in value)
        ):
            return value.rstrip("/")
    except ValueError:
        pass
    raise ValueError("请输入有效的 HTTP 或 HTTPS API 根地址。地址不能包含凭据、查询参数或片段。")


def provider_key(value: SecretStr) -> SecretStr | None:
    key = value.get_secret_value().strip()
    if not key:
        return None
    if len(key) > 4096 or not key.isascii() or not key.isprintable():
        raise ValueError("API Key 含有不支持的字符或长度超过限制。")
    return SecretStr(key)


def wire_model_id(value: str) -> str:
    if any(part in {"", ".", ".."} for part in value.split("/")) or not value.isprintable():
        raise ValueError("请输入有效的模型 ID。")
    return value


ProviderId = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
BaseURL = Annotated[str, StringConstraints(strip_whitespace=True, max_length=2048), AfterValidator(api_base_url)]
APIKey = Annotated[SecretStr, AfterValidator(provider_key)]
WireModelId = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_MODEL_ID_LENGTH),
    AfterValidator(wire_model_id),
]


class UpdateProvider(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    base_url: BaseURL | None = None
    api_key: APIKey | None = None

    @model_validator(mode="after")
    def check_required_fields(self) -> Self:
        if any(getattr(self, key) is None for key in {"name", "base_url"} & self.model_fields_set):
            raise ValueError("提供商名称和 API 根地址不能为空。")
        return self


class CreateProvider(UpdateProvider):
    id: ProviderId
    name: Name
    base_url: BaseURL


class UpdateModel(AgentModelOptions):
    model_config = ConfigDict(extra="forbid")
    name: Name | None = None
    reasoning: Reasoning = "default"
    output_token_parameter: OutputTokenParameter | None = None


class CreateModel(UpdateModel):
    provider_id: ProviderId
    model_id: WireModelId


class AddProviderModels(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_ids: list[Annotated[str, StringConstraints(min_length=1, max_length=MAX_MODEL_ID_LENGTH)]]


class DefaultModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model_id: WireModelId | None


class ModelSettingsRoute(APIRoute):
    def get_route_handler(self):
        handler = super().get_route_handler()

        async def route(request: Request):
            try:
                return await handler(request)
            except ModelDiscoveryError as error:
                raise HTTPException(status_code=502, detail=str(error)) from error
            except RequestValidationError as error:
                # Validation errors can contain the original request body, including a malformed key.
                detail = [
                    {key: item[key] for key in ("loc", "msg", "type")}
                    for item in error.errors()
                ]
                return JSONResponse({"detail": detail}, status_code=422)

        return route


def model_registry(request: Request) -> ModelRegistry:
    return request.app.state.model_registry


Registry = Annotated[ModelRegistry, Depends(model_registry)]
router = APIRouter(prefix="/api/settings", route_class=ModelSettingsRoute)


@router.get("/models")
async def settings_view(registry: Registry):
    async with registry.db.lock:
        return await registry.view()


@router.post("/providers", status_code=201)
async def create_provider(data: CreateProvider, registry: Registry):
    return await registry.add_provider(data.id, data.name, data.base_url, data.api_key)


@router.patch("/providers/{provider_id}")
async def update_provider(provider_id: str, data: UpdateProvider, registry: Registry):
    return await registry.update_provider(provider_id, data.model_dump(exclude_unset=True))


@router.post("/providers/{provider_id}/models")
async def discover_provider_models(provider_id: str, registry: Registry):
    return await registry.discover_models(provider_id)


@router.post("/providers/{provider_id}/models/preview")
async def preview_provider_models(provider_id: str, registry: Registry):
    return await registry.preview_models(provider_id)


@router.post("/providers/{provider_id}/models/add")
async def add_provider_models(provider_id: str, data: AddProviderModels, registry: Registry):
    return await registry.add_discovered_models(provider_id, data.model_ids)


@router.delete("/providers/{provider_id}")
async def delete_provider(provider_id: str, registry: Registry):
    return await registry.delete_provider(provider_id)


@router.post("/models", status_code=201)
async def create_model(data: CreateModel, registry: Registry):
    return await registry.add_model(data.provider_id, data.model_id, data.model_dump(exclude={"provider_id", "model_id"}))


@router.patch("/models/{model_id:path}")
async def update_model(model_id: str, data: UpdateModel, registry: Registry):
    return await registry.update_model(model_id, data.model_dump(exclude_unset=True))


@router.delete("/models/{model_id:path}")
async def delete_model(model_id: str, registry: Registry):
    return await registry.delete_model(model_id)


@router.put("/default-model")
async def set_default(data: DefaultModel, registry: Registry):
    return await registry.set_default(data.model_id)
