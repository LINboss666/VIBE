"""FastAPI 主应用 - 提供爬虫数据 API 和凑单计算"""
import asyncio
import json
import logging
import math
import os
import re
import threading
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from urllib.parse import urlsplit
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
import backend.logger  # noqa: F401  初始化日志配置（控制台 + 文件）
from backend.cache import cache
from backend.paths import DATA_DIR, DIST_DIR
from backend.scraper import scraper, LoginRequiredError, is_moq_suspect
import backend.brand_analysis
import backend.cookies
import backend.pick
import backend.search
import backend.export_md
from backend.calculator import ComboInputError, solve_combo

logger = logging.getLogger(__name__)

# ==================== 本地访问边界（01） ====================
# 本服务只面向本机：仅监听回环地址（见文件末尾 __main__ 与 backend/launcher.py），
# 并在这里校验 Host 与 Origin，阻断 DNS rebinding 与跨站请求：
#   - Host 必须是回环主机名（127.0.0.1 / localhost / ::1，或 VIBE_ALLOWED_HOSTS 配置的值）
#   - 带 Origin 头的请求：Origin 必须是同源或本机回环源（如 vite 开发服务器 localhost:5173），
#     否则 403；不带 Origin 的跨站浏览器请求（Sec-Fetch-Site 非 same-origin/none）同样 403
#   - 同源 GET/POST 正常；curl 等非浏览器客户端（无 Origin、无 Sec-Fetch-Site）正常
#   - 不添加任何 CORS 响应头（同源部署无需 CORS；开发期由 vite 代理转发为同源）
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
_UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_SAFE_FETCH_SITES = {"same-origin", "none"}


def _allowed_hostnames() -> set[str]:
    extra = os.environ.get("VIBE_ALLOWED_HOSTS", "")
    hosts = {h.strip().lower() for h in extra.split(",") if h.strip()}
    return _LOOPBACK_HOSTS | hosts


def _hostname_from_netloc(netloc: str) -> str:
    try:
        return (urlsplit("//" + (netloc or "")).hostname or "").lower()
    except ValueError:
        return ""


def _is_loopback_host(hostname: str) -> bool:
    return hostname in _LOOPBACK_HOSTS or hostname.startswith("127.")


class LocalAccessMiddleware:
    """纯 ASGI 中间件：校验 Host / Origin / Sec-Fetch-Site（见上方说明）。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        host_header = headers.get("host", "")
        hostname = _hostname_from_netloc(host_header) if host_header else ""
        allowed = _allowed_hostnames()
        if not hostname or not (_is_loopback_host(hostname) or hostname in allowed):
            await self._reject(send, 400, "非法的 Host 头：本服务仅允许通过本机回环地址访问")
            return
        origin = headers.get("origin")
        if origin is not None:
            if origin == "null" or not self._origin_allowed(origin, host_header, allowed):
                await self._reject(send, 403, "来源不被允许：仅接受同源或本机回环来源的请求")
                return
        elif scope.get("method", "GET").upper() in _UNSAFE_METHODS:
            # 无 Origin 的状态变更请求：非浏览器客户端（curl 等）放行；
            # 浏览器会带 Sec-Fetch-Site，跨站的直接拒绝。
            site = (headers.get("sec-fetch-site") or "").lower()
            if site and site not in _SAFE_FETCH_SITES:
                await self._reject(send, 403, "来源不被允许：拒绝跨站的状态变更请求")
                return
        await self.app(scope, receive, send)

    @staticmethod
    def _origin_allowed(origin: str, host_header: str, allowed: set[str]) -> bool:
        try:
            parts = urlsplit(origin)
        except ValueError:
            return False
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return False
        if parts.netloc.lower() == (host_header or "").lower():
            return True  # 同源
        hostname = (parts.hostname or "").lower()
        if _is_loopback_host(hostname) or hostname in allowed:
            return True  # 本机开发服务器（vite 代理）或显式允许的主机
        return False

    @staticmethod
    async def _reject(send, status: int, detail: str) -> None:
        body = json.dumps({"detail": detail}, ensure_ascii=False).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [(b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode("ascii"))],
        })
        await send({"type": "http.response.body", "body": body})


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    yield
    # 服务退出：只关闭本进程创建的浏览器资源
    try:
        await scraper.close()
    except Exception:  # noqa: BLE001
        logger.warning("退出时关闭爬虫浏览器失败（忽略）")


app = FastAPI(title="LCSC Sample Coupon Helper", lifespan=_lifespan)
app.add_middleware(LocalAccessMiddleware)

# 北京时间时区
CST = timezone(timedelta(hours=8))

# 缓存 TTL（秒）：真实数据缓存 30 分钟
# （爬取失败不缓存任何占位数据，直接向前端返回明确错误，避免展示虚构商品）
BRANDS_TTL = 1800
PRODUCTS_TTL = 1800
DETAIL_TTL = 1800

# 数据抓取并发锁：同一 key 只执行一次真实爬取，其余请求等待复用结果
# （解决 /products 与 /detail 并发请求导致同一品牌重复抓取的问题）
_fetch_locks: dict[str, asyncio.Lock] = {}

# ==================== 品牌类型分布（左侧品牌栏类型标签） ====================
# 只读缓存：内存 30min → 磁盘 24h → 由挑货缓存派生（零网络）。
# 不在请求时启动任何逐品牌采样：首次打开只拉品牌列表，不爬品牌内部商品——
# 商品只在「挑货」（全量）/ 点开某个品牌（单品牌）/ 更新商品（增量）时才爬。
BRAND_TYPES_TTL = 1800
BRAND_TYPES_CACHE_FILE = DATA_DIR / "brand_types.json"
BRAND_TYPES_CACHE_TTL = 24 * 3600
_brand_types_lock = asyncio.Lock()
_brand_types_cache: dict | None = None
# 没有任何挑货缓存可派生推荐时的空结果内存缓存（秒），避免每次请求都重扫缓存
_REC_EMPTY_TTL = 60


def _get_fetch_lock(key: str) -> asyncio.Lock:
    lock = _fetch_locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        _fetch_locks[key] = lock
    return lock


def now_cst() -> str:
    return datetime.now(CST).isoformat()


# ==================== API 路由 ====================


@app.get("/api/brands")
async def get_brands():
    """获取品牌优惠券列表（仅返回真实爬取数据，失败返回明确错误）"""
    async with _get_fetch_lock("brands"):
        cached = cache.get("brands")
        if cached:
            logger.debug("品牌列表命中缓存 (%s)", cached.get("last_updated"))
            return cached

        try:
            brands = await scraper.fetch_brands()
            if brands:
                result = {"brands": brands, "last_updated": now_cst()}
                cache.set("brands", result, ttl=BRANDS_TTL)
                logger.info("品牌列表爬取成功: %d 个品牌", len(brands))
                return result
            logger.warning("品牌列表爬取返回空")
        except Exception as e:
            logger.error("品牌列表爬取异常: %s", e, exc_info=True)

        raise HTTPException(status_code=503, detail="品牌数据爬取失败，请稍后重试")


def _load_brand_types_file() -> dict | None:
    """读取磁盘缓存（24h TTL），未命中返回 None"""
    if not os.path.exists(BRAND_TYPES_CACHE_FILE):
        return None
    try:
        with open(BRAND_TYPES_CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if time.time() - data.get("built_at", 0) < BRAND_TYPES_CACHE_TTL and data.get("brands"):
            return data
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("品牌类型分布缓存读取失败: %s", e)
    return None


def _save_brand_types(result: list, failed: int) -> None:
    """将采样结果增量落盘（每批 20 个品牌写一次，防止进程崩溃丢失全部进度）"""
    try:
        os.makedirs(os.path.dirname(BRAND_TYPES_CACHE_FILE), exist_ok=True)
        data = {"built_at": time.time(), "brands": result}
        with open(BRAND_TYPES_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        logger.info("品牌类型分布已落盘: %d 个品牌（失败 %d 个）", len(result), failed)
    except OSError as e:
        logger.error("品牌类型分布落盘失败: %s", e)


def _brand_types_from_pick_cache(brands: list[dict]) -> list[dict]:
    """由挑货缓存（data/pick/<brand_id>.json 里的商品带 product_type）派生品牌类型分布：零网络。

    挑货 / 单品牌爬取 / 更新商品 都会写挑货缓存，所以只要爬过商品就能算出类型标签。
    """
    try:
        data = backend.pick.load_cache()
    except Exception as e:  # noqa: BLE001
        logger.warning("品牌类型派生读取挑货缓存失败: %s", str(e)[:120])
        return []
    pick_brands = data.get("brands") or {}
    out: list[dict] = []
    for b in brands or []:
        entry = pick_brands.get(b.get("brand_id")) or {}
        products = entry.get("products") or []
        if not products:
            continue
        counter: dict[str, int] = {}
        for p in products:
            t = p.get("product_type") or "其他"
            counter[t] = counter.get(t, 0) + 1
        types = [{"type": t, "count": n} for t, n in sorted(counter.items(), key=lambda x: -x[1])[:8]]
        out.append({"brand_id": b["brand_id"], "brand_name": b.get("brand_name", ""), "types": types})
    return out


def _remap_brand_types(entries: list, brands: list[dict] | None) -> list:
    """把品牌类型分布里的 brand_id 对齐到当前品牌列表（按 brand_name 映射）。

    旧缓存可能带旧序号 brand_N；对不上当前品牌的条目丢弃，避免前端标签错位。
    """
    if not brands:
        return list(entries or [])
    id_by_name = {b.get("brand_name"): b.get("brand_id") for b in brands if b.get("brand_id")}
    out = []
    for e in entries or []:
        if not isinstance(e, dict):
            continue
        nid = id_by_name.get(e.get("brand_name"))
        if nid:
            out.append({**e, "brand_id": nid})
    return out


@app.get("/api/brands/types")
async def get_brand_types():
    """各品牌商品类型分布：只读缓存（内存 30min → 磁盘 24h → 由挑货缓存派生），不发起任何网络采样。

    首次打开只拉品牌列表；没有任何缓存时返回空列表 + ready=true（前端不再轮询等待采样）。
    """
    global _brand_types_cache
    async with _brand_types_lock:
        brands_data = cache.get("brands") or {}
        brands = brands_data.get("brands") or []
        if _brand_types_cache and (time.time() - float(_brand_types_cache.get("built_at") or 0)) < BRAND_TYPES_TTL:
            return {"brands": _remap_brand_types(_brand_types_cache.get("brands", []), brands), "ready": True}
        _brand_types_cache = None
        disk = _load_brand_types_file()
        if disk:
            _brand_types_cache = disk
            return {"brands": _remap_brand_types(disk.get("brands", []), brands), "ready": True}
        derived = _brand_types_from_pick_cache(brands)
        if derived:
            _save_brand_types(derived, 0)
            _brand_types_cache = {"built_at": time.time(), "brands": derived}
            logger.info("品牌类型分布由挑货缓存派生: %d 个品牌（零网络）", len(derived))
            return {"brands": _remap_brand_types(derived, brands), "ready": True}
        return {"brands": [], "ready": True}


# ==================== 商品分页 / 过滤 / 统计工具 ====================
# 分页展示为"每页固定 50 条、按需加载"：接口只返回当前页数据，
# 同时返回总数/总页数/类型分布（基于全量计算），供前端分页导航与筛选栏使用。
# 搜索与类型过滤同样下放到后端，避免前端只能过滤当前页导致功能失真。
DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


def _product_matches(p: dict, kw: str) -> bool:
    """商品关键词匹配：型号 / C编号 / 参数文本 / 封装 / 类型 / 品牌 / 结构化参数值"""
    if not kw:
        return True
    for f in ("product_name", "product_id", "param_text", "specs", "product_type", "brand_name"):
        v = p.get(f)
        if isinstance(v, str) and kw in v.lower():
            return True
    for v in (p.get("param_map") or {}).values():
        if isinstance(v, str) and kw in v.lower():
            return True
        if isinstance(v, (int, float)) and kw in str(v).lower():
            return True
    return False


def _type_matches(p: dict, t: str | None) -> bool:
    return not t or (p.get("product_type") or "其他") == t


def _build_type_counts(products: list[dict]) -> list[list]:
    """商品类型分布（基于全量数据，供左侧类型筛选栏显示计数）"""
    counter: dict[str, int] = {}
    for p in products:
        key = p.get("product_type") or "其他"
        counter[key] = counter.get(key, 0) + 1
    return sorted(counter.items(), key=lambda x: x[1], reverse=True)


def _paginate(items: list, page: int, page_size: int) -> tuple[list, int, int, int]:
    """切片分页：返回 (当前页数据, 总数, 实际页码, 总页数)，越界页码自动收敛到边界"""
    total = len(items)
    total_pages = max(1, math.ceil(total / page_size))
    page = max(1, min(page, total_pages))
    start = (page - 1) * page_size
    return items[start:start + page_size], total, page, total_pages


def _build_products_page(
    products: list[dict],
    brand_id: str,
    brand_name: str,
    page: int,
    page_size: int,
    q: str,
    type: str | None,
    last_updated: str,
    extra: dict | None = None,
) -> dict:
    """构造分页响应：过滤(q/type) + 切片 + 类型分布（全量）"""
    kw = (q or "").strip().lower()
    filtered = [p for p in products if _product_matches(p, kw) and _type_matches(p, type)]
    items, total, cur_page, total_pages = _paginate(filtered, page, page_size)
    result = {
        "products": items,
        "total": total,
        "page": cur_page,
        "page_size": page_size,
        "total_pages": total_pages,
        "type_counts": _build_type_counts(products),
        "brand_id": brand_id,
        "brand_name": brand_name,
        "last_updated": last_updated,
    }
    if extra:
        result.update(extra)
    return result


def _pick_entry_for_brand(brand_id: str) -> dict | None:
    """挑货缓存（data/pick/<brand_id>.json，经内存快照）里该品牌的条目；没有返回 None。"""
    try:
        data = backend.pick.load_cache()
    except Exception as e:  # noqa: BLE001
        logger.warning("读取挑货缓存失败: %s", str(e)[:120])
        return None
    return (data.get("brands") or {}).get(brand_id)


def _cached_brand_products(brand_id: str) -> list[dict]:
    """内存缓存 → 挑货缓存里的商品列表；都没有返回 []。"""
    mem = cache.get(f"products_{brand_id}")
    if mem and mem.get("products"):
        return mem["products"]
    entry = _pick_entry_for_brand(brand_id)
    if entry and entry.get("products"):
        return entry["products"]
    return []


def _remember_brand_products(brand_id: str, brand_name: str, entry: dict) -> None:
    """把品牌商品写入内存缓存（30min TTL）并让品牌详情缓存失效。"""
    cache.set(f"products_{brand_id}", {
        "products": entry.get("products") or [],
        "brand_id": brand_id,
        "brand_name": brand_name,
        "last_updated": now_cst(),
        "cached_at": entry.get("cached_at"),
    }, ttl=PRODUCTS_TTL)
    cache.delete(f"brand_detail_{brand_id}")


def _carry_over_moq(new_p: dict, old_p: dict) -> None:
    """老商品：旧缓存里已修正过的 MOQ 更大 → 保留旧值（重爬不做 MOQ 增强，避免把 MOQ 打回搜索值 1）。"""
    try:
        old_moq = int(old_p.get("moq") or 1)
    except (TypeError, ValueError):
        old_moq = 1
    try:
        new_moq = int(new_p.get("moq") or 1)
    except (TypeError, ValueError):
        new_moq = 1
    if old_moq > new_moq:
        new_p["moq"] = old_moq
        new_p["min_buy_number"] = max(int(new_p.get("min_buy_number") or 1), old_moq)


def _diff_brand_products(old_products: list[dict], fresh: list[dict]) -> dict:
    """对比旧缓存与新爬取的商品列表（按 product_id）：

    - 保留（两边都有）：沿用旧缓存里已修正过的 MOQ / min_buy_number（重爬不增强）；
    - 新增（只在 fresh 里）：返回给调用方，只对它们做详情页 MOQ 增强；
    - 消失（只在 old 里）：仅记录 product_id 供前端提示。
    """
    old_by_id: dict[str, dict] = {}
    for p in old_products or []:
        pid = str(p.get("product_id") or p.get("product_code") or "")
        if pid:
            old_by_id[pid] = p
    merged: list[dict] = []
    added_products: list[dict] = []
    added_ids: list[str] = []
    seen: set[str] = set()
    for p in fresh:
        pid = str(p.get("product_id") or p.get("product_code") or "")
        if not pid or pid in seen:
            continue
        seen.add(pid)
        old = old_by_id.get(pid)
        if old is not None:
            _carry_over_moq(p, old)
        else:
            added_products.append(p)
            added_ids.append(pid)
        merged.append(p)
    removed_ids = [pid for pid in old_by_id if pid not in seen]
    return {"merged": merged, "added_products": added_products, "added_ids": added_ids, "removed_ids": removed_ids}


async def _crawl_brand_products_single(brand_id: str, brand_name: str) -> list[dict]:
    """单品牌商品列表爬取（只爬搜索接口，不做详情页 MOQ 增强）→ 写入挑货缓存 + 内存缓存。

    用于「点开某个品牌」且没有任何缓存时的按需单爬；MOQ 增强留给挑货 / 更新商品(仅新增) / 点开商品详情。
    """
    raw = await scraper.fetch_products_by_brand(brand_name)
    products = backend.pick._validate_products(raw or [])
    if not products:
        return []
    entry = {
        "brand_name": brand_name,
        "products": products,
        "cached_at": time.time(),
        "count": len(products),
        "moq_attempted": [],
    }
    await asyncio.to_thread(backend.pick.save_brand, brand_id, entry)
    _remember_brand_products(brand_id, brand_name, entry)
    logger.info("单品牌爬取完成: brand='%s' %d 件（仅搜索列表，未做MOQ增强；已写入缓存）", brand_name, len(products))
    return products


def _find_cached_product(product_id: str, brand_id: str = "") -> tuple[str, str, dict, dict] | None:
    """在内存缓存 / 挑货缓存里按 product_id 找商品。返回 (brand_id, brand_name, product, entry) 或 None。"""
    candidates: list[str] = []
    if brand_id:
        candidates.append(brand_id)
    else:
        try:
            candidates.extend(list((backend.pick.load_cache().get("brands") or {}).keys()))
        except Exception as e:  # noqa: BLE001
            logger.warning("读取挑货缓存失败: %s", str(e)[:120])
        for k in cache.keys():
            if k.startswith("products_"):
                bid = k[len("products_"):]
                if bid not in candidates:
                    candidates.append(bid)
    for bid in candidates:
        mem = cache.get(f"products_{bid}")
        entry = None
        if mem and mem.get("products"):
            entry = {"brand_name": mem.get("brand_name") or bid, "products": mem["products"], "from": "memory"}
        else:
            pe = _pick_entry_for_brand(bid)
            if pe and pe.get("products"):
                entry = pe
        if not entry:
            continue
        for prod in entry.get("products") or []:
            if str(prod.get("product_id") or prod.get("product_code") or "") == product_id:
                return bid, entry.get("brand_name") or bid, prod, entry
    return None


async def _resolve_brand(brand_id: str) -> dict | None:
    """按 brand_id 解析品牌记录；内存里没有品牌列表时先取一次（服务刚启动或 30 分钟 TTL 过期）。

    找不到返回 None（调用方回 404）。绝不能把 brand_id（如 lcsc_164）直接当关键词去搜索——
    那样会爬回一堆无关商品、全部被品牌归属过滤掉，最后 503。
    """
    brands_data = cache.get("brands")
    if not brands_data:
        try:
            brands_data = await get_brands()
        except Exception as e:  # noqa: BLE001
            logger.warning("品牌列表不可用，无法解析 brand_id=%s: %s", brand_id, str(e)[:120])
            raise HTTPException(status_code=503, detail="品牌列表暂不可用，无法解析品牌，请稍后重试") from None
    for b in brands_data.get("brands", []):
        if b.get("brand_id") == brand_id:
            return b
    return None


@app.get("/api/brands/{brand_id}/products")
async def get_products(
    brand_id: str,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    q: str = "",
    type: str | None = None,
):
    """品牌商品列表（分页按需加载）：**默认先用缓存**，没有任何缓存才单独爬这一个品牌。

    读取顺序：
      1) 内存缓存（30min TTL）→ from_cache=true, source=memory
      2) 挑货缓存 data/pick/<brand_id>.json（挑货 / 单品牌爬取 / 更新商品 都会写）→ from_cache=true, source=pick
      3) 都没有 → 只单独爬这一个品牌（仅搜索列表，不做详情页 MOQ 增强）→ 写缓存后返回 from_cache=false, source=live

    首次打开只拉品牌列表；全量爬取由「挑货」负责；缓存更新用 POST /api/brands/{brand_id}/products/refresh。
    """
    page_size = max(1, min(page_size, MAX_PAGE_SIZE))
    cache_key = f"products_{brand_id}"
    async with _get_fetch_lock(cache_key):
        cached = cache.get(cache_key)
        if cached and cached.get("products"):
            logger.debug("商品列表命中内存缓存: %s (%s)", brand_id, cached.get("last_updated"))
            return _build_products_page(
                cached["products"], brand_id, cached.get("brand_name") or brand_id,
                page, page_size, q, type, cached.get("last_updated") or "",
                extra={"from_cache": True, "source": "memory", "cached_at": cached.get("cached_at")},
            )

        entry = _pick_entry_for_brand(brand_id)
        if entry and entry.get("products"):
            logger.debug("商品列表命中挑货缓存: %s", brand_id)
            return _build_products_page(
                entry["products"], brand_id, entry.get("brand_name") or brand_id,
                page, page_size, q, type, "",
                extra={
                    "from_cache": True, "source": "pick",
                    "cached_at": entry.get("cached_at"),
                    "cache_days": backend.pick.get_cache_days(),
                    "count": len(entry.get("products") or []),
                },
            )

        # 没有任何缓存 → 只单独爬这一个品牌（搜索列表，不做 MOQ 增强）
        brand = await _resolve_brand(brand_id)
        if not brand:
            raise HTTPException(status_code=404, detail=f"未知品牌 ID：{brand_id}")
        brand_name = brand["brand_name"]
        logger.info("商品列表请求（无缓存 → 单品牌爬取，仅搜索列表）: brand_id=%s brand_name='%s'", brand_id, brand_name)
        try:
            products = await _crawl_brand_products_single(brand_id, brand_name)
        except LoginRequiredError as e:
            logger.warning("商品列表需登录: brand='%s': %s", brand_name, e)
            raise HTTPException(status_code=401, detail=str(e)) from None
        except Exception as e:  # noqa: BLE001
            logger.error("商品列表爬取异常: brand='%s': %s", brand_name, e, exc_info=True)
            raise HTTPException(status_code=503, detail=f"商品数据爬取失败（{brand_name}），请稍后重试") from None
        if not products:
            logger.warning("商品列表爬取返回空: brand='%s'", brand_name)
            raise HTTPException(status_code=503, detail=f"商品数据爬取失败（{brand_name}），请稍后重试")
        entry = _pick_entry_for_brand(brand_id) or {"brand_name": brand_name, "products": products, "cached_at": time.time()}
        return _build_products_page(
            products, brand_id, brand_name, page, page_size, q, type, now_cst(),
            extra={"from_cache": False, "source": "live", "cached_at": entry.get("cached_at"),
                   "cache_days": backend.pick.get_cache_days(), "count": len(products)},
        )


@app.post("/api/brands/{brand_id}/products/refresh")
async def refresh_brand_products(
    brand_id: str,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
):
    """「更新商品」：重爬该品牌商品列表 → 与缓存对比新增/消失 → **只对新增商品做详情页 MOQ 增强**。

    - 已有商品（两次都有）：不做 MOQ 增强，沿用缓存里已修正过的 MOQ / min_buy_number；
    - 新增商品（只在本次爬取里）：按存疑规则做详情页 MOQ 增强（enhance_products_moq 内部过滤 is_moq_suspect）；
    - 消失商品（只在旧缓存里）：从列表移除并在 refresh.removed 里列出；
    - 结果写回挑货缓存（data/pick/<brand_id>.json）与内存缓存；返回首页数据 + refresh 摘要。
    """
    page_size = max(1, min(page_size, MAX_PAGE_SIZE))
    brand = await _resolve_brand(brand_id)
    if not brand:
        raise HTTPException(status_code=404, detail=f"未知品牌 ID：{brand_id}")
    brand_name = brand["brand_name"]
    cache_key = f"products_{brand_id}"

    async with _get_fetch_lock(cache_key):
        old_entry = _pick_entry_for_brand(brand_id)
        mem = cache.get(cache_key)
        if mem and mem.get("products"):
            old_products = mem["products"]
        elif old_entry and old_entry.get("products"):
            old_products = old_entry["products"]
        else:
            old_products = []
        old_attempted = set((old_entry or {}).get("moq_attempted") or [])

        t0 = time.perf_counter()
        try:
            raw = await scraper.fetch_products_by_brand(brand_name)
        except LoginRequiredError as e:
            logger.warning("更新商品需登录: brand='%s': %s", brand_name, e)
            raise HTTPException(status_code=401, detail=str(e)) from None
        except Exception as e:  # noqa: BLE001
            logger.error("更新商品爬取异常: brand='%s': %s", brand_name, e, exc_info=True)
            raise HTTPException(status_code=503, detail=f"商品数据爬取失败（{brand_name}），请稍后重试") from None
        fresh = backend.pick._validate_products(raw or [])
        if not fresh:
            raise HTTPException(status_code=503, detail=f"商品数据爬取失败（{brand_name}）：返回空列表")

        diff = _diff_brand_products(old_products, fresh)
        added_products = diff["added_products"]

        # 只对「新增商品」做 MOQ 增强（已有商品一个详情页请求都不发）
        enhanced = 0
        blocked = 0
        added_suspect_ids: list[str] = []
        if added_products:
            added_suspect_ids = [
                str(p.get("numeric_id") or "") for p in added_products
                if str(p.get("numeric_id") or "") and is_moq_suspect(p)
            ]
            try:
                enhanced, blocked = await scraper.enhance_products_moq(added_products)
            except LoginRequiredError as e:
                logger.warning("更新商品-新增商品MOQ增强需登录: '%s': %s", brand_name, e)
                enhanced, blocked = 0, 0
            except Exception as e:  # noqa: BLE001
                logger.warning("更新商品-新增商品MOQ增强失败（保留搜索值）: '%s': %s", brand_name, str(e)[:150])
            # enhance_products_moq 只处理新增里 is_moq_suspect 的商品；记录已尝试编号避免挑货重复请求
            if added_suspect_ids and enhanced == 0 and blocked == 0:
                # 新增里没有存疑商品 → 不会有详情页请求
                added_suspect_ids = []

        entry = {
            "brand_name": brand_name,
            "products": diff["merged"],
            "cached_at": time.time(),
            "count": len(diff["merged"]),
            "moq_attempted": sorted(old_attempted | set(added_suspect_ids)),
        }
        await asyncio.to_thread(backend.pick.save_brand, brand_id, entry)
        _remember_brand_products(brand_id, brand_name, entry)
        elapsed_ms = round((time.perf_counter() - t0) * 1000, 1)
        logger.info(
            "更新商品完成: '%s' 旧%d → 新%d 件；新增%d（MOQ增强%d，拦截%d） 消失%d 耗时%.0fms",
            brand_name, len(old_products), len(diff["merged"]), len(diff["added_ids"]),
            enhanced, blocked, len(diff["removed_ids"]), elapsed_ms,
        )
        page_obj = _build_products_page(
            diff["merged"], brand_id, brand_name, page, page_size, "", None, now_cst(),
            extra={"from_cache": False, "source": "refresh", "cached_at": entry["cached_at"],
                   "cache_days": backend.pick.get_cache_days(), "count": len(diff["merged"])},
        )
        page_obj["refresh"] = {
            "old_total": len(old_products),
            "new_total": len(diff["merged"]),
            "added_count": len(diff["added_ids"]),
            "removed_count": len(diff["removed_ids"]),
            "added": diff["added_ids"][:50],
            "removed": diff["removed_ids"][:50],
            "enhanced_count": enhanced,
            "blocked": blocked,
            "elapsed_ms": elapsed_ms,
        }
        return page_obj


class ProductDetailRefreshBody(BaseModel):
    """点开商品详情时单独爬该商品（可选传 brand_id 缩小查找范围）。"""
    brand_id: str = Field(default="", max_length=100)


@app.post("/api/products/{product_id}/detail-refresh")
async def refresh_product_detail(product_id: str, body: ProductDetailRefreshBody | None = None):
    """点开某一商品时才单独爬**这一个**商品的详情页（提取真实起订量 MOQ）并写回缓存。

    - 只发 1 次详情页请求（不是品牌级爬取）；
    - 从缓存（内存 / 挑货缓存）里找该商品拿 numeric_id；找不到回 404；
    - 详情页提取到更大的 MOQ 才写回（moq / min_buy_number），并落盘到挑货缓存；
    - 返回 {product_id, brand_id, before, moq, changed, blocked}。
    """
    product_id = (product_id or "").strip()
    if not product_id:
        raise HTTPException(status_code=422, detail="缺少商品编号")
    brand_id = ((body.brand_id if body else "") or "").strip()
    found = _find_cached_product(product_id, brand_id)
    if not found:
        raise HTTPException(status_code=404, detail="该商品不在任何缓存里（请先加载/更新所属品牌商品）")
    bid, brand_name, product, entry = found
    numeric_id = str(product.get("numeric_id") or "")
    if not numeric_id:
        raise HTTPException(status_code=422, detail="该商品缺少 numeric_id，无法抓取详情页")
    before = int(product.get("moq") or 1)
    try:
        moq_map, blocked = await scraper.fetch_detail_moqs([numeric_id], concurrency=1)
    except LoginRequiredError as e:
        raise HTTPException(status_code=401, detail=str(e)) from None
    except Exception as e:  # noqa: BLE001
        logger.warning("单商品详情页抓取失败 %s(%s): %s", product_id, numeric_id, str(e)[:150])
        raise HTTPException(status_code=503, detail="详情页抓取失败，请稍后重试") from None
    moq = int((moq_map or {}).get(numeric_id) or 0)
    changed = False
    if moq > before:
        product["moq"] = moq
        product["min_buy_number"] = max(int(product.get("min_buy_number") or 1), moq)
        changed = True
        # 落盘：把更新后的商品列表写回挑货缓存（entry 可能来自内存缓存，重新取挑货条目确保写的是最新）
        pe = _pick_entry_for_brand(bid)
        if pe is not None:
            attempted = set(pe.get("moq_attempted") or [])
            attempted.add(numeric_id)
            pe["moq_attempted"] = sorted(attempted)
            pe.setdefault("cached_at", entry.get("cached_at") or time.time())
            pe.setdefault("count", len(pe.get("products") or []))
            await asyncio.to_thread(backend.pick.save_brand, bid, pe)
        cache.delete(f"brand_detail_{bid}")
        logger.info("单商品详情页 MOQ 更新: %s %s MOQ %d → %d（brand=%s）", product_id, numeric_id, before, moq, brand_name)
    return {
        "product_id": product_id, "brand_id": bid, "brand_name": brand_name,
        "before": before, "moq": moq if moq > before else before,
        "changed": changed, "blocked": blocked,
    }


class PriceTierInput(BaseModel):
    start: int = Field(ge=1, le=10 ** 7)
    price: float = Field(gt=0, le=1e7, allow_inf_nan=False)


class ProductInput(BaseModel):
    product_id: str = Field(min_length=1, max_length=128)
    product_name: str = Field(default="", max_length=300)
    price: float = Field(gt=0, le=1e7, allow_inf_nan=False)
    moq: int = Field(default=1, ge=1, le=10 ** 7)
    step: int = Field(default=1, ge=1, le=10 ** 7)  # 购买步长：可买数量 = moq + k*step
    stock: int | None = Field(default=None, ge=0, le=10 ** 9)  # None = 库存未知（结果标注估算）
    price_tiers: list[PriceTierInput] | None = None
    product_url: str = Field(default="", max_length=500)
    brand_name: str = Field(default="", max_length=100)
    # 商品品类（用于券的品类范围校验）：product_type 为立创原生分类名（如 "贴片电容(MLCC)"），product_type_code 为分类编码
    product_type: str = Field(default="", max_length=100)
    product_type_code: str = Field(default="", max_length=50)


class CalculateRequest(BaseModel):
    products: list[ProductInput] = Field(min_length=1, max_length=500)
    # 方式一（推荐）：按真实优惠券计算（coupon_id 来自 /api/brands 的 coupons[*].coupon_id）
    coupon_id: str | None = Field(default=None, max_length=128)
    # 方式二（手动门槛，兼容旧调用）：threshold 必填；coupon_amount 省略表示优惠未知（只给估算）
    threshold: float | None = Field(default=None, gt=0, le=1e7, allow_inf_nan=False)
    coupon_amount: float | None = Field(default=None, ge=0, le=1e7, allow_inf_nan=False)


# 计算并发上限：同时最多 2 个 CPU 计算任务在算；其余请求排队等待（最多 _CALC_QUEUE_TIMEOUT 秒），
# 等不到槽位才返回 429（避免瞬间突发并发全部被拒，也避免占满线程池 / 长时间占用）
_CALC_SEMAPHORE = asyncio.Semaphore(2)
_CALC_QUEUE_TIMEOUT = 2.0


def _find_coupon(coupon_id: str) -> dict | None:
    """按 coupon_id 在当前券数据里查券（先查品牌聚合的 coupons，再兜底查 coupons_all）。"""
    cid = (coupon_id or "").strip()
    if not cid:
        return None
    brands_data = cache.get("brands") or {}
    for b in brands_data.get("brands") or []:
        for c in b.get("coupons") or []:
            if str(c.get("coupon_id")) == cid:
                return {**c, "brand_name": c.get("brand_name") or b.get("brand_name") or ""}
    coupons_all = cache.get("coupons_all") or {}
    for c in coupons_all.get("coupons") or []:
        if str(c.get("coupon_id")) == cid:
            brand = str(c.get("brand_name") or "").strip()
            if not brand:
                return None
            catalog_names = str(c.get("catalog_names") or "").strip()
            return {
                "coupon_id": cid,
                "coupon_name": c.get("coupon_name") or "",
                "amount": float(c.get("coupon_amount") or 0),
                "threshold": float(c.get("min_order_money") or 0),
                "brand_name": brand,
                "brand_names_raw": c.get("brand_names_raw") or "",
                "brand_ids": c.get("brand_ids") or "",
                "catalog_names": catalog_names,
                "catalog_ids": c.get("catalog_ids") or "",
                "target_url": c.get("target_url") or "",
                "scope": "brand" if not catalog_names else "brand+catalog",
            }
    return None


def _norm_brand(s: str) -> str:
    return re.sub(r"\s+", "", (s or "")).casefold()


def _split_scope_tokens(raw: str) -> list[str]:
    """把券的 catalog_names / catalog_ids 拆成规范化的 token 列表。"""
    return [t for t in (re.sub(r"\s+", "", x).casefold() for x in re.split(r"[,，、;；|/\s]+", raw or "")) if t]


def _product_in_coupon_catalog(coupon: dict, p: dict) -> bool | None:
    """校验收到的商品是否在券的品类范围内（04）。

    券没有品类限制（catalog_names/catalog_ids 均为空）→ 返回 True（仅品牌范围）。
    有品类限制：
      - 券的 catalog_ids 与商品 product_type_code 精确相等 → True；
      - 券的品类名 token 与商品 product_type（规范化后）互为包含 → True；
      - 商品缺少品类信息（product_type / product_type_code 均为空）→ None（无法确认）；
      - 其余 → False。
    """
    names = _split_scope_tokens(str(coupon.get("catalog_names") or ""))
    ids = _split_scope_tokens(str(coupon.get("catalog_ids") or ""))
    if not names and not ids:
        return True
    ptype = _norm_brand(p.get("product_type") or "")
    pcode = _norm_brand(p.get("product_type_code") or "")
    if ids and pcode and pcode in ids:
        return True
    if names and ptype:
        for t in names:
            if t and (t in ptype or ptype in t):
                return True
    if not ptype and not pcode:
        return None  # 商品没有品类信息，无法确认
    return False


@app.post("/api/calculate")
async def calculate(req: CalculateRequest):
    """凑单计算：优先按真实优惠券（coupon_id）；也支持手动门槛（threshold）。

    - 券模式：门槛/减免取自服务端券数据（不信任客户端金额）；只计入券适用品牌内的商品，
      范围外商品放进 excluded_products 且不计入门槛；
    - 金额口径：total_price 商品总价 / excess_amount 超门槛金额 /
      discount_amount 实际减免 / payable 券后应付；未知优惠时 discount_amount、payable 为 null；
    - 计算在线程池执行并限制并发，预算耗尽返回近似解（approximate=true）。
    """
    # ---------- 1) 解析门槛与优惠 ----------
    coupon = None
    if req.coupon_id:
        coupon = _find_coupon(req.coupon_id)
        if coupon is None:
            raise HTTPException(status_code=404, detail="优惠券不存在或已过期，请刷新券列表后重试")
        try:
            threshold = float(coupon["threshold"])
            amount: float | None = float(coupon["amount"])
        except (KeyError, TypeError, ValueError):
            raise HTTPException(status_code=422, detail="优惠券数据不完整，无法计算") from None
        if threshold <= 0:
            raise HTTPException(status_code=422, detail="该优惠券门槛无效，无法计算")
        mode = "coupon"
    elif req.threshold is not None:
        threshold = float(req.threshold)
        amount = float(req.coupon_amount) if req.coupon_amount is not None else None
        mode = "manual"
    else:
        raise HTTPException(status_code=422, detail="缺少计算条件：请提供 coupon_id（推荐）或 threshold")

    # ---------- 2) 券适用范围过滤（范围外商品不计入门槛） ----------
    products = [p.model_dump() for p in req.products]
    excluded_products: list[dict] = []
    if mode == "coupon":
        scope_brand = _norm_brand(coupon.get("brand_name") or "")
        catalog_label = str(coupon.get("catalog_names") or "").strip()
        eligible = []
        for p in products:
            pb = _norm_brand(p.get("brand_name") or "")
            if not pb:
                excluded_products.append({"product_id": p.get("product_id"), "reason": "商品缺少品牌信息，无法确认券适用范围"})
                continue
            if scope_brand and pb != scope_brand:
                excluded_products.append({"product_id": p.get("product_id"), "reason": f"不在券适用品牌「{coupon.get('brand_name')}」内"})
                continue
            in_cat = _product_in_coupon_catalog(coupon, p)
            if in_cat is False:
                excluded_products.append({"product_id": p.get("product_id"), "reason": f"不在券适用品类「{catalog_label}」内"})
                continue
            if in_cat is None:
                excluded_products.append({"product_id": p.get("product_id"), "reason": f"商品缺少品类信息，无法确认是否在券适用品类「{catalog_label}」内"})
                continue
            eligible.append(p)
        products = eligible

    if not products:
        raise HTTPException(status_code=422, detail="没有可参与计算的有效商品（均不在券适用范围内）")

    # ---------- 3) 计算（线程池 + 并发上限 + 排队等待，不阻塞事件循环） ----------
    try:
        await asyncio.wait_for(_CALC_SEMAPHORE.acquire(), timeout=_CALC_QUEUE_TIMEOUT)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=429, detail="凑单计算繁忙，请稍后重试") from None
    try:
        try:
            res = await asyncio.to_thread(solve_combo, products, threshold)
        except ComboInputError as e:
            raise HTTPException(status_code=422, detail=str(e)) from None
        except Exception:  # noqa: BLE001
            logger.exception("凑单计算异常")
            raise HTTPException(status_code=500, detail="凑单计算异常，请查看服务日志") from None
    finally:
        _CALC_SEMAPHORE.release()

    # ---------- 4) 金额口径 ----------
    thr_d = Decimal(str(threshold)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total_d = Decimal(str(res.get("total_price") or 0)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    # solve_combo 直接以“分位小计”为状态求解（小计按分四舍五入后再比较门槛），这里无需再补偿舍入
    meet = res["status"] in ("optimal", "timeout") and bool(res.get("items")) and total_d >= thr_d
    excess_d = (total_d - thr_d) if meet else Decimal("0.00")
    discount_d: Decimal | None = None
    if meet and amount is not None:
        discount_d = min(Decimal(str(amount)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), total_d)
    payable_d = (total_d - discount_d) if (discount_d is not None and meet) else None

    # 估算标记：近似解（预算耗尽）或含库存未知商品 → estimated=true（界面展示“含估算项”徽标）
    estimated = bool(res.get("approximate")) or any(bool(it.get("estimated")) for it in res.get("items") or [])
    combo = None
    if meet:
        combo = {
            "items": res["items"],
            "total_price": float(total_d),
            "excess_amount": float(excess_d),
            "discount_amount": float(discount_d) if discount_d is not None else None,
            "payable": float(payable_d) if payable_d is not None else None,
            "meet_threshold": True,
            "estimated": estimated,
        }
    resp = {
        "mode": mode,
        "status": res["status"],
        "combinations": [combo] if combo else [],
        "best_combination": 0 if combo else -1,
        "threshold": float(thr_d),
        "coupon_amount": float(amount) if amount is not None else None,
        "discount_known": amount is not None,
        "coupon": {
            "coupon_id": coupon.get("coupon_id"), "coupon_name": coupon.get("coupon_name"),
            "brand_name": coupon.get("brand_name"), "threshold": float(thr_d),
            "amount": float(amount) if amount is not None else None,
            "scope": coupon.get("scope", "brand"), "catalog_names": coupon.get("catalog_names") or "",
        } if coupon else None,
        "excluded_products": excluded_products + [
            {"product_id": x.get("product_id"), "reason": x.get("reason")} for x in res.get("excluded") or []
        ],
        "eligible_count": len(products),
        "proven_infeasible": bool(res.get("proven_infeasible")),
        "approximate": bool(res.get("approximate")),
        "estimated": estimated,
        "message": res.get("message") or "",
        "elapsed_ms": res.get("elapsed_ms"),
    }
    logger.info("凑单计算: mode=%s 商品%d件 门槛¥%.2f 状态=%s 总价¥%.2f 耗时%.1fms",
                mode, len(products), threshold, res["status"], float(total_d), float(res.get("elapsed_ms") or 0))
    return resp


@app.get("/api/brands/{brand_id}/detail")
async def get_brand_detail(brand_id: str):
    """品牌详情：由合法爬取的券数据 + 商品数据聚合生成品牌画像
    （含类型分布/封装分布/数据手册覆盖/简介，不访问 robots 禁止的品牌页）"""
    cache_key = f"brand_detail_{brand_id}"
    cached = cache.get(cache_key)
    if cached:
        logger.debug("品牌详情命中缓存: %s (%s)", brand_id, cached.get("last_updated"))
        return cached

    # 品牌基础信息（内存里没有品牌列表时会自动拉取一次）
    brand = await _resolve_brand(brand_id)
    if not brand:
        raise HTTPException(status_code=404, detail="Brand not found")

    # 商品数据只读缓存（内存 → 挑货缓存）；不在详情接口里爬商品：
    # 只有「挑货」/ 点开品牌（无缓存时）/ 更新商品 才会爬
    products = _cached_brand_products(brand_id)
    if not products:
        raise HTTPException(status_code=404, detail="该品牌商品尚未缓存：点开品牌后点「更新商品」，或先执行挑货")

    # 聚合画像
    type_map: dict[str, int] = {}
    datasheet_count = 0
    min_price = None
    max_price = None
    total_stock = 0
    for p in products:
        pt = p.get("product_type") or "其他"
        type_map[pt] = type_map.get(pt, 0) + 1
        if p.get("datasheet_url"):
            datasheet_count += 1
        price = p.get("price") or 0
        if min_price is None or price < min_price:
            min_price = price
        if max_price is None or price > max_price:
            max_price = price
        total_stock += p.get("stock") or 0

    result = {
        "brand": brand,
        "intro": brand.get("brand_intro") or "",
        "product_count": len(products),
        "type_distribution": sorted(type_map.items(), key=lambda x: -x[1])[:12],
        "datasheet_count": datasheet_count,
        "price_range": [round(min_price, 4), round(max_price, 4)] if min_price is not None else [],
        "total_stock": total_stock,
        "last_updated": now_cst(),
    }
    cache.set(cache_key, result, ttl=DETAIL_TTL)
    logger.info("品牌详情聚合完成: %s 商品%d件 类型%d类 手册%d件",
                brand["brand_name"], len(products), len(type_map), datasheet_count)
    return result


@app.get("/api/brands/recommended")
async def get_recommended_brands():
    """品牌推荐（只读缓存，零网络爬取）：内存 → 24h 分析缓存 → 由挑货缓存里的商品数据派生。

    首次打开只拉品牌列表，不会为了推荐去逐品牌采样商品（旧实现会爬 355 个品牌的第一页，几十分钟）。
    没有任何挑货缓存时返回空列表 + 明确提示：先「挑货」缓存商品（或更新某个品牌商品后再试）。
    """
    cached = cache.get("brands_recommended")
    if cached:
        return cached

    brands_data = cache.get("brands")
    if not brands_data:
        try:
            brands_data = await get_brands()
        except Exception as e:  # noqa: BLE001
            logger.warning("推荐品牌：品牌列表不可用: %s", str(e)[:120])
            brands_data = {}
    brands = (brands_data or {}).get("brands") or []
    if not brands:
        return {"recommended": [], "total_analyzed": 0, "built_at": None, "error": "品牌列表为空，暂无推荐数据"}

    # 1) 已有分析缓存（24h 落盘，按 brand_name 对齐 brand_id；不访问网络）
    prev = backend.brand_analysis.cached_analysis(brands)
    if prev and prev.get("recommended"):
        built = prev.get("built_at")
        payload = {
            "recommended": prev["recommended"][:30],
            "total_analyzed": prev.get("total_analyzed") or len(prev["recommended"]),
            "built_at": datetime.fromtimestamp(built, CST).isoformat() if built else now_cst(),
            "source": "analysis_cache",
        }
        cache.set("brands_recommended", payload, ttl=3600)
        logger.info("推荐品牌返回: Top%d（分析缓存）", len(payload["recommended"]))
        return payload

    # 2) 由挑货缓存里的商品数据算指标（零网络）
    try:
        pick_brands = backend.pick.load_cache().get("brands") or {}
    except Exception as e:  # noqa: BLE001
        logger.warning("推荐品牌：读取挑货缓存失败: %s", str(e)[:120])
        pick_brands = {}
    analysis = backend.brand_analysis.build_brand_analysis_from_cache(pick_brands, brands)
    recommended = analysis.get("recommended") or []
    if recommended:
        payload = {
            "recommended": recommended[:30],
            "total_analyzed": analysis.get("total_analyzed") or len(recommended),
            "built_at": now_cst(),
            "source": "pick_cache",
        }
        cache.set("brands_recommended", payload, ttl=3600)
        logger.info("推荐品牌返回: Top%d（由挑货缓存派生，零网络）", len(payload["recommended"]))
        return payload

    # 3) 没有挑货缓存：空结果 + 提示（短缓存，避免每次请求重扫缓存）
    payload = {
        "recommended": [], "total_analyzed": 0, "built_at": None,
        "error": "暂无推荐数据：请先执行「挑货」缓存商品（或点开某个品牌点「更新商品」后再试）",
    }
    cache.set("brands_recommended", payload, ttl=int(_REC_EMPTY_TTL))
    return payload


@app.get("/api/coupons")
async def get_coupons():
    """全量优惠券数据（自动页数识别 + 分区统计）"""
    cached = cache.get("coupons_all")
    if cached:
        logger.debug("全量优惠券命中缓存 (%s)", cached.get("last_updated"))
        return cached

    try:
        data = await scraper.fetch_coupons()
        if data.get("coupons"):
            cache.set("coupons_all", data)
            logger.info("全量优惠券接口返回: 共%d条 分区%d个 页数%d",
                        len(data["coupons"]), len(data.get("partitions", [])), data.get("pages_scanned", 0))
            return data
        logger.warning("全量优惠券爬取返回空数据")
    except Exception as e:
        logger.error("全量优惠券爬取异常: %s", e, exc_info=True)

    # 失败不写入缓存（避免一次失败导致后续 5 分钟都返回空）；返回 source=error 供前端区分
    return {
        "coupons": [],
        "partitions": [],
        "total_count": 0,
        "sample_partition": {},
        "pages_scanned": 0,
        "source": "error",
    }


@app.post("/api/refresh")
async def refresh():
    """强制刷新缓存"""
    cache.clear()
    logger.info("缓存已清空")
    return {"status": "ok", "message": "Cache cleared", "timestamp": now_cst()}


@app.get("/api/health")
async def health():
    return {"status": "ok", "timestamp": now_cst()}


@app.get("/api/cookies")
async def get_cookies(request: Request):
    """Cookie 状态查询（01）：只返回界面需要的元信息与时间，绝不返回 Cookie 值。

    - jar：cookies.json（Playwright storage_state）中各 Cookie 的名称/域/路径/过期/属性
    - request_count：当前请求携带的 Cookie 数量（仅计数）
    """
    jar = backend.cookies.load_cookies()
    jar_cookies: list[dict] = []
    if jar:
        for c in jar.get("cookies", []):
            expires = c.get("expires")
            jar_cookies.append({
                "name": c.get("name", ""),
                "domain": c.get("domain", ""),
                "path": c.get("path", ""),
                "expires": expires if isinstance(expires, (int, float)) else None,
                "secure": bool(c.get("secure", False)),
                "httpOnly": bool(c.get("httpOnly", False)),
                "source": "jar",
            })
    return {
        "cookies": jar_cookies,
        "jar_count": len(jar_cookies),
        "request_count": len(request.cookies),
        "jar_file_exists": jar is not None,
    }


# ===== 登录 Cookie 后台任务（验证 / 清除并获取最新） =====
_COOKIE_TASKS: dict[str, dict] = {}
_COOKIE_TASK_LOCK = threading.Lock()


def _start_cookie_task(runner, start_msg: str) -> str:
    """在后台线程执行 Cookie 异步任务（验证或获取登录态），返回任务 ID 供轮询

    runner 返回 (path, count, result) 三元组；兼容旧签名（返回 2 元组）。
    result 为附加结构（如验证结果 dict），存入任务供前端展示。
    """
    task_id = f"{int(time.time() * 1000)}"
    task: dict = {
        "status": "running",
        "messages": [start_msg],
        "count": None,
        "path": None,
        "error": None,
        "result": None,
    }
    with _COOKIE_TASK_LOCK:
        _COOKIE_TASKS[task_id] = task
        # 仅保留最近 5 个任务，防止字典无限增长
        if len(_COOKIE_TASKS) > 5:
            for k in list(_COOKIE_TASKS)[:-5]:
                _COOKIE_TASKS.pop(k, None)

    def _run():
        def progress(msg: str):
            with _COOKIE_TASK_LOCK:
                task["messages"].append(msg)

        try:
            out = runner(progress)
            if isinstance(out, tuple) and len(out) == 3:
                path, count, result = out
            else:
                path, count = out
                result = None
            with _COOKIE_TASK_LOCK:
                task["status"] = "done"
                task["count"] = count
                task["path"] = str(path) if path else None
                task["result"] = result
        except Exception as e:  # noqa: BLE001
            with _COOKIE_TASK_LOCK:
                task["status"] = "error"
                task["error"] = str(e)

    threading.Thread(target=_run, daemon=True).start()
    return task_id


def _cookie_task_status(task_id: str) -> dict:
    with _COOKIE_TASK_LOCK:
        task = _COOKIE_TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return {
        "status": task["status"],
        "messages": task["messages"],
        "count": task["count"],
        "path": task["path"],
        "error": task["error"],
        "result": task["result"],
    }


@app.get("/api/cookies/status")
async def get_cookies_status():
    """登录态概览：静态快速判定（不发起网络探测，供打开面板时即时展示）"""
    jar = backend.cookies.load_cookies()
    result = backend.cookies._static_validate(jar)
    path = backend.cookies.DEFAULT_COOKIE_FILE
    lcsc_domains = (
        sorted(
            {
                (c.get("domain") or "")
                for c in jar.get("cookies", [])
                if backend.cookies.is_lcsc_cookie(c)
            }
        )
        if jar
        else []
    )
    return {
        "exists": jar is not None,
        "count": len(jar.get("cookies", [])) if jar else 0,
        "lcsc_count": result["lcsc_count"],
        "login_count": result["login_count"],
        "domains": lcsc_domains,
        "last_export": path.stat().st_mtime if path.exists() else None,
        "earliest_expiry": result["earliest_expiry"],
        "valid": result["valid"],
        "reason": result["reason"],
        "detail": result["detail"],
    }


@app.post("/api/cookies/open-login")
async def open_cookie_login_page():
    """用 Chrome（其次 Edge）显式打开立创登录页（不依赖、也不修改系统默认浏览器）。

    前端「获取Cookie」按钮改为调用本接口，而不是 window.open()：登录态从 Chrome 配置目录导出，
    走系统默认浏览器（例如 QQ 浏览器）登录不会更新 Chrome 的 Cookie，导出仍是旧登录态。
    """
    try:
        info = await asyncio.to_thread(backend.cookies.open_login_page)
    except Exception as e:  # noqa: BLE001
        logger.warning("打开登录页失败: %s", e)
        raise HTTPException(status_code=500, detail=f"打开登录页失败: {str(e)[:160]}") from None
    return info


@app.post("/api/cookies/validate")
async def start_cookie_validate():
    """后台并行验证当前登录 Cookie：静态有效期 + 动态探测立创商城会话

    与"获取最新 Cookie"任务相互独立（各自持锁写日志、读文件），可并行运行互不干扰。
    """
    task_id = _start_cookie_task(
        lambda progress: backend.cookies._run_validate_async(progress),
        "正在启动登录态验证...",
    )
    return {"task_id": task_id, "status": "running"}


@app.get("/api/cookies/validate/{task_id}")
async def get_cookie_validate_status(task_id: str):
    return _cookie_task_status(task_id)


@app.post("/api/cookies/acquire")
async def start_cookie_acquire():
    """清除旧 Cookie 并获取最新登录态（备份→导出→原子替换，失败自动恢复）

    获取成功后自动探测商品详情页：确认登录态被站点接受（未被 checkbot 反爬
    拦截），探测结果随任务 result 返回，前端据此提示用户是否需要重新登录。
    """

    def _runner(progress):
        path, count = backend.cookies.acquire_latest_cookies(
            progress=progress, verbose=False
        )
        # 立即刷新全局爬虫实例的登录态，使新获取的 Cookie 无需重启后端即可生效
        scraper.reload_cookies()
        progress("正在探测详情页登录态（检查是否被站点反爬拦截）...")
        try:
            probe = asyncio.run(backend.cookies.probe_detail_auth())
        except Exception as e:  # noqa: BLE001
            probe = {"auth_blocked": None, "url": "", "detail": f"详情页探测异常: {str(e)[:100]}"}
        if probe.get("auth_blocked") is True:
            progress("警告：登录态未被详情页接受（站点仍要求登录），商品起订量（MOQ）将无法提取")
        else:
            progress(probe.get("detail") or "详情页探测完成")
        return path, count, probe

    task_id = _start_cookie_task(_runner, "正在启动 Cookie 获取...")
    return {"task_id": task_id, "status": "running"}


@app.get("/api/cookies/acquire/{task_id}")
async def get_cookie_acquire_status(task_id: str):
    return _cookie_task_status(task_id)


# ===== 挑货（全品牌商品预取 + 24h 本地缓存） =====
_PICK_TASK: dict = {}
_PICK_LOCK = threading.Lock()


def _empty_pick_task() -> dict:
    """未启动过挑货任务时的默认状态（前端依赖这些字段渲染）"""
    return {
        "task_id": "",
        "status": "idle",
        "total": 0,
        "done": 0,
        "cached": 0,
        "failed": 0,
        "current": None,
        "progress": 0,
        "messages": [],
        "errors": [],
        "started_at": None,
        "finished_at": None,
        "cancel_requested": False,
        # 最近一次心跳时间戳（worker 每 5s 刷新一次；长时间未更新=任务疑似假死停滞）
        "last_heartbeat": None,
        "summary": None,
        "error": None,
        "login_required": False,
        "login_message": None,
        "interrupted_brand": None,
    }


def _pick_state() -> dict:
    with _PICK_LOCK:
        return dict(_PICK_TASK)


class PickStartBody(BaseModel):
    """挑货启动参数"""
    force: bool = False


@app.post("/api/pick/start")
async def start_pick(body: PickStartBody | None = None):
    """启动挑货：批量爬取全部优惠品牌（排除大额券专区）商品并写入 24h 缓存

    force=true 时忽略有效期内缓存强制重新爬取（用于重新获取 Cookie 后
    重跑 MOQ 增强，否则命中缓存的品牌会被跳过）。
    """
    global _PICK_TASK
    force = bool(body and body.force)
    with _PICK_LOCK:
        if _PICK_TASK.get("status") == "running":
            return {"task_id": _PICK_TASK["task_id"], "status": "running", "already": True}
        task_id = f"{int(time.time() * 1000)}"
        _PICK_TASK = _empty_pick_task()
        _PICK_TASK.update(
            task_id=task_id,
            status="running",
            messages=["正在启动挑货..."],
            started_at=time.time(),
        )
        task = _PICK_TASK

    def _run():
        def progress(info: dict):
            with _PICK_LOCK:
                task.update(info)
                if info.get("message"):
                    task["messages"].append(info["message"])

        def should_cancel() -> bool:
            with _PICK_LOCK:
                return bool(task.get("cancel_requested"))

        try:
            summary = asyncio.run(backend.pick.run_pick_task(progress, should_cancel, force=force))
            with _PICK_LOCK:
                task["status"] = "done"
                task["summary"] = summary
                task["finished_at"] = time.time()
        except Exception as e:  # noqa: BLE001
            logger.error("挑货任务异常: %s", e, exc_info=True)
            with _PICK_LOCK:
                task["status"] = "error"
                task["error"] = str(e)
                task["finished_at"] = time.time()

    threading.Thread(target=_run, daemon=True).start()
    return {"task_id": task_id, "status": "running"}


@app.post("/api/pick/stop")
async def stop_pick():
    """请求停止挑货（当前品牌处理完毕后停止；已缓存品牌保留，下次启动自动续爬）"""
    with _PICK_LOCK:
        if _PICK_TASK.get("status") == "running":
            _PICK_TASK["cancel_requested"] = True
            return {"status": "cancelling"}
    return {"status": "idle"}


@app.post("/api/pick/clear")
async def clear_pick_cache():
    """清除全部挑货缓存（磁盘文件 + 内存缓存 + 搜索索引），下次挑货全量重爬。

    挑货任务运行中禁止清理（返回 409）：否则任务手里的旧数据会在下一次落盘时把
    缓存又写回去（"清空后复活"）。请先停止挑货并等待任务退出后再清理。
    """
    with _PICK_LOCK:
        if _PICK_TASK.get("status") == "running":
            raise HTTPException(status_code=409, detail="挑货任务正在运行，请先点击「停止挑货」并等待任务退出后再清理缓存")
        cleared = backend.pick.clear_cache()
        backend.search.invalidate_index()
    return {"cleared_brands": cleared}


@app.get("/api/pick/status")
async def get_pick_status():
    """挑货任务状态 + 缓存概况（已缓存品牌数/商品数/有效期）"""
    st = _pick_state()
    if not st:
        st = _empty_pick_task()
    ov = backend.pick.overview()
    return {**st, "cache": ov}


@app.get("/api/pick/config")
async def get_pick_config():
    """读取挑货缓存有效期配置（天）"""
    return {"cache_days": backend.pick.get_cache_days()}


class PickConfigBody(BaseModel):
    cache_days: int


@app.post("/api/pick/config")
async def set_pick_config(body: PickConfigBody):
    """保存挑货缓存有效期配置（天，范围 1-30），持久化到磁盘，重启后保持"""
    return backend.pick.set_cache_days(body.cache_days)


@app.get("/api/pick/{brand_id}/products")
async def get_pick_brand_products(
    brand_id: str,
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
    q: str = "",
    type: str | None = None,
):
    """挑货缓存即时读取（分页按需加载）：已缓存品牌直接返回当前页商品（无需重新爬取）"""
    page_size = max(1, min(page_size, MAX_PAGE_SIZE))
    data = backend.pick.load_cache()
    entry = data.get("brands", {}).get(brand_id)
    if not entry:
        raise HTTPException(status_code=404, detail="该品牌暂无挑货缓存")
    return _build_products_page(
        entry.get("products", []),
        brand_id,
        entry.get("brand_name", ""),
        page,
        page_size,
        q,
        type,
        "",
        extra={
            "cached_at": entry.get("cached_at"),
            "cache_days": backend.pick.get_cache_days(),
            "count": len(entry.get("products") or []),
        },
    )


# ===== 商品搜索（全站跨品牌，基于挑货缓存） =====

@app.get("/api/search/suggest")
async def get_search_suggest(q: str = ""):
    """搜索建议：按关键词模糊匹配相关分类与品牌（前缀优先，按商品量排序）"""
    return backend.search.suggest(q)


@app.get("/api/search")
async def search_products(
    q: str = "",
    group: str = "",
    category: str = "",
    brand: str = "",
    spec: str = "",
    sort: str = "relevance",
    page: int = 1,
    page_size: int = 20,
    price_min: str = "",
    price_max: str = "",
    cap_min: str = "",
    cap_max: str = "",
    volt_min: str = "",
    volt_max: str = "",
    ohm_min: str = "",
    ohm_max: str = "",
    hz_min: str = "",
    hz_max: str = "",
    amp_min: str = "",
    amp_max: str = "",
    watt_min: str = "",
    watt_max: str = "",
    gap_min: str = "",
    gap_max: str = "",
):
    """跨品牌商品搜索：关键词 + 分类（粗/细）+ 品牌 + 规格 + 价格/参数区间过滤，支持排序与分页

    区间参数：price_min/price_max 为价格（元）；{key}_min/{key}_max 为参数区间，
    值支持带单位字符串（如 "100nf"/"10uf"/"6.3v"/"4.7kΩ"）。
    """
    page_size = max(1, min(page_size, MAX_PAGE_SIZE))
    return backend.search.search(
        q=q, group=group, category=category, brand=brand, spec=spec,
        sort=sort, page=page, page_size=page_size,
        price_min=price_min, price_max=price_max,
        cap_min=cap_min, cap_max=cap_max,
        volt_min=volt_min, volt_max=volt_max,
        ohm_min=ohm_min, ohm_max=ohm_max,
        hz_min=hz_min, hz_max=hz_max,
        amp_min=amp_min, amp_max=amp_max,
        watt_min=watt_min, watt_max=watt_max,
        gap_min=gap_min, gap_max=gap_max,
    )


# ==================== 元器件库 .md 导出 ====================
from backend.export_md import build_coupon_map, build_full_markdown, build_markdown, collect_all_products, _money

_DATA_DIR = DATA_DIR
_EXPORT_DIR = _DATA_DIR / "exports"


# 与 /api/search 相同的筛选参数（用于"导出当前筛选结果"；全空则导出全量商品库）
class ExportMarkdownRequest(BaseModel):
    q: str = ""
    group: str = ""
    category: str = ""
    brand: str = ""
    spec: str = ""
    sort: str = "relevance"
    price_min: str = ""
    price_max: str = ""
    cap_min: str = ""
    cap_max: str = ""
    volt_min: str = ""
    volt_max: str = ""
    ohm_min: str = ""
    ohm_max: str = ""
    hz_min: str = ""
    hz_max: str = ""
    amp_min: str = ""
    amp_max: str = ""
    watt_min: str = ""
    watt_max: str = ""
    gap_min: str = ""
    gap_max: str = ""


# 这些字段只是排序/展示默认值，不代表"筛选"——仅出现它们时仍按全量导出
_EXPORT_NON_FILTER_DEFAULTS = {"sort": "relevance"}


def _export_filters(req: "ExportMarkdownRequest | None") -> dict:
    """从请求体中提取真正的筛选条件。

    过滤掉空值以及默认排序（relevance）——它们不是筛选条件。
    返回空 dict 表示"全量导出"。
    """
    if req is None:
        return {}
    params = req.model_dump()  # Pydantic v2：model_dump（不再用已弃用的 dict()）
    filters: dict = {}
    for k, v in params.items():
        if v is None or v == "":
            continue
        if k in _EXPORT_NON_FILTER_DEFAULTS and v == _EXPORT_NON_FILTER_DEFAULTS[k]:
            continue
        filters[k] = v
    return filters


@app.post("/api/export/markdown")
async def export_markdown(req: ExportMarkdownRequest | None = None):
    """导出 .md：无请求体 / 空对象 / 仅默认排序 → 全量导出；带任一真实筛选条件 → 导出全部匹配页。

    - 全量：收集挑货缓存里的全部商品（按 product_id 去重）；
    - 筛选：对 /api/search 的全部匹配页翻页收集，再按 product_id 去重，保证不漏页不重复。
    """
    try:
        filters = _export_filters(req)
        if filters:
            products: list[dict] = []
            seen_ids: set[str] = set()
            page = 1
            while True:
                r = backend.search.search(**filters, page=page, page_size=MAX_PAGE_SIZE)
                for p in r["products"]:
                    pid = str(p.get("product_id") or "")
                    if pid and pid in seen_ids:
                        continue
                    if pid:
                        seen_ids.add(pid)
                    products.append(p)
                if page >= r["total_pages"] or not r["products"]:
                    break
                page += 1
            title = f"立创商城元器件搜索结果导出（{len(products)} 件）"
            scope = "filtered"
        else:
            raw_products = collect_all_products()
            products = []
            seen_ids = set()
            for p in raw_products:
                pid = str(p.get("product_id") or "")
                if pid and pid in seen_ids:
                    continue
                if pid:
                    seen_ids.add(pid)
                products.append(p)
            title = "立创商城元器件库导出"
            scope = "full"
        coupon_map = await _ensure_coupon_map()
        md = build_markdown(products, coupon_map, title)
        _EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        fname = f"元器件库_{datetime.now(CST).strftime('%Y%m%d_%H%M%S_%f')}.md"
        path = _EXPORT_DIR / fname
        path.write_text(md, encoding="utf-8")
        logger.info("导出成功: %s (%s %d 件, %.1f KB)", fname, scope, len(products), len(md.encode("utf-8")) / 1024)
        return {
            "filename": fname,
            "download_url": f"/api/export/download/{fname}",
            "count": len(products),
            "size": len(md.encode("utf-8")),
            "scope": scope,
            "filters": filters,
        }
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        logger.exception("导出失败")
        raise HTTPException(status_code=500, detail="导出失败，请查看服务日志")


async def _ensure_coupon_map() -> dict:
    """获取品牌优惠券映射：优先从缓存，缓存为空时尝试爬取"""
    cached = cache.get("coupons_all")
    if cached and cached.get("coupons"):
        return build_coupon_map(cached["coupons"])
    try:
        data = await scraper.fetch_coupons()
        if data and data.get("coupons"):
            cache.set("coupons_all", data)
            return build_coupon_map(data["coupons"])
    except Exception as e:
        logger.warning("优惠券爬取失败（导出将不带优惠额度）: %s", e)
    return {}


@app.post("/api/export/full")
async def export_full():
    """全站数据导出：全量商品库按品牌分组，优惠额度仅在品牌头部展示"""
    try:
        _EXPORT_DIR.mkdir(parents=True, exist_ok=True)
        all_products = collect_all_products()
        coupon_map = await _ensure_coupon_map()
        md = build_full_markdown(all_products, coupon_map, "立创商城全站商品数据")
        fname = f"全站数据_{datetime.now(CST).strftime('%Y%m%d_%H%M%S_%f')}.md"
        path = _EXPORT_DIR / fname
        path.write_text(md, encoding="utf-8")
        brand_count = len({p.get("brand_name", "") for p in all_products})
        logger.info("全站导出成功: %s (%d 品牌, %d 商品, %.1f KB)", fname, brand_count, len(all_products), len(md.encode("utf-8")) / 1024)
        return {
            "filename": fname,
            "download_url": f"/api/export/download/{fname}",
            "brand_count": brand_count,
            "product_count": len(all_products),
            "size": len(md.encode("utf-8")),
        }
    except HTTPException:
        raise
    except Exception:  # noqa: BLE001
        logger.exception("全站导出失败")
        raise HTTPException(status_code=500, detail="全站导出失败，请查看服务日志")


def _get_brand_data() -> list[dict]:
    """从缓存获取品牌列表（含 coupon 字段）；缓存为空时从挑货缓存兜底"""
    try:
        cached = cache.get("brands")
        if cached:
            return cached.get("brands", [])
    except Exception:
        pass
    # 兜底：从挑货缓存提取品牌名+商品量
    try:
        import json
        p = DATA_DIR / "pick_cache.json"
        if p.is_file():
            raw = json.loads(p.read_text(encoding="utf-8"))
            brands = raw.get("brands", {})
            return [{"brand_name": b.get("brand_name", ""), "product_count": len(b.get("products", [])), "coupon_amount": 0} for b in brands.values()]
    except Exception:
        pass
    return []


def _get_brand_analysis() -> dict:
    """从缓存获取品牌分析结果"""
    try:
        path = _DATA_DIR / "brand_analysis.json"
        if path.is_file():
            import json
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return {}


def _get_pick_stats() -> dict:
    """挑货统计"""
    try:
        c = pick.load_cache()
        brands = c.get("brands", {})
        failed = c.get("failed", {})
        total = 0
        for b in brands.values():
            total += len(b.get("products", []))
        return {"brand_count": len(brands), "product_count": total, "failed_count": len(failed)}
    except Exception:
        return {"brand_count": 0, "product_count": 0, "failed_count": 0}


@app.get("/api/export/download/{filename}")
async def export_download(filename: str):
    """下载已生成的 .md 导出文件（仅限导出目录内文件，防目录穿越）"""
    export_root = _EXPORT_DIR.resolve()
    path = (export_root / filename).resolve()
    if not path.is_file() or export_root not in path.parents:
        raise HTTPException(status_code=404, detail="导出文件不存在")
    return FileResponse(path, media_type="text/markdown; charset=utf-8", filename=filename)


def _safe_dist_file(root: Path, full_path: str) -> Path | None:
    """把请求路径解析成 dist 目录内的真实文件；越界（目录穿越）或不存在返回 None。

    仅当 resolve() 后的路径仍严格位于 root 之内才返回（root 本身不算）。
    """
    if not full_path:
        return None
    try:
        candidate = (root / full_path).resolve()
    except (OSError, ValueError):
        return None
    if candidate.is_file() and root in candidate.parents:
        return candidate
    return None


# ===== 单服务托管前端（方案四）：http://127.0.0.1:8000 同时提供页面与 API =====
# 冻结模式（exe）下 DIST_DIR 指向打包解压出的只读前端资源
FRONTEND_DIST = DIST_DIR

if FRONTEND_DIST.is_dir():
    from fastapi.staticfiles import StaticFiles

    _DIST_ROOT = FRONTEND_DIST.resolve()

    # 静态资源（JS/CSS 等）；API 路由均已在上方注册，最后挂载不影响 /api
    app.mount(
        "/assets",
        StaticFiles(directory=_DIST_ROOT / "assets"),
        name="assets",
    )

    @app.get("/{full_path:path}", include_in_schema=False)
    async def serve_frontend(full_path: str):
        """SPA 回退：仅当解析后的文件仍位于 dist 目录内才直接返回，其余路径返回 index.html。

        防目录穿越（01）：诸如 /..%2fcookies.json 会被还原成 ../cookies.json，
        这里 resolve() 后校验必须仍在 dist 根目录之内，否则按 SPA 深链接回退到 index.html。
        """
        if full_path == "api" or full_path.startswith("api/"):
            # 未匹配到的 API 路径保持 404 语义
            raise HTTPException(status_code=404, detail="Not Found")
        root = FRONTEND_DIST.resolve()
        target = _safe_dist_file(root, full_path)
        if target is not None:
            return FileResponse(target)
        return FileResponse(root / "index.html")
else:
    logger.warning("未找到前端构建产物 dist/，仅提供 API（请先执行 npm run build）")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=8000)
