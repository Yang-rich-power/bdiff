"""bdiff read / bdiff diff：白话的查看与白话diff（镜像仓库git diff的包装）。"""
from __future__ import annotations

import re
from pathlib import Path

from ..manifest import Manifest, sha256_text
from ..mirror import Mirror
from ..gitrepo import run_git
from ..workspace import find_repo, require_mirror


def cmd_read(path: str, symbol: str | None = None, repo: Path | None = None) -> int:
    repo = repo or find_repo()
    mirror_dir = require_mirror(repo)
    m = Mirror(mirror_dir)
    doc = m.read(path)
    if doc is None:
        print(f"没有白话说明: {path}（没被提交触碰过的文件没有影子）")
        return 1

    # 新鲜度提示：hash锚定的机器事实
    manifest = Manifest.load(mirror_dir)
    entry = manifest.get(manifest.md_path_for(path))
    abs_p = repo / path
    fresh = bool(entry and abs_p.exists() and sha256_text(abs_p.read_text(encoding="utf-8", errors="replace")) == entry.code_hash)

    print(f"# {path}  [{'新鲜' if fresh else '过期或未同步'}]")
    print(f"锚定: commit={entry.commit if entry else '-'} hash={entry.code_hash if entry else '-'}")
    print()
    if doc.overview:
        print(doc.overview)
        print()
    for name in doc.section_order:
        if symbol and symbol not in name and symbol not in doc.sections.get(name, ""):
            continue  # 故事型小节按内容匹配符号（标题或正文出现该符号名）
        print(f"## {name}")
        print(doc.sections.get(name, ""))
        print()
    return 0


def cmd_diff(commit_range: str | None = None, stat_only: bool = False, repo: Path | None = None) -> int:
    repo = repo or find_repo()
    mirror_dir = require_mirror(repo)
    rng = commit_range or "HEAD~1"
    args = ["diff", "--no-color"]
    if stat_only:
        args.append("--stat")
    args += [rng, "--", ":(exclude)manifest.json"]  # hash漂移是机器事实，不进人的审查
    out = run_git(mirror_dir, *args, check=False)
    if not out.strip():
        print(f"镜像在 {rng} 之后没有白话变更。")
        return 0
    print(out if stat_only else _beautify(out))
    return 0


_FM_LINE = re.compile(r"[+-](code_hash|commit|generator|kind|when|files): ")  # 机器锚定行


def _beautify(diff_text: str) -> str:
    """轻量美化：md路径还原成代码路径视角；frontmatter锚定行（hash/commit漂移）
    是机器事实，不进人的审查视野。"""
    out = []
    for ln in diff_text.splitlines():
        if _FM_LINE.match(ln):
            continue
        if ln.strip().lstrip("+-") == "---":
            continue  # frontmatter 分隔线（机器事实区域），不进人的审查视野
        if ln.startswith(("--- ", "+++ ")):
            p = ln[4:].strip()
            if p.startswith(("a/", "b/")):
                p = p[2:]
            out.append(ln[:4] + p.replace(".md", ""))
        else:
            out.append(ln)
    return "\n".join(out)
