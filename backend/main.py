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
from backend.scraper import scraper, LoginRequiredError
import backend.cookies
import backend.pick
import backend.search
import backend.export_md
from backend.calculator import ComboInputError, solve_combo
from backend.brand_analysis import build_brand_analysis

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

# 品牌分析并发锁：避免多个请求同时触发全量分析
_brand_analysis_lock = asyncio.Lock()
# 数据抓取并发锁：同一 key 只执行一次真实爬取，其余请求等待复用结果
# （解决 /products 与 /detail 并发请求导致同一品牌重复抓取的问题）
_fetch_locks: dict[str, asyncio.Lock] = {}

# ==================== 品牌类型分布（左侧品牌栏类型标签） ====================
# 后台预热 + 24h 磁盘缓存 + 30min 内存缓存，避免首屏阻塞
# 连续多少个品牌采样被重定向到登录页就提前终止（登录态失效时避免整轮 355 个品牌空转）
_BRAND_SAMPLE_LOGIN_ABORT_STREAK = 3
BRAND_TYPES_TTL = 1800
BRAND_TYPES_CACHE_FILE = DATA_DIR / "brand_types.json"
BRAND_TYPES_CACHE_TTL = 24 * 3600
_brand_types_lock = asyncio.Lock()
_brand_types_cache: dict | None = None
_brand_types_task: asyncio.Task | None = None
# 采样过程中的增量进度（供接口在任务完成前返回已完成品牌的数据）
_brand_types_progress: list | None = None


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


async def _build_brand_types() -> dict:
    """后台任务：逐品牌采样第 1 页商品类型分布，结果落盘 24h 缓存（增量落盘防崩溃丢失）"""
    global _brand_types_cache, _brand_types_progress
    brands_data = cache.get("brands")
    if not brands_data:
        return {"brands": [], "ready": False}
    brands = brands_data.get("brands", [])
    logger.info("开始品牌类型分布采样：共 %d 个品牌", len(brands))
    result = []
    failed = 0
    try:
        for i, b in enumerate(brands, 1):
            try:
                types = await scraper.fetch_brand_types(b["brand_name"])
                if getattr(scraper, "_login_required_streak", 0) >= _BRAND_SAMPLE_LOGIN_ABORT_STREAK:
                    logger.warning(
                        "品牌类型采样提前终止：连续 %d 个品牌被重定向到登录页（登录态可能已失效，请重新获取 Cookie）",
                        getattr(scraper, "_login_required_streak", 0),
                    )
                    break
                if types:  # 采样为空（未登录被重定向 / 无商品）不落盘空条目
                    result.append({
                        "brand_id": b["brand_id"],
                        "brand_name": b["brand_name"],
                        "types": types,
                    })
            except Exception as e:
                failed += 1
                logger.debug("品牌类型采样失败 %s: %s", b.get("brand_name"), e)
            if i % 20 == 0:
                logger.info("品牌类型采样进度: %d/%d", i, len(brands))
                _brand_types_progress = list(result)
                _save_brand_types(result, failed)
    finally:
        _brand_types_progress = list(result)
    _save_brand_types(result, failed)
    _brand_types_cache = {"built_at": time.time(), "brands": result}
    return {"brands": result, "ready": True}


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
    """获取各品牌商品类型分布（后台预热 + 24h 磁盘缓存 + 30min 内存缓存；未就绪返回 ready=false，前端轮询）"""
    global _brand_types_cache, _brand_types_task, _brand_types_progress
    async with _brand_types_lock:
        brands_data = cache.get("brands") or {}
        brands = brands_data.get("brands") or []
        # 内存缓存：30 分钟 TTL（BRAND_TYPES_TTL）
        if _brand_types_cache and (time.time() - float(_brand_types_cache.get("built_at") or 0)) < BRAND_TYPES_TTL:
            return {"brands": _remap_brand_types(_brand_types_cache.get("brands", []), brands), "ready": True}
        if _brand_types_cache:
            _brand_types_cache = None  # 内存缓存过期：下面从磁盘（24h）重载或重新采样
        if _brand_types_task is not None and not _brand_types_task.done():
            # 采样进行中：返回已完成品牌的增量数据，前端继续轮询直至 ready
            progress = _brand_types_progress or []
            return {"brands": _remap_brand_types(progress, brands), "ready": False}
        disk = _load_brand_types_file()
        if disk:
            _brand_types_cache = disk
            return {"brands": _remap_brand_types(disk.get("brands", []), brands), "ready": True}
        logger.info("启动品牌类型分布后台预热")
        _brand_types_task = asyncio.create_task(_build_brand_types())
        return {"brands": [], "ready": False}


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


def _merge_cached_moq(products: list[dict], brand_name: str) -> int:
    """将挑货缓存中已验证的真实 MOQ 合并进实时爬取结果（按 numeric_id 匹配）

    缓存即使过期（24h TTL），MOQ 作为商品固有属性仍可靠；优先复用可避免重复
    请求详情页，也保证 WAF 拦截时已验证明细不丢失。仅当缓存 MOQ>1 且高于当前
    搜索值时覆盖。返回合并修正的件数。
    """
    data = backend.pick.load_cache()
    entry = next(
        (e for e in data.get("brands", {}).values() if e.get("brand_name") == brand_name),
        None,
    )
    if not entry:
        return 0
    cached_moq = {
        str(p.get("numeric_id") or ""): int(p.get("moq") or 1)
        for p in entry.get("products") or []
        if int(p.get("moq") or 1) > 1
    }
    if not cached_moq:
        return 0
    merged = 0
    for p in products:
        nid = str(p.get("numeric_id") or "")
        m = cached_moq.get(nid)
        if m and int(p.get("moq") or 1) < m:
            p["moq"] = m
            p["min_buy_number"] = max(int(p.get("min_buy_number") or 1), m)
            merged += 1
    return merged


async def _fetch_and_enhance_brand_products(brand_name: str) -> list[dict]:
    """实时爬取品牌商品，并对存疑商品执行详情页 MOQ 增强（与挑货共用判定逻辑）

    搜索接口的起订量字段（minBuyNumber/价格首档）多数为 1（看似可散买），真实起订量
    只在详情页可见。实时爬取路径必须同样执行增强，否则未挑货或缓存过期时 MOQ 会
    错误显示为 1。WAF/网络异常时静默保留搜索值（MOQ 不劣化，仅少修正），不阻塞返回。
    """
    products = await scraper.fetch_products_by_brand(brand_name)
    if products:
        # 1) 先合并挑货缓存中已验证明细（零网络开销；合并后不再视为存疑，减少详情页请求）
        merged = _merge_cached_moq(products, brand_name)
        if merged:
            logger.info("实时爬取合并缓存MOQ: '%s' %d 件", brand_name, merged)
        # 2) 详情页增强（内置搜索爬取后的冷却），拦截时保留搜索值
        try:
            enhanced, blocked = await scraper.enhance_products_moq(products)
            if enhanced:
                logger.info("实时爬取 MOQ 增强: '%s' %d 件", brand_name, enhanced)
            elif blocked:
                logger.warning("实时爬取 MOQ 增强被拦截 %d 件（保留搜索值）: '%s'",
                               blocked, brand_name)
        except Exception as e:
            logger.warning("实时爬取 MOQ 增强失败（保留搜索值）: '%s': %s",
                           brand_name, str(e)[:150])
    return products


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
    """获取品牌下的商品列表（分页按需加载：仅返回当前页数据 + 总数/总页数/类型分布）

    page/page_size: 分页参数，默认每页 50 条；q: 品牌内搜索关键词；type: 类型过滤
    """
    page_size = max(1, min(page_size, MAX_PAGE_SIZE))
    cache_key = f"products_{brand_id}"
    async with _get_fetch_lock(cache_key):
        cached = cache.get(cache_key)
        if cached:
            logger.debug("商品列表命中缓存: %s (%s)", brand_id, cached.get("last_updated"))
            return _build_products_page(
                cached.get("products", []), brand_id,
                cached.get("brand_name", brand_id),
                page, page_size, q, type, cached.get("last_updated", ""),
            )

        # 先获取品牌信息（内存里没有品牌列表时会自动拉取一次；未知 brand_id 直接 404）
        brand = await _resolve_brand(brand_id)
        if not brand:
            raise HTTPException(status_code=404, detail=f"未知品牌 ID：{brand_id}")
        brand_name = brand["brand_name"]
        logger.info("商品列表请求: brand_id=%s brand_name='%s'", brand_id, brand_name)

        try:
            products = await _fetch_and_enhance_brand_products(brand_name)
            if products:
                result = {
                    "products": products,
                    "brand_id": brand_id,
                    "brand_name": brand_name,
                    "last_updated": now_cst(),
                }
                cache.set(cache_key, result, ttl=PRODUCTS_TTL)
                logger.info("商品列表爬取成功: brand='%s' 共%d件", brand_name, len(products))
                return _build_products_page(
                    products, brand_id, brand_name, page, page_size, q, type, now_cst(),
                )
            logger.warning("商品列表爬取返回空: brand='%s'", brand_name)
        except LoginRequiredError as e:
            logger.warning("商品列表需登录: brand='%s': %s", brand_name, e)
            raise HTTPException(status_code=401, detail=str(e))
        except Exception as e:
            logger.error("商品列表爬取异常: brand='%s': %s", brand_name, e, exc_info=True)

        raise HTTPException(status_code=503, detail=f"商品数据爬取失败（{brand_name}），请稍后重试")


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

    # 商品数据：与 /products 共用抓取锁与缓存，避免同一品牌被并发重复爬取
    products_key = f"products_{brand_id}"
    async with _get_fetch_lock(products_key):
        products_data = cache.get(products_key)
        if not products_data:
            try:
                products = await _fetch_and_enhance_brand_products(brand["brand_name"])
                if products:
                    products_data = {
                        "products": products,
                        "brand_id": brand_id,
                        "brand_name": brand["brand_name"],
                        "last_updated": now_cst(),
                    }
                    cache.set(products_key, products_data, ttl=PRODUCTS_TTL)
                else:
                    logger.warning("品牌详情-商品爬取返回空: brand='%s'", brand["brand_name"])
            except LoginRequiredError as e:
                logger.warning("品牌详情-商品需登录: brand='%s': %s", brand["brand_name"], e)
                raise HTTPException(status_code=401, detail=str(e))
            except Exception as e:
                logger.error("品牌详情-商品抓取异常: %s", e, exc_info=True)
    # 爬取失败且无缓存时返回明确错误，不展示任何占位/虚构商品
    if not products_data:
        raise HTTPException(status_code=503, detail=f"商品数据爬取失败（{brand['brand_name']}），请稍后重试")
    products = products_data.get("products", [])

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


# 推荐分析失败/空结果的短期负面缓存（60s）：避免一次失败后每个请求都再跑 2-3 分钟全量采样
_REC_FAIL_TTL = 60.0
_rec_fail: dict = {"ts": 0.0, "payload": None}


@app.get("/api/brands/recommended")
async def get_recommended_brands():
    """品牌推荐：基于近期销量/库存/品类/文档/优惠加权评分，返回 Top 推荐品牌
    分析结果落盘缓存（24h），首次计算约 2-3 分钟；失败/空结果做 60s 短期负面缓存"""
    cached = cache.get("brands_recommended")
    if cached:
        return cached
    if _rec_fail["payload"] is not None and time.time() - _rec_fail["ts"] < _REC_FAIL_TTL:
        return _rec_fail["payload"]

    # 品牌列表（复用缓存，避免重复爬取）
    brands_data = cache.get("brands")
    if not brands_data:
        brands_data = await get_brands()
    brands = brands_data.get("brands", [])

    async with _brand_analysis_lock:
        # 双重检查：等待锁期间可能已有请求完成
        cached = cache.get("brands_recommended")
        if cached:
            return cached
        try:
            analysis = await build_brand_analysis(scraper, brands)
            recommended = analysis.get("recommended") or []
            if not recommended:
                err = ("登录态已失效（品牌采样连续被重定向到登录页），请重新获取 Cookie 后重试"
                       if analysis.get("aborted") == "login_required" else "分析无有效数据")
                payload = {"recommended": [], "total_analyzed": 0, "built_at": None, "error": err}
                _rec_fail.update(ts=time.time(), payload=payload)
                return payload
            result = {
                "recommended": recommended[:30],
                "total_analyzed": analysis.get("total_analyzed", len(recommended)),
                "built_at": now_cst(),
            }
            cache.set("brands_recommended", result, ttl=3600)
            logger.info("推荐品牌接口返回: Top%d", len(result["recommended"]))
            return result
        except Exception as e:
            logger.error("品牌分析异常: %s", e, exc_info=True)
            raise HTTPException(status_code=500, detail="品牌分析失败，请稍后重试")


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
