"""规格 §3.3 的 Q8 与 Q9：LLM 评审 ＋ 阈值判定。

Q8 是一次模型调用（档位 `judge`，规格 §3.8「判断器——要稳定，不要聪明」），
Q9 是**纯函数**：把前八条的结果合成一个结论。Q9 不再调模型，理由是它做的事情
只是把已经发生的事实合成一个判断，再调一次模型只会引入第二个可能出错的来源。

这个模块和 `agent.run_stage` 一样不碰数据库：进来的是文档与门禁结果，出去的是
结论和一次调用的账。

一条纪律写在 `_parse` 里：**评审输出解析不出来，不算「文档不合格」。**
量具坏了和被测对象坏了是两件事，把它们记成同一件，人就永远看不到量具坏过。
"""

from __future__ import annotations

import json
from pathlib import Path

from . import agent, prompts

REVIEW_PROMPT = "prompts/07-review.md"

VERDICTS = ("pass", "fail", "high_risk")

# 一次评审最多喂多少字。dev 阶段的文档实测 7–10k 字符，24000 给两个阶段的余量。
# 超出就截断并注明——静默截断会让评审对没读过的内容下结论。
DOC_BUDGET = 24000


class JudgeError(RuntimeError):
    """评审没能给出可用的结论。这是量具故障，不是文档的缺陷。"""


def _docs_block(documents: list[dict]) -> str:
    """把待评审的材料拼成一段给 Q8 读的正文。

    文档与**文件附件**分开标注：文件附件是系统从回复里切出来的（见 `agent._split_files`），
    正文里只剩一行「已切出」占位。不标注的话，评审会把附件当成「作者把文件堆在文末」，
    然后每轮驳回同一件事——这是 dev 阶段空转 8 次的根因，不是文档的缺陷。
    """
    parts: list[str] = []
    used = 0
    for d in documents:
        text = (d.get("content") or "").strip()
        if not text:
            continue
        room = DOC_BUDGET - used
        if room <= 0:
            parts.append(f"（还有 {len(documents) - len(parts)} 份文档因超出预算未附上）")
            break
        if len(text) > room:
            text = text[:room] + "\n\n（文档在此处被截断：超出单次评审的字数预算）"
        used += len(text)
        name = d.get("name") or "未命名"
        if d.get("kind") == "file":
            parts.append(
                f"## 文件附件：{name}\n\n（由系统从回复里的 ```file:``` 块切出，"
                f"不属于文档正文；正文中对应位置有「已切出」占位）\n\n{text}"
            )
        else:
            parts.append(f"## 文档：{name}\n\n{text}")
    return "\n\n".join(parts)


def _parse(text: str) -> dict:
    """从模型答复里取那段 JSON。

    先整体解析，失败再取第一个 `{` 到最后一个 `}`。不这么做的后果是：模型在 JSON
    前后加一句「好的，这是我的评审」，整次门禁就会因为一句礼貌用语而失败。
    """
    raw = (text or "").strip()
    if not raw:
        raise JudgeError("评审返回了空内容")
    try:
        doc = json.loads(raw)
    except json.JSONDecodeError:
        start, end = raw.find("{"), raw.rfind("}")
        if start < 0 or end <= start:
            raise JudgeError(f"评审输出里没有 JSON：{raw[:200]!r}") from None
        try:
            doc = json.loads(raw[start : end + 1])
        except json.JSONDecodeError as exc:
            raise JudgeError(f"评审输出的 JSON 解析失败：{exc}；原文 {raw[:200]!r}") from exc

    if not isinstance(doc, dict):
        raise JudgeError(f"评审输出必须是 JSON 对象，收到 {type(doc).__name__}")
    verdict = doc.get("verdict")
    if verdict not in VERDICTS:
        raise JudgeError(f"评审的 verdict 必须是 {VERDICTS} 之一，收到 {verdict!r}")
    reasons = doc.get("reasons") or []
    if not isinstance(reasons, list):
        raise JudgeError("评审的 reasons 必须是数组")
    for key in ("licenses", "dependencies"):
        val = doc.get(key) or []
        if not isinstance(val, list):
            raise JudgeError(f"评审的 {key} 必须是数组")
        doc[key] = [str(x) for x in val if str(x).strip()]
    doc["reasons"] = [str(x) for x in reasons if str(x).strip()]
    return doc


def review(
    *,
    title: str,
    stage: str,
    documents: list[dict],
    path: str = REVIEW_PROMPT,
    api_key: str | None = None,
) -> tuple[dict, agent.Call]:
    """Q8：让 judge 档位评一次当前阶段的产物。

    `api_key` 是任务自己的虚拟 Key：评审也是这个任务花的钱，得记在它头上。
    """
    system, version, sha256 = prompts.load(path)
    body = _docs_block(documents)
    if not body:
        raise JudgeError("没有可评审的文档")
    user = f"任务标题：{title or '(未命名)'}\n阶段：{stage}\n\n{body}\n\n请按你的输出格式给出评审。"
    try:
        text, call = agent.ask("judge", system, user, api_key=api_key)
    except Exception as exc:  # noqa: BLE001 —— 网络/网关都归到「量具没跑起来」
        raise JudgeError(f"评审调用失败：{type(exc).__name__}: {exc}") from exc
    # 把这次评审用的提示词版本补进账里：Call 出来时还不知道，现在知道了。
    call = agent.Call(
        tier=call.tier, provider=call.provider, model=call.model,
        prompt_version=version, prompt_sha256=sha256,
        tokens_in=call.tokens_in, tokens_out=call.tokens_out,
        reasoning_tokens=call.reasoning_tokens, cost_usd=call.cost_usd,
        latency_ms=call.latency_ms, status=call.status, error=call.error,
    )
    return _parse(text), call


def threshold(command_results: list[dict], review_doc: dict | None) -> tuple[str, str]:
    """Q9：把 Q1–Q8 的结果合成 `pass | fail | high_risk`。

    顺序是有意的——**先看硬证据，再看评审意见**。反过来的话，一份被评审说「不错」
    但 ruff 明确报错的文档会被判成通过，而工具的输出恰恰是这个流程里最难被说服的
    那一半。
    """
    failed = [r for r in command_results if r.get("result") == "fail"]
    if failed:
        names = "、".join(f"{r['gate']}({r['name']})" for r in failed)
        return "fail", f"命令门禁未通过：{names}"

    if review_doc is None:
        return "fail", "没有拿到评审结论（Q8 未执行）"

    if review_doc["verdict"] == "fail":
        return "fail", "评审判定不合格：" + "；".join(review_doc["reasons"][:3])
    if review_doc["verdict"] == "high_risk":
        return "high_risk", "评审判定高风险：" + "；".join(review_doc["reasons"][:3])

    skipped = [r["gate"] for r in command_results if r.get("result") == "skip"]
    note = "命令门禁与评审均通过"
    if skipped:
        # 这句话必须能出现在人眼前：一个所有命令门禁都不适用、评审又说「不错」的
        # 阶段，和真的被检查过的阶段，在结论上都是 pass，但它们的可信度差很远。
        note += f"（其中 {len(skipped)} 条不适用：{'、'.join(skipped)}）"
    return "pass", note
