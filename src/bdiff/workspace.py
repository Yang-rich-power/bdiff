"""工作区定位：代码仓库 ↔ 镜像仓库（<name>.blang，同级、独立git仓库）。"""
from __future__ import annotations

from pathlib import Path

from .gitrepo import GitError, is_git_repo

MIRROR_SUFFIX = ".blang"


def find_repo(start: Path | None = None) -> Path:
    """从 start 向上找最近的 .git。"""
    p = (start or Path.cwd()).resolve()
    for cand in [p, *p.parents]:
        if (cand / ".git").exists():
            return cand
    raise GitError(f"未找到git仓库（从 {p} 向上）")


def mirror_root_for(repo: Path) -> Path:
    return repo.parent / (repo.name + MIRROR_SUFFIX)


def require_mirror(repo: Path) -> Path:
    m = mirror_root_for(repo)
    if not (m / "manifest.json").exists():
        raise GitError(f"影子仓库不存在: {m}\n先运行 bdiff sync（首次运行会自动创建）")
    return m
