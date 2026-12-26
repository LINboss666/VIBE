r"""显式用 Chrome / Edge 打开链接 —— 不改系统默认浏览器。

背景：本项目的登录态是从 Chrome 的配置目录导出的（见 backend/cookies.py），
但网页里的 window.open() / Python 的 webbrowser.open() 走的都是「系统默认浏览器」。
当用户把默认浏览器设成 QQ 浏览器（或其它非 Chrome 浏览器）时，在默认浏览器里登录立创，
Chrome 的 Cookie 不会更新，随后导出的仍然是旧登录态（爬虫继续被重定向到登录页）。

这里直接定位 chrome.exe / msedge.exe 并以子进程启动，只影响「这一次打开」，
不读写、不修改系统默认浏览器设置（HKCU\...\UrlAssociations\http\UserChoice 保持原样）。

查找顺序（Windows）：
  1. 注册表 App Paths\<exe>（HKCU → HKLM 64 位 → HKLM 32 位）—— 安装时写入的官方可执行路径
  2. 注册表 Clients\StartMenuInternet\<浏览器>\shell\open\command
  3. 常见安装目录（%LOCALAPPDATA% / %ProgramFiles% / %ProgramFiles(x86)%）
非 Windows：在 PATH 里找 google-chrome / chromium / microsoft-edge 等。

只使用「稳定版」Chrome：Cookie 导出读取的是 %LOCALAPPDATA%\Google\Chrome\User Data（Default 配置），
Chrome Beta / Dev / Canary 用不同的用户数据目录，打开了也导不出登录态，所以不列入候选。
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import webbrowser

logger = logging.getLogger(__name__)

# 浏览器类型 → 展示名
BROWSER_LABELS = {"chrome": "Google Chrome", "msedge": "Microsoft Edge"}

# 默认优先顺序：与 cookies.export_cookies 的探测顺序一致（Chrome Profile → Edge Profile）
DEFAULT_PREFER: tuple[str, ...] = ("chrome", "msedge")

_WIN_EXE = {"chrome": "chrome.exe", "msedge": "msedge.exe"}
_WIN_STARTMENU_KEY = {"chrome": "Google Chrome", "msedge": "MSEdgeHTM"}
_POSIX_NAMES = {
    "chrome": ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"),
    "msedge": ("microsoft-edge", "microsoft-edge-stable", "microsoft-edge-beta"),
}


# ---------------------------- Windows：注册表 ----------------------------
def _win_registry_app_path(exe_name: str) -> str | None:
    """读 `App Paths\\<exe>` 的默认值（安装 Chrome/Edge 时写入，用户级安装写在 HKCU）。"""
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover - 非 Windows
        return None
    sub = "SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\" + exe_name
    views = (
        (winreg.HKEY_CURRENT_USER, 0),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
    )
    for root, view in views:
        try:
            with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view) as key:
                val, _ = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        path = os.path.expandvars(str(val or "").strip().strip('"'))
        if path and os.path.isfile(path):
            return path
    return None


def _win_registry_client_exe(client_key: str) -> str | None:
    """读 `Clients\\StartMenuInternet\\<client>\\shell\\open\\command` 里的可执行文件路径。"""
    if os.name != "nt":
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover - 非 Windows
        return None
    sub = "SOFTWARE\\Clients\\StartMenuInternet\\" + client_key + "\\shell\\open\\command"
    views = (
        (winreg.HKEY_CURRENT_USER, 0),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_64KEY),
        (winreg.HKEY_LOCAL_MACHINE, winreg.KEY_WOW64_32KEY),
    )
    for root, view in views:
        try:
            with winreg.OpenKey(root, sub, 0, winreg.KEY_READ | view) as key:
                val, _ = winreg.QueryValueEx(key, "")
        except OSError:
            continue
        cmd = os.path.expandvars(str(val or "").strip())
        if not cmd:
            continue
        if cmd.startswith('"'):
            exe = cmd[1:].split('"', 1)[0]
        else:
            exe = cmd.split(" ", 1)[0]
        if exe and os.path.isfile(exe):
            return exe
    return None


def _win_candidate_paths(kind: str) -> list[str]:
    """常见安装位置（只列稳定版）。"""
    env = os.environ
    if kind == "chrome":
        rel = os.path.join("Google", "Chrome", "Application", "chrome.exe")
        bases = [env.get("LOCALAPPDATA"), env.get("PROGRAMFILES"), env.get("PROGRAMFILES(X86)"), env.get("PROGRAMW6432")]
    else:
        rel = os.path.join("Microsoft", "Edge", "Application", "msedge.exe")
        bases = [env.get("PROGRAMFILES(X86)"), env.get("PROGRAMFILES"), env.get("PROGRAMW6432"), env.get("LOCALAPPDATA")]
    out: list[str] = []
    for base in bases:
        if base:
            p = os.path.join(base, rel)
            if p not in out:
                out.append(p)
    return out


# ---------------------------- 公共 API ----------------------------
def find_browser_exe(kind: str) -> str | None:
    """定位指定浏览器（chrome / msedge）的可执行文件；没装返回 None。"""
    if kind not in BROWSER_LABELS:
        raise ValueError(f"不支持的浏览器类型: {kind!r}")
    if os.name == "nt":
        return (
            _win_registry_app_path(_WIN_EXE[kind])
            or _win_registry_client_exe(_WIN_STARTMENU_KEY[kind])
            or next((p for p in _win_candidate_paths(kind) if os.path.isfile(p)), None)
        )
    for name in _POSIX_NAMES.get(kind, ()):
        found = shutil.which(name)
        if found:
            return found
    return None


def available_browsers(prefer: tuple[str, ...] = DEFAULT_PREFER) -> list[tuple[str, str]]:
    """按优先顺序返回本机可用的 [(kind, exe), ...]。"""
    out: list[tuple[str, str]] = []
    for kind in prefer:
        exe = find_browser_exe(kind)
        if exe:
            out.append((kind, exe))
    return out


def build_launch_args(exe: str, url: str, kind: str) -> list[str]:
    """组装启动参数。Windows 上显式指定 Default 配置目录，与 Cookie 导出读的配置保持一致。"""
    args = [exe]
    if os.name == "nt":
        args.append("--profile-directory=Default")
    args.append(url)
    return args


def open_url(url: str, prefer: tuple[str, ...] = DEFAULT_PREFER) -> dict:
    """用指定浏览器（默认 Chrome → Edge）打开 url。

    返回 {"opened": True, "browser": "chrome"|"msedge"|"default", "browser_label": "...",
          "exe": "...", "fallback": bool}
    - 找到 Chrome/Edge：子进程启动，fallback=False；
    - 都没装：退回系统默认浏览器（webbrowser.open），fallback=True（界面据此提示用户）；
    - 全失败：抛 RuntimeError。
    """
    if not isinstance(url, str) or not url.lower().startswith(("http://", "https://")):
        raise ValueError("只允许打开 http/https 链接")
    notes: list[str] = []
    for kind in prefer:
        exe = find_browser_exe(kind)
        if not exe:
            notes.append(f"{BROWSER_LABELS.get(kind, kind)} 未安装")
            continue
        args = build_launch_args(exe, url, kind)
        try:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )
        except Exception as e:  # noqa: BLE001
            notes.append(f"{kind} 启动失败: {e}")
            logger.warning("启动 %s 失败: %s", exe, e)
            continue
        logger.info("已用 %s 打开链接（exe=%s pid=%s）", BROWSER_LABELS.get(kind, kind), exe, getattr(proc, "pid", "?"))
        return {
            "opened": True,
            "browser": kind,
            "browser_label": BROWSER_LABELS.get(kind, kind),
            "exe": exe,
            "fallback": False,
        }
    # 没装 Chrome / Edge：退回系统默认浏览器（不阻断流程，但明确标注 fallback）
    try:
        ok = bool(webbrowser.open(url))
    except Exception as e:  # noqa: BLE001
        notes.append(f"默认浏览器启动失败: {e}")
        ok = False
    if ok:
        logger.warning("未找到 Chrome/Edge，已改用系统默认浏览器打开（%s）", "；".join(notes) or "无候选")
        return {
            "opened": True,
            "browser": "default",
            "browser_label": "系统默认浏览器",
            "exe": "",
            "fallback": True,
        }
    raise RuntimeError("未找到可用的浏览器：" + ("；".join(notes) or "Chrome / Edge 均未安装"))
