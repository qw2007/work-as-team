#!/usr/bin/env bash
# 记忆回传：把她「学到的」运行时记忆从 VPS 抓回本机存档，或把存档推回去。
#
# 为什么要有这个脚本：`brain/memory/*.md` 与 `brain/persona/appraisal.md` 是**机器状态**
# （好感、上次聊到哪、人物档案），2026-10-31 起按规矩不入库。不入库的代价是它们只活在一个地方——
# VPS 的磁盘上。而 2026-10-30 的教训是：一次 `git rm` 就能把它们连磁盘一起抹掉，
# 插件随即静默地把所有人当「第一次见」。所以需要一条「随时能存一份、也随时能推回去」的路。
#
# 用法（在本机仓库根跑；文件是 scp 走的，不需要 rsync）：
#   scripts/pull-brain-memory.sh                    # 抓一份快照到 _audit/memory/<时间戳>/
#   scripts/pull-brain-memory.sh --list             # 看本机有哪些快照
#   scripts/pull-brain-memory.sh --restore          # 把最新一份快照推回 VPS
#   scripts/pull-brain-memory.sh --restore <目录>   # 推指定快照回去
#
# 主机与钥匙：`WAT_HOST`（默认读 `.stage/vps-host.txt`，没有就问）、
# `WAT_KEY`（默认 `.ssh/vps3_ed25519`）、`WAT_KNOWN_HOSTS`（默认 `.ssh/known_hosts.vps2`）。
# 为什么会变：这台机器是**非弹性公网 IP**，停机再开就换地址（已经换过六次）。
#
# 退出码：0 成；1 参数/环境不对；2 远端不通（多半是 IP 又变了）。
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
KEY="${WAT_KEY:-$REPO/.ssh/vps3_ed25519}"
KNOWN="${WAT_KNOWN_HOSTS:-$REPO/.ssh/known_hosts.vps2}"
ARCHIVE="${WAT_MEMORY_DIR:-$REPO/_audit/memory}"
REMOTE_DIR="/root/work-as-team/brain"

host() {
    if [ -n "${WAT_HOST:-}" ]; then
        echo "$WAT_HOST"
    elif [ -f "$REPO/.stage/vps-host.txt" ]; then
        tr -d '[:space:]' < "$REPO/.stage/vps-host.txt"
    else
        echo "没有主机地址：设 WAT_HOST=root@1.2.3.4，或写进 .stage/vps-host.txt" >&2
        exit 1
    fi
}

SSH_OPTS=(-i "$KEY" -o "UserKnownHostsFile=$KNOWN" -o StrictHostKeyChecking=no -o ConnectTimeout=15)

case "${1:-}" in
--list)
    ls -1 "$ARCHIVE" 2>/dev/null || echo "（还没有快照：先跑一次不带参数的）"
    exit 0
    ;;
--restore)
    src="${2:-}"
    if [ -z "$src" ]; then
        src="$(ls -1d "$ARCHIVE"/*/ 2>/dev/null | sort | tail -1)"
        [ -n "$src" ] || { echo "没有快照可推回去" >&2; exit 1; }
    fi
    src="${src%/}"
    [ -d "$src" ] || { echo "不是目录：$src" >&2; exit 1; }
    H="$(host)"
    echo "推回 $src → $H:$REMOTE_DIR"
    # 只推运行时记忆，别把本地仓库里的 knowledge/AGENTS.md 也覆盖上去：
    # 那两个是「人维护、带出处」的，归 git 管（分工见 brain/knowledge/index.md）。
    for part in memory persona; do
        [ -d "$src/$part" ] || continue
        scp -q -r "${SSH_OPTS[@]}" "$src/$part" "$H:$REMOTE_DIR/"
    done
    # 属主必须是容器里的 uid 10001，否则插件写不进去（2026-10-30 踩过，报 Permission denied）。
    ssh "${SSH_OPTS[@]}" "$H" "chown -R 10001:10001 $REMOTE_DIR/memory $REMOTE_DIR/persona"
    ssh "${SSH_OPTS[@]}" "$H" "cd /root/work-as-team && docker compose --profile bot restart brain >/dev/null && echo 重启完成"
    exit 0
    ;;
"") ;;
*)
    echo "不认识的参数：$1（看脚本头部用法）" >&2
    exit 1
    ;;
esac

H="$(host)"
DST="$ARCHIVE/$(date +%Y%m%d-%H%M)"
mkdir -p "$DST"
for part in memory persona; do
    if ! scp -q -r "${SSH_OPTS[@]}" "$H:$REMOTE_DIR/$part" "$DST/"; then
        echo "拉 $part 失败——先确认 IP（它换过六次）和 SSH 钥匙：ssh -i $KEY $H echo ok" >&2
        exit 2
    fi
done
# 快照里不带 inbox：那是收件箱，可能是几十 MB 的图与文档，存档没意义。
rm -rf "$DST/inbox" 2>/dev/null || true
echo "已存到 $DST"
find "$DST" -name '*.md' | sed "s|$DST/||" | sort | sed 's/^/  /'
