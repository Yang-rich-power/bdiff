"""git subprocess 封装：同时服务代码仓库与镜像仓库。核心零第三方依赖。"""
from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, replace
from pathlib import Path


class GitError(RuntimeError):
    pass


#: hook 环境隔离：pre-commit hook 运行时 git 会导出这些变量（如 GIT_INDEX_FILE 指向源仓库
#: 的 index）。bdiff 的子 git 操作若继承它们，对镜像仓库的 add/commit 会把条目写进源仓库
#: 的 index、对象却落在镜像库——产生 invalid object 损坏。子进程一律剥掉。
_GIT_ENV_STRIP = (
    "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_COMMON_DIR", "GIT_NAMESPACE",
)


def _run_git_raw(repo: Path, args: list[str]) -> subprocess.CompletedProcess:
    """底层git执行：剥掉hook环境变量（见 _GIT_ENV_STRIP）。全部git调用走这里。"""
    env = {k: v for k, v in os.environ.items() if k not in _GIT_ENV_STRIP}
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, env=env)


def run_git(repo: Path, *args: str, check: bool = True) -> str:
    proc = _run_git_raw(repo, list(args))
    proc.stdout = proc.stdout.decode("utf-8", "replace") if isinstance(proc.stdout, bytes) else proc.stdout
    proc.stderr = proc.stderr.decode("utf-8", "replace") if isinstance(proc.stderr, bytes) else proc.stderr
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} 失败:\n{proc.stderr.strip() or proc.stdout.strip()}")
    return proc.stdout


def is_git_repo(path: Path) -> bool:
    proc = _run_git_raw(path, ["rev-parse", "--is-inside-work-tree"])
    out = proc.stdout.decode("utf-8", "replace") if isinstance(proc.stdout, bytes) else proc.stdout
    return proc.returncode == 0 and out.strip() == "true"


def init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    run_git(path, "init", "-q")


def head_commit(repo: Path) -> str | None:
    proc = _run_git_raw(repo, ["rev-parse", "HEAD"])
    if proc.returncode != 0:
        return None
    out = proc.stdout.decode("utf-8", "replace") if isinstance(proc.stdout, bytes) else proc.stdout
    return out.strip()[:12]


def commit_message(repo: Path) -> str:
    """读正在写入的提交信息（pre-commit 触发时 message 已落 COMMIT_EDITMSG）。

    worktree 等场景 .git 可能是文件，读不到就返回空串——message 是尽力获取的证据，
    缺了不挡流程（总览从 diff 与文件故事推断前因后果）。
    """
    p = repo / ".git" / "COMMIT_EDITMSG"
    try:
        return p.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


@dataclass(frozen=True)
class Hunk:
    new_start: int  # 新文件中的起始行（1-based）
    new_count: int
    old_start: int  # 旧文件中的起始行（1-based）
    old_count: int

    @property
    def new_lines(self) -> range:
        return range(self.new_start, self.new_start + max(self.new_count, 0))

    @property
    def old_lines(self) -> range:
        return range(self.old_start, self.old_start + max(self.old_count, 0))


@dataclass(frozen=True)
class FileDiff:
    path: str  # 仓库相对路径，POSIX 风格
    hunks: list[Hunk]
    is_new: bool
    is_deleted: bool
    is_binary: bool


_HUNK_HEADER_PREFIX = "@@"


def _parse_hunk_header(line: str) -> Hunk:
    # 格式: @@ -old_s,old_c +new_s,new_c @@ 可选的函数上下文文本
    seg = line.split("@@")[1] if line.count("@@") >= 2 else line
    old_tok, new_tok = None, None
    for tok in seg.split():
        if tok.startswith("-") and old_tok is None:
            old_tok = tok
        elif tok.startswith("+") and new_tok is None:
            new_tok = tok
    if not old_tok or not new_tok:
        raise ValueError(f"无法解析hunk头: {line}")
    old_s, _, old_c = old_tok[1:].partition(",")
    new_s, _, new_c = new_tok[1:].partition(",")
    return Hunk(
        new_start=int(new_s),
        new_count=int(new_c) if new_c else 1,
        old_start=int(old_s),
        old_count=int(old_c) if old_c else 1,
    )


def diff_worktree(repo: Path, paths: list[str] | None = None, staged: bool = False) -> list[FileDiff]:
    """工作区相对 HEAD（首次提交前相对空树）的 diff。untracked 文件按全新文件处理。"""
    if not is_git_repo(repo):
        raise GitError(f"不是git仓库: {repo}")

    tracked = set(_ls_files(repo))
    files: dict[str, FileDiff] = {}

    cmd = ["diff", "-U0", "--no-color"]
    if staged:
        cmd.append("--cached")
    else:
        cmd.append("HEAD")
    cmd.append("--")
    if paths:
        cmd.extend(paths)
    try:
        out = run_git(repo, *cmd, check=False)
    except GitError:
        out = ""  # 无HEAD提交时 git diff HEAD 会失败，退化为只处理 untracked
    cur: FileDiff | None = None
    for line in out.splitlines():
        if line.startswith("diff --git "):
            # "diff --git a/X b/Y"：以b侧路径建条目（重命名/删除时b侧是现路径或旧路径）
            toks = line.split()
            if len(toks) >= 4:
                p = _norm(toks[3])
                cur = files.get(p)
                if cur is None:
                    cur = FileDiff(path=p, hunks=[], is_new=False, is_deleted=False, is_binary=False)
                    files[p] = cur
            else:
                cur = None
        elif line.startswith("@@ ") and cur is not None:
            cur.hunks.append(_parse_hunk_header(line))
        elif line.startswith("Binary files "):
            cur = None
        elif line.startswith("deleted file mode"):
            if cur is not None:
                cur = replace(cur, is_deleted=True)
                files[cur.path] = cur
        elif line.startswith("new file mode"):
            if cur is not None:
                cur = replace(cur, is_new=True)
                files[cur.path] = cur
        elif line.startswith("--- "):
            p = _strip_prefix(line[4:])
            if p is not None and p != (cur.path if cur else None):
                cur = FileDiff(path=p, hunks=[], is_new=False, is_deleted=False, is_binary=False)
                files.setdefault(p, cur)
        elif line.startswith("+++ "):
            p = _strip_prefix(line[4:])
            if p is not None and cur is None:
                cur = FileDiff(path=p, hunks=[], is_new=False, is_deleted=False, is_binary=False)
                files.setdefault(p, cur)
    for fd in files.values():
        if fd.hunks and fd.hunks[0].old_count == 0 and fd.hunks[0].old_start == 0:
            fd.is_new = True

    # untracked 按全新文件处理
    for p in _ls_files(repo, others=True):
        rel = _norm(p)
        if paths and not _match_paths(rel, paths):
            continue
        if rel not in files:
            content = _read_head_bytes(repo, rel)
            files[rel] = FileDiff(path=rel, hunks=[], is_new=True, is_deleted=False, is_binary=_is_binary(content))

    result = [fd for fd in files.values() if not fd.is_deleted and (fd.hunks or fd.is_new)]
    # 删除检测：tracked 但工作区不存在的文件（diff输出里已有的条目合并为删除态）
    for rel in tracked:
        if (repo / rel).exists():
            continue
        if paths is not None and not _match_paths(rel, paths):
            continue
        if rel in files:
            files[rel] = replace(files[rel], is_deleted=True)
            continue
        result.append(FileDiff(path=rel, hunks=[], is_new=False, is_deleted=True, is_binary=False))
    result = [fd for fd in result if not fd.is_deleted]
    result += [fd for fd in files.values() if fd.is_deleted]
    result.sort(key=lambda fd: fd.path)
    return result


def commit(repo: Path, message: str) -> str:
    run_git(repo, "add", "-A")
    proc = _run_git_raw(repo, ["commit", "-q", "-m", message])
    if proc.returncode != 0:
        out = proc.stdout.decode("utf-8", "replace")
        err = proc.stderr.decode("utf-8", "replace")
        # 无变化时 commit 失败是正常的（提示在stdout）
        if "nothing to commit" in out + err:
            return head_commit(repo) or ""
        raise GitError(f"commit 失败: {err.strip() or out.strip()}")
    return head_commit(repo) or ""


def _norm(p: str) -> str:
    if p.startswith("b/"):
        p = p[2:]
    return p.replace("\\", "/")


def _strip_prefix(p: str) -> str | None:
    """'--- '/(+++ ')之后的路径：剥 a/ b/ 前缀；/dev/null 返回None。"""
    p = p.strip()
    if p == "/dev/null":
        return None
    if p.startswith(("a/", "b/")):
        p = p[2:]
    return p.replace("\\", "/")


def _match_paths(rel: str, paths: list[str]) -> bool:
    for pat in paths:
        if rel == pat or rel.startswith(pat.rstrip("/") + "/"):
            return True
    return False


def _ls_files(repo: Path, others: bool = False) -> list[str]:
    cmd = ["ls-files", "-z"]
    if others:
        cmd = ["ls-files", "-z", "--others", "--exclude-standard"]
    proc = _run_git_raw(repo, cmd)
    if proc.returncode != 0:
        return []
    return [s for s in proc.stdout.decode("utf-8", "replace").split("\0") if s]


def _read_head_bytes(repo: Path, rel: str) -> bytes:
    proc = _run_git_raw(repo, ["show", f"HEAD:{rel}"])
    if proc.returncode == 0:
        return proc.stdout
    try:
        return (repo / rel).read_bytes()
    except OSError:
        return b""


def _is_binary(data: bytes) -> bool:
    return b"\0" in data[:8000]
