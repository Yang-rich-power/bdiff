"""bdiff status：影子仓库的机器事实。不追求覆盖率，只看讲过的准不准。"""
from __future__ import annotations

from pathlib import Path

from ..commands.sync import _code_file_hashes  # 复用hash收集
from ..manifest import Manifest
from ..workspace import find_repo, require_mirror


def cmd_status(repo: Path | None = None) -> int:
    repo = repo or find_repo()
    mirror_dir = require_mirror(repo)
    manifest = Manifest.load(mirror_dir)
    code_files = _code_file_hashes(repo, None)
    h = manifest.health(repo, code_files)

    print(f"影子文件: {len(manifest.entries)} 个（只讲被提交变更触碰过的文件）")
    print(f"新鲜率  (影子与当前代码一致): {h['freshness']:.0%}")
    print(f"孤儿    (代码已删除但影子还在): {h['orphans']}")
    stale = h["stale"]
    if stale:
        print(f"\n待重讲({len(stale)}): 内容已变但影子未跟上 → bdiff sync")
        for s in stale[:10]:
            print(f"  - {s}")
        if len(stale) > 10:
            print(f"  … 共{len(stale)}个")
    return 0
