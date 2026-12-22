import hashlib
import json
from typing import Any

from app.core.redis import redis_client


def make_search_cache_key(query: str, limit: int, similarity_threshold: float | None = None) -> str:
    query = query.strip().lower()
    payload = json.dumps({"query": query, "limit": limit, "similarity_threshold": similarity_threshold}, sort_keys=True)
    digest = hashlib.sha256(payload.encode()).hexdigest()[:16]
    return f"cache:search:{digest}"

async def get_cached_json(key: str) -> Any | None:
    data = await redis_client.get(key)
    if data is not None:
        return json.loads(data)
    else:
        return None

async def set_cached_json(key: str, value: Any, ttl_seconds: int = 300) -> None:
    await redis_client.set(key, json.dumps(value), ex=ttl_seconds)

async def invalidate_search_cache() -> None:
    async for key in redis_client.scan_iter("cache:search:*"):
        await redis_client.delete(key)