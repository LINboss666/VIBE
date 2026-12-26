"""立创商城爬虫 - 使用 Playwright 爬取样品券专区和商品信息"""
import asyncio
import hashlib
import json
import logging
import re
import time
import unicodedata
from urllib.parse import quote
from playwright.async_api import async_playwright, Browser, BrowserContext, Page
from backend.cookies import load_cookies, has_login_cookies

logger = logging.getLogger(__name__)


class LoginRequiredError(Exception):
    """立创商品搜索/详情页要求登录（未登录会被重定向到登录页），需获取有效 Cookie 后重试。"""


# 搜索被反爬重定向到登录页时，弹浏览器引导登录（节流，避免挑货等批量流程反复弹窗）
_LOGIN_PROMPT_MIN_INTERVAL = 180.0  # 两次弹窗的最小间隔（秒）
_login_prompt_last_ts = 0.0


def _maybe_open_login_page(url: str) -> None:
    """搜索被重定向到登录页时，用 Chrome（其次 Edge）打开登录页引导用户登录（带节流）。

    不用 webbrowser.open：那会走系统默认浏览器（如 QQ 浏览器），在默认浏览器里登录
    不会更新 Chrome 的 Cookie，而登录态正是从 Chrome 配置目录导出的。
    """
    global _login_prompt_last_ts
    # 仅处理登录页重定向（passport.jlc.com/login 等），避免误开其他页面
    if not url or "passport" not in url or "login" not in url:
        return
    now = time.time()
    if now - _login_prompt_last_ts < _LOGIN_PROMPT_MIN_INTERVAL:
        return
    _login_prompt_last_ts = now
    try:
        from urllib.parse import urlsplit as _urlsplit

        from backend.browser_open import open_url

        info = open_url(url)
        _p = _urlsplit(url)
        logger.info(
            "搜索被重定向到登录页，已用 %s 打开登录页: %s",
            info.get("browser_label") or info.get("browser"),
            f"{_p.scheme}://{_p.netloc}{_p.path}",
        )
    except Exception as e:  # noqa: BLE001
        logger.warning("打开登录页失败: %s", e)


def _is_login_redirect(url: str) -> bool:
    """判断 URL 是否为立创登录重定向（passport.jlc.com/login 等）。"""
    u = (url or "").lower()
    return "passport" in u and "login" in u


LCSC_HUODONG_URL = "https://www.szlcsc.com/huodong.html"
LCSC_SEARCH_URL = "https://so.szlcsc.com/global.html?k={}"
LCSC_SEARCH_API_URL = "https://so.szlcsc.com/query/product"
LCSC_PRODUCT_URL = "https://item.szlcsc.com/{}.html"
# 商品搜索最多抓取的页数上限（页数由搜索 API 的 countPage 自动识别，此值为安全上限）
MAX_SEARCH_PAGES = 100
# 站点搜索接口对「单次查询」的封顶：countPage 最多 50 页 × 30 件 = 1500 件（实测第 51 页返回 result=null）。
# 命中封顶时按 SSR 的 catalogGroup（各分类真实计数）用 catalogIdFilter 拆分查询、合并去重，才能拿到 1500 以上的全部商品。
MAX_FLAT_QUERY_PAGES = 50
# 分类拆分模式下的总页数安全上限（约 15000 件）与单品牌商品上限
MAX_SPLIT_TOTAL_PAGES = 500
MAX_PRODUCTS_PER_BRAND = 6000
# 请求频率控制：相邻两次搜索 API 请求的最小间隔（秒），避免对目标站点造成压力
# （实测全程无 429/限流，0.15s 间隔配合 30 件/页已足够礼貌）
REQUEST_DELAY_SECONDS = 0.15
# 详情页 MOQ 提取的全局请求限速间隔（秒）：所有并发 worker 共享同一节奏。
# 站点 WAF 按请求量动态挑战（挑战页 + JS 自动 ?alichlgref=... 重载）。此前按
# ~4.7 req/s 保守限速 0.25s；修复"详情页被误判拦截"的判定后（正常页面不再被计数
# 为拦截，实测 40 件/293 件批次均 0 拦截），限速放宽至 0.2s（5 req/s）仍低于
# 搜索接口的 0.15s 间隔节奏，提速约 25% 且保持安全余量
DETAIL_PAGE_RATE_INTERVAL = 0.2
# 单批提前止损阈值：被拦截请求数达到该比例（且 ≥ 最小量）时终止本批剩余请求，
# 避免 WAF 收紧后继续加压浪费额度（剩余商品留待下轮重试）
DETAIL_ABORT_BLOCKED_RATIO = 0.5
DETAIL_ABORT_MIN_BLOCKED = 10
# 爬取 PDF 附件域的固定前缀（fileTypeVOList.fileUrl 为相对路径）
DATASHEET_BASE_URL = "https://atta.szlcsc.com"
# 商品图片分隔符（luceneBreviaryImageUrls 用 <$> 分隔多图）
IMAGE_URL_SEPARATOR = "<$>"
# 样品券专区在 couponsDataList 中的分区代码（来自 partitionList: frontPartitionCode="2"）
SAMPLE_COUPON_PARTITION = "2"
# 分区代码 -> 展示名称（来自 partitionList.frontPartitionName）
PARTITION_NAMES = {
    "1": "精选专区",
    "2": "样品券专区",
    "5": "工业品专区",
    "13": "更多优惠券专区",
    "14": "面板定制专区",
    "plus": "PLUS专区",
}


# 品牌标识方案版本：2 = 稳定标识（lcsc_<官方ID> 或 b_<名称哈希>），不再使用排序序号
BRAND_ID_SCHEME = 2


def normalize_brand_name(name: str) -> str:
    """品牌名规范化（用于生成确定性标识与比较）：NFKC、去空白、大小写折叠。"""
    s = unicodedata.normalize("NFKC", str(name or ""))
    s = re.sub(r"\s+", "", s)
    return s.casefold()


def parse_brand_ids(raw) -> list[str]:
    """解析券数据里的 brandIds（可能是 '123,456' / [123, 456] / 纯数字串），返回去重 ID 列表。"""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple, set)):
        parts = [str(x).strip() for x in raw]
    else:
        parts = re.findall(r"[0-9A-Za-z_\-]+", str(raw))
    out: list[str] = []
    for x in parts:
        if x and x not in out:
            out.append(x)
    return out


def name_hash_brand_id(brand_name: str) -> str:
    """规范化品牌名 → 确定性标识（同一品牌名永远得到同一 ID）。"""
    norm = normalize_brand_name(brand_name)
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:12]
    return f"b_{digest}"


def stable_brand_id(brand_name: str, lcsc_ids: list[str] | None = None,
                    taken: set[str] | None = None) -> str:
    """生成稳定品牌标识。

    - 商城官方 brandIds 唯一（恰好 1 个）→ lcsc_<官方ID>；
    - 缺失或多品牌券无法一一对应 → 规范化品牌名的 SHA1 确定性标识 b_<12位hex>；
    - taken 不为 None 时做冲突检测：若标识已被其它品牌占用，追加品牌名哈希后缀。
    """
    ids = [str(x).strip() for x in (lcsc_ids or []) if str(x).strip()]
    if len(ids) == 1:
        bid = f"lcsc_{ids[0]}"
    else:
        bid = name_hash_brand_id(brand_name)
    if taken is not None:
        if bid in taken:
            suffix = hashlib.sha1(normalize_brand_name(brand_name).encode("utf-8")).hexdigest()[:6]
            base = f"{bid}_{suffix}"
            bid = base
            n = 2
            while bid in taken:
                bid = f"{base}_{n}"
                n += 1
        taken.add(bid)
    return bid


def _as_float(v) -> float:
    try:
        f = float(v)
        return f if f == f and f not in (float("inf"), float("-inf")) else 0.0
    except (TypeError, ValueError):
        return 0.0


def is_moq_suspect(p: dict) -> bool:
    """存疑 MOQ 判定（挑货与实时品牌爬取共用，避免两处逻辑漂移）

    搜索数据 moq<=1 且（整盘封装数 >1 或 存在第二档阶梯价）——这类商品搜索接口的
    minBuyNumber/价格首档均为 1（看似可散买），但详情页可能标注更高起订量
    （如 "(2000个/圆盘，最小起订量 5 个)" / "起订量：5 个"）。
    """
    return (
        int(p.get("moq") or 1) <= 1
        and (int(p.get("encapsulation_number") or 0) > 1 or len(p.get("price_tiers") or []) > 1)
    )


class LCSCScraper:
    def __init__(self, cookie_file: str | None = None):
        self._browser: Browser | None = None
        self._playwright = None
        # 加载已导出的 Chrome 登录态（cookies.json），存在则注入爬虫会话
        self._cookie_file = cookie_file
        self._storage_state = load_cookies(cookie_file)
        self._has_login = False
        # 连续多少个「品牌采样」被重定向到登录页（fetch_brand_metrics / fetch_brand_types 维护）：
        # 上游的全量采样循环（品牌推荐分析、品牌类型分布）据此提前终止，避免登录态失效时
        # 每个品牌白等一次重定向（355 个品牌 × ~11s ≈ 1 小时）还持续打站点。
        self._login_required_streak = 0
        # 最近一次第 1 页 SSR 解析出的搜索元信息（count_page / total_count / page_size / catalog_group）
        self._last_search_meta: dict | None = None
        if self._storage_state:
            n = len(self._storage_state.get("cookies", []))
            self._has_login = has_login_cookies(self._storage_state.get("cookies", []))
            logger.info("已加载登录态 Cookie（%d 个，登录票据 %s）", n,
                        "有效" if self._has_login else "缺失")
        else:
            logger.warning("未找到 cookies.json，将使用无登录态抓取（可能触发需登录/验证码）")
        if not self._has_login:
            logger.warning("当前未登录立创（缺少 tgc 登录票据）：商品搜索/详情页要求登录，商品数据将无法抓取")

    def reload_cookies(self, cookie_file: str | None = None) -> bool:
        """重新加载 cookies.json（「获取 Cookie」成功后调用，使新登录态即时生效）。

        模块级单例 scraper 在进程启动时只加载一次 Cookie；用户重新「获取 Cookie」后
        必须刷新，否则仍沿用旧的无登录态，导致商品仍无法抓取。返回是否检测到有效登录票据。
        """
        self._storage_state = load_cookies(cookie_file or self._cookie_file)
        if self._storage_state:
            self._has_login = has_login_cookies(self._storage_state.get("cookies", []))
        else:
            self._has_login = False
        logger.info("已刷新登录态：%s（登录票据 %s）",
                    "找到 cookies.json" if self._storage_state else "无 cookies.json",
                    "有效" if self._has_login else "缺失")
        return self._has_login

    def has_valid_login(self) -> bool:
        """当前是否持有有效的立创登录票据（tgc）。"""
        return self._has_login

    async def _ensure_browser(self) -> Browser:
        if self._browser is None or not self._browser.is_connected():
            logger.info("启动 Chromium 浏览器...")
            self._playwright = await async_playwright().start()
            # 站点 WAF 按 UA 指纹拦截 chrome-headless-shell（UA 含 "HeadlessChrome"
            # 标记，实测详情页 100% 被挑战重定向）。改用完整 Chromium 内核 +
            # --headless=new：无窗口运行且 UA 为标准 Chrome，详情页 MOQ 提取
            # 可正常通过（实测 100% 成功）。
            self._browser = await self._playwright.chromium.launch(
                headless=False,
                args=[
                    "--headless=new",
                    "--disable-blink-features=AutomationControlled",
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                ]
            )
            logger.info("Chromium 浏览器启动完成")
        return self._browser

    async def _new_page(self) -> Page:
        """创建带登录态的页面（若有 cookies.json 则自动注入）"""
        browser = await self._ensure_browser()
        if self._storage_state:
            context = await browser.new_context(storage_state=self._storage_state)
        else:
            context = await browser.new_context()
        logger.debug("创建新页面（登录态注入: %s）", bool(self._storage_state))
        return await context.new_page()

    async def close(self):
        if self._browser:
            logger.info("关闭 Chromium 浏览器")
            await self._browser.close()
            self._browser = None
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None

    async def fetch_brands(self) -> list[dict]:
        """爬取样品券专区品牌优惠券列表（基于 __NEXT_DATA__ 全量解析 + 动态适配）"""
        logger.info("开始爬取品牌优惠券: %s", LCSC_HUODONG_URL)
        page = await self._new_page()

        try:
            await page.goto(LCSC_HUODONG_URL, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(3000)

            coupons_data = await self._extract_coupons_data(page)
            brands = self._parse_brands_from_coupons(coupons_data)
            logger.info("品牌优惠券解析完成: 共 %d 个品牌", len(brands))
            return brands
        except Exception as e:
            logger.error("品牌优惠券爬取失败: %s", e, exc_info=True)
            return []
        finally:
            await self._close_page(page)

    async def fetch_coupons(self) -> dict:
        """
        全量爬取优惠券数据（含自动页数识别 + 统计）。
        返回: {coupons, partitions, total_count, pages_scanned, source}
        """
        logger.info("开始全量爬取优惠券: %s", LCSC_HUODONG_URL)
        page = await self._new_page()
        try:
            await page.goto(LCSC_HUODONG_URL, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(3000)

            # 自动页数识别：检查页面分页控件，遍历所有页合并全量数据
            total_pages = await self._detect_page_count(page)
            logger.info("优惠券页面总数识别: %d 页", total_pages)

            all_coupons: list[dict] = []
            seen_coupon_ids: set = set()
            for pg in range(1, total_pages + 1):
                if pg > 1:
                    await self._goto_page(page, pg)
                    await page.wait_for_timeout(2000)
                coupons_data = await self._extract_coupons_data(page)
                coupons = self._flatten_coupons(coupons_data)
                logger.info("第 %d 页获取 %d 条优惠券", pg, len(coupons))
                for c in coupons:
                    cid = c.get("coupon_id")
                    if cid not in seen_coupon_ids:
                        seen_coupon_ids.add(cid)
                        all_coupons.append(c)

            # 重新统计（以合并后的全量数据为准）
            partition_map: dict[str, dict] = {}
            sample_brands: set = set()
            for c in all_coupons:
                part = str(c.get("partition") or "unknown")
                entry = partition_map.setdefault(part, {"code": part, "count": 0})
                entry["count"] += 1
                if part == SAMPLE_COUPON_PARTITION and c.get("brand_name"):
                    sample_brands.add(c["brand_name"])
            result = {
                "coupons": all_coupons,
                "partitions": [
                    {
                        "code": p,
                        "name": PARTITION_NAMES.get(p, f"分区{p}"),
                        "count": entry["count"],
                    }
                    for p, entry in sorted(partition_map.items(), key=lambda x: x[0])
                ],
                "total_count": len(all_coupons),
                "sample_partition": {
                    "code": SAMPLE_COUPON_PARTITION,
                    "name": PARTITION_NAMES.get(SAMPLE_COUPON_PARTITION, "样品券专区"),
                    "count": partition_map.get(SAMPLE_COUPON_PARTITION, {}).get("count", 0),
                    "brand_count": len(sample_brands),
                },
                "pages_scanned": total_pages,
                "source": "next_data",
                "last_updated": __import__("datetime").datetime.now(
                    __import__("datetime").timezone(__import__("datetime").timedelta(hours=8))
                ).isoformat(),
            }
            logger.info("全量优惠券爬取完成: 共%d条 分区%d个 页数%d", len(all_coupons), len(partition_map), total_pages)
            return result
        except Exception as e:
            logger.error("全量优惠券爬取失败: %s", e, exc_info=True)
            return {"coupons": [], "partitions": [], "total_count": 0, "sample_partition": {}, "pages_scanned": 0, "source": "error"}
        finally:
            await self._close_page(page)

    # ---------- 页面分页机制（自动识别 + 动态适配） ----------

    async def _detect_page_count(self, page: Page) -> int:
        """自动识别优惠券列表总页数：优先读取 __NEXT_DATA__ 中的分页字段，
        否则检查 DOM 分页控件（页码/下一页）。无分页机制时返回 1（全量数据内嵌）。"""
        try:
            # 1) __NEXT_DATA__ 中的分页字段
            next_data = await page.evaluate(
                "() => document.getElementById('__NEXT_DATA__')?.textContent || ''"
            )
            if next_data:
                data = json.loads(next_data)
                pp = data.get("props", {}).get("pageProps", {})
                for key in ("totalPage", "totalPages", "pageCount", "countPage"):
                    if pp.get(key):
                        val = int(pp[key])
                        if val > 0:
                            logger.debug("从 __NEXT_DATA__ 识别到总页数: %d (字段 %s)", val, key)
                            return val
            # 2) DOM 分页控件（如 "1 2 3 ... 下一页"）
            pager = await page.query_selector(".pagination, .page, [class*='pag']")
            if pager:
                text = await pager.inner_text()
                nums = [int(n) for n in re.findall(r"\d+", text)]
                max_pg = max(nums) if nums else 1
                logger.debug("从 DOM 分页控件识别到总页数: %d", max_pg)
                return max_pg
        except Exception as e:
            logger.debug("页数识别异常（按单页处理）: %s", e)
        return 1

    async def _goto_page(self, page: Page, page_num: int):
        """跳转到指定页（当前站无分页；若未来有分页控件，可在此扩展点击页码）"""
        try:
            pager = await page.query_selector(".pagination, .page, [class*='pag']")
            if pager:
                link = pager.locator(f"text={page_num}").first
                await link.click()
        except Exception:
            logger.warning("无法点击分页页码 %d（跳过，保留当前页数据）", page_num)

    # ---------- __NEXT_DATA__ 解析 ----------

    async def _extract_coupons_data(self, page: Page) -> dict:
        """从页面 __NEXT_DATA__ 提取 couponsDataList；失败则回退 DOM 文本解析"""
        try:
            next_data = await page.evaluate(
                "() => document.getElementById('__NEXT_DATA__')?.textContent || ''"
            )
            if next_data:
                data = json.loads(next_data)
                cd = data.get("props", {}).get("pageProps", {}).get("couponsDataList") or {}
                if cd:
                    logger.debug("成功解析 __NEXT_DATA__ couponsDataList (size=%d)", len(json.dumps(cd)))
                    return cd
        except Exception as e:
            logger.warning("__NEXT_DATA__ 解析失败: %s", e)

        # 回退：DOM 文本解析（兼容页面结构变化）
        logger.warning("回退到 DOM 文本解析优惠券")
        text = await page.inner_text("body")
        return {"_dom_text": text}

    def _flatten_coupons(self, coupons_data: dict) -> list[dict]:
        """将 couponsDataList.couponModelVOListMap 的所有分区券扁平化为统一结构"""
        if "_dom_text" in coupons_data:
            return self._parse_coupons_from_text(coupons_data["_dom_text"])

        coupons = []
        cmap = coupons_data.get("couponModelVOListMap") or {}
        for part_code, lst in cmap.items():
            if not isinstance(lst, list):
                continue
            for c in lst:
                if not isinstance(c, dict):
                    continue
                coupons.append({
                    "coupon_id": c.get("couponId"),
                    "coupon_name": c.get("couponName", ""),
                    "coupon_amount": c.get("couponAmount"),
                    "min_order_money": c.get("minOrderMoney"),
                    "brand_name": self._clean_brand_name(c.get("brandNames") or ""),
                    "brand_names_raw": c.get("brandNames") or "",
                    "brand_ids": c.get("brandIds") or "",
                    "catalog_names": c.get("catalogNames") or "",
                    "catalog_ids": c.get("catalogIds") or "",
                    "target_url": c.get("targetUrl") or "",
                    "partition": part_code,
                    "customer_max_num": c.get("customerMaxNum"),
                    "use_coupon_limit": c.get("useCouponLimit"),
                    "day_grant_number": c.get("dayGrantNumber"),
                })
        return coupons

    @staticmethod
    def _clean_brand_name(raw: str) -> str:
        """从 brandNames（如 'RESI(开步睿思)'）提取中文品牌名；失败保留原文"""
        raw = raw.strip()
        m = re.search(r"[\u4e00-\u9fa5]+", raw)
        return m.group(0) if m else raw

    @staticmethod
    def _partition_stats(coupons_data: dict) -> list[dict]:
        """统计各分区券数量分布"""
        if "_dom_text" in coupons_data:
            return []
        cmap = coupons_data.get("couponModelVOListMap") or {}
        return [
            {"code": part, "name": PARTITION_NAMES.get(part, f"分区{part}"), "count": len(lst)}
            for part, lst in cmap.items() if isinstance(lst, list)
        ]

    def _parse_brands_from_coupons(self, coupons_data: dict) -> list[dict]:
        """从全量券数据中聚合样品券专区（分区2）品牌列表

        - 每个品牌保留其全部样品券（coupon_id / 门槛 / 减免 / 适用范围），供凑单按真实券计算；
        - brand_id 为稳定标识（见 stable_brand_id），不再使用排序下标（旧 brand_{i} 会因
          品牌增删或券额变化整体平移，导致缓存串品牌）。
        """
        coupons = self._flatten_coupons(coupons_data)
        if not coupons:
            logger.warning("未解析到任何优惠券数据")
            return []

        # 只取样品券专区
        sample = [c for c in coupons if str(c.get("partition")) == SAMPLE_COUPON_PARTITION]
        if not sample:
            logger.warning("样品券专区（分区 %s）未找到券数据，全量 %d 条", SAMPLE_COUPON_PARTITION, len(coupons))
            return []

        # 按品牌聚合：保留全部券 + 取金额最大的一张作为代表（跳过无品牌名的通用券）
        brand_map: dict[str, dict] = {}
        for c in sample:
            bname = c.get("brand_name") or ""
            if not bname:
                logger.debug("跳过无品牌名通用券: %s", c.get("coupon_name", ""))
                continue
            entry = brand_map.setdefault(
                bname,
                {"coupon_count": 0, "coupon_names": set(), "coupons": [], "_ids": set()},
            )
            entry["coupon_count"] += 1
            amount = _as_float(c.get("coupon_amount"))
            threshold = _as_float(c.get("min_order_money"))
            catalog_names = str(c.get("catalog_names") or "").strip()
            cid = str(c.get("coupon_id") or "").strip() or f"anon_{len(entry['coupons'])}"
            if not any(x["coupon_id"] == cid for x in entry["coupons"]):
                entry["coupons"].append({
                    "coupon_id": cid,
                    "coupon_name": c.get("coupon_name") or "",
                    "amount": amount,
                    "threshold": threshold,
                    "brand_name": bname,
                    "brand_names_raw": c.get("brand_names_raw") or "",
                    "brand_ids": c.get("brand_ids") or "",
                    "catalog_names": catalog_names,
                    "catalog_ids": c.get("catalog_ids") or "",
                    "target_url": c.get("target_url") or "",
                    # 适用范围：无品类限制=仅品牌范围；带 catalog 限制=品牌+品类（品类名无法与商品类型精确对应时标待确认）
                    "scope": "brand" if not catalog_names else "brand+catalog",
                })
            entry["_ids"].update(parse_brand_ids(c.get("brand_ids")))
            if amount > entry.get("coupon_amount", 0):
                entry["coupon_amount"] = amount
                entry["coupon_threshold"] = threshold
            if c.get("coupon_name"):
                entry["coupon_names"].add(c["coupon_name"])

        brands = []
        taken: set[str] = set()
        for bname, e in sorted(
            brand_map.items(), key=lambda x: (x[1].get("coupon_threshold") or 0, -(x[1].get("coupon_amount") or 0), x[0])
        ):
            lcsc_ids = sorted(e["_ids"])
            bid = stable_brand_id(bname, lcsc_ids, taken)
            coupons_sorted = sorted(
                e["coupons"], key=lambda x: (x["threshold"], -x["amount"], x["coupon_id"])
            )
            # 品牌简介：由合法爬取的券信息聚合生成（品牌页 robots 禁止，不额外爬取）
            intro = (f"{bname} 为立创商城样品券合作品牌。当前提供满{e.get('coupon_threshold') or 0}"
                     f"减{e.get('coupon_amount') or 0}样品券，共 {e.get('coupon_count', 1)} 张可用券，"
                     f"可用于该品牌下现货商品，助你低门槛体验样品采购。")
            brands.append({
                "brand_id": bid,
                "brand_id_source": "lcsc" if len(lcsc_ids) == 1 else "name_hash",
                "brand_name": bname,
                # 品牌 LOGO：品牌页(/brand_page/)被 robots 禁止，采用前端生成式品牌标识，
                # 此字段预留，未来若获取到合规图片源可填充
                "brand_logo": "",
                "brand_intro": intro,
                "coupon_amount": e.get("coupon_amount") or 0,
                "coupon_threshold": e.get("coupon_threshold") or 0,
                "coupon_count": e.get("coupon_count", 1),
                "coupons": coupons_sorted,
                "product_count": 0,
            })
            logger.debug("聚合品牌: %s(%s) 满%s减%s 券数%d", bname, bid, e.get("coupon_threshold"), e.get("coupon_amount"), e.get("coupon_count"))
        return brands

    def _parse_coupons_from_text(self, text: str) -> list[dict]:
        """从页面纯文本解析样品券品牌优惠券（DOM 回退方案，输出统一 coupon 结构）"""
        lines = [l.strip() for l in text.split("\n") if l.strip()]

        # 找到"样品券专区"位置
        sample_start = -1
        for i, line in enumerate(lines):
            if "样品券专区" in line:
                sample_start = i
                break

        if sample_start < 0:
            logger.warning("页面中未找到'样品券专区'标记，返回空品牌列表（页面可能未加载/需登录）")
            return []
        logger.debug("找到'样品券专区'，起始行: %d，总行数: %d", sample_start, len(lines))

        # 从样品券专区开始解析，直到遇到"工业品专区"或其他大标题
        coupons = []
        i = sample_start + 1
        seen_keys = set()

        while i < len(lines):
            line = lines[i]

            # 遇到下一页的分页数字或新专区则停止
            if re.match(r"^\d+$", line) and i + 1 < len(lines) and re.match(r"^\d+$", lines[i + 1]):
                # 分页，跳过
                while i < len(lines) and re.match(r"^\d+$", lines[i]):
                    i += 1
                i += 1
                continue

            if "专区" in line and "样品券" not in line and len(line) < 20:
                logger.debug("遇到新专区'%s'，停止解析（已解析 %d 个品牌）", line, len(coupons))
                break

            # 匹配优惠券：￥ + 金额 + 门槛 + 券名 + 已领 + 立即抢券
            # 格式: ￥ \n 15 \n 满16可用 \n 15元XXX品牌商品券 \n 已领 NNN \n 立即抢券
            if line == "￥" and i + 5 < len(lines):
                amount_str = lines[i + 1]
                threshold_str = lines[i + 2]
                coupon_name = lines[i + 3]
                claimed_str = lines[i + 4]
                action_str = lines[i + 5]

                # 验证格式
                if (re.match(r"^\d+(\.\d+)?$", amount_str) and
                    re.match(r"^满\d+", threshold_str) and
                    ("品牌" in coupon_name or "商品券" in coupon_name) and
                    "已领" in claimed_str and
                    "立即抢券" in action_str):

                    amount = float(amount_str)
                    threshold_match = re.search(r"满\s*(\d+\.?\d*)", threshold_str)
                    threshold = float(threshold_match.group(1)) if threshold_match else amount + 1

                    # 提取品牌名：格式 "<品牌新人>15元索斯特品牌商品券"
                    brand_name = coupon_name
                    brand_name = re.sub(r"<[^>]*>", "", brand_name)          # 去标签<品牌新人>
                    brand_name = re.sub(r"^\d+\.?\d*\s*元\s*", "", brand_name)  # 去"15元" (必须在去折之前)
                    brand_name = re.sub(r"^\d+\.?\d*折?\s*", "", brand_name) # 去"9.5折"
                    brand_name = re.sub(r"品牌商品券$", "", brand_name)        # 去末尾"品牌商品券"
                    brand_name = re.sub(r"品牌指定类目商品券$", "", brand_name)
                    brand_name = re.sub(r"品牌\s*$", "", brand_name)          # 清理残留
                    brand_name = brand_name.strip()

                    key = f"{brand_name}|{amount}|{threshold}"
                    if brand_name and key not in seen_keys:
                        seen_keys.add(key)
                        coupons.append({
                            "coupon_id": f"dom_{len(coupons)}",
                            "coupon_name": coupon_name,
                            "coupon_amount": amount,
                            "min_order_money": threshold,
                            "brand_name": brand_name,
                            "brand_names_raw": brand_name,
                            "brand_ids": "",
                            "catalog_names": "",
                            "catalog_ids": "",
                            "target_url": "",
                            "partition": SAMPLE_COUPON_PARTITION,
                            "customer_max_num": None,
                            "use_coupon_limit": None,
                            "day_grant_number": None,
                        })
                        logger.debug("解析到品牌券: %s 满%s减%s", brand_name, threshold_str, amount_str)
                    else:
                        logger.debug("品牌券已存在或品牌名为空，跳过: '%s'", coupon_name)

                    i += 6
                    continue
                else:
                    logger.debug("疑似券块但格式不符，跳过: 金额='%s' 门槛='%s' 券名='%s'",
                                 amount_str, threshold_str, coupon_name)

            i += 1

        return coupons

    async def _close_page(self, page: Page):
        """关闭页面及其所属上下文（避免连接泄漏）"""
        try:
            context = page.context
            await page.close()
            await context.close()
        except Exception:
            pass

    async def fetch_products_by_brand(self, brand_name: str) -> list[dict]:
        """获取某品牌下的商品列表（搜索 JSON API + 自动分页遍历 + 品牌归属校验）。

        站点搜索接口对「单次查询」封顶 50 页 × 30 件 = 1500 件（第 51 页返回 result=null）。
        命中封顶时 SSR 的 catalogGroup 会给出各分类的真实计数（合计通常远超 1500）——
        按分类（catalogIdFilter）拆分查询再合并去重，才能拿到该品牌的全部商品。
        """
        logger.info("开始爬取品牌商品: %s", brand_name)
        # 快速预检：立创商品搜索现已要求登录（未登录搜索页会被重定向到登录页），
        # 缺登录票据时直接给出明确错误，避免无谓启动浏览器/导航后仍返回 0 件
        if not self._has_login:
            raise LoginRequiredError(
                f"抓取品牌商品「{brand_name}」需要登录立创商城：当前未检测到有效登录票据（tgc）。"
                "请先在浏览器登录 www.szlcsc.com，再到应用「Cookie 面板」点击「获取 Cookie」后重试。"
            )
        browser = await self._ensure_browser()
        if self._storage_state:
            context = await browser.new_context(storage_state=self._storage_state)
        else:
            context = await browser.new_context()
        context.set_default_timeout(15000)

        try:
            products: list[dict] = []
            filtered_out = 0
            pages_fetched = 0
            count_page = 1
            split_categories: list[tuple[str, int]] = []

            def _collect(page_products: list[dict]) -> None:
                nonlocal filtered_out
                for p in page_products:
                    bname = p.get("brand_name") or ""
                    if bname and brand_name and brand_name not in bname:
                        filtered_out += 1
                        logger.debug("品牌归属不匹配，剔除: 目标='%s' 实际='%s' 商品=%s",
                                     brand_name, bname, p.get("product_id"))
                        continue
                    products.append(p)

            # 复用同一页面：第 1 页导航一次，后续页用页面内 fetch（避免 WAF 按导航次数限流）
            page = await context.new_page()
            try:
                logger.info("抓取 '%s' 第 1 页...", brand_name)
                page_products, cp = await self._fetch_products_api(context, brand_name, 1, page=page)
                pages_fetched += 1
                count_page = cp
                _collect(page_products)

                meta = self._last_search_meta or {}
                total_count = int(meta.get("total_count") or 0)
                page_size = int(meta.get("page_size") or 30) or 30
                cats: list[tuple[str, int]] = [
                    (str(c.get("value")), int(c.get("count") or 0))
                    for c in (meta.get("catalog_group") or [])
                    if str(c.get("value") or "").strip() and int(c.get("count") or 0) > 0
                ]
                cat_sum = sum(n for _, n in cats)
                flat_cap = MAX_FLAT_QUERY_PAGES * page_size
                capped = count_page >= MAX_FLAT_QUERY_PAGES and total_count >= flat_cap
                if capped and len(cats) > 1 and cat_sum > total_count:
                    split_categories = cats
                    logger.info(
                        "品牌 '%s' 命中站点单查询上限 %d 件；分类合计 %d 件（%d 个分类）→ 按分类拆分抓全",
                        brand_name, total_count, cat_sum, len(cats),
                    )
                else:
                    logger.info("第 1 页返回 %d 件商品（总页数=%d 总商品数=%s）",
                                len(page_products), count_page, total_count or "?")

                if split_categories:
                    stopped = False
                    for cid, ccount in split_categories:
                        if stopped:
                            break
                        cat_pages = max(1, (ccount + page_size - 1) // page_size)
                        for pg in range(1, cat_pages + 1):
                            if pages_fetched >= MAX_SPLIT_TOTAL_PAGES or len(products) >= MAX_PRODUCTS_PER_BRAND:
                                stopped = True
                                logger.info("品牌 '%s' 分类拆分达到安全上限（已抓 %d 页 / %d 件），提前结束",
                                            brand_name, pages_fetched, len(products))
                                break
                            cat_products, _ = await self._fetch_products_api(
                                context, brand_name, pg, page=page, catalog_id=cid)
                            pages_fetched += 1
                            if not cat_products:
                                break
                            _collect(cat_products)
                            await asyncio.sleep(REQUEST_DELAY_SECONDS)
                else:
                    page_num = 1
                    while page_num < count_page and page_num < MAX_SEARCH_PAGES:
                        page_num += 1
                        logger.info("抓取 '%s' 第 %d 页...", brand_name, page_num)
                        page_products, _cp = await self._fetch_products_api(context, brand_name, page_num, page=page)
                        pages_fetched += 1
                        logger.info("第 %d 页返回 %d 件商品（总页数=%d）", page_num, len(page_products), count_page)
                        if not page_products:
                            break
                        _collect(page_products)
                        await asyncio.sleep(REQUEST_DELAY_SECONDS)
            finally:
                try:
                    await page.close()
                except Exception:
                    pass

            # 去重并限制返回数量
            seen = set()
            unique = []
            for p in products:
                if p["product_id"] and p["product_id"] not in seen:
                    seen.add(p["product_id"])
                    unique.append(p)
            result = unique[:MAX_PRODUCTS_PER_BRAND]
            logger.info("商品抓取完成: 品牌='%s' 原始%d件 过滤%d件 去重后%d件 返回%d件（请求%d页%s）",
                        brand_name, len(products), filtered_out, len(unique), len(result), pages_fetched,
                        "，分类拆分" if split_categories else "")
            return result
        finally:
            # 关闭超时保护：驱动连接假死时 context.close 可能永久挂起，
            # 由调用方品牌级硬超时兜底重建浏览器
            try:
                await asyncio.wait_for(context.close(), timeout=5)
            except Exception:
                logger.warning("品牌 '%s' context 关闭超时，交由上层兜底重建浏览器", brand_name)

    async def fetch_brand_metrics(self, brand_name: str, page_size: int = 30) -> dict:
        """轻量采样品牌第 1 页商品，聚合分析指标（用于品牌推荐评分，避免全量抓取）"""
        if not self._has_login:
            self._login_required_streak += 1
            logger.warning("品牌指标采样需登录（跳过）: %s", brand_name)
            return {"sample_count": 0, "total_stock": 0, "max_stock": 0,
                    "recent_sales": 0, "type_count": 0, "datasheet_ratio": 0, "avg_price": 0}
        browser = await self._ensure_browser()
        if self._storage_state:
            context = await browser.new_context(storage_state=self._storage_state)
        else:
            context = await browser.new_context()
        context.set_default_timeout(15000)
        try:
            # 调整临时页大小（分页遍历按 countPage，采样只需第 1 页）
            try:
                products, _ = await self._fetch_products_api(context, brand_name, 1, page_size)
                self._login_required_streak = 0
            except LoginRequiredError:
                self._login_required_streak += 1
                logger.warning("品牌指标采样需登录（跳过）: %s", brand_name)
                products = []
            total_stock = 0
            recent_sales = 0
            types: set = set()
            datasheet_count = 0
            prices = []
            max_stock = 0
            for p in products:
                total_stock += p.get("stock") or 0
                max_stock = max(max_stock, p.get("stock") or 0)
                recent_sales += p.get("recent_sales") or 0
                if p.get("product_type"):
                    types.add(p["product_type"])
                if p.get("datasheet_url"):
                    datasheet_count += 1
                if p.get("price") and p["price"] > 0:
                    prices.append(p["price"])
            n = len(products)
            return {
                "sample_count": n,
                "total_stock": total_stock,
                "max_stock": max_stock,
                "recent_sales": recent_sales,
                "type_count": len(types),
                "datasheet_ratio": round(datasheet_count / n, 3) if n else 0,
                "avg_price": round(sum(prices) / len(prices), 4) if prices else 0,
            }
        finally:
            await context.close()

    async def fetch_brand_types(self, brand_name: str) -> list[dict]:
        """采样品牌第 1 页商品，统计商品类型分布（top5，用于左侧品牌栏类型标签）"""
        if not self._has_login:
            self._login_required_streak += 1
            logger.warning("品牌类型采样需登录（跳过）: %s", brand_name)
            return []
        browser = await self._ensure_browser()
        if self._storage_state:
            context = await browser.new_context(storage_state=self._storage_state)
        else:
            context = await browser.new_context()
        context.set_default_timeout(15000)
        try:
            # 请求频率控制：相邻两次搜索 API 请求的最小间隔
            await asyncio.sleep(REQUEST_DELAY_SECONDS)
            try:
                products, _ = await self._fetch_products_api(context, brand_name, 1, 30)
                self._login_required_streak = 0
            except LoginRequiredError:
                self._login_required_streak += 1
                logger.warning("品牌类型采样需登录（跳过）: %s", brand_name)
                products = []
            counts: dict[str, int] = {}
            for p in products:
                t = p.get("product_type")
                if t:
                    counts[t] = counts.get(t, 0) + 1
            return [
                {"type": t, "count": c}
                for t, c in sorted(counts.items(), key=lambda x: -x[1])[:5]
            ]
        finally:
            await context.close()

    async def _fetch_products_api(self, context: BrowserContext, brand_name: str, page_num: int, page_size: int = 30, page: Page | None = None, catalog_id: str = "") -> tuple[list[dict], int]:
        """获取第 page_num 页商品，返回 (商品列表, 总页数)

        站点搜索 JSON API（so.szlcsc.com/query/product）已变更：未登录返回 411
        "强制用户登录"，对非浏览器请求返回 203 JS 挑战页（Node 网络栈无法执行
        挑战脚本）。因此改为：第 1 页浏览器导航到搜索页 so.szlcsc.com/global.html?
        k={keyword}，其 SSR 将第 1 页结果内嵌于 __NEXT_DATA__（无需登录）；第 2 页
        起 SSR 不随 page 参数变化（实测始终返回第 1 页数据），故复用同一页面用
        fetch 调用搜索 API（携带浏览器指纹与登录态，能通过挑战并满足登录要求）。
        第 2 页起不重复导航——站点 WAF 会按导航次数限流，约第 4 次导航即被重定向
        到登录页，导致单品牌只能爬到第 3 页约 90 件。page_size 保留兼容，站点 SSR
        固定每页 30 条。
        """
        owns_page = page is None
        if owns_page:
            page = await context.new_page()
        try:
            if page_num == 1 and not catalog_id:
                # 仅第 1 页导航一次：解析 SSR 内嵌数据（无需登录）
                logger.info("请求搜索页: keyword='%s' page=1", brand_name)
                url = LCSC_SEARCH_URL.format(quote(brand_name, safe=""))
                await page.goto(url, wait_until="domcontentloaded", timeout=30000)
                # 轮询等待 SSR 数据就绪：首响应可能为 WAF 挑战页，其内联 JS 自动
                # 计算 Cookie 后重载，重载后 __NEXT_DATA__ 内嵌 searchResult 即就绪
                next_data_text = ""
                for _ in range(10):
                    try:
                        next_data_text = await page.evaluate(
                            "() => document.getElementById('__NEXT_DATA__')?.textContent || ''"
                        )
                    except Exception:
                        pass
                    if next_data_text and "productRecordList" in next_data_text:
                        break
                    await asyncio.sleep(1)
                if not next_data_text or "productRecordList" not in next_data_text:
                    final_url = page.url or ""
                    if _is_login_redirect(final_url):
                        # 搜索页被重定向到登录页：立创商品搜索现已要求登录
                        _maybe_open_login_page(final_url)
                        raise LoginRequiredError(
                            f"立创商品搜索要求登录（keyword='{brand_name}' 被重定向到登录页）。"
                            "请先在浏览器登录 www.szlcsc.com，再到「Cookie 面板」点击「获取 Cookie」后重试。"
                        )
                    logger.warning("搜索页未返回商品数据（可能被反爬挑战）: keyword='%s' url=%s",
                                   brand_name, final_url)
                    return [], 1
                data = json.loads(next_data_text)
                search_result = (
                    data.get("props", {}).get("pageProps", {}).get("soData", {}).get("searchResult") or {}
                )
                count_page = search_result.get("countPage") or 1
                total_count = search_result.get("totalCount")
                records = search_result.get("productRecordList") or []
                logger.debug("搜索页数据: 本页%d条 总页数%d 总商品数%s", len(records), count_page, total_count)
                # 搜索元信息（供 fetch_products_by_brand 判断站点 1500 封顶 + 按分类拆分抓全）
                self._last_search_meta = {
                    "count_page": count_page,
                    "total_count": total_count,
                    "page_size": search_result.get("pageSize") or 30,
                    "catalog_group": [
                        {"label": c.get("label"), "value": c.get("value"), "count": c.get("count")}
                        for c in (search_result.get("catalogGroup") or []) if isinstance(c, dict)
                    ],
                }
                return [self._product_from_record(rec, brand_name) for rec in records], count_page

            # 第 2 页起：复用已加载页面（不再导航，避免触发 WAF 限流），用 fetch 调搜索 API
            # （浏览器指纹 + 登录态；未登录返回 411 时返回空，调用方据此停止翻页）
            logger.info("请求搜索API(页面内fetch): keyword='%s' page=%d%s", brand_name, page_num,
                        (" catalog=%s" % catalog_id) if catalog_id else "")
            payload = {
                "currentPage": page_num,
                "pageSize": page_size,
                "catalogIdFilter": catalog_id or "",
                "brandIdFilter": "",
                "standardFilter": "",
                "arrangeFilter": "",
                "labelFilter": "",
                "authenticationFilter": "",
                "keyword": brand_name,
                "sortNumber": 0,
                "satisfyStockType": "",
                "startPrice": "",
                "endPrice": "",
                "demandNumber": "",
                "spotFilter": 1,
                "discountFilter": 1,
                "hasDataFile": False,
                "brandPlaceFilter": "",
                "secondKeyword": "",
                "queryParameterValue": "",
                "lastParamName": "",
            }
            res = await page.evaluate(
                """async ([url, payload]) => {
                    const r = await fetch(url, {method: 'POST',
                        headers: {'content-type': 'application/json'},
                        body: JSON.stringify(payload)});
                    return {status: r.status, text: await r.text()};
                }""",
                [LCSC_SEARCH_API_URL, payload],
            )
            if res.get("status") != 200:
                logger.warning("搜索API(页面内fetch)返回 %s: keyword='%s' page=%d",
                               res.get("status"), brand_name, page_num)
                return [], 1
            try:
                body = json.loads(res["text"])
            except ValueError:
                logger.warning("搜索API(页面内fetch)响应非JSON: keyword='%s' page=%d", brand_name, page_num)
                return [], 1
            if body.get("ok") is False:
                logger.warning("搜索API要求登录（未登录，仅返回第1页）: keyword='%s' page=%d", brand_name, page_num)
                return [], 1
            sr = (body.get("result") or {}).get("searchResult") or {}
            records = sr.get("productRecordList") or []
            count_page = sr.get("countPage") or 1
            logger.debug("搜索API数据: 本页%d条 总页数%d", len(records), count_page)
            return [self._product_from_record(rec, brand_name) for rec in records], count_page
        except LoginRequiredError:
            # 登录要求是明确的业务信号，必须向上传播，不能被下面的兜底 except 吞掉
            raise
        except Exception as e:
            logger.warning("搜索页请求/解析失败: %s (keyword='%s' page=%d)", e, brand_name, page_num)
            return [], 1
        finally:
            if owns_page:
                try:
                    await page.close()
                except Exception:
                    pass

    def _product_from_record(self, rec: dict, brand_name: str) -> dict:
        """将搜索结果中的单条商品记录转换为统一结构"""
        pv = rec.get("productVO", {}) or {}
        if not pv:
            logger.warning("商品记录缺少 productVO: %s", json.dumps(rec, ensure_ascii=False)[:200])

        price_list = pv.get("productPriceList", []) or []
        first_tier = price_list[0] if price_list else {}

        # product_id 保留 C 编号（前端展示习惯），product_url 用数字 productId
        # （item.szlcsc.com/{productId}.html），用 C 编号会被重定向到 www.szlcsc.com/404.html
        product_code = pv.get("productCode") or ""
        numeric_id = str(pv.get("productId") or "")
        if not product_code:
            logger.warning("商品记录缺少 productCode: %s", json.dumps(rec, ensure_ascii=False)[:200])
        if not numeric_id:
            logger.warning("商品记录缺少 productId: %s", json.dumps(rec, ensure_ascii=False)[:200])
        if not price_list:
            # 无价格商品较多，不再逐件打日志（性能：每件商品同步写盘会拖慢解析循环）
            pass

        price = float(first_tier.get("productPrice") or 0)
        # MOQ 起订量校验增强：
        # 立创现货商品通常 minBuyNumber=1、价格首档 startPurchasedNumber=1（支持散买），
        # 但部分商品确实要求更高起订量。取两者的最大值，并处理字段缺失/不一致的情况。
        min_buy_raw = pv.get("minBuyNumber")
        first_start_raw = first_tier.get("startPurchasedNumber")
        try:
            min_buy = int(min_buy_raw) if min_buy_raw not in (None, "") else 0
        except (ValueError, TypeError):
            min_buy = 0
        try:
            first_tier_start = int(first_start_raw) if first_start_raw not in (None, "") else 0
        except (ValueError, TypeError):
            first_tier_start = 0
        if min_buy <= 0 and first_tier_start <= 0:
            logger.warning("商品 %s 缺少起订量字段(minBuyNumber=%r 首档=%r)，默认 MOQ=1",
                           product_code or "未知", min_buy_raw, first_start_raw)
        elif min_buy > 0 and first_tier_start > 0 and min_buy != first_tier_start:
            logger.debug("商品 %s 起订量字段不一致: minBuyNumber=%d 价格首档=%d，取较大值",
                         product_code or "未知", min_buy, first_tier_start)
        moq = max(min_buy, first_tier_start, 1)

        # 阶梯价信息（供前端展示"X个起 更低价"辅助理解起订档位）
        price_tiers = [
            {"start": int(t.get("startPurchasedNumber") or 1),
             "price": float(t.get("productPrice") or 0)}
            for t in price_list[:5]
        ]

        stock = int(pv.get("validStockNumber") or pv.get("stockNumber") or 0)
        model = pv.get("productModel") or pv.get("productName") or product_code

        encap_num = pv.get("productMinEncapsulationNumber")
        encap_unit = pv.get("productMinEncapsulationUnit")

        # ---- 功能增强字段：图片 / 类型 / 简介 / 数据手册 ----
        # 商品图片（缩略图 + 多图）
        image_url = pv.get("breviaryImageUrl") or ""
        image_urls_raw = pv.get("luceneBreviaryImageUrls") or ""
        image_urls = [u for u in image_urls_raw.split(IMAGE_URL_SEPARATOR) if u] if image_urls_raw else []
        if image_url and image_url not in image_urls:
            image_urls.insert(0, image_url)
        # 商品类型（立创原生分类，如"可调电阻/电位器"）；缺失时基于型号/名称关键词推断
        product_type = pv.get("productType") or self._infer_product_type(model)
        product_type_code = pv.get("productTypeCode") or ""
        # 数据手册：优先从 fileTypeVOList 提取 PDF 直链（无需再请求详情页，合规且高效）
        datasheet_url = self._extract_datasheet_url(pv)
        # 商品简介：由合法爬取字段组合生成（名称/型号/类型/品牌/封装/官方备注）
        description = self._build_description(model, product_type, brand_name,
                                             pv.get("encapsulationModel") or "", pv.get("remark") or "")

        # 关键参数文本：立创搜索接口已返回商品参数摘要（如 "10uF ±10% 50V"），
        # 与详情页顶部展示的参数文本一致，无需额外请求详情页即可真实获取。
        # 若与型号相同则视为无独立参数摘要，置空避免冗余展示。
        param_text = (pv.get("productName") or "").strip()
        if not param_text or param_text == model or param_text == product_code:
            param_text = ""
        else:
            param_text = param_text[:120]
        # 结构化参数键值对（paramLinkedMap，如 {容值:"10uF", 精度:"±10%", 额定电压:"50V"}）
        param_map = rec.get("paramLinkedMap") if isinstance(rec.get("paramLinkedMap"), dict) else {}

        return {
            "product_id": product_code,
            "product_code": product_code,
            "numeric_id": numeric_id,
            "product_name": model[:100],
            "brand_name": self._clean_light_brand(rec.get("lightBrandName")) or brand_name,
            "price": price,
            "stock": stock,
            "stock_status": "in_stock" if stock > 10 else ("low_stock" if stock > 0 else "out_of_stock"),
            "moq": moq,
            # 购买步长：搜索接口未提供独立的步长字段，按 1 处理（可买数量 = moq + k*1）
            "step": 1,
            "min_buy_number": min_buy,
            "encapsulation_number": encap_num,
            "encapsulation_unit": encap_unit or "",
            "price_tiers": price_tiers,
            "image_url": image_url,
            "image_urls": image_urls,
            "product_type": product_type,
            "product_type_code": product_type_code,
            "description": description,
            "datasheet_url": datasheet_url,
            "recent_sales": int(pv.get("recentlySalesCount") or 0),
            "product_url": LCSC_PRODUCT_URL.format(numeric_id),
            "specs": pv.get("encapsulationModel") or "",
            "param_text": param_text,
            "param_map": param_map,
        }

    async def fetch_detail_moqs(
        self, numeric_ids: list[str], concurrency: int = 4
    ) -> tuple[dict[str, int], int]:
        """批量访问商品详情页提取真实最小起订量（MOQ）

        搜索接口的 minBuyNumber/价格首档多数为 1（支持散买），但部分商品在详情页
        标注更高起订量（如 "(2000个/圆盘，最小起订量 5 个)" / "起订量：5 个"）。
        在同一 context 内并发抓取，登录态自动注入；失败商品静默跳过（缺失项由调用
        方保留搜索值）。

        返回 (moq_map, blocked)：moq_map 为 numeric_id -> 真实 MOQ（>1）；blocked
        为被反爬拦截（checkbot/登录页）的商品数，供调用方评估站点反爬热度并决定
        是否冷却。

        性能关键：详情页提取必须走浏览器导航（page.goto + commit 直取响应体），
        不能走 context.request——后者是 Playwright 的 Node 网络栈（非浏览器内核），
        TLS 指纹被 WAF 识别，同一 context 内约十几次请求后即全部被重定向到
        checkbot 登录拦截页（实测单品牌 500+ 商品 98% 被拦截）；浏览器导航具备
        完整指纹，千级商品量也不触发。站点 WAF 按请求量动态挑战（挑战页 + JS
        自动 ?alichlgref=... 重载），本函数内置全局限速、提前止损与挑战重载等待，
        将瞬时速率压到 WAF 容忍范围内并完整处理挑战。
        """
        ids = [str(i) for i in numeric_ids if i]
        if not ids:
            return {}, 0
        browser = await self._ensure_browser()
        if self._storage_state:
            context = await browser.new_context(storage_state=self._storage_state)
        else:
            context = await browser.new_context()
        # 详情页仅需 SSR HTML 中的 convesionRatio / 购买区文本，拦截图片/字体/媒体等
        # 非必要资源：大幅降低每件加载耗时与站点流量压力（方式二依赖 JS 渲染，保留 script）
        async def _block_heavy(route):
            if route.request.resource_type in ("image", "font", "media"):
                await route.abort()
            else:
                await route.continue_()
        await context.route("**/*", _block_heavy)
        result: dict[str, int] = {}
        # 被反爬拦截（跳转 checkbot/登录页）的商品数，用于汇总提示与止损判断
        stats = {"blocked": 0, "done": 0}
        # 批量提前止损标志：WAF 收紧（大量拦截）时终止剩余请求，避免继续加压
        abort = False

        # 超时护栏（驱动连接假死时避免无限挂起）：
        # - 新页面创建/页面关闭/上下文关闭均加独立超时
        # - 整体 gather 加硬超时（随请求量缩放，限速后大品牌耗时更长），
        #   超时放弃剩余任务返回已收集结果
        page_timeout = 10
        close_timeout = 5
        batch_timeout = max(120, int(len(ids) * DETAIL_PAGE_RATE_INTERVAL * 1.5) + 60)

        # 全局请求限速：所有并发 worker 共享同一节奏（每请求间隔
        # DETAIL_PAGE_RATE_INTERVAL），把瞬时请求速率压到站点 WAF 容忍范围内
        _rate_lock = asyncio.Lock()
        _last_req = 0.0

        async def _rate_limit() -> None:
            nonlocal _last_req
            async with _rate_lock:
                now = time.monotonic()
                wait = DETAIL_PAGE_RATE_INTERVAL - (now - _last_req)
                if wait > 0:
                    await asyncio.sleep(wait)
                _last_req = time.monotonic()

        def _maybe_abort() -> None:
            nonlocal abort
            if abort:
                return
            if (stats["blocked"] >= DETAIL_ABORT_MIN_BLOCKED
                    and stats["blocked"] >= stats["done"] * DETAIL_ABORT_BLOCKED_RATIO):
                abort = True
                logger.warning(
                    "详情页MOQ被反爬大量拦截（%d/%d 已完成），提前止损终止本批，"
                    "剩余 %d 件留待下轮重试",
                    stats["blocked"], stats["done"], len(ids) - stats["done"],
                )

        # 固定 worker 页面池：每个 worker 持有一个页面串行导航（页面复用，省去
        # 逐件 new_page/close 开销；并发数 = 池大小）。必须用浏览器导航而非
        # context.request 直取——后者走 Node 网络栈（非浏览器内核），TLS 指纹被
        # WAF 识别，同一 context 内约十几次请求后全部被重定向到 checkbot 登录
        # 拦截页（实测 500+ 商品品牌 98% 被拦截，MOQ 增强完全失效）；浏览器导航
        # 具备完整指纹（诊断实测 250 件独立运行 97% 通过）。
        n_pages = max(1, min(concurrency, len(ids)))
        pages = []
        for _ in range(n_pages):
            try:
                pages.append(await asyncio.wait_for(context.new_page(), timeout=page_timeout))
            except Exception as e:
                logger.debug("详情页MOQ新建页面失败: %s", str(e)[:100])
        if not pages:
            logger.warning("详情页MOQ页面池创建失败，跳过 MOQ 增强")
            return result, 0

        async def _wait_product_html(page: Page, url: str) -> tuple[str, str]:
            """等待真实商品页就绪，返回 (完整 DOM, 可见正文)

            WAF 挑战时首响应为挑战页（renderData 文本域，JS 计算 Cookie 后自动重载，
            重载后 URL 不变或带 ?alichlgref=...）。真实商品页的 convesionRatio 位于
            隐藏 JSON 节点，document.body.innerText 取不到，必须轮询 page.content()
            完整 DOM；DOM 足够大（真实 SSR）或正文含购买区关键词即视为就绪。
            404 下架商品（"您要访问的页面没有找到"）快速返回避免空等。
            """
            for _ in range(10):
                try:
                    await asyncio.wait_for(
                        page.wait_for_load_state("domcontentloaded"), timeout=8
                    )
                except Exception:
                    pass
                content = ""
                text = ""
                try:
                    content = await asyncio.wait_for(page.content(), timeout=8)
                    text = await asyncio.wait_for(
                        page.evaluate("document.body ? document.body.innerText : ''"),
                        timeout=5,
                    )
                except Exception:
                    pass
                # 反爬判定只看 URL 是否真正跳转到挑战/登录页——不能看正文内容：
                # 正常商品页页头含登录链接（passport.jlc.com），DOM 也可能引用
                # 名为 checkbot 的脚本，正文子串会误判所有正常页面
                if "passport" in page.url or "checkbot" in page.url:
                    return content, text
                # 404 下架商品页：稳定小 DOM，无 MOQ 信息，直接放弃
                if "您要访问的页面没有找到" in content:
                    return "", ""
                if "convesionRatio" in content or len(content) > 30000 or "起订量" in text:
                    return content, text
                await asyncio.sleep(1)
            return "", ""

        async def _fetch_one(page: Page, nid: str) -> None:
            if abort:
                return
            await _rate_limit()
            url = LCSC_PRODUCT_URL.format(nid)
            try:
                # 方式一（首选）：浏览器导航只等响应头（commit）即读原始响应体，
                # 正则提取 SSR 内嵌 convesionRatio（= 真实最小起订量）。无需等待
                # DOM 渲染/执行 JS；原始响应 UTF-8 正常解码，不受浏览器 DOM
                # 中文乱码影响（锦凌 321010SG0ABK00A01=10、华瓷=5 已验证）。
                resp = await asyncio.wait_for(
                    page.goto(url, wait_until="commit", timeout=15000), timeout=20
                )
                html = ""
                if resp is not None and resp.status == 200:
                    try:
                        html = await asyncio.wait_for(resp.text(), timeout=10)
                    except Exception:
                        html = ""
                # 反爬判定（修正）：真实商品页 SSR 必含 convesionRatio，先据此
                # 判定——不能再用正文子串 "passport.jlc.com"：每个正常商品页页头
                # 都有登录链接指向该域名，会把所有请求误判为被拦截（历史根因：
                # 全部批次"0 成功/提前止损"实际是判定误报，页面本身正常）。
                # 仅当响应不含商品数据时才按挑战页特征（checkbot 脚本 + 无数据）
                # 或最终 URL 跳转到挑战/登录页判定为拦截。
                m = re.search(r'"convesionRatio"\s*:\s*(\d{1,6})', html)
                if m:
                    # 首响应已含 ratio 字段即为最终答案：>1 修正，<=1 为真实值无需兜底
                    ratio = int(m.group(1))
                    if ratio > 1:
                        result[nid] = ratio
                    stats["done"] += 1
                    return
                if ("checkbot" in html and "convesionRatio" not in html) \
                        or "passport" in page.url or "checkbot" in page.url:
                    stats["blocked"] += 1
                    stats["done"] += 1
                    _maybe_abort()
                    return
                # 方式二（兜底）：首响应是 WAF 挑战页/404 时，等待挑战 JS 自动重载
                # 到真实商品页，再轮询完整 DOM 提取 convesionRatio 或购买区文本
                content, text = await _wait_product_html(page, url)
                if "passport" in page.url or "checkbot" in page.url:
                    stats["blocked"] += 1
                else:
                    m = re.search(r'"convesionRatio"\s*:\s*(\d{1,6})', content)
                    if m and int(m.group(1)) > 1:
                        result[nid] = int(m.group(1))
                    else:
                        moq = self._extract_moq_from_text(text)
                        if moq and moq > 1:
                            result[nid] = moq
                stats["done"] += 1
                _maybe_abort()
            except asyncio.TimeoutError:
                logger.debug("详情页MOQ提取超时 %s", nid)
                stats["done"] += 1
            except Exception as e:
                logger.warning("详情页MOQ提取失败 %s: %s", nid, str(e)[:150])
                stats["done"] += 1

        # 进度日志防重复：并发 worker 可能同一进度值同时触发，只打印进度档位变化
        _progress_logged = {"tick": 0}

        async def _worker(page: Page, chunk: list[str]) -> None:
            for nid in chunk:
                if abort:
                    return
                await _fetch_one(page, nid)
                # 每处理 50 件输出一次进度，避免大品牌（数百件）期间 CMD 长时间
                # 无输出看起来像卡死（挑货/实时爬取均会经过此处）
                tick = stats["done"] // 50
                if tick > _progress_logged["tick"]:
                    _progress_logged["tick"] = tick
                    logger.info("详情页MOQ增强进行中: 已处理 %d/%d 件",
                                stats["done"], len(ids))

        chunks = [ids[i::n_pages] for i in range(n_pages)]
        try:
            await asyncio.wait_for(
                asyncio.gather(*(_worker(p, c) for p, c in zip(pages, chunks))),
                timeout=batch_timeout,
            )
        except asyncio.TimeoutError:
            logger.warning("详情页MOQ批处理超时（已收集 %d 个，剩余未完成）", len(result))
        for p in pages:
            try:
                await asyncio.wait_for(p.close(), timeout=close_timeout)
            except Exception:
                pass
        try:
            await asyncio.wait_for(context.close(), timeout=close_timeout)
        except Exception:
            logger.warning("详情页MOQ context 关闭超时，交由上层兜底重建浏览器")
        logger.info("详情页MOQ批量提取: 请求 %d 个, 成功 %d 个, 被反爬拦截 %d 个, 提前止损 %s",
                    len(ids), len(result), stats["blocked"], "是" if abort else "否")
        if len(result) == 0 and stats["blocked"] >= 10 and ids:
            logger.warning(
                "详情页 MOQ 提取大量被反爬拦截（%d 个）：站点按请求量触发动态挑战。"
                "已降低速率并提前止损，请稍后重跑挑货（force）补齐缺失起订量，"
                "或重新获取有效 Cookie 后重试",
                stats["blocked"],
            )
        return result, stats["blocked"]

    async def enhance_products_moq(
        self,
        products: list[dict],
        concurrency: int = 6,
        cooldown: float = 3.0,
    ) -> tuple[int, int]:
        """对"存疑商品"访问详情页提取真实 MOQ 并就地写回（挑货与实时品牌爬取共用）

        存疑判定见 is_moq_suspect；本函数处理该品牌**全部**存疑商品（不再设单品牌
        件数上限，避免大品牌只取前 300 件导致其余商品起订量缺失）。站点 WAF 按累计
        请求量收紧，由 fetch_detail_moqs 内置的全局限速 + 提前止损兜底。cooldown 为
        搜索爬取结束后、发起详情页请求前的冷却秒数（与挑货流程一致：刚打完搜索接口
        立即连打详情页易触发 WAF 挑战；修复拦截误判后实测无需长冷却，默认 3s 足够）。
        详情页提取失败的商品静默保留搜索值（MOQ 不劣化，仅少修正）。

        返回 (enhanced, blocked)：enhanced 为成功修正件数；blocked 为被反爬拦截件数。
        """
        ids: list[str] = []
        for p in products:
            if is_moq_suspect(p):
                nid = str(p.get("numeric_id") or "")
                if nid and nid not in ids:
                    ids.append(nid)
        if not ids:
            return 0, 0
        if cooldown > 0:
            await asyncio.sleep(cooldown)
        moq_map, blocked = await self.fetch_detail_moqs(ids, concurrency=concurrency)
        if not moq_map:
            return 0, blocked
        enhanced = 0
        for p in products:
            if not is_moq_suspect(p):
                continue
            moq = moq_map.get(str(p.get("numeric_id") or ""))
            if not moq or moq <= 1:
                continue
            p["moq"] = moq
            p["min_buy_number"] = max(int(p.get("min_buy_number") or 1), moq)
            enhanced += 1
        if enhanced:
            logger.info("MOQ 增强完成: %d 件商品起订量由详情页修正", enhanced)
        return enhanced, blocked

    @staticmethod
    def _extract_moq_from_text(text: str) -> int | None:
        """从商品详情页文本提取真实最小起订量（MOQ）

        详情页购买数量区域常见两种表述，值一致（如 "(2000个/圆盘，最小起订量 5 个)"
        与 "起订量：5 个"）：正则同时匹配两种形式（"个"单位可选），取全部匹配的最大值。
        无匹配返回 None（调用方保留搜索数据）。
        """
        if not text:
            return None
        pattern = re.compile(r"(?:最小起订量|起订量)\s*[:：]?\s*(\d{1,6})\s*(?:个)?")
        nums = [int(m) for m in pattern.findall(text)]
        if not nums:
            return None
        return max(nums)

    @staticmethod
    def _infer_product_type(model: str) -> str:
        """基于型号/名称关键词推断商品类型（立创未返回 productType 时的兜底）"""
        text = (model or "").lower()
        rules = [
            ("DCDC", ["dcdc", "dc-dc", "dc/dc", "buck", "boost", "升压", "降压"]),
            ("LDO", ["ldo", "线性稳压", "低压差"]),
            ("MOSFET", ["mosfet", "场效应管", "n-mos", "p-mos", "nmos", "pmos"]),
            ("三极管", ["三极管", "晶体管", "transistor", "bjt"]),
            ("二极管", ["二极管", "diode", "肖特基", "整流"]),
            ("运放", ["运放", "op-amp", "op amp", "amplifier", "比较器"]),
            ("光耦", ["光耦", "optocoupler", "光隔离"]),
            ("晶振", ["晶振", "crystal", "oscillator", "振荡器"]),
            ("继电器", ["继电器", "relay"]),
            ("保险丝", ["保险丝", "fuse"]),
            ("连接器", ["连接器", "connector", "排针", "端子", "接插件"]),
            ("电阻", ["电阻", "resistor"]),
            ("电容", ["电容", "capacitor", "capacitance"]),
            ("电感", ["电感", "inductor"]),
            ("MCU", ["mcu", "单片机", "微控制器", "microcontroller"]),
            ("存储", ["flash", "sram", "dram", "eeprom", "存储", "memory"]),
        ]
        for name, keys in rules:
            if any(k in text for k in keys):
                return name
        return ""

    @staticmethod
    def _extract_datasheet_url(pv: dict) -> str:
        """从 fileTypeVOList 提取数据手册 PDF 直链（pdf_property 首份文档）"""
        try:
            for ft in pv.get("fileTypeVOList") or []:
                if ft.get("fileType") != "pdf_property":
                    continue
                for d in ft.get("detailVOList") or []:
                    url = d.get("fileUrl") or ""
                    if not url:
                        continue
                    if url.startswith("http"):
                        return url
                    return DATASHEET_BASE_URL + url
        except (TypeError, AttributeError) as e:
            logger.debug("数据手册提取异常: %s", e)
        return ""

    @staticmethod
    def _build_description(model: str, product_type: str, brand_name: str,
                           encapsulation: str, remark: str) -> str:
        """组合生成商品简介（来源均为合法爬取字段，无需额外请求）"""
        parts = []
        if product_type:
            parts.append(f"类型：{product_type}")
        if brand_name:
            parts.append(f"品牌：{brand_name}")
        if encapsulation:
            parts.append(f"封装：{encapsulation}")
        if remark:
            parts.append(f"特点：{remark}")
        if not parts:
            parts.append("暂无详细介绍")
        return "；".join(parts)

    @staticmethod
    def _clean_light_brand(raw: str | None) -> str:
        """清洗搜索 API 的 lightBrandName（如 '<SPAN>宝</SPAN>特(BAOTER)'）：
        去掉 HTML 高亮标签并提取中文品牌名；纯英文品牌保留原文。"""
        if not raw:
            return ""
        text = re.sub(r"<[^>]+>", "", str(raw)).strip()
        m = re.search(r"[\u4e00-\u9fa5]+", text)
        if m:
            return m.group(0)
        # 无中文的品牌（如 '3M'、'XILINX'），去掉括号后缀后保留
        return text.split("(")[0].strip()


# 全局爬虫实例
scraper = LCSCScraper()
