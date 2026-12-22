"""现取上下文收集：每次 sync 顺着 diff 现场收集证据（不建词典，不维护）。

证据源（一期）：commit 信息、同仓库内对目标符号的引用点（调用方）、同目录文档。
全部现取，用完即弃。
"""
from __future__ import annotations

import re
from pathlib import Path

from .gitrepo import FileDiff, run_git
from .langs import code_extensions


class ContextCollector:
    def __init__(self, repo: Path, max_refs: int = 8, max_chars: int = 2500):
        self.repo = repo
        self.max_refs = max_refs
        self.max_chars = max_chars

    def collect(self, code_rel: str, symbols: list[str], fd: FileDiff) -> str:
        parts: list[str] = []

        commit_msg = self._last_commit_msg(code_rel)
        if commit_msg:
            parts.append(f"该文件最近commit信息:\n{commit_msg}")

        refs = self._find_refs(code_rel, symbols)
        if refs:
            parts.append("仓库内引用点（可能是调用方/测试）:\n" + "\n".join(refs))

        doc = self._neighbor_doc(code_rel)
        if doc:
            parts.append(f"同目录说明文档摘录:\n{doc}")

        text = "\n\n".join(parts)
        return text[: self.max_chars]

    def _last_commit_msg(self, code_rel: str) -> str:
        out = run_git(self.repo, "log", "-3", "--format=%h %ad %s%n%b", "--date=short", "--", code_rel, check=False)
        return out.strip()

    def _find_refs(self, code_rel: str, symbols: list[str]) -> list[str]:
        if not symbols:
            return []
        module = code_rel.rsplit("/", 1)[-1].rsplit(".", 1)[0]
        names = [s for s in symbols if len(s) >= 4][:5]
        if not names:
            return []
        out = run_git(
            self.repo, "grep", "-n", "-I", "-F",
            "-e", names[0], *names[1:], "--",
            *[f"*{e}" for e in code_extensions()],  # 代码扩展名从语言注册表派生
            check=False,
        )
        refs: list[str] = []
        for line in out.splitlines():
            if ":" not in line:
                continue
            path, _, content = line.partition(":")
            if path == code_rel:
                continue
            refs.append(f"{path}: {content.strip()[:160]}")
            if len(refs) >= self.max_refs:
                break
        return refs

    def _neighbor_doc(self, code_rel: str) -> str:
        d = self.repo / code_rel
        folder = d.parent if d.parent != self.repo else self.repo
        for name in ("README.md", "readme.md", "DESIGN.md", f"{d.stem}.md"):
            p = folder / name
            if p.exists() and p.is_file():
                try:
                    return p.read_text(encoding="utf-8", errors="replace")[:800]
                except OSError:
                    return ""
        return ""
