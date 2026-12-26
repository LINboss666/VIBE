# -*- coding: utf-8 -*-
"""01 本地服务访问边界：Host / Origin / Sec-Fetch-Site / 静态文件 / Cookie 接口 / 日志无凭据。"""
import json

import pytest

import backend.main as main


# ---------------- Host 校验 ----------------
def test_host_must_be_loopback(client):
    assert client.get("/api/health").status_code == 200
    for bad in ("evil.example", "evil.example:8000", "192.168.1.10:8000"):
        r = client.get("/api/health", headers={"host": bad})
        assert r.status_code == 400, bad
    # 回环别名都允许
    for good in ("localhost:8000", "127.0.0.1:8000", "[::1]:8000"):
        assert client.get("/api/health", headers={"host": good}).status_code == 200, good


# ---------------- Origin / Sec-Fetch-Site 校验 ----------------
def test_origin_and_fetch_site_rules(client):
    ok_origin = "http://127.0.0.1:8000"
    # 同源 GET / 同源 POST 正常
    assert client.get("/api/health", headers={"origin": ok_origin}).status_code == 200
    assert client.post("/api/refresh", headers={"origin": ok_origin}).status_code == 200
    # 本机开发服务器（vite 代理）来源允许
    assert client.get("/api/health", headers={"origin": "http://localhost:5173"}).status_code == 200
    # 非允许来源：读写都 403
    for origin in ("https://evil.example", "http://evil.example:8000", "null"):
        assert client.get("/api/health", headers={"origin": origin}).status_code == 403, origin
        assert client.post("/api/refresh", headers={"origin": origin}).status_code == 403, origin
    # 非浏览器客户端（无 Origin、无 Sec-Fetch-Site）：放行
    assert client.post("/api/refresh").status_code == 200
    # 浏览器标注同源 → 放行；标注跨站 → 403
    assert client.post("/api/refresh", headers={"sec-fetch-site": "same-origin"}).status_code == 200
    assert client.post("/api/refresh", headers={"sec-fetch-site": "cross-site"}).status_code == 403
    assert client.post("/api/refresh", headers={"sec-fetch-site": "same-site"}).status_code == 403


def test_disallowed_origin_cannot_start_tasks(client, iso):
    evil = {"origin": "https://evil.example"}
    for path in ("/api/pick/start", "/api/pick/stop", "/api/pick/clear", "/api/cookies/acquire", "/api/cookies/validate"):
        r = client.post(path, headers=evil, json={})
        assert r.status_code == 403, path
    # 状态未被改动：没有任务被创建、缓存文件不存在
    assert main._PICK_TASK.get("status") != "running"
    assert not (iso / "pick_cache.json").exists()


def test_no_cors_headers_emitted(client):
    r = client.get("/api/health", headers={"origin": "http://127.0.0.1:8000"})
    names = {k.lower() for k in r.headers}
    assert "access-control-allow-origin" not in names
    assert "access-control-allow-credentials" not in names
    # 预检（恶意来源）也被中间件拒绝，不会返回任何 CORS 许可
    pre = client.options("/api/refresh", headers={"origin": "https://evil.example",
                                                   "access-control-request-method": "POST"})
    assert pre.status_code == 403
    assert "access-control-allow-origin" not in {k.lower() for k in pre.headers}


# ---------------- 静态文件边界 ----------------
def test_safe_dist_file_helper(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("spa", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("js", encoding="utf-8")
    (dist / "favicon.svg").write_text("svg", encoding="utf-8")
    (tmp_path / "cookies.json").write_text("SECRET", encoding="utf-8")
    root = dist.resolve()
    assert main._safe_dist_file(root, "index.html") == (dist / "index.html").resolve()
    assert main._safe_dist_file(root, "favicon.svg") is not None
    assert main._safe_dist_file(root, "assets/app.js") is not None
    assert main._safe_dist_file(root, "../cookies.json") is None
    assert main._safe_dist_file(root, "assets/../../cookies.json") is None
    assert main._safe_dist_file(root, "..\\cookies.json") is None
    assert main._safe_dist_file(root, "") is None
    assert main._safe_dist_file(root, "search") is None  # 不存在的路径 → SPA 回退，不是文件


def test_spa_deeplink_and_traversal_e2e(client, iso, monkeypatch):
    dist = iso / "dist_fake"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>SPA-INDEX-OK</html>", encoding="utf-8")
    (dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")
    (iso / "cookies.json").write_text('{"cookies":[{"name":"tgc","value":"LEAKME-TOKEN"}]}', encoding="utf-8")
    monkeypatch.setattr(main, "FRONTEND_DIST", dist)

    # 同源首页、SPA 深链接、静态文件正常
    for path in ("/", "/search", "/search?q=%E7%94%B5%E5%AE%B9", "/other"):
        r = client.get(path)
        assert r.status_code == 200 and "SPA-INDEX-OK" in r.text, path
    r = client.get("/favicon.svg")
    assert r.status_code == 200 and "<svg/>" in r.text

    # 目录穿越：不泄露 dist 之外的任何文件（回退到 index.html）
    for path in ("/..%2fcookies.json", "/%2e%2e%2fcookies.json", "/assets/..%2f..%2fcookies.json",
                 "/..%2f..%2fcookies.json", "/%2e%2e/%2e%2e/cookies.json"):
        r = client.get(path)
        assert "LEAKME-TOKEN" not in r.text, path

    # 未匹配的 API 路径保持 404
    r = client.get("/api/not-a-real-endpoint")
    assert r.status_code == 404
    r = client.get("/api")
    assert r.status_code == 404


# ---------------- Cookie 接口只返回元信息 ----------------
def test_cookies_api_returns_no_values(client, iso, caplog):
    import backend.cookies as cookies

    secret = "SUPER-SECRET-TGC-VALUE-9f8e7d"
    jar = {"cookies": [
        {"name": "tgc", "value": secret, "domain": ".szlcsc.com", "path": "/", "expires": 4102444800,
         "secure": True, "httpOnly": True},
        {"name": "XSRF-TOKEN", "value": "another-secret-xyz", "domain": "so.szlcsc.com", "path": "/",
         "expires": -1},
    ], "origins": []}
    cookies.DEFAULT_COOKIE_FILE.write_text(json.dumps(jar), encoding="utf-8")

    with caplog.at_level("DEBUG"):
        r = client.get("/api/cookies", headers={"cookie": "sessionid=req-secret-123"})
    assert r.status_code == 200
    text = r.text
    assert secret not in text
    assert "another-secret-xyz" not in text
    assert "req-secret-123" not in text
    data = r.json()
    assert data["jar_count"] == 2 and data["jar_file_exists"] is True and data["request_count"] == 1
    assert [c["name"] for c in data["cookies"]] == ["tgc", "XSRF-TOKEN"]
    for c in data["cookies"]:
        assert "value" not in c
        assert {"name", "domain", "path", "expires", "secure", "httpOnly", "source"} <= set(c)
    # 日志里也不含凭据
    assert secret not in caplog.text
    assert "req-secret-123" not in caplog.text


def test_error_responses_do_not_leak_internals(client, iso):
    # 非法计算输入 → 422，且错误信息不暴露堆栈/内部路径
    r = client.post("/api/calculate", json={"threshold": 16, "products": [{"product_id": "C1", "price": 0}]})
    assert r.status_code == 422
    assert "Traceback" not in r.text and "backend\\" not in r.text and "backend/" not in r.text
    # 不存在的券 → 404
    r = client.post("/api/calculate", json={"coupon_id": "nope", "products": [{"product_id": "C1", "price": 1}]})
    assert r.status_code == 404 and "nope" not in r.text
