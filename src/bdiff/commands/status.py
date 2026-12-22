"""bdiff status：健康度三数字。全部机器事实。"""
from __future__ import annotations

from pathlib import Path

from ..manifest import Manifest
from ..commands.sync import _code_file_hashes  # 复用hash收集
from ..workspace import find_repo, require_mirror


def cmd_status(repo: Path | None = None) -> int:
    repo = repo or find_repo()
    mirror_dir = require_mirror(repo)
    manifest = Manifest.load(mirror_dir)
    code_files = _code_file_hashes(repo, None)
    h = manifest.health(repo, code_files)

    total = len(code_files)
    stale, orphan, missing = len(h["stale"]), len(h["orphan_files"]), len(h["missing"])
    print(f"覆盖率  (有新鲜白话的代码文件占比): {h['coverage']:.0%}  ({len(code_files) - len(h['missing'])}/{total})")
    print(f"新鲜率  (镜像与当前代码一致的比例): {h['freshness']:.0%}")
    print(f"孤儿    (代码已删除但镜像还在): {orphan}")
    if h["stale"]:
        print(f"\n过期({stale}): 待 bdiff sync")
        for s in h["stale"][:10]:
            print(f"  - {s}")
        if stale > 10:
            print(f"  … 共{stale}个")
    if missing:
        print(f"\n未覆盖({missing}): 从未生成白话")
        for s in h["missing"][:10]:
            print(f"  - {s}")
        if missing > 10:
            print(f"  … 共{missing}个")
    return 0
