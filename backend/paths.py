"""统一路径配置 - 兼容源码运行与打包冻结（PyInstaller / Nuitka）两种模式

- 源码模式：可写数据目录 = 项目根（backend 的上级）
- 冻结模式：可写数据目录 = exe 所在目录（data/、logs/、cookies.json）
          前端 dist 打进 exe 资源目录（只读）

用法：from backend import paths 后引用 paths.DATA_DIR / paths.COOKIES_FILE ...
"""
import sys
from pathlib import Path

# 冻结模式检测：兼容 PyInstaller（sys.frozen）与 Nuitka（__compiled__）
_FROZEN = bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()

if _FROZEN:
    # exe 所在目录（可写：data / logs / cookies.json）
    _APP_DIR = Path(sys.executable).resolve().parent
    # 打包资源目录（只读：前端 dist）
    #   PyInstaller：资源在 _internal（sys._MEIPASS）
    #   Nuitka standalone：资源在 exe 同目录（--include-data-dir 相对 exe 目录）
    _MEIPASS = getattr(sys, "_MEIPASS", None)
    _BUNDLE_DIR = Path(_MEIPASS) if _MEIPASS else _APP_DIR
else:
    # 源码模式：项目根目录
    _APP_DIR = Path(__file__).resolve().parent.parent
    _BUNDLE_DIR = _APP_DIR

# 可写数据目录（挑货缓存、配置、品牌分析、导出文件）
DATA_DIR = _APP_DIR / "data"
# 日志目录
LOG_DIR = _APP_DIR / "logs"
# 登录态 Cookie 文件（storage_state）
COOKIES_FILE = _APP_DIR / "cookies.json"
# 前端构建产物（冻结模式打进 exe，只读）
DIST_DIR = _BUNDLE_DIR / "dist"
