# -*- coding: utf-8 -*-
"""站点搜索 1500 封顶 → 按分类拆分抓全（fetch_products_by_brand）。

实测：立创搜索接口单次查询封顶 countPage=50 页 × 30 件 = 1500 件（第 51 页返回 result=null），
而 SSR 的 catalogGroup 给出各分类真实计数（如辰达半导体 29 个分类合计 3381 件）。
现在命中封顶且分类合计 > 总数时，用 catalogIdFilter 按分类拆分翻页再合并去重（实测 3354 件 / 61.6s）。
"""
import asyncio


class _FakePage:
    async def close(self):
        pass


class _FakeCtx:
    def set_default_timeout(self, t):
        pass

    async def new_page(self):
        return _FakePage()

    async def close(self):
        pass


class _FakeBrowser:
    async def new_context(self, **kw):
        return _FakeCtx()


def _make_scraper(monkeypatch):
    import backend.scraper as sm

    monkeypatch.setattr(sm, "REQUEST_DELAY_SECONDS", 0)
    s = object.__new__(sm.LCSCScraper)
    s._has_login = True
    s._storage_state = None
    s._last_search_meta = None

    async def fake_ensure():
        return _FakeBrowser()

    s._ensure_browser = fake_ensure
    return sm, s


def test_capped_query_splits_by_catalog_and_merges(monkeypatch):
    sm, s = _make_scraper(monkeypatch)
    # 把「站点单查询页数上限」调小到 2 页（60 件）方便构造：真实值是 50 页 = 1500 件
    monkeypatch.setattr(sm, "MAX_FLAT_QUERY_PAGES", 2)
    calls = []

    async def fake_api(context, brand_name, page_num, page_size=30, page=None, catalog_id=""):
        calls.append((page_num, catalog_id))
        if not catalog_id:
            # 第 1 页 SSR：命中封顶（2 页 = 60 件），分类合计 75 > 60 → 触发拆分
            s._last_search_meta = {
                "count_page": 2, "total_count": 60, "page_size": 30,
                "catalog_group": [
                    {"label": "A", "value": "526", "count": 40},
                    {"label": "B", "value": "372", "count": 35},
                ],
            }
            return [{"product_id": f"P{i}", "brand_name": "甲"} for i in range(30)], 2
        if catalog_id == "526":
            if page_num == 1:
                return [{"product_id": "A1", "brand_name": "甲"}, {"product_id": "A2", "brand_name": "甲"},
                        {"product_id": "P0", "brand_name": "甲"}], 2   # P0 与第 1 页重复
            return [{"product_id": "A3", "brand_name": "甲"}], 2
        if catalog_id == "372":
            if page_num == 1:
                return [{"product_id": "B1", "brand_name": "甲"}, {"product_id": "X9", "brand_name": "别家"}], 2  # 别家被品牌过滤
            return [{"product_id": "B2", "brand_name": "甲"}], 2
        return [], 1

    s._fetch_products_api = fake_api
    out = asyncio.run(s.fetch_products_by_brand("甲"))
    ids = [p["product_id"] for p in out]
    # 第 1 页 30 件 + A 分类 A1/A2/A3 + B 分类 B1/B2（X9 被品牌过滤、P0 去重）
    assert len(out) == 30 + 3 + 2
    assert "X9" not in ids and ids.count("P0") == 1 and "A3" in ids and "B2" in ids
    # 第 1 页 SSR 之后：按分类 526 / 372 的页 1、2 依次请求
    assert calls == [(1, ""), (1, "526"), (2, "526"), (1, "372"), (2, "372")]


def test_uncapped_query_keeps_flat_paging(monkeypatch):
    sm, s = _make_scraper(monkeypatch)
    calls = []

    async def fake_api(context, brand_name, page_num, page_size=30, page=None, catalog_id=""):
        calls.append((page_num, catalog_id))
        if page_num == 1:
            s._last_search_meta = {"count_page": 3, "total_count": 75, "page_size": 30,
                                   "catalog_group": [{"value": "1", "count": 40}, {"value": "2", "count": 35}]}
            return [{"product_id": "P1", "brand_name": "甲"}], 3
        if page_num == 2:
            return [{"product_id": "P2", "brand_name": "甲"}], 3
        return [{"product_id": "P3", "brand_name": "甲"}], 3

    s._fetch_products_api = fake_api
    out = asyncio.run(s.fetch_products_by_brand("甲"))
    assert [p["product_id"] for p in out] == ["P1", "P2", "P3"]
    # 没命中封顶 → 平铺翻页，不带 catalogIdFilter
    assert calls == [(1, ""), (2, ""), (3, "")]