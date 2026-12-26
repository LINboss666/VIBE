"""商品搜索模块 - 基于挑货缓存的全站商品搜索

数据源：挑货缓存（pick_cache.json，后台批量爬取的商品数据）。搜索与建议在
内存索引上完成，避免每次请求遍历大缓存文件（全量后可达数万商品）。

功能：
- 分类建议：输入部分关键词时自动提示相关分类（精确/模糊）
- 跨品牌商品搜索：关键词 + 粗分类 + 细分类 + 品牌 + 规格过滤
- 排序：相关性 / 品牌知名度（品牌商品量）/ 商品数量（现货库存）
- 分类路径：粗分类（分组） → 细分类（product_type），随结果返回
"""
import logging
import re
import time

from backend import pick

logger = logging.getLogger(__name__)

# 内存索引缓存：以挑货缓存代际号（pick.cache_version）为权威失效信号，
# 数据未变化时复用同一索引（不再每 10s 整体重建）；TTL 仅作兜底。
_IDX: dict = {"data": None, "ts": 0.0, "version": None, "builds": 0}
_IDX_TTL = 10.0  # 秒（兜底：外部改动文件但未经过 pick.save_cache 时）


def index_build_count() -> int:
    """本进程内搜索索引的构建次数（供测试/性能核对）。"""
    return int(_IDX.get("builds") or 0)


def invalidate_index() -> None:
    """强制下次请求重建索引（清缓存时调用）。"""
    _IDX.update(data=None, ts=0.0, version=None)

# 默认/上限分页大小（与商品分页口径一致）
DEFAULT_PAGE_SIZE = 20
MAX_PAGE_SIZE = 100


# ==================== 粗分类分组规则 ====================
# 从细分类（product_type）派生粗分类，构成"粗分类 → 细分类"两级分类路径。
# 顺序即优先级：先命中的规则胜出（如"稳压二极管"应归二极管而非电源）。
_GROUP_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("二极管", ("二极管", "整流桥", "整流")),
    ("晶体管", ("场效应管", "MOSFET", "三极管", "BJT", "达林顿", "晶体管", "晶闸管", "可控硅", "PIN")),
    ("电容器", ("电容",)),
    ("电阻器", ("电阻",)),
    ("电源与稳压", ("电源", "LDO", "稳压器", "电压基准", "基准芯片")),
    ("电路保护", ("保护", "TVS", "ESD", "浪涌")),
    ("连接器", ("连接器", "端子", "排针", "排母", "IDC", "D-Sub", "插座", "板对板", "线对板")),
    ("声学器件", ("麦克风", "咪头", "扬声器", "喇叭", "蜂鸣器", "超声波")),
    ("继电器与开关", ("继电器", "开关")),
    ("光电器件", ("光耦", "光电")),
    ("模拟与接口IC", ("运算放大器", "运放", "比较器")),
]

_OTHER_GROUP = "其他"


# ==================== 价格/参数区间过滤 ====================
# 单位前缀 → 倍率（相对 SI 基准单位：F/V/Ω/Hz/A/W/m/H）
# 注意大小写敏感：M=兆(1e6)、m=毫(1e-3)、K/k=千(1e3)
_PREFIXES = {
    "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6,
    "m": 1e-3, "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9, "T": 1e12,
}

# 可区间过滤的结构化参数组：key 为接口标识，aliases 匹配商品 param_map 键名
PARAM_GROUPS = [
    {"key": "capacitance", "label": "容值", "aliases": ("容值", "容量", "电容值", "电容量", "负载电容", "负载电容量")},
    {"key": "voltage", "label": "耐压/电压", "aliases": ("额定电压", "耐压", "工作电压", "击穿电压", "额定耐压", "电压")},
    {"key": "resistance", "label": "阻值", "aliases": ("阻值", "电阻", "电阻值")},
    {"key": "frequency", "label": "频率", "aliases": ("频率",)},
    {"key": "current", "label": "电流", "aliases": ("额定电流", "电流")},
    {"key": "power", "label": "功率", "aliases": ("功率",)},
    {"key": "spacing", "label": "间距/尺寸", "aliases": ("间距", "引脚间距", "长度", "宽度", "高度", "厚度", "直径")},
]


def _parse_quantity(raw) -> float | None:
    """解析数值字符串（含单位）→ SI 基准单位数值

    容值→法拉(F)、电压→伏(V)、阻值→欧姆(Ω)、频率→赫兹(Hz)、电流→安(A)、
    功率→瓦(W)、间距/尺寸→米(m)。如 "100nf"→1e-7F、"10uF"→1e-5F、"2.54mm"→
    2.54e-3m、"4kHz"→4000Hz、"10MΩ"→1e7Ω（M=兆）。前缀倍率大小写敏感
    （M=兆、m=毫、K/k=千）。解析失败（如 "±10%"、纯文本）返回 None。
    """
    if raw is None:
        return None
    s = str(raw).strip().replace(" ", "")
    if not s:
        return None
    s = s.replace("Ω", "ohm").replace("ω", "ohm").replace("µ", "u")
    # 注意：不做 lower，前缀大小写需保留（M 兆 vs m 毫）
    m = re.match(r"^([+-]?\d+(?:\.\d+)?)\s*([punµmkMGT]?)([a-zA-Z]+)$", s)
    if not m:
        try:
            return float(s)
        except ValueError:
            return None
    num, prefix, unit = m.group(1), m.group(2), m.group(3)
    base = {
        "f": "F", "v": "V", "a": "A", "w": "W", "h": "H",
        "ohm": "Ω", "hz": "Hz", "m": "m", "s": "s", "p": "P",
    }.get(unit.lower())
    if base is None:
        return None
    return float(num) * _PREFIXES.get(prefix, 1.0)


def _param_value(p: dict, aliases: tuple[str, ...]) -> float | None:
    """取商品指定参数组的数值（SI 基准）；键不存在或值不可解析返回 None

    键名匹配采用规范化包含匹配（去空格/大小写后 alias 为键的子串），以兼容
    缓存中 " 直流反向耐压(Vr)"、"耗散功率(Pd)" 等带空格/括号的键名。
    """
    pm = p.get("param_map") or {}
    for k, v in pm.items():
        kk = k.strip().lower()
        if not kk:
            continue
        for a in aliases:
            aa = a.strip().lower()
            if aa and (aa in kk or kk in aa):
                q = _parse_quantity(v)
                if q is not None:
                    return q
    return None


def _group_of(product_type: str) -> str:
    """由细分类名派生粗分类（两级路径的父级）"""
    if not product_type:
        return _OTHER_GROUP
    t = product_type.lower()
    for group, kws in _GROUP_RULES:
        for kw in kws:
            if kw.lower() in t:
                return group
    return _OTHER_GROUP


# ==================== 索引构建 ====================

def _build_index(data: dict) -> dict:
    """从挑货缓存构建搜索索引：扁平商品列表 + 分类/品牌/分组统计"""
    products: list[dict] = []
    categories: dict[str, dict] = {}
    brands: dict[str, dict] = {}
    groups: dict[str, int] = {}

    for brand_id, entry in (data.get("brands") or {}).items():
        brand_name = entry.get("brand_name") or "?"
        count = len(entry.get("products") or [])
        brands[brand_id] = {"brand_name": brand_name, "product_count": count}
        for p in entry.get("products") or []:
            if not p.get("product_id"):
                continue
            ptype = p.get("product_type") or "其他"
            group = _group_of(ptype)
            # 商品副本：补充 brand_id / group，供搜索过滤与结果展示
            item = dict(p)
            item["brand_id"] = brand_id
            item["group"] = group
            products.append(item)
            # 分类统计
            cat = categories.setdefault(ptype, {"count": 0, "brand_count": 0, "brands": set()})
            cat["count"] += 1
            cat["brands"].add(brand_name)
            # 分组统计
            groups[group] = groups.get(group, 0) + 1

    # 分类 brand_count 转为普通整数
    for cat in categories.values():
        cat["brand_count"] = len(cat["brands"])
        cat.pop("brands", None)

    return {
        "products": products,
        "categories": categories,
        "brands": brands,
        "groups": groups,
        "total": len(products),
        "built_at": data.get("built_at"),
    }


def _get_index() -> dict | None:
    """读取（并缓存）搜索索引；缓存为空时返回 None。

    失效策略：挑货缓存代际号变化（写入/清理）即重建；代际号不变时，
    即使 TTL 到期也直接复用旧索引（只续期），避免数据没变却反复全量拷贝。
    """
    now = time.time()
    ver = pick.cache_version()
    if _IDX["data"] is not None and _IDX["version"] == ver:
        if now - _IDX["ts"] >= _IDX_TTL:
            _IDX["ts"] = now
        return _IDX["data"]
    data = pick.load_cache()
    if not (data.get("brands") or {}):
        _IDX.update(data=None, ts=now, version=ver)
        return None
    idx = _build_index(data)
    idx["version"] = ver
    _IDX.update(data=idx, ts=now, version=ver)
    _IDX["builds"] = int(_IDX.get("builds") or 0) + 1
    return idx


# ==================== 匹配与打分 ====================

def _match_score(p: dict, kw: str) -> int:
    """商品与关键词的匹配得分；0 表示不匹配（得分越高相关性越强）"""
    if not kw:
        return 1
    name = (p.get("product_name") or "").lower()
    pid = (p.get("product_id") or "").lower()
    ptype = (p.get("product_type") or "").lower()
    bname = (p.get("brand_name") or "").lower()
    if kw in name:
        return 100  # 型号名包含（最相关）
    if kw in pid:
        return 90  # C 编号
    if kw in ptype:
        return 80  # 分类名包含（如 "电容" → "贴片电容(MLCC)"）
    if ptype in kw:
        return 75  # 关键词包含分类名
    if kw in bname:
        return 60  # 品牌名
    # 参数 / 描述 / 规格
    for f in ("param_text", "specs", "description"):
        v = p.get(f)
        if isinstance(v, str) and kw in v.lower():
            return 50
    for v in (p.get("param_map") or {}).values():
        if isinstance(v, str) and kw in v.lower():
            return 50
    return 0


def _spec_matches(p: dict, skw: str) -> bool:
    """规格过滤：在结构化参数 / 参数文本 / 规格 / 描述中匹配"""
    if not skw:
        return True
    for v in (p.get("param_map") or {}).values():
        if isinstance(v, str) and skw in v.lower():
            return True
    for f in ("param_text", "specs", "description"):
        v = p.get(f)
        if isinstance(v, str) and skw in v.lower():
            return True
    return False


def _paginate(items: list, page: int, page_size: int) -> tuple[list, int, int]:
    """切片分页：返回 (当前页, 总数, 实际页码)，越界页码自动收敛"""
    total = len(items)
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = max(1, min(page, total_pages))
    start = (page - 1) * page_size
    return items[start:start + page_size], total, page


# ==================== 对外接口 ====================

def suggest(q: str, limit: int = 8) -> dict:
    """分类 / 品牌建议：按关键词模糊匹配，前缀匹配优先，按商品量排序"""
    q = (q or "").strip().lower()
    idx = _get_index()
    if not idx:
        return {"categories": [], "brands": []}

    cats: list[dict] = []
    for name, info in idx["categories"].items():
        ln = name.lower()
        if not q or (q in ln or ln in q):
            rank = 0 if ln.startswith(q) else (1 if q in ln else 2)
            cats.append({
                "name": name,
                "count": info["count"],
                "brand_count": info["brand_count"],
                "group": _group_of(name),
                "rank": rank,
            })
    cats.sort(key=lambda c: (c["rank"], -c["count"]))
    cats = [{"name": c["name"], "count": c["count"],
             "brand_count": c["brand_count"], "group": c["group"]} for c in cats[:limit]]

    bcs: list[dict] = []
    for bid, info in idx["brands"].items():
        bn = info["brand_name"].lower()
        if not q or (q in bn or bn in q):
            rank = 0 if bn.startswith(q) else (1 if q in bn else 2)
            bcs.append({
                "brand_id": bid,
                "brand_name": info["brand_name"],
                "product_count": info["product_count"],
                "rank": rank,
            })
    bcs.sort(key=lambda b: (b["rank"], -b["product_count"]))
    bcs = [{"brand_id": b["brand_id"], "brand_name": b["brand_name"],
            "product_count": b["product_count"]} for b in bcs[:limit]]

    return {"categories": cats, "brands": bcs}


def search(
    q: str = "",
    group: str = "",
    category: str = "",
    brand: str = "",
    spec: str = "",
    sort: str = "relevance",
    page: int = 1,
    page_size: int = DEFAULT_PAGE_SIZE,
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
) -> dict:
    """跨品牌商品搜索：过滤（关键词/粗分类/细分类/品牌/规格/价格/参数区间）+ 排序 + 分页

    sort 取值：
      relevance  相关性（匹配得分，型号/编号 > 分类 > 品牌 > 参数）
      brand      品牌知名度（品牌商品量多者优先）
      stock      商品数量（现货库存多者优先）
      price      起购价（单价 × MOQ，升序，便宜优先）

    区间参数说明：
      price_min/price_max      价格区间（元，纯数字，如 "0.01"/"5"）
      {key}_min/{key}_max      参数区间，key ∈ PARAM_GROUPS.key；值支持带单位字符串
                              （如 "100nf"/"10uf"/"6.3v"/"4.7kΩ"），内部统一换算为
                              SI 基准单位比较（容值→F、电压→V、阻值→Ω、频率→Hz、
                              电流→A、功率→W、间距→m）。
    设置了某参数区间但商品无该参数（或不可解析）时，该商品被排除。
    """
    idx = _get_index()
    empty = {
        "products": [], "total": 0, "page": 1, "page_size": page_size,
        "total_pages": 1, "type_counts": [], "brand_counts": [], "groups": {},
    }
    if not idx:
        return empty

    kw = (q or "").strip().lower()
    skw = (spec or "").strip().lower()
    group_set = {g.strip() for g in (group or "").split(",") if g.strip()}
    category_set = {c.strip() for c in (category or "").split(",") if c.strip()}
    brand = (brand or "").strip()

    # ---- 价格/参数区间边界解析（空串/None → 无边界） ----
    def _bound(v: str) -> float | None:
        if v is None:
            return None
        s = str(v).strip()
        if not s:
            return None
        q = _parse_quantity(s)
        if q is None:
            logger.warning("区间参数无法解析，已忽略: %r", s)
        return q

    price_lo, price_hi = _bound(price_min), _bound(price_max)
    _raw_ranges = {
        "capacitance": (cap_min, cap_max),
        "voltage": (volt_min, volt_max),
        "resistance": (ohm_min, ohm_max),
        "frequency": (hz_min, hz_max),
        "current": (amp_min, amp_max),
        "power": (watt_min, watt_max),
        "spacing": (gap_min, gap_max),
    }
    param_bounds: dict[str, tuple[float | None, float | None, tuple[str, ...]]] = {}
    for g in PARAM_GROUPS:
        lo, hi = _bound(_raw_ranges[g["key"]][0]), _bound(_raw_ranges[g["key"]][1])
        if lo is not None or hi is not None:
            param_bounds[g["key"]] = (lo, hi, g["aliases"])

    scored: list[tuple[dict, int]] = []
    for p in idx["products"]:
        score = _match_score(p, kw)
        if score == 0:
            continue
        if group_set and (p.get("group") or _OTHER_GROUP) not in group_set:
            continue
        if category_set and (p.get("product_type") or "其他") not in category_set:
            continue
        if brand and (p.get("brand_name") or "") != brand:
            continue
        if skw and not _spec_matches(p, skw):
            continue
        # 价格区间（元）：无有效价格则排除
        if price_lo is not None or price_hi is not None:
            try:
                pv = float(p.get("price"))
            except (TypeError, ValueError):
                continue
            if price_lo is not None and pv < price_lo:
                continue
            if price_hi is not None and pv > price_hi:
                continue
        # 参数区间：任一组不满足（含无该参数）即排除
        if param_bounds:
            ok = True
            for _key, (lo, hi, aliases) in param_bounds.items():
                v = _param_value(p, aliases)
                if v is None:
                    ok = False
                    break
                if lo is not None and v < lo:
                    ok = False
                    break
                if hi is not None and v > hi:
                    ok = False
                    break
            if not ok:
                continue
        scored.append((p, score))

    if sort == "brand":
        # 品牌知名度：先按品牌商品量降序，再按相关性
        scored.sort(key=lambda x: (-_brand_product_count(idx, x[0]), -x[1]))
    elif sort == "stock":
        scored.sort(key=lambda x: (-int(x[0].get("stock") or 0), -x[1]))
    elif sort == "price":
        # 起购价（单价 × MOQ）升序，便宜优先；无有效价格（<=0）排最后
        def _buy_price(p: dict) -> float:
            try:
                v = float(p.get("price") or 0) * float(p.get("moq") or 1)
                return v if v > 0 else float("inf")
            except (TypeError, ValueError):
                return float("inf")

        scored.sort(key=lambda x: (_buy_price(x[0]), -x[1]))
    else:
        scored.sort(key=lambda x: -x[1])

    # 过滤后全量统计（不随分页变化，供筛选栏显示计数）
    type_counter: dict[str, int] = {}
    brand_counter: dict[str, int] = {}
    for p, _ in scored:
        pt = p.get("product_type") or "其他"
        type_counter[pt] = type_counter.get(pt, 0) + 1
        bname = p.get("brand_name") or "?"
        brand_counter[bname] = brand_counter.get(bname, 0) + 1

    items = [p for p, _ in scored]
    page_products, total, cur_page = _paginate(items, page, page_size)
    total_pages = max(1, (total + page_size - 1) // page_size)

    return {
        "products": page_products,
        "total": total,
        "page": cur_page,
        "page_size": page_size,
        "total_pages": total_pages,
        "type_counts": sorted(type_counter.items(), key=lambda x: x[1], reverse=True)[:50],
        "brand_counts": sorted(brand_counter.items(), key=lambda x: x[1], reverse=True)[:30],
        "groups": idx.get("groups") or {},
        "cached_at": idx.get("built_at"),
    }


def _brand_product_count(idx: dict, p: dict) -> int:
    """品牌商品量（品牌知名度排序依据）"""
    info = idx.get("brands", {}).get(p.get("brand_id"))
    return (info or {}).get("product_count") or 0
