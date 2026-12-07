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

import contextvars
import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Callable

from . import prompts, tools as tools_registry
from .config import get_settings
from .contract import Artifact, StageIO, StageResult

# 每个请求带上任务坐标，LiteLLM 会把它写进 spend logs（按阶段对账就靠它）。
_SPEND_META: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "spend_meta", default=None
)


def set_spend_meta(meta: dict | None) -> None:
    """设定本次调用要带上的账本坐标；None 表示清空（冒烟用）。"""
    _SPEND_META.set(meta)


def _spend_headers() -> dict:
    meta = _SPEND_META.get()
    if not meta:
        return {}
    return {"x-litellm-spend-logs-metadata": json.dumps(meta, ensure_ascii=False)}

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
    handoffs = io.handoffs or {}
    if handoffs:
        # P3：交接页是「结论 + 证据位置」，比上一阶段正文短得多、也稳得多。
        # 每页都带，但整体设一个上限——真超了说明该让上游写薄一点，不是往这里堆。
        room, block = 8000, ["上游交接页（`notes/handoff-*.md`，把它们当既定前提）："]
        for stage, text in handoffs.items():
            if room <= 0:
                block.append("（还有交接页因字数预算未附上：去任务目录 notes/ 下读）")
                break
            chunk = text[: min(room, 3000)]
            room -= len(chunk)
            block.append(f"### {stage}\n\n{chunk.strip()}")
        parts.append("\n\n".join(block))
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


def _post(
    tier: str,
    messages: list[dict],
    max_tokens: int = MAX_TOKENS,
    *,
    api_key: str | None = None,
    tools: list[dict] | None = None,
) -> tuple[dict, object, int]:
    """打一次网关。唯一的 HTTP 出口——单轮与工具循环都走这里。

    分成 `_post` / `_chat` 两层是因为工具循环要自己管 `messages`：复述一遍
    URL、鉴权头、错误措辞，两份迟早会漂（比如一边把 400 的原文截到 400 字符、
    另一边忘了截）。
    """
    settings = get_settings()
    payload: dict = {
        "model": tier,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": TEMPERATURE,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    request = urllib.request.Request(
        settings.litellm_base_url.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key or settings.litellm_master_key}",
            "Content-Type": "application/json",
            **_spend_headers(),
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


def _chat(
    tier: str, system: str, user: str, max_tokens: int = MAX_TOKENS, api_key: str | None = None
) -> tuple[dict, object, int]:
    """一次单轮问答。模型名不在这里出现：`tier` 是档位名，网关按 yaml 映射真模型。

    `api_key` 是任务级虚拟 Key（`app/keys.py`）；不传就用 master key。区别只有一处：
    虚拟 Key 上带着这个任务的 `max_budget`，所以超预算时**网关**在发请求这一刻
    返回 400 —— 这是熔断，不是事后记账。master key 没有这个上限。
    """
    return _post(
        tier,
        [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        max_tokens,
        api_key=api_key,
    )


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
    io: StageIO,
    prompt_rel: str,
    *,
    max_tokens: int | None = None,
    api_key: str | None = None,
    extra_system: str | None = None,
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
    if extra_system:
        # 只追加、不改 sha256：`extra_system` 是运行时事实（比如当前比赛的口径），
        # 不是提示词文件的一部分——把它混进 sha256 会让同一份 prompt 每次 hash 都不同。
        system = system + "\n\n" + extra_system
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

    call = _record_call(io, body, headers, latency_ms, version, sha256)
    return _finish(io, body, limit, call), [call]


def _record_call(io: StageIO, body: dict, headers, latency_ms: int,
                 version: str, sha256: str) -> Call:
    """把一次网关响应的账记成 `Call`（token、成本、模型名）。"""
    usage = _usage(body)
    return Call(
        tier=io.tier,
        provider="litellm",
        model=_model_name(headers, body, io.tier),
        prompt_version=version,
        prompt_sha256=sha256,
        tokens_in=usage["tokens_in"],
        tokens_out=usage["tokens_out"],
        reasoning_tokens=usage["reasoning_tokens"],
        cost_usd=_cost(body, headers),
        latency_ms=latency_ms,
        status="ok",
    )


# DSH 走它自己的 provider（`llm-pi-ai` → LiteLLM），app 拿不到 LiteLLM 的
# `x-litellm-response-cost` 头，所以按 token 估一个价：deepseek-chat 的公开价，
# 只在 runner 没回 cost 时兜底。单位是美元 / 百万 token。
_DSH_PRICE_IN = 0.27
_DSH_PRICE_OUT = 1.10
_DSH_PRICE_CACHE = 0.07


def _dsh_cost(tokens_in: int, tokens_out: int, cached_in: int = 0) -> float:
    fresh = max(0, int(tokens_in) - int(cached_in))
    return round(
        fresh * _DSH_PRICE_IN / 1e6
        + int(cached_in) * _DSH_PRICE_CACHE / 1e6
        + int(tokens_out) * _DSH_PRICE_OUT / 1e6,
        6,
    )


def _collect_artifacts(
    task_dir: str, dirs, *, limit_files: int = 40, limit_bytes: int = 200_000
) -> list[Artifact]:
    """把 DSH 直接写进盘的文件收成产物。

    为什么需要这一步：`agent: llm` 只能把文件写进回复的 ```file 块里，所以
    `_split_files` 就够了；DSH 有 write 工具，**文件已经在盘上**，正文里通常只剩
    「我写了哪些文件」的说明。2026-11-07 的 #575 就是这么烧掉 $0.49 的——评审 Q8
    看到正文里没有产物，判「文档正文为空」，然后循环重试。

    只收这一阶段 rw 的目录（`dirs`），跳过缓存与版本库；每个文件截断到 `limit_bytes`，
    总量按 `limit_files` 收口，超出不再追加（宁少不错）。
    """
    base = Path(task_dir)
    wanted = [str(d).strip("/") for d in (dirs or []) if str(d).strip("/")]
    if not wanted:
        return []
    picks: list[Artifact] = []
    for name in wanted:
        top = base / name
        if not top.is_dir():
            continue
        for path in sorted(top.rglob("*")):
            if len(picks) >= limit_files:
                return picks
            if not path.is_file():
                continue
            rel = path.relative_to(base).as_posix()
            if any(part in {".git", "__pycache__", "node_modules", ".pytest_cache"} for part in path.parts):
                continue
            try:
                raw = path.read_bytes()[:limit_bytes]
                content = raw.decode("utf-8", errors="replace")
            except OSError:
                continue
            picks.append(
                Artifact(
                    kind="file",
                    name=rel,
                    format=path.suffix.lstrip(".") or "txt",
                    path=rel,
                    content=content,
                )
            )
    return picks


def run_stage_dsh(
    io: StageIO,
    prompt_rel: str,
    *,
    task_dir: str,
    dirs: list[str] | None = None,
    timeout_s: int = 1200,
) -> tuple[StageResult, list[Call]]:
    """第三条路：把整个阶段交给 DSH 会话执行（`templates` 里写 `agent: dsh`）。

    与另外两条路的边界：**只换「谁来干活」，不换契约**。输入还是 `StageIO`，
    输出还是 `StageResult`（正文 + ```file 块拆出来的产物），门禁、记账、审批、
    急停全在 worker 里，跟 `agent: llm` 完全一样。

    DSH 跑在独立 sidecar（`sidecar/dsh-runner`）里，因为它的 shell 不能落在带挂载
    矩阵的 app 容器里——那样「只读挂载」就只是一句注释。

    `dsh-runner` 没起、或者它回了错，都变成一次失败的 `Call`（status="error"），
    而不是抛异常：阶段失败是流水线的正常结局，让上面的路由表去处理。
    """
    system, version, sha256 = prompts.load(prompt_rel)
    user = _user_message(io)
    endpoint = (os.environ.get("DSH_RUNNER_URL") or "http://dsh-runner:8011").rstrip("/")
    payload = json.dumps(
        {
            "prompt": user,
            "system": system,
            "cwd": str(task_dir),
            "task_id": io.task_id,
            "stage": io.stage,
            "timeout_s": max(30, int(timeout_s)),
        }
    ).encode("utf-8")

    started = time.monotonic()
    try:
        req = urllib.request.Request(
            endpoint + "/run",
            data=payload,
            headers={"Content-Type": "application/json", **_spend_headers()},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=max(30, int(timeout_s)) + 30) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 —— 没起、超时、协议不符都归一次失败调用
        call = Call(
            tier=io.tier, provider="dsh", model="dsh",
            prompt_version=version, prompt_sha256=sha256,
            tokens_in=0, tokens_out=0, reasoning_tokens=0, cost_usd=0.0,
            latency_ms=int((time.monotonic() - started) * 1000), status="error",
            error=f"{type(exc).__name__}: {exc}",
        )
        return (
            StageResult(status="fail", cost_usd=0.0, note=f"dsh-runner 调不通：{call.error}"),
            [call],
        )

    latency_ms = int((time.monotonic() - started) * 1000)
    text = str(body.get("text") or "")
    tools_used = int(body.get("tools") or 0)
    tokens_in = int(body.get("tokens_in") or 0)
    tokens_out = int(body.get("tokens_out") or 0)
    cached_in = int(body.get("cached_in") or 0)
    # 成本只有一个来源：按 token 估。runner 不回 cost（DSH 自己握着 provider 的账），
    # LiteLLM 的 cost 头也到不了这里。**不要**再读 body 的 cost_usd：2026-11-08 的
    # #577 里 span 304 记成 $1.24，按同一条公式只有 $0.09，差 13.7 倍且比例不固定，
    # 说明那个值来路不明。宁可用可复算的估算，并在 note 里写清用了哪几个数。
    cost = _dsh_cost(tokens_in, tokens_out, cached_in)
    call = Call(
        tier=io.tier, provider="dsh", model=str(body.get("model") or "dsh"),
        prompt_version=version, prompt_sha256=sha256,
        tokens_in=tokens_in, tokens_out=tokens_out,
        reasoning_tokens=0, cost_usd=cost, latency_ms=latency_ms,
        status="ok" if body.get("ok") else "error",
        error=None if body.get("ok") else str(body.get("error") or "dsh 返回失败")[:400],
    )
    if not body.get("ok"):
        return StageResult(status="fail", cost_usd=cost, note=f"dsh 失败：{call.error}"), [call]

    # 产物两条来路都收：正文里的 ```file 块（llm 路的老规矩）＋ 盘上真实文件
    # （DSH 用 write 工具直接落盘的，正文里通常只有说明）。
    prose, artifacts = _split_files(text)
    seen = {a.name for a in artifacts}
    for extra in _collect_artifacts(task_dir, dirs):
        if extra.name not in seen:
            artifacts.append(extra)
    return (
        StageResult(
            status="pass",
            artifacts=artifacts,
            cost_usd=cost,
            note=f"dsh 跑了 {tools_used} 次工具；tokens {tokens_in}/{tokens_out}"
                 f"（cache {cached_in}）；正文 {len(prose)} 字符；盘上产物 {len(artifacts)} 份",
        ),
        [call],
    )


def _finish(io: StageIO, body: dict, limit: int, call: Call) -> StageResult:
    """把最后一轮的回复变成 `StageResult`。单轮与工具循环共用这一份判断。

    空内容、被 `max_tokens` 砍断都算「没交付」，理由写在下面两处注释里。
    两份实现（各写一遍）迟早会漂到「工具循环把半截文档当成功交出去」。
    """
    usage = _usage(body)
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
        return StageResult(status="fail", cost_usd=call.cost_usd, note=note)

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
        return StageResult(status="fail", cost_usd=call.cost_usd, note=note)

    docs, files = _split_files(content)
    artifacts = [
        Artifact(kind="document", name=f"{io.stage}.md", format="md",
                 content=docs.strip() + "\n")
    ]
    artifacts.extend(files)
    note = f"{len(content)} 字符，finish_reason={finish}"
    if files:
        note += f"，另带 {len(files)} 个文件"
    return StageResult(
        status="pass",
        artifacts=artifacts,
        cost_usd=call.cost_usd,
        note=note,
    )


# ---------------------------------------------------------------- 工具循环（A 步）

# 轮次用完后**强制收尾**：这时不再给工具，让它把已经看到的东西交出来。
# 不这么做的话，模型会在「我还想再看一个文件」里把预算烧完，然后什么都不交。
AGENT_LAST_ROUND = (
    "工具轮次用完了，现在不要再请求任何工具。基于你已经看到的内容，直接交付这个阶段"
    "的产物；要写文件就照旧写 ```file: <路径> 代码块。"
)

DEFAULT_TOOL_ROUNDS = 6


def tool_rounds() -> int:
    """一轮阶段最多允许几次「模型 → 工具 → 模型」。0 = 关掉工具循环（回到单轮）。"""
    raw = os.environ.get("MAX_TOOL_ROUNDS")
    try:
        value = int(raw) if raw not in (None, "") else DEFAULT_TOOL_ROUNDS
    except (TypeError, ValueError):
        return DEFAULT_TOOL_ROUNDS
    return max(0, value)


def run_subagent(io: StageIO, role: str, brief: str, *, api_key: str | None = None,
                 max_tokens: int = 2000) -> tuple[str, float]:
    """子代理：一次**独立上下文**的调用，只回 JSON，不带工具、不带父会话历史。

    为什么是「一次调用」而不是「另一个 agent 循环」：这一件要解决的是「让一个
    没被上一轮说服污染的眼睛看一遍交付物」，它的价值来自**上下文隔离**，不是
    来自更大的行动力。给它工具，它就会开始改文件，然后就变成第二个写手——
    那时候「谁负责」这件事就没了。
    """
    if role != "review":
        return (f'{{"error":"未知角色 {role}，目前只有 review"}}', 0.0)
    system = (
        "你是独立评审。只回答 JSON，不要寒暄。"
        '格式：{"verdict":"pass|fail","issues":[{"where":"文件或位置","what":"问题","why":"为什么算问题"}],'
        '"evidence":["你依据的原文位置"]}'
        "问题按严重程度排序；没有问题时 issues 为空数组。"
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": brief},
    ]
    call_io = replace(io, stage=f"{io.stage}/review")
    try:
        body, headers, latency_ms = _post(call_io.tier, messages, max_tokens, api_key=api_key)
    except Exception as exc:  # noqa: BLE001
        return (f'{{"error":"子代理调用失败：{type(exc).__name__}: {exc}"}}', 0.0)
    call = _record_call(call_io, body, headers, latency_ms, "subagent-review", "")
    choices = body.get("choices") or []
    text = ((choices[0].get("message") if choices else {}) or {}).get("content") or ""
    return (text, call.cost_usd)


def run_stage_agent(
    io: StageIO,
    prompt_rel: str,
    *,
    tool_names: list[str] | tuple[str, ...],
    root: Path,
    max_tokens: int | None = None,
    api_key: str | None = None,
    rounds: int | None = None,
    before_round: Callable[[], str | None] | None = None,
    on_tool: Callable[[dict], None] | None = None,
    ctx: dict | None = None,
) -> tuple[StageResult, list[Call]]:
    """带只读工具的阶段循环。与 `run_stage` 并列，不替换它。

    为什么另写一个函数而不是给 `run_stage` 加参数：那条路是「一次调用」，它是
    这条路的对照组。混成一个函数以后，回滚就不是「把模板里的 tools 清空」，
    而是「在同一个函数里改一个 if」——灰度全靠一个开关的话，那个开关必须显眼。

    三条纪律（`work-as-team-plan-design/docs/target-agentification.md` §7）：

    1. **验证不在这里**：循环交出的产物照旧过门禁，`status` 只表示「有没有交出东西」；
    2. **每轮前查一次**：`before_round()` 返回一句话就立刻停（急停旗／预算都在 worker 那边查）；
    3. **工具错误原样回模型**：`tools.execute` 把异常变成带 `isError` 的文本，同时
       `on_tool` 落一次账——不许被模型吞掉，也不许被这层吞掉。

    返回形状与 `run_stage` 一致（`(结果, 每一次模型调用的账)`），所以 worker 那边
    只是换一个函数名；工具调用自己的账走 `on_tool`，因为工具不花 HTTP 的钱，
    但会读文件，得单独看得见。
    """
    limit = max_tokens or MAX_TOKENS
    budget_rounds = tool_rounds() if rounds is None else max(0, rounds)
    system, version, sha256 = prompts.load(prompt_rel)
    messages: list[dict] = [
        {"role": "system", "content": system},
        {"role": "user", "content": _user_message(io)},
    ]
    specs = tools_registry.spec(list(tool_names))
    # 子代理入口由这一层注入：工具层不认识模型，也不该认识。
    if ctx is not None:
        sink = ctx.setdefault("cost_sink", [])

        def _delegate(role: str, brief: str) -> tuple[str, float]:
            text, cost = run_subagent(io, role, brief, api_key=api_key)
            sink.append(cost)
            return text, cost

        ctx.setdefault("delegate", _delegate)
    # run / check 的「能跑什么」由模板决定，不在工具描述里写死（换了模板就该跟着变）。
    # 这里把它作为一条附注塞进系统消息：模型看不到这份名单，只会拿工具名去撞。
    allowed: list[str] = []
    if ctx:
        if ctx.get("allowed_commands"):
            allowed.append("本阶段允许的命令（run）：" + "、".join(ctx["allowed_commands"]))
        if ctx.get("allowed_checks"):
            allowed.append("本阶段允许的自检门禁（check）：" + "、".join(ctx["allowed_checks"]))
    if allowed:
        messages.insert(1, {"role": "system", "content": "\n".join(allowed)})
    calls: list[Call] = []
    total_cost = 0.0
    used = 0

    for index in range(1, budget_rounds + 1):
        if before_round is not None:
            reason = before_round()
            if reason:
                return (
                    StageResult(
                        status="blocked",
                        cost_usd=total_cost,
                        note=f"第 {index} 轮之前停下：{reason}",
                    ),
                    calls,
                )
        try:
            body, headers, latency_ms = _post(
                io.tier, messages, limit, api_key=api_key, tools=specs
            )
        except Exception as exc:  # noqa: BLE001 —— 与 run_stage 同样处置
            call = Call(
                tier=io.tier, provider="litellm", model=io.tier,
                prompt_version=version, prompt_sha256=sha256,
                tokens_in=0, tokens_out=0, reasoning_tokens=0, cost_usd=0.0,
                latency_ms=0, status="error", error=f"{type(exc).__name__}: {exc}",
            )
            calls.append(call)
            total_cost += call.cost_usd
            return (
                StageResult(status="fail", cost_usd=total_cost, note=f"调用失败：{call.error}"),
                calls,
            )

        call = _record_call(io, body, headers, latency_ms, version, sha256)
        calls.append(call)
        total_cost += call.cost_usd

        choices = body.get("choices") or []
        message = (choices[0].get("message") if choices else {}) or {}
        wanted = message.get("tool_calls") or []

        if not wanted:
            result = _finish(io, body, limit, call)
            return replace(
                result,
                cost_usd=total_cost,
                note=f"{result.note}；工具 {used} 次、模型 {len(calls)} 轮",
            ), calls

        # 把模型的「我想调工具」原样放回上下文，再逐条塞结果。顺序不能乱：
        # OpenAI 协议里 tool 消息必须紧跟在带 tool_calls 的 assistant 消息后面。
        messages.append(
            {
                "role": "assistant",
                "content": message.get("content") or "",
                "tool_calls": wanted,
            }
        )
        for slot in wanted:
            name = ((slot.get("function") or {}).get("name")) or ""
            raw_args = ((slot.get("function") or {}).get("arguments")) or "{}"
            try:
                parsed = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
                if not isinstance(parsed, dict):
                    raise ValueError("arguments 必须是 JSON 对象")
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                parsed = {}
                text, failed, truncated = f"参数不是合法 JSON：{exc}", True, False
            else:
                text, failed, truncated = tools_registry.execute(name, parsed, root, ctx)
            used += 1
            if on_tool is not None:
                on_tool(
                    {
                        "round": index,
                        "tool": name,
                        "args": parsed,
                        "ok": not failed,
                        "bytes": len(text),
                        "truncated": truncated,
                        "output": text,
                    }
                )
            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": slot.get("id") or f"call_{index}_{used}",
                    "content": text,
                }
            )

        # `finish` 是把剩下的轮次让给「写交付物」：模型说工具活完了，就不再
        # 给它调工具的机会，直接走收尾那一轮。
        if (ctx or {}).get("finished"):
            break

    # 轮次用完：收尾这一轮不给工具，只要求它交东西。
    messages.append({"role": "user", "content": AGENT_LAST_ROUND})
    if before_round is not None:
        reason = before_round()
        if reason:
            return (
                StageResult(
                    status="blocked", cost_usd=total_cost, note=f"收尾之前停下：{reason}"
                ),
                calls,
            )
    try:
        body, headers, latency_ms = _post(io.tier, messages, limit, api_key=api_key)
    except Exception as exc:  # noqa: BLE001
        return (
            StageResult(
                status="fail", cost_usd=total_cost,
                note=f"工具轮次用完，收尾那次调用失败：{type(exc).__name__}: {exc}",
            ),
            calls,
        )
    call = _record_call(io, body, headers, latency_ms, version, sha256)
    calls.append(call)
    total_cost += call.cost_usd
    result = _finish(io, body, limit, call)
    return replace(
        result,
        cost_usd=total_cost,
        note=f"{result.note}；工具 {used} 次、模型 {len(calls)} 轮（轮次用完后收尾）",
    ), calls
