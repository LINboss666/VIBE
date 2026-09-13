# -*- mode: python ; coding: utf-8 -*-
"""VIBE 凑单助手后端 exe 打包配置

打包入口：backend/launcher.py（uvicorn 服务 + 自动打开浏览器）
- 前端构建产物 dist/ 打包进解压目录（只读）
- Playwright 驱动随包；浏览器二进制由组装脚本单独复制到发布目录 browsers/
- 可写数据（data/ logs/ cookies.json）位于 exe 同目录，由 backend/paths.py 定位
"""
import os

ROOT = os.path.dirname(os.path.abspath(SPEC))

datas = []
binaries = []
hiddenimports = []

# 前端构建产物（进入 _internal/dist，后端 paths.DIST_DIR 读取）
datas += [(os.path.join(ROOT, "dist"), "dist")]

# Playwright 驱动（node.exe + 包数据），collect_all 保证运行时可定位
from PyInstaller.utils.hooks import collect_all  # noqa: E402

tmp_ret = collect_all("playwright")
datas += tmp_ret[0]
binaries += tmp_ret[1]
hiddenimports += tmp_ret[2]

a = Analysis(
    [os.path.join(ROOT, "backend", "launcher.py")],
    pathex=[ROOT],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="LCSC-Coupon-Helper",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="LCSC-Coupon-Helper",
)
