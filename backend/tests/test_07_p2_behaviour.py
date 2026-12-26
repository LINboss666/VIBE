# -*- coding: utf-8 -*-
"""10（及 09 的索引复用）：后台任务负面缓存、品牌类型缓存 TTL/对齐、退出时只关闭自己的资源。"""
import asyncio
import time

from fastapi.testclient import TestClient

import backend.main as main
from backend.cache import cache


def _seed_brands():
    cache.set("brands", {"brands": [{"brand_id": "lcsc_101", "brand_name": "甲"}], "last_updated": ""}, ttl=1800)


def test_brand_types_memory_cache_ttl_and_id_realignment(client, iso, monkeypatch):
    _seed_brands()
    # 内存缓存未过期：命中，并把旧 brand_0 对齐到当前品牌 id
    main._brand_types_cache = {"built_at": time.time(), "brands": [
        {"brand_id": "brand_0", "brand_name": "甲", "types": [{"type": "电容", "count": 2}]}]}
    r = client.get("/api/brands/types").json()
    assert r["ready"] is True
    assert r["brands"] == [{"brand_id": "lcsc_101", "brand_name": "甲", "types": [{"type": "电容", "count": 2}]}]

    # 内存缓存过期（> BRAND_TYPES_TTL）：不再直接返回旧内容
    main._brand_types_cache["built_at"] = time.time() - main.BRAND_TYPES_TTL - 1

    async def fake_types(brand_name):
        return [{"type": "电阻", "count": 1}]

    monkeypatch.setattr(main.scraper, "fetch_brand_types", fake_types)
    r2 = client.get("/api/brands/types").json()
    assert r2["ready"] is False          # 过期后需重新采样（本次启动后台任务）
    r3 = client.get("/api/brands/types").json()  # 后台任务已完成 → 新数据
    assert r3["ready"] is True and r3["brands"][0]["types"] == [{"type": "电阻", "count": 1}]


def test_recommended_negative_cache_and_success_cache(client, iso, monkeypatch):
    _seed_brands()
    calls = {"n": 0}

    async def fake_empty(scraper, brands):
        calls["n"] += 1
        return {"recommended": [], "total_analyzed": 0}

    monkeypatch.setattr(main, "build_brand_analysis", fake_empty)
    r1 = client.get("/api/brands/recommended").json()
    r2 = client.get("/api/brands/recommended").json()
    assert calls["n"] == 1                      # 60s 负面缓存内不重复跑全量分析
    assert r1.get("error") and r1 == r2

    async def fake_ok(scraper, brands):
        calls["n"] += 1
        return {"recommended": [{"brand_id": "lcsc_101", "brand_name": "甲", "score": 90}], "total_analyzed": 1}

    monkeypatch.setattr(main, "build_brand_analysis", fake_ok)
    main._rec_fail.update(ts=0.0, payload=None)  # 模拟负面缓存已过期
    r3 = client.get("/api/brands/recommended").json()
    assert r3["recommended"][0]["brand_id"] == "lcsc_101"
    assert calls["n"] == 2
    r4 = client.get("/api/brands/recommended").json()
    assert calls["n"] == 2 and r4["recommended"][0]["brand_id"] == "lcsc_101"  # 第二次命中缓存


def test_lifespan_shutdown_closes_own_scraper(iso, monkeypatch):
    closed = {"n": 0}

    async def fake_close():
        closed["n"] += 1

    monkeypatch.setattr(main.scraper, "close", fake_close)
    with TestClient(main.app, base_url="http://127.0.0.1:8000") as c:
        assert c.get("/api/health").status_code == 200
        assert closed["n"] == 0
    assert closed["n"] == 1
