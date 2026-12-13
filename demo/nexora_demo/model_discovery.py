import json

from httpx2 import AsyncClient

from .library_models import MAX_MODEL_ID_LENGTH


MAX_MODEL_LIST_PAGES = 100
MAX_MODEL_LIST_PAGE_BYTES = 4 * 1024 * 1024


class ModelDiscoveryError(Exception):
    """The provider did not return a complete, usable model list."""


def _validate_model_id(value: object) -> str:
    if (
        not isinstance(value, str) or not value or len(value) > MAX_MODEL_ID_LENGTH or not value.isprintable()
        or any(part in {"", ".", ".."} for part in value.split("/"))
    ):
        raise ModelDiscoveryError("服务商返回了无效的模型 ID。")
    return value


async def fetch_model_ids(base_url: str, api_key: str | None, *, skip_overlong_ids: bool = False) -> list[str]:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    model_ids: list[str] = []
    seen_ids: set[str] = set()
    seen_cursors: set[str] = set()
    cursor = None

    try:
        async with AsyncClient(timeout=15, follow_redirects=False, trust_env=False) as client:
            for _ in range(MAX_MODEL_LIST_PAGES):
                request = client.build_request(
                    "GET", f"{base_url}/models", params={"after": cursor} if cursor else None, headers=headers,
                )
                response = await client.send(request, stream=True)
                try:
                    if response.status_code != 200:
                        raise ModelDiscoveryError(f"服务商返回 HTTP {response.status_code}，未能获取模型列表。")
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        content.extend(chunk)
                        if len(content) > MAX_MODEL_LIST_PAGE_BYTES:
                            raise ModelDiscoveryError("服务商返回的模型列表过大。")
                finally:
                    await response.aclose()

                try:
                    payload = json.loads(content)
                except (ValueError, UnicodeDecodeError) as error:
                    raise ModelDiscoveryError("服务商返回的模型列表不是有效 JSON。") from error
                if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
                    raise ModelDiscoveryError("服务商返回的模型列表格式无效。")

                for entry in payload["data"]:
                    if not isinstance(entry, dict):
                        raise ModelDiscoveryError("服务商返回的模型列表格式无效。")
                    value = entry.get("id")
                    if skip_overlong_ids and isinstance(value, str) and len(value) > MAX_MODEL_ID_LENGTH:
                        continue
                    model_id = _validate_model_id(value)
                    if model_id not in seen_ids:
                        seen_ids.add(model_id)
                        model_ids.append(model_id)

                has_more = payload.get("has_more", False)
                if not isinstance(has_more, bool):
                    raise ModelDiscoveryError("服务商返回的分页信息无效。")
                if not has_more:
                    return model_ids
                cursor = payload.get("last_id")
                if not isinstance(cursor, str) or not cursor:
                    raise ModelDiscoveryError("服务商返回了不完整的模型分页。")
                if cursor in seen_cursors:
                    raise ModelDiscoveryError("服务商返回了循环的模型分页。")
                seen_cursors.add(cursor)
    except ModelDiscoveryError:
        raise
    except Exception as error:
        raise ModelDiscoveryError("无法连接服务商获取模型列表，请检查地址、网络或稍后重试。") from error

    raise ModelDiscoveryError("服务商返回的模型分页过多，无法完整获取。")
