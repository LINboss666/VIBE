"""PyInstaller 打包入口 - 启动后端服务并自动打开浏览器

- 冻结模式（exe）：将 Playwright 浏览器路径指向 exe 同目录的 browsers/，
  确保无需用户安装任何依赖；服务就绪后自动打开默认浏览器访问界面。
- 源码模式：等价于 `python -m backend.main`（仅启动服务，不自动开浏览器）。
"""
import os
import sys
import threading
import time
from pathlib import Path

# 兼容 PyInstaller（sys.frozen）与 Nuitka（__compiled__）两种打包方式
_FROZEN = bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()

if _FROZEN:
    # 可写目录定位到 exe 所在目录（与 backend/paths.py 保持一致）
    _EXE_DIR = Path(sys.executable).resolve().parent
    # 控制台改为 UTF-8 并让 Python 标准流跟随，避免 Windows 默认 GBK 下中文横幅乱码
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass
    # Playwright 浏览器随包分发在 browsers/ 目录（无需用户安装）
    _BROWSERS_DIR = _EXE_DIR / "browsers"
    if _BROWSERS_DIR.is_dir():
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(_BROWSERS_DIR)
        os.environ.setdefault("PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD", "1")
    # 预创建可写目录
    for sub in ("data", "logs"):
        (_EXE_DIR / sub).mkdir(parents=True, exist_ok=True)

import uvicorn  # noqa: E402
from backend.main import app  # noqa: E402

HOST = "127.0.0.1"
PORT = 8000
BASE_URL = f"http://{HOST}:{PORT}"


def _wait_and_open_browser():
    """服务就绪后调用系统默认浏览器打开界面（后台线程）"""
    import urllib.request

    for _ in range(60):
        time.sleep(0.5)
        try:
            with urllib.request.urlopen(f"{BASE_URL}/", timeout=1):
                break
        except Exception:
            continue
    else:
        return
    try:
        import webbrowser

        webbrowser.open(BASE_URL)
    except Exception:
        pass


def main() -> None:
    print("=" * 56)
    print("  立创商城 凑单助手")
    print(f"  服务地址: {BASE_URL}")
    if _FROZEN:
        print("  已自动尝试打开浏览器，若未打开请手动访问上述地址")
    print("  关闭本窗口即退出服务")
    print("=" * 56)

    if _FROZEN:
        threading.Thread(target=_wait_and_open_browser, daemon=True).start()

    uvicorn.run(app, host=HOST, port=PORT)


if __name__ == "__main__":
    main()
