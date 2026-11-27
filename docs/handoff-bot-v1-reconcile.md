# 给 bot 侧：`/v1` 清单对账 + 两仓守卫（可直接粘进你们的检查单）

> 2026-11-27 修订：按 bot 侧实测校正五处——①清单是**裸数组**不是 `{"endpoints":…}`、字段是 `method/path/required/response_keys`（没有 `auth`）；②取方法别靠 `json=` 猜，直接从调用点取函数名；③`GET /v1/bot/settings` 自 `f5db62b` 起是**并集**（面板六键 + `BOT_*`），带 `source`；④`client_id` 幂等属于 `POST /v1/events`，`POST /v1/tasks` 的幂等键是 `created_by + 标题 + 30 分钟`；⑤断言里的镜像路径与 compose 文件名要按各仓实际形状，不要照抄面板。
> 面板仓：`qw2007/work-as-team`（私有）；bot 仓：你们那边。

---

## 1. `/v1` 清单对账

### 1.1 清单在哪、什么形状

清单是**契约的唯一事实来源**：面板仓 `docs/v1-endpoints.json`。**顶层是裸数组**（当前 25 条）：

```json
[
  {"method": "GET",  "path": "/v1/approvals", "required": [], "response_keys": ["approvals"]},
  {"method": "GET",  "path": "/v1/bot/groups", "required": [], "response_keys": ["groups"]},
  {"method": "POST", "path": "/v1/bot/groups", "required": [], "response_keys": ["groups"]}
]
```

没有 `endpoints` 外壳、没有 `auth` 字段——**`required` 才是必填参数**（空数组表示无必填）。照抄成 `{"endpoints": […]}` 会在第一行 `KeyError: 'endpoints'`。

三种取法（任选，推荐第一种进 CI）：

| 取法 | 命令 | 何时用 |
| --- | --- | --- |
| 从面板仓直接读 | `git -C ../work-as-team show origin/main:docs/v1-endpoints.json > /tmp/v1.json` | CI、离线对账 |
| 打面板文档接口 | `curl -sH "Authorization: Bearer $SERVICE_TOKEN" http://<panel-host>:8010/v1/docs/v1-endpoints.json` | 运行时自检（带 ETag，`If-None-Match` 命中回 304） |
| 列文档再按 sha256 比对 | `GET /v1/docs` → `files[]` 里 `name/size/mtime/sha256` | 想知道本地缓存是否过期 |

**不要**把清单复制进 bot 仓当第二份真值——要么每次从面板仓取，要么 CI 里比完就丢。

### 1.2 对账要两个方向

| 方向 | 判据 | 失败意味着 |
| --- | --- | --- |
| bot → 清单 | bot 代码里出现的每个 `/v1/...` 调用，都能在清单里找到**方法 + 路径**都匹配的条目 | 在调一个面板没承诺的接口 |
| 清单 → bot | 清单里每条，bot 要么有调用点，要么在 `unused.json` 里写一句为什么不用 | 面板加了接口没跟进（不报错，但要有意识地记录） |

### 1.3 现成脚本（存成 `scripts/v1-reconcile.py`）

关键点：**方法从调用点取**（`api_client.get(...)` / 裸 `get(...)` / `get_raw(...)`），不靠行内的 `json=` 猜；清单是裸数组。

```python
#!/usr/bin/env python3
"""对账：bot 代码里的 /v1 调用 ⊆ 面板清单；清单里剩下的条目必须有 unused 说明。

用法：
  python scripts/v1-reconcile.py --manifest /tmp/v1.json --root . --unused unused.json
退出码：0 一致；1 有差异；2 清单读不出来。
"""
import argparse, json, re, sys
from pathlib import Path

# 调用点：api_client.get("/v1/x")、get("/v1/x")、client.post("/v1/y")、get_raw("/v1/z")
CALL_RE = re.compile(
    r"""\.?(?P<fn>get_raw|get|post)\(\s*(?P<q>["'])(?P<path>/v1/[A-Za-z0-9_\-/{}.]+)(?P=q)"""
)
METHOD = {"get": "GET", "get_raw": "GET", "post": "POST"}


def norm(path: str) -> str:
    """/v1/tasks/123 → /v1/tasks/{id}；已有 {..} 也统一成 {id}（两侧都按通配比）。"""
    path = re.sub(r"/\d+(?=/|$)", "/{id}", path)
    path = re.sub(r"\{[^}]*\}", "{id}", path)
    return path.rstrip("/") or "/"


def load_manifest(path: Path) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):            # 兼容旧形状，但不再要求
        data = data.get("endpoints") or []
    if not isinstance(data, list):
        raise ValueError("清单既不是数组也不是 {endpoints: [...]}")
    return data


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--root", default=".")
    ap.add_argument("--unused", default="unused.json")
    a = ap.parse_args()

    try:
        entries = load_manifest(Path(a.manifest))
    except Exception as e:  # noqa: BLE001
        print(f"[reconcile] 清单读不出来：{e}")
        return 2

    declared = {(e["method"].upper(), norm(e["path"])) for e in entries}

    calls: dict[tuple[str, str], str] = {}
    for py in Path(a.root).rglob("*.py"):
        if any(p in py.parts for p in (".git", "venv", ".venv", "__pycache__")):
            continue
        for i, line in enumerate(py.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            for m in CALL_RE.finditer(line):
                key = (METHOD[m.group("fn")], norm(m.group("path")))
                calls.setdefault(key, f"{py}:{i}")

    unused = set()
    uf = Path(a.unused)
    if uf.exists():
        for row in json.loads(uf.read_text(encoding="utf-8")):
            unused.add((row["method"].upper(), norm(row["path"])))

    unknown = sorted(k for k in calls if k not in declared)
    uncovered = sorted(k for k in declared if k not in calls and k not in unused)

    if not unknown and not uncovered:
        print(f"[reconcile] ok：本仓调用 {len(calls)} 条、清单 {len(declared)} 条、已说明 {len(unused)} 条")
        return 0
    for m, p in unknown:
        print(f"[reconcile] 未登记调用 {m} {p} @ {calls[(m, p)]}")
    for m, p in uncovered:
        print(f"[reconcile] 清单有、本仓没调用也没说明 {m} {p}")
    print(f"[reconcile] 差异 {len(unknown)} + {len(uncovered)} 条")
    return 1


if __name__ == "__main__":
    sys.exit(main())
```

`unused.json` 只放「面板有、我们故意不调」的条目，每条带理由：

```json
[
  {"method": "GET", "path": "/v1/health", "why": "方向是面板报 bot，bot 不反向轮询"},
  {"method": "GET", "path": "/v1/kills", "why": "急停旗子在面板页看；聊天里列出来也没法操作"},
  {"method": "GET", "path": "/v1/tasks/{task_id}/docs/{name}", "why": "走批量入口一次取八份，省七次往返"}
]
```

CI / 宿主里各一步（GHA 额度耗尽后放 `workflow_dispatch` 或宿主脚本）：

```bash
git -C ../work-as-team show origin/main:docs/v1-endpoints.json > /tmp/v1.json
python scripts/v1-reconcile.py --manifest /tmp/v1.json --root . --unused unused.json
# 期望：[reconcile] ok：本仓调用 N 条、清单 25 条、已说明 M 条
```

> 一个真 bug（bot 侧踩到，别重犯）：如果包装层写的是裸 `get("/v1/…")`，正则只认 `api_client.get(` 会**漏掉一半调用**，然后凭空多出一堆「清单有但没调」的假账。`(?P<fn>get_raw|get|post)\(` 这种写法两种都覆盖。

---

## 2. 两仓守卫断言

面板侧 4 条（面板仓 `tests/test_smoke.py`）：`app/bot` 不存在、源码禁 `from .bot`、`app/main.py` 必含 `"/bot"`、`optional.bot() is None`。

**bot 侧要补的是反向那条**：证明 bot 不依赖面板代码。下面三段按「不假设镜像路径和文件名」写，直接可用：

```python
import subprocess, sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]          # bot 仓根


def test_bot_app_package_is_ours():
    """`app` 必须解析到本仓；不同部署可能 WORKDIR=/srv 也能叫 app，所以比的是「在仓内」。"""
    out = subprocess.run(
        [sys.executable, "-c", "import app; print(app.__file__)"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert Path(out).resolve().is_relative_to(REPO), f"app 不在本仓：{out}"


def test_bot_source_does_not_import_panel_modules():
    """bot 源码不得直接复用面板的 db/queue/models/monitor 等。"""
    banned = ("from app.db", "import app.db", "from app.queue", "from app.models",
              "from app.monitor", "from app.settings", "from app.api_v1")
    hits = []
    for py in (REPO / "app").rglob("*.py"):
        text = py.read_text(encoding="utf-8", errors="ignore")
        hits += [f"{py}: {b}" for b in banned if b in text]
    assert not hits, "bot 直接 import 了面板模块：\n" + "\n".join(hits)


def test_compose_and_dockerfiles_have_no_panel_paths():
    """compose / Dockerfile 里不出现面板仓路径（挂载或 COPY）。文件名按实际 glob，不写死。"""
    banned = ("../work-as-team/app", "/srv/app/", "../work-as-team/config")
    files = list(REPO.glob("docker-compose*.yml")) + list(REPO.glob("Dockerfile*"))
    assert files, "一个 compose/Dockerfile 都没找到"
    hits = []
    for f in files:
        text = f.read_text(encoding="utf-8", errors="ignore")
        hits += [f"{f.name}: {b}" for b in banned if b in text]
    assert not hits, "\n".join(hits)
```

完成判据：

```bash
python scripts/v1-reconcile.py --manifest /tmp/v1.json --root . --unused unused.json   # 0
pytest tests/test_no_panel_dependency.py -q                                            # 全绿
```

---

## 3. 五个坑（面板侧实测过；bot 侧校正过两条）

1. **`{name:path}` 会让路由路径变成字面量**：面板曾用 `@router.get("/docs/{name:path}")`，`route.path` 保留 `:path`，契约比对直接报「清单里的 GET /v1/docs/{name} 必须真的挂在应用上」；改成普通 `{name}` 才对。
2. **`/v1/docs` 与 `/v1/docs/{name}` 必须并存**：前者列清单（含 `files[]` 的 sha256），后者给正文 + ETag。
3. **`budget.usd` 可能是 `null`**：`bench`/`noop` 这类模板没有预算字段，读的时候写 `(doc.get("budget") or {}).get("usd")`。
4. **`GET /v1/bot/settings` 自 `f5db62b` 起是并集**：面板六键 + `BOT_*` 开关（16 个），每项带 `value` 与 `source`（`库（谁改的）` / `.env` / `默认`）。写走 `POST /v1/bot/settings`，**读回就是这条 GET**——不需要（也拿不到）面板的 `db`。这条正是「页面显示已保存、实际不生效」的修复。
5. **两种幂等语义别混**：
   - `POST /v1/events` 带 `client_id`（≤64 字符）：`(kind, client_id)` 唯一，重复投递回 **200** `{"id", "duplicate": true}`，首次 **201** `{"id"}`；
   - `POST /v1/tasks` 没有 `client_id`：幂等键是 `created_by + lower(btrim(title))`、窗口 **30 分钟**、只匹配**非终态**任务；命中回 **200** `{"task", "event_id": null, "deduped": true}`，新建回 201 且 `event_id` 有值。窗口内同名重来是被允许的（旧的那条终态后不再挡）。

---

## 4. 谁做什么

| 项 | 归属 | 状态 |
| --- | --- | --- |
| 清单本体（25 条、`required`/`response_keys`、`docs.files[]`） | 面板 | ✅ |
| `docs/v1-manifest-for-bot.md`（取法 + 语义边界） | 面板 | ✅ |
| `scripts/check-v1-manifest.py` 双方向 + `unused.json` | bot | ✅ `b3262ff` 系列（镜像内 PASS） |
| 三条「不依赖面板」断言 | bot | ✅ 冒烟 977 |
| 面板侧 4 条守卫 | 面板 | ✅ |
