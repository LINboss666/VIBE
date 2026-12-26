"""挑货功能 - 全品牌商品批量预取与 24h 本地缓存

为解决新品牌页面加载缓慢的问题，将全部优惠品牌（排除大额优惠券专区）的
商品信息批量爬取并缓存到本地磁盘（有效期 24 小时）。已缓存品牌打开页面时
直接读取缓存实现即时加载；缓存过期或缺失时按需重新爬取。

合规说明：
- 仅访问立创商城搜索 JSON API（so.szlcsc.com/query/product）与优惠券数据页面
  （www.szlcsc.com/huodong.html），不访问 robots 禁止的品牌详情页
- 请求频率受 scraper.REQUEST_DELAY_SECONDS 限速（分页间 0.3s）+ 品牌间额外限速，
  避免对目标服务器造成过大负担
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import time
from pathlib import Path
from typing import Callable

from backend.cache import cache
from backend.paths import DATA_DIR
from backend.scraper import (
    BRAND_ID_SCHEME,
    LCSCScraper,
    REQUEST_DELAY_SECONDS,
    LoginRequiredError,
    is_moq_suspect,
    normalize_brand_name,
    stable_brand_id,
)

logger = logging.getLogger(__name__)

# 挑货缓存文件（磁盘持久化，供有效期内即时加载）
PICK_CACHE_FILE = DATA_DIR / "pick_cache.json"  # 旧版单文件（仅作迁移来源；迁移后删除）
PICK_DIR = DATA_DIR / "pick"                 # 新版：按品牌分文件存储目录（09）
PICK_META_FILE = PICK_DIR / "meta.json"      # built_at / failed / 各品牌摘要
# 缓存有效期配置（独立小文件，避免与大缓存文件混存）：以"天"为单位，范围 1-30
PICK_CONFIG_FILE = DATA_DIR / "pick_config.json"
# 默认缓存有效期：1 天（24 小时）
DEFAULT_CACHE_DAYS = 1
MIN_CACHE_DAYS = 1
MAX_CACHE_DAYS = 30
# 单品牌爬取失败后的最大重试次数（不含首次尝试）
PICK_RETRY_TIMES = 2
# 重试间隔（秒）
PICK_RETRY_DELAY = 1.5
# 品牌间额外限速（秒），与 scraper 内部分页限速叠加，尊重站点负载
PICK_BRAND_DELAY = 0.5
# 单品牌整体处理硬超时（秒）：含"爬取 + MOQ增强 + 落盘"。驱动连接假死/网络异常
# 导致某品牌内部无限挂起时，超时强制放弃该品牌并重建浏览器，保证任务持续前进。
# 单品牌上限 2000 件时正常处理约需 300-900s（爬取 ~100s + 详情页 MOQ 增强），
# 1500s 裕量充足且仍能兜底停滞
PICK_BRAND_TIMEOUT = 1500
# 每处理 N 个品牌重建一次浏览器：切断长跑导致的驱动连接劣化，预防假死复发
PICK_BROWSER_REBUILD_EVERY = 10
# 心跳间隔（秒）：爬取期间定期刷新 last_heartbeat，前端据此区分"正常工作中"与"假死停滞"
PICK_HEARTBEAT_INTERVAL = 5
# 关闭爬虫/浏览器时的超时保护（秒）
SCRAPER_CLOSE_TIMEOUT = 10
# 详情页 MOQ 增强并发上限（挑货后台任务内对存疑商品访问详情页提取真实起订量）。
# 站点 WAF 按请求量动态挑战，高并发/高瞬时速率会触发拦截（实测 12 并发连续请求
# 被挑战重定向，独立低负荷 97% 通过）；降至 6 + scraper 内全局限速（~4 req/s）规避
MOQ_ENHANCE_CONCURRENCY = 6
# 品牌爬取完成后、启动详情页 MOQ 增强前的冷却（秒）：搜索 API 刚打完立即连打
# 详情页易触发 WAF 按请求量挑战。此冷却曾为 10s；修复"详情页被误判拦截"的判定后
# （正常页面不再被计数为拦截），实测搜索后直接打详情页无拦截，冷却缩短为 3s
# 即可让速率回落，300 品牌全量挑货可省约 35 分钟纯等待
MOQ_ENHANCE_DELAY = 3
# 某品牌 MOQ 提取被反爬大量拦截后的冷却（秒）：让站点反爬热度进一步衰减，
# 再进入下一品牌，避免连续品牌叠加触发全局拦截
MOQ_BLOCKED_COOLDOWN = 30
# 详情页 MOQ 增强的会话级总请求预算（单次后端进程运行内累计）：站点 WAF 按累计
# 请求量收紧（实测单会话约 5-8k 详情页请求后大量拦截、成功率趋零），超预算后本
# 会话不再发起详情页请求（品牌照常爬取缓存，仅 MOQ 缺省），剩余存疑商品留待
# 下次运行（后端重启即新会话）继续补齐
MOQ_SESSION_BUDGET = 5000

# 会话级已请求详情页计数（进程内累计，后端重启清零）
_MOQ_REQUESTS = 0
# 大额优惠券专区口径：满 100 元及以上（与前端"大额优惠券专区"分类一致）
BIG_COUPON_THRESHOLD = 100


# ==================== 磁盘缓存（24h） ====================

# 内存缓存：挑货缓存文件可能很大（全品牌商品可达数十 MB），
# 请求线程频繁 load_cache 全量读盘会拖慢进度轮询与即时加载，故加短 TTL 内存缓存
_MEM: dict = {"data": None, "ts": 0.0}
_MEM_TTL = 3.0  # 秒

# 缓存代际号：每次落盘/清理 +1，供搜索索引等派生缓存判断是否需要重建
_VERSION: dict = {"n": 0}


def cache_version() -> int:
    """当前挑货缓存代际号（数据变化即递增）。"""
    return _VERSION["n"]


def _bump_version() -> None:
    _VERSION["n"] += 1

# 缓存天数配置的内存缓存（配置读写不频繁，同样加短 TTL 避免反复读盘）
_CONFIG_MEM: dict = {"days": None, "ts": 0.0}


def get_cache_days() -> int:
    """读取用户配置的缓存有效期（天），范围 1-30，读失败时回退默认值"""
    now = time.time()
    if _CONFIG_MEM["days"] is not None and now - _CONFIG_MEM["ts"] < _MEM_TTL:
        return _CONFIG_MEM["days"]
    days = DEFAULT_CACHE_DAYS
    try:
        if PICK_CONFIG_FILE.exists():
            with open(PICK_CONFIG_FILE, encoding="utf-8") as f:
                cfg = json.load(f)
            d = int(cfg.get("cache_days") or DEFAULT_CACHE_DAYS)
            if MIN_CACHE_DAYS <= d <= MAX_CACHE_DAYS:
                days = d
    except (json.JSONDecodeError, OSError, TypeError, ValueError):
        logger.warning("挑货缓存配置读取失败，使用默认值 %d 天", DEFAULT_CACHE_DAYS)
    _CONFIG_MEM.update(days=days, ts=now)
    return days


def set_cache_days(days: int) -> dict:
    """保存用户配置的缓存有效期（天），持久化到磁盘；返回保存结果"""
    days = max(MIN_CACHE_DAYS, min(MAX_CACHE_DAYS, int(days)))
    try:
        PICK_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(PICK_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump({"cache_days": days}, f, ensure_ascii=False)
        _CONFIG_MEM.update(days=days, ts=time.time())
        logger.info("挑货缓存有效期已更新为 %d 天", days)
        return {"cache_days": days, "saved": True}
    except (OSError, TypeError, ValueError) as e:
        logger.error("挑货缓存配置落盘失败: %s", e)
        return {"cache_days": get_cache_days(), "saved": False, "error": str(e)}


def cache_ttl_seconds() -> int:
    """当前缓存有效期（秒）"""
    return get_cache_days() * 86400


def _empty_cache() -> dict:
    return {"built_at": None, "brands": {}, "failed": {}, "brand_id_scheme": BRAND_ID_SCHEME}


def _snapshot(data: dict) -> dict:
    """返回一致快照：顶层与 brands / failed 映射均为新 dict（条目对象本身只读共享）。

    读端拿到的快照不会因为写端后续替换 brands[bid] 而改变，迭代也安全。
    """
    return {
        "built_at": data.get("built_at"),
        "brands": dict(data.get("brands") or {}),
        "failed": dict(data.get("failed") or {}),
        "brand_id_scheme": data.get("brand_id_scheme"),
    }


# ==================== 按品牌分文件存储（09） ====================
# 旧版把全量缓存写进一个 pick_cache.json：每完成一个品牌就整份重写（O(n²) 写放大，
# 实测 129 品牌 / 83MB 缓存时单轮挑货累计写入 ~5GB）。新版按品牌分文件：
#   data/pick/meta.json            —— built_at / failed / 各品牌摘要（小文件，常改）
#   data/pick/<brand_id>.json      —— 单个品牌的完整商品数据（只写一次）
# 旧单文件 pick_cache.json 仅作为迁移来源：首次 load_cache 时备份为
# pick_cache.legacy.bak 后迁移进 data/pick/。回退方式：删除 data/pick/ 并把
# pick_cache.legacy.bak 改回 pick_cache.json 即可（旧版代码可直接读取）。


def _safe_brand_file(brand_id: str) -> Path:
    """brand_id → 品牌文件名（只允许安全字符，其余替换并附哈希防碰撞）。"""
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(brand_id or ""))
    if safe != brand_id or not safe:
        safe = f"{safe}_{hashlib.sha1(str(brand_id).encode('utf-8')).hexdigest()[:8]}"
    return PICK_DIR / f"{safe}.json"


def _write_json_atomic(path: Path, obj) -> None:
    """原子写 JSON：临时文件 + os.replace（失败时保留原文件）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def _read_meta() -> dict | None:
    if not PICK_META_FILE.exists():
        return None
    try:
        with open(PICK_META_FILE, encoding="utf-8") as f:
            meta = json.load(f)
        if not isinstance(meta, dict):
            return None
        meta.setdefault("brands", {})
        meta.setdefault("failed", {})
        meta.setdefault("built_at", None)
        meta.setdefault("brand_id_scheme", BRAND_ID_SCHEME)
        return meta
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("挑货缓存元数据读取失败: %s", e)
        return None


def _write_meta(meta: dict) -> None:
    _write_json_atomic(PICK_META_FILE, meta)


def _load_from_dir() -> dict:
    """从 data/pick/ 目录组装完整缓存（启动后首次读取 / 内存缓存被清空时）。"""
    meta = _read_meta()
    if meta is None:
        return _empty_cache()
    data = _empty_cache()
    data["built_at"] = meta.get("built_at")
    data["failed"] = dict(meta.get("failed") or {})
    for bid in list((meta.get("brands") or {}).keys()):
        path = _safe_brand_file(bid)
        try:
            with open(path, encoding="utf-8") as f:
                entry = json.load(f)
            if isinstance(entry, dict):
                entry.pop("brand_id", None)
                data["brands"][bid] = entry
            else:
                logger.warning("品牌缓存文件格式非法，跳过: %s", path.name)
        except (json.JSONDecodeError, OSError) as e:
            logger.warning("品牌缓存文件读取失败，跳过 %s: %s", path.name, e)
    return data


def _write_dir_store(data: dict) -> None:
    """把整份缓存写入 data/pick/（全量场景：迁移 / 测试 / 外部批量写入）。"""
    meta = {"built_at": data.get("built_at"), "brand_id_scheme": BRAND_ID_SCHEME,
            "failed": dict(data.get("failed") or {}), "brands": {}}
    for bid, entry in (data.get("brands") or {}).items():
        _write_json_atomic(_safe_brand_file(bid), {**entry, "brand_id": bid})
        meta["brands"][bid] = {
            "brand_name": entry.get("brand_name", ""),
            "product_count": len(entry.get("products") or []),
            "cached_at": entry.get("cached_at"),
        }
    # 清理已不在数据里的旧品牌文件（避免旧序号/已删除品牌残留）
    try:
        PICK_DIR.mkdir(parents=True, exist_ok=True)
        keep = {_safe_brand_file(b).name for b in (data.get("brands") or {})}
        for f in PICK_DIR.glob("*.json"):
            if f.name != PICK_META_FILE.name and f.name not in keep:
                f.unlink(missing_ok=True)
    except OSError as e:
        logger.warning("清理过期品牌缓存文件失败（忽略）: %s", e)
    _write_meta(meta)


def save_brand(brand_id: str, entry: dict) -> None:
    """增量保存单个品牌：只写该品牌自己的文件 + 更新 meta（不再整份重写全量缓存）。"""
    try:
        PICK_DIR.mkdir(parents=True, exist_ok=True)
        _write_json_atomic(_safe_brand_file(brand_id), {**entry, "brand_id": brand_id})
        meta = _read_meta() or {"built_at": None, "brand_id_scheme": BRAND_ID_SCHEME, "failed": {}, "brands": {}}
        meta["brands"][brand_id] = {
            "brand_name": entry.get("brand_name", ""),
            "product_count": len(entry.get("products") or []),
            "cached_at": entry.get("cached_at"),
        }
        meta.get("failed", {}).pop(brand_id, None)
        _write_meta(meta)
    except OSError as e:
        logger.error("品牌缓存落盘失败（保留上次成功结果）: %s", e)
        return
    if _MEM["data"] is not None:
        _MEM["data"]["brands"][brand_id] = entry
        (_MEM["data"].get("failed") or {}).pop(brand_id, None)
    _bump_version()


def mark_failed(brand_id: str, info: dict | None) -> None:
    """记录/清除某品牌的失败信息（写 meta 小文件）。"""
    try:
        meta = _read_meta() or {"built_at": None, "brand_id_scheme": BRAND_ID_SCHEME, "failed": {}, "brands": {}}
        if info is None:
            meta.get("failed", {}).pop(brand_id, None)
        else:
            meta.setdefault("failed", {})[brand_id] = info
        _write_meta(meta)
    except OSError as e:
        logger.error("挑货失败记录落盘失败（忽略）: %s", e)
        return
    if _MEM["data"] is not None:
        if info is None:
            (_MEM["data"].get("failed") or {}).pop(brand_id, None)
        else:
            _MEM["data"].setdefault("failed", {})[brand_id] = info
    _bump_version()


def set_built_at(ts: float) -> None:
    """更新整体完成时间（写 meta 小文件）。"""
    try:
        meta = _read_meta() or {"brand_id_scheme": BRAND_ID_SCHEME, "failed": {}, "brands": {}}
        meta["built_at"] = ts
        _write_meta(meta)
    except OSError as e:
        logger.error("挑货完成时间落盘失败（忽略）: %s", e)
        return
    if _MEM["data"] is not None:
        _MEM["data"]["built_at"] = ts
    _bump_version()


def _backup_legacy_file(tag: str) -> None:
    """旧版单文件缓存迁移前先备份（失败不阻塞）。"""
    try:
        if PICK_CACHE_FILE.exists():
            bak = PICK_CACHE_FILE.with_name(f"pick_cache.{tag}.bak")
            shutil.copy2(PICK_CACHE_FILE, bak)
            logger.info("旧版挑货缓存已备份 → %s", bak)
    except OSError as e:
        logger.warning("备份旧版挑货缓存失败（继续）: %s", e)


def _migrate_legacy_cache(data: dict) -> dict:
    """把旧版（brand_id = brand_0/1/2 排序序号）缓存迁移到稳定品牌标识。

    只有能核对身份（条目带 brand_name）的品牌才迁移：按品牌名重新计算稳定标识；
    无法核对身份的条目直接丢弃（备份文件保留现场）。绝不按旧序号复用。
    返回迁移后的新 dict。
    """
    brands = data.get("brands") or {}
    failed = data.get("failed") or {}
    new_brands: dict[str, dict] = {}
    taken: set[str] = set()
    migrated = dropped = 0
    name_to_new: dict[str, str] = {}
    for _old_id, entry in brands.items():
        if not isinstance(entry, dict):
            dropped += 1
            continue
        name = str(entry.get("brand_name") or "").strip()
        if not name:
            dropped += 1
            continue
        nid = stable_brand_id(name, None, taken)
        ne = dict(entry)
        ne["brand_id_source"] = "name_hash"
        old_prods = new_brands.get(nid, {}).get("products") or []
        if old_prods:  # 同名碰撞合并（保留较新）
            ne["products"] = list(old_prods) + list(ne.get("products") or [])
        new_brands[nid] = ne
        name_to_new[name] = nid
        migrated += 1
    new_failed: dict[str, dict] = {}
    for _old_id, f in failed.items():
        if isinstance(f, dict) and f.get("brand_name") in name_to_new:
            new_failed[name_to_new[f["brand_name"]]] = f
    logger.info("挑货缓存迁移到稳定品牌标识: 迁移 %d 个品牌, 丢弃 %d 个无法核对身份的条目", migrated, dropped)
    return {
        "built_at": data.get("built_at"),
        "brands": new_brands,
        "failed": new_failed,
        "brand_id_scheme": BRAND_ID_SCHEME,
    }


def _migrate_legacy_file() -> dict:
    """首次读取旧版单文件 pick_cache.json：备份 → 品牌标识迁移 → 写入 data/pick/ → 移除旧文件。"""
    try:
        with open(PICK_CACHE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = _empty_cache()
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("旧版挑货缓存读取失败: %s", e)
        try:
            os.replace(PICK_CACHE_FILE, PICK_CACHE_FILE.with_suffix(".corrupt"))
            logger.warning("已把损坏缓存移至 %s", PICK_CACHE_FILE.with_suffix(".corrupt"))
        except OSError:
            pass
        return _empty_cache()
    data.setdefault("brands", {})
    data.setdefault("failed", {})
    data.setdefault("built_at", None)
    _backup_legacy_file("legacy")
    if data.get("brand_id_scheme") != BRAND_ID_SCHEME and data.get("brands"):
        _backup_legacy_file("v1")
        data = _migrate_legacy_cache(data)
    data["brand_id_scheme"] = BRAND_ID_SCHEME
    try:
        _write_dir_store(data)
        PICK_CACHE_FILE.unlink(missing_ok=True)
        logger.info("已把单文件挑货缓存迁移为按品牌分文件存储（%d 个品牌）", len(data.get("brands") or {}))
    except OSError as e:
        logger.warning("迁移写入 data/pick/ 失败（本次仅在内存中使用，下次重试）: %s", e)
    return data


def _rekey_by_current_brands(data: dict) -> bool:
    """迁移后的缓存键是"名称哈希"（b_xxx，因为旧缓存只有 brand_name）。

    当前品牌列表（cache["brands"]）拿到官方 ID（lcsc_<id>）后，按规范化品牌名把
    名称哈希键改名为官方 ID，让挑货断点续爬 / 商品即时读取 / 搜索都能命中同一品牌。
    返回是否有改动（有则调用方负责落盘）。
    """
    brands_data = cache.get("brands") or {}
    brands = brands_data.get("brands") or []
    if not brands or not data.get("brands"):
        return False
    id_by_name = {normalize_brand_name(b.get("brand_name") or ""): b.get("brand_id") for b in brands if b.get("brand_id")}
    changed = False
    for bid in list(data["brands"].keys()):
        entry = data["brands"].get(bid)
        if not isinstance(entry, dict):
            continue
        target = id_by_name.get(normalize_brand_name(entry.get("brand_name") or ""))
        if not target or target == bid or target in data["brands"]:
            continue
        entry["brand_id_source"] = "lcsc" if str(target).startswith("lcsc_") else "name_hash"
        data["brands"][target] = entry
        data["brands"].pop(bid, None)
        (data.get("failed") or {}).pop(bid, None)
        changed = True
    if changed:
        logger.info("挑货缓存键按当前品牌列表对齐到官方 ID（%d 个品牌）", len(data["brands"]))
    return changed


def load_cache() -> dict:
    """读取挑货缓存快照。

    - 内存有缓存直接用（写路径 save_brand/mark_failed/set_built_at 会同步更新它）；
    - 否则从 data/pick/ 目录组装；再否则尝试迁移旧版单文件 pick_cache.json。
    - 旧缓存（无 brand_id_scheme 标记）先备份再迁移品牌标识，能按 brand_name 核对
      身份的才迁移，其余丢弃。
    """
    if _MEM["data"] is not None:
        return _snapshot(_MEM["data"])
    if PICK_META_FILE.exists():
        data = _load_from_dir()
    elif PICK_CACHE_FILE.exists():
        data = _migrate_legacy_file()
    else:
        data = _empty_cache()
    # 品牌列表已加载时：把"名称哈希"键对齐到官方 ID（迁移后的缓存也能被断点续爬命中）
    if _rekey_by_current_brands(data):
        try:
            _write_dir_store(data)
        except OSError as e:
            logger.warning("品牌键对齐落盘失败（内存中仍生效）: %s", e)
    _MEM.update(data=data, ts=time.time())
    return _snapshot(data)


def save_cache(data: dict) -> None:
    """整份写入（迁移 / 测试 / 外部批量写入用）；挑货主流程已改用增量 save_brand。

    写入失败时保留上一份成功结果（内存缓存不被覆盖）。
    """
    data["brand_id_scheme"] = BRAND_ID_SCHEME
    try:
        _write_dir_store(data)
    except OSError as e:
        logger.error("挑货缓存落盘失败（保留上次成功结果）: %s", e)
        return
    _MEM.update(data=_snapshot(data), ts=time.time())
    _bump_version()


def _validate_products(products: list[dict]) -> list[dict]:
    """数据校验：过滤缺失商品编号或非法价格的记录，保证缓存数据准确可用"""
    valid = []
    for p in products:
        pid = p.get("product_id") or p.get("product_code")
        price = p.get("price")
        if not pid:
            continue
        if not isinstance(price, (int, float)) or price < 0:
            continue
        valid.append(p)
    return valid


def has_fresh_cache(data: dict, brand_id: str, ttl: int | None = None) -> bool:
    """品牌缓存是否新鲜（存在、非空且在 TTL 内）；ttl 缺省时取用户配置的有效期"""
    if ttl is None:
        ttl = cache_ttl_seconds()
    entry = data.get("brands", {}).get(brand_id)
    if not entry:
        return False
    cached_at = entry.get("cached_at") or 0
    return bool(entry.get("products")) and (time.time() - cached_at) < ttl


def get_brand_products(data: dict, brand_id: str) -> dict | None:
    """按品牌读取缓存商品（不校验新鲜度，由调用方决定）"""
    entry = data.get("brands", {}).get(brand_id)
    if not entry:
        return None
    return {
        "brand_id": brand_id,
        "brand_name": entry.get("brand_name", ""),
        "products": entry.get("products", []),
        "cached_at": entry.get("cached_at"),
        "count": len(entry.get("products") or []),
    }


def overview() -> dict:
    """挑货缓存概况（前端展示：已缓存品牌/商品数/有效期/各品牌新鲜度）"""
    data = load_cache()
    brands = data.get("brands", {})
    now = time.time()
    ttl = cache_ttl_seconds()
    cache_days = get_cache_days()
    brand_map: dict[str, dict] = {}
    earliest_cached = None
    total_products = 0
    fresh_count = 0
    for bid, entry in brands.items():
        cached_at = entry.get("cached_at") or 0
        fresh = (now - cached_at) < ttl and bool(entry.get("products"))
        if fresh:
            fresh_count += 1
        if cached_at and (earliest_cached is None or cached_at < earliest_cached):
            earliest_cached = cached_at
        total_products += len(entry.get("products") or [])
        brand_map[bid] = {
            "brand_name": entry.get("brand_name", ""),
            "product_count": len(entry.get("products") or []),
            "cached_at": cached_at or None,
            "fresh": fresh,
        }
    return {
        "brand_count": len(brands),
        "fresh_count": fresh_count,
        "total_products": total_products,
        "built_at": data.get("built_at"),
        "cache_days": cache_days,
        "expires_at": earliest_cached + ttl if earliest_cached else None,
        "brands": brand_map,
        "version": cache_version(),
    }


def clear_cache() -> int:
    """清除全部挑货缓存（data/pick/ 目录 + 旧单文件 + 内存缓存 + 派生缓存），返回被清除的品牌数。

    调用方需保证挑货任务未在运行（main.py 在任务运行中返回 409）。
    清理后递增缓存代际号，搜索索引等派生缓存随之失效重建。
    """
    data = load_cache()
    count = len(data.get("brands") or {})
    _MEM.update(data=None, ts=0)
    try:
        if PICK_DIR.exists():
            for f in PICK_DIR.glob("*"):
                if f.is_file():
                    f.unlink(missing_ok=True)
        for f in (PICK_CACHE_FILE, PICK_CACHE_FILE.with_suffix(".tmp")):
            if f.exists():
                f.unlink()
        logger.info("挑货缓存已清除（%d 个品牌，目录 %s）", count, PICK_DIR)
    except OSError as e:
        logger.error("清除挑货缓存失败: %s", e)
    _bump_version()
    return count


# ==================== 挑货主流程 ====================


async def _enhance_brand_moq(
    task_scraper,
    products: list[dict],
    should_cancel: Callable[[], bool],
    attempted: set[str],
) -> tuple[int, int]:
    """对"存疑商品"访问详情页提取真实 MOQ，写回商品 dict（供前端展示真实起购价）

    存疑判定：搜索数据 moq<=1 且（整盘封装数 >1 或 存在第二档阶梯价）——这类商品搜索接口
    的 minBuyNumber/价格首档均为 1（看似可散买），但详情页可能标注更高起订量
    （如 "(2000个/圆盘，最小起订量 5 个)" / "起订量：5 个"）。详情页提取失败静默保留原值。

    attempted：本品牌已尝试过详情页的 numeric_id 集合（跨轮次持久化在缓存条目
    moq_attempted 中）。已尝试的直接跳过——被反爬拦截/确实无更高 MOQ 的商品重复请求
    只会叠加站点反爬热度而无收益；force 重跑时传入空集重新尝试。本函数会就地更新
    该集合（追加本次已请求的编号），由调用方持久化。

    返回 (enhanced, blocked)：enhanced 为成功修正件数；blocked 为被反爬拦截件数，
    供上层判断站点反爬热度。
    """
    suspect = [
        p for p in products
        if is_moq_suspect(p)
        and str(p.get("numeric_id") or "") not in attempted
    ]
    if not suspect or should_cancel():
        return 0, 0
    global _MOQ_REQUESTS
    # 会话级预算耗尽：本会话不再发起详情页请求（WAF 按累计请求量收紧），
    # 品牌照常爬取缓存，剩余存疑商品留待下次运行（后端重启即新会话）继续补齐
    if _MOQ_REQUESTS >= MOQ_SESSION_BUDGET:
        logger.info("详情页MOQ会话预算已耗尽（%d/%d），本会话跳过增强",
                    _MOQ_REQUESTS, MOQ_SESSION_BUDGET)
        return 0, 0
    # 处理该品牌全部存疑商品（不再设单品牌件数上限）；会话级预算仍在上面检查
    ids = [str(p.get("numeric_id") or "") for p in suspect]
    # 搜索 API 刚结束立即连打详情页最易触发 WAF 按请求量挑战，先冷却再启动
    await asyncio.sleep(MOQ_ENHANCE_DELAY)
    moq_map, blocked = await task_scraper.fetch_detail_moqs(
        ids, concurrency=MOQ_ENHANCE_CONCURRENCY
    )
    # 记录本次已尝试的编号（含失败），供下轮跳过避免重复请求累加反爬热度
    attempted.update(ids)
    _MOQ_REQUESTS += len(ids)
    if not moq_map:
        # 提取全部失败且大量被拦截：当前站点反爬收紧，冷却让热度衰减再进入下一品牌
        if blocked >= 10 and blocked >= len(ids) * 0.5:
            logger.warning("品牌 MOQ 提取被反爬拦截 %d/%d 件，冷却 %ds 再继续",
                           blocked, len(ids), MOQ_BLOCKED_COOLDOWN)
            await asyncio.sleep(MOQ_BLOCKED_COOLDOWN)
        return 0, blocked
    enhanced = 0
    for p in suspect:
        moq = moq_map.get(str(p.get("numeric_id") or ""))
        if not moq or moq <= 1:
            continue
        p["moq"] = moq
        p["min_buy_number"] = max(int(p.get("min_buy_number") or 1), moq)
        enhanced += 1
    if enhanced:
        logger.info("MOQ 增强完成: %d 件商品起订量由详情页修正", enhanced)
    return enhanced, blocked


async def _close_scraper_safe(task_scraper) -> None:
    """关闭爬虫/浏览器并加超时保护：驱动连接假死时 close 可能永久挂起，
    若此处卡住会导致挑货任务无法结束；超时则忽略，后续品牌自动重建新浏览器"""
    try:
        await asyncio.wait_for(task_scraper.close(), timeout=SCRAPER_CLOSE_TIMEOUT)
    except Exception:
        logger.warning("浏览器关闭超时，忽略（后续品牌将重建新浏览器）")


async def run_pick_task(
    progress: Callable[[dict], None],
    should_cancel: Callable[[], bool],
    force: bool = False,
) -> dict:
    """挑货主流程：遍历全部优惠品牌（排除大额券专区），逐个爬取商品并写入缓存

    Args:
        progress: 进度回调，每次处理完一个品牌调用一次，传入
            {total, done, cached, failed, current, progress, message}
        should_cancel: 返回 True 时立即终止（断点续爬：已缓存品牌保留，下次启动自动跳过）

    Returns:
        汇总 dict: {total, done, cached, excluded, failed, failed_brands,
                    product_count, duration, cancelled}
    """
    # 使用独立爬虫实例：与首页轮询（品牌类型采样等）共用全局 scraper 会产生
    # 浏览器连接竞争（Browser.new_context: 'NoneType' object has no attribute 'send'）
    task_scraper = LCSCScraper()
    hb_task: asyncio.Task | None = None
    try:
        # 1) 品牌列表：优先复用内存缓存（首页已爬取过），否则直接爬取券页面
        brands_data = cache.get("brands")
        if brands_data and brands_data.get("brands"):
            brands = brands_data["brands"]
            logger.info("挑货：复用内存品牌列表 %d 个", len(brands))
        else:
            brands = await task_scraper.fetch_brands()
            if brands:
                cache.set("brands", {"brands": brands, "last_updated": ""}, ttl=1800)
            logger.info("挑货：爬取品牌列表 %d 个", len(brands))
        if not brands:
            raise RuntimeError("未能获取品牌列表，请确认后端可正常访问立创商城")

        # 2) 排除大额优惠券专区（满 100 元及以上）
        targets = [
            b for b in brands
            if (b.get("coupon_threshold") or 0) < BIG_COUPON_THRESHOLD
        ]
        excluded = len(brands) - len(targets)
        logger.info("挑货：品牌 %d 个，排除大额券专区 %d 个，待处理 %d 个",
                    len(brands), excluded, len(targets))
        if not targets:
            raise RuntimeError("无可挑货品牌（全部属于大额优惠券专区）")

        data = load_cache()
        total = len(targets)
        done = 0
        cached = 0
        failed_brands: list[dict] = []
        product_count = 0
        start_ts = time.time()
        login_required_msg: str | None = None
        interrupted_brand: str | None = None

        # 心跳任务：爬取期间定期刷新 last_heartbeat（不追加消息），
        # 前端/状态接口据此区分"正常工作中"与"驱动假死停滞"
        async def _heartbeat() -> None:
            while True:
                await asyncio.sleep(PICK_HEARTBEAT_INTERVAL)
                try:
                    progress({"last_heartbeat": time.time()})
                except Exception:
                    pass

        hb_task = asyncio.create_task(_heartbeat())

        # 单个品牌：爬取商品（含失败重试）+ 详情页 MOQ 增强，返回
        # (有效商品列表, MOQ 增强数, 最后一次错误)。整体由品牌级硬超时兜底。
        # attempted：该品牌已尝试过详情页 MOQ 的 numeric_id 集合（含上一轮持久化的
        # moq_attempted，force 时为待重试的空集），增强时跳过已尝试商品并就地更新。
        async def _crawl_brand(brand: dict, attempted: set[str]) -> tuple[list[dict], int, str]:
            bname = brand.get("brand_name") or ""
            products: list[dict] = []
            last_error = ""
            for attempt in range(PICK_RETRY_TIMES + 1):
                if attempt:
                    await asyncio.sleep(PICK_RETRY_DELAY)
                try:
                    products = await task_scraper.fetch_products_by_brand(bname)
                    if products:
                        break
                    last_error = "爬取返回空数据"
                except LoginRequiredError:
                    raise  # 登录失效：不重试、不记为普通失败，交由主循环中断任务
                except Exception as e:  # noqa: BLE001
                    last_error = str(e)[:200]
                    logger.warning("品牌 '%s' 爬取失败（第 %d 次）: %s",
                                   bname, attempt + 1, last_error)
            valid = _validate_products(products)
            enhanced = 0
            if valid:
                # 详情页 MOQ 增强：对"看似可散买但可能真实起订量更高"的商品访问详情页修正
                try:
                    enhanced, _ = await _enhance_brand_moq(
                        task_scraper, valid, should_cancel, attempted
                    )
                except LoginRequiredError:
                    raise
                except Exception as e:  # noqa: BLE001
                    enhanced = 0
                    logger.warning("品牌 '%s' MOQ 增强失败: %s", bname, str(e)[:150])
            return valid, enhanced, last_error

        for idx, b in enumerate(targets, 1):
            if should_cancel():
                logger.info("挑货任务被取消（已处理 %d/%d）", done, total)
                break
            brand_id = b.get("brand_id")
            brand_name = b.get("brand_name") or ""

            # 已尝试过详情页 MOQ 的编号（跨轮次持久化在缓存条目 moq_attempted）：
            # 非 force 时跳过已尝试商品，避免重复请求叠加站点反爬热度（WAF 按请求量
            # 动态挑战）；force 时清空全部重试（重新获取 Cookie 后的强制重跑场景）
            old_entry = data.get("brands", {}).get(brand_id)
            attempted: set[str] = set()
            if not force:
                attempted = set((old_entry or {}).get("moq_attempted") or [])

            # 3) 断点续爬：有效期内已有新鲜缓存则直接跳过（force=True 时忽略缓存强制重爬，
            #    用于重新获取 Cookie 后强制重跑，让被反爬跳过的 MOQ 增强重新执行）
            if not force and has_fresh_cache(data, brand_id):
                cached += 1
                product_count += len(data["brands"][brand_id].get("products") or [])
                done += 1
                progress({
                    "total": total, "done": done, "cached": cached,
                    "failed": len(failed_brands), "current": brand_name,
                    "progress": round(done / total * 100),
                    "message": f"[跳过] {brand_name} 已有新鲜缓存",
                })
                continue

            # 4) 爬取 + MOQ 增强 + 落盘（品牌级整体硬超时兜底：驱动连接假死/网络异常
            #    导致品牌内部无限挂起时，超时强制放弃该品牌并重建浏览器，任务继续前进）
            valid: list[dict] = []
            enhanced = 0
            last_error = ""
            try:
                valid, enhanced, last_error = await asyncio.wait_for(
                    _crawl_brand(b, attempted), timeout=PICK_BRAND_TIMEOUT
                )
            except LoginRequiredError as e:
                # 登录态失效：立即停止任务（不请求后续品牌），已完成的品牌进度保留，
                # 重新登录获取 Cookie 后再启动挑货会从中断的这个品牌继续。
                login_required_msg = str(e)[:300] or "登录态已失效，请重新登录立创商城并获取 Cookie"
                interrupted_brand = brand_name
                logger.warning("挑货中断：品牌 '%s' 需要登录，停止后续品牌。%s", brand_name, login_required_msg)
                progress({
                    "total": total, "done": done, "cached": cached,
                    "failed": len(failed_brands), "current": brand_name,
                    "progress": round(done / total * 100),
                    "message": f"[中断] {brand_name} 需要重新登录：{login_required_msg}",
                })
                break
            except asyncio.TimeoutError:
                last_error = f"处理超时（>{PICK_BRAND_TIMEOUT // 60}min）"
                logger.warning("品牌 '%s' 处理超时，强制跳过并重建浏览器", brand_name)
                await _close_scraper_safe(task_scraper)

            if valid:
                data["brands"][brand_id] = {
                    "brand_name": brand_name,
                    "products": valid,
                    "cached_at": time.time(),
                    "count": len(valid),
                    "moq_attempted": sorted(attempted),
                }
                data["failed"].pop(brand_id, None)
                product_count += len(valid)
                message = f"[成功] {brand_name} {len(valid)} 件商品"
                if enhanced:
                    message += f"（MOQ 增强 {enhanced} 件）"
                # 09：按品牌增量落盘（只写本品牌文件 + 更新 meta），不再整份重写全量缓存
                await asyncio.to_thread(save_brand, brand_id, data["brands"][brand_id])
            else:
                fail_info = {
                    "brand_name": brand_name,
                    "error": last_error or "无有效商品数据",
                    "attempts": PICK_RETRY_TIMES + 1,
                }
                data["failed"][brand_id] = fail_info
                failed_brands.append({"brand_name": brand_name, "error": last_error or "无有效商品数据"})
                message = f"[失败] {brand_name}（{last_error or '无有效商品数据'}）"
                logger.warning("挑货失败: %s", message)
                await asyncio.to_thread(mark_failed, brand_id, fail_info)
            done += 1
            logger.info("挑货进度: %s (进度 %d/%d)", message, done, total)

            # 5) 请求频率控制：品牌间限速，避免对目标服务器造成负担
            await asyncio.sleep(PICK_BRAND_DELAY)
            progress({
                "total": total, "done": done, "cached": cached,
                "failed": len(failed_brands), "current": brand_name,
                "progress": round(done / total * 100),
                "message": message,
            })

            # 6) 周期性重建浏览器：切断长跑导致的驱动连接劣化（历史停滞根因），
            #    预防假死复发；重建后下一个品牌会自动启动新浏览器
            if idx % PICK_BROWSER_REBUILD_EVERY == 0 and done < total:
                logger.info("挑货：处理 %d 个品牌后重建浏览器（预防驱动连接劣化）", idx)
                await _close_scraper_safe(task_scraper)

        data["built_at"] = time.time()
        await asyncio.to_thread(set_built_at, data["built_at"])
        cancelled = should_cancel()
        return {
            "total": total,
            "done": done,
            "cached": cached,
            "excluded": excluded,
            "failed": len(failed_brands),
            "failed_brands": failed_brands,
            "product_count": product_count,
            "duration": round(time.time() - start_ts, 1),
            "cancelled": cancelled,
            "login_required": login_required_msg is not None,
            "login_message": login_required_msg,
            "interrupted_brand": interrupted_brand,
        }
    finally:
        if hb_task is not None:
            hb_task.cancel()
        await _close_scraper_safe(task_scraper)
