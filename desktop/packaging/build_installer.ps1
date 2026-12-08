# 像话 XiangHua · 单文件安装包构建（瘦身安装集：环境/模型/引擎首启下载）
#
# 与 build.ps1 -Mode portable 的区别：stage 是全新干净布局——
#   * runtime 为裸 embeddable Python + 壳依赖（不含 torch/requirements，
#     否则安装包 5GB+，违背 2026-11-23「安装包只带壳与代码」定案）；
#   * conf 用相对路径（launcher.cs 与 app\shell.py 均支持），数据根
#     %LOCALAPPDATA%\XiangHua（卸载不碰用户数据）；
#   * 不触碰 build\portable（那是我本机体验/调试用的现行便携布局）。
#
# 用法：pwsh -File build_installer.ps1 [-Version "1.0.0 beta"]
# 产物：desktop\packaging\build\installer\XiangHua-<Version，空格换成连字符>-setup.exe
param(
    [string]$Version = "1.0.0 beta"
)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path          # desktop\packaging
$repo = Split-Path -Parent (Split-Path -Parent $here)           # 仓库根
$csc  = "C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
$iscc = "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
foreach ($tool in $csc, $iscc) {
    if (-not (Test-Path $tool)) { throw "未找到 $tool" }
}
$uv = (Get-Command uv -ErrorAction SilentlyContinue).Source
if (-not $uv) { $uv = Join-Path $repo "desktop\packaging\build\portable\runtime\uv.exe" }
if (-not ($uv -and (Test-Path $uv))) { throw "未找到 uv.exe（PATH 或便携 runtime 内）" }

$stage = Join-Path $here "build\installer\stage"
if (Test-Path $stage) { Remove-Item -Recurse -Force $stage }
New-Item -ItemType Directory -Force $stage | Out-Null
Write-Host "[installer] stage: $stage"

# ---- 1) 启动桩（重新编译：相对路径解析已进 launcher.cs） ----
& $csc /nologo /target:winexe /out:"$stage\XiangHua.exe" (Join-Path $here "launcher.cs")
if ($LASTEXITCODE -ne 0) { throw "XiangHua.exe 编译失败" }

# ---- 2) app 代码（仓库最新；robocopy 排除缓存） ----
$app = Join-Path $stage "app"
New-Item -ItemType Directory -Force $app | Out-Null
foreach ($name in "backend", "scripts", "assets", "patches", "tools") {
    robocopy (Join-Path $repo $name) (Join-Path $app $name) /E /XD __pycache__ .pytest_cache /NFL /NDL /NJH /NJS | Out-Null
    if ($LASTEXITCODE -ge 8) { throw "robocopy 失败：$name（rc=$LASTEXITCODE）" }
}
New-Item -ItemType Directory -Force (Join-Path $app "frontend") | Out-Null
robocopy (Join-Path $repo "frontend\dist") (Join-Path $app "frontend\dist") /E /NFL /NDL /NJH /NJS | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy 失败：frontend\dist" }
# 瘦壳入口（2026-11-30 切换）：shell.py + bootstrap 三件套与壳同落 app\，conf script 指它
# （旧内嵌向导壳 app_launcher_v2.py 已退役（源文件不入库），不再进 stage）
foreach ($mod in "bootstrap_config.py", "bootstrap_assets.py", "bootstrap_app.py", "shell.py") {
    Copy-Item (Join-Path $repo "desktop\shell\$mod") (Join-Path $app $mod)
}
robocopy (Join-Path $repo "desktop\preview\_vendor") (Join-Path $app "_vendor") /E /XD __pycache__ /NFL /NDL /NJH /NJS | Out-Null
if ($LASTEXITCODE -ge 8) { throw "robocopy 失败：_vendor" }
# wheelhouse：无 cp310-win wheel 的引擎依赖（B6），bootstrap 装完 requirements 后本地安装；
# 放 app\wheelhouse（conf workdir=app 指向 app\，且 ISS 的 app\* 递归映射自动携带）
New-Item -ItemType Directory -Force (Join-Path $app "wheelhouse") | Out-Null
Copy-Item (Join-Path $repo "desktop\shell\wheelhouse\*.whl") (Join-Path $app "wheelhouse") -Force
Copy-Item (Join-Path $repo "requirements.txt") $app
Copy-Item (Join-Path $repo "pyproject.toml") $app

# ---- 3) runtime：裸 embeddable Python + 壳依赖（不带 torch/requirements） ----
$embed = Join-Path $here "stage_dl\python-3.10.11-embed-amd64.zip"
if (-not (Test-Path $embed)) { throw "缺 $embed（build.ps1 首次构建会下载）" }
Expand-Archive $embed "$stage\runtime" -Force
(Get-Content "$stage\runtime\python310._pth") -replace '#import site', 'import site' |
    Set-Content "$stage\runtime\python310._pth" -Encoding ascii
New-Item -ItemType Directory -Force "$stage\runtime\Lib\site-packages" | Out-Null
$rtpy = Join-Path $stage "runtime\python.exe"
& $uv pip install --python $rtpy --no-deps pywebview | Out-Null
if ($LASTEXITCODE -ne 0) { throw "pywebview 安装失败" }
# 壳的 fastapi/uvicorn 装独立 shell_libs（--target），与 site-packages 完全隔离：
# 壳进程会加载 pydantic_core 的 .pyd（Windows 锁死已加载 DLL），若与后端共用
# site-packages，首启 requirements 安装任何版本变动都会 os error 5 → 包体损坏
# （UX e2e 实测 B3；版本对齐方案不可靠——传递依赖枚举不完）。隔离后互不相干。
$shellLibs = Join-Path $stage "shell_libs"
& $uv pip install --python $rtpy --target "$shellLibs" fastapi uvicorn | Out-Null
if ($LASTEXITCODE -ne 0) { throw "shell_libs 安装失败" }
& $uv pip install --python $rtpy pythonnet bottle waitress clr-loader typing_extensions certifi uv | Out-Null
if ($LASTEXITCODE -ne 0) { throw "壳依赖安装失败" }

# ---- 4) conf：相对路径 + 数据根与引擎仓（安装到任意目录都成立） ----
@"
# 像话安装版：路径相对 <root>（启动桩与 app\shell.py 均解析相对值）；
# 数据根 = %LOCALAPPDATA%\XiangHua（引擎/模型/用户数据，卸载不触碰）
python=runtime\pythonw.exe
script=app\shell.py
workdir=app
home=%LOCALAPPDATA%\XiangHua
engine_repo=Piyuanc/XiangHua-Engine
"@ | Set-Content -Encoding utf8 (Join-Path $stage "xianghua.conf")

# ---- 5) 打安装包 ----
$iss = Join-Path $here "installer.iss"
& $iscc /DStage="$stage" "/DVersion=$Version" $iss
if ($LASTEXITCODE -ne 0) { throw "ISCC 打包失败" }

$slug = ($Version -replace '\s+', '-')                        # 文件名不带空格：1.0.0 beta → 1.0.0-beta
$setup = Join-Path $here "build\installer\XiangHua-$slug-setup.exe"
$size = "{0:N1} MB" -f ((Get-Item $setup).Length / 1MB)
Write-Host "[installer] 完成：$setup（$size）"
Write-Host "[installer] 正式分发前签名：pwsh -File sign.ps1 -Files `"$setup`""
