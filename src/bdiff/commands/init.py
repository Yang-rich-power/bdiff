"""bdiff init：扫描代码树，建镜像骨架 + manifest。不调LLM。"""
from __future__ import annotations

import fnmatch
from pathlib import Path

from ..config import load_config
from ..gitrepo import commit, init_repo, is_git_repo
from ..manifest import Manifest
from ..workspace import find_repo, mirror_root_for

DEFAULT_EXCLUDES = [
    ".git/*", "node_modules/*", "__pycache__/*", "*.pyc",
    "target/*", "build/*", "dist/*", ".idea/*", ".vscode/*",
    "*.blang/*", "*.min.js", "*.lock", "package-lock.json",
]


def cmd_init(excludes: list[str] | None = None, quiet: bool = False, repo: Path | None = None) -> int:
    repo = repo or find_repo()
    mirror = mirror_root_for(repo)
    cfg = load_config()

    if not is_git_repo(mirror):
        init_repo(mirror)
    manifest = Manifest.load(mirror)

    patterns = DEFAULT_EXCLUDES + (excludes or [])
    from ..manifest import Entry

    count = 0
    for p in repo.rglob("*"):
        rel = p.relative_to(repo).as_posix()
        if not p.is_file() or _excluded(rel, patterns):
            continue
        md_rel = manifest.md_path_for(rel)
        if md_rel in manifest.entries:
            continue
        manifest.entries[md_rel] = Entry(code=rel)
        count += 1
    manifest.save()
    commit(mirror, "bdiff init: 建立白话镜像骨架")
    if not quiet:
        llm_state = "已配置" if cfg.llm_ready else "未配置API key（sync前需配置，见 README 或 config.toml）"
        print(f"镜像仓库: {mirror}")
        print(f"登记代码文件: {count} 个")
        print(f"LLM: {cfg.model} @ {cfg.api_base} [{llm_state}]")
        print("下一步: bdiff sync --all（全量首投）或 bdiff sync <路径>（按需）")
    return 0


def _excluded(rel: str, patterns: list[str]) -> bool:
    for pat in patterns:
        if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(rel.split("/")[-1], pat):
            return True
        if pat.endswith("/*") and rel.startswith(pat[:-1]):
            return True
    return False
