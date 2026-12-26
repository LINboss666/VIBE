# -*- coding: utf-8 -*-
"""缓存优先 / 不预爬商品 / 更新商品(增量+只增强新增) / 点开商品单独爬详情。

需求（用户）：
- 首次打开只爬品牌列表，不爬品牌内部商品；全量爬取只在「挑货」；
- 点开某个品牌（无缓存时）才单独爬该品牌；有缓存默认先用缓存；
- 「更新商品」= 重爬商品列表并与缓存比对新增/消失，已有商品不做 MOQ 增强，只有新增商品才增强 MOQ；
- 点开某个商品才单独爬该商品详情（真实 MOQ）。
"""
import time

import pytest

BRAND = {"brand_id": "lcsc_164", "brand_name": "辰达半导体", "coupons": []}


def _seed_brand():
    from backend.cache import cache

    cache.set("brands", {"brands": [BRAND], "last_updated": "x"}, ttl=1800)


def _prod(pid, nid, moq=1, encap=0, tiers=None, ptype="肖特基二极管"):
    p = {"product_id": pid, "numeric_id": nid, "product_name": "P-" + pid, "product_type": ptype,
         "price": 0.5, "stock": 100, "moq": moq}
    if encap:
        p["encapsulation_number"] = encap
    if tiers:
        p["price_tiers"] = tiers
    return p


@pytest.fixture()
def no_crawl(monkeypatch):
    """任何商品级爬取都直接报错（用来证明某接口没有触发爬取）。"""
    import backend.main as main

    async def boom(*a, **k):
        raise AssertionError("不应触发商品爬取")

    monkeypatch.setattr(main.scraper, "fetch_products_by_brand", boom)
    monkeypatch.setattr(main.scraper, "fetch_brand_types", boom)
    monkeypatch.setattr(main.scraper, "fetch_brand_metrics", boom)
    monkeypatch.setattr(main.scraper, "enhance_products_moq", boom)
    monkeypatch.setattr(main.scraper, "fetch_brands", boom)
    return boom


def test_first_open_endpoints_never_crawl_products(client, iso, no_crawl):
    _seed_brand()
    assert client.get("/api/brands").status_code == 200
    r_types = client.get("/api/brands/types").json()
    r_rec = client.get("/api/brands/recommended").json()
    assert r_types["ready"] is True and r_types["brands"] == []
    assert r_rec["recommended"] == [] and r_rec.get("error")


def test_products_served_from_pick_cache_without_crawl(client, iso, no_crawl):
    import backend.main as main

    _seed_brand()
    main.backend.pick.save_brand("lcsc_164", {
        "brand_name": "辰达半导体", "cached_at": 123.0, "count": 2, "moq_attempted": [],
        "products": [_prod("C1", "n1"), _prod("C2", "n2")],
    })
    r = client.get("/api/brands/lcsc_164/products", params={"page": 1, "page_size": 50})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["total"] == 2 and j["from_cache"] is True and j["source"] == "pick"
    assert j["cached_at"] == 123.0


def test_products_served_from_memory_cache(client, iso, no_crawl):
    from backend.cache import cache

    _seed_brand()
    cache.set("products_lcsc_164", {"products": [_prod("C1", "n1")], "brand_id": "lcsc_164",
                                    "brand_name": "辰达半导体", "last_updated": "x", "cached_at": 5.0}, ttl=1800)
    j = client.get("/api/brands/lcsc_164/products").json()
    assert j["total"] == 1 and j["from_cache"] is True and j["source"] == "memory"


def test_refresh_enhances_only_new_products_and_keeps_old_moq(client, iso, monkeypatch):
    import backend.main as main

    _seed_brand()
    # 旧缓存：C1 的 MOQ 已被修正为 5（numeric n1 已尝试过详情页）；C2 普通
    main.backend.pick.save_brand("lcsc_164", {
        "brand_name": "辰达半导体", "cached_at": 111.0, "count": 2, "moq_attempted": ["n1"],
        "products": [_prod("C1", "n1", moq=5), _prod("C2", "n2")],
    })
    fresh = [
        _prod("C1", "n1", moq=1),                          # 搜索值 moq=1（应保留旧值 5）
        _prod("C2", "n2", moq=1),                          # 老商品
        _prod("C3", "n3", moq=1, encap=1000),              # 新增且存疑（整盘 1000）
    ]

    async def fake_fetch(brand_name):
        assert brand_name == "辰达半导体"
        return fresh

    enhance_calls = []

    async def fake_enhance(products, *a, **k):
        enhance_calls.append([p["product_id"] for p in products])
        for p in products:
            if p["product_id"] == "C3":
                p["moq"] = 30
                p["min_buy_number"] = 30
        return 1, 0

    monkeypatch.setattr(main.scraper, "fetch_products_by_brand", fake_fetch)
    monkeypatch.setattr(main.scraper, "enhance_products_moq", fake_enhance)

    r = client.post("/api/brands/lcsc_164/products/refresh")
    assert r.status_code == 200, r.text
    j = r.json()
    rf = j["refresh"]
    assert rf["old_total"] == 2 and rf["new_total"] == 3
    assert rf["added_count"] == 1 and rf["added"] == ["C3"]
    assert rf["removed_count"] == 0 and rf["removed"] == []
    assert rf["enhanced_count"] == 1 and rf["blocked"] == 0
    assert j["source"] == "refresh" and j["from_cache"] is False

    # 只有新增商品进了 MOQ 增强；老商品一个都没进
    assert enhance_calls == [["C3"]]
    by_id = {p["product_id"]: p for p in j["products"]}
    assert by_id["C1"]["moq"] == 5      # 旧的已修正 MOQ 被保留（重爬不打回 1）
    assert by_id["C2"]["moq"] == 1
    assert by_id["C3"]["moq"] == 30     # 新增商品做了增强

    # 缓存已更新：挑货缓存 + 内存缓存
    entry = main.backend.pick.load_cache()["brands"]["lcsc_164"]
    assert entry["count"] == 3 and entry["cached_at"] > 111.0
    assert set(entry["moq_attempted"]) == {"n1", "n3"}
    assert {p["product_id"]: p["moq"] for p in entry["products"]} == {"C1": 5, "C2": 1, "C3": 30}
    assert main.cache.get("products_lcsc_164")["products"][0]["product_id"] == "C1"

    # 刷新后再 GET → 直接读内存缓存，不再爬
    async def boom(*a, **k):
        raise AssertionError("刷新后应命中缓存")

    monkeypatch.setattr(main.scraper, "fetch_products_by_brand", boom)
    j2 = client.get("/api/brands/lcsc_164/products").json()
    assert j2["total"] == 3 and j2["from_cache"] is True


def test_refresh_reports_removed_products_without_enhancing(client, iso, monkeypatch):
    import backend.main as main

    _seed_brand()
    main.backend.pick.save_brand("lcsc_164", {
        "brand_name": "辰达半导体", "cached_at": 111.0, "count": 3, "moq_attempted": [],
        "products": [_prod("C1", "n1"), _prod("C2", "n2"), _prod("C3", "n3")],
    })
    fresh = [_prod("C1", "n1", moq=2), _prod("C3", "n3")]

    async def fake_fetch(brand_name):
        return fresh

    async def boom_enhance(*a, **k):
        raise AssertionError("没有新增商品时不应做 MOQ 增强")

    monkeypatch.setattr(main.scraper, "fetch_products_by_brand", fake_fetch)
    monkeypatch.setattr(main.scraper, "enhance_products_moq", boom_enhance)
    j = client.post("/api/brands/lcsc_164/products/refresh").json()
    rf = j["refresh"]
    assert rf["added_count"] == 0 and rf["removed_count"] == 1 and rf["removed"] == ["C2"]
    assert rf["new_total"] == 2 and rf["enhanced_count"] == 0
    assert [p["product_id"] for p in j["products"]] == ["C1", "C3"]


def test_refresh_first_time_brand_treats_all_as_new(client, iso, monkeypatch):
    import backend.main as main

    _seed_brand()
    fresh = [_prod("C1", "n1"), _prod("C2", "n2", encap=500)]

    async def fake_fetch(brand_name):
        return fresh

    calls = []

    async def fake_enhance(products, *a, **k):
        calls.append([p["product_id"] for p in products])
        return 0, 0

    monkeypatch.setattr(main.scraper, "fetch_products_by_brand", fake_fetch)
    monkeypatch.setattr(main.scraper, "enhance_products_moq", fake_enhance)
    j = client.post("/api/brands/lcsc_164/products/refresh").json()
    rf = j["refresh"]
    assert rf["old_total"] == 0 and rf["new_total"] == 2 and rf["added_count"] == 2
    assert calls == [["C1", "C2"]]


def test_single_product_detail_refresh_updates_moq(client, iso, monkeypatch):
    import backend.main as main

    _seed_brand()
    main.backend.pick.save_brand("lcsc_164", {
        "brand_name": "辰达半导体", "cached_at": 111.0, "count": 2, "moq_attempted": [],
        "products": [_prod("C1", "n1", moq=1), _prod("C2", "n2", moq=1)],
    })
    asked = []

    async def fake_detail(ids, concurrency=6, **k):
        asked.append(list(ids))
        return {"n1": 25}, 0

    monkeypatch.setattr(main.scraper, "fetch_detail_moqs", fake_detail)
    r = client.post("/api/products/C1/detail-refresh")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["before"] == 1 and j["moq"] == 25 and j["changed"] is True and j["brand_id"] == "lcsc_164"
    assert asked == [["n1"]]  # 只请求了这一个商品的详情页

    entry = main.backend.pick.load_cache()["brands"]["lcsc_164"]
    by_id = {p["product_id"]: p for p in entry["products"]}
    assert by_id["C1"]["moq"] == 25 and by_id["C2"]["moq"] == 1
    assert "n1" in entry["moq_attempted"]

    # 再点一次：缓存里的 MOQ 已经是 25 → before=25，没有变化
    j2 = client.post("/api/products/C1/detail-refresh").json()
    assert j2["before"] == 25 and j2["changed"] is False and j2["moq"] == 25

    # 不存在的商品 → 404
    assert client.post("/api/products/NOPE/detail-refresh").status_code == 404