"""pre-commit hook 管理：git commit 前自动同步白话，零手动操作。

设计约定：
- hook 永不阻断 commit（白话失败只提示，代码照常提交）
- 追加式安装：已有第三方 hook 保留，只追加 bdiff 标记段
"""
from __future__ import annotations

import stat
import sys
from pathlib import Path

from ..gitrepo import run_git
from ..workspace import find_repo

MARKER_BEGIN = "# >>> bdiff-autosync >>>"
MARKER_END = "# <<< bdiff-autosync <<<"

HOOK_BLOCK = f"""{MARKER_BEGIN}
command -v python3 >/dev/null 2>&1 || exit 0
python3 -m bdiff sync >/dev/null 2>&1 || \\
    echo "[bdiff] 白话同步未全部通过闸门(退出码$?)，稍后重跑 bdiff sync 补齐" >&2
exit 0
{MARKER_END}
"""


def _hook_path(repo: Path) -> Path:
    out = run_git(repo, "rev-parse", "--git-path", "hooks", check=False).strip()
    if not out:
        raise RuntimeError("不是git仓库或无法定位hooks目录")
    return repo / out / "pre-commit"


def _has_marker(text: str) -> bool:
    return MARKER_BEGIN in text


def cmd_hook(action: str) -> int:
    repo = find_repo(Path.cwd())
    hook = _hook_path(repo)
    if action == "install":
        return _install(hook)
    if action == "uninstall":
        return _uninstall(hook)
    print(f"未知操作: {action}（用 install/uninstall）")
    return 1


def ensure_installed(repo: Path) -> bool:
    """静默装 hook（sync 首跑自动调用）。返回是否新装。已装/失败不报错（永不阻断主流程）。"""
    try:
        hook = _hook_path(repo)
        if hook.exists() and _has_marker(hook.read_text(encoding="utf-8")):
            return False
        old = hook.read_text(encoding="utf-8") if hook.exists() else ""
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text(old + ("" if old.endswith("\n") or not old else "\n") + HOOK_BLOCK, encoding="utf-8")
        hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        return True
    except Exception:
        return False


def _install(hook: Path) -> int:
    old = hook.read_text(encoding="utf-8") if hook.exists() else ""
    if _has_marker(old):
        print("bdiff 自动同步已安装，无需重复。")
        return 0
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text(old + ("" if old.endswith("\n") or not old else "\n") + HOOK_BLOCK, encoding="utf-8")
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"已安装: {hook}")
    print("之后 git commit 会自动把变更投影成白话（失败不阻断提交）。")
    return 0


def _uninstall(hook: Path) -> int:
    if not hook.exists() or not _has_marker(hook.read_text(encoding="utf-8")):
        print("未安装 bdiff hook，无需卸载。")
        return 0
    lines = hook.read_text(encoding="utf-8").splitlines(keepends=True)
    kept, dropping = [], False
    for ln in lines:
        if ln.strip() == MARKER_BEGIN:
            dropping = True
            continue
        if ln.strip() == MARKER_END:
            dropping = False
            continue
        if not dropping:
            kept.append(ln)
    rest = "".join(kept)
    if rest.strip():
        hook.write_text(rest, encoding="utf-8")
        print(f"已移除 bdiff 段，原有 hook 保留: {hook}")
    else:
        hook.unlink(missing_ok=True)
        print("已卸载（hook 为 bdiff 独建，已删除）。")
    return 0


if __name__ == "__main__":
    sys.exit(cmd_hook(sys.argv[1] if len(sys.argv) > 1 else ""))
