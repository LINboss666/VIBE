"""元器件库 .md 导出：将挑货缓存商品导出为规范 Markdown 文件

字段覆盖：商品名称、商品类型（细分类）、商品编号、起购价（单价 × MOQ）、
品牌、优惠额度（品牌样品券"满 X 减 Y"，无数据时显示"—"）、商品详情
（单价/阶梯价/库存/封装/结构化参数/简介）。

典型用途：导出后粘贴给 GPT 辅助元器件选型。
"""
import logging
import time
from datetime import datetime, timezone, timedelta

from backend import pick

logger = logging.getLogger(__name__)

CST = timezone(timedelta(hours=8))


def _money(v) -> str:
    """金额格式化：最多 4 位小数，去掉多余尾零（0.0658→"0.0658"，2→"2"，2.5→"2.5"）"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "—"
    if f != f or f in (float("inf"), float("-inf")):
        return "—"
    s = f"{f:.4f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-") else "0"


def build_coupon_map(coupons) -> dict:
    """优惠券列表 → {品牌名: {"threshold": 门槛, "amount": 券额}}，每品牌取券额最大的一张

    coupons 条目结构见 scraper._flatten_coupons：coupon_amount / min_order_money /
    brand_name（可能含多个品牌，按常见分隔符拆开）。
    """
    result: dict[str, dict] = {}
    for c in coupons or []:
        bn = (c.get("brand_name") or "").strip()
        if not bn:
            continue
        try:
            amount = float(c.get("coupon_amount") or 0)
            threshold = float(c.get("min_order_money") or 0)
        except (TypeError, ValueError):
            continue
        if amount <= 0:
            continue
        for bname in _split_brand_names(bn):
            entry = result.get(bname)
            if entry is None or amount > entry["amount"]:
                result[bname] = {"threshold": threshold, "amount": amount}
    return result


def _split_brand_names(bn: str) -> list[str]:
    """拆分多品牌券名（如 '创基 瑞德' / '创基、瑞德'）为品牌名列表"""
    import re

    return [x.strip() for x in re.split(r"[\s、,，/]+", bn) if x.strip()]


def _stock_label(p: dict) -> str:
    status = p.get("stock_status")
    label = {"in_stock": "有货", "low_stock": "少量", "out_of_stock": "无货"}.get(status, "")
    stock = p.get("stock")
    if stock is None:
        return label or "—"
    return f"{stock}（{label}）" if label else str(stock)


def _product_block(p: dict, coupon: dict | None) -> str:
    name = p.get("product_name") or "—"
    pid = p.get("product_id") or "—"
    ptype = p.get("product_type") or "其他"
    brand = p.get("brand_name") or "—"
    price = _money(p.get("price"))
    moq = p.get("moq")
    try:
        buy = _money(float(p.get("price") or 0) * float(p.get("moq") or 1))
    except (TypeError, ValueError):
        buy = "—"

    lines = [
        f"### {pid} · {name}",
        "",
        f"- **商品名称**：{name}",
        f"- **商品类型**：{ptype}",
        f"- **商品编号**：{pid}",
        f"- **起购价**：¥{buy}" + (f"（单价 ¥{price} × MOQ {moq}）" if moq else ""),
        f"- **品牌**：{brand}",
    ]
    if coupon:
        lines.append(f"- **优惠额度**：满{_money(coupon['threshold'])}减{_money(coupon['amount'])}（品牌样品券）")
    else:
        lines.append("- **优惠额度**：—")
    lines.append("- **商品详情**：")
    lines.append(f"  - 单价：¥{price}；库存：{_stock_label(p)}")
    tiers = p.get("price_tiers") or []
    if len(tiers) > 1:
        lines.append("  - 阶梯价：" + "；".join(f"{t.get('start')}个起 ¥{_money(t.get('price'))}" for t in tiers if isinstance(t, dict)))
    enc = p.get("encapsulation_number")
    if enc:
        spec = p.get("specs") or ""
        lines.append(f"  - 封装：{enc}{p.get('encapsulation_unit') or ''}" + (f"（{spec}）" if spec else ""))
    pm = p.get("param_map") or {}
    if isinstance(pm, dict):
        for k, v in pm.items():
            lines.append(f"  - {k}：{v}")
    desc = (p.get("description") or "").strip().replace("\n", " ")
    if desc:
        lines.append(f"  - 简介：{desc}")
    lines.append("")
    return "\n".join(lines)


def _product_block_no_coupon(p: dict) -> str:
    """同 _product_block，但不含优惠额度行（适合品牌头部统一展示的场景）"""
    name = p.get("product_name") or "—"
    pid = p.get("product_id") or "—"
    ptype = p.get("product_type") or "其他"
    brand = p.get("brand_name") or "—"
    price = _money(p.get("price"))
    moq = p.get("moq")
    try:
        buy = _money(float(p.get("price") or 0) * float(p.get("moq") or 1))
    except (TypeError, ValueError):
        buy = "—"

    lines = [
        f"### {pid} · {name}",
        "",
        f"- **商品名称**：{name}",
        f"- **商品类型**：{ptype}",
        f"- **商品编号**：{pid}",
        f"- **起购价**：¥{buy}" + (f"（单价 ¥{price} × MOQ {moq}）" if moq else ""),
        f"- **品牌**：{brand}",
        "- **商品详情**：",
        f"  - 单价：¥{price}；库存：{_stock_label(p)}",
    ]
    tiers = p.get("price_tiers") or []
    if len(tiers) > 1:
        lines.append("  - 阶梯价：" + "；".join(f"{t.get('start')}个起 ¥{_money(t.get('price'))}" for t in tiers if isinstance(t, dict)))
    enc = p.get("encapsulation_number")
    if enc:
        spec = p.get("specs") or ""
        lines.append(f"  - 封装：{enc}{p.get('encapsulation_unit') or ''}" + (f"（{spec}）" if spec else ""))
    pm = p.get("param_map") or {}
    if isinstance(pm, dict):
        for k, v in pm.items():
            lines.append(f"  - {k}：{v}")
    desc = (p.get("description") or "").strip().replace("\n", " ")
    if desc:
        lines.append(f"  - 简介：{desc}")
    lines.append("")
    return "\n".join(lines)


def build_markdown(products: list[dict], coupon_map: dict | None = None, title: str = "") -> str:
    """按品牌分组生成完整 Markdown 文本（优惠额度在每个商品条目展示）

    products: 商品 dict 列表（字段见 pick_cache 商品结构）
    coupon_map: build_coupon_map 的结果（品牌名 → {threshold, amount}）
    """
    coupon_map = coupon_map or {}
    by_brand: dict[str, list[dict]] = {}
    for p in products:
        by_brand.setdefault(p.get("brand_name") or "未知品牌", []).append(p)

    ts = datetime.now(CST).strftime("%Y-%m-%d %H:%M")
    out = [
        f"# {title or '立创商城元器件库导出'}",
        "",
        f"> 导出时间：{ts} ｜ 品牌 {len(by_brand)} 家 ｜ 商品 {len(products)} 件",
        "",
    ]
    for brand in sorted(by_brand):
        items = by_brand[brand]
        out.append(f"## 品牌：{brand}（{len(items)} 件）")
        out.append("")
        coupon = coupon_map.get(brand)
        for p in sorted(items, key=lambda x: (x.get("product_type") or "", x.get("product_id") or "")):
            out.append(_product_block(p, coupon))
    return "\n".join(out)


def build_full_markdown(products: list[dict], coupon_map: dict | None = None, title: str = "") -> str:
    """全站导出专用：按品牌分组，优惠额度仅展示在品牌头部，商品条目不含优惠行

    products: 商品 dict 列表
    coupon_map: 品牌名 → {threshold, amount}
    """
    coupon_map = coupon_map or {}
    by_brand: dict[str, list[dict]] = {}
    for p in products:
        by_brand.setdefault(p.get("brand_name") or "未知品牌", []).append(p)

    ts = datetime.now(CST).strftime("%Y-%m-%d %H:%M")
    # 统计有优惠券的品牌数
    coupon_brand_count = sum(1 for b in by_brand if b in coupon_map)
    out = [
        f"# {title or '立创商城全站数据导出'}",
        "",
        f"> 导出时间：{ts} ｜ 品牌 {len(by_brand)} 家 · 有优惠 {coupon_brand_count} 家 · 商品 {len(products)} 件",
        "",
        "---",
        "",
    ]
    for brand in sorted(by_brand):
        items = by_brand[brand]
        coupon = coupon_map.get(brand)
        # 品牌头部：名称 + 商品量 + 优惠额度
        header = f"## 品牌：{brand}（{len(items)} 件）"
        if coupon:
            header += f" ｜ 优惠：满{_money(coupon['threshold'])}减{_money(coupon['amount'])}"
        out.append(header)
        out.append("")
        for p in sorted(items, key=lambda x: (x.get("product_type") or "", x.get("product_id") or "")):
            out.append(_product_block_no_coupon(p))
    return "\n".join(out)


def collect_all_products() -> list[dict]:
    """从挑货缓存收集全部商品（跨品牌平铺）"""
    cache = pick.load_cache()
    out: list[dict] = []
    for b in cache.get("brands", {}).values():
        out.extend(b.get("products") or [])
    return out
