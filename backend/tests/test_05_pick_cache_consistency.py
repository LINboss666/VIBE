# -*- coding: utf-8 -*-
"""07 挑货缓存一致性：运行中禁止清理、快照隔离、写失败保留上次结果、索引随代际号失效。"""
import json
import time

import backend.pick as pick
import backend.search as search


def _data(**kw):
    d = {"built_at": 1.0, "brands": {}, "failed": {}}
    d.update(kw)
    return d


def _entry(name, pid, cached_at=None, **extra):
    e = {"brand_name": name, "cached_at": cached_at or time.time(),
         "products": [{"product_id": pid, "product_name": pid, "brand_name": name,
                       "product_type": "贴片电容(MLCC)", "price": 0.1, "stock": 10}]}
    e.update(extra)
    return e


def test_clear_is_rejected_while_pick_running(client, iso):
    import backend.main as main

    pick.save_cache(_data(brands={"lcsc_1": _entry("甲", "C1")}))
    main._PICK_TASK.clear()
    main._PICK_TASK.update(status="running", task_id="t1")

    r = client.post("/api/pick/clear", headers={"origin": "http://127.0.0.1:8000"})
    assert r.status_code == 409
    assert "停止" in r.json()["detail"]
    assert pick.PICK_META_FILE.exists() and pick.overview()["brand_count"] == 1

    # 任务退出后允许清理
    main._PICK_TASK.update(status="done")
    r = client.post("/api/pick/clear", headers={"origin": "http://127.0.0.1:8000"})
    assert r.status_code == 200 and r.json()["cleared_brands"] == 1
    assert not pick.PICK_META_FILE.exists() and not any(pick.PICK_DIR.glob("*.json"))
    assert pick.overview()["brand_count"] == 0
    assert search.search(q="C1")["total"] == 0


def test_snapshot_is_isolated_from_later_writes(iso):
    pick.save_cache(_data(brands={"lcsc_1": _entry("甲", "C1")}))
    snap = pick.load_cache()
    assert list(snap["brands"]) == ["lcsc_1"]

    pick.save_cache(_data(brands={"lcsc_2": _entry("乙", "C2")}))
    # 读端手里的旧快照不受影响（边挑货边搜索/看概览不会读到半成品）
    assert list(snap["brands"]) == ["lcsc_1"]
    assert list(snap["failed"]) == []
    assert list(pick.load_cache()["brands"]) == ["lcsc_2"]


def test_failed_write_keeps_previous_successful_result(iso, monkeypatch):
    pick.save_cache(_data(brands={"lcsc_1": _entry("甲", "C1")}))
    before_meta = pick.PICK_META_FILE.read_text(encoding="utf-8")
    before_brand = (pick.PICK_DIR / "lcsc_1.json").read_text(encoding="utf-8")

    def boom(*a, **k):
        raise OSError("disk full")

    with monkeypatch.context() as m:  # 仅本次写入失败；不改动夹具里的路径隔离
        m.setattr(pick.os, "replace", boom)
        pick.save_cache(_data(brands={"lcsc_9": _entry("新", "C9")}))
    assert pick.PICK_META_FILE.read_text(encoding="utf-8") == before_meta      # 旧 meta 完好
    assert (pick.PICK_DIR / "lcsc_1.json").read_text(encoding="utf-8") == before_brand  # 旧品牌文件完好

    pick._MEM.update(data=None, ts=0.0)
    assert list(pick.load_cache()["brands"]) == ["lcsc_1"]  # 读回仍是上次成功结果


def test_incremental_save_writes_only_this_brand(iso):
    pick.save_cache(_data(brands={"lcsc_1": _entry("甲", "C1"), "lcsc_2": _entry("乙", "C2")}))
    f1 = pick.PICK_DIR / "lcsc_1.json"
    f2 = pick.PICK_DIR / "lcsc_2.json"
    m1 = f1.stat().st_mtime_ns
    s2 = f2.stat().st_size
    # 只更新 lcsc_2 → lcsc_1 文件不应被重写（mtime 不变）
    pick.save_brand("lcsc_2", _entry("乙", "C2", extra="x"))
    assert f1.stat().st_mtime_ns == m1
    assert f2.stat().st_size != s2
    # 模拟进程重启：清内存后从目录读回
    pick._MEM.update(data=None, ts=0.0)
    data = pick.load_cache()
    assert set(data["brands"]) == {"lcsc_1", "lcsc_2"}
    assert data["brands"]["lcsc_2"].get("extra") == "x"


def test_corrupt_file_moved_aside_and_recovers(iso):
    pick.PICK_CACHE_FILE.write_text("{not json", encoding="utf-8")
    data = pick.load_cache()
    assert data["brands"] == {}
    assert (pick.PICK_CACHE_FILE.parent / "pick_cache.corrupt").exists()


def test_search_index_reused_until_cache_version_changes(iso):
    pick.save_cache(_data(brands={"lcsc_1": _entry("甲", "C1")}))
    search.invalidate_index()
    base = search.index_build_count()
    assert search.search(q="电容")["total"] == 1
    assert search.index_build_count() == base + 1

    # TTL 到期但数据没变（代际号相同）→ 直接复用，不重建索引
    search._IDX["ts"] = 0.0
    assert search.search(q="电容")["total"] == 1
    assert search.index_build_count() == base + 1

    # 数据变化（save_cache 递增代际号）→ 才重建
    d = _data(brands={"lcsc_1": _entry("甲", "C1"), "lcsc_2": _entry("乙", "C2")})
    pick.save_cache(d)
    assert search.search(q="电容")["total"] == 2
    assert search.index_build_count() == base + 2

    # 清理缓存 → 代际号再变 → 索引清空
    pick.clear_cache()
    assert search.search(q="电容")["total"] == 0


def test_clear_cache_invalidates_search_and_overview(iso):
    pick.save_cache(_data(brands={"lcsc_1": _entry("甲", "C1")}))
    assert search.search(q="电容")["total"] == 1
    assert pick.overview()["brand_count"] == 1
    cleared = pick.clear_cache()
    assert cleared == 1
    assert pick.overview()["brand_count"] == 0 and pick.overview()["total_products"] == 0
    assert search.search(q="电容")["total"] == 0
