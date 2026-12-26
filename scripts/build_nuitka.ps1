# 用 Nuitka 编译打包为独立 exe（替代 PyInstaller，增强反编译难度）
# 用法：powershell -ExecutionPolicy Bypass -File scripts/build_nuitka.ps1
# 可选加壳：加 -WithVMP 后对 exe 额外执行 VMProtect 保护
#   powershell -ExecutionPolicy Bypass -File scripts/build_nuitka.ps1 -WithVMP -VMProtectConPath "D:\VMProtect\VMProtect_Con.exe"
param(
    [switch]$WithVMP,
    [string]$VMProtectConPath = ""
)
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

# 隔离构建：清空 PYTHONPATH，避免继承外部环境注入的 sitecustomize/shim
#（否则 Nuitka 会追踪到无关模块并崩溃）
$env:PYTHONPATH = ""

$rel = "release\LCSC-Coupon-Helper"
$pw = "$env:LOCALAPPDATA\ms-playwright"

# 1) 定位 MinGW-w64 的 gcc（Nuitka 编译器），并加入 PATH
$gccBin = ""
$whereGcc = Get-Command gcc -ErrorAction SilentlyContinue
if ($whereGcc) { $gccBin = Split-Path $whereGcc.Source }
if (-not $gccBin) {
    $mingwCandidates = @(
        "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\BrechtSanders.WinLibs.POSIX.UCRT_Microsoft.Winget.Source_8wekyb3d8bbwe\mingw64\bin",
        "C:\Program Files\WinLibs\mingw64\bin",
        "C:\Program Files (x86)\WinLibs\mingw64\bin",
        "$env:LOCALAPPDATA\Programs\WinLibs\mingw64\bin",
        "D:\mingw64\bin"
    )
    foreach ($c in $mingwCandidates) {
        if (Test-Path "$c\gcc.exe") { $gccBin = $c; break }
    }
    # 兜底：在 WinGet 包目录按通配符找（版本哈希可能不同）
    if (-not $gccBin) {
        $found = Get-ChildItem "$env:LOCALAPPDATA\Microsoft\WinGet\Packages" -Directory -Filter "BrechtSanders.WinLibs*" -ErrorAction SilentlyContinue |
            ForEach-Object { Join-Path $_.FullName "mingw64\bin\gcc.exe" } |
            Where-Object { Test-Path $_ } | Select-Object -First 1
        if ($found) { $gccBin = Split-Path $found }
    }
}
if (-not $gccBin) { throw "未找到 gcc（MinGW-w64）。请先安装编译器（如 winget install BrechtSanders.WinLibs.POSIX.UCRT）。" }
$env:PATH = "$gccBin;$env:PATH"
Write-Host "[Nuitka] 编译器: $gccBin"

# 2) Nuitka 编译（standalone：exe + 依赖 DLL + 包数据）
Write-Host "[1/4] Nuitka 编译 ..."
& ".venv\Scripts\python.exe" -m nuitka --standalone --mingw64 `
    --assume-yes-for-downloads `
    --output-dir="build\nuitka" `
    --output-filename="LCSC-Coupon-Helper.exe" `
    --windows-console-mode=force `
    --include-package=backend `
    --include-package-data=playwright `
    --include-package=uvicorn `
    --include-package=fastapi `
    --include-package=starlette `
    --include-package=pydantic `
    --include-package=pydantic_core `
    --include-package=websockets `
    --include-package=anyio `
    --nofollow-import-to=PyInstaller `
    --nofollow-import-to=playwright._impl.__pyinstaller `
    --include-data-dir="dist=dist" `
    "backend\launcher.py"
if ($LASTEXITCODE -ne 0) { throw "Nuitka 编译失败" }

# 3) 定位 Nuitka 产物目录（launcher.dist / LCSC-Coupon-Helper.dist）
$distDir = Get-ChildItem "build\nuitka" -Directory | Where-Object { $_.Name -like "*.dist" } | Select-Object -First 1
if (-not $distDir) { throw "未找到 Nuitka 产物目录（*.dist）" }
$nuitkaDist = $distDir.FullName
Write-Host "[Nuitka] 产物目录: $nuitkaDist"

# 4) 组装发布目录（复用 release\LCSC-Coupon-Helper 布局）
Write-Host "[2/4] 组装发布目录 ..."
if (Test-Path $rel) { Remove-Item $rel -Recurse -Force }
New-Item -ItemType Directory -Force -Path $rel | Out-Null
Copy-Item "$nuitkaDist\*" "$rel\" -Recurse -Force

Write-Host "[3/4] 复制 Playwright 浏览器内核 + 预置数据 ..."
New-Item -ItemType Directory -Force -Path "$rel\browsers", "$rel\data" | Out-Null
# 完整 Chromium（爬虫用 headless=False + --headless=new 规避 WAF 的 UA 指纹）
Copy-Item "$pw\chromium-1148" "$rel\browsers\" -Recurse -Force
# 无头壳（cookies 导出/登录态验证等 headless=True 场景）
Copy-Item "$pw\chromium_headless_shell-1148" "$rel\browsers\" -Recurse -Force
Copy-Item "$pw\ffmpeg-1010" "$rel\browsers\" -Recurse -Force
Copy-Item "backend\data\pick_cache.json", "backend\data\brand_analysis.json", `
    "backend\data\brand_types.json", "backend\data\pick_config.json" "$rel\data\" -Force
Copy-Item "release_tpl\*" "$rel\" -Force

Write-Host "[4/4] 清理运行时残留 ..."
Remove-Item "$rel\logs" -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item "$rel\debug.log" -Force -ErrorAction SilentlyContinue

if ($WithVMP) {
    Write-Host "[5/5] VMProtect 加壳 ..."
    $protectArgs = @("-ExecutionPolicy", "Bypass", "-File", (Join-Path $PSScriptRoot "protect_vmp.ps1"))
    if ($VMProtectConPath) { $protectArgs += @("-VMProtectConPath", $VMProtectConPath) }
    & powershell @protectArgs
    if ($LASTEXITCODE -ne 0) { throw "VMProtect 加壳失败" }
}

Write-Host "Done: $rel"
