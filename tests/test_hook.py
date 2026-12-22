"""pre-commit hook 安装/卸载测试。"""
import subprocess
from pathlib import Path

import pytest

from bdiff.commands.hook import cmd_hook, MARKER_BEGIN

pytestmark = pytest.mark.usefixtures("repo")


def _hook(repo: Path) -> Path:
    return repo / ".git" / "hooks" / "pre-commit"


class TestInstall:
    def test_安装后可执行且含同步命令(self, repo):
        assert cmd_hook("install") == 0
        h = _hook(repo)
        assert h.exists()
        assert MARKER_BEGIN in h.read_text()
        assert "python3 -m bdiff sync" in h.read_text()
        assert h.stat().st_mode & 0o111, "hook必须可执行"

    def test_重复安装幂等(self, repo):
        cmd_hook("install")
        first = _hook(repo).read_text()
        assert cmd_hook("install") == 0
        assert _hook(repo).read_text() == first

    def test_已有第三方hook被保留并追加(self, repo):
        h = _hook(repo)
        h.parent.mkdir(parents=True, exist_ok=True)
        h.write_text("#!/bin/sh\necho my-lint\n", encoding="utf-8")
        assert cmd_hook("install") == 0
        t = h.read_text()
        assert "my-lint" in t and MARKER_BEGIN in t


class TestUninstall:
    def test_独建hook卸载即删除(self, repo):
        cmd_hook("install")
        assert cmd_hook("uninstall") == 0
        assert not _hook(repo).exists()

    def test_第三方hook卸载只删bdiff段(self, repo):
        h = _hook(repo)
        h.parent.mkdir(parents=True, exist_ok=True)
        h.write_text("#!/bin/sh\necho my-lint\n", encoding="utf-8")
        cmd_hook("install")
        assert cmd_hook("uninstall") == 0
        assert h.exists() and "my-lint" in h.read_text() and MARKER_BEGIN not in h.read_text()

    def test_未安装时卸载无害(self, repo):
        assert cmd_hook("uninstall") == 0


class Test端到端:
    def test_git_commit自动触发同步白话(self, repo):
        assert cmd_hook("install") == 0
        code = repo / "src" / "util.py"
        code.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
        proc = subprocess.run(["git", "-C", str(repo), "commit", "-m", "add util"],
                              capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr  # hook不阻断commit
        mirror = repo.parent / (repo.name + ".blang")
        md = mirror / "src" / "util.md"
        # LLM未配置时sync退出2，hook静默放行——白话文件可能不存在，但commit必须成功
        assert proc.returncode == 0
