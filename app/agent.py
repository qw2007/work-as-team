"""执行器：把一个阶段跑成「一次带 prompt 的模型调用」。

## 为什么阶段内部现在只有一步

规格 §13 缝 1 定的是「一个 task = 一个大阶段，LangGraph 图只活在阶段内部」。
D4 的阶段内部只有一步——读 prompt、调一次模型、把答复变成产物。所以现在没有图。

缝留在这里：阶段内部真的长出分支和重试的那天，图装在 `run_stage` **里面**，
阶段外面看见的东西一个字都不用改。反过来（先架上图，再找一个只有一步的阶段
去填它）会让 D4 的每一步都在解释一个还不存在的问题。

## 这个模块不碰数据库

它拿 `StageIO` 进来，拿 `(StageResult, [Call])` 出去。每一次外部调用都作为一条
`Call` 返回，由调用方（worker）决定怎么记账。

这样分的理由是：把「跑」和「记账」分开以后，跑的那部分才有可能在别的地方复用
（单测、回放、另一台机器）。如果这里直接 `db.add_span()`，那么想跑一次试跑的
唯一办法就是往真库里写一行。
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import prompts
from .config import get_settings
from .contract import Artifact, StageIO, StageResult

# 单次调用的**默认**上限。这个数字是被实测逼出来的，不是猜的：
# deepseek-reasoner 的**推理 token 也算在 max_tokens 里**。给 16 时它把预算
# 全花在思考上，返回 content='' 而 finish_reason='length'——看起来像「模型
# 答了空话」，其实是预算不够。所以这个数字要留得宽；而账单按实际用量算，
# 留宽不花钱。
#
# 8192 是第一次端到端跑出来的：4096 时有 2 个阶段（design、eng）正好卡在
# finish_reason='length'，产出的文档是**半截**的。四档里最长的一份产物是
# 工程化文档，8192 给它的余量来自实测而不是估计。
#
# 但 8192 又不够 reasoning 档：同一天 design 阶段第二次跑就顶到 8192 被判截断。
# 所以上限是**每个阶段自己的事**，模板里用 `max_tokens` 覆盖（默认值在这里）。
# 分开的理由很具体：推理档的「思考」和产出共用这一个预算，而它的天花板本来
# 就比对话档高；写死一个数，要么卡死推理档，要么给对话档一个它不接受的数。
MAX_TOKENS = 8192

# 低但非零。文档类产出不需要发挥，但完全为 0 会让同一份输入在两次运行里
# 逐字相同，反而掩盖「这条 prompt 其实有歧义」。
TEMPERATURE = 0.2

TIMEOUT_S = 300

# 模型用 ```file: <相对路径> 声明它想写的文件（D6）。刻意不是工具协议：
# 一次调用一个往返，不需要多轮工具循环，也不需要在沙箱里装一个 MCP 客户端。
#
# 围栏长度必须**成对相同**（`{3,}` 的开头配同样多个反引号的结尾）。原来写死三个
# 反引号时，文件内容里只要有一个 ```sh 代码块，它的结束行就会被当成文件块的结束，
# 文件被截在第一个代码块中间——README 必然如此，于是 Q8 每轮都判「附件被截断」，
# dev 循环空转到 max_iter。prompt 里改成了四个反引号包外层。
FILE_BLOCK_RE = re.compile(
    r"^(?P<fence>`{3,})file:[ \t]*(?P<path>[^\n]+?)[ \t]*\n(?P<body>.*?)\n^(?P=fence)[ \t]*$",
    re.MULTILINE | re.DOTALL,
)


@dataclass(frozen=True)
class Call:
    """一次外部调用的全部可观测事实。worker 照着它写一行 `spans`。"""

    tier: str
    provider: str
    model: str
    prompt_version: str
    prompt_sha256: str
    tokens_in: int
    tokens_out: int
    reasoning_tokens: int
    cost_usd: float
    latency_ms: int
    status: str
    error: str | None = None


def _user_message(io: StageIO) -> str:
    """把阶段输入拼成用户消息。

    `inputs` 的形状是约定的（见模块 docstring 的兄弟段落）：

        {"title": str, "brief": str, "stage_name": str,
         "prior": {"stage": str, "name": str, "content": str} | None}

    只有**紧邻的上一阶段**产物会带进来，不传全部历史。理由：一份文档乘以六个阶段
    会让后面几次调用的输入膨胀到没有边际收益——上一阶段已经把前面所有阶段的结论
    浓缩过了，那正是流水线存在的意义。真的需要更早的上下文时，那说明上游阶段
    漏写了东西，该回去补 prompt，而不是在这里加窗口。
    """
    parts = [f"任务标题：{io.inputs.get('title') or '(未命名)'}"]
    brief = (io.inputs.get("brief") or "").strip()
    # 标题与内容分开发：标题是索引，内容是要求原文。之前只有标题一个字段，用户
    # 把整段需求塞进去，于是列表里那一列被撑爆、模型收到的东西也叫「标题」。
    parts.append(f"任务内容：\n\n{brief}" if brief else "任务内容：（未提供，按标题理解）")
    prior = io.inputs.get("prior") or None
    if prior:
        parts.append(
            f"上一阶段「{prior.get('name') or prior.get('stage')}」的产物如下，"
            f"请把它当作既定前提，不要重新论证它：\n\n{prior.get('content') or '(空)'}"
        )
    else:
        parts.append("这是第一个阶段，没有上游产物。")
    feedback = io.inputs.get("feedback") or None
    if feedback:
        # 修复循环（规格 §3.3 的 Q10）走的就是这一条：上一版没过门禁，把门禁的
        # 原话贴回去，而不是只说「再试一次」。只说「再试一次」的话，模型只能猜
        # 上一次哪里不对，而它的猜测和门禁看到的不是同一件事。
        parts.append(
            "这是同一阶段的第 "
            f"{io.inputs.get('iteration') or 2} 次尝试。上一版没有通过门禁，"
            f"门禁的原话如下（这是工具输出，不是我的评价）：\n\n{feedback}"
        )
    writable = io.inputs.get("writable") or None
    if writable:
        # 把「这个阶段能写哪些目录」直接告诉模型，而不是等它写到越界、被拒绝、再
        # 重来。拒绝是**兜底**，不是通信方式：被拒一次就是一次白花的调用。
        parts.append("这一阶段可以写文件的目录：" + "、".join(writable) + "（其余位置会被拒绝）。")
    parts.append(f"现在请产出阶段「{io.inputs.get('stage_name') or io.stage}」的文档。")
    return "\n\n".join(parts)


def _usage(body: dict) -> dict:
    usage = body.get("usage") or {}
    details = usage.get("completion_tokens_details") or {}
    return {
        "tokens_in": int(usage.get("prompt_tokens") or 0),
        "tokens_out": int(usage.get("completion_tokens") or 0),
        "reasoning_tokens": int(details.get("reasoning_tokens") or 0),
    }


def _cost(body: dict, headers) -> float:
    """这次调用花了多少。

    三条路依次试：LiteLLM 把成本放在 `_hidden_params.response_cost`（非流式）、
    放在 `x-litellm-response-cost` 响应头、或者干脆没算。

    **算不出来就记 0，而不是猜一个数。** 预算熔断（CB）读的就是这一列，
    一个编出来的数字会让熔断在错误的时刻触发——那时候没人看得出是它错了。
    """
    hidden = (body.get("_hidden_params") or {}).get("response_cost")
    if hidden is not None:
        try:
            return float(hidden)
        except (TypeError, ValueError):
            pass
    raw = headers.get("x-litellm-response-cost") if headers else None
    if raw:
        try:
            return float(raw)
        except (TypeError, ValueError):
            pass
    return 0.0


def _model_name(headers, body: dict, fallback: str) -> str:
    """到底是哪个模型答的。

    LiteLLM 回三个跟模型有关的字段，实测只有一个可用：
      · `x-litellm-model-name` —— 真模型名；
      · `x-litellm-model-id`   —— 部署的哈希 id（能区分部署，人读不出来）；
      · `body["model"]`        —— 把请求里的**档位名**原样回声。

    记档位名等于没记（`spans.tier` 已经有这一列了），所以依次退到 id、再到档位。
    """
    if headers is None:
        return fallback
    return (
        headers.get("x-litellm-model-name")
        or headers.get("x-litellm-model-id")
        or body.get("model")
        or fallback
    )


def _chat(
    tier: str, system: str, user: str, max_tokens: int = MAX_TOKENS, api_key: str | None = None
) -> tuple[dict, object, int]:
    """打一次网关。成功返回 `(body, headers, latency_ms)`，失败抛异常。

    模型名不在这里出现：`tier` 是**档位名**，网关按 `config/litellm.yaml`
    把它映射成真模型（规格 §8 第 2 条）。所以换模型是改 yaml，不是改这个文件。

    `api_key` 是任务级虚拟 Key（`app/keys.py`）；不传就用 master key。区别只有一处：
    虚拟 Key 上带着这个任务的 `max_budget`，所以超预算时**网关**在发请求这一刻
    返回 400 —— 这是熔断，不是事后记账。master key 没有这个上限。
    """
    settings = get_settings()
    payload = {
        "model": tier,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": TEMPERATURE,
    }
    request = urllib.request.Request(
        settings.litellm_base_url.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key or settings.litellm_master_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    started = time.monotonic()
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:
            body = json.loads(response.read().decode("utf-8", "replace"))
            return body, response.headers, int((time.monotonic() - started) * 1000)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"网关 {exc.code}：{raw[:400]}") from exc


def ask(tier: str, system: str, user: str, *, api_key: str | None = None) -> tuple[str, Call]:
    """一次纯问答：拿正文和这次调用的账，不做产物、不判截断。

    给判断器（`app/judge.py` 的 Q8 评审）用。它和 `run_stage` 共用同一段
    `_chat` / `_usage` / `_cost` / `_model_name`，所以「记哪个模型名」「成本从
    哪个响应头读」这两件事只有一份实现——分开写两份，迟早有一份会漂。

    失败照常抛异常（`run_stage` 吞异常是因为阶段跑不动是一种正常结局；
    判断器跑不动则是门禁本身坏了，该让它显式地坏）。
    """
    body, headers, latency_ms = _chat(tier, system, user, api_key=api_key)
    choices = body.get("choices") or []
    content = ((choices[0].get("message") or {}).get("content") if choices else None) or ""
    call = Call(
        tier=tier, provider="litellm", model=_model_name(headers, body, tier),
        prompt_version="", prompt_sha256="",
        cost_usd=_cost(body, headers), latency_ms=latency_ms,
        status="ok", **_usage(body),
    )
    return content, call


def _split_files(content: str) -> tuple[str, list[Artifact]]:
    """从回复里切出 ` ```file: <相对路径> ` 代码块，其余部分留在文档里。

    这是 agent「写文件」能力的**代码端**。没有工具协议、没有第二个容器：模型把想写的
    文件写进回复，这里切出来，worker 再按该阶段的 rw 矩阵决定落不落盘。

    这里只做**形状**检查（必须是相对路径、不许 `..`）。权限判断不在这里：只有 worker
    知道这个阶段能写哪些目录，把它塞进解析器会让「谁能写哪里」散成两处。

    切出来的位置**留一行占位**，不是直接删掉：评审（Q8）看到的是切完之后的正文，
    直接删会让它以为「文档说了有文件、正文里却没有」，然后每一轮都驳同一件事——
    8 GiB 验收里 dev 阶段就是这么空转了 8 次。越界的块仍然整个删掉（不能在正文里
    留一句「已落盘」，那才是真正的谎话）。
    """
    files: list[Artifact] = []

    def _replacement(m: re.Match[str]) -> str:
        raw = m.group("path").strip().replace("\\", "/")
        parts = [p for p in raw.split("/") if p]
        if not raw or raw.startswith("/") or ".." in parts or "." in parts:
            return ""
        rel = "/".join(parts)
        body = m.group("body")
        if not body.endswith("\n"):
            body += "\n"
        files.append(Artifact(kind="file", name=rel, format="text", path=rel, content=body))
        return f"\n（文件块 {rel} 已切出，内容见附件）\n"

    docs = FILE_BLOCK_RE.sub(_replacement, content)
    return (docs if docs.strip() else content), files


def run_stage(
    io: StageIO, prompt_rel: str, *, max_tokens: int | None = None, api_key: str | None = None
) -> tuple[StageResult, list[Call]]:
    """跑一个阶段。返回 `(结果, 这次发生的所有外部调用)`。

    这个函数**不抛**（除非 prompt 本身就坏了）：一个阶段跑不动是流水线的正常
    结局之一（`StageResult.status` 里有 `fail` 和 `blocked` 就是为它准备的），
    把它变成异常只会让 worker 多一层没有信息的 try。

    `max_tokens` 由模板按阶段给，不给就用 `MAX_TOKENS`。它必须是**这个阶段
    自己的**数字，因为同一个上限罩住推理档和对话档只能二选一。

    `api_key` 是这个任务的虚拟 Key（带 `max_budget`）。预算用光时网关回 400，
    下面的 `except` 会把它变成一次 `status="error"` 的失败调用 —— **这一阶段
    不会跑完才被发现超支**，它压根没跑成。
    """
    limit = max_tokens or MAX_TOKENS
    system, version, sha256 = prompts.load(prompt_rel)
    user = _user_message(io)

    try:
        body, headers, latency_ms = _chat(io.tier, system, user, limit, api_key=api_key)
    except Exception as exc:  # noqa: BLE001 —— 网络/网关/超时都归到一次失败调用
        call = Call(
            tier=io.tier, provider="litellm", model=io.tier,
            prompt_version=version, prompt_sha256=sha256,
            tokens_in=0, tokens_out=0, reasoning_tokens=0, cost_usd=0.0,
            latency_ms=0, status="error", error=f"{type(exc).__name__}: {exc}",
        )
        return (
            StageResult(status="fail", cost_usd=0.0, note=f"调用失败：{call.error}"),
            [call],
        )

    usage = _usage(body)
    call = Call(
        tier=io.tier, provider="litellm", model=_model_name(headers, body, io.tier),
        prompt_version=version, prompt_sha256=sha256,
        cost_usd=_cost(body, headers), latency_ms=latency_ms,
        status="ok", **usage,
    )

    choices = body.get("choices") or []
    content = ((choices[0].get("message") or {}).get("content") if choices else None) or ""
    finish = choices[0].get("finish_reason") if choices else None

    if not content.strip():
        # 空答复不是「模型没什么可说」，而是这次调用没产出可用结果。
        # 把它当成功会在下游变成一份空文档，而空文档过不了任何一条验收标准——
        # 于是故障会推迟到更难定位的地方才出现。
        note = (
            f"模型返回空内容（finish_reason={finish}，"
            f"reasoning_tokens={usage['reasoning_tokens']}）。"
            "推理 token 也计入 max_tokens，预算不够时就是这个样子。"
        )
        return StageResult(status="fail", cost_usd=call.cost_usd, note=note), [call]

    if finish == "length":
        # 砍在半句上的文档**看起来是完整的**：它有标题、有章节、有结论的语气，
        # 只是末尾少了一截，而下游阶段会把它当既定前提继续往上盖。这和空内容是
        # 同一类错误，只是更难发现，所以处置也一样：判失败，让人看见。
        note = (
            f"产物被 max_tokens={limit} 截断（finish_reason=length，"
            f"reasoning_tokens={usage['reasoning_tokens']}）。这份文档是半截的，"
            "不能当初成品交给下一阶段。"
        )
        if content.strip():
            # 把半截正文带回去：下一轮要修的就是「写短一点」，模型需要看见它砍在哪。
            note += "\n\n上一版被截断的内容（供你压缩改写，不要照抄）：\n" + content[:4000]
        return StageResult(status="fail", cost_usd=call.cost_usd, note=note), [call]

    docs, files = _split_files(content)
    artifacts = [
        Artifact(kind="document", name=f"{io.stage}.md", format="md",
                 content=docs.strip() + "\n")
    ]
    artifacts.extend(files)
    note = f"{len(content)} 字符，finish_reason={finish}"
    if files:
        note += f"，另带 {len(files)} 个文件"
    return (
        StageResult(
            status="pass",
            artifacts=artifacts,
            cost_usd=call.cost_usd,
            note=note,
        ),
        [call],
    )
