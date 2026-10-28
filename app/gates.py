"""规格 §3.3：把 `config/gates.yaml` 变成真实的执行。

**三种结局，不是两种**：pass / fail / skip。理由见 `db/migrations/001_schema.sql` 里
`gate_runs` 的注释——「不适用」既不是通过也不是失败，压成任何一个都是撒谎。

这个模块管**命令门禁**（Q1–Q7）与**文本扫描门禁**（`scan`，例如 Kaggle 的
`no-lb-read`：代码里不许出现 leaderboard 访问）。Q8 的 LLM 评审要网关和提示词、Q9 的阈值判定
只是把前八条合成一个结论，两者都在 `app/judge.py`——和这里分开，是因为它们不碰沙箱，
而这里只碰沙箱。

设计立场：
  - 门禁是数据。加一条门禁只改 `config/gates.yaml`，不改这个文件。
  - 门禁跑在 agent 沙箱里，不是 app 容器里。被检查的代码是模型写的，它应该在那个
    没有数据库连接串、没有网关主 Key 的容器里被检查（app/sandbox.py 的同一套矩阵）。
  - 这个模块**不写库**。它返回结果列表，由调用方（worker）落 `gate_runs`——和
    `agent.run_stage` 一样的分工：跑是跑，记账是记账。
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import yaml

from . import competitions, registry, sandbox
from .contract import TIERS

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
GATES_YAML = CONFIG_DIR / "gates.yaml"

KINDS = ("command", "llm", "threshold", "scan")
DEFAULT_TIMEOUT_S = 180   # 单条门禁。radon/pytest 在大仓库上会慢，但 3 分钟够不上任何真实项目
OUTPUT_LIMIT = 4000       # 落库的尾巴。完整输出在容器日志里，这里只留能定位问题的那一段
SCAN_FILE_LIMIT = 400_000 # 单个文件最多读这么多字符。扫描要的是「有没有那个词」，不是全文
SCAN_HITS_PER_PATTERN = 3 # 每个模式最多报三处，够定位了


class GateError(RuntimeError):
    """gates.yaml 不合法。和 TemplateError 一样：宁可起不来，也不要带病跑。"""


def _safe_rel(value: object, where: str) -> str:
    """`applies` 里只允许工作区下的一级/多级相对路径。

    这些字符串会被拼进宿主路径去判断「文件在不在」，所以 `..` 和绝对路径必须挡在
    这里——和 app/prompts.py、app/templates.py 是同一条边界，理由也一样：配置是
    可以被人改的，代码不能假设它守规矩。
    """
    if not isinstance(value, str) or not value.strip():
        raise GateError(f"{where} 必须是非空字符串")
    p = value.strip().strip("/")
    if p in ("", ".") or p.startswith("/") or ".." in Path(p).parts or "\\" in p:
        raise GateError(f"{where} 只能写工作区下的相对路径，收到 {value!r}")
    return p


def _validate(doc: object, source: str) -> dict:
    if not isinstance(doc, dict):
        raise GateError(f"{source}: 顶层必须是映射")
    gates = doc.get("gates")
    if not isinstance(gates, list) or not gates:
        raise GateError(f"{source}: gates 必须是非空数组")

    known = {b.id: b for b in registry.BOXES if b.kind == "gate"}
    seen: set[str] = set()
    for i, raw in enumerate(gates):
        where = f"{source}.gates[{i}]"
        if not isinstance(raw, dict):
            raise GateError(f"{where}: 必须是映射")
        gid = raw.get("id")
        if not isinstance(gid, str) or not gid:
            raise GateError(f"{where}.id 必须是字符串")
        if gid in seen:
            raise GateError(f"{where}.id 重复：{gid}")
        seen.add(gid)

        # 门禁在卡片墙上点亮哪一个盒子。默认就是它自己（Q1…Q10 与盒子同名），
        # 但**领域门禁**（例如 Kaggle 的 no-lb-read）不是流程图上的盒子：规格 §9
        # 不允许模板引入新盒子。这类门禁必须显式声明 `box:`，说明它的结论算在
        # 哪一层——否则它在墙上没有位置，人在控制台永远看不见它在干活。
        box = raw.get("box") or gid
        if not isinstance(box, str) or box not in known:
            raise GateError(
                f"{where}: box={box!r} 不是 registry 里的 gate 盒子"
                f"（{gid!r} 不是盒子名，所以这类门禁必须写 box: <盒子 id>）"
            )
        raw["box"] = box
        if not isinstance(raw.get("name"), str) or not raw["name"].strip():
            raise GateError(f"{where}.name 必须是非空字符串")

        kind = raw.get("kind")
        if kind not in KINDS:
            raise GateError(f"{where}.kind 必须是 {KINDS} 之一，收到 {kind!r}")

        applies = raw.get("applies") or []
        if not isinstance(applies, list):
            raise GateError(f"{where}.applies 必须是数组")
        raw["applies"] = [_safe_rel(a, f"{where}.applies") for a in applies]

        fio = raw.get("fail_if_output", False)
        if not isinstance(fio, bool):
            raise GateError(f"{where}.fail_if_output 必须是布尔")
        raw["fail_if_output"] = fio

        if kind == "command":
            cmd = raw.get("command")
            if not isinstance(cmd, list) or not cmd or not all(isinstance(c, str) and c for c in cmd):
                raise GateError(f"{where}.command 必须是非空字符串数组")
        elif kind == "llm":
            tier = raw.get("tier", "judge")
            if tier not in TIERS:
                raise GateError(f"{where}.tier 必须是 {TIERS} 之一，收到 {tier!r}")
            raw["tier"] = tier
        elif kind == "scan":
            pats = raw.get("patterns")
            if not isinstance(pats, list) or not pats:
                raise GateError(f"{where}.patterns 必须是非空字符串数组")
            for pat in pats:
                if not isinstance(pat, str) or not pat.strip():
                    raise GateError(f"{where}.patterns 里有空模式")
                try:
                    re.compile(pat)
                except re.error as exc:
                    # 正则在加载期编译一次。跑到一半才炸的话，那条门禁会变成
                    # 「永远 pass」——比没有它更糟。
                    raise GateError(f"{where}.patterns 里的 {pat!r} 不是合法正则：{exc}") from exc
        else:  # threshold
            req = raw.get("requires")
            if not isinstance(req, list) or not req:
                raise GateError(f"{where}.requires 必须是非空数组")
            unknown = [r for r in req if r not in seen and r != gid]
            if unknown:
                # 只能引用**在它之前**声明的门禁：门禁集是一个有方向的序列，
                # 允许向前引用会让「先跑谁」变得需要拓扑排序，而这里没有那个必要。
                raise GateError(f"{where}.requires 引用了未声明或后置的门禁：{unknown}")

    return doc


def load(path: Path | None = None) -> dict:
    """读并校验门禁集。每次都读盘：这个文件是给人改的，缓存只会让改动看起来没生效。"""
    p = Path(path or GATES_YAML)
    if not p.exists():
        raise GateError(f"门禁集不存在：{p}")
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise GateError(f"{p}: YAML 解析失败：{exc}") from exc
    return _validate(doc, str(p))


def gate(gate_id: str, path: Path | None = None) -> dict:
    for g in load(path)["gates"]:
        if g["id"] == gate_id:
            return g
    raise GateError(f"没有这条门禁：{gate_id}")


def applicable(g: dict, task_dir: Path) -> tuple[bool, str]:
    """`applies` 声明的是「这条门禁在什么情况下才有意义」。

    判断放在宿主侧而不是容器里：容器启动要约 2 秒，而这个问题读一下目录就有答案。
    目录空也算不适用——`pytest` 在一个空目录上退出 5（没收集到用例），那不是质量失败。
    """
    for rel in g.get("applies") or []:
        target = task_dir / rel
        if target.is_file():
            return True, ""
        if target.is_dir() and any(target.iterdir()):
            return True, ""
    if not g.get("applies"):
        return True, ""
    return False, "没有可检查的内容：" + "、".join(g["applies"])


def _evaluate(g: dict, exit_code: int, output: str) -> str:
    """一条门禁的裁决。只看两件事：退出码，以及（可选的）有没有输出。

    `fail_if_output` 的存在是因为 radon 和 bandit 这类工具用**输出**而不是退出码
    表达「有问题」。不给这个开关，Q6/Q7 就永远通过——一个永远通过的门禁比没有门禁
    更糟，它会让人以为这里被检查过了。
    """
    if g.get("fail_if_output") and output.strip():
        return "fail"
    return "pass" if exit_code == 0 else "fail"


def run_one(g: dict, *, task_id: int, mounts: dict, timeout: float | None = None) -> dict:
    """跑一条命令门禁。沙箱起不来会抛 SandboxError，由调用方决定怎么处置。"""
    started = time.monotonic()
    got = sandbox.run(
        task_id, mounts, command=list(g["command"]),
        timeout=timeout or DEFAULT_TIMEOUT_S,
        extra_env=competitions.sandbox_env(),
    )
    seconds = round(time.monotonic() - started, 2)
    output = (got.get("output") or "").strip()
    exit_code = int(got.get("exit_code") or 0)
    result = _evaluate(g, exit_code, output)
    return {
        "gate": g["id"],
        "box": g.get("box") or g["id"],
        "name": g["name"],
        "kind": g["kind"],
        "command": " ".join(g.get("command") or []),
        "exit_code": exit_code,
        "result": result,
        "output": output[-OUTPUT_LIMIT:],
        "seconds": seconds,
    }


def _texts(task_dir: Path, applies: list[str], documents: tuple[str, ...]) -> list[tuple[str, str]]:
    """要扫描的 (来源标签, 正文)。

    来源有两处：`applies` 声明的工作区路径（模型写的代码），和这一阶段的文档
    （模型写的结论）。两处都要看——「代码去拉 leaderboard」与「答案里写着
    『按 LB 调了参数』」是同一件事的两种形态。
    """
    out: list[tuple[str, str]] = []
    for rel in applies:
        target = task_dir / rel
        files = [target] if target.is_file() else sorted(
            p for p in target.rglob("*") if p.is_file()
        ) if target.is_dir() else []
        for f in files:
            try:
                out.append(
                    (str(f.relative_to(task_dir)), f.read_text(encoding="utf-8", errors="replace")[:SCAN_FILE_LIMIT])
                )
            except OSError:
                continue  # 二进制/权限问题：扫不了就不扫，不要因此判失败
    for i, doc in enumerate(documents):
        if doc:
            out.append((f"document[{i}]", doc[:SCAN_FILE_LIMIT]))
    return out


def scan_one(g: dict, *, task_dir: Path, documents: tuple[str, ...] = ()) -> dict:
    """跑一条 `scan` 门禁：在声明的文本里找模式，命中就失败。

    判据只有一条：**声明过的词出现了没有**。所以 `applies` 要写得保守——把
    文档也算进去的门禁很容易被「我们不看 LB」这种句子误伤。这条的写法是只扫
    代码，文档里讨论「不看 leaderboard」是合法的、也是必要的。
    """
    started = time.monotonic()
    applies = g.get("applies") or []
    sources = _texts(task_dir, applies, documents)
    seconds = round(time.monotonic() - started, 2)

    base = {
        "gate": g["id"],
        "box": g.get("box") or g["id"],
        "name": g["name"],
        "kind": "scan",
        "command": "scan " + " ".join(g.get("patterns") or []),
        "seconds": seconds,
    }

    if not sources:
        return {**base, "exit_code": None, "result": "skip",
                "output": "没有可扫描的文本：" + ("、".join(applies) or "（未声明 applies）")}

    hits: list[str] = []
    for pattern in g.get("patterns") or []:
        rx = re.compile(pattern, re.IGNORECASE)
        per_pattern = 0
        for label, text in sources:
            for lineno, line in enumerate(text.splitlines(), 1):
                if per_pattern >= SCAN_HITS_PER_PATTERN:
                    break
                if rx.search(line):
                    hits.append(f"{label}:{lineno}: {line.strip()[:160]}  ← /{pattern}/")
                    per_pattern += 1
            if per_pattern >= SCAN_HITS_PER_PATTERN:
                break

    if hits:
        return {**base, "exit_code": 1, "result": "fail",
                "output": ("命中 %d 处：\n" % len(hits) + "\n".join(hits))[:OUTPUT_LIMIT]}
    return {**base, "exit_code": 0, "result": "pass",
            "output": f"扫了 {len(sources)} 处文本，没有出现" + "、".join(
                f"/{p}/" for p in (g.get("patterns") or []))}


def run(
    gate_ids: list[str],
    *,
    task_id: int,
    mounts: dict,
    task_dir: Path,
    iteration: int = 0,
    stop_on_fail: bool = True,
    path: Path | None = None,
    documents: tuple[str, ...] = (),
) -> list[dict]:
    """按顺序跑命令与扫描门禁。`llm` / `threshold` 那两种会被跳过（不归这个模块管）。

    `stop_on_fail=True` 对应规格里那条箭头链（Q1 → Q2 → … → Q9）：第一条失败就把
    结论定了，后面的不再跑。省的不是时间，是**误导**——一份「格式化都没过」的代码上
    再跑六条门禁，会让人以为问题有七个。
    """
    by_id = {g["id"]: g for g in load(path)["gates"]}
    out: list[dict] = []
    for gid in gate_ids:
        g = by_id.get(gid)
        if g is None:
            raise GateError(f"模板引用了不存在的门禁：{gid}")
        if g["kind"] not in ("command", "scan"):
            continue
        if g["kind"] == "scan":
            got = scan_one(g, task_dir=task_dir, documents=documents)
            got["iteration"] = iteration
            out.append(got)
            if got["result"] == "fail" and stop_on_fail:
                break
            continue
        ok, why = applicable(g, task_dir)
        if not ok:
            out.append(
                {
                    "gate": g["id"],
                    "box": g.get("box") or g["id"],
                    "name": g["name"],
                    "kind": g["kind"],
                    "command": " ".join(g.get("command") or []),
                    "exit_code": None,
                    "result": "skip",
                    "output": why,
                    "seconds": 0.0,
                    "iteration": iteration,
                }
            )
            continue
        got = run_one(g, task_id=task_id, mounts=mounts)
        got["iteration"] = iteration
        out.append(got)
        if got["result"] == "fail" and stop_on_fail:
            break
    return out
