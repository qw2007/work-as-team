#!/usr/bin/env python3
"""检查本仓里指向文档仓（work-as-team-plan-design）的引用是否真能解析。

为什么单独一个脚本：文档仓是私有仓，GitHub CI 读不到；断链只会在本机出现，
所以放进 pre-commit，在提交那一刻拦。判据只有一条——`<文档仓>/docs/<文件名>.md`
这个路径在文档仓里存不存在（`docs/x.md` 是有意的占位符写法，放行）。

用法：
  python scripts/check-doc-refs.py                     # 自动找 ../work-as-team-plan-design
  python scripts/check-doc-refs.py <文档仓路径>
  python scripts/check-doc-refs.py --selftest

找不到文档仓时打印一行并 exit 0（别的机器没有这个 clone，不该因此提交不了）。
退出码：有解析不到的引用为 1。
"""
import os
import re
import subprocess
import sys
from pathlib import Path

REF = re.compile(r"work-as-team-plan-design/(docs/[A-Za-z0-9._/-]+?\.md)")
PLACEHOLDER = {"docs/x.md"}
SKIP_EXT = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".pdf", ".zip", ".gz",
    ".xlsx", ".csv", ".parquet", ".pkl", ".woff", ".woff2", ".ttf", ".lock",
}


def tracked_files(root: Path):
    out = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z"],
        capture_output=True, check=True,
    ).stdout.decode("utf-8", "replace")
    for rel in out.split("\0"):
        if rel and Path(rel).suffix.lower() not in SKIP_EXT:
            yield root / rel


def check(root: Path, docs_root: Path):
    bad = []
    for f in tracked_files(root):
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for n, line in enumerate(text.splitlines(), 1):
            for m in REF.finditer(line):
                ref = m.group(1)
                if ref in PLACEHOLDER:
                    continue
                if not (docs_root / ref).is_file():
                    bad.append(f"{f.relative_to(root).as_posix()}:{n}: {ref}")
    return list(dict.fromkeys(bad))


def selftest():
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        root, docs = Path(tmp) / "code", Path(tmp) / "docs-repo"
        (docs / "docs" / "archive").mkdir(parents=True)
        (docs / "docs" / "ok.md").write_text("x\n", encoding="utf-8")
        (docs / "docs" / "archive" / "old.md").write_text("x\n", encoding="utf-8")
        root.mkdir()
        # 前缀用变量拼，免得这个脚本自己成为被检查的坏链。
        p = "work-as-team-plan-design/"
        (root / "a.md").write_text(
            f"见 `{p}docs/ok.md`，另见 `{p}docs/archive/old.md`\n"
            f"坏链：`{p}docs/nope.md`\n"
            f"占位符：`{p}docs/x.md`\n",
            encoding="utf-8",
        )
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "add", "a.md"], check=True)
        bad = check(root, docs)
        assert bad == ["a.md:2: docs/nope.md"], bad
    print("selftest ok")


def main(argv) -> int:
    if "--selftest" in argv:
        selftest()
        return 0
    root = Path(argv[0]).resolve() if argv else Path(__file__).resolve().parent.parent
    if len(argv) > 1:
        docs_root = Path(argv[1]).resolve()
    else:
        docs_root = Path(os.environ.get("PLAN_DESIGN_ROOT") or root.parent / "work-as-team-plan-design")
    if not (docs_root / "docs").is_dir():
        print(f"跳过：找不到文档仓 {docs_root}（设 PLAN_DESIGN_ROOT 或传路径）")
        return 0
    bad = check(root, docs_root)
    for s in bad:
        print(s)
    print(f"跨仓文档引用：{len(bad)} 处解析不到（文档仓 {docs_root}）")
    return 1 if bad else 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(main(sys.argv[1:]))
