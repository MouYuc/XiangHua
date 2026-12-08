# 像话 XiangHua · 代码签名脚本（证书封装前准备的执行端）
#
# 正式签名（买证书后）：
#   $env:XIANGHUA_SIGN_PFX = "D:\certs\xianghua.pfx"      # 证书文件（不要入库）
#   $env:XIANGHUA_SIGN_PASS = "<pfx 密码>"                # 密码走环境变量，不落盘
#   pwsh -File sign.ps1 -Dir .\build\dev
# 流水线自测（无证书时）：
#   pwsh -File sign.ps1 -Dir .\build\dev -SelfTest        # 自签测试证书，验证工具链，不代表能过 SmartScreen
param(
    [string]$Dir,
    [string[]]$Files,
    [string]$Pfx = $env:XIANGHUA_SIGN_PFX,
    [string]$Password = $env:XIANGHUA_SIGN_PASS,
    [string]$TsaUrl = "http://timestamp.digicert.com",
    [switch]$SelfTest
)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path

# ---- signtool 定位（Windows SDK） ----
$signtool = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\bin" -Recurse -Filter signtool.exe -ErrorAction SilentlyContinue |
    Where-Object { $_.FullName -match '\\bin\\(\d+\.\d+\.\d+\.\d+)\\x64\\signtool\.exe$' } |
    Sort-Object { [version]($_.FullName -replace '^.*\\bin\\', '' -replace '\\x64\\signtool\.exe$', '') } -Descending |
    Select-Object -First 1 -ExpandProperty FullName
if (-not $signtool) { $signtool = "C:\Program Files (x86)\Windows Kits\10\App Certification Kit\signtool.exe" }
if (-not (Test-Path $signtool)) { throw "未找到 signtool.exe（Windows SDK）" }

# ---- 目标文件：exe/dll（目录模式递归） ----
$targets = @()
if ($Files) { $targets += $Files }
if ($Dir) {
    $targets += Get-ChildItem $Dir -Recurse -Include *.exe, *.dll -File | Select-Object -ExpandProperty FullName
}
$targets = $targets | Sort-Object -Unique
if (-not $targets) { throw "没有可签名的 exe/dll（检查 -Dir / -Files）" }

# ---- 证书来源：自签测试 or 正式 PFX ----
$storeSign = @()
if ($SelfTest -and -not $Pfx) {
    $cn = "CN=XiangHua Dev Signing (TEST)"
    $cert = Get-ChildItem Cert:\CurrentUser\My -ErrorAction SilentlyContinue |
        Where-Object { $_.Subject -eq $cn } | Sort-Object NotAfter -Descending | Select-Object -First 1
    if (-not $cert) {
        $cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject $cn `
            -CertStoreLocation Cert:\CurrentUser\My -NotAfter (Get-Date).AddYears(3)
        Write-Host "[sign] 已创建自签测试证书 $($cert.Thumbprint)（仅流水线验证用）"
    }
    $storeSign = @("/sha1", $cert.Thumbprint)
    Write-Warning "自签测试证书：仅验证签名流水线，不解决 SmartScreen/杀软，分发前必须换正式证书。"
}
elseif ($Pfx) {
    if (-not $Password) { throw "配置了 XIANGHUA_SIGN_PFX 但缺 XIANGHUA_SIGN_PASS" }
    if (-not (Test-Path $Pfx)) { throw "PFX 不存在：$Pfx" }
    $storeSign = @("/f", $Pfx, "/p", $Password)
}
else {
    throw "未提供证书：正式用 XIANGHUA_SIGN_PFX/PASS，流水线验证加 -SelfTest"
}

# ---- 签名（SHA256 + RFC3161 时间戳）+ 逐文件验证 ----
foreach ($file in $targets) {
    & $signtool sign /fd SHA256 /td SHA256 /tr $TsaUrl @storeSign $file
    if ($LASTEXITCODE -ne 0) { throw "签名失败：$file" }
    if ($SelfTest -and -not $Pfx) {
        # 自签根不受信任是预期：只验证签名与时间戳确实落上了
        $sig = Get-AuthenticodeSignature $file
        if (-not $sig.SignerCertificate) { throw "签名缺失：$file" }
        Write-Host ("[sign] OK(测试)  {0}  签名者={1}  时间戳={2}" -f $file, $sig.SignerCertificate.Subject, ($sig.TimeStamperCertificate -ne $null))
    }
    else {
        & $signtool verify /pa /all $file
        if ($LASTEXITCODE -ne 0) { throw "签名验证失败：$file" }
        Write-Host "[sign] OK  $file"
    }
}
Write-Host "[sign] 全部完成（$($targets.Count) 个文件，时间戳 $TsaUrl）"
