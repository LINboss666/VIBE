# 更新日志（CHANGELOG）

本项目为立创商城样品券凑单助手。本文件按时间倒序记录主要改动。

---

## 2026-12-11

### 登录态判定强化为以 tgc 登录票据为准（`85fcc07`）

- 新增 `find_login_ticket()` / `ticket_expired()`，以立创 CAS 单点登录的 `tgc` 票据作为判定「是否已登录」的唯一权威依据。
- `_static_validate()` 区分三种状态：有效（ok）/ 已过期（session_expired）/ 无票据（no_login_ticket），不再把 `DEVICEID`、Google 的 `LSID`/`LOGIN_INFO` 误判为立创登录。
- `acquire_latest_cookies()` 校验导出的 Cookie 必须含 `tgc`，否则报错提示登录立创（www.szlcsc.com）。

### 修复单品牌只能爬 90 件的分页问题（`d51d12f`）

- 根因：此前 `_fetch_products_api` 每一页都 `page.goto` 重新导航，站点 WAF 按导航次数限流，约第 4 次导航即被重定向到登录页，导致单品牌只能爬到第 3 页（30×3=90 件）。
- 改为第 1 页导航一次解析 SSR，第 2 页起复用同一页面用 `fetch` 调分页接口，不再重复导航。
- 顺带修复登录检测误判（去掉 `deviceid` 特征）。

### 搜索被反爬重定向到登录页时自动弹浏览器引导登录（`037af69`）

- 当搜索页被反爬重定向到 `passport.jlc.com/login` 时，自动用默认浏览器打开登录页引导登录（带 180s 节流，避免批量流程反复弹窗）。

---

## 2026-12-10

### 打包方案切换为 Nuitka 编译（`7c53794`）

- 新增 `scripts/build_nuitka.ps1`：用 Nuitka `--standalone --mingw64` 将 Python 编译为原生机器码，增强反编译难度（替代 PyInstaller）。
- `backend/paths.py`、`backend/launcher.py` 冻结检测兼容 Nuitka（`__compiled__`），并保留 PyInstaller 支持。
- 修复浏览器内核打包遗漏：爬虫用 `headless=False + --headless=new` 规避 WAF 的 UA 指纹，需完整 `chromium-1148`（原脚本只打包 headless shell，运行时报 `Executable doesn't exist`）。
- 说明：Nuitka 首次构建会自动下载其指定的 MinGW gcc（约 250MB，GitHub 直连慢，建议 aria2 多线程加速）。

### 打包流程加入 VMProtect 加壳支持（`4dfe8fd`）

- 新增 `scripts/protect_vmp.ps1`：调用 `VMProtect_Con.exe` 对打包产物加壳（需 VMProtect Professional 及以上，Lite 版不含命令行）。
- `build_release.ps1` 新增 `-WithVMP` / `-VMProtectConPath` 参数。

### 修复商品爬取失败（LCSC 搜索接口登录+挑战变更）（`97061b3`）

- 根因：立创搜索 JSON API `so.szlcsc.com/query/product` 变更——①非浏览器请求返回 203 JS 挑战页；②要求登录，未登录返回 411「强制用户登录」。两者叠加导致每次抓取返回 0 件商品。
- 修复：改为浏览器导航到搜索页 `so.szlcsc.com/global.html` 解析 SSR 内嵌的第 1 页数据（无需登录）；第 2 页起在页面内用 `fetch` 调搜索 API（携带登录态，未登录则优雅停止仅返回第 1 页）。

---

## 说明

- 未登录状态下立创搜索已开始要求登录（重定向到 `passport.jlc.com/login`），需在浏览器登录立创后「获取 Cookie」拿到 `tgc` 票据才能爬全量商品。
- 各版本详情与代码变更见 git 提交记录。
