# -*- coding: utf-8 -*-
r"""P2 性能测量脚本（09 / 10）—— 不访问网络、不触碰真实数据目录（全部用临时目录 + 假爬虫）。

运行：.venv\Scripts\python.exe backend\tests\measure_p2.py
"""
import asyncio
import json
import os
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import backend.pick as pick  # noqa: E402
import backend.search as search  # noqa: E402
from backend.cache import cache  # noqa: E402

N_BRANDS = int(os.environ.get("MEASURE_BRANDS", "40"))
N_PRODUCTS = int(os.environ.get("MEASURE_PRODUCTS", "450"))  # 与真实缓存均值接近（129 品牌 / 58229 件 ≈ 450 件/品牌）
REAL_BRANDS, REAL_MB = 129, 83.5  # 用户本机 data/pick 实际规模（迁移前单文件 83.46MB / 129 品牌）


def _prod(bi, pi):
    return {
        "product_id": f"C{bi:03d}{pi:04d}", "product_code": f"C{bi:03d}{pi:04d}", "numeric_id": str(bi * 1000 + pi),
        "product_name": f"CL10B104KB8NNNC-{bi}-{pi}", "brand_name": f"品牌{bi}", "price": 0.0123, "stock": 500,
        "stock_status": "in_stock", "moq": 2, "min_buy_number": 2, "encapsulation_number": 4000,
        "encapsulation_unit": "个", "price_tiers": [{"start": 1, "price": 0.0123}, {"start": 100, "price": 0.01}],
        "image_url": "https://img.example/x.jpg", "image_urls": ["https://img.example/x.jpg"],
        "product_type": "贴片电容(MLCC)", "product_type_code": "1", "description": "类型：贴片电容(MLCC)；品牌：品牌",
        "datasheet_url": "https://atta.example/a.pdf", "recent_sales": 1234,
        "product_url": f"https://item.szlcsc.com/{bi * 1000 + pi}.html", "specs": "0603", "param_text": "100nF ±10% 50V",
        "param_map": {"容值": "100nF", "精度": "±10%", "额定电压": "50V", "工作温度": "-55℃~+125℃"},
    }


class FakeScraper:
    def __init__(self, *a, **k):
        self.calls = 0

    def reload_cookies(self, *a, **k):
        return True

    async def fetch_products_by_brand(self, name):
        self.calls += 1
        bi = int(name.replace("品牌", ""))
        return [_prod(bi, i) for i in range(N_PRODUCTS)]

    async def close(self):
        pass


def measure_pick_writes(tmp: Path):
    pick.PICK_DIR = tmp / "pick"
    pick.PICK_META_FILE = pick.PICK_DIR / "meta.json"
    pick.PICK_CACHE_FILE = tmp / "pick_cache.json"
    pick.PICK_CONFIG_FILE = tmp / "pick_config.json"
    pick._MEM.update(data=None, ts=0.0)
    pick._CONFIG_MEM.update(days=None, ts=0.0)
    cache.clear()
    search.invalidate_index()

    brands = [{"brand_id": f"lcsc_{i}", "brand_name": f"品牌{i}", "coupon_threshold": 20, "coupon_amount": 15}
              for i in range(1, N_BRANDS + 1)]
    cache.set("brands", {"brands": brands, "last_updated": ""}, ttl=1800)

    stats = {"calls": 0, "bytes": 0.0, "write_s": 0.0}
    orig_write = pick._write_json_atomic

    def counting_write(path, obj):
        t = time.perf_counter()
        b = len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        orig_write(path, obj)
        stats["calls"] += 1
        stats["bytes"] += b
        stats["write_s"] += time.perf_counter() - t

    pick._write_json_atomic = counting_write
    orig_scraper = pick.LCSCScraper
    pick.LCSCScraper = FakeScraper
    pick.PICK_BRAND_DELAY = 0.0
    pick.PICK_RETRY_DELAY = 0.0
    pick.PICK_HEARTBEAT_INTERVAL = 0.1
    try:
        t0 = time.perf_counter()
        summary = asyncio.run(pick.run_pick_task(lambda info: None, lambda: False))
        elapsed = time.perf_counter() - t0
    finally:
        pick._write_json_atomic = orig_write
        pick.LCSCScraper = orig_scraper

    final_bytes = sum(f.stat().st_size for f in pick.PICK_DIR.glob("*") if f.is_file())
    data = pick.load_cache()

    # 对比：旧方案 = 每完成一个品牌就把整份累计数据 json.dumps 一次
    old_bytes = 0
    old_time = 0.0
    growing = {}
    for bid, entry in data["brands"].items():
        growing[bid] = entry
        t = time.perf_counter()
        s = json.dumps({"built_at": 0, "brands": growing, "failed": {}}, ensure_ascii=False, separators=(",", ":"))
        old_time += time.perf_counter() - t
        old_bytes += len(s.encode("utf-8"))
    return summary, elapsed, stats, final_bytes, old_bytes, old_time


def measure_index():
    search.invalidate_index()
    base = search.index_build_count()
    t0 = time.perf_counter()
    for _ in range(50):
        search.search(q="电容", page=1, page_size=20)
    no_write = time.perf_counter() - t0
    builds_no_write = search.index_build_count() - base

    # 每写一次（代际号变化）后查询一次 → 每次都会重建（数据确实变了）
    t0 = time.perf_counter()
    for i in range(10):
        d = pick.load_cache()
        d["brands"][f"lcsc_{i + 1}"]["cached_at"] = time.time()
        pick.save_brand(f"lcsc_{i + 1}", d["brands"][f"lcsc_{i + 1}"])
        search.search(q="电容", page=1, page_size=20)
    with_write = time.perf_counter() - t0
    builds_with_write = search.index_build_count() - base - builds_no_write
    return no_write, builds_no_write, with_write, builds_with_write


def measure_recommended():
    import backend.brand_analysis as ba

    tmp = Path(tempfile.mkdtemp(prefix="vibe-measure-ba-"))
    old_file, old_dir = ba.ANALYSIS_CACHE_FILE, ba.DATA_DIR
    ba.ANALYSIS_CACHE_FILE = str(tmp / "brand_analysis.json")
    ba.DATA_DIR = tmp
    try:
        class FakeMetricsScraper:
            async def fetch_brand_metrics(self, name, page_size=30):
                await asyncio.sleep(0.002)  # 模拟单品牌采样网络往返（真实环境约 0.3~0.8s）
                return {"sample_count": 30, "total_stock": 10000, "max_stock": 500, "recent_sales": 100,
                        "type_count": 6, "datasheet_ratio": 0.9, "avg_price": 0.2}

        brands = [{"brand_id": f"lcsc_{i}", "brand_name": f"品牌{i}", "coupon_amount": 15, "coupon_threshold": 20}
                  for i in range(60)]
        t0 = time.perf_counter()
        res = asyncio.run(ba.build_brand_analysis(FakeMetricsScraper(), brands))
        first = time.perf_counter() - t0
        t0 = time.perf_counter()
        res2 = asyncio.run(ba.build_brand_analysis(FakeMetricsScraper(), brands))  # 命中磁盘缓存
        cached = time.perf_counter() - t0
        return len(brands), first, cached, len(res["recommended"]), len(res2["recommended"])
    finally:
        ba.ANALYSIS_CACHE_FILE, ba.DATA_DIR = old_file, old_dir
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    tmp = Path(tempfile.mkdtemp(prefix="vibe-measure-"))
    try:
        summary, elapsed, stats, final_bytes, old_bytes, old_time = measure_pick_writes(tmp)
        print("=" * 72)
        print(f"[09] 挑货写盘放大  {N_BRANDS} 品牌 × {N_PRODUCTS} 商品/品牌（合成数据）")
        print(f"  run_pick_task 总耗时           : {elapsed * 1000:.0f} ms（其中假爬虫 0 网络耗时）")
        print(f"  新方案（按品牌分文件）写入     : {stats['calls']} 次文件写, 累计 {stats['bytes'] / 1e6:.2f} MB, 落盘耗时 {stats['write_s'] * 1000:.0f} ms")
        print(f"  最终缓存体积（data/pick/）     : {final_bytes / 1e6:.2f} MB")
        print(f"  旧方案（每品牌整份重写）反事实 : 累计 {old_bytes / 1e6:.2f} MB, 仅 json.dumps 就 {old_time * 1000:.0f} ms（未含磁盘 IO）")

        amp = old_bytes / max(stats["bytes"], 1)
        old_proj_gb = REAL_MB * (REAL_BRANDS + 1) / 2 / 1000  # 旧方案：每品牌重写全量 → 总量 ≈ 最终体积 × (n+1)/2
        print(f"  写放大 (旧/新)                 : {amp:.1f}×（理论 (n+1)/2 = {(N_BRANDS + 1) / 2:.1f}）")
        print(f"  按用户真实缓存外推（129 品牌 / {REAL_MB}MB）: 新方案 ≈ {REAL_MB / 1000:.3f} GB（一次性）; "
              f"旧方案 ≈ {old_proj_gb:.1f} GB 累计写入")

        no_write, b1, with_write, b2 = measure_index()
        print("=" * 72)
        print("[09] 搜索索引重建")
        print(f"  连续 50 次查询（数据未变）     : 耗时 {no_write * 1000:.0f} ms, 索引重建 {b1} 次（旧实现 TTL 10s 到期会重建）")
        print(f"  10 次「写一个品牌→查询」       : 耗时 {with_write * 1000:.0f} ms, 索引重建 {b2} 次（数据变化才重建）")

        n, first, cached, r1, r2 = measure_recommended()
        print("=" * 72)
        print(f"[10] 推荐分析（{n} 品牌，假爬虫每次 2ms 模拟单品牌采样）")
        print(f"  首次分析 {first * 1000:.0f} ms（真实网络下单品牌 ~0.5s → 300 品牌约 2.5 分钟）; 命中磁盘缓存 {cached * 1000:.1f} ms; top={r1}/{r2}")
        print("  说明: 失败/空结果现有 60s 负面缓存，60s 内重复请求不再重跑分析；品牌类型内存缓存 30min TTL 生效。")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
