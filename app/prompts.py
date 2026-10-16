"""`prompts/` 的读取与指纹（规格 §8 第 12 条：prompt 当代码管）。

每个 `.md` 的第一行是一段 HTML 注释：

    <!-- prompt_version: 1 -->

它和文件的 sha256 一起写进 `spans`。**两个字段都要**，因为它们回答两个不同的问题：

  · `prompt_version` 回答「这次调用代表第几版意图」。它是人可以引用的东西，
    也是回归对比的分组键（「v2 之后通过率变了没有」）。
  · `prompt_sha256` 回答「这个字节序列出现过没有」。它不需要任何人维护，
    所以它永远不会说谎。

改了文件忘了改版本，结果就是 sha 变了而版本没变。这里**不拦**——拦了就会
出现「复制一份改个版本号」的动作，那时候两个字段都不可信了。这件事的检查
应该发生在看到结果之后（按 sha 分组去查通过率），而不是在写入之前。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

# prompts/ 和 app/ 是兄弟目录，容器里就是 /srv/prompts。
# 模板里写的是**相对仓库根**的路径（`prompts/01-goal.md`，和 Dockerfile 里
# `COPY prompts ./prompts` 同一套写法），所以这里两样都要留着：根用来解析，
# prompts/ 用来划边界。
ROOT = Path(__file__).resolve().parent.parent
PROMPTS_DIR = ROOT / "prompts"

VERSION_RE = re.compile(r"^<!--\s*prompt_version:\s*(\d+)\s*-->\s*$", re.MULTILINE)


class PromptError(RuntimeError):
    """prompt 缺失、越界或没有版本头。说得具体，因为这是配置错误不是运行错误。"""


def load(rel_path: str) -> tuple[str, str, str]:
    """读一条 prompt，返回 `(正文, 版本, sha256)`。

    正文里已经把版本头那一行去掉——它是给我们看的，不是给模型看的。

    路径按**仓库根**解析（`prompts/01-goal.md`），但只认落在 `prompts/` 里面的。
    解析的根和允许的范围分开，是因为调用方传进来的字符串来自 `templates/*.yaml`，
    也就是**可以被人和（将来的）网页改动的东西**。上游干净是运气，不是设计；
    `../` 一旦跑通，`prompts/` 就成了读出整个镜像的入口。
    """
    target = (ROOT / rel_path).resolve()
    if PROMPTS_DIR not in target.parents:
        raise PromptError(f"prompt 路径越界：{rel_path!r}（只允许 prompts/ 下的文件）")
    if not target.is_file():
        raise PromptError(f"prompt 不存在：{rel_path!r}（找的是 {target}）")

    raw = target.read_bytes()
    sha256 = hashlib.sha256(raw).hexdigest()
    text = raw.decode("utf-8")

    match = VERSION_RE.search(text)
    if match is None:
        raise PromptError(f"{rel_path!r} 缺 `<!-- prompt_version: N -->` 头")
    body = VERSION_RE.sub("", text, count=1).lstrip("\n")
    return body, match.group(1), sha256
