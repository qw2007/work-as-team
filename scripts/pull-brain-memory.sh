#!/usr/bin/env bash
# 记忆回传：把她「学到的」运行时记忆从 VPS 抓回本机存档，或把存档推回去。
#
# 为什么要有这个脚本：`brain/memory/*.md` 与 `brain/persona/appraisal*.md` 是**机器状态**
# （好感、上次聊到哪、人物档案、案例），按规矩不入库。不入库的代价是它们只活在一个地方——
# VPS 的磁盘上。而 2026-10-30 的教训是：一次 `git rm` 就能把它们连磁盘一起抹掉，
# 插件随即静默地把所有人当「第一次见」。所以需要一条「随时能存一份、也随时能推回去」的路。
#
# 用法（在本机仓库根跑；文件是 scp 走的，不需要 rsync）：
#   scripts/pull-brain-memory.sh                    # 抓一份快照到 _audit/memory/<时间戳>/
#   scripts/pull-brain-memory.sh --list             # 看本机有哪些快照
#   scripts/pull-brain-memory.sh --restore          # 把最新一份快照推回 VPS
#   scripts/pull-brain-memory.sh --restore <目录>   # 推指定快照回去
#
# 主机与钥匙：`WAT_HOST`（默认读 `.stage/vps-host.txt`，没有就问）、`WAT_PORT`（默认 2222）、
# `WAT_KEY`（默认 `.ssh/vps3_ed25519`）、`WAT_KNOWN_HOSTS`（默认 `.ssh/known_hosts.vps2`）。
# 为什么主机名会变：这台机器是**非弹性公网 IP**，停机再开就换地址（已经换过六次）。
# 为什么端口是 2222：2026-10-30 起 22 关闭，sshd 只在 2222 上（见 `work-as-team-plan-design/docs/ssh.md`）。
# `-F none` 也不能省：本机 `~/.ssh/config` 里的 ControlMaster 会让重复命令挂住。
#
# 属主规则（推回去时必须照做，否则要么插件写不进、要么她能把人格文件改了）：
#   brain/memory/**            → 10001:10001（她要往里写）
#   brain/persona/appraisal*.md → 10001:10001（案例要追加）
#   brain/persona/ 其它文件      → root:root 0644（人维护的：voice/memory/pack，她只读）
#
# 退出码：0 成；1 参数/环境不对；2 远端不通（多半是 IP 又变了）；3 推回去之后自检没通过。
set -euo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
KEY="${WAT_KEY:-$REPO/.ssh/vps3_ed25519}"
KNOWN="${WAT_KNOWN_HOSTS:-$REPO/.ssh/known_hosts.vps2}"
PORT="${WAT_PORT:-2222}"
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

SSH_OPTS=(-i "$KEY" -F none -o "UserKnownHostsFile=$KNOWN" -o StrictHostKeyChecking=no
          -o ConnectTimeout=15 -p "$PORT")

# 推回去之后的自检：`/memory` 必须报齐（required 与 expected 都空）。
verify() {
    local h="$1" out
    out=$(ssh "${SSH_OPTS[@]}" "$h" \
        "cd /root/work-as-team && docker compose --profile bot exec -T brain node -e \
         \"fetch('http://127.0.0.1:8080/memory').then(r=>r.text()).then(t=>console.log(t))\"" 2>/dev/null | tail -1) || true
    echo "  自检 GET /memory → ${out:-（没有响应）}"
    case "$out" in
        *'"ok":true'*'"missing":[]'*) return 0 ;;
        *) return 1 ;;
    esac
}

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
    for must in memory/state.md memory/facts.md; do
        [ -f "$src/$must" ] || { echo "快照不完整，缺 $must：$src" >&2; exit 1; }
    done
    H="$(host)"
    echo "推回 $src → $H:$REMOTE_DIR"
    # **只推运行时记忆**。`brain/persona/{voice,memory}.md`、`pack.json`、`people.seed.json`
    # 是 git 跟踪的（人维护、要能 diff），推回去会覆盖别人的最新改动、还会在 VPS 上造出
    # `M` 漂移挡住下一次 ff-merge（2026-10-30 队列 3 演练时正是这么发现的）。
    # 真正不进 git 的只有两处：整个 `memory/` 与 `persona/appraisal.md`
    # （`appraisal.md` 在 `.gitignore` 里；`appraisal.learned.md` 现在放 `memory/` 下）。
    scp -q -r -O "${SSH_OPTS[@]/-p/-P}" "$src/memory" "$H:$REMOTE_DIR/"
    for f in appraisal.md appraisal.learned.md; do
        if [ -f "$src/persona/$f" ]; then
            scp -q -O "${SSH_OPTS[@]/-p/-P}" "$src/persona/$f" "$H:$REMOTE_DIR/persona/"
        fi
    done
    ssh "${SSH_OPTS[@]}" "$H" "
        set -e
        chown -R 10001:10001 $REMOTE_DIR/memory
        for f in $REMOTE_DIR/persona/appraisal.md $REMOTE_DIR/persona/appraisal.learned.md; do
            [ -f \"\$f\" ] && chown 10001:10001 \"\$f\"
        done
        cd /root/work-as-team && docker compose --profile bot restart brain >/dev/null && echo 重启完成
    "
    if verify "$H"; then
        echo "推回完成，自检通过"
        exit 0
    fi
    echo "推回完成，但自检没通过——先看 /health 里 memory 组件的 detail" >&2
    exit 3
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
    if ! scp -q -r -O "${SSH_OPTS[@]/-p/-P}" "$H:$REMOTE_DIR/$part" "$DST/"; then
        echo "拉 $part 失败——先确认 IP（它换过六次）、端口 2222 和 SSH 钥匙" >&2
        exit 2
    fi
done
# 快照里不带 inbox：那是收件箱，可能是几十 MB 的图与文档，存档没意义。
rm -rf "$DST/inbox" 2>/dev/null || true
echo "已存到 $DST"
find "$DST" -name '*.md' -o -name '*.json' | sed "s|$DST/||" | sort | sed 's/^/  /'
