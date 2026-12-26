# -*- coding: utf-8 -*-
"""08 导出语义：默认排序/空对象/无请求体 = 全量；真实筛选 = 全部匹配页（不重不漏）。"""
import time

import pytest

import backend.main as main
import backend.pick as pick
import backend.search as search
from backend.cache import cache


def _prod(i, brand, ptype="贴片电容(MLCC)", name=None):
    return {"product_id": f"C{i:05d}", "product_name": name or f"CL10B104KB8NNNC-{i}", "product_type": ptype,
            "brand_name": brand, "price": 0.01, "stock": 100, "moq": 1, "product_url": ""}


@pytest.fixture()
def seeded(iso, monkeypatch):
    a = [_prod(i, "甲") for i in range(450)]                 # 450 条全部匹配"电容"（> 单页 200，需翻 3 页）
    b = [_prod(1000 + i, "乙", ptype="稳压二极管", name=f"BZT52-{i}") for i in range(30)]
    data = {"built_at": time.time(), "brands": {
        "lcsc_1": {"brand_name": "甲", "cached_at": time.time(), "products": a},
        "lcsc_2": {"brand_name": "乙", "cached_at": time.time(), "products": b},
    }, "failed": {}}
    pick.save_cache(data)
    search.invalidate_index()

    async def _no_network_coupons():
        return {"coupons": [], "partitions": [], "total_count": 0, "sample_partition": {}, "pages_scanned": 0, "source": "error"}

    monkeypatch.setattr(main.scraper, "fetch_coupons", _no_network_coupons)
    cache.set("coupons_all", {"coupons": []}, ttl=10)   # 有缓存键但不含券 → _ensure_coupon_map 会走上面的假爬取
    return data


def _md_ids(main_mod, filename):
    md = (main_mod._EXPORT_DIR / filename).read_text(encoding="utf-8")
    return [ln.split(" · ")[0][4:] for ln in md.splitlines() if ln.startswith("### ")]


def test_no_body_empty_object_and_default_sort_all_mean_full_export(client, seeded):
    for kwargs in ({}, {"json": {}}, {"json": {"sort": "relevance"}}):
        r = client.post("/api/export/markdown", **kwargs)
        assert r.status_code == 200, r.text
        j = r.json()
        assert j["scope"] == "full", (kwargs, j)
        assert j["count"] == 480
        ids = _md_ids(main, j["filename"])
        assert len(ids) == 480 and len(set(ids)) == 480
        assert "C00000" in ids and "C00449" in ids and "C01000" in ids


def test_filtered_export_covers_all_matching_pages_without_duplicates(client, seeded):
    r = client.post("/api/export/markdown", json={"q": "电容", "sort": "relevance"})
    assert r.status_code == 200
    j = r.json()
    assert j["scope"] == "filtered" and j["count"] == 450
    assert j["filters"] == {"q": "电容"}            # 默认排序不算筛选条件
    ids = _md_ids(main, j["filename"])
    assert len(ids) == 450 and len(set(ids)) == 450  # 全部匹配页、无重复
    assert set(ids) == {f"C{i:05d}" for i in range(450)}


def test_filtered_export_by_brand_and_category(client, seeded):
    j = client.post("/api/export/markdown", json={"brand": "乙"}).json()
    assert j["scope"] == "filtered" and j["count"] == 30
    ids = _md_ids(main, j["filename"])
    assert all(i.startswith("C01") for i in ids)
    # 筛选条件不可解析为数值时（价格区间文本）保持 200/422 明确行为：这里用正常区间验证
    j2 = client.post("/api/export/markdown", json={"price_max": "0.05"}).json()
    assert j2["scope"] == "filtered" and j2["count"] == 480


def test_export_download_is_confined_to_export_dir(client, iso, seeded):
    j = client.post("/api/export/markdown").json()
    assert client.get(j["download_url"]).status_code == 200
    for bad in ("/api/export/download/..%2f..%2fpick_cache.json", "/api/export/download/..%2fcookies.json"):
        r = client.get(bad)
        assert r.status_code == 404, bad
