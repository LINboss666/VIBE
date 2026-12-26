"""Chrome Cookie 导出与加载工具

提供两种方式从本机已登录的 Chrome 导出登录态（Cookie + LocalStorage），
并保存为 Playwright storage_state 格式的 JSON，供爬虫复用。

方式一（CDP）：连接已开启远程调试端口的 Chrome（浏览器可保持运行）。
方式二（Profile）：关闭 Chrome 后，直接用 Playwright 以真实用户配置目录
                 启动 Chrome，读取登录态（自动处理加密）。
"""
import asyncio
import json
import logging
import os
import sys
import time
from pathlib import Path
from typing import Callable

from backend.paths import COOKIES_FILE as DEFAULT_COOKIE_FILE

logger = logging.getLogger(__name__)

CDP_PORT = 9222


def redact_url(url: str) -> str:
    """去掉 URL 的 query / fragment（可能含 ticket 等凭据），只保留 协议+主机+路径。"""
    try:
        from urllib.parse import urlsplit, urlunsplit

        parts = urlsplit(str(url or ""))
        if not parts.scheme or not parts.netloc:
            return ""
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except ValueError:
        return ""


def _short_error(e: Exception) -> str:
    """将浏览器导出的技术性错误压缩为可读单行（用户界面展示用）

    识别常见失败场景并转成中文提示，避免把 Playwright 内部日志转储
    直接抛给用户。
    """
    msg = str(e)
    if isinstance(e, TimeoutError) or "Timeout" in msg:
        return "浏览器启动超时（配置目录残留文件过多或杀毒软件扫描缓慢），请稍后重试"
    if "connect_over_cdp" in msg and "ECONNREFUSED" in msg:
        return "未检测到浏览器调试端口（9222），已尝试其他方式"
    if ("Lock file can not be created" in msg or "ProcessSingleton" in msg) and "Error code: 5" in msg:
        return "浏览器配置目录写入被拒绝（可能被安全沙箱/权限限制，或浏览器仍在运行），请关闭浏览器后重试，或以非沙箱方式启动后端"
    if "ProcessSingleton" in msg or "Lock file can not be created" in msg:
        return "浏览器正在运行，配置目录被占用（请先关闭 Chrome/Edge）"
    if "Target page, context or browser has been closed" in msg:
        return "浏览器启动失败（配置目录被占用或启动超时，请先关闭浏览器后重试）"
    lines = [ln for ln in msg.splitlines() if ln.strip()]
    return (lines[0] if lines else "未知错误")[:120]


def get_chrome_user_data_dir() -> str:
    """定位本机 Chrome 用户数据目录"""
    candidates = [
        os.environ.get("LOCALAPPDATA", "") + r"\Google\Chrome\User Data",
        str(Path.home() / "AppData" / "Local" / "Google" / "Chrome" / "User Data"),
    ]
    for path in candidates:
        if path and os.path.isdir(path):
            return path
    raise FileNotFoundError(
        "未找到 Chrome 用户数据目录，请确认已安装 Chrome 并登录立创商城。"
    )


def get_edge_user_data_dir() -> str:
    """定位本机 Edge 用户数据目录"""
    candidates = [
        os.environ.get("LOCALAPPDATA", "") + r"\Microsoft\Edge\User Data",
        str(Path.home() / "AppData" / "Local" / "Microsoft" / "Edge" / "User Data"),
    ]
    for path in candidates:
        if path and os.path.isdir(path):
            return path
    raise FileNotFoundError(
        "未找到 Edge 用户数据目录，请确认已安装 Edge 并登录立创商城。"
    )


def load_cookies(cookie_file: str | Path | None = None) -> dict | None:
    """读取已导出的 cookies.json（storage_state 格式），不存在则返回 None"""
    path = Path(cookie_file) if cookie_file else DEFAULT_COOKIE_FILE
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def save_storage_state(storage_state: dict, cookie_file: str | Path | None = None) -> Path:
    """保存 storage_state 到文件（原子写：临时文件 + os.replace，避免中间状态）"""
    path = Path(cookie_file) if cookie_file else DEFAULT_COOKIE_FILE
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(storage_state, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)  # 原子替换：要么是旧文件，要么是新文件
    return path


async def _export_via_cdp(port: int = CDP_PORT):
    """方式一：通过 CDP 连接正在运行的 Chrome（需以调试端口启动）"""
    from playwright.async_api import async_playwright

    pw = await async_playwright().start()
    try:
        # 限制总超时，避免无 Chrome 监听时无限挂起
        browser = await asyncio.wait_for(
            pw.chromium.connect_over_cdp(f"http://127.0.0.1:{port}"),
            timeout=8,
        )
        if not browser.contexts:
            raise RuntimeError("未找到 Chrome 的浏览器上下文，请确认已打开立创商城页面")
        context = browser.contexts[0]
        state = await context.storage_state()
        # 注意：connect_over_cdp 连的是用户自己的 Chrome，调用 browser.close() 会把它整个关掉。
        # 这里只断开 Playwright（finally 中的 pw.stop()），不关闭用户浏览器。
        return state
    finally:
        await pw.stop()


async def _export_via_profile(user_data_dir: str | None, channel: str = "chrome"):
    """方式二：用真实浏览器配置目录启动浏览器导出登录态（需先关闭该浏览器）

    channel 支持 "chrome" / "msedge"；带配置目录启动可自动解密本地加密 Cookie。
    """
    from playwright.async_api import async_playwright

    data_dir = user_data_dir or get_chrome_user_data_dir()
    pw = await async_playwright().start()
    try:
        context = await pw.chromium.launch_persistent_context(
            user_data_dir=data_dir,
            channel=channel,
            headless=False,
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled"],
        )
        await asyncio.sleep(1.5)  # 等待会话数据就绪
        # 访问立创页面以加载 localStorage（风控 SDK 生成的密钥对 publicKey/privateKey/
        # rsLog）：商品搜索依赖它，仅导出 Cookie 会被重定向到登录页。
        # 注意：必须用有头（headless=False）真实 Chrome——headless 模式下风控 SDK
        # 偶发不真正通过，会导出"失败态" localStorage 导致爬虫仍被重定向。
        page = context.pages[0] if context.pages else await context.new_page()
        try:
            # 先访问主站建立风控状态，再访问带关键词搜索页触发 so.szlcsc.com 风控 SDK
            await page.goto("https://www.szlcsc.com/", wait_until="domcontentloaded", timeout=20000)
            await asyncio.sleep(2.0)
            await page.goto("https://so.szlcsc.com/global.html?k=%E7%94%B5%E9%98%9B", wait_until="domcontentloaded", timeout=20000)
            # domcontentloaded 早于风控 SDK 写入 localStorage，轮询等搜索结果真正渲染
            # （SDK 生成密钥对后会带 ft_rid 重载），确保捕获的是"通过态"
            for _ in range(12):
                await asyncio.sleep(1)
                try:
                    nd = await page.evaluate(
                        "() => document.getElementById('__NEXT_DATA__')?.textContent || ''"
                    )
                except Exception:  # noqa: BLE001
                    nd = ""
                if "productRecordList" in nd:
                    break
                if "passport" in page.url:
                    break
        except Exception as e:  # noqa: BLE001  网络受限也继续，Cookie 仍可导出
            logger.debug("导出时访问立创页面受限（忽略，继续捕获 Cookie）: %s", e)
        state = await context.storage_state()
        await context.close()
        return state
    finally:
        await pw.stop()


def export_cookies(
    cookie_file: str | Path | None = None,
    method: str = "auto",
    port: int = CDP_PORT,
    user_data_dir: str | None = None,
    verbose: bool = True,
    progress: Callable[[str], None] | None = None,
) -> tuple[Path, int]:
    """导出浏览器登录态到 cookies.json

    Args:
        cookie_file: 输出文件路径，默认项目根目录 cookies.json
        method: 'auto' 依次尝试 CDP → Chrome Profile → Edge Profile；
                'cdp' 仅 CDP；'profile' 仅 Profile（自动在 Chrome/Edge 间切换）
        port: CDP 调试端口
        user_data_dir: 浏览器用户数据目录（method='profile' 时使用，缺省自动探测 Chrome/Edge）
        verbose: 是否打印提示信息
        progress: 进度回调，实时返回日志文本（用于界面展示）

    Returns:
        (输出文件路径, Cookie 数量)
    """
    def log(msg: str):
        if verbose:
            print(msg)
        if progress:
            progress(msg)

    # 组装尝试序列：auto = [cdp, profile(chrome), profile(edge)]，各方式独立失败互不影响
    # 每项为 (方式, channel, user_data_dir)：Profile 方式必须携带对应浏览器的用户目录，
    # 否则会用 Chrome 目录加载 Edge，导致读取不到登录态且启动异常
    attempts: list[tuple[str, str | None, str | None]] = []
    if method in ("auto", "cdp"):
        attempts.append(("cdp", None, None))
    if method in ("auto", "profile"):
        # 探测本机已安装浏览器：Chrome 优先，Edge 兜底
        chrome_dir = None
        edge_dir = None
        try:
            chrome_dir = user_data_dir or get_chrome_user_data_dir()
        except FileNotFoundError:
            pass
        try:
            edge_dir = user_data_dir or get_edge_user_data_dir()
        except FileNotFoundError:
            pass
        if chrome_dir:
            attempts.append(("profile", "chrome", chrome_dir))
        if edge_dir and edge_dir != chrome_dir:
            attempts.append(("profile", "msedge", edge_dir))

    if not attempts:
        raise FileNotFoundError(
            "未找到 Chrome / Edge 用户数据目录。请先安装浏览器并登录立创商城（www.szlcsc.com），"
            "或改用 CDP 方式（以 --remote-debugging-port=9222 启动浏览器）。"
        )

    last_error: Exception | None = None
    for m, channel, data_dir in attempts:
        try:
            if m == "cdp":
                log(f"[方式一] 尝试连接浏览器 CDP (端口 {port})...")
                state = asyncio.run(
                    asyncio.wait_for(_export_via_cdp(port), timeout=12)
                )
                source = "CDP"
            else:
                log(f"[方式二] 使用 {channel} 用户配置目录导出登录态...")
                # Profile 启动可能因杀毒扫描/残留文件较慢，超时放宽到 150s
                state = asyncio.run(
                    asyncio.wait_for(
                        _export_via_profile(data_dir, channel=channel), timeout=150
                    )
                )
                source = f"Profile({channel})"

            cookies = state.get("cookies", [])
            path = save_storage_state(state, cookie_file)
            log(f"[成功] 从 {source} 导出 {len(cookies)} 个 Cookie → {path}")
            if not cookies:
                log("[警告] 未导出任何 Cookie，请确认浏览器已登录立创商城 (www.szlcsc.com)")
            return path, len(cookies)
        except Exception as e:  # noqa: BLE001
            last_error = e
            way = "CDP" if m == "cdp" else f"Profile({channel})"
            log(f"[失败] {way} 方式出错: {_short_error(e)}")
            logger.debug("导出 Cookie [%s] 完整异常", way, exc_info=e)

    log("\n[提示] 已尝试全部方式均失败。可尝试：")
    log("  1. 关闭 Chrome / Edge 后重试（配置文件被占用会导致 Profile 方式失败）")
    log("  2. 以调试端口启动浏览器后重试：")
    log('     目标后追加: --remote-debugging-port=9222，并保持浏览器运行')
    # 只取首行（浏览器日志转储过长，会撑爆界面显示）
    raise RuntimeError(f"导出 Cookie 失败: {_short_error(last_error)}")


# ===== 登录态验证与"弹出登录窗口→自动回写"流程 =====
# 立创商城官方登录入口（passport.szlcsc.com 为登录界面）
LCSC_PASSPORT_URL = "https://passport.szlcsc.com/"


def open_login_page(url: str | None = None) -> dict:
    """用 Chrome（其次 Edge）显式打开立创登录页 —— 不改系统默认浏览器。

    登录态从 Chrome 配置目录导出（见 export_cookies），所以登录页必须开在 Chrome 里：
    若走 window.open() → 系统默认浏览器（例如 QQ 浏览器），在那里登录不会更新 Chrome 的 Cookie，
    随后导出的仍是旧登录态。返回 {"opened", "browser", "browser_label", "exe", "fallback"}。
    """
    from backend.browser_open import open_url

    info = open_url(url or LCSC_PASSPORT_URL)
    logger.info("登录页已打开: browser=%s fallback=%s exe=%s", info.get("browser"), info.get("fallback"), info.get("exe"))
    return info


# 立创登录票据 Cookie 名：JLC CAS 单点登录的 TGC（Ticket Granting Cookie）。
# 任意登录方式（微信/手机/账号）成功都会下发 tgc，是判定"已登录立创"的权威依据。
LOGIN_TICKET_NAME = "tgc"

# 次要登录 Cookie 名称特征（用于统计展示，不作为登录判定的权威依据）
# 注意：不含 deviceid——DEVICEID 是设备指纹 Cookie，未登录也会存在，不能作为登录依据
_LOGIN_HINTS = ("tgc", "cas", "login", "lsid", "sso", "customer_info")


def is_lcsc_cookie(c: dict) -> bool:
    """是否为立创系（szlcsc / jlc）域名的 Cookie"""
    d = (c.get("domain") or "").lower()
    return "szlcsc" in d or "jlc" in d


def find_login_ticket(cookies: list[dict]) -> dict | None:
    """查找立创登录票据 tgc Cookie（不过滤过期）；不存在返回 None"""
    for c in cookies:
        if (c.get("name") or "").lower() == LOGIN_TICKET_NAME and is_lcsc_cookie(c):
            return c
    return None


def ticket_expired(ticket: dict) -> bool:
    """判断 tgc 票据是否已过期（expires 为 -1/0/None 视为会话 Cookie，不过期）"""
    e = ticket.get("expires")
    return isinstance(e, (int, float)) and e > 0 and e < time.time()


def login_cookie_stats(cookies: list[dict]) -> tuple[int, float | None]:
    """统计登录 Cookie：返回 (数量, 最早过期时间)；短寿命反爬 Cookie 不计入"""
    login = [
        c
        for c in cookies
        if is_lcsc_cookie(c)
        and any(h in (c.get("name") or "").lower() for h in _LOGIN_HINTS)
    ]
    earliest = None
    for c in login:
        e = c.get("expires")
        if isinstance(e, (int, float)) and e > 0:
            earliest = e if earliest is None else min(earliest, e)
    return len(login), earliest


def has_login_cookies(cookies: list[dict]) -> bool:
    """判断是否已登录立创：拿到且未过期的 tgc 登录票据为准（登录窗口自动完成检测）"""
    t = find_login_ticket(cookies)
    return t is not None and not ticket_expired(t)


def _static_validate(storage: dict | None) -> dict:
    """静态验证：仅基于 cookies.json 内容判定登录态（不做网络探测，快速返回）

    判定依据：是否存在有效的立创登录票据 tgc（拿到 tgc 即视为已登录）。
    Returns: {valid, reason, detail, lcsc_count, login_count, earliest_expiry}
    """
    if not storage:
        return {
            "valid": False,
            "reason": "no_cookie_file",
            "detail": "未找到 cookies.json，请先完成一次登录",
            "lcsc_count": 0,
            "login_count": 0,
            "earliest_expiry": None,
        }
    cookies = storage.get("cookies", [])
    lcsc = [c for c in cookies if is_lcsc_cookie(c)]
    login_count, earliest = login_cookie_stats(cookies)
    ticket = find_login_ticket(cookies)
    if ticket is None:
        return {
            "valid": False,
            "reason": "no_login_ticket",
            "detail": "未检测到立创登录票据 tgc，登录态无效（可能登录的是其他网站，或登录未生效）",
            "lcsc_count": len(lcsc),
            "login_count": login_count,
            "earliest_expiry": earliest,
        }
    # tgc 存在，检查其是否已过期
    if ticket_expired(ticket):
        return {
            "valid": False,
            "reason": "session_expired",
            "detail": "登录票据 tgc 已过期，需重新登录",
            "lcsc_count": len(lcsc),
            "login_count": login_count,
            "earliest_expiry": ticket.get("expires"),
        }
    return {
        "valid": True,
        "reason": "ok",
        "detail": "已检测到立创登录票据 tgc，登录态有效",
        "lcsc_count": len(lcsc),
        "login_count": login_count,
        "earliest_expiry": earliest,
    }


async def _judge_login_page(page) -> tuple[str, str]:
    """依据已打开的登录页判定会话状态。返回 (state, detail)，state ∈ valid|invalid|unknown。

    判定规则（不再只看"密码""登录"两个词）：
    - URL 带 ticket= → SSO 已自动跳转 → valid
    - 被重定向回登录页地址（passport + login）→ invalid
    - 页面存在可见的密码输入框 / 登录表单容器，或同时出现 ≥2 个登录方式文案 → invalid
    - 页面正文为空（多见于反爬挑战页/空白页）→ unknown
    - 其余（无登录表单）→ valid
    """
    url = (page.url or "").lower()
    if "ticket=" in url:
        return "valid", "SSO 会话有效，已自动跳转"
    if "passport" in url and "/login" in url:
        return "invalid", "被重定向到登录页（passport/login），会话已失效"
    try:
        has_login_form = bool(await page.evaluate(
            """() => {
                const visible = (el) => {
                    const r = el.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                };
                for (const el of document.querySelectorAll('input[type=password]')) {
                    if (visible(el)) return true;
                }
                const sel = '#loginForm, form[action*="login"], form[id*="login"], [class*="login-form"], [id*="loginForm"]';
                for (const el of document.querySelectorAll(sel)) {
                    if (visible(el)) return true;
                }
                return false;
            }"""
        ))
    except Exception:  # noqa: BLE001
        has_login_form = False
    try:
        text = await page.evaluate("() => (document.body ? document.body.innerText : '') || ''") or ""
    except Exception:  # noqa: BLE001
        text = ""
    markers = [k for k in ("微信登录", "账户登录", "手机登录", "扫码登录", "密码登录", "登录/注册") if k in text]
    if has_login_form or len(markers) >= 2:
        return "invalid", "登录页显示登录表单，会话已失效，需重新登录"
    if not text.strip():
        return "unknown", "登录页无正文内容（可能被反爬挑战拦截）"
    return "valid", "页面未要求重新登录"


async def _dynamic_probe_login(storage: dict) -> tuple[str, str]:
    """打开立创登录页做动态探测。返回 (state, detail)，state ∈ valid|invalid|unknown。"""
    from playwright.async_api import async_playwright

    pw = None
    try:
        pw = await async_playwright().start()
        browser = None
        try:
            browser = await pw.chromium.launch(
                headless=True,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
            context = await browser.new_context(storage_state=storage)
            page = await context.new_page()
            await page.goto(LCSC_PASSPORT_URL, wait_until="domcontentloaded", timeout=20000)
            await page.wait_for_timeout(3500)
            return await _judge_login_page(page)
        finally:
            if browser:
                await browser.close()  # 只关本函数自己 launch 的无头浏览器
    except Exception as e:  # noqa: BLE001  网络异常/超时/验证码拦截 → 无法判断
        return "unknown", f"动态探测受限（{str(e)[:60]}）"
    finally:
        if pw is not None:
            await pw.stop()


async def validate_login_state(dynamic_probe=None) -> dict:
    """验证 cookies.json 登录态：静态检查（tgc 票据有效期）+ 动态探测（打开登录页）。

    返回字段：
        valid: bool         静态/动态综合结论（valid=False 仅当确定失效）
        reason: str         ok | session_invalid | probe_unknown | no_cookie_file | no_login_ticket | session_expired
        state: str          valid | invalid | unknown（明确区分有效 / 失效 / 无法判断）
        detail: str          中文说明
        lcsc_count / login_count / earliest_expiry  ← 同 _static_validate

    静态不通过直接返回（不再做网络探测）。静态通过后做动态探测：
      - 判定有效 → valid=True, reason=ok, state=valid
      - 判定失效 → valid=False, reason=session_invalid, state=invalid
      - 探测受限（网络异常/超时/反爬挑战）→ state=unknown, reason=probe_unknown，
        此时保留静态结论 valid=True 但在 detail 中明确说明"无法确认"。
    dynamic_probe 可注入（测试用）：async (storage) -> (state, detail)。
    """
    storage = load_cookies()
    base = _static_validate(storage)
    if not base["valid"] or base["reason"] != "ok":
        return {**base, "state": "invalid"}
    probe = dynamic_probe or _dynamic_probe_login
    try:
        state, detail = await probe(storage)
    except Exception as e:  # noqa: BLE001
        state, detail = "unknown", f"动态探测异常（{str(e)[:60]}）"
    if state == "invalid":
        return {**base, "valid": False, "reason": "session_invalid", "state": "invalid",
                "detail": detail or "登录页显示登录表单，会话已失效，需重新登录"}
    if state == "valid":
        return {**base, "valid": True, "reason": "ok", "state": "valid",
                "detail": detail or "页面未要求重新登录"}
    return {**base, "valid": True, "reason": "probe_unknown", "state": "unknown",
            "detail": f"{detail or '动态探测受限'}；按 Cookie 有效期暂判有效，登录态待确认"}


async def capture_login_after_login(progress: Callable[[str], None]) -> tuple[Path, int]:
    """弹出有头浏览器打开立创登录页，等待用户登录完成后自动保存 cookies.json

    - 弹窗内置入现有 cookies.json（保留反爬 Cookie），用户在窗口内完成登录
    - 检测到登录 Cookie 出现即视为成功，自动导出 storage_state 并覆盖 cookies.json
    """
    storage = load_cookies()
    from playwright.async_api import async_playwright

    pw = None
    browser = None
    try:
        pw = await async_playwright().start()
        args = ["--disable-blink-features=AutomationControlled", "--start-maximized"]
        try:
            browser = await pw.chromium.launch(headless=False, channel="chrome", args=args)
            progress("已启动 Chrome 登录窗口")
        except Exception:
            browser = await pw.chromium.launch(headless=False, args=args)
            progress("已启动 Chromium 登录窗口")
        if storage:
            context = await browser.new_context(storage_state=storage)
        else:
            context = await browser.new_context()
        page = await context.new_page()
        progress("正在打开立创商城登录页...")
        await page.goto(LCSC_PASSPORT_URL, wait_until="domcontentloaded", timeout=30000)
        progress("请在弹出窗口中完成立创商城账号登录，系统将自动检测登录结果")
        # 基线：注入的旧 storage_state 可能自带旧 tgc，必须先记下旧票据值，
        # 只有出现"新的、未过期的" tgc 才算登录成功，否则第一轮就会误判完成。
        _base_ticket = find_login_ticket(await context.cookies())
        baseline_value = (_base_ticket or {}).get("value")
        for _ in range(150):  # 最长等待 5 分钟
            await asyncio.sleep(2)
            cookies = await context.cookies()
            ticket = find_login_ticket(cookies)
            if (ticket and ticket.get("value") and ticket.get("value") != baseline_value
                    and not ticket_expired(ticket)):
                state = await context.storage_state()
                path = save_storage_state(state)
                progress(f"登录成功，已保存 {len(cookies)} 个 Cookie → {path}")
                return path, len(cookies)
        raise RuntimeError("等待登录超时（5 分钟），请关闭登录窗口后重试")
    finally:
        if browser:
            try:
                await browser.close()
            except Exception:
                pass
        if pw is not None:
            await pw.stop()


def _run_validate_async(progress: Callable[[str], None]) -> tuple[None, int, dict]:
    """后台线程包装：异步执行登录态验证，返回 (path, count, result)

    供 main.py 的后台任务调用（验证与"获取最新 Cookie"并行，互不干扰）。
    """
    progress("正在验证登录 Cookie 有效期...")

    async def _do() -> dict:
        return await validate_login_state()

    result = asyncio.run(_do())
    status_text = "有效" if result["valid"] else "无效"
    progress(f"验证完成：登录态{status_text}（{result['reason']}） {result.get('detail') or ''}")
    return None, 0, result


# 详情页登录态探测用的真实商品（华瓷 HGC0805R5106K500NSLJ，页面含"最小起订量"文本）
PROBE_PRODUCT_URL = "https://item.szlcsc.com/23841135.html"


async def probe_detail_auth(cookie_file: str | Path | None = None) -> dict:
    """用当前 cookies.json 访问商品详情页，检测登录态是否被站点接受

    详情页（item.szlcsc.com）要求登录时会被反爬重定向到 checkbot.html /
    passport 登录页（"请登录后继续访问"），仅靠 Cookie 有效期无法判断，
    必须真实访问探测。获取 Cookie 成功后自动调用，确保登录态可被爬虫实际使用。

    Returns: {auth_blocked: bool | None, url, detail}
        auth_blocked=True   登录态未被详情页接受（被重定向到反爬/登录页）
        auth_blocked=False  详情页正常访问，登录态已被站点接受
        auth_blocked=None   探测失败（网络受限等），无法判断
    """
    storage = load_cookies(cookie_file)
    if not storage:
        return {"auth_blocked": True, "url": "", "detail": "未找到 cookies.json，请先完成登录"}
    from playwright.async_api import async_playwright

    pw = None
    browser = None
    try:
        pw = await async_playwright().start()
        browser = await pw.chromium.launch(
            headless=True,
            args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
        )
        context = await browser.new_context(storage_state=storage)
        page = await context.new_page()
        await page.goto(PROBE_PRODUCT_URL, wait_until="domcontentloaded", timeout=25000)
        # 等待反爬重定向完成（站点 302 → checkbot 登录验证页）
        await page.wait_for_timeout(2000)
        final_url = page.url
        safe_url = redact_url(final_url)  # 不把可能带 ticket 的完整 URL 返回给前端/日志
        if "checkbot" in final_url or "passport.jlc.com/login" in final_url:
            return {
                "auth_blocked": True,
                "url": safe_url,
                "detail": "详情页被反爬重定向到登录验证页（请登录后继续访问），登录态未被站点接受",
            }
        return {
            "auth_blocked": False,
            "url": safe_url,
            "detail": "详情页正常访问，登录态已被站点接受",
        }
    except Exception as e:  # noqa: BLE001  探测受限（网络/超时），返回无法判断
        return {"auth_blocked": None, "url": "", "detail": f"详情页探测受限（{str(e)[:80]}）"}
    finally:
        if browser:
            try:
                await browser.close()
            except Exception:
                pass
        if pw is not None:
            await pw.stop()


def acquire_latest_cookies(
    cookie_file: str | Path | None = None,
    retry: int = 2,
    verbose: bool = True,
    progress: Callable[[str], None] | None = None,
) -> tuple[Path, int]:
    """清除旧 Cookie 并获取最新登录态（原子更新，失败自动恢复备份）

    流程：
      1. 备份现有 cookies.json → cookies.json.bak（旧 Cookie 在成功前不丢失）
      2. 从浏览器导出最新登录态（CDP → Chrome Profile → Edge Profile，带重试）
      3. 校验新导出包含立创登录 Cookie，通过后原子替换（旧 Cookie 即被清除）
      4. 全部方式失败：恢复备份，保留旧 Cookie，抛出带修复建议的错误

    Returns:
        (输出文件路径, Cookie 数量)
    """
    import shutil

    path = Path(cookie_file) if cookie_file else DEFAULT_COOKIE_FILE
    backup = path.with_name(path.name + ".bak")

    def log(msg: str):
        if verbose:
            print(msg)
        if progress:
            progress(msg)

    # 1) 备份旧 Cookie（保证失败可回滚，杜绝"清除后获取失败"的中间态）
    if path.exists():
        shutil.copy2(path, backup)
        log(f"[备份] 旧 Cookie 已备份 → {backup}")
    elif backup.exists():
        backup.unlink(missing_ok=True)

    # 2) 获取最新登录态（带重试，各方式内部独立失败互不影响）
    last_error: Exception | None = None
    for attempt in range(retry + 1):
        try:
            state = None
            try:
                export_path, count = export_cookies(
                    cookie_file=path, verbose=verbose, progress=progress
                )
                state = load_cookies(export_path)
            except FileNotFoundError as e:
                # 浏览器未安装/未找到配置目录：无需重试，直接抛出
                raise e
            cookies = (state or {}).get("cookies", [])
            if find_login_ticket(cookies) is None:
                raise RuntimeError(
                    "新导出的 Cookie 中未检测到立创登录票据 tgc，请确认已在浏览器登录立创商城（www.szlcsc.com）后重试"
                )
            log(f"[成功] 已获取最新 Cookie {len(cookies)} 个（含立创登录票据 tgc）→ {path}")
            return path, len(cookies)
        except Exception as e:  # noqa: BLE001
            last_error = e
            log(f"[失败] 第 {attempt + 1} 次获取尝试出错: {_short_error(e)}")
            logger.debug("获取 Cookie 完整异常", exc_info=e)
            if isinstance(e, FileNotFoundError):
                break  # 环境问题（缺浏览器），重试无意义
            if attempt < retry:
                log(f"[重试] {retry - attempt} 秒后重新尝试...")
                time.sleep(1.5)

    # 3) 全部失败：恢复备份，保留旧 Cookie
    if backup.exists():
        shutil.copy2(backup, path)
        log(f"[恢复] 获取失败，已恢复备份 Cookie → {path}")
    else:
        if path.exists():
            path.unlink(missing_ok=True)
        log("[恢复] 无备份可恢复（原本无 Cookie）")

    raise RuntimeError(
        f"获取最新 Cookie 失败：{_short_error(last_error)}\n"
        "建议：1) 确认已在本机浏览器（Chrome/Edge）登录立创商城；"
        "2) 关闭浏览器后重试（Profile 方式需要释放配置文件）；"
        "3) 或重新点击获取按钮重试"
    )


if __name__ == "__main__":
    method_arg = sys.argv[1] if len(sys.argv) > 1 else "auto"
    export_cookies(method=method_arg)
