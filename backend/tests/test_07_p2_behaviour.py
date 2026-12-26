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

    # 内存缓存过期（> BRAND_TYPES_TTL）：不发起任何网络采样；磁盘/挑货缓存都没有 → 空列表 + ready=true
    main._brand_types_cache["built_at"] = time.time() - main.BRAND_TYPES_TTL - 1

    async def boom(brand_name):
        raise AssertionError("不在 /api/brands/types 里发起网络采样（首次打开只拉品牌列表）")

    monkeypatch.setattr(main.scraper, "fetch_brand_types", boom)
    r2 = client.get("/api/brands/types").json()
    assert r2["ready"] is True and r2["brands"] == []

    # 挑货缓存里有商品 → 由缓存派生类型分布（零网络）
    main.backend.pick.save_brand("lcsc_101", {
        "brand_name": "甲", "cached_at": time.time(), "count": 3, "moq_attempted": [],
        "products": [{"product_id": "P1", "product_type": "电阻", "price": 1.0, "stock": 1},
                     {"product_id": "P2", "product_type": "电阻", "price": 2.0, "stock": 1},
                     {"product_id": "P3", "product_type": "电容", "price": 3.0, "stock": 1}],
    })
    r3 = client.get("/api/brands/types").json()
    assert r3["ready"] is True
    types = r3["brands"][0]["types"]
    assert types[0] == {"type": "电阻", "count": 2}
    assert {"type": "电容", "count": 1} in types


def test_recommended_is_cache_only_and_derived_from_pick(client, iso, monkeypatch):
    """品牌推荐不再逐品牌采样：没有挑货缓存 → 空 + 提示（60s 内存缓存）；有挑货缓存 → 由缓存派生。"""
    from backend.cache import cache

    _seed_brands()

    async def boom(*a, **k):
        raise AssertionError("不应为了推荐去逐品牌采样商品")

    monkeypatch.setattr(main.scraper, "fetch_brand_metrics", boom)
    r1 = client.get("/api/brands/recommended").json()
    r2 = client.get("/api/brands/recommended").json()
    assert r1["recommended"] == [] and r1.get("error")
    assert r1 == r2  # 空结果短缓存，第二次直接命中

    cache.delete("brands_recommended")
    _seed_brands()
    main.backend.pick.save_brand("lcsc_101", {
        "brand_name": "甲", "cached_at": time.time(), "count": 2, "moq_attempted": [],
        "products": [
            {"product_id": "P1", "product_type": "电阻", "price": 1.0, "stock": 10, "recent_sales": 5, "datasheet_url": "u"},
            {"product_id": "P2", "product_type": "电容", "price": 2.0, "stock": 20, "recent_sales": 7},
        ],
    })
    r3 = client.get("/api/brands/recommended").json()
    assert r3["source"] == "pick_cache"
    top = r3["recommended"][0]
    assert top["brand_id"] == "lcsc_101" and top["score"] > 0
    assert top["metrics"]["sample_count"] == 2 and top["metrics"]["total_stock"] == 30
    assert r3["total_analyzed"] == 1
    assert client.get("/api/brands/recommended").json() == r3  # 第二次命中内存缓存


def test_lifespan_shutdown_closes_own_scraper(iso, monkeypatch):
    closed = {"n": 0}

    async def fake_close():
        closed["n"] += 1

    monkeypatch.setattr(main.scraper, "close", fake_close)
    with TestClient(main.app, base_url="http://127.0.0.1:8000") as c:
        assert c.get("/api/health").status_code == 200
        assert closed["n"] == 0
    assert closed["n"] == 1
