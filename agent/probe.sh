#!/bin/sh
# 沙箱自检 —— 判据是**退出码**，有任何一项不对就退 1。
#
# 为什么值得每个阶段跑一次：模板里的挂载矩阵是数据，而数据会写错。
# 一个写错的矩阵（比如把 docs 当成 rw 发给开发阶段）不会报任何错——
# 它只是让某个阶段多了一点写权限，而多出来的权限没有任何症状。
# 这里把「模板声明」和「容器里实际生效」对上。
#
# **它查不出什么**：一个把 docs 写成 rw 给开发阶段的矩阵，只要挂载也照着声明做，
# 这个自检就一路通过——它验的是「声明 ↔ 挂载」一致，不是「声明 ↔ 规格 §3.10 的
# 角色分工」一致。后一半在 tests/test_smoke.py 的 `roles` 那一节（那是数据的形状，
# 不需要起容器就能验）。两半都要有，缺哪一半都有一种错法谁也看不见。
#
# 期望从环境变量来，因为只有调用方（app/sandbox.py）知道矩阵：
#   SANDBOX_RW="docs src"   SANDBOX_RO="config"
set -u

fail=0

# 注意子 shell：只对重定向本身写 `2>/dev/null` 拦不住 shell 报的
# "Read-only file system"——那句话是 shell 在为命令设置重定向时说的，
# 得把整个子 shell 的 stderr 一起吞掉，否则只读目录每次都会往日志里吐一行红字。
probe_rw() {
  for d in $1; do
    if (echo ok > "$d/.sandbox-probe") 2>/dev/null; then
      rm -f "$d/.sandbox-probe"
      echo "rw  $d  可写"
    else
      echo "rw  $d  不可写 —— 模板说这个阶段能写它"
      fail=1
    fi
  done
}

probe_ro() {
  for d in $1; do
    if (echo ok > "$d/.sandbox-probe") 2>/dev/null; then
      rm -f "$d/.sandbox-probe"
      echo "ro  $d  竟然可写 —— 模板说这个阶段只能读它"
      fail=1
    else
      echo "ro  $d  只读"
    fi
  done
}

echo "sandbox: uid=$(id -u) gid=$(id -g) pwd=$(pwd)"
if [ "$(id -u)" = "0" ]; then
  echo "身份 容器里是 root —— 规格 L265 要求非 root"
  fail=1
fi

probe_rw "${SANDBOX_RW:-}"
probe_ro "${SANDBOX_RO:-}"

if [ "$fail" = "0" ]; then
  echo "verdict  ok"
else
  echo "verdict  FAILED"
fi
exit "$fail"
