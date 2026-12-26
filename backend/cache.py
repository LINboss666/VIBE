"""内存缓存管理器，支持 TTL 过期"""
import time
from typing import Any


class CacheManager:
    def __init__(self, ttl: int = 300):
        self._cache: dict[str, tuple[Any, float]] = {}
        self._ttl = ttl

    def get(self, key: str) -> Any | None:
        if key not in self._cache:
            return None
        data, expire_at = self._cache[key]
        if time.time() > expire_at:
            del self._cache[key]
            return None
        return data

    def set(self, key: str, value: Any, ttl: int | None = None) -> None:
        expire_at = time.time() + (ttl if ttl is not None else self._ttl)
        self._cache[key] = (value, expire_at)

    def delete(self, key: str) -> None:
        """删除单个 key（写路径更新了底层数据后，用它让旧缓存立刻失效）。"""
        self._cache.pop(key, None)

    def clear(self) -> None:
        self._cache.clear()

    def keys(self) -> list[str]:
        return [
            k for k, (_, exp) in self._cache.items()
            if time.time() <= exp
        ]


cache = CacheManager(ttl=300)
