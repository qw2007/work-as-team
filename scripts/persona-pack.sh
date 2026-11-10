#!/usr/bin/env bash
# 人格包：体检 / 导出 / 导入（P7–P9）。
#
# 用法（在仓库根跑；`BRAIN_DIR` 可覆盖 brain 目录，默认 ./brain）：
#   scripts/persona-pack.sh doctor            体检当前人格包：哪些键是文件里写的、哪些还是出厂值
#   scripts/persona-pack.sh export [名字]     打成一个 .tar.gz 放到 _audit/persona-packs/
#   scripts/persona-pack.sh list              看导出过哪些包
#   scripts/persona-pack.sh import <包文件>   先备份、再解包、再体检；体检不通过自动回滚
#
# 包里只装**人定的**那几样：pack.json / voice.md / memory.md / appraisal.md / people.seed.json。
# 不装：memory/people/*.md（跟人有关的好感与档案）、appraisal.learned.md（她自己学的案例）、
# aliases.md（她记下的称呼）——这三样属于运行时，换人格时不该跟着走。
#
# 为什么 doctor 在容器里跑：它要 import 包里的源码（`/packages/persona/api.mjs`），
# 而宿主不一定装 node；brain 容器两样都有。
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BRAIN_DIR="${BRAIN_DIR:-$REPO/brain}"
OUT_DIR="${OUT_DIR:-$REPO/_audit/persona-packs}"
COMPOSE=(docker compose --profile bot)
PACK_FILES=(pack.json voice.md memory.md appraisal.md people.seed.json)

die() { echo "✗ $*" >&2; exit 1; }

doctor() {
  "${COMPOSE[@]}" exec -T brain node --input-type=module -e "
    import { doctor, renderDoctor } from '/packages/persona/api.mjs';
    const r = doctor({ brainRoot: '/brain' });
    console.log(renderDoctor(r));
    process.exit(r.error || r.requiredMissing.length ? 1 : 0);
  "
}

pack_name() {
  local stamp; stamp="$(date +%Y%m%d-%H%M%S)"
  echo "${1:-persona}-$stamp"
}

cmd_export() {
  [ -d "$BRAIN_DIR/persona" ] || die "找不到 $BRAIN_DIR/persona"
  mkdir -p "$OUT_DIR"
  local name; name="$(pack_name "${1:-}")"
  local out="$OUT_DIR/$name.tar.gz"
  local list=()
  for f in "${PACK_FILES[@]}"; do
    [ -f "$BRAIN_DIR/persona/$f" ] && list+=("brain/persona/$f")
  done
  [ "${#list[@]}" -gt 0 ] || die "brain/persona 里一个包文件都没有"
  tar -czf "$out" -C "$REPO" "${list[@]}"
  echo "✓ 导出 ${#list[@]} 个文件 → $out"
  echo "  装的是：${list[*]}"
  echo "  没装：memory/people/*.md、appraisal.learned.md、aliases.md（运行时，不跟人格走）"
}

cmd_list() {
  [ -d "$OUT_DIR" ] || { echo "还没有导出过（$OUT_DIR 不存在）"; return 0; }
  ls -1t "$OUT_DIR"/*.tar.gz 2>/dev/null | sed "s|$OUT_DIR/||" || echo "目录是空的"
}

cmd_import() {
  local src="${1:-}"
  [ -n "$src" ] || die "用法：persona-pack.sh import <包文件>"
  [ -f "$src" ] || die "找不到 $src"
  # 先看包里有什么：只接受上面那五个文件名，别的一律不覆盖（防止有人把整个 brain 打进包里）。
  local members; members="$(tar -tzf "$src")"
  local ok=0
  while IFS= read -r m; do
    case "$m" in
      brain/persona/pack.json|brain/persona/voice.md|brain/persona/memory.md|brain/persona/appraisal.md|brain/persona/people.seed.json) ok=$((ok + 1)) ;;
      */) ;;
      *) die "包里有意外的文件：$m（只接受 brain/persona/{pack.json,voice.md,memory.md,appraisal.md,people.seed.json}）" ;;
    esac
  done <<< "$members"
  [ "$ok" -gt 0 ] || die "包里没有可导入的包文件"

  # 导入前先备份当前状态：回滚就是再 import 一次这个备份。
  mkdir -p "$OUT_DIR"
  local backup="$OUT_DIR/pre-import-$(date +%Y%m%d-%H%M%S).tar.gz"
  local cur=()
  for f in "${PACK_FILES[@]}"; do
    [ -f "$BRAIN_DIR/persona/$f" ] && cur+=("brain/persona/$f")
  done
  if [ "${#cur[@]}" -gt 0 ]; then
    tar -czf "$backup" -C "$REPO" "${cur[@]}"
    echo "· 当前人格已备份 → $backup"
  else
    echo "· 当前没有可备份的包文件（第一次导入？）"
  fi

  tar -xzf "$src" -C "$REPO"
  chown -R 10001:10001 "$BRAIN_DIR/persona" 2>/dev/null || true
  echo "✓ 已解包：$(basename "$src")"

  if ! doctor; then
    echo "✗ 体检没通过，回滚到导入前" >&2
    if [ -f "$backup" ]; then tar -xzf "$backup" -C "$REPO"; chown -R 10001:10001 "$BRAIN_DIR/persona" 2>/dev/null || true; fi
    exit 1
  fi
  echo "· 生效不用重启 brain（pack.json 每轮现读）；但要让她立刻用新名字说话，建议 restart brain。"
}

case "${1:-}" in
  doctor) shift; doctor "$@" ;;
  export) shift; cmd_export "$@" ;;
  list) shift; cmd_list "$@" ;;
  import) shift; cmd_import "$@" ;;
  *) sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 1 ;;
esac
