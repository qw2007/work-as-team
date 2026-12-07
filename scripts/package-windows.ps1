# 打包前校验：images.lock.json 里每个 bundled 服务都必须钉到 sha256。
# 缺一个就退出 2 并列出缺项——不允许"先打包、以后再补"（见 work-as-team-plan-design/docs/plan-desktop-package.md §2 R1/R3）。
# 全部齐了才写 dist/manifest.json（版本三轴 + 每个镜像的 digest + 锁文件自身 sha256）。
#
# 用法：pwsh -File scripts/package-windows.ps1 [-OutDir dist]
param([string]$OutDir = "dist")

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$lockPath = Join-Path $root "packaging/images.lock.json"
$verPath = Join-Path $root "packaging/version.json"

if (-not (Test-Path $lockPath)) { Write-Error "缺少 $lockPath"; exit 2 }
if (-not (Test-Path $verPath)) { Write-Error "缺少 $verPath"; exit 2 }

$lock = Get-Content $lockPath -Raw | ConvertFrom-Json
$ver = Get-Content $verPath -Raw | ConvertFrom-Json

$missing = @()
foreach ($p in $lock.bundled.PSObject.Properties) {
    if (-not $p.Value -or $p.Value -notmatch '@sha256:') { $missing += $p.Name }
}
if ($missing.Count -gt 0) {
    Write-Host "拒绝打包：以下 bundled 服务未钉 digest：" -ForegroundColor Red
    $missing | ForEach-Object { Write-Host "  - $_" }
    Write-Host "先把 images.lock.json 里对应项改成 repo:tag@sha256:..." -ForegroundColor Yellow
    exit 2
}

$app = (& git -C $root describe --tags --always 2>$null)
if (-not $app) { $app = "unknown" }
$lockSha = (Get-FileHash $lockPath -Algorithm SHA256).Hash.ToLower()

$manifest = [ordered]@{
    packaging          = $ver.packaging
    app                = $app
    min_app            = $ver.min_app
    min_compose_schema = $ver.min_compose_schema
    images_lock_sha256 = $lockSha
    bundled            = $lock.bundled
    fetched            = $lock.fetched
    built_at           = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ssK")
}

New-Item -ItemType Directory -Force -Path (Join-Path $root $OutDir) | Out-Null
$outPath = Join-Path $root "$OutDir/manifest.json"
$manifest | ConvertTo-Json -Depth 6 | Set-Content -Path $outPath -Encoding UTF8
Write-Host "OK  $outPath" -ForegroundColor Green
Write-Host ("    packaging={0}  app={1}  lock={2}" -f $ver.packaging, $app, $lockSha.Substring(0, 12))
