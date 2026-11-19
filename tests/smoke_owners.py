"""冒烟拆成两份之后：两份文件各自该有哪些节、合起来有没有少。

**拆之前**这里是一张归属表（`OWNERS`，101 节：panel 47 / bot 53 / both 1），
按 `# ---` 分节标记的出现顺序给每一节写明主人——那是「先看清再切」那一步。
**拆之后**（2026-11-20）它守的是另一件事，因为最容易出的错变成了：

- 有人把 bot 的一节贴进面板文件（两边 CI 都绿，而那条判据只在 bot 仓之外的地方跑）；
- 切的时候少搬了一节，谁都没发现。

所以自检比三件事：
1. `tests/test_smoke.py` 的节数 = panel + both；`tests/test_smoke_bot.py` = bot + both；
2. `both` 那一节（收口）**两边都有**，而且标题一字不差；
3. 两份合起来的节标题指纹没变（少一节/改标题/重排都会红）。

`OWNERS` 原样保留：它是这次切分的记录，也是将来再拆、或者把某一节搬回去时的参照。

用法：
    python tests/smoke_owners.py          # 自检（CI 里跑这个）
    python tests/smoke_owners.py --table  # 打表：每节归谁、现在在哪份文件里
    python tests/smoke_owners.py --write  # 改过两份文件后，打印新的两处指纹
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
PANEL = HERE / "test_smoke.py"
BOT = HERE / "test_smoke_bot.py"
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

# 切开之前的节数（从 OWNERS 推出来，别手抄）
N_PANEL = sum(1 for owner in OWNERS if owner == "panel")
N_BOT = sum(1 for owner in OWNERS if owner == "bot")
N_BOTH = sum(1 for owner in OWNERS if owner == "both")
N_ALL = len(OWNERS)

# 两份合起来的节标题指纹：任何一节被删/被改名/被重排都会变。改了就 `--write` 重抄。
EXPECTED_PANEL_SHA = "ac3ebbad9834851ca642d41494b96aab40d50cf56c4914e9d30d7dc92788494d"
EXPECTED_BOT_SHA = "0ce2aee4250e26dc6e5fd477c764caae32d5bebf6afaa23599cbbdbcb6c9b27e"


def normalise(line: str) -> str:
    """`# --- 12. 人工审批 ---` → `12. 人工审批`。"""
    text = MARK.sub("", line.strip())
    text = re.sub(r"-{2,}\s*$", "", text)
    return re.sub(r"\s+", " ", text).strip()


def markers(path: Path) -> list[str]:
    return [normalise(line) for line in path.read_text(encoding="utf-8").splitlines() if MARK.match(line)]


def fingerprint(found: list[str]) -> str:
    return hashlib.sha256("|".join(found).encode("utf-8")).hexdigest()


def main(argv: list[str]) -> int:
    problems: list[str] = []
    for path in (PANEL, BOT):
        if not path.exists():
            problems.append(f"缺文件：{path}（拆成两份之后它必须一直在）")
    if problems:
        print("冒烟分节：FAIL")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    panel = markers(PANEL)
    bot = markers(BOT)
    want_panel = N_PANEL + N_BOTH
    want_bot = N_BOT + N_BOTH

    if len(panel) != want_panel:
        problems.append(f"{PANEL.name} 有 {len(panel)} 节，应该是 panel {N_PANEL} + both {N_BOTH} = {want_panel}")
    if len(bot) != want_bot:
        problems.append(f"{BOT.name} 有 {len(bot)} 节，应该是 bot {N_BOT} + both {N_BOTH} = {want_bot}")

    # both 那节必须两边都有（收口是「所有断言跑完之后再报 PASS」，两边都得跑）
    shared = [title for title in panel if title in bot]
    if len(shared) != N_BOTH:
        problems.append(f"两边共有的节应该有 {N_BOTH} 节，实际上是 {len(shared)} 节：{shared}")
    if N_BOTH and not shared:
        problems.append("收口那一节不见了")

    # 合起来不能多、不能少（101 节 = 100 独有 + 1 共有）
    merged = panel + [t for t in bot if t not in panel]
    if len(merged) != N_ALL:
        problems.append(f"两份合起来 {len(merged)} 节，归属表里是 {N_ALL} 节——多半少搬了或重复搬了")

    if EXPECTED_PANEL_SHA and fingerprint(panel) != EXPECTED_PANEL_SHA:
        problems.append(
            f"{PANEL.name} 的分节变了：\n  现在 {fingerprint(panel)}\n  记着 {EXPECTED_PANEL_SHA}\n"
            "  确认没把别家的节搬进来/搬出去，然后 python tests/smoke_owners.py --write 重抄"
        )
    if EXPECTED_BOT_SHA and fingerprint(bot) != EXPECTED_BOT_SHA:
        problems.append(
            f"{BOT.name} 的分节变了：\n  现在 {fingerprint(bot)}\n  记着 {EXPECTED_BOT_SHA}\n"
            "  同上：先确认归属，再 --write"
        )

    if "--write" in argv:
        print(f'EXPECTED_PANEL_SHA = "{fingerprint(panel)}"')
        print(f'EXPECTED_BOT_SHA = "{fingerprint(bot)}"')
        print(f"# panel {len(panel)} 节 / bot {len(bot)} 节 / 共有 {len(shared)} 节")

    if "--table" in argv:
        print(f"{'#':>3}  {'主人':<5}  标题")
        for index, owner in enumerate(OWNERS):
            print(f"{index:3d}  {owner:<5}  ")
        print(f"\n合计：panel {N_PANEL} / bot {N_BOT} / both {N_BOTH}（共 {N_ALL} 节）")
        print(f"现在：{PANEL.name} {len(panel)} 节、{BOT.name} {len(bot)} 节、共有 {len(shared)} 节")

    if problems:
        print(f"冒烟分节：FAIL（{len(problems)} 条）")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    print(f"冒烟分节：PASS（panel {len(panel)} 节 / bot {len(bot)} 节 / 共有 {len(shared)} 节）")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
