"""端到端：LiteLLM 的账本真的在管钱。

`tests/test_smoke.py` 的第 18 节只验判断（阈值、归一化、不签发），不碰网关。
这一份**真的调网关**，证明四件事：

1. 团队额度建得出来（`POST /team/new` 的形状和我想的一样）；
2. 虚拟 Key 发得出来，而且**真能用它跑一次模型调用**；
3. 预算花光时**网关自己拒绝**，不是我们算出来超了才拦；
4. 回收之后这把 key 真的不能用了。

跑一次约 $0.0002（一句「收到」＋ 一次必然被拒的请求）。

    docker compose exec -T app python tests/e2e_keys.py

注意：第 3 条会故意签发一把「预算只有 0.000001」的 key。如果网关不拒绝，
说明 `max_budget` 没生效——那是这一整套改动最核心的断言。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request

from app import agent, keys
from app.config import get_settings


def call_with_key(key: str) -> tuple[int, str]:
    """用指定的 key 打一次最小的模型调用。返回 `(HTTP code, 正文前 200 字)`。"""
    body = json.dumps(
        {
            "model": "code-cheap",
            "messages": [{"role": "user", "content": "只回复：收到"}],
            "max_tokens": 16,
            "temperature": 0.0,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        get_settings().litellm_base_url.rstrip("/") + "/v1/chat/completions",
        data=body,
        method="POST",
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as reply:
            return reply.status, reply.read().decode("utf-8", "replace")[:200]
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")[:200]


def main() -> int:
    problems: list[str] = []

    def check(ok: bool, what: str) -> None:
        print(("ok  " if ok else "FAIL ") + what)
        if not ok:
            problems.append(what)

    # ---- 1. 团队额度
    team = keys.ensure_team()
    check(bool(team.get("team_id")), f"团队额度存在：{team.get('team_id')}")
    check(team.get("max_budget") is not None,
          f"团队有日上限：${team.get('max_budget')}")
    print(f"     今日已花 ${team.get('spend')}，剩余 {team.get('ratio')}")
    check(team.get("budget_duration") == "1d",
          f"预算是按天重置的：{team.get('budget_duration')}")

    # ---- 2. 签发一把 key，并且真用它
    issued = keys.mint(alias="e2e-keys-probe", budget_usd=0.05, metadata={"probe": True})
    key = issued.get("key")
    check(bool(key), "虚拟 Key 签发成功")
    if not key:
        print("没有 key，后面的断言没法做")
        return 1

    code, text = call_with_key(key)
    check(code == 200, f"用这把 key 真能调模型（HTTP {code}）：{text[:80]}")

    # 花费是**异步**写进库的（LiteLLM 在响应之后落 `LiteLLM_SpendLogs`），所以这里
    # 要等，不能立刻断言。等不到才是问题：那说明账本没接上。
    ledger = keys.spend(key)
    deadline = time.monotonic() + 15
    while (ledger.get("spend") or 0) == 0 and time.monotonic() < deadline:
        time.sleep(1)
        ledger = keys.spend(key)
    check((ledger.get("spend") or 0) > 0, f"这把 key 的账本记到了花费：${ledger.get('spend')}")
    check(ledger.get("max_budget") == 0.05, f"账本里的上限是签的时候给的 0.05：{ledger.get('max_budget')}")

    # ---- 3. 预算花光时**网关自己**拒绝
    #
    # 注意判据不是「第一发就拒」：LiteLLM 在**发起调用前**看累计花费，第一发时还
    # 是 0，所以它会放行；累计超过 `max_budget` 之后才拒。所以这里连打几发，要求
    # 其中至少有一发被 400 挡住——这才是「预算真的在网关那一侧生效」。
    tiny = keys.mint(alias="e2e-keys-broke", budget_usd=0.000001)
    tiny_key = tiny.get("key")
    check(bool(tiny_key), "预算极小的 key 也签发（签发不校验花得起花不起）")
    if tiny_key:
        codes = []
        refused = ""
        for _ in range(6):
            code, text = call_with_key(tiny_key)
            codes.append(code)
            # 网关的「超预算」是 **422**，不是 400：400 在 LiteLLM 里是请求形状不对。
            # 判据因此不能只看状态码，还要看它自己说的那句话。
            if "Budget has been exceeded" in text:
                refused = text
                break
            time.sleep(2)
        check(bool(refused), f"花不起时网关自己拒绝（这几发的 HTTP 是 {codes}）：{refused[:150]}")
        keys.revoke(tiny_key)

    # ---- 4. 回收之后这把 key 不能再用来花钱
    check(keys.revoke(key) is True, "回收成功")
    code, text = call_with_key(key)
    check(code in (401, 403), f"回收之后它不能再用（HTTP {code}）：{text[:100]}")

    # ---- 5. 判断层与网关对得上：我们读到的剩余比例落在哪一道线上
    state = keys.state()
    check(state.get("ok") is True, "state() 读得到今天的额度")
    print(f"     四道线：{state.get('line')} —— {state.get('line_text')}")

    print()
    if problems:
        print(f"FAIL  {len(problems)} 项没通过")
        return 1
    print("PASS  账本、虚拟 Key、超预算拒绝、回收，四件事都真的发生")
    return 0


if __name__ == "__main__":
    sys.exit(main())
