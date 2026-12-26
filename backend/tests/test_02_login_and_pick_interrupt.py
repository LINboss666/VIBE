# -*- coding: utf-8 -*-
"""02 登录校验（静态 + 动态探测）与挑货遇到登录失效时中断/恢复。"""
import asyncio
import json
import time

import pytest

import backend.cookies as cookies
from backend.scraper import LoginRequiredError


def _tgc(value="T1", expires=None):
    return {"name": "tgc", "value": value, "domain": ".szlcsc.com", "path": "/",
            "expires": (time.time() + 3600) if expires is None else expires}


def _write_jar(path, cookies_list):
    path.write_text(json.dumps({"cookies": cookies_list, "origins": []}), encoding="utf-8")


# ---------------- validate_login_state：静态通过后的三种动态结论 ----------------
def test_static_ok_dynamic_invalid_returns_session_invalid(iso):
    _write_jar(cookies.DEFAULT_COOKIE_FILE, [_tgc()])
    called = {}

    async def probe(storage):
        called["n"] = called.get("n", 0) + 1
        return ("invalid", "登录页显示登录表单，会话已失效，需重新登录")

    res = asyncio.run(cookies.validate_login_state(dynamic_probe=probe))
    assert called["n"] == 1
    assert res["valid"] is False
    assert res["reason"] == "session_invalid"
    assert res["state"] == "invalid"
    assert "登录表单" in res["detail"]


def test_static_ok_dynamic_valid(iso):
    _write_jar(cookies.DEFAULT_COOKIE_FILE, [_tgc()])

    async def probe(storage):
        return ("valid", "页面未要求重新登录")

    res = asyncio.run(cookies.validate_login_state(dynamic_probe=probe))
    assert res["valid"] is True and res["reason"] == "ok" and res["state"] == "valid"


def test_static_ok_dynamic_unknown_is_marked_unknown(iso):
    _write_jar(cookies.DEFAULT_COOKIE_FILE, [_tgc()])

    async def probe(storage):
        return ("unknown", "动态探测受限（Timeout 20000ms exceeded）")

    res = asyncio.run(cookies.validate_login_state(dynamic_probe=probe))
    assert res["valid"] is True              # 保留静态结论
    assert res["reason"] == "probe_unknown"  # 但明确标注"无法判断"
    assert res["state"] == "unknown"
    assert "待确认" in res["detail"]


def test_probe_exception_is_treated_as_unknown(iso):
    _write_jar(cookies.DEFAULT_COOKIE_FILE, [_tgc()])

    async def probe(storage):
        raise RuntimeError("network down")

    res = asyncio.run(cookies.validate_login_state(dynamic_probe=probe))
    assert res["state"] == "unknown" and res["reason"] == "probe_unknown" and res["valid"] is True


@pytest.mark.parametrize("jar,reason", [
    (None, "no_cookie_file"),
    ({"cookies": [{"name": "XSRF", "value": "x", "domain": ".szlcsc.com"}], "origins": []}, "no_login_ticket"),
    ({"cookies": [_tgc(expires=time.time() - 10)], "origins": []}, "session_expired"),
])
def test_static_fail_skips_dynamic_probe(iso, jar, reason):
    if jar is not None:
        cookies.DEFAULT_COOKIE_FILE.write_text(json.dumps(jar), encoding="utf-8")
    called = {"n": 0}

    async def probe(storage):
        called["n"] += 1
        return ("valid", "")

    res = asyncio.run(cookies.validate_login_state(dynamic_probe=probe))
    assert res["valid"] is False and res["reason"] == reason and res["state"] == "invalid"
    assert called["n"] == 0


# ---------------- 登录页判定：不只靠"密码""登录"两个字 ----------------
class _FakePage:
    def __init__(self, url, login_form=False, text=""):
        self.url = url
        self._login_form = login_form
        self._text = text

    async def evaluate(self, script):
        if "input[type=password]" in script:
            return self._login_form
        return self._text


def test_judge_login_page_rules():
    run = lambda page: asyncio.run(cookies._judge_login_page(page))
    # SSO 自动跳转 → valid
    assert run(_FakePage("https://www.szlcsc.com/?ticket=ST-123"))[0] == "valid"
    # 被重定向回登录页地址 → invalid
    assert run(_FakePage("https://passport.jlc.com/login?service=https%3A%2F%2Fwww.szlcsc.com"))[0] == "invalid"
    # 页面有可见登录表单 / 密码框 → invalid
    assert run(_FakePage("https://passport.szlcsc.com/", login_form=True, text="欢迎"))[0] == "invalid"
    # 同时出现 ≥2 个登录方式文案 → invalid
    assert run(_FakePage("https://passport.szlcsc.com/", text="微信登录\n账户登录\n手机登录"))[0] == "invalid"
    # 正文出现单个通用词（如"登录"）不再算失效
    assert run(_FakePage("https://passport.szlcsc.com/", text="欢迎回来，请登录后继续"))[0] == "valid"
    # 空正文（反爬挑战页）→ unknown
    assert run(_FakePage("https://passport.szlcsc.com/", text="   "))[0] == "unknown"


# ---------------- 挑货：LoginRequiredError 中断任务，恢复后从中断品牌继续 ----------------
class _FakeScraper:
    calls = []
    script = {}

    def __init__(self, *a, **k):
        pass

    def reload_cookies(self, *a, **k):
        return True

    async def fetch_products_by_brand(self, name):
        _FakeScraper.calls.append(name)
        out = _FakeScraper.script.get(name)
        if isinstance(out, BaseException):
            raise out
        return list(out or [])

    async def close(self):
        pass


def _prod(brand, pid):
    return {"product_id": pid, "product_name": pid, "price": 1.0, "stock": 100, "moq": 1,
            "brand_name": brand, "numeric_id": pid}


def test_pick_stops_on_login_required_and_resumes_without_rehitting_first(iso, monkeypatch):
    import backend.cache as cache_mod
    import backend.pick as pick

    brands = [
        {"brand_id": "lcsc_1", "brand_name": "品牌甲", "coupon_threshold": 20, "coupon_amount": 15},
        {"brand_id": "lcsc_2", "brand_name": "品牌乙", "coupon_threshold": 20, "coupon_amount": 15},
        {"brand_id": "lcsc_3", "brand_name": "品牌丙", "coupon_threshold": 20, "coupon_amount": 15},
    ]
    cache_mod.cache.set("brands", {"brands": brands, "last_updated": ""}, ttl=1800)
    monkeypatch.setattr(pick, "LCSCScraper", _FakeScraper)
    monkeypatch.setattr(pick, "PICK_BRAND_DELAY", 0)
    monkeypatch.setattr(pick, "PICK_RETRY_DELAY", 0)

    _FakeScraper.calls = []
    _FakeScraper.script = {
        "品牌甲": [_prod("品牌甲", "C1")],
        "品牌乙": LoginRequiredError("登录失效：请重新登录立创商城并获取 Cookie"),
        "品牌丙": [_prod("品牌丙", "C3")],
    }
    progress = []
    summary = asyncio.run(pick.run_pick_task(lambda info: progress.append(info), lambda: False))

    # 第 2 个品牌失效 → 第 3 个品牌不被请求；第 2 个品牌不重试（只调用一次）
    assert _FakeScraper.calls == ["品牌甲", "品牌乙"]
    assert summary["login_required"] is True
    assert summary["interrupted_brand"] == "品牌乙"
    assert "重新登录" in (summary["login_message"] or "")
    assert summary["done"] == 1 and summary["failed"] == 0

    # 已完成的进度已落盘（文件可读，含品牌甲）
    data = pick.load_cache()
    assert list(data["brands"].keys()) == ["lcsc_1"]
    assert data["brands"]["lcsc_1"]["products"][0]["product_id"] == "C1"
    assert pick.PICK_META_FILE.exists() and any(pick.PICK_DIR.glob('*.json'))
    assert any("[中断]" in str(p.get("message", "")) for p in progress)

    # 恢复：重新获取 Cookie 后再启动（新任务实例读取新登录态）→ 只爬中断品牌及之后的品牌
    _FakeScraper.calls = []
    _FakeScraper.script = {
        "品牌甲": [_prod("品牌甲", "C1")],
        "品牌乙": [_prod("品牌乙", "C2")],
        "品牌丙": [_prod("品牌丙", "C3")],
    }
    summary2 = asyncio.run(pick.run_pick_task(lambda info: progress.append(info), lambda: False))
    assert _FakeScraper.calls == ["品牌乙", "品牌丙"]
    assert summary2["login_required"] is False
    assert summary2["cached"] == 1
    data2 = pick.load_cache()
    assert set(data2["brands"].keys()) == {"lcsc_1", "lcsc_2", "lcsc_3"}
    assert data2["failed"] == {}


def test_pick_generic_failure_still_retries_and_records_failed(iso, monkeypatch):
    """对照组：普通异常仍走原有重试逻辑，不影响登录中断语义。"""
    import backend.cache as cache_mod
    import backend.pick as pick

    brands = [
        {"brand_id": "lcsc_1", "brand_name": "品牌甲", "coupon_threshold": 20, "coupon_amount": 15},
        {"brand_id": "lcsc_2", "brand_name": "品牌乙", "coupon_threshold": 20, "coupon_amount": 15},
    ]
    cache_mod.cache.set("brands", {"brands": brands, "last_updated": ""}, ttl=1800)
    monkeypatch.setattr(pick, "LCSCScraper", _FakeScraper)
    monkeypatch.setattr(pick, "PICK_BRAND_DELAY", 0)
    monkeypatch.setattr(pick, "PICK_RETRY_DELAY", 0)

    _FakeScraper.calls = []
    _FakeScraper.script = {
        "品牌甲": RuntimeError("网络抖动"),
        "品牌乙": [_prod("品牌乙", "C2")],
    }
    summary = asyncio.run(pick.run_pick_task(lambda info: None, lambda: False))
    assert summary["login_required"] is False
    assert _FakeScraper.calls.count("品牌甲") == pick.PICK_RETRY_TIMES + 1  # 普通失败仍重试
    assert _FakeScraper.calls[-1] == "品牌乙"                               # 继续处理后续品牌
    assert summary["failed"] == 1
    data = pick.load_cache()
    assert "lcsc_1" in data["failed"] and "lcsc_2" in data["brands"]
