"""冒烟分节归属：每一节属于面板还是 bot。

为什么需要这张表：`tests/test_smoke.py` 现在是一份 7700 行的平铺脚本，面板与 bot 的
断言交错在一起。拆仓（`docs/split-repo-checklist.md` §1.4）时最怕的不是切不开，是
**切开的时候悄悄少了几节**——两边的 CI 都绿，而有一条判据从此没人跑。

这张表是「切开之前先把每个文件的主人写明」那一步：
- `OWNERS` 按文件里 `# ---` 分节标记的**出现顺序**给归属，长度必须与标记数相等；
- `EXPECTED_SHA` 是标记文本的指纹：有人插入/删除/重排分节，指纹变，这条就红，
  逼着回来重新归类，而不是让归属悄悄错位。

用法：
    python tests/smoke_owners.py          # 自检（CI 里跑这个）
    python tests/smoke_owners.py --table  # 打一张表，人眼过一遍
    python tests/smoke_owners.py --write  # 新增/改动分节后，打印新的 EXPECTED_SHA

归属只有三种：`panel`（面板仓）、`bot`（bot 仓）、`both`（两边各要一份，例如收口那节）。
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

SMOKE = Path(__file__).with_name("test_smoke.py")
MARK = re.compile(r"^#\s*-{2,}")

# 与 test_smoke.py 里分节标记一一对应（按出现顺序）。
# 判据：这一节断言的东西明天还在不在这个仓里。
OWNERS: list[str] = [
    # --- 主干：模板 / 契约 / 网关 / prompt / 挂载 / 门禁 / 写文件 / 审批 / 监控 / 急停
    "panel",  # 0   1. noop：主干不需要模板也能跑
    "panel",  # 1   2. default：主干能读满所有字段
    "panel",  # 2   3. 坏模板必须被拒
    "panel",  # 3   4. 模板不能带代码进来
    "panel",  # 4   5. 契约本身的自检
    "panel",  # 5   6. 网关那三份数据能对上
    "panel",  # 6   7. D4：prompt 能读、路径挡得住
    "panel",  # 7   8. 挂载矩阵
    "panel",  # 8   9. 门禁与策略（D5）
    "panel",  # 9   10. 修复循环的指纹
    "panel",  # 10  10b. 门禁读数落盘
    "panel",  # 11  11. 模型写文件
    "panel",  # 12  12. 阶段出口的人工审批
    "panel",  # 13  13. 监控
    "panel",  # 14  14. 紧急终止：四层作用域
    "panel",  # 15  15. 领域模板 Kafka… Kaggle
    "panel",  # 16  16. 交接文档 DOC1–DOC8
    "panel",  # 17  17. 通知分发 MON6（app/notify.py 在面板）
    "panel",  # 18  17b. 告警的运维入口
    "panel",  # 19  18. 评测
    "panel",  # 20  18. §3.11 四道线 + 虚拟 Key
    "panel",  # 21  日程（D11）
    "panel",  # 22  20. 人工基线的入口
    "panel",  # 23  21. 访问层（M0）
    # --- OneBot 与聊天（bot 的入口面）
    "bot",    # 24  22. OneBot 适配层（M2）
    "bot",    # 25  23. 聊天模式（M3.6）
    "bot",    # 26  23b. 写命令去重
    "bot",    # 27  23c. 新命令与群分权
    "bot",    # 28  23d. 两级口令
    "bot",    # 29  23e. 大脑（M3.12）
    "bot",    # 30  23f. 主动说话
    "bot",    # 31  群聊「醒着」状态
    "bot",    # 32  群聊投递过滤
    "bot",    # 33  群里「说话的是谁」
    "bot",    # 34  群聊聊天线
    "bot",    # 35  会话修剪
    "bot",    # 36  群里的工具台账
    "bot",    # 37  审计留量
    "bot",    # 38  三把钥匙，各管一件事
    "bot",    # 39  bot 优化批（A1/A2/A3/B1/B2/B3/C3/C4）
    # --- 消息形态（段 / 戳 / 图 / 文件 / 语音 / 音色 / 引用）
    "bot",    # 40  消息段（M3.16）
    "bot",    # 41  戳一戳（M3.17）
    "bot",    # 42  送图（M3.13）
    "bot",    # 43  收文件（M3.19）
    "bot",    # 44  语音（M3.20）
    "bot",    # 45  QQ 通道探针 / 热词 / 合成鉴权
    "bot",    # 46  千夏的音色（GSV）
    "bot",    # 47  引用（M3.22）
    # --- 流水线内工具与交接（面板的 agent 面）
    "panel",  # 48  阶段内工具（A 步）
    "panel",  # 49  P3 交接契约
    "panel",  # 50  DSH 执行器（P2）
    "panel",  # 51  重启清理（A1）
    "panel",  # 52  G. 比赛口径
    "panel",  # 53  D. 日预算闸门
    "panel",  # 54  E2. 提交
    "panel",  # 55  运行时记忆探针（app /health 的 memory 组件）
    "panel",  # 56  记忆整理探针（app /health 的 digest 组件）
    # --- 人格（归 bot：brain/ 与 packages/persona）
    "bot",    # 57  人格抽包（P6）
    "bot",    # 58  人格与记忆的契约（阶段 0）
    "bot",    # 59  人格包 DIY（P7–P9）
    "bot",    # 60  掉线告警的送达（#10）
    "bot",    # 61  系统内容只在活跃态
    "bot",    # 62  任务推送默认关
    "bot",    # 63  讨论区（D1）
    "bot",    # 64  B1：在 QQ 里建任务
    "bot",    # 65  B1 的行为
    "bot",    # 66  B4：审批短码
    "bot",    # 67  群里的只读命令也要解锁
    "panel",  # 68  按档花费与自动重试一次
    "bot",    # 69  B2：任务进展推给建任务的人
    "bot",    # 70  B3：任务级对话
    "bot",    # 71  群设置：开图 / 开语音
    "bot",    # 72  降级要冒出来
    "bot",    # 73  A1/A2/A3（2026-11-05）
    "bot",    # 74  白名单可编辑
    "panel",  # 75  P4：规划校验
    "panel",  # 76  P4：子任务只跑 stage_scope
    "panel",  # 77  升级链
    # --- /bot 页面（bot 自己的页面）
    "bot",    # 78  /bot 页面（A 步）
    "bot",    # 79  二维码走 sandboxd
    "bot",    # 80  B 步：四个写口
    "bot",    # 81  P0：页面自己带样式与脚本
    "bot",    # 82  P1：她记得谁 + 承诺账本
    # --- /v1 契约（面板提供方）
    "panel",  # 83  /v1 契约的服务令牌门
    "panel",  # 84  事件保留策略
    "panel",  # 85  /v1 任务详情带 docs
    "panel",  # 86  /v1：since_hours / events / 交接文档正文
    "panel",  # 87  审批/急停走 /v1、事件统一走总线
    "panel",  # 88  /v1 契约：机器可读清单
    "bot",    # 89  步 1：bot 自己的容器入口
    "bot",    # 90  Telegram：第二条聊天入口
    "both",   # 91  收口：所有断言跑完之后再报 PASS（注意：它今天不在文件末尾）
    "bot",    # 92  B3：交接文档走一次批量口，bot 包里零 db.
    "bot",    # 93  重试口径
    "bot",    # 94  B2：面板要有个一致的转发目标（/api/bot/groups）
    "bot",    # 95  A4b：bot 包零直读库
    "bot",    # 96  P2：等她批的活显示在状态条上
    "panel",  # 97  终态任务不再规划
    "panel",  # 98  NUL 字节
    "panel",  # 99  /v1 建任务的契约
    "panel",  # 100 沙箱并发默认值
]

VALID = {"panel", "bot", "both"}

# 标记文本（归一化后）的指纹。改分节就 `--write` 重新生成，别手抄。
EXPECTED_SHA = "dd1220caeb903e785e545d4fd56df12f6c81ccc2e74715d245f45f747f2b3f90"


def normalise(line: str) -> str:
    """`# --- 12. 人工审批 ---` → `12. 人工审批`。"""
    text = MARK.sub("", line.strip())
    text = re.sub(r"-{2,}\s*$", "", text)
    return re.sub(r"\s+", " ", text).strip()


def markers() -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for number, line in enumerate(SMOKE.read_text(encoding="utf-8").splitlines(), 1):
        if MARK.match(line):
            out.append((number, normalise(line)))
    return out


def fingerprint(found: list[tuple[int, str]]) -> str:
    joined = "|".join(text for _, text in found)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def main(argv: list[str]) -> int:
    found = markers()
    problems: list[str] = []

    if len(found) != len(OWNERS):
        problems.append(
            f"分节数和归属表对不上：文件里 {len(found)} 节，OWNERS 里 {len(OWNERS)} 条"
        )
        for index in range(min(len(found), len(OWNERS)), max(len(found), len(OWNERS))):
            where = found[index][0] if index < len(found) else "（表里多出来的）"
            title = found[index][1] if index < len(found) else f"OWNERS[{index}]={OWNERS[index]}"
            problems.append(f"  第 {index} 节 @ line {where}: {title}")

    for index, owner in enumerate(OWNERS):
        if owner not in VALID:
            problems.append(f"OWNERS[{index}] = {owner!r}，只能是 {sorted(VALID)}")

    digest = fingerprint(found)
    if EXPECTED_SHA and digest != EXPECTED_SHA:
        problems.append(
            "分节指纹变了（有人插入/删除/重排了 `# ---` 节）：\n"
            f"  现在是 {digest}\n  表里记着 {EXPECTED_SHA}\n"
            "  确认每一节归属仍然正确，然后 python tests/smoke_owners.py --write 更新指纹"
        )

    if "--write" in argv:
        print(f'EXPECTED_SHA = "{digest}"')
        print(f"# 共 {len(found)} 节")

    if "--table" in argv:
        width = max((len(text) for _, text in found), default=10)
        for index, (line, text) in enumerate(found):
            owner = OWNERS[index] if index < len(OWNERS) else "?"
            print(f"{index:3d}  line {line:5d}  {owner:5s}  {text:<{width}}")
        tally = {key: sum(1 for owner in OWNERS if owner == key) for key in sorted(VALID)}
        print(f"\n合计：{tally}（文件里 {len(found)} 节）")

    if problems:
        print("归一张表：FAIL")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    tally = {key: sum(1 for owner in OWNERS if owner == key) for key in sorted(VALID)}
    print(f"归一张表：PASS（{len(found)} 节 {tally}）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
