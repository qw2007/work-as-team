#!/usr/bin/env bash
# 取扫码用的地址 / 二维码。
#
# 为什么要有这个脚本：NapCat 一掉登录态就只能扫码，而拿到那张码有三条路，
# 每条都有个坑——`docker cp` 常常拿到上一张（文件还没写出）、WebUI 要开隧道、
# 日志里那行 `二维码解码URL` 被后面几十行刷掉。这里把三条合成一条命令。
#
# 用法：
#   scripts/qr-url.sh            # 只打印最近一次的解码地址（可能已过期）
#   scripts/qr-url.sh --fresh    # 先重启 napcat 再取：**扫码要新码就用这个**
#   scripts/qr-url.sh --png      # 把容器里那张 png 拷到 ./qr.png（用 mtime 验新鲜度）
#
# 退出码：0 取到了；1 没取到（napcat 没在跑/日志里没有二维码那行）。
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
FRESH=0
PNG=0
for arg in "$@"; do
    case "$arg" in
        --fresh) FRESH=1 ;;
        --png) PNG=1 ;;
        -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
        *) echo "不认识的参数：$arg" >&2; exit 2 ;;
    esac
done

cd "$REPO" || exit 1

if [ "$FRESH" = "1" ]; then
    echo "重启 napcat 取新码……" >&2
    docker compose restart napcat >/dev/null 2>&1 || { echo "重启失败" >&2; exit 1; }
    sleep 20
fi

url=$(docker compose logs --since 30m napcat 2>/dev/null \
      | grep -oE 'https://txz\.qq\.com/p\?[^ ]+' | tail -1)
if [ -z "$url" ]; then
    echo "没在 napcat 日志里找到二维码地址。看看它是不是还在登录态：" >&2
    echo "  docker compose logs --since 5m napcat | tail -20" >&2
    exit 1
fi

echo "$url"
echo >&2

if [ "$PNG" = "1" ]; then
    docker cp work-as-team-napcat-1:/app/napcat/cache/qrcode.png ./qr.png >/dev/null 2>&1 || {
        echo "容器里没有 qrcode.png（还没出码？）" >&2; exit 1; }
    # 判新鲜度：容器里的 mtime 才是这张码的出生时间，宿主上的文件是拷贝时间。
    stamp=$(docker exec work-as-team-napcat-1 \
            ls -l --time-style=+%H:%M:%S /app/napcat/cache/qrcode.png 2>/dev/null | awk '{print $6}')
    echo "已拷到 $(pwd)/qr.png（容器内生成于 ${stamp:-?}，超过 2 分钟基本扫不动）" >&2
fi
