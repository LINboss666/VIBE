"""后端回归测试公共夹具（pytest）。

隔离原则：
- 所有落盘路径（挑货缓存、配置、导出目录、Cookie 文件、品牌类型缓存）都指向 tmp_path；
- 不访问网络、不启动真实浏览器、不读写/不覆盖用户的 cookies.json；
- 每个用例前清空内存缓存与搜索索引，保证互不影响。
"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _reset_runtime():
    import asyncio

    import backend.cache as cache_mod
    import backend.main as main
    import backend.pick as pick
    import backend.search as search

    cache_mod.cache.clear()
    pick._MEM.update(data=None, ts=0.0)
    pick._CONFIG_MEM.update(days=None, ts=0.0)
    search.invalidate_index()
    main._brand_types_cache = None
    main._brand_types_task = None
    main._brand_types_progress = None
    main._rec_fail.update(ts=0.0, payload=None)
    main._PICK_TASK.clear()
    main._COOKIE_TASKS.clear()
    # 并发信号量绑定首次等待时的事件循环；每个用例/客户端都是新 loop，这里重置为未绑定状态
    main._CALC_SEMAPHORE = asyncio.Semaphore(2)


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    """把后端各模块的磁盘路径全部重定向到 tmp_path（不触碰真实数据）。"""
    import backend.cookies as cookies
    import backend.main as main
    import backend.pick as pick

    monkeypatch.setattr(pick, "PICK_CACHE_FILE", tmp_path / "pick_cache.json")
    monkeypatch.setattr(pick, "PICK_DIR", tmp_path / "pick")
    monkeypatch.setattr(pick, "PICK_META_FILE", tmp_path / "pick" / "meta.json")
    monkeypatch.setattr(pick, "PICK_CONFIG_FILE", tmp_path / "pick_config.json")
    monkeypatch.setattr(cookies, "DEFAULT_COOKIE_FILE", tmp_path / "cookies.json")
    monkeypatch.setattr(main, "_EXPORT_DIR", tmp_path / "exports")
    monkeypatch.setattr(main, "_DATA_DIR", tmp_path)
    monkeypatch.setattr(main, "BRAND_TYPES_CACHE_FILE", tmp_path / "brand_types.json")
    _reset_runtime()
    yield tmp_path
    _reset_runtime()


@pytest.fixture()
def client(iso):
    """同源访问的 TestClient（Host=127.0.0.1:8000）。"""
    from fastapi.testclient import TestClient

    import backend.main as main

    with TestClient(main.app, base_url="http://127.0.0.1:8000") as c:
        yield c


def seed_brands():
    """往内存缓存里放 2 个品牌（含真实券结构：多张券、门槛/减免/范围）。"""
    from backend.cache import cache

    brands = [
        {
            "brand_id": "lcsc_101", "brand_id_source": "lcsc", "brand_name": "甲",
            "coupon_amount": 30, "coupon_threshold": 50, "coupon_count": 4,
            "coupons": [
                {"coupon_id": "cp1", "coupon_name": "满20减15", "amount": 15.0, "threshold": 20.0,
                 "brand_name": "甲", "brand_names_raw": "甲", "brand_ids": "101",
                 "catalog_names": "", "catalog_ids": "", "target_url": "", "scope": "brand"},
                {"coupon_id": "cp2", "coupon_name": "满50减30", "amount": 30.0, "threshold": 50.0,
                 "brand_name": "甲", "brand_names_raw": "甲", "brand_ids": "101",
                 "catalog_names": "", "catalog_ids": "", "target_url": "", "scope": "brand"},
                # 限品类的券：仅“贴片电容”类目可用（catalog_names 按名称包含匹配）
                {"coupon_id": "cp4", "coupon_name": "满20减10（限贴片电容）", "amount": 10.0, "threshold": 20.0,
                 "brand_name": "甲", "brand_names_raw": "甲", "brand_ids": "101",
                 "catalog_names": "贴片电容", "catalog_ids": "", "target_url": "", "scope": "brand+catalog"},
                # 限品类的券：按品类编码 catalog_ids 精确匹配
                {"coupon_id": "cp5", "coupon_name": "满20减10（限编码5）", "amount": 10.0, "threshold": 20.0,
                 "brand_name": "甲", "brand_names_raw": "甲", "brand_ids": "101",
                 "catalog_names": "", "catalog_ids": "5", "target_url": "", "scope": "brand+catalog"},
            ],
        },
        {
            "brand_id": "lcsc_202", "brand_id_source": "lcsc", "brand_name": "乙",
            "coupon_amount": 5, "coupon_threshold": 10, "coupon_count": 1,
            "coupons": [
                {"coupon_id": "cp3", "coupon_name": "满10减5", "amount": 5.0, "threshold": 10.0,
                 "brand_name": "乙", "brand_names_raw": "乙", "brand_ids": "202",
                 "catalog_names": "", "catalog_ids": "", "target_url": "", "scope": "brand"},
            ],
        },
    ]
    cache.set("brands", {"brands": brands, "last_updated": "2026-12-26T00:00:00+08:00"}, ttl=1800)
    return brands
