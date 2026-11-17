<#
we-bg.ps1 —— 从 Wallpaper Engine 的创意工坊目录挑一张视频壁纸，传到面板当动态背景。

为什么绕道 VPS：面板在 Cloudflare Access 后面，本机直连会被拦到登录页；
脚本改成「scp 到 VPS，再在 VPS 上用 curl 打 127.0.0.1:8010」，这条路不需要 Access 会话。

用法：
  .stage\we-bg.ps1                       # 列出可选的视频壁纸
  .stage\we-bg.ps1 -Id 3295865544        # 上传该壁纸（超过 30MB 会拒绝并给出 ffmpeg 压缩命令）
  .stage\we-bg.ps1 -File D:\x\loop.webm  # 上传任意本地文件
  .stage\we-bg.ps1 -Name probe -Delete   # 删掉服务器上名为 probe 的动态背景
#>
param(
  [string]$Id,
  [string]$File,
  [string]$Name,
  [switch]$Delete,
  [int]$MaxMB = 30
)

$ErrorActionPreference = "Stop"
$Vps  = "root@203.0.113.10"
$Port = "2222"
$Key  = "C:\Users\Administrator\.ssh\id_ed25519"
$Root = "D:\SteamLibrary\steamapps\workshop\content\431960"

function Invoke-Remote([string]$Cmd) {
  ssh -p $Port -i $Key -o StrictHostKeyChecking=no $Vps $Cmd
}

if (-not (Test-Path $Root)) { throw "找不到创意工坊目录：$Root" }

$items = Get-ChildItem $Root -Directory | ForEach-Object {
  $v = Get-ChildItem $_.FullName -File -Recurse -Include *.mp4,*.webm -ErrorAction SilentlyContinue |
       Sort-Object Length -Descending | Select-Object -First 1
  if ($v) { [pscustomobject]@{ Id = $_.Name; File = $v.FullName; MB = [math]::Round($v.Length/1MB,1) } }
}

if ($Delete) {
  if (-not $Name) { throw "-Delete 需要 -Name <名字>" }
  Invoke-Remote "P=```$(grep -m1 '^WEB_PASSWORD=' /root/work-as-team/.env | cut -d= -f2-); C=/tmp/wbg.txt; curl -s -c `$C -o /dev/null -X POST http://127.0.0.1:8010/login -d `"password=`$P`"; curl -s -b `$C -X DELETE 'http://127.0.0.1:8010/api/config/bgv?name=$Name'"
  return
}

if (-not $File) {
  if (-not $Id) {
    "可选的视频壁纸（Id 就是创意工坊编号）："
    $items | Sort-Object MB | Format-Table Id, MB, File -AutoSize | Out-String | Write-Host
    "上传： .stage\we-bg.ps1 -Id <Id>"
    return
  }
  $hit = $items | Where-Object { $_.Id -eq $Id }
  if (-not $hit) { throw "没有这个 Id：$Id（先不带参数运行看列表）" }
  $File = $hit.File
}

if (-not (Test-Path $File)) { throw "文件不存在：$File" }
$sizeMB = [math]::Round((Get-Item $File).Length/1MB, 1)
$ext = [IO.Path]::GetExtension($File).ToLower()
if ($ext -notin @(".mp4",".webm")) { throw "只收 .mp4 / .webm，当前：$ext" }
if ($sizeMB -gt $MaxMB) {
  throw "有 $sizeMB MB，超过上限 $MaxMB MB。先压一版：`n  ffmpeg -i `"$File`" -an -vf scale=-2:1080 -t 20 -c:v libvpx-vp9 -b:v 1M -pass 1 -f webm NUL `n  ffmpeg -i `"$File`" -an -vf scale=-2:1080 -t 20 -c:v libvpx-vp9 -b:v 1M -pass 2 -f webm out.webm`n然后： .stage\we-bg.ps1 -File out.webm"
}

if (-not $Name) {
  $Name = ($ext.Trim(".") + "-" + (Get-Date -Format "MMdd-HHmm"))
}
if ($Name -notmatch "^[a-z0-9][a-z0-9-]{0,31}$") {
  throw "名字只许小写字母/数字/连字符、1-32 位，当前：$Name"
}

"上传 $([IO.Path]::GetFileName($File))（$sizeMB MB）→ 名字 $Name"
scp -P $Port -i $Key -o StrictHostKeyChecking=no $File "${Vps}:/tmp/we-bg.upload"
Invoke-Remote "P=```$(grep -m1 '^WEB_PASSWORD=' /root/work-as-team/.env | cut -d= -f2-); C=/tmp/wbg.txt; curl -s -c `$C -o /dev/null -X POST http://127.0.0.1:8010/login -d `"password=`$P`"; curl -s -b `$C -X POST --data-binary @/tmp/we-bg.upload 'http://127.0.0.1:8010/api/config/bgv?name=$Name'; echo; rm -f /tmp/we-bg.upload"
