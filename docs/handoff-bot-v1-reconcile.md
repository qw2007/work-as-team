# 给 bot 侧：`/v1` 清单对账 + 两仓守卫（可直接粘进你们的检查单）

> 来源：面板侧 `docs/v1-manifest-for-bot.md`（清单取法）+ 面板 `tests/test_smoke.py` 的 4 条守卫。
> 面板侧已完成的部分不重复，这份只列 **bot 仓要补的两项**，每条都给了可直接粘的代码。
> 面板仓：`qw2007/work-as-team`（私有）；bot 仓：你们那边（`HEAD` 自管）。

---

## 1. `/v1` 清单对账

### 1.1 清单在哪、怎么取

清单是**契约的唯一事实来源**，在面板仓 `docs/v1-endpoints.json`，形状：

```json
{
  "endpoints": [
    {"method": "GET", "path": "/v1/tasks", "auth": "service-token", "response_keys": ["tasks"]},
    {"method": "POST", "path": "/v1/tasks", "auth": "service-token", "response_keys": ["task", "event_id", "deduped"]}
  ]
}
```

三种取法（任选，推荐第一种进 CI）：

| 取法 | 命令 | 何时用 |
| --- | --- | --- |
| 从面板仓直接读 | `git show origin/main:docs/v1-endpoints.json > /tmp/v1.json` | CI、离线对账 |
| 打面板的文档接口 | `curl -sH "Authorization: Bearer $SERVICE_TOKEN" http://<panel-host>:8010/v1/docs/v1-endpoints.json` | 运行时自检（带 ETag，`If-None-Match` 命中回 304） |
| 列文档再按 sha256 去重 | `GET /v1/docs` → `files[]` 里有 `name/size/mtime/sha256` | 想知道本地缓存是否过期 |

**不要**把清单复制进 bot 仓当第二份真值——要么每次从面板仓取，要么只在 CI 里比完就丢。

### 1.2 对账要两个方向

| 方向 | 判据 | 失败意味着 |
| --- | --- | --- |
| bot → 清单 | bot 代码里出现的每个 `/v1/...` 字面量，都能在清单里找到**方法+路径**都匹配的条目 | 你们在调一个面板没承诺的接口（面板改它就等于破坏契约） |
| 清单 → bot | 清单里每条，bot 要么有调用点，要么在 `unused.json` 里写一句为什么不用 | 面板加了接口你们没跟进（不是错，但要有意识地记录） |

### 1.3 现成脚本（存成 `scripts/v1-reconcile.py`）

```python
#!/usr/bin/env python3
"""对账：bot 代码里的 /v1 调用 ⊆ 面板清单；清单里剩下的条目必须有 unused 说明。

用法：
  python scripts/v1-reconcile.py --manifest /tmp/v1.json --root . --unused unused.json
退出码：0 一致；1 有差异；2 清单读不出来。
"""
import argparse, json, re, sys
from pathlib import Path

CALL_RE = re.compile(r"""["'](/v1/[A-Za-z0-9_\-/{}.]+)["']""")
METHOD_HINT = [  # 同一行/上一行出现这些词就认作对应方法
    ("POST", re.compile(r"\.post\(|method\s*=\s*[\"']POST[\"']|json=", re.I)),
    ("GET", re.compile(r"\.get\(|method\s*=\s*[\"']GET[\"']", re.I)),
]


def guess_method(text: str) -> str:
    for name, rx in METHOD_HINT:
        if rx.search(text):
            return name
    return "GET"


def norm(path: str) -> str:
    # /v1/tasks/123 → /v1/tasks/{id}；容忍 f-string 拼接后的残留
    path = re.sub(r"/\d+(?=/|$)", "/{id}", path)
    path = re.sub(r"\{[^}]*\}", "{id}", path)
    return path.rstrip("/") or "/"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--root", default=".")
    ap.add_argument("--unused", default="unused.json")
    a = ap.parse_args()

    try:
        manifest = json.loads(Path(a.manifest).read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001
        print(f"[reconcile] 清单读不出来：{e}")
        return 2

    declared = {(e["method"].upper(), norm(e["path"])) for e in manifest["endpoints"]}
    calls: dict[tuple[str, str], str] = {}
    for py in Path(a.root).rglob("*.py"):
        if any(p in py.parts for p in (".git", "venv", ".venv", "__pycache__")):
            continue
        for i, line in enumerate(py.read_text(encoding="utf-8", errors="ignore").splitlines(), 1):
            for m in CALL_RE.finditer(line):
                calls.setdefault((guess_method(line), norm(m.group(1))), f"{py}:{i}")

    unknown = sorted(k for k in calls if k not in declared)
    unused_file = Path(a.unused)
    unused = set()
    if unused_file.exists():
        unused = {(k["method"].upper(), norm(k["path"])) for k in json.loads(unused_file.read_text())}

    uncovered = sorted(k for k in declared if k not in calls and k not in unused)

    if not unknown and not uncovered:
        print(f"[reconcile] ok：调用 {len(calls)} 条、清单 {len(declared)} 条")
        return 0
    for m, p in unknown:
        print(f"[reconcile] 未登记调用 {m} {p} @ {calls[(m, p)]}")
    for m, p in uncovered:
        print(f"[reconcile] 清单有、bot 没调用也没说明 {m} {p}")
    print(f"[reconcile] 差异 {len(unknown)} + {len(uncovered)} 条")
    return 1


if __name__ == "__main__":
    sys.exit(main())
```

`unused.json` 只放「面板有、我们故意不调」的条目，每条带理由：

```json
[
  {"method": "GET", "path": "/v1/bot/groups", "why": "群发走内部接口，不经 /v1"}
]
```

CI 里就一步（放 `workflow_dispatch` 或 pre-commit，别放 push——GHA 额度已耗尽）：

```bash
git -C ../work-as-team show origin/main:docs/v1-endpoints.json > /tmp/v1.json
python scripts/v1-reconcile.py --manifest /tmp/v1.json --root . --unused unused.json
# 期望：[reconcile] ok：调用 N 条、清单 M 条
```

---

## 2. 两仓守卫断言

面板侧已有 4 条（`tests/test_smoke.py`）：

1. `app/bot/`、`config/bot/`、`web/bot.{html,css,js}` **不存在**；
2. `app/**/*.py` 里没有 `from .bot` / `import app.bot`；
3. `app/main.py` 文本必须含 `"/bot"`（`/bot` 反代入口还在）；
4. 把 `sys.modules["app.bot"] = None` 后 `optional.bot()` 返回 `None`（不 import 也能跑）。

**bot 侧要补的是反向那一条**：证明「bot 不依赖面板的代码」。三条断言，任选两条进你们的冒烟即可：

```python
import subprocess, sys

def test_bot_image_own_app_package():
    """bot 镜像里的 `app` 必须是 bot 自己的包，不是面板的 /srv/app。"""
    out = subprocess.run(
        [sys.executable, "-c", "import app, sys; print(app.__file__)"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert "/srv/app" not in out, f"bot 镜像里混进了面板包：{out}"


def test_bot_source_does_not_import_panel_modules():
    """bot 源码不得直接复用面板的 db/queue/models。"""
    banned = ("from app.db", "from app.queue", "from app.models", "import app.db")
    hits = []
    for py in __import__("pathlib").Path("app").rglob("*.py"):
        text = py.read_text(encoding="utf-8", errors="ignore")
        for b in banned:
            if b in text:
                hits.append(f"{py}: {b}")
    assert not hits, "bot 直接 import 了面板模块：\n" + "\n".join(hits)


def test_compose_has_no_panel_paths():
    """compose/Dockerfile 里不出现面板仓路径（挂载或 COPY）。"""
    files = ["docker-compose.yml", "Dockerfile"]
    banned = ("../work-as-team/app", "/srv/app", "../work-as-team/config")
    hits = []
    for f in files:
        __import__("pathlib").Path(f).exists() or hits.append(f"{f}: 缺失")
        text = __import__("pathlib").Path(f).read_text(encoding="utf-8", errors="ignore")
        hits += [f"{f}: {b}" for b in banned if b in text]
    assert not hits, "\n".join(hits)
```

完成判据（两条命令都要过）：

```bash
# 1) 清单对账
python scripts/v1-reconcile.py --manifest /tmp/v1.json --root . --unused unused.json

# 2) 守卫
pytest tests/test_no_panel_dependency.py -q
```

---

## 3. 顺手要记的五个坑（面板侧踩过）

1. **`{name:path}` 会让路由路径变成字面量**：面板曾用 `@router.get("/docs/{name:path}")`，`route.path` 保留 `:path`，契约比对直接报「清单里的 GET /v1/docs/{name} 必须真的挂在应用上」；改成普通 `{name}` 才对。
2. **`/v1/docs` 与 `/v1/docs/{name}` 必须并存**：前者列清单（含 `files[]` 的 sha256），后者给正文 + ETag；只留一个，另一个方向的用法就断了。
3. **`budget.usd` 可能是 `null`**：`bench`/`noop` 这类模板没有预算字段，读的时候要 `(doc.get("budget") or {}).get("usd")`，别直接 `.get("usd")` 后当 float 用。
4. **写口与读口不同源**：`POST /v1/bot/settings` 能写 `BOT_BALANCE_MIN_CNY`，但 `GET /v1/bot/settings` 只列面板白名单里的六键——读回要走 `db.get_setting()`，不要假定写入的键一定出现在列表里。
5. **建任务的幂等语义**：`POST /v1/tasks` 带 `client_id` 时，重复请求回 200 + `deduped: true`，返回的是**第一次那条**任务的 `id`（payload 不覆盖）；不带 `client_id` 每次都新建。重试要带同一个 `client_id`，否则会建出两个任务。

---

## 4. 谁做什么

| 项 | 归属 | 状态 |
| --- | --- | --- |
| 清单本身（24 条、`response_keys`、`docs` 的 `files[]`） | 面板 | ✅ 已交付 |
| `docs/v1-manifest-for-bot.md`（取法 + 对账代码 + 语义边界） | 面板 | ✅ 已交付 |
| `scripts/v1-reconcile.py` 进 bot 仓 CI | bot | ⬜ 待做（本文件 §1.3 可直接用） |
| `unused.json` 初版（把「故意不调用」的条目列出来） | bot | ⬜ 待做 |
| 三条「不依赖面板」断言进 bot 冒烟 | bot | ⬜ 待做（本文件 §2 可直接用） |
| 面板侧 4 条守卫 | 面板 | ✅ 已落地 |
