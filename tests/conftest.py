"""测试公共设施：临时git仓库、mock LLM。单测不依赖网络。"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from bdiff.llm import LLMClient


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


@pytest.fixture(autouse=True)
def _isolate_user_config(monkeypatch):
    """测试永不读用户真实配置（~/.bdiff/config.toml），永不真实调LLM。"""
    monkeypatch.setenv("BDIFF_CONFIG", "/nonexistent/bdiff-test-config.toml")
    for k in ("BDIFF_API_KEY", "BDIFF_API_BASE", "BDIFF_MODEL"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Path:
    """已提交一版代码的样例仓库（cwd已切入，模拟真实命令行场景）。"""
    r = tmp_path / "demo"
    r.mkdir()
    monkeypatch.chdir(r)
    (r / "src").mkdir(parents=True)
    (r / "src" / "matcher.py").write_text(
        "class Matcher:\n"
        "    def __init__(self, threshold):\n"
        "        self.threshold = threshold\n"
        "\n"
        "    def match(self, name):\n"
        "        if not name:\n"
        "            return False\n"
        "        return len(name) >= self.threshold\n"
        "\n"
        "def helper():\n"
        "    pass\n",
        encoding="utf-8",
    )
    (r / "README.md").write_text("# demo\n", encoding="utf-8")
    git(r, "init", "-q")
    git(r, "add", "-A")
    git(r, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "init")
    return r


class FakeLLM(LLMClient):
    """按脚本返回的假客户端：responses 是 (system_contains, json) 列表，按序消费；
    或用函数式 script: callable(system, user) -> str。"""

    def __init__(self, script):
        super().__init__("http://fake", "k", "fake-model")
        self.script = script
        self.calls: list[tuple[str, str]] = []

    def chat(self, system: str, user: str, response_json: bool = True) -> str:
        self.calls.append((system, user))
        if callable(self.script):
            return self.script(system, user)
        for cond, resp in self.script:
            if cond in user:
                return resp
        raise AssertionError(f"FakeLLM脚本未覆盖请求: {user[:200]}")


def make_matcher_repo(repo: Path, new_body: str) -> None:
    (repo / "src" / "matcher.py").write_text(new_body, encoding="utf-8")
