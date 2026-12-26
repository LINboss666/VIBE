"""品牌分析与推荐模块

评估品牌市场认可度（以近期销量为代理指标）、现货能力、品类丰富度、
文档专业度与优惠力度，加权生成推荐指数与核心优势标签。

数据来源均为已合规爬取的搜索 API 数据（so.szlcsc.com robots 允许），
全量分析结果落盘缓存（24h），避免重复请求。
"""
import json
import logging
import math
import os
import time

from backend.paths import DATA_DIR

logger = logging.getLogger(__name__)

ANALYSIS_CACHE_FILE = os.path.join(DATA_DIR, "brand_analysis.json")
ANALYSIS_TTL = 24 * 3600  # 24 小时

# 评分权重（合计 100）
W_SALES = 30      # 市场认可度（近期销量）
W_STOCK = 15      # 现货能力（库存）
W_TYPE = 20       # 品类丰富度（类型数）
W_DATASHEET = 15  # 文档专业度（数据手册覆盖率）
W_COUPON = 20     # 优惠力度（券金额/门槛）

# 优势标签判定阈值（相对该批采样数据的分布）
ADVANTAGE_TOP_RATIO = 0.25

# 连续多少个品牌采样被重定向到登录页就提前终止全量分析（登录态失效时避免空转整轮品牌）
LOGIN_ABORT_STREAK = 3


def _log1p_ratio(value: float, max_value: float) -> float:
    """log 平滑归一化到 0-1（处理销量/库存的偏斜分布）"""
    if max_value <= 0:
        return 0.0
    return min(1.0, math.log1p(max(value, 0)) / math.log1p(max_value))


def _score_and_strengths(brand: dict, maxes: dict) -> dict:
    """基于品牌采样指标计算推荐指数与优势标签"""
    m = brand.get("metrics") or {}
    coupon = brand.get("coupon_amount") or 0
    threshold = brand.get("coupon_threshold") or 0

    sales_s = _log1p_ratio(m.get("recent_sales", 0), maxes["sales"]) * 100
    stock_s = _log1p_ratio(m.get("total_stock", 0), maxes["stock"]) * 100
    type_s = _log1p_ratio(m.get("type_count", 0), maxes["types"]) * 100
    ds_s = (m.get("datasheet_ratio", 0) if maxes["datasheet"] else 0) * 100
    coupon_rate = (coupon / threshold) if threshold > 0 else 0
    coupon_s = _log1p_ratio(coupon_rate, maxes["coupon_rate"]) * 100

    score = round(
        sales_s * W_SALES / 100
        + stock_s * W_STOCK / 100
        + type_s * W_TYPE / 100
        + ds_s * W_DATASHEET / 100
        + coupon_s * W_COUPON / 100,
        1,
    )

    # 核心优势标签（取 Top 25% 的维度 + 优惠率/价格特例）
    strengths = []
    if sales_s >= 100 * ADVANTAGE_TOP_RATIO * 4:  # 销量显著领先
        strengths.append("人气热卖")
    if stock_s >= 100 * ADVANTAGE_TOP_RATIO * 4:
        strengths.append("现货充足")
    if m.get("type_count", 0) >= 8:
        strengths.append("品类丰富")
    if m.get("datasheet_ratio", 0) >= 0.9:
        strengths.append("文档齐全")
    if 0 < (m.get("avg_price") or 0) < 0.5:
        strengths.append("价格实惠")
    if coupon_rate >= 0.5:
        strengths.append("优惠力度大")
    if not strengths:
        strengths.append("综合优选")

    brand["score"] = score
    brand["strengths"] = strengths[:3]
    brand["coupon_rate"] = round(coupon_rate, 3)
    return brand


def _load_cache() -> dict | None:
    if not os.path.exists(ANALYSIS_CACHE_FILE):
        return None
    try:
        with open(ANALYSIS_CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if time.time() - data.get("built_at", 0) < ANALYSIS_TTL:
            return data
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("品牌分析缓存读取失败: %s", e)
    return None


def _save_cache(data: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with open(ANALYSIS_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        logger.info("品牌分析缓存已落盘: %s", ANALYSIS_CACHE_FILE)
    except OSError as e:
        logger.error("品牌分析缓存写入失败: %s", e)


def metrics_from_products(products: list[dict]) -> dict:
    """从已缓存的全量商品列表聚合品牌指标（与 fetch_brand_metrics 同口径，但零网络）。

    用于「不爬商品也能算推荐」：挑货缓存 / 单品牌缓存里的商品带 stock / recent_sales /
    product_type / datasheet_url / price，足够算出售价、库存、品类丰富度与手册覆盖率。
    """
    n = len(products)
    total_stock = 0
    max_stock = 0
    recent_sales = 0
    datasheet_count = 0
    types: set = set()
    prices: list[float] = []
    for p in products:
        stock = p.get("stock") or 0
        try:
            stock = int(stock)
        except (TypeError, ValueError):
            stock = 0
        total_stock += stock
        if stock > max_stock:
            max_stock = stock
        try:
            recent_sales += int(p.get("recent_sales") or 0)
        except (TypeError, ValueError):
            pass
        if p.get("product_type"):
            types.add(p["product_type"])
        if p.get("datasheet_url"):
            datasheet_count += 1
        price = p.get("price")
        if isinstance(price, (int, float)) and price > 0:
            prices.append(price)
    return {
        "sample_count": n,
        "total_stock": total_stock,
        "max_stock": max_stock,
        "recent_sales": recent_sales,
        "type_count": len(types),
        "datasheet_ratio": round(datasheet_count / n, 3) if n else 0,
        "avg_price": round(sum(prices) / len(prices), 4) if prices else 0,
    }


def _rank_analyzed(analyzed: list[dict]) -> list[dict]:
    """按全局最大值归一化 → 打分 → 按分数降序（附 rank）。"""
    maxes = {
        "sales": max((x["metrics"].get("recent_sales", 0) for x in analyzed), default=0),
        "stock": max((x["metrics"].get("total_stock", 0) for x in analyzed), default=0),
        "types": max((x["metrics"].get("type_count", 0) for x in analyzed), default=0),
        "datasheet": max((x["metrics"].get("datasheet_ratio", 0) for x in analyzed), default=0),
        "coupon_rate": max(((x.get("coupon_amount") or 0) / x.get("coupon_threshold")
                            if x.get("coupon_threshold") else 0 for x in analyzed), default=0),
    }
    scored = [_score_and_strengths(x, maxes) for x in analyzed]
    scored.sort(key=lambda x: -x["score"])
    for i, x in enumerate(scored, 1):
        x["rank"] = i
    return scored


def cached_analysis(brands: list[dict]) -> dict | None:
    """读取 24h 落盘的分析缓存并按 brand_name 对齐 brand_id（不访问网络）；没有可用缓存返回 None。"""
    cached = _load_cache()
    if not cached or not cached.get("recommended"):
        return None
    id_by_name = {b.get("brand_name"): b.get("brand_id") for b in brands if b.get("brand_id")}
    remapped = []
    for rec in cached["recommended"]:
        nid = id_by_name.get(rec.get("brand_name"))
        if nid:
            remapped.append({**rec, "brand_id": nid})
    if not remapped:
        return None
    return {
        "recommended": remapped,
        "total_analyzed": cached.get("total_analyzed", len(remapped)),
        "built_at": cached.get("built_at"),
    }


def build_brand_analysis_from_cache(pick_brands: dict, brands: list[dict]) -> dict:
    """用挑货缓存里的商品数据算品牌推荐（零网络请求）。

    pick_brands: {brand_id: {"brand_name": ..., "products": [...]}}（pick.load_cache()["brands"]）。
    没有商品缓存的品牌跳过；全部为空返回 {"recommended": [], "total_analyzed": 0}。
    """
    analyzed: list[dict] = []
    for b in brands:
        bid = b.get("brand_id")
        entry = (pick_brands or {}).get(bid) or {}
        products = entry.get("products") or []
        if not products:
            continue
        item = dict(b)
        item["metrics"] = metrics_from_products(products)
        analyzed.append(item)
    if not analyzed:
        return {"recommended": [], "total_analyzed": 0}
    scored = _rank_analyzed(analyzed)
    return {"recommended": scored[:30], "total_analyzed": len(analyzed)}


async def build_brand_analysis(scraper, brands: list[dict]) -> dict:
    """全量分析（逐品牌采样第 1 页商品指标 → 评分 → 排序）。仅显式调用时才会访问网络；
    /api/brands/recommended 默认走 cached_analysis / build_brand_analysis_from_cache（零网络）。"""
    cached = cached_analysis(brands)
    if cached:
        logger.info("品牌分析命中磁盘缓存（%d 个推荐品牌）", len(cached["recommended"]))
        return {"recommended": cached["recommended"], "total_analyzed": cached["total_analyzed"]}

    logger.info("开始品牌分析：共 %d 个品牌，逐品牌采样第 1 页商品指标", len(brands))
    analyzed = []
    failed = 0
    aborted = None
    for i, b in enumerate(brands, 1):
        try:
            metrics = await scraper.fetch_brand_metrics(b["brand_name"])
            if getattr(scraper, "_login_required_streak", 0) >= LOGIN_ABORT_STREAK:
                # 连续多个品牌被重定向到登录页：登录态多半失效，提前收手（否则要白跑整轮 355 个品牌）
                aborted = "login_required"
                logger.warning(
                    "品牌分析提前终止：连续 %d 个品牌采样被重定向到登录页（登录态可能已失效，请重新获取 Cookie）",
                    getattr(scraper, "_login_required_streak", 0),
                )
                break
            if metrics.get("sample_count", 0) == 0:
                failed += 1
                continue
            item = dict(b)
            item["metrics"] = metrics
            analyzed.append(item)
        except Exception as e:
            failed += 1
            logger.debug("品牌采样失败 %s: %s", b.get("brand_name"), e)
        if i % 20 == 0:
            logger.info("品牌分析进度: %d/%d", i, len(brands))

    if not analyzed:
        logger.warning("品牌分析无有效数据")
        out = {"recommended": [], "total_analyzed": 0}
        if aborted:
            out["aborted"] = aborted
        return out

    scored = _rank_analyzed(analyzed)
    top = scored[:30]
    logger.info("品牌分析完成: 有效%d个 失败%d个 返回Top%d", len(analyzed), failed, len(top))

    result = {
        "built_at": time.time(),
        "total_analyzed": len(analyzed),
        "recommended": top,
    }
    _save_cache(result)
    return {"recommended": top, "total_analyzed": len(analyzed)}
