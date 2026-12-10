# 立创商城样品券凑单助手（LCSC Sample Coupon Helper）

一个面向**立创商城（下称 LCSC）**样品券活动的本地 Web 应用。它批量抓取样品券专区的优惠品牌与商品，帮助用户按"满 X 减 Y"的样品券规则快速凑单、计算最优组合，并可将全量商品库按品牌导出为 Markdown 文件。

应用采用 **FastAPI + React 前后端一体**架构：浏览器访问后端伺服的前端页面，后端通过 Playwright 从立创商城抓取真实数据。

> 本项目仅供个人学习与内部使用。请合理控制访问频率，避免对目标站点造成压力；请勿用于任何商业或违规用途。

---

## 核心功能

- **品牌总览**：抓取样品券专区优惠品牌列表，展示各品牌"满 X 减 Y"优惠额度、品牌类型分布（左侧分类标签）与推荐品牌。
- **商品浏览**：按品牌分页浏览商品（默认每页 30 件），支持实时爬取与详情页查看（规格、价格、数据手册下载链接、真实最小起订量 MOQ）。
- **凑单计算**：根据所选样品券的"满 X 减 Y"规则，自动计算**最优凑单组合**（刚好过门槛且代价最小）与**最低价组合**，帮助把券用满、不浪费。
- **挑货（全品牌预取）**：将全部优惠品牌（排除大额券专区）的商品批量爬取并缓存到本地（默认 24h），打开品牌页即时加载；对"看似可散买但实际起订量更高"的商品自动访问详情页修正真实 MOQ。
- **搜索**：支持商品关键词搜索与联想补全。
- **全站导出**：将全量商品库数据按品牌分区块导出为 Markdown 文件（仅商品数据，不含数据手册正文）。

---

## 技术栈

| 层 | 技术 |
| --- | --- |
| 前端 | React 18 + TypeScript + Vite + TailwindCSS + Zustand + react-router |
| 后端 | Python 3 + FastAPI + Pydantic |
| 爬虫 | Playwright（chromium）、requests（轻量 JSON API） |
| 构建/发布 | Vite、Nuitka（编译打包 exe，增强反编译难度） |

---

## 目录结构

```
VIBE/
├── backend/                # FastAPI 后端
│   ├── main.py             # API 路由与应用入口
│   ├── scraper.py          # 立创商城爬虫（品牌/商品/详情页 MOQ）
│   ├── pick.py             # 挑货主流程（全品牌预取 + 缓存）
│   ├── calculator.py       # 凑单计算（最优/最低价组合）
│   ├── search.py           # 商品搜索
│   ├── export_md.py        # 全站 Markdown 导出
│   ├── brand_analysis.py   # 品牌类型分布分析
│   ├── cookies.py          # Cookie 导出/验证/登录窗口
│   ├── cache.py / paths.py / logger.py  # 缓存 / 路径 / 日志
│   └── requirements.txt    # 后端 Python 依赖
├── src/                    # React 前端源码
│   ├── components/         # 组件（品牌卡/商品列表/挑货面板/Cookie 面板等）
│   ├── pages/              # 页面（Home / Search）
│   ├── lib/api.ts          # 后端接口封装
│   ├── store/ types/       # 状态与类型定义
│   └── hooks/              # React Hooks（主题等）
├── public/                 # 静态资源（图标、manifest）
├── release_tpl/            # 发布模板（使用说明、启动批处理）
├── data/                   # 运行时生成（挑货缓存/品牌分析/导出，不入库）
├── logs/                   # 运行时日志（不入库）
├── .gitignore
├── package.json            # 前端依赖与脚本
├── start_backend.bat       # 一键启动后端（Windows，推荐）
├── start_app.ps1           # 启动后端 + 打开浏览器
├── 启动凑单助手.bat          # 桌面版一键启动
└── README.md
```

---

## 环境依赖

- **Python 3.11+**（建议 3.11/3.12）
- **Node.js 18+ 与 npm**
- **Chrome 或 Edge 浏览器**（用于导出登录态 Cookie；爬虫使用内置 Chromium，与用户浏览器独立）
- 操作系统：Windows（脚本为 Windows 批处理/PowerShell；Linux/macOS 可手动启动）

---

## 安装步骤

### 1. 克隆仓库

```bash
git clone <仓库地址> your-vibe
cd your-vibe
```

### 2. 安装后端依赖

```bash
python -m venv .venv                 # 或 python3 -m venv .venv
.venv\Scripts\activate               # Windows；Linux/macOS: source .venv/bin/activate
pip install -r backend/requirements.txt
playwright install chromium          # 安装爬虫所需 Chromium 内核
```

> 若需完整登录态/详情页功能，务必执行 `playwright install chromium`。

### 3. 安装前端依赖并构建

```bash
npm install          # 首次安装依赖（package-lock.json 已提交，可复现）
npm run build        # 构建前端，产物输出到 dist/（由后端伺服）
```

> 开发期可运行 `npm run dev` 使用 Vite 热更新，并让 Vite 代理后端 API。

### 4. 准备登录态（可选但强烈建议）

详情页 MOQ 修正、完整数据抓取依赖已登录 LCSC 的会话。项目提供**一键获取 Cookie**：

- 启动应用后，在页面顶部的 **Cookie 面板**点击"获取 Cookie"，后端会自动：
  1. 优先连接正在运行的 Chrome（CDP 端口 9222）；
  2. 否则带用户真实 Chrome/Edge 配置目录启动读取登录态；
  3. 失败则弹出窗口，引导你在窗口内完成 LCSC 登录后自动回写。
- 成功后生成根目录 `cookies.json`（已被 `.gitignore` 排除，**切勿提交到仓库**）。

### 5. 启动应用

**方式 A（推荐，Windows）**：双击 [start_backend.bat](start_backend.bat)，或：

```powershell
.\启动凑单助手.bat     # 或 .\start_backend.bat
```

**方式 B（命令行）**：

```bash
.venv\Scripts\python.exe -m backend.main
```

启动后浏览器访问 **http://127.0.0.1:8000** 即可使用。

---

## 打包发布（Nuitka）

将 Python 代码编译为 C 再编译为原生 exe，相比 PyInstaller 更难被反编译还原。

```powershell
# 一次性准备：安装 Nuitka 与 C 编译器（MinGW-w64）
.venv\Scripts\pip install nuitka ordered-set zstandard -i https://pypi.tuna.tsinghua.edu.cn/simple
winget install BrechtSanders.WinLibs.POSIX.UCRT    # 或让 Nuitka 首次自动下载

# 编译打包 + 组装发布目录（exe + 浏览器内核 + 数据 + 启动脚本）
powershell -ExecutionPolicy Bypass -File scripts\build_nuitka.ps1
# 可选：加 VMProtect 壳
powershell -ExecutionPolicy Bypass -File scripts\build_nuitka.ps1 -WithVMP -VMProtectConPath "D:\VMProtect\VMProtect_Con.exe"
```

> 说明：Nuitka 首次构建会自动下载其指定的 MinGW gcc（约 250MB，GitHub 直连较慢，可用 aria2 多线程加速）；产物为 `release\LCSC-Coupon-Helper\`。旧 PyInstaller 方式见 `scripts\build_release.ps1`。

---

## 使用说明

1. **获取登录态**：打开页面 → Cookie 面板 → 获取 Cookie（首次需在浏览器登录 LCSC）。
2. **浏览品牌**：左侧品牌列表含类型标签与优惠额度；点击进入商品列表。
3. **挑货（预取缓存）**：如需全品牌批量缓存与真实 MOQ，点击首页"挑货"面板 → 开始挑货。任务完成后品牌页即时加载；可在面板调整缓存有效期（1-30 天）或清除缓存。
4. **凑单**：在商品页加入购物意向，按品牌样品券"满 X 减 Y"计算最优组合。
5. **搜索**：顶部搜索框输入关键词，获取联想与结果。
6. **导出**：使用"全站导出"功能将全量商品库按品牌导出为 Markdown。

---

## 配置说明

多数参数集中在 `backend/scraper.py` / `backend/pick.py` 顶部常量，可根据需要调整：

| 参数 | 位置 | 说明 |
| --- | --- | --- |
| `REQUEST_DELAY_SECONDS` | scraper.py | 搜索 API 请求间隔（秒），默认 0.15 |
| `DETAIL_PAGE_RATE_INTERVAL` | scraper.py | 详情页 MOQ 请求限速间隔（秒），默认 0.2 |
| `MAX_PRODUCTS_PER_BRAND` | scraper.py | 单品牌商品数量上限，默认 2000 |
| `PICK_CACHE_DAYS` / `get_cache_days()` | pick.py | 挑货缓存有效期（天），默认 1，可通过界面调整 |
| `MOQ_MAX_PER_BRAND` | pick.py | 单品牌单次最多增强的详情页件数，默认 300 |
| `MOQ_SESSION_BUDGET` | pick.py | 单次后端进程详情页请求总预算，默认 5000 |
| `BIG_COUPON_THRESHOLD` | pick.py | 大额券专区判定阈值（满 100 元及以上），默认 100 |

前端端口与本地服务地址固定为 `127.0.0.1:8000`；如需修改请同步调整 `start_app.ps1` 与后端监听配置。

---

## 常见问题（FAQ）

**Q1：启动后页面提示"品牌数据爬取失败"？**
- 检查网络能否访问 `www.szlcsc.com`；服务端会在 `logs/app.log` 记录具体异常。
- 新进程首次爬取需较长时间，稍候刷新。

**Q2：详情页 MOQ 一直显示为 1（起订量未修正）？**
- 需先**获取 Cookie** 获得有效登录态；登录态过期会导致详情页被反爬重定向。
- 详情页纠偏有会话级请求预算（默认 5000 件），耗尽后仅缺省 MOQ、不再发起详情页请求；下次重启后端为新的会话预算。
- 若确需重跑，用挑货面板 **"强制重跑"** 忽略缓存重新爬取（或清除缓存后重跑）。

**Q3：挑货任务进度很久不变，是卡住了吗？**
- 单个大品牌（上千件）爬取 + 详情页 MOQ 增强会持续一段时间，属正常。
- 后端会对超过 25 分钟的停滞自动判定并重建浏览器；前端心跳超过 90 秒无更新会给出疑似停滞提示。
- 运行时日志位于 `logs/app.log`，每处理 50 件详情页会输出进度。

**Q4："获取 Cookie"失败？**
- 先关闭正在运行的 Chrome/Edge（Profile 方式需释放配置文件），再重试。
- 或用调试端口启动浏览器后重试：Chrome 目标追加 `--remote-debugging-port=9222` 并保持打开。

**Q5：登录后仍提示详情页被反爬拦截？**
- 登录态可能被站点临时挑战，稍后重试；或重新执行一次"获取 Cookie"刷新登录态。
- 可参考后文"合规说明"，降低并发与频率后再试。

**Q6：macOS / Linux 如何运行？**
- 脚本为 Windows 专用；请手动创建虚拟环境、安装依赖并运行 `python -m backend.main`，再另开终端 `npm run build` 后访问 `127.0.0.1:8000`。

**Q7：品牌商品只显示约 30 件，没有全部商品？**
- 立创商城搜索 JSON API（`so.szlcsc.com/query/product`）自 2026 年 12 月起要求登录（未登录返回 411"强制用户登录"），并对非浏览器请求返回 JS 挑战页。
- 当前爬虫改为解析搜索页（`so.szlcsc.com/global.html`）SSR 内嵌的第 1 页数据，**未登录时单品牌最多返回 30 件**。
- 登录后（"获取 Cookie"）爬虫会通过浏览器内 fetch 调用搜索 API 继续翻页，恢复完整分页（单品牌最多 2000 件）；建议先"获取 Cookie"再使用挑货/浏览全量商品。

---

## 合规说明

- 本项目仅访问立创商城公开页面与搜索 JSON API，不绕过任何登录或鉴权机制。
- 请在获取有效凭据的授权范围内使用，并控制请求频率，避免对目标站点造成过载。
- 项目不包含、不生成任何违规数据；导出的 Markdown 仅含商品信息，不含数据手册正文。

---

## 许可证

本项目为内部学习用途，未指定开源许可证。使用前请确认符合立创商城服务条款。