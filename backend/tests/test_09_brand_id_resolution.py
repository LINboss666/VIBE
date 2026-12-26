"""品牌接口的 brand_id 解析（全流程实测发现的回归）。

实测现象：服务刚启动（或 /api/brands 的 30 分钟内存 TTL 过期）时直接请求
GET /api/brands/{brand_id}/products，原逻辑取不到品牌列表就把 brand_id（如 lcsc_164）当关键词去搜索，
爬回 50 页无关商品、全部被品牌归属过滤 → 1500 件全剔除 → 503；/detail 则直接 404 Brand not found。
修复：_resolve_brand() 在内存没有品牌列表时先拉一次 /api/brands；解析不到 brand_id 直接 404，绝不再拿 id 当关键词。
"""
import pytest


@pytest.fixture()
def fake_brand(monkeypatch):
    import backend.main as main

    brands = [{"brand_id": "lcsc_164", "brand_name": "辰达半导体", "coupons": []}]
    calls = {"brands": 0, "keywords": []}

    async def fake_fetch_brands():
        calls["brands"] += 1
        return brands

    async def fake_products(brand_name):
        calls["keywords"].append(brand_name)
        return [{"product_id": "C1", "product_name": "SS14", "product_type": "肖特基二极管",
                 "price": 0.12, "stock": 100}]

    monkeypatch.setattr(main.scraper, "fetch_brands", fake_fetch_brands)
    monkeypatch.setattr(main, "_fetch_and_enhance_brand_products", fake_products)
    return calls


def test_products_resolves_brand_id_when_brands_cache_is_cold(client, iso, fake_brand):
    r = client.get("/api/brands/lcsc_164/products", params={"page": 1, "page_size": 5})
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["brand_name"] == "辰达半导体" and j["total"] == 1
    # 关键词用的是品牌名，不是 brand_id
    assert fake_brand["keywords"] == ["辰达半导体"]
    assert fake_brand["brands"] == 1


def test_detail_resolves_brand_when_brands_cache_is_cold(client, iso, fake_brand):
    r = client.get("/api/brands/lcsc_164/detail")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["brand"]["brand_name"] == "辰达半导体" and j["product_count"] == 1
    assert fake_brand["keywords"] == ["辰达半导体"]


def test_unknown_brand_id_returns_404_without_crawling(client, iso, fake_brand):
    r = client.get("/api/brands/no-such-id/products")
    assert r.status_code == 404
    assert "未知品牌 ID" in r.json()["detail"]
    r2 = client.get("/api/brands/no-such-id/detail")
    assert r2.status_code == 404
    # 两次都没有拿 no-such-id 去当关键词爬商品
    assert fake_brand["keywords"] == []


def test_brand_list_unavailable_maps_to_503(client, iso, monkeypatch):
    import backend.main as main

    async def boom():
        raise RuntimeError("network down")

    monkeypatch.setattr(main.scraper, "fetch_brands", boom)
    r = client.get("/api/brands/lcsc_164/products")
    assert r.status_code == 503
    assert "品牌列表暂不可用" in r.json()["detail"]
