"""网关侧的三份数据，以及它们之间唯一的那条关系。

    config/litellm.yaml   档位名 → 厂商模型 id，以及「引用哪个环境变量」（网关读它）
    config/providers.env  那些环境变量的值，也就是真实 Key（机器写、gitignore、env_file 注入）
    config/tiers.yaml     每个档位的用途与 fallback（给人看的）

档位名是唯一的键：代码里的 tier、LiteLLM 上的 model_name、这里的一行，三处同名。
所以这个模块**不存任何映射表**——它只读那两份 yaml，再把结果对起来，回答控制台
第 ⑤ 页真正要问的那个问题：某个档位引用的 Key，到底填了没有。模型名在 .py 里
依旧一个都不出现（§13 第 5 条缝）。

**Key 为什么落在文件里而不是数据库里**：网关是在**容器创建时**用 env_file 读一次
环境变量的，写进数据库它照样看不见。配置文件是唯一能让它真正生效的地方，所以
第 ⑤ 页保存之后必须重启网关——这不是偷懒，这是 LiteLLM 生效路径的形状。
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from .contract import TIERS

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"
LITELLM_YAML = CONFIG_DIR / "litellm.yaml"
TIERS_YAML = CONFIG_DIR / "tiers.yaml"
ENV_PATH = CONFIG_DIR / "providers.env"

# 环境变量名。太宽会让 env_file 解析出奇怪的东西（含空格、含 = 的行会被当成
# 另一个变量），太窄会挡掉合法的厂商名。这个范围刚好覆盖约定俗成的写法。
NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]*$")

ENV_HEADER = """\
# provider 真实 Key。**这个文件是机器写的**（控制台第 ⑤ 页的「Key 输入」）。
# 手改也可以，格式守住 KEY=VALUE 一行一个就行。
#
# 它被 .gitignore 挡住；docker-compose 用 env_file 把它注入 LiteLLM 容器，
# litellm.yaml 里用 os.environ/XXX 引用。**env_file 只在容器创建时读一次**，
# 所以在这里改了 Key 必须重启网关，页面会给出确切命令。
#
# 规格 §3.10：这个文件里只该有 provider 的真实 Key。发给每个 Agent 的
# LiteLLM 虚拟 Key 由网关下发，不落在磁盘上。
"""

# 保存 Key 之后要做什么。写在这里而不是散在页面里，是因为它是一条**事实**
# （env_file 的读取时机），不是文案。
RELOAD_HINT = "docker compose up -d --force-recreate litellm"


def valid_name(name: str) -> bool:
    return bool(NAME_RE.match(name))


def read_env(path: Path | None = None) -> dict[str, str]:
    """解析 providers.env。容忍空行、注释、以及 `export KEY=VALUE`。"""
    target = path or ENV_PATH
    if not target.exists():
        return {}
    values: dict[str, str] = {}
    for raw in target.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        name, sep, value = line.partition("=")
        if not sep:
            continue
        values[name.strip()] = value.strip().strip('"').strip("'")
    return values


def write_env(values: dict[str, str], path: Path | None = None) -> None:
    """整体重写，**先写临时文件再 replace**。

    半个 env 文件会让网关下次启动直接挂，所以这里不做「就地改一行」。
    """
    target = path or ENV_PATH
    target.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(f"{name}={values[name]}\n" for name in sorted(values))
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(ENV_HEADER + "\n" + body, encoding="utf-8", newline="\n")
    tmp.replace(target)


def set_env(name: str, value: str, path: Path | None = None) -> None:
    values = read_env(path)
    values[name] = value
    write_env(values, path)


def mask(value: str) -> str:
    """只回显足够认出「是哪一把」的部分。Key 全文永远不出现在页面上。"""
    if not value:
        return ""
    if len(value) <= 12:
        return "…" + value[-4:]
    return value[:6] + "…" + value[-4:]


def _yaml(path: Path) -> dict:
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def api_key_env(entry: dict) -> str | None:
    """从一条 model_list 里取出它引用的环境变量名。

    LiteLLM 的写法是 `api_key: os.environ/VAR`。如果这里写的是字面量 Key，
    说明有人把真 Key 抄进了 git 里的文件——返回 None，页面会把那一行标红。
    """
    raw = (entry.get("litellm_params") or {}).get("api_key")
    if isinstance(raw, str) and raw.startswith("os.environ/"):
        return raw.split("/", 1)[1]
    return None


def tier_bindings(
    path: Path | None = None, env_path: Path | None = None
) -> list[dict]:
    """四个档位各绑了什么。

    **没绑的档位也列出来**——页面的价值恰恰在于能说出「哪个档位是空的」，
    只列存在的行会让缺口看起来像不存在。
    """
    doc = _yaml(path or LITELLM_YAML)
    values = read_env(env_path)
    entries = doc.get("model_list") or []
    by_name = {
        entry.get("model_name"): entry for entry in entries if isinstance(entry, dict)
    }
    out: list[dict] = []
    for tier in TIERS:
        entry = by_name.get(tier)
        if entry is None:
            out.append(
                {
                    "tier": tier,
                    "bound": False,
                    "model": None,
                    "api_key_env": None,
                    "key_set": False,
                    "literal_key": False,
                }
            )
            continue
        params = entry.get("litellm_params") or {}
        env_name = api_key_env(entry)
        out.append(
            {
                "tier": tier,
                "bound": True,
                "model": params.get("model"),
                "api_key_env": env_name,
                "key_set": bool(env_name and values.get(env_name)),
                # 引用了环境变量、但那个变量一个字都没填 = 就差这一把
                "literal_key": params.get("api_key") is not None and env_name is None,
            }
        )
    return out


def tier_purposes(path: Path | None = None) -> dict[str, dict]:
    """tiers.yaml 的 tiers 段（用途 + fallback）。缺文件就返回空，页面自己降级显示。"""
    tiers = _yaml(path or TIERS_YAML).get("tiers") or {}
    return {k: v for k, v in tiers.items() if isinstance(v, dict)}


def fallbacks(path: Path | None = None) -> dict[str, list[str]]:
    """litellm.yaml 里声明的档位降级阶梯。

    这是 §3.11 那条阶梯（Sol → Kimi → V4 Pro → Flash → Qwen）的声明式形态：
    它被表达成**档位下移**，而不是模型名链。换模型永远发生在循环边界，
    任何一次 agent 调用内部都不换。
    """
    rows = (_yaml(path or LITELLM_YAML).get("litellm_settings") or {}).get("fallbacks") or []
    merged: dict[str, list[str]] = {}
    for row in rows:
        if isinstance(row, dict):
            for key, value in row.items():
                merged[key] = value if isinstance(value, list) else [value]
    return merged


def configured(path: Path | None = None, env_path: Path | None = None) -> list[dict]:
    """providers.env 里已经有的键，**只回显掩码**。"""
    values = read_env(env_path)
    used = {
        row["api_key_env"]
        for row in tier_bindings(path, env_path)
        if row["api_key_env"]
    }
    return [
        {"name": name, "masked": mask(value), "used_by_tiers": name in used}
        for name, value in sorted(values.items())
    ]
