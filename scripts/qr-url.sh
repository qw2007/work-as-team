#!/usr/bin/env bash
# 取扫码用的地址 / 二维码。
#
# 为什么要有这个脚本：NapCat 一掉登录态就只能扫码，而拿到那张码有三条路，
# 每条都有个坑——`docker cp` 常常拿到上一张（文件还没写出）、WebUI 要开隧道、
# 日志里那行 `二维码解码URL` 被后面几十行刷掉。这里把三条合成一条命令。
#
# 用法：
#   scripts/qr-url.sh              # 只打印最近一次的解码地址（可能已过期）
#   scripts/qr-url.sh --png        # 把容器里那张 png 拷到 ./qr.png（用 mtime 验新鲜度）
#   scripts/qr-url.sh --fresh      # 先重启 napcat 再取（固定等 20 秒）
#   scripts/qr-url.sh --refresh    # 重启 → **等到新码真的写出来** → 打印地址并拷 png
#
# 为什么还要 --refresh：`--fresh` 那 20 秒是猜的。机器忙的时候新码要 25–30 秒才落盘，
# 早一秒拷到的就是上一张——扫不动的原因常常是这张图，不是码本身。
# `--refresh` 盯的是容器里 qrcode.png 的 mtime 变没变，最多等 60 秒。
#
# 退出码：0 取到了；1 没取到（napcat 没在跑/日志里没有二维码那行/新码没等出来）。
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
CONTAINER="${QR_CONTAINER:-work-as-team-napcat-1}"
QR_PATH="/app/napcat/cache/qrcode.png"
FRESH=0
PNG=0
REFRESH=0
for arg in "$@"; do
    case "$arg" in
        --fresh) FRESH=1 ;;
        --refresh) FRESH=1 ; REFRESH=1 ; PNG=1 ;;
        --png) PNG=1 ;;
        -h|--help) sed -n '2,17p' "$0"; exit 0 ;;
        *) echo "不认识的参数：$arg" >&2; exit 2 ;;
    esac
done

cd "$REPO" || exit 1

# 容器里那张码的生成时间（秒）。容器没在跑时返回空。
qr_mtime() {
    docker exec "$CONTAINER" ls -l --time-style=+%s "$QR_PATH" 2>/dev/null | awk '{print $6}'
}

# 只认「mtime 变了」这件事：日志里有地址不代表图已经写好。
wait_new_qr() {  # $1 = 重启前的 mtime（空=之前没有图）
    local old="$1" cur
    for _ in $(seq 1 30); do
        sleep 2
        cur=$(qr_mtime)
        if [ -n "$cur" ] && [ "$cur" != "$old" ]; then
            echo "$cur"
            return 0
        fi
    done
    return 1
}

old_mtime=""
if [ "$FRESH" = "1" ]; then
    old_mtime=$(qr_mtime)
    echo "重启 napcat 取新码……（旧图 mtime=${old_mtime:-无}）" >&2
    docker compose restart napcat >/dev/null 2>&1 || { echo "重启失败" >&2; exit 1; }
    if [ "$REFRESH" = "1" ]; then
        if ! new_mtime=$(wait_new_qr "$old_mtime"); then
            echo "等了 60 秒也没等到新码落盘。看一眼它到底在干什么：" >&2
            echo "  docker compose logs --since 5m napcat | tail -30" >&2
            exit 1
        fi
        echo "新码已落盘（mtime=$new_mtime）" >&2
    else
        sleep 20
    fi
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
    docker cp "$CONTAINER:$QR_PATH" ./qr.png >/dev/null 2>&1 || {
        echo "容器里没有 qrcode.png（还没出码？）" >&2; exit 1; }
    # 判新鲜度：容器里的 mtime 才是这张码的出生时间，宿主上的文件是拷贝时间。
    stamp=$(docker exec "$CONTAINER" \
            ls -l --time-style=+%H:%M:%S "$QR_PATH" 2>/dev/null | awk '{print $6}')
    echo "已拷到 $(pwd)/qr.png（容器内生成于 ${stamp:-?}，超过 2 分钟基本扫不动）" >&2
fi
