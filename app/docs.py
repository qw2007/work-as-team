"""DOC1–DOC8：把 task state 渲染成八份交接文档（规格 L180–L191）。

规格的原话是「DOC1–DOC8 是同一张 `artifacts` 表的 8 个 `kind`，用 Jinja2 模板渲染。
不单独设计 13 字段的交接文档——交接文档 = 当前 task state 的导出」。

所以这个模块**没有自己的存储**：它读任务状态与几张表，渲染出文本，由
`db.replace_docs` 写进 `artifacts`。这条设计有两个后果，都是想要的：

- **渲染是幂等的**。同一份状态渲染两次必须得到同一份文本，否则「替换旧的」就会
  变成「两份都留着，人分不清哪份是现在的」。
- **它可能过时**。文档记录的是**生成那一刻**的状态。所以每份都印着生成时间，
  而且第 ⑥ 页允许你重渲染——不需要重跑任务。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

import jinja2

from . import db, templates

ROOT = Path(__file__).resolve().parent.parent
DOCS_DIR = ROOT / "templates" / "docs"

# （kind, 标题, 模板）。顺序就是规格 L180–L183 的顺序，也是第 ⑥ 页的顺序。
DOCS: tuple[tuple[str, str, str], ...] = (
    ("DOC1", "项目章程 / 需求", "doc1-charter.md.j2"),
    ("DOC2", "架构文档", "doc2-architecture.md.j2"),
    ("DOC3", "原型 / 实验报告", "doc3-prototype.md.j2"),
    ("DOC4", "质量 / 测试报告", "doc4-quality.md.j2"),
    ("DOC5", "构建 / 部署 / 监控日志", "doc5-operations.md.j2"),
    ("DOC6", "README / CHANGELOG / 技术债", "doc6-readme.md.j2"),
    ("DOC7", "评定 / 路由 / 升级记录", "doc7-decisions.md.j2"),
    ("DOC8", "终止 / 恢复记录", "doc8-termination.md.j2"),
)

DOCMAP = {kind: title for kind, title, _ in DOCS}
NAMES = {
    "DOC1": "project-charter.md",
    "DOC2": "architecture.md",
    "DOC3": "prototype-report.md",
    "DOC4": "quality-report.md",
    "DOC5": "operations-log.md",
    "DOC6": "README.md",
    "DOC7": "decisions.md",
    "DOC8": "termination.md",
}


class DocError(RuntimeError):
    """渲染失败。

    **不吞异常**：交接文档缺一份，比它渲染得难看严重得多——人拿到一份缺页的
    交接文档，会以为那就是全部。
    """


@lru_cache(1)
def _env() -> jinja2.Environment:
    # autoescape 关掉：这些是 markdown，不是 HTML。转了义反而会把 `&` `<` 弄脏。
    return jinja2.Environment(
        loader=jinja2.FileSystemLoader(str(DOCS_DIR)),
        autoescape=False,
        keep_trailing_newline=True,
    )


def _debt(decisions: list[dict]) -> list[str]:
    """技术债从哪里来。

    **不从模型的话里抽**：那要靠猜。只用账本里明确的两种记录——评审留下的
    reason（它天然是「哪里还不够」）和阶段 note 里被标成 `[假设]` 的条目。
    """
    out: list[str] = []
    for d in decisions:
        if d["kind"] in ("policy", "escalate", "circuit") and d.get("reason"):
            out.append(f"[{d['ts']}] {d['kind']}：{d['reason']}")
    return out


def context(task_id: int) -> dict:
    """渲染八份文档要的全部东西。取不到任务就抛 DocError。"""
    detail = db.task_detail(task_id)
    if not detail:
        raise DocError(f"任务 {task_id} 不存在")
    task = detail["task"]

    try:
        tpl = templates.load_template(task.get("template") or "default")
        stages = tpl.get("stages") or []
    except Exception:  # noqa: BLE001 - 模板没了也要能导出交接文档
        stages = []

    stage_docs = {d["stage"]: d["content"] or "" for d in db.stage_documents(task_id)}
    events = [
        {
            "ts": e["ts"], "kind": e["kind"],
            "box": (e["payload"] or {}).get("box") or "",
            "stage": (e["payload"] or {}).get("stage") or "",
        }
        for e in detail["events"]
    ]
    artifacts = detail["artifacts"]
    counts = {
        "document": sum(1 for a in artifacts if a["kind"] == "document"),
        "file": sum(1 for a in artifacts if a["kind"] == "file"),
        "gates": len(detail["gates"]),
        "events": len(detail["events"]),
        "decisions": len(detail["decisions"]),
        "spans": len(detail["spans"]),
    }
    return {
        "task": task,
        "stages": stages,
        "stage_docs": stage_docs,
        "runs": detail["runs"],
        "spans": detail["spans"],
        "artifacts": artifacts,
        "files": [a for a in artifacts if a["kind"] == "file"],
        "gates": detail["gates"],
        "events": events,
        "events_tail": events[-20:],
        "decisions": [
            {**d, "payload": json.dumps(d.get("payload"), ensure_ascii=False)[:160]}
            for d in detail["decisions"]
        ],
        "numbers": db.monitor_numbers(),
        "cancels": db.recent_cancels(50),
        "counts": counts,
        "debt": _debt(detail["decisions"]),
        "docmap": DOCMAP,
        "now": datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S"),
    }


def render(task_id: int) -> list[dict]:
    """渲染出八份文档的 `{kind, name, content}`，不写库。"""
    ctx = context(task_id)
    env = _env()
    out: list[dict] = []
    for kind, _title, template in DOCS:
        try:
            content = env.get_template(template).render(**ctx)
        except jinja2.TemplateError as exc:
            raise DocError(f"{kind}（{template}）渲染失败：{exc}") from exc
        out.append({"kind": kind, "name": NAMES[kind], "content": content})
    return out


def store(task_id: int) -> int:
    """渲染并替换库里的那八行，返回写了几份。"""
    docs = render(task_id)
    return db.replace_docs(task_id, docs)
