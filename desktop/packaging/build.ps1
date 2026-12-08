# 像话 XiangHua · 封装构建脚本（证书封装前准备，见评估文档 §10-§11）
#
# 用法：
#   pwsh -File build.ps1                     # dev 模式：编译可签名 XiangHua.exe + 指向仓库的 conf
#   pwsh -File build.ps1 -Mode portable      # 便携布局：另产出 app\ 代码目录（runtime 复制需 -Runtime CopyVenv）
#   pwsh -File build.ps1 -Sign               # 构建后自动调用 sign.ps1（无证书则自签测试跑流水线）
#
# 产物：desktop\packaging\build\<mode>\{XiangHua.exe, xianghua.conf[, app\...]}
param(
    [ValidateSet("dev", "portable")]
    [string]$Mode = "dev",
    [ValidateSet("None", "CopyVenv")]
    [string]$Runtime = "None",
    [switch]$Sign
)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path          # desktop\packaging
$repo = Split-Path -Parent (Split-Path -Parent $here)           # 仓库根
$csc  = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
if (-not (Test-Path $csc)) { throw "未找到 csc.exe（.NET Framework 4 编译器）" }

$out = Join-Path $here "build\$Mode"
New-Item -ItemType Directory -Force $out | Out-Null

# ---- 1) 可签名启动桩 XiangHua.exe ----
& $csc /nologo /target:winexe /out:"$out\XiangHua.exe" (Join-Path $here "launcher.cs")
if ($LASTEXITCODE -ne 0) { throw "XiangHua.exe 编译失败" }
Write-Host "[build] $out\XiangHua.exe"

# ---- 2) 启动桩配置（dev：指向仓库；portable：按布局约定缺省） ----
if ($Mode -eq "dev") {
    $pythonw = Join-Path $repo ".venv\Scripts\pythonw.exe"
    $script  = Join-Path $repo "desktop\shell\shell.py"
    if (-not (Test-Path $pythonw)) { throw "缺 $pythonw" }
    @"
# 像话启动桩配置（dev）：python= 解释器 / script= 壳编排脚本 / workdir= 后端工作目录
# home= 留空 = 数据根保持仓库布局（与 launcher.cs 的 LOCALAPPDATA 缺省区分）
python=$pythonw
script=$script
workdir=$repo
home=
"@ | Set-Content -Encoding utf8 (Join-Path $out "xianghua.conf")
    Write-Host "[build] conf -> 仓库 dev 模式（A1 落地前，数据仍在仓库布局内）"
}

# ---- 3) portable：瘦身布局（2026-11-23 用户拍板：环境/资产首启下载，不随包） ----
#   程序目录 = XiangHua.exe + conf(home=<stage>\data) + app\(代码 + _vendor) + runtime\(裸 Python + 壳依赖 + uv)
#   首启引导 = app\shell.py 瘦壳（bootstrap 迷你后端 + Vue 引导页）；旧内嵌向导壳已退役
#   （旧壳 app_launcher_v2.py 已退役、源文件不入库，见 docs/DESKTOP_SHELL_THIN_PLAN.md §4 步骤 7）
if ($Mode -eq "portable") {
    $app = Join-Path $out "app"
    New-Item -ItemType Directory -Force $app, "$out\data", "$out\runtime" | Out-Null
    foreach ($name in "backend", "scripts", "assets", "patches", "tools") {
        Copy-Item -Recurse -Force (Join-Path $repo $name) (Join-Path $app $name)
    }
    New-Item -ItemType Directory -Force (Join-Path $app "frontend") | Out-Null
    Copy-Item -Recurse -Force (Join-Path $repo "frontend\dist") (Join-Path $app "frontend\dist")
    # 瘦壳入口（2026-11-30 切换）：shell.py + bootstrap 三件套与壳同落 app\，conf script 指它
    foreach ($mod in "bootstrap_config.py", "bootstrap_assets.py", "bootstrap_app.py", "shell.py") {
        Copy-Item (Join-Path $repo "desktop\shell\$mod") (Join-Path $app $mod)
    }
    Copy-Item -Recurse -Force (Join-Path $repo "desktop\preview\_vendor") (Join-Path $app "_vendor")
    Copy-Item (Join-Path $repo "requirements.txt") $app
    Copy-Item (Join-Path $repo "pyproject.toml") $app

    # runtime：裸 embeddable Python（首次构建时下载到 stage_dl\）+ 壳依赖 + uv（PyPI）
    $embed = Join-Path $here "stage_dl\python-3.10.11-embed-amd64.zip"
    if (-not (Test-Path $embed)) {
        Invoke-WebRequest 'https://www.python.org/ftp/python/3.10.11/python-3.10.11-embed-amd64.zip' -OutFile $embed
    }
    Expand-Archive $embed "$out\runtime" -Force
    (Get-Content "$out\runtime\python310._pth") -replace '#import site', 'import site' |
        Set-Content "$out\runtime\python310._pth" -Encoding ascii
    New-Item -ItemType Directory -Force "$out\runtime\Lib\site-packages" | Out-Null
    $rtpy = Join-Path $out "runtime\python.exe"
    uv pip install --python $rtpy --no-deps pywebview | Out-Null
    # 壳 fastapi/uvicorn 隔离进 shell_libs（原因见 build_installer.ps1 同段注释，e2e 实测 B3）
    uv pip install --python $rtpy --target (Join-Path $out "shell_libs") fastapi uvicorn | Out-Null
    uv pip install --python $rtpy pythonnet bottle waitress clr-loader typing_extensions certifi uv | Out-Null

    @"
# 像话便携版：数据根 = 便携目录 data\（引擎/模型/用户数据，A1 已支持）
python=$out\runtime\pythonw.exe
script=$out\app\shell.py
workdir=$out\app
home=$out\data
"@ | Set-Content -Encoding utf8 (Join-Path $out "xianghua.conf")
    Write-Host "[build] portable 瘦身布局完成；引擎校验 junction/首启下载见评估文档 §10"
}

# ---- 4) 可选：直接进签名流水线 ----
if ($Sign) {
    & (Join-Path $here "sign.ps1") -Dir $out -SelfTest
}

Write-Host "[build] 完成。签名：pwsh -File sign.ps1 -Dir $out -SelfTest（测试）/ 配置 XIANGHUA_SIGN_PFX 后（正式）"
