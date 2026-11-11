"""环境变量 → 冻结的 Settings。

只用标准库：这一层不该有依赖，也不该有逻辑。惰性读取（`get_settings()` 带
`lru_cache`）而不是模块级单例，理由是 `/health` 必须能把「环境变量没配」
当成一个**组件失败**报出来，而不是在 import 期把进程打死。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


@dataclass(frozen=True)
class Settings:
    version: str
    database_url: str
    redis_url: str
    litellm_base_url: str
    litellm_master_key: str
    # D4b：沙箱工作区在**本容器里**的路径。宿主上的名字不在这里——它由 sandboxd
    # 从守护进程问出来（见 app/sandboxd.py），因为那两个名字必须指的是同一个目录，
    # 而「填两遍、靠人保证一致」正好是它们会不一致的地方。
    workspaces_root: str
    agent_image: str
    # 沙箱执行器：app 不再挂 docker.sock，起 agent 容器这件事交给这个内网服务。
    sandbox_url: str
    sandbox_token: str
    # D10：§3.11 的四道线读的是**日额度**（§6：$60–80/月 ≈ 每天 $2）。这个数字是
    # 团队的 `max_budget`，由网关按天重置；0 表示不设上限（只留任务级预算）。
    daily_budget_usd: float
    # 单个任务 key 的每分钟调用上限。防的不是「贵」，是「一个 bug 在 60 秒里把
    # 一天的额度打光」。
    task_rpm: int

    @property
    def database_url_safe(self) -> str:
        """把密码换成 *** 的 DSN。健康检查会回显它，所以必须存在这个属性。"""
        url = self.database_url
        if "://" not in url or "@" not in url:
            return url
        scheme, rest = url.split("://", 1)
        creds, host = rest.rsplit("@", 1)
        user = creds.split(":", 1)[0]
        return f"{scheme}://{user}:***@{host}"


def _required(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"环境变量 {name} 没设")
    return value


def _number(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        # 写错一个数字不该让整个进程起不来：退回默认值，/health 会照常报 ok。
        # 这条线是「省钱」不是「安全」，静默退让的代价比进程崩掉小。
        return default


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings(
        version=os.environ.get("APP_VERSION", "dev"),
        database_url=_required("DATABASE_URL"),
        redis_url=os.environ.get("REDIS_URL", "redis://redis:6379/0"),
        litellm_base_url=os.environ.get("LITELLM_BASE_URL", "http://litellm:4000"),
        litellm_master_key=os.environ.get("LITELLM_MASTER_KEY", ""),
        workspaces_root=os.environ.get("WORKSPACES_ROOT", "/srv/workspaces"),
        agent_image=os.environ.get("AGENT_IMAGE", "work-as-team-agent"),
        sandbox_url=os.environ.get("SANDBOX_URL", "http://sandboxd:8091"),
        sandbox_token=os.environ.get("SANDBOX_TOKEN", ""),
        daily_budget_usd=_number("DAILY_BUDGET_USD", 2.0),
        task_rpm=int(_number("TASK_RPM", 60)),
    )
