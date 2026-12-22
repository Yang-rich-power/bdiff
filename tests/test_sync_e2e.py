"""端到端：init→sync(mock LLM)→镜像diff可读→status数字正确→删除→闸门失败路径。"""
import json
import os

from bdiff.cli import main
from bdiff.commands.init import cmd_init
from bdiff.commands.sync import cmd_sync
from bdiff.manifest import Manifest, sha256_text
from bdiff.mirror import Mirror

from conftest import FakeLLM, git

OLD_BODY = (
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
    "    pass\n"
)

NEW_BODY = (
    "class Matcher:\n"
    "    def __init__(self, threshold):\n"
    "        self.threshold = threshold\n"
    "\n"
    "    def match(self, name):\n"
    "        if not name:\n"
    "            return False\n"
    "        return len(name) >= self.threshold and name.isalnum()\n"
    "\n"
    "def helper():\n"
    "    pass\n"
)


def _overview_json(text="匹配器：按名字长度过滤。"):
    return json.dumps({"overview": text}, ensure_ascii=False)


def _section_json(name, text):
    return json.dumps({name: text}, ensure_ascii=False)


GOOD_INIT = {
    "Matcher": "matcher.py 的核心类，负责按 `threshold` 过滤名字。",
    "__init__": "构造时把 `threshold` 存到实例上，后续 `match` 直接读它。",
    "match": "`match` 在名字为空时返回 False，否则比较长度与 `threshold`。",
    "helper": "占位工具函数，当前无业务调用方。",
}


def fake_for_init_sections():
    script = [
        ("项目分级清单", _classify_json()),
        ("文件总述", _overview_json()),
    ]
    for name, text in GOOD_INIT.items():
        script.append((f"目标符号: {name}", _section_json(name, text)))
    return script


def _classify_json(overview="demo项目：名字匹配示例。主流程是按阈值过滤名字。"):
    return json.dumps(
        {
            "overview": overview,
            "core": ["src/matcher.py"],
            "brief": {"README.md": "项目说明文档，不含代码逻辑。"},
        },
        ensure_ascii=False,
    )


class TestInit:
    def test_init_建骨架不调LLM(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        assert cmd_init(quiet=True) == 0
        mirror = repo.parent / "demo.blang"
        assert (mirror / "manifest.json").exists()
        m = Manifest.load(mirror)
        assert "src/matcher.md" in m.entries
        assert m.entries["src/matcher.md"].code == "src/matcher.py"
        commits = git(mirror, "log", "--oneline")
        assert "bdiff init" in commits


class TestSyncFresh:
    def test_新文件全量投影_镜像与锚定正确(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        cmd_init(quiet=True)
        client = FakeLLM(fake_for_init_sections())
        rc = cmd_sync(all_files=True, quiet=True, client=client, repo=repo)
        assert rc == 0

        doc = Mirror(repo.parent / "demo.blang").read("src/matcher.py")
        assert doc.overview == "匹配器：按名字长度过滤。"
        assert set(doc.section_order) == {"Matcher", "__init__", "match", "helper"}
        assert doc.code_hash == sha256_text(OLD_BODY)

        m = Manifest.load(repo.parent / "demo.blang")
        h = m.health(repo, {"src/matcher.py": sha256_text(OLD_BODY), "README.md": sha256_text("# demo\n")})
        assert h["stale"] == []
        # README.md 降级语言：仅总述无小节（诚实标注）
        rdoc = Mirror(repo.parent / "demo.blang").read("README.md")
        assert rdoc.section_order == []
        # 镜像自动commit
        log = git(repo.parent / "demo.blang", "log", "--oneline")
        assert "bdiff sync" in log

    def test_未配key报错退出码2(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        cmd_init(quiet=True)
        monkeypatch.delenv("BDIFF_API_KEY", raising=False)
        from bdiff import config as cfg_mod

        monkeypatch.setattr(cfg_mod, "load_config", lambda: cfg_mod.Config("http://x", None, "m"))
        assert cmd_sync(all_files=True, quiet=True, repo=repo) == 2


class TestSyncModify:
    def _first_sync(self, repo):
        cmd_init(quiet=True)
        client = FakeLLM(fake_for_init_sections())
        assert cmd_sync(all_files=True, quiet=True, client=client, repo=repo) == 0

    def test_小节级更新_未触及小节原样(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        self._first_sync(repo)
        before = Mirror(repo.parent / "demo.blang").read("src/matcher.py")
        helper_old = before.sections["helper"]
        matcher_old = before.sections["Matcher"]

        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        good = (
            "`match` 改前只看长度是否达到 `threshold`，改后追加 `name.isalnum()` 校验："
            "带符号的名字改后不再命中。"
        )
        client = FakeLLM([
            ("目标符号: match", _section_json("match", good)),
        ])
        rc = cmd_sync(quiet=True, client=client, repo=repo)
        assert rc == 0

        after = Mirror(repo.parent / "demo.blang").read("src/matcher.py")
        assert "isalnum()" in after.sections["match"]
        assert "改前" in after.sections["match"] and "改后" in after.sections["match"]
        assert after.sections["helper"] == helper_old  # 未触及小节一字节不动
        assert after.sections["Matcher"] == matcher_old
        assert after.code_hash == sha256_text(NEW_BODY)  # frontmatter程序更新

        m = Manifest.load(repo.parent / "demo.blang")
        assert m.health(repo, {"src/matcher.py": sha256_text(NEW_BODY), "README.md": sha256_text("# demo\n")})["freshness"] == 1.0

    def test_闸门拦截后重写成功(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        self._first_sync(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        bad = "该函数增加了一个新的判断条件，现在行为更严格了。"  # 禁语 + 缺改前改后
        good = "`match` 改前长度达标即命中，改后还要求 `name.isalnum()` 为真。"
        client = FakeLLM([
            ("目标符号: match", _section_json("match", bad)),
            ("请重写", _section_json("match", good)),
        ])
        rc = cmd_sync(quiet=True, client=client, repo=repo)
        assert rc == 0
        after = Mirror(repo.parent / "demo.blang").read("src/matcher.py")
        assert "该函数" not in after.sections["match"]
        # 至少两次LLM调用（初写+重写）
        assert len(client.calls) >= 2

    def test_闸门持续失败_文件标记失败不落盘(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        self._first_sync(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        bad = "该函数变严格了。"
        client = FakeLLM([
            ("目标符号: match", _section_json("match", bad)),
            ("请重写", _section_json("match", bad)),
        ])
        rc = cmd_sync(quiet=True, client=client, repo=repo)
        assert rc == 1  # 失败退出码
        after = Mirror(repo.parent / "demo.blang").read("src/matcher.py")
        assert after.sections["match"] == GOOD_INIT["match"]  # 旧说明保留
        m = Manifest.load(repo.parent / "demo.blang")
        assert m.health(repo, {"src/matcher.py": sha256_text(NEW_BODY)})["stale"] == ["src/matcher.py"]

    def test_证据链编造触发重写(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        self._first_sync(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        fabricate = "`match` 改前调用 `validatePhone()`，改后改走 `PhoneChecker.run()`。"
        good = "`match` 改前长度达标即命中，改后还要求 `name.isalnum()` 为真。"
        client = FakeLLM([
            ("目标符号: match", _section_json("match", fabricate)),
            ("请重写", _section_json("match", good)),
        ])
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0
        after = Mirror(repo.parent / "demo.blang").read("src/matcher.py")
        assert "PhoneChecker" not in after.sections["match"]

    def test_删除代码_镜像同步删除无孤儿(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        self._first_sync(repo)
        git(repo, "rm", "-q", "src/matcher.py")
        client = FakeLLM([])
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0
        mirror_dir = repo.parent / "demo.blang"
        assert Mirror(mirror_dir).read("src/matcher.py") is None
        m = Manifest.load(mirror_dir)
        assert "src/matcher.md" not in m.entries
        from bdiff.manifest import sha256_text
        assert m.health(repo, {"README.md": sha256_text("# demo\n")})["orphans"] == 0  # 无孤儿

    def test_status_三数字(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        self._first_sync(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        (repo / "src" / "auth.py").write_text("def login(u):\n    return True\n", encoding="utf-8")
        import io
        from contextlib import redirect_stdout

        buf = io.StringIO()
        with redirect_stdout(buf):
            from bdiff.commands.status import cmd_status

            cmd_status()
        out = buf.getvalue()
        assert "覆盖率" in out and "新鲜率" in out and "孤儿" in out
        assert "auth.py" in out  # 未覆盖提示
        assert "matcher.py" in out  # 过期提示

    def test_read与diff命令(self, repo, monkeypatch, capsys):
        monkeypatch.chdir(repo)
        self._first_sync(repo)
        assert main(["read", "src/matcher.py", "--symbol", "match"]) == 0
        out = capsys.readouterr().out
        assert "## match" in out and "新鲜" in out
        # 再同步一次产生第二个commit后 diff 才有内容
        assert main(["diff"]) == 0
        out = capsys.readouterr().out
        assert ("没有白话变更" in out) or ("diff" in out)
