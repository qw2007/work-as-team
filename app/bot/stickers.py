"""她能发的「图」（表情卡片）：清单、检索、解析成消息段。

这层的检索是从 dsh-nekowhale-stickers 的 `src/core/search.ts` 抄过来的（54 行、零依赖）：
按字段加权打子串 → 中文整词没命中就退回二元组 → 多词按命中比例平方惩罚。
抄它而不装它，是因为它那套装法会往 prompt 里塞「你是大肥鱼」的角色文案，
而我们的角色是妲霏雨——**查找方式没有角色信息，可以拿；素材和文案不能拿**。

清单 `config/bot/stickers.json` 是人维护的：`id / name / emotion / tags / use / file`。
`use`（什么时候用）是选图命中率的命门，别写成形容词。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
from pathlib import Path

log = logging.getLogger("uvicorn.error")

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config" / "bot"
CATALOG = CONFIG_DIR / "stickers.json"
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".gif")
MAX_PER_REPLY = 1          # 一条回复最多一张图：图是语气，不是内容
MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
        ".webp": "image/webp", ".gif": "image/gif"}

# 字段权重：名字最像「用户会怎么称呼它」，desc 只做兜底。
_WEIGHTS = (("name", 6), ("tags", 5), ("emotion", 4), ("text", 4),
            ("meme", 3), ("use", 3), ("en", 2), ("dir", 2), ("desc", 1))
_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_SPLIT = re.compile(r"[\s,，。.!！?？、;；:：/|]+")
_CACHE: dict = {"mtime": None, "rows": []}


def catalog_path() -> Path:
    return Path(os.environ.get("BOT_STICKERS_PATH") or CATALOG)


def _row_path(item: dict) -> Path:
    return (catalog_path().parent / str(item.get("file") or "")).resolve()


def load() -> list[dict]:
    """读清单并把「图不在」的条目剔掉——宁可少一张，也不要发出半截图。"""
    path = catalog_path()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        _CACHE.update({"mtime": None, "rows": []})
        return []
    if _CACHE["mtime"] == mtime:
        return _CACHE["rows"]
    rows: list[dict] = []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log.warning("表情清单读不了（%s），这一轮没有图可发：%s", path, exc)
        _CACHE.update({"mtime": mtime, "rows": []})
        return []
    items = raw.get("items") if isinstance(raw, dict) else raw
    base = path.parent.resolve()
    for item in items or []:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id") or "").strip()
        name = str(item.get("name") or sid).strip()
        rel = str(item.get("file") or "").strip()
        if not sid or not name or not rel:
            continue
        target = (base / rel).resolve()
        if base not in target.parents or target.suffix.lower() not in IMAGE_EXTS:
            log.warning("表情 %s 的文件路径不合法，跳过：%s", sid, rel)
            continue
        if not target.is_file():
            log.warning("表情 %s 的图不在，跳过：%s", sid, target)
            continue
        rows.append({
            "id": sid, "name": name,
            "emotion": str(item.get("emotion") or ""),
            "tags": [str(t) for t in (item.get("tags") or []) if str(t).strip()],
            "use": str(item.get("use") or ""),
            "text": str(item.get("text") or ""),
            "meme": str(item.get("meme") or ""),
            "en": str(item.get("en") or ""),
            "dir": str(item.get("dir") or ""),
            "desc": str(item.get("desc") or ""),
            "path": target,
        })
    _CACHE.update({"mtime": mtime, "rows": rows})
    return rows


def _fields(row: dict) -> dict[str, str]:
    tags = " ".join(row.get("tags") or [])
    return {
        "name": row.get("name", ""), "tags": tags, "emotion": row.get("emotion", ""),
        "text": row.get("text", ""), "meme": row.get("meme", ""), "use": row.get("use", ""),
        "en": row.get("en", ""), "desc": row.get("desc", ""), "dir": row.get("dir", ""),
    }


def terms(query: str) -> list[str]:
    return [t for t in _SPLIT.split(str(query or "").lower()) if t]


def _bigrams(s: str) -> list[str]:
    return [s[i:i + 2] for i in range(max(0, len(s) - 1))]


def score(row: dict, qs: list[str]) -> float:
    """照 search.ts 打一遍分：整词命中 ×权重（等于查询词 ×1.5），中文退回二元组 ×0.8。"""
    fields = {k: v.lower() for k, v in _fields(row).items()}
    total = 0.0
    matched = 0
    for q in qs:
        best = 0.0
        for key, weight in _WEIGHTS:
            value = fields.get(key) or ""
            if not value:
                continue
            if q in value:
                best = max(best, weight * (1.5 if value == q else 1.0))
            elif _CJK.search(q) and len(q) > 2:
                grams = _bigrams(q)
                hit = sum(1 for gram in grams if gram in value)
                if hit:
                    best = max(best, weight * hit / len(grams) * 0.8)
        total += best
        if best > 0:
            matched += 1
    if len(qs) > 1:
        total *= (matched / len(qs)) ** 2
    return total


def search(query: str, rows: list[dict] | None = None, limit: int = 5) -> list[dict]:
    """按分数从高到低返回，附 `_score` 方便调用方设阈值；同分保持清单顺序。"""
    qs = terms(query)
    if not qs:
        return []
    rows = load() if rows is None else rows
    scored = [(score(row, qs), i, row) for i, row in enumerate(rows)]
    scored = [x for x in scored if x[0] > 0]
    scored.sort(key=lambda x: (-x[0], x[1]))
    out = []
    for s, _, row in scored[: max(1, int(limit))]:
        out.append({**row, "_score": round(s, 3)})
    return out


def resolve(want: str, rows: list[dict] | None = None) -> dict | None:
    """名字或 id 精确命中优先；否则检索，分数够高才认（认错了比不发更糟）。"""
    key = str(want or "").strip().lower()
    if not key:
        return None
    rows = load() if rows is None else rows
    for row in rows:
        if key in (row["id"].lower(), row["name"].lower()):
            return row
    hits = search(key, rows, limit=2)
    if hits and hits[0]["_score"] >= 5 and (len(hits) == 1 or hits[0]["_score"] > hits[1]["_score"]):
        return hits[0]
    return None


def index_lines(limit: int = 0) -> list[str]:
    """给 prompt 用的一行一条：`名字｜情绪｜什么时候用`。清单短就直接全列，长就截断。"""
    rows = load()
    if limit and limit > 0:
        rows = rows[:limit]
    return [f"{r['name']}｜{r['emotion']}｜{r['use']}" for r in rows if r.get("use")]


def data_uri(row: dict) -> str:
    """NapCat 的图片段要 URL 或 base64；图在 app 本地（config 挂载），所以走 base64。"""
    raw = row["path"].read_bytes()
    mime = MIME.get(row["path"].suffix.lower(), "application/octet-stream")
    return f"base64://{base64.b64encode(raw).decode('ascii')}"


def segment(row: dict) -> dict:
    """拼消息段。GIF 要标 sub_type=1，QQ 才按表情显示而不是当普通图片。"""
    data = {"file": data_uri(row)}
    if row["path"].suffix.lower() == ".gif":
        data["sub_type"] = 1
    return {"type": "image", "data": data}


def state() -> dict:
    rows = load()
    return {"ok": bool(rows), "count": len(rows), "ids": [r["id"] for r in rows]}


__all__ = ["MAX_PER_REPLY", "catalog_path", "data_uri", "index_lines", "load", "resolve",
           "score", "search", "segment", "state", "terms"]
