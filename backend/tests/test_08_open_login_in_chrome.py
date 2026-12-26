"""登录页固定用 Chrome 打开（不改系统默认浏览器）—— 回归测试。

背景：登录态从 Chrome 配置目录导出（cookies.py），但前端原来的 window.open() 走的是系统默认浏览器
（用户机器上是 QQ 浏览器）：在 QQ 浏览器里登录后 Chrome 的 Cookie 不变，导出的仍是旧登录态。
修复：后端新增 browser_open.open_url()（注册表/常见路径定位 chrome.exe，子进程启动）与
POST /api/cookies/open-login 接口；scraper 遇到登录重定向也改用 open_url()。
"""
import os

import pytest

from backend import browser_open


class _DummyProc:
    pid = 4321


@pytest.fixture()
def rec(monkeypatch):
    """记录 Popen / webbrowser.open 调用。"""
    calls = {"popen": [], "webbrowser": []}

    def fake_popen(args, **kwargs):
        calls["popen"].append(list(args))
        return _DummyProc()

    def fake_wb_open(url, *a, **k):
        calls["webbrowser"].append(url)
        return True

    monkeypatch.setattr(browser_open.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(browser_open.webbrowser, "open", fake_wb_open)
    return calls


def test_open_url_prefers_chrome_and_never_touches_default_browser(monkeypatch, rec):
    exes = {"chrome": r"C:\fake\chrome.exe", "msedge": r"C:\fake\msedge.exe"}
    monkeypatch.setattr(browser_open, "find_browser_exe", lambda kind: exes.get(kind))
    r = browser_open.open_url("https://passport.szlcsc.com/")
    assert r["opened"] is True and r["browser"] == "chrome" and r["fallback"] is False
    assert r["exe"] == exes["chrome"]
    assert len(rec["popen"]) == 1 and rec["webbrowser"] == []  # 没有走系统默认浏览器
    args = rec["popen"][0]
    assert args[0] == exes["chrome"] and args[-1] == "https://passport.szlcsc.com/"
    if os.name == "nt":
        # 与 Cookie 导出（Playwright 默认读 Default 配置）保持同一个 Chrome 配置目录
        assert "--profile-directory=Default" in args


def test_open_url_falls_back_to_edge_when_chrome_missing(monkeypatch, rec):
    monkeypatch.setattr(browser_open, "find_browser_exe", lambda kind: r"C:\fake\msedge.exe" if kind == "msedge" else None)
    r = browser_open.open_url("https://passport.szlcsc.com/")
    assert r["browser"] == "msedge" and r["fallback"] is False
    assert rec["popen"][0][0] == r"C:\fake\msedge.exe" and rec["webbrowser"] == []


def test_open_url_falls_back_to_default_browser_only_when_no_chrome_or_edge(monkeypatch, rec):
    monkeypatch.setattr(browser_open, "find_browser_exe", lambda kind: None)
    r = browser_open.open_url("https://passport.szlcsc.com/")
    assert r["browser"] == "default" and r["fallback"] is True
    assert rec["popen"] == [] and rec["webbrowser"] == ["https://passport.szlcsc.com/"]


def test_open_url_raises_when_nothing_available(monkeypatch, rec):
    monkeypatch.setattr(browser_open, "find_browser_exe", lambda kind: None)
    monkeypatch.setattr(browser_open.webbrowser, "open", lambda url, *a, **k: False)
    with pytest.raises(RuntimeError):
        browser_open.open_url("https://passport.szlcsc.com/")


@pytest.mark.parametrize("bad", ["file:///C:/Windows/win.ini", "javascript:alert(1)", "", "chrome://settings"])
def test_open_url_rejects_non_http_urls(bad, rec):
    with pytest.raises(ValueError):
        browser_open.open_url(bad)
    assert rec["popen"] == [] and rec["webbrowser"] == []


def test_popen_failure_falls_through_to_next_browser(monkeypatch):
    exes = {"chrome": r"C:\fake\chrome.exe", "msedge": r"C:\fake\msedge.exe"}
    monkeypatch.setattr(browser_open, "find_browser_exe", lambda kind: exes.get(kind))
    seen = []

    def flaky_popen(args, **kwargs):
        seen.append(args[0])
        if args[0].endswith("chrome.exe"):
            raise OSError("boom")
        return _DummyProc()

    monkeypatch.setattr(browser_open.subprocess, "Popen", flaky_popen)
    r = browser_open.open_url("https://passport.szlcsc.com/")
    assert r["browser"] == "msedge" and r["fallback"] is False
    assert seen == [exes["chrome"], exes["msedge"]]


def test_find_browser_exe_rejects_unknown_kind():
    with pytest.raises(ValueError):
        browser_open.find_browser_exe("qqbrowser")


@pytest.mark.skipif(os.name != "nt", reason="Windows 路径/注册表逻辑")
def test_find_browser_exe_prefers_registry_then_falls_back_to_paths(monkeypatch, tmp_path):
    fake = tmp_path / "chrome.exe"
    fake.write_bytes(b"MZ")
    monkeypatch.setattr(browser_open, "_win_registry_app_path", lambda exe: str(fake) if exe == "chrome.exe" else None)
    assert browser_open.find_browser_exe("chrome") == str(fake)

    # 注册表查不到 → 走常见安装目录（LOCALAPPDATA 下的用户级安装）
    monkeypatch.setattr(browser_open, "_win_registry_app_path", lambda exe: None)
    monkeypatch.setattr(browser_open, "_win_registry_client_exe", lambda key: None)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    inst = tmp_path / "Google" / "Chrome" / "Application" / "chrome.exe"
    inst.parent.mkdir(parents=True, exist_ok=True)
    inst.write_bytes(b"MZ")
    assert browser_open.find_browser_exe("chrome") == str(inst)


# ======================= API：POST /api/cookies/open-login =======================
def test_open_login_endpoint_uses_explicit_chrome(client, iso, monkeypatch):
    import backend.cookies as cookies

    called = {}

    def fake_open(url=None):
        called["url"] = url
        return {"opened": True, "browser": "chrome", "browser_label": "Google Chrome",
                "exe": r"C:\fake\chrome.exe", "fallback": False}

    monkeypatch.setattr(cookies, "open_login_page", fake_open)
    r = client.post("/api/cookies/open-login")
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["browser"] == "chrome" and j["fallback"] is False and j["opened"] is True
    assert called["url"] is None  # 用后端固定的 LCSC_PASSPORT_URL，不接受前端传任意 URL


def test_open_login_endpoint_maps_failure_to_500_with_detail(client, iso, monkeypatch):
    import backend.cookies as cookies

    def boom(url=None):
        raise RuntimeError("未找到可用的浏览器：Chrome 未安装")

    monkeypatch.setattr(cookies, "open_login_page", boom)
    r = client.post("/api/cookies/open-login")
    assert r.status_code == 500
    assert "打开登录页失败" in r.json()["detail"]


def test_open_login_endpoint_rejects_cross_site_post(client, iso):
    r = client.post("/api/cookies/open-login", headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


# ======================= scraper：登录重定向用 Chrome 打开 =======================
def test_scraper_login_redirect_opens_chrome_not_default_browser(monkeypatch):
    import webbrowser

    import backend.scraper as scraper_mod

    opened = []
    monkeypatch.setattr(browser_open, "open_url", lambda url, **k: (opened.append(url) or
                        {"opened": True, "browser": "chrome", "browser_label": "Google Chrome", "fallback": False}))
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应走系统默认浏览器")))
    monkeypatch.setattr(scraper_mod, "_login_prompt_last_ts", 0.0)

    # 非登录页：不打开
    scraper_mod._maybe_open_login_page("https://so.szlcsc.com/global.html?k=abc")
    assert opened == []
    # 登录重定向：用 open_url（Chrome）打开
    scraper_mod._maybe_open_login_page("https://passport.jlc.com/login?redirect=x")
    assert len(opened) == 1 and "passport.jlc.com/login" in opened[0]
    # 节流：短时间内第二次不重复打开
    scraper_mod._maybe_open_login_page("https://passport.jlc.com/login?redirect=y")
    assert len(opened) == 1


# ======================= 登录态失效：全量品牌采样提前终止（不再整轮空转） =======================
def test_brand_analysis_aborts_early_when_login_required(monkeypatch):
    """登录态失效（每个品牌都被重定向到登录页）时，品牌推荐分析应在连续 3 个品牌后终止，而不是跑满 355 个。"""
    import asyncio

    import backend.brand_analysis as ba

    monkeypatch.setattr(ba, "_load_cache", lambda: None)
    monkeypatch.setattr(ba, "_save_cache", lambda data: None)

    class StubScraper:
        def __init__(self):
            self._login_required_streak = 0
            self.calls = 0

        async def fetch_brand_metrics(self, name, page_size=30):
            self.calls += 1
            self._login_required_streak += 1  # 模拟被重定向到登录页
            return {"sample_count": 0, "total_stock": 0, "max_stock": 0,
                    "recent_sales": 0, "type_count": 0, "datasheet_ratio": 0, "avg_price": 0}

    stub = StubScraper()
    brands = [{"brand_id": f"b_{i}", "brand_name": f"B{i}"} for i in range(50)]
    res = asyncio.run(ba.build_brand_analysis(stub, brands))
    assert res["recommended"] == [] and res.get("aborted") == "login_required"
    assert stub.calls == ba.LOGIN_ABORT_STREAK  # 只采了 3 个品牌就停


def test_brand_types_sampling_aborts_early_on_login_required(client, iso, monkeypatch):
    import asyncio

    import backend.main as main
    from backend.cache import cache

    brands = [{"brand_id": f"lcsc_{i}", "brand_name": f"B{i}"} for i in range(12)]
    cache.set("brands", {"brands": brands, "last_updated": "x"}, ttl=1800)
    calls = {"n": 0}

    async def fake_types(name):
        calls["n"] += 1
        main.scraper._login_required_streak = calls["n"]
        return []

    monkeypatch.setattr(main.scraper, "fetch_brand_types", fake_types)
    monkeypatch.setattr(main.scraper, "_login_required_streak", 0, raising=False)
    out = asyncio.run(main._build_brand_types())
    assert calls["n"] == main._BRAND_SAMPLE_LOGIN_ABORT_STREAK
    assert out["ready"] is True and len(out["brands"]) == 0


def test_scraper_counts_consecutive_login_required(monkeypatch):
    """scraper 维护连续「被重定向到登录页」计数：登录重定向 +1，成功采样归零。"""
    import asyncio

    import backend.scraper as sm

    class FakeCtx:
        def set_default_timeout(self, t):
            pass

        async def close(self):
            pass

    class FakeBrowser:
        async def new_context(self, **kw):
            return FakeCtx()

    monkeypatch.setattr(sm, "REQUEST_DELAY_SECONDS", 0)
    s = object.__new__(sm.LCSCScraper)
    s._has_login = True
    s._storage_state = None
    s._login_required_streak = 0

    async def fake_ensure():
        return FakeBrowser()

    s._ensure_browser = fake_ensure

    async def boom(context, brand, page, size):
        raise sm.LoginRequiredError("redirect to passport")

    s._fetch_products_api = boom
    r = asyncio.run(s.fetch_brand_metrics("X"))
    assert r["sample_count"] == 0 and s._login_required_streak == 1
    r = asyncio.run(s.fetch_brand_types("X"))
    assert r == [] and s._login_required_streak == 2

    async def ok(context, brand, page, size):
        return ([{"product_type": "电阻", "stock": 3, "price": 1.0}], None)

    s._fetch_products_api = ok
    r = asyncio.run(s.fetch_brand_metrics("X"))
    assert r["sample_count"] == 1 and s._login_required_streak == 0
