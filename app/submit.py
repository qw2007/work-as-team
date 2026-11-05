"""把任务产出的 `submission.csv` 交到比赛平台（E2）。

这一层只做三件在产品里必须存在、却在「直接调平台 API」的脚本里通常缺席的事：

1. **前置条件**：最近一次 `Q11`（生成提交物）、`Q12`（校验表头/行数/ID 集合）、
   `Q8`（评审）、`Q9`（风险判定）都必须是 pass。少一条就不交——提交是不可撤销的
   外部动作，交一个自己都没验证过的东西，等于把「评测」这件事外包给了排行榜。
2. **日配额**：`DAILY_SUBMIT_MAX`（默认 1）。配额按「今天就这个比赛真交了几次」算，
   `dry_run` 不占额度。超了直接 429，不做「再试一次」。
3. **留痕**：每次尝试（包括 dry_run 与失败）写 `submissions`，带文件 sha256 与行数。
   事后要能回答「榜单上那条 0.77 是哪份文件、谁点的」。

真正的上传动作交给 `SUBMIT_CMD`（例如 `kaggle competitions submit -c {competition} -f {file} -m {msg}`）。
默认 `SUBMIT_ENABLED=0`，所以默认行为是 dry_run：把文件与前置条件检查完、记一行账、
不碰任何外部平台。这是刻意的——打开开关是人的决定，不是部署的副作用。
"""

from __future__ import annotations

import csv
import hashlib
import io
import os
import re
import shlex
import subprocess

from . import competitions, db, sandbox, settings

# 这四个门禁是「可以交」的最低要求。Q11/Q12 证明提交物本身对，Q8/Q9 证明产出被审过。
REQUIRED_GATES = ("Q11", "Q12", "Q8", "Q9")


class SubmitError(Exception):
    """带 HTTP 语义的提交失败。`status` 给路由层直接透传。"""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def enabled() -> bool:
    # 库优先、env 兜底：面板能关掉它，不必 ssh 改 .env。
    return settings.flag("SUBMIT_ENABLED")


def competition() -> str:
    """当前比赛。事实来源是 `config/competitions.yaml`，`.env` 只指定用哪一行。"""
    return competitions.current()["competition"]


# 提交物可能落在工作区根，也可能落在 agent 习惯的 reports/ 下（Q11 只要求「跑得出文件」，
# 没规定目录）。查找顺序固定，避免两份都存在时结果随目录遍历顺序漂移。
_SUBMISSION_PATHS = ("submission.csv", "reports/submission.csv", "output/submission.csv")


def _find_submission(task_id: int):
    root = sandbox.task_dir(task_id)
    for rel in _SUBMISSION_PATHS:
        path = root / rel
        if path.is_file():
            return path
    return root / "submission.csv"


def preflight(task_id: int, *, timeout: float = 3.0) -> dict:
    """返回 {ok, problems, file, rows, sha256}。不 raise，让路由层决定怎么说。"""
    problems: list[str] = []
    task = db.get_task(task_id)
    if task is None:
        return {"ok": False, "problems": [f"任务 #{task_id} 不存在"], "file": None}

    passed = db.gates_passed(task_id, REQUIRED_GATES)
    missing = [g for g in REQUIRED_GATES if g not in passed]
    if missing:
        problems.append(
            "这些门禁最近一次不是 pass："
            + "、".join(missing)
            + "（提交要求 Q11/Q12/Q8/Q9 全过：它证明提交物本身对、且被审过）"
        )

    path = _find_submission(task_id)
    rows = 0
    sha = ""
    notes: list[str] = []
    if not path.is_file():
        problems.append(f"工作区里没有 submission.csv（{path}）")
    else:
        data = path.read_bytes()
        sha = hashlib.sha256(data).hexdigest()
        text = data.decode("utf-8", "replace")
        rows = max(0, len(text.strip().splitlines()) - 1)
        if rows <= 0:
            problems.append("submission.csv 只有表头，没有数据行")
        # 列名与标签必须对得上「当前比赛」。这一条以前写死在 Q12 里，换赛题就连挂。
        try:
            cur = competitions.current()
        except competitions.CompetitionError as exc:
            problems.append(str(exc))
        else:
            header = (text.splitlines() or [""])[0].strip()
            want_id, want_label = str(cur["id_column"]), str(cur["label_column"])
            if header and header.split(",")[:2] != [want_id, want_label]:
                problems.append(
                    f"提交物表头是 `{header}`，但 {cur['competition']} 要 `{want_id},{want_label}`"
                )
            # 行数不符只算「提示」，不算「拒绝」：预演（dry_run）里它就是一句提醒，
            # 真提交时再升级成拒绝。否则每条造小样本的替身测试都会被这条拦住。
            if cur.get("test_rows") and rows and rows != int(cur["test_rows"]):
                notes.append(
                    f"提交物 {rows} 行，{cur['competition']} 的测试集是 {cur['test_rows']} 行"
                    "（预演允许，真提交会被拒）"
                )

    return {"ok": not problems, "problems": problems, "notes": notes,
            "file": str(path), "rows": rows, "sha256": sha}


def submit(
    task_id: int,
    *,
    actor: str,
    reason: str = "",
    dry_run: bool = True,
    timeout: float = 600.0,
) -> dict:
    """提交一次。返回 `submissions` 那一行的摘要。

    - `SUBMIT_ENABLED != 1` 或 `dry_run=True`：只登记 `dry_run`，不碰平台；
    - 有 `SUBMIT_CMD`：按命令执行，非零退出记 `failed`（含 stderr 尾部）；
    - 没有 `SUBMIT_CMD`：记 `dry_run` 并说明「没配上传命令」。
    """
    comp = competition()
    # 开关只管「真交」。dry_run 是预演：它不碰平台、不占额度，没有理由要求开关先打开。
    if not dry_run and not enabled():
        raise SubmitError(503, "提交开关没开：SUBMIT_ENABLED=1 才允许真提交（dry_run 随时可用）")

    pre = preflight(task_id)
    if not pre["ok"]:
        raise SubmitError(409, "；".join(pre["problems"]))
    # 预演是排练：行数对不上照样登记，好让人提前看到问题。
    # 真提交是花钱：行数不对平台必拒，与其让平台回一句英文，不如这里先拦住。
    if pre.get("notes") and not dry_run:
        raise SubmitError(409, "；".join(pre["notes"]))

    # 策略优先、平台上限兜底：`DAILY_SUBMIT_MAX` 空着才用比赛自己的每日上限；
    # 显式写 0 是「今天一次都不许交」，不能被兜底悄悄改回 5。
    _raw_limit = settings.get("DAILY_SUBMIT_MAX", "").strip()
    limit = int(_raw_limit) if _raw_limit else competitions.daily_submits()
    used = db.submissions_today(comp)
    if used >= limit and not dry_run:
        raise SubmitError(
            429,
            f"{comp} 今天已经真交过 {used} 次（上限 DAILY_SUBMIT_MAX={limit}）。"
            "要再交请先改上限——配额是人的决定，不该由重试次数绕过。",
        )

    cmd_tpl = os.environ.get("SUBMIT_CMD", "").strip()
    status = "dry_run"
    message = "dry_run：没有碰平台"
    if dry_run:
        message = "dry_run（调用方要求预演）：没有碰平台"
    elif not cmd_tpl:
        message = "没有配 SUBMIT_CMD，这次只登记不发送"
    else:
        cmd = shlex.split(cmd_tpl.format(competition=comp, file=pre["file"], task_id=task_id))
        try:
            proc = subprocess.run(  # noqa: S603 - 命令来自部署配置，不是模型输出
                cmd,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            status, message = "failed", f"提交命令超时（{timeout:.0f}s）"
        except OSError as exc:
            status, message = "failed", f"提交命令起不来：{exc}"
        else:
            if proc.returncode == 0:
                status, message = "ok", (proc.stdout or "平台受理").strip()[-500:]
            else:
                tail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-500:]
                status, message = "failed", f"退出码 {proc.returncode}：{tail or '（无输出）'}"

    row_id = db.record_submission(
        task_id,
        competition=comp,
        file=pre["file"],
        sha256=pre["sha256"],
        rows=pre["rows"],
        status=status,
        actor=actor,
        message=message,
        ref=_parse_ref(message) if status == "ok" else None,
        reason=reason,
    )
    note = f"提交到 {comp}（{status}，{pre['rows']} 行）" + (f"：{reason}" if reason else "")
    db.add_decision("submit", actor, note, task_id=task_id, status=status, rows=pre["rows"])
    db.add_event("submit", task_id=task_id, box="E", status=status, rows=pre["rows"])
    return {"ok": status != "failed", "id": row_id, "status": status,
            "competition": comp, "rows": pre["rows"], "message": message}

# 平台回执有两种写法：`"ref": 57668681`（新版客户端 JSON）与 `ref: 57668681`（人的可读行）。
_REF_RE = re.compile(r'"ref"\s*:\s*(\d{5,12})|ref[:\s]+(\d{5,12})', re.IGNORECASE)


def _parse_ref(text: str) -> int | None:
    """从回执里取平台提交号；取不到就返回 None（不猜）。"""
    m = _REF_RE.search(text or "")
    if m is None:
        return None
    return int(m.group(1) or m.group(2))


def _parse_scores(text: str) -> dict[int, float]:
    """解析 `kaggle competitions submissions --csv` 的输出为 {ref: publicScore}。

    只收能转成数字的分数：空分数不写 0——0 在排行榜里是一个合法分数，
    把「没有分」写成 0 就是编。
    """
    rows = list(csv.reader(io.StringIO(text or "")))
    if len(rows) < 2:
        return {}
    header = [h.strip() for h in rows[0]]
    try:
        i_ref = header.index("ref")
        i_score = header.index("publicScore")
    except ValueError:
        return {}
    scores: dict[int, float] = {}
    for cols in rows[1:]:
        if len(cols) <= max(i_ref, i_score):
            continue
        ref, score = cols[i_ref].strip(), cols[i_score].strip()
        if not ref.isdigit() or not score:
            continue
        try:
            scores[int(ref)] = float(score)
        except ValueError:
            continue
    return scores


def refresh_scores(task_id: int, *, timeout: float = 180.0) -> dict:
    """拉一次榜单，把提交记录的 `lb_score` 补齐。不改提交状态、不碰文件。"""
    cmd_tpl = (os.environ.get("SCORES_CMD") or "kaggle competitions submissions -c {competition} --csv").strip()
    cmd = shlex.split(cmd_tpl.format(competition=competition(), task_id=task_id))
    try:
        proc = subprocess.run(  # noqa: S603 - 命令来自部署配置，不是模型输出
            cmd, capture_output=True, text=True, timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired:
        raise SubmitError(504, f"拉分数超时（{timeout:.0f}s）")
    except OSError as exc:
        raise SubmitError(502, f"拉分数命令起不来：{exc}")
    if proc.returncode != 0:
        tail = ((proc.stderr or "") + (proc.stdout or "")).strip()[-300:]
        raise SubmitError(502, f"拉分数失败（退出码 {proc.returncode}）：{tail or '（无输出）'}")
    scores = _parse_scores(proc.stdout)
    updated = db.set_submission_scores(scores)
    return {"ok": True, "rows": len(scores), "updated": updated}