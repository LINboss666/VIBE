# -*- coding: utf-8 -*-
"""03 稳定品牌标识：不随排序变化、券保留多张、旧缓存迁移/备份/丢弃不可核对条目。"""
import json
import time

from backend.scraper import (
    BRAND_ID_SCHEME,
    LCSCScraper,
    name_hash_brand_id,
    normalize_brand_name,
    parse_brand_ids,
    stable_brand_id,
)

_sc = LCSCScraper.__new__(LCSCScraper)  # 不触发 cookies 加载/浏览器，仅复用解析方法


def _coupon(cid, name, amount, threshold, brand_names, brand_ids="", catalog_names=""):
    return {
        "couponId": cid, "couponName": name, "couponAmount": amount, "minOrderMoney": threshold,
        "brandNames": brand_names, "brandIds": brand_ids, "catalogNames": catalog_names,
        "catalogIds": "", "targetUrl": "",
    }


def _brands(coupons):
    data = {"couponModelVOListMap": {"2": coupons}}
    return {b["brand_name"]: b for b in _sc._parse_brands_from_coupons(data)}


BASE = [
    _coupon("c1", "满20减15", 15, 20, "德州仪器(TI)", "101"),
    _coupon("c2", "满50减30", 30, 50, "德州仪器(TI)", "101"),
    _coupon("c3", "满16减15", 15, 16, "村田", ""),
]


def test_prefers_official_brand_id_and_falls_back_to_name_hash():
    b = _brands(BASE)
    assert b["德州仪器"]["brand_id"] == "lcsc_101"
    assert b["德州仪器"]["brand_id_source"] == "lcsc"
    assert b["村田"]["brand_id"] == name_hash_brand_id("村田")
    assert b["村田"]["brand_id_source"] == "name_hash"
    # 不再是排序序号
    assert all(not bid.startswith("brand_") for bid in (x["brand_id"] for x in b.values()))


def test_keeps_all_coupons_per_brand():
    # 同一 coupon_id 重复出现 → 只保留一条（去重）
    dedup = _brands([
        _coupon("c1", "满16减15", 15, 16, "村田", "77"),
        _coupon("c1", "满16减15", 15, 16, "村田", "77"),
        _coupon("c2", "满50减30", 30, 50, "村田", "77"),
    ])
    assert [c["coupon_id"] for c in dedup["村田"]["coupons"]] == ["c1", "c2"]
    b2 = _brands([
        _coupon("c1", "满16减15", 15, 16, "村田", "77"),
        _coupon("c2", "满50减30", 30, 50, "村田", "77"),
    ])
    cs = b2["村田"]["coupons"]
    assert [c["coupon_id"] for c in cs] == ["c1", "c2"]
    assert [c["threshold"] for c in cs] == [16.0, 50.0]
    assert [c["amount"] for c in cs] == [15.0, 30.0]
    assert all(c["brand_name"] == "村田" for c in cs)
    assert cs[0]["scope"] == "brand" and cs[0]["brand_ids"] == "77"
    # 兼容字段：代表券取金额最大的一张
    assert b2["村田"]["coupon_amount"] == 30.0 and b2["村田"]["coupon_threshold"] == 50.0
    assert b2["村田"]["coupon_count"] == 2


def test_catalog_scoped_coupon_is_marked():
    b = _brands([_coupon("c9", "满20减15", 15, 20, "村田", "77", catalog_names="贴片电容")])
    assert b["村田"]["coupons"][0]["scope"] == "brand+catalog"
    assert b["村田"]["coupons"][0]["catalog_names"] == "贴片电容"


def test_ids_survive_insert_delete_and_amount_change():
    base = _brands(BASE)
    # 1) 插入一个排序更靠前的新品牌（门槛更低）→ 原品牌 id 不变
    inserted = _brands([_coupon("c0", "满10减5", 5, 10, "新品(AAA)", "999")] + BASE)
    assert inserted["德州仪器"]["brand_id"] == base["德州仪器"]["brand_id"]
    assert inserted["村田"]["brand_id"] == base["村田"]["brand_id"]
    assert inserted["新品"]["brand_id"] == "lcsc_999"
    # 2) 删除品牌 → 其余不变
    deleted = _brands(BASE[1:])
    assert deleted["德州仪器"]["brand_id"] == base["德州仪器"]["brand_id"]
    assert deleted["村田"]["brand_id"] == base["村田"]["brand_id"]
    # 3) 券额变化导致排序变化 → 原品牌 id 不变
    changed = _brands([
        _coupon("c1", "满20减15", 15, 20, "德州仪器(TI)", "101"),
        _coupon("c2", "满50减49", 49, 50, "德州仪器(TI)", "101"),
        _coupon("c3", "满99减90", 90, 99, "村田", ""),
    ])
    assert changed["德州仪器"]["brand_id"] == "lcsc_101"
    assert changed["村田"]["brand_id"] == base["村田"]["brand_id"]


def test_multi_brand_coupon_falls_back_to_name_hash_and_collision_is_handled():
    assert parse_brand_ids("5,6") == ["5", "6"]
    assert parse_brand_ids([11, 12, 11]) == ["11", "12"]
    assert parse_brand_ids("") == [] and parse_brand_ids(None) == []
    b = _brands([_coupon("c9", "多品牌券", 10, 30, "创基、瑞德", "5,6")])
    entry = b["创基"]  # _clean_brand_name 取第一段中文
    assert entry["brand_id_source"] == "name_hash"
    assert entry["brand_id"] == name_hash_brand_id("创基")
    # 冲突检测：标识被占用时追加后缀，绝不返回重复 id
    taken = {name_hash_brand_id("村田")}
    bid = stable_brand_id("村田", None, taken)
    assert bid != name_hash_brand_id("村田") and bid.startswith("b_")
    assert bid in taken
    # 规范化：全角/空白/大小写折叠后同名 → 同 id
    assert normalize_brand_name(" 村田 ") == normalize_brand_name("村田")
    assert name_hash_brand_id("TDK") == name_hash_brand_id(" tdk ")


def test_legacy_cache_is_backed_up_migrated_and_unverifiable_dropped(iso):
    import backend.pick as pick

    legacy = {
        "built_at": 111.0,
        "brands": {
            "brand_0": {"brand_name": "村田", "products": [{"product_id": "C1", "price": 0.1}],
                        "cached_at": 123.0, "count": 1, "moq_attempted": ["99"]},
            "brand_7": {"brand_name": "德州仪器", "products": [{"product_id": "C2", "price": 1.0}],
                        "cached_at": 124.0, "count": 1},
            "brand_9": {"products": [{"product_id": "C3", "price": 2.0}]},  # 无 brand_name：无法核对身份
        },
        "failed": {"brand_0": {"brand_name": "村田", "error": "x"}, "brand_9": {"brand_name": "?"}},
    }
    pick.PICK_CACHE_FILE.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")

    data = pick.load_cache()
    ids = set(data["brands"].keys())
    assert "brand_0" not in ids and "brand_7" not in ids and "brand_9" not in ids
    mu = name_hash_brand_id("村田")
    ti = name_hash_brand_id("德州仪器")
    assert ids == {mu, ti}
    assert data["brands"][mu]["moq_attempted"] == ["99"]
    assert data["brands"][mu]["cached_at"] == 123.0
    assert data["brands"][mu]["products"][0]["product_id"] == "C1"
    assert data["brand_id_scheme"] == BRAND_ID_SCHEME
    assert list(data["failed"].keys()) == [mu]

    # 备份文件保留旧现场；旧单文件已迁移为 data/pick/ 分文件存储，meta 已是新 scheme 且不含旧序号
    bak = pick.PICK_CACHE_FILE.parent / "pick_cache.v1.bak"
    assert bak.exists() and "brand_0" in json.loads(bak.read_text(encoding="utf-8"))["brands"]
    assert (pick.PICK_CACHE_FILE.parent / "pick_cache.legacy.bak").exists()
    assert not pick.PICK_CACHE_FILE.exists()          # 迁移后旧单文件移除
    meta = json.loads(pick.PICK_META_FILE.read_text(encoding="utf-8"))
    assert meta["brand_id_scheme"] == BRAND_ID_SCHEME and "brand_0" not in meta["brands"]
    assert set(meta["brands"].keys()) == ids

    # 再次读取：已迁移，不重复迁移，结果一致
    pick._MEM.update(data=None, ts=0.0)
    again = pick.load_cache()
    assert set(again["brands"].keys()) == ids


def test_brand_types_and_analysis_cache_remapped_by_name():
    import backend.main as main
    from backend import brand_analysis

    brands = [{"brand_id": "b_new1", "brand_name": "村田"}, {"brand_id": "lcsc_101", "brand_name": "德州仪器"}]
    out = main._remap_brand_types(
        [{"brand_id": "brand_0", "brand_name": "村田", "types": [{"type": "电容", "count": 3}]},
         {"brand_id": "brand_3", "brand_name": "已下架品牌", "types": []}],
        brands,
    )
    assert out == [{"brand_id": "b_new1", "brand_name": "村田", "types": [{"type": "电容", "count": 3}]}]

    # 品牌分析磁盘缓存里是旧 brand_id → 命中缓存时按名称对齐到当前品牌列表
    import asyncio

    def _fake_load():
        return {"built_at": time.time(), "total_analyzed": 2, "recommended": [
            {"brand_id": "brand_0", "brand_name": "村田", "score": 88.0},
            {"brand_id": "brand_5", "brand_name": "已下架品牌", "score": 50.0},
        ]}

    orig = brand_analysis._load_cache
    brand_analysis._load_cache = _fake_load
    try:
        res = asyncio.run(brand_analysis.build_brand_analysis(None, brands))
    finally:
        brand_analysis._load_cache = orig
    assert [r["brand_id"] for r in res["recommended"]] == ["b_new1"]
    assert res["recommended"][0]["brand_name"] == "村田"

def test_migrated_name_hash_keys_are_rekeyed_to_official_ids_when_brand_list_known(iso):
    """迁移后的缓存键是名称哈希；品牌列表加载后按名称对齐到官方 lcsc_<id>，断点续爬可命中。"""
    import backend.pick as pick
    from backend.cache import cache

    legacy = {"built_at": 1.0, "brands": {
        "brand_0": {"brand_name": "村田", "products": [{"product_id": "C1"}], "cached_at": 1.0, "count": 1},
    }, "failed": {}}
    pick.PICK_CACHE_FILE.write_text(json.dumps(legacy, ensure_ascii=False), encoding="utf-8")
    cache.set("brands", {"brands": [{"brand_id": "lcsc_777", "brand_name": "村田"}], "last_updated": ""}, ttl=1800)

    data = pick.load_cache()
    assert list(data["brands"].keys()) == ["lcsc_777"]
    assert data["brands"]["lcsc_777"]["products"][0]["product_id"] == "C1"

    pick._MEM.update(data=None, ts=0.0)          # 模拟重启：从 data/pick/ 读回，键已是官方 ID
    assert list(pick.load_cache()["brands"].keys()) == ["lcsc_777"]
