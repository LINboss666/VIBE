"""从本地已登录的 Chrome 导出 Cookie，配置到立创商城爬虫

用法（在项目根目录执行）：
    .venv\\Scripts\\python.exe export_cookies.py          # 自动模式（推荐）
    .venv\\Scripts\\python.exe export_cookies.py cdp      # 仅通过 Chrome 调试端口
    .venv\\Scripts\\python.exe export_cookies.py profile  # 仅通过用户配置目录（需先关闭 Chrome）

导出成功后会在项目根目录生成 cookies.json，
爬虫启动时会自动加载该文件并注入登录态，从而绕过商品搜索接口的登录校验。
"""
import sys
from pathlib import Path

# 保证可 import backend 包
sys.path.insert(0, str(Path(__file__).resolve().parent))

from backend.cookies import export_cookies  # noqa: E402


if __name__ == "__main__":
    method = sys.argv[1] if len(sys.argv) > 1 else "auto"
    if method not in ("auto", "cdp", "profile"):
        print("用法: export_cookies.py [auto|cdp|profile]")
        sys.exit(1)
    try:
        export_cookies(method=method)
    except RuntimeError as e:
        print(f"\n导出失败: {e}")
        sys.exit(1)
