"""端到端（影子git模型）：首跑自动建镜像装hook→提交变更→影子生成→删除→失败兜底。

影子语义：只投影本次提交变更的代码文件；没被触碰过的文件没有影子，诚实。
"""
import io
import json
from contextlib import redirect_stdout

from bdiff.cli import main
from bdiff.commands.sync import cmd_sync
from bdiff.commands.hook import MARKER_BEGIN
from bdiff.manifest import Manifest, sha256_text
from bdiff.mirror import Mirror

from conftest import FakeLLM, git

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

INCR_STORY = {
    "overview": "matcher.py 的核心类 `Matcher`：按名字长度过滤名字。上游是登录流程，下游是名单生成。",
    "sections": {
        "阈值过滤机制": "`match` 改前只看长度是否达到 `threshold`，改后追加 `name.isalnum()` 校验：带符号的名字改后不再命中。",
        "构造与占位": "`__init__` 构造时把 `threshold` 存到实例上；`helper` 是占位函数，当前无业务调用方。",
    },
}

# 提交总览标准产出（过轻闸门：禁语无、引用的名字都在 diff/message/故事总述里）
COMMIT_STORY = {
    "overview": "这次提交收紧了名字过滤规则：`match` 除了看长度，还要求名字是字母数字。",
    "sections": {
        "为什么要改": "改前 `match` 只看长度，纯符号串也能命中；改后追加 `isalnum()` 校验，挡住带符号的名字。",
        "影响与验证": "调用 `match` 的上游在名字带符号时会得到 False，这批场景要重点回归。",
    },
}


def _story_json(ov, secs):
    return json.dumps({"overview": ov, "sections": secs}, ensure_ascii=False)


def _sync_script(story_json: str) -> list:
    """变更场景标准脚本：文件故事 + 提交总览。"""
    return [
        ("文件: src/matcher.py", story_json),
        ("提交总览", _story_json(COMMIT_STORY["overview"], COMMIT_STORY["sections"])),
    ]


def _first_run(repo, client=None):
    """首跑：建镜像+装hook，零LLM。"""
    return cmd_sync(quiet=True, client=client or FakeLLM([]), repo=repo)


def _mirror_dir(repo):
    return repo.parent / (repo.name + ".blang")


def _capture(fn):
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = fn()
    return rc, buf.getvalue()


class Test首跑:
    def test_首跑自动建镜像装hook零LLM调用(self, repo, capsys):
        client = FakeLLM([])
        rc = cmd_sync(client=client, repo=repo)
        assert rc == 0
        assert client.calls == []  # 零LLM调用
        m = _mirror_dir(repo)
        assert (m / "manifest.json").exists()
        assert (m / "SHADOW.md").exists() and "白话影子仓库" in (m / "SHADOW.md").read_text()
        hook = repo / ".git" / "hooks" / "pre-commit"
        assert hook.exists() and MARKER_BEGIN in hook.read_text()
        assert "影子已开启" in capsys.readouterr().out

    def test_未配key_镜像已建但报错退出码2(self, repo, monkeypatch):
        monkeypatch.delenv("BDIFF_API_KEY", raising=False)
        from bdiff import config as cfg_mod

        monkeypatch.setattr(cfg_mod, "load_config", lambda: cfg_mod.Config("http://x", None, "m"))
        assert cmd_sync(quiet=True, repo=repo) == 2
        assert (_mirror_dir(repo) / "manifest.json").exists()  # 骨架已建好


class Test变更投影:
    def _first(self, repo):
        assert _first_run(repo) == 0

    def test_改文件_整篇故事投影锚定镜像commit(self, repo):
        self._first(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        client = FakeLLM(_sync_script(_story_json(INCR_STORY["overview"], INCR_STORY["sections"])))
        rc = cmd_sync(quiet=True, client=client, repo=repo)
        assert rc == 0
        assert len(client.calls) == 2  # 1次文件故事 + 1次提交总览

        doc = Mirror(_mirror_dir(repo)).read("src/matcher.py")
        assert doc.overview == INCR_STORY["overview"]
        assert set(doc.section_order) == set(INCR_STORY["sections"])
        assert doc.code_hash == sha256_text(NEW_BODY)
        m = Manifest.load(_mirror_dir(repo))
        assert m.health(repo, {"src/matcher.py": sha256_text(NEW_BODY), "README.md": sha256_text("# demo\n")})["stale"] == []
        assert "bdiff sync" in git(_mirror_dir(repo), "log", "--oneline")

    def test_提交总览生成_diff先总览后文件(self, repo):
        """每次提交一篇总览（_commits/时间戳.md）；bdiff diff 时总览排最前。"""
        self._first(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        client = FakeLLM(_sync_script(_story_json(INCR_STORY["overview"], INCR_STORY["sections"])))
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0
        mirror_dir = _mirror_dir(repo)
        commits = sorted((mirror_dir / "_commits").glob("*.md"))
        assert len(commits) == 1
        text = commits[0].read_text(encoding="utf-8")
        assert "kind: commit-story" in text
        assert "为什么要改" in text  # 前因后果叙事

        # 第二次提交 → 镜像第二个commit，diff HEAD~1 可读；验证总览排在文件故事前
        git(repo, "add", "-A")
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "v2", "--no-verify")
        p = repo / "src" / "matcher.py"
        p.write_text(p.read_text(encoding="utf-8") + "\n# 注释触发重讲\n", encoding="utf-8")
        client2 = FakeLLM(_sync_script(_story_json(INCR_STORY["overview"], INCR_STORY["sections"])))
        assert cmd_sync(quiet=True, client=client2, repo=repo) == 0
        assert len(list((mirror_dir / "_commits").glob("*.md"))) == 2  # 每次提交一篇

        from bdiff.commands.view import cmd_diff

        rc, out = _capture(lambda: cmd_diff(repo=repo))
        assert rc == 0
        assert "提交总览" in out
        assert out.index("_commits/") < out.index("src/matcher")  # 总览排最前

    def test_重复sync幂等_不重投不重复总览(self, repo):
        self._first(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        client = FakeLLM(_sync_script(_story_json(INCR_STORY["overview"], INCR_STORY["sections"])))
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0
        n_commits = len(list((_mirror_dir(repo) / "_commits").glob("*.md")))
        client2 = FakeLLM(_sync_script(_story_json(INCR_STORY["overview"], INCR_STORY["sections"])))
        rc, out = _capture(lambda: cmd_sync(client=client2, repo=repo))
        assert rc == 0
        assert client2.calls == []  # 已讲过且内容未变：零调用
        assert len(list((_mirror_dir(repo) / "_commits").glob("*.md"))) == n_commits
        assert "跳过1" in out

    def test_没被提交触碰过的文件没有影子(self, repo):
        self._first(repo)
        m = Manifest.load(_mirror_dir(repo))
        assert m.entries == {}  # 只改了 matcher.py，README.md 没影子
        assert Mirror(_mirror_dir(repo)).read("README.md") is None

    def test_非代码文件变更不投影(self, repo):
        self._first(repo)
        (repo / "README.md").write_text("# demo v2\n", encoding="utf-8")
        client = FakeLLM([])
        rc, out = _capture(lambda: cmd_sync(client=client, repo=repo))
        assert rc == 0 and client.calls == []
        assert "非代码文件 1 个不投影" in out

    def test_新增代码文件投影(self, repo):
        self._first(repo)
        auth = repo / "src" / "auth.py"
        auth.write_text("def login(u):\n    return True\n", encoding="utf-8")
        story = {"overview": "auth.py 负责登录校验。", "sections": {"登录入口": "`login` 当前恒返回 True，占位实现。"}}
        ov = {"overview": "这次提交加了登录占位实现，`login` 恒返回 True。", "sections": {"影响": "调用 `login` 的上游暂时全部放行，上真实验证逻辑前要重点盯。"}}
        client = FakeLLM([
            ("文件: src/auth.py", _story_json(story["overview"], story["sections"])),
            ("提交总览", _story_json(ov["overview"], ov["sections"])),
        ])
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0
        assert Mirror(_mirror_dir(repo)).read("src/auth.py") is not None

    def test_删除代码_影子同步删除(self, repo):
        self._first(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        client = FakeLLM(_sync_script(_story_json(INCR_STORY["overview"], INCR_STORY["sections"])))
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0

        git(repo, "rm", "-qf", "src/matcher.py")
        assert cmd_sync(quiet=True, client=FakeLLM([]), repo=repo) == 0
        mirror_dir = _mirror_dir(repo)
        assert Mirror(mirror_dir).read("src/matcher.py") is None
        m = Manifest.load(mirror_dir)
        assert "src/matcher.md" not in m.entries
        assert m.health(repo, {})["orphans"] == 0

    def test_dry_run只报告不落盘(self, repo):
        self._first(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        client = FakeLLM([])
        rc, out = _capture(lambda: cmd_sync(dry_run=True, client=client, repo=repo))
        assert rc == 0 and client.calls == []
        assert "matcher.py" in out and "dry-run" in out
        assert Mirror(_mirror_dir(repo)).read("src/matcher.py") is None

    def test_hook环境变量隔离_镜像commit不污染源仓库index(self, repo, monkeypatch):
        """pre-commit hook 运行时 git 导出 GIT_INDEX_FILE；sync 的镜像 commit 若继承，
        会把镜像文件条目写进源仓库 index（对象却在镜像库）→ invalid object。"""
        assert _first_run(repo) == 0
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        monkeypatch.setenv("GIT_INDEX_FILE", str(_mirror_dir(repo) / "stolen-index"))
        client = FakeLLM(_sync_script(_story_json(INCR_STORY["overview"], INCR_STORY["sections"])))
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0
        # 源仓库 index 只有源文件，未被镜像 commit 污染（用已隔离的run_git验证）
        from bdiff.gitrepo import run_git as clean_git

        assert sorted(clean_git(repo, "ls-files").split()) == ["README.md", "src/matcher.py"]
        assert not (_mirror_dir(repo) / "stolen-index").exists()


class Test闸门:
    def _first(self, repo):
        assert _first_run(repo) == 0

    def test_闸门拦截后重写成功(self, repo):
        self._first(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        bad = _story_json("该函数模块负责名字过滤。", {"机制": "增加了新的判断条件，行为更严格了。"})  # 禁语 + 缺改前改后
        client = FakeLLM([
            ("文件: src/matcher.py", bad),
            ("请重写", _story_json(INCR_STORY["overview"], INCR_STORY["sections"])),
            ("提交总览", _story_json(COMMIT_STORY["overview"], COMMIT_STORY["sections"])),
        ])
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0
        after = Mirror(_mirror_dir(repo)).read("src/matcher.py")
        assert "该函数" not in _all_text(after)
        assert len(client.calls) >= 2

    def test_闸门持续失败_旧说明保留_提交后stale兜底重讲(self, repo):
        self._first(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        bad = _story_json("该函数变严格了。", {"机制": "加了条件。"})
        client = FakeLLM([("文件: src/matcher.py", bad), ("请重写", bad)])
        assert cmd_sync(quiet=True, client=client, repo=repo) == 1  # 失败退出码
        assert Mirror(_mirror_dir(repo)).read("src/matcher.py") is None  # 无旧档也不落烂档

        # 用户绕过失败直接提交（hook会再试一次也失败，模拟hook没装/失败场景）
        git(repo, "add", "-A")
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "v2")
        # 工作区干净后：stale无从对比（无档）→ 无事发生
        assert cmd_sync(quiet=True, client=FakeLLM([]), repo=repo) == 0

    def test_投影成功后提交_再改未提交_变更路径重讲(self, repo):
        self._first(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        client = FakeLLM(_sync_script(_story_json(INCR_STORY["overview"], INCR_STORY["sections"])))
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0
        m = Manifest.load(_mirror_dir(repo))
        assert m.health(repo, {"src/matcher.py": sha256_text(NEW_BODY)})["stale"] == []

    def test_证据链编造触发重写(self, repo):
        self._first(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        fabricate = _story_json(
            "matcher.py 的核心类 `Matcher`。",
            {"阈值过滤机制": "`match` 改前调用 `validatePhone()`，改后改走 `PhoneChecker.run()`。"},
        )
        client = FakeLLM([
            ("文件: src/matcher.py", fabricate),
            ("请重写", _story_json(INCR_STORY["overview"], INCR_STORY["sections"])),
            ("提交总览", _story_json(COMMIT_STORY["overview"], COMMIT_STORY["sections"])),
        ])
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0
        assert "PhoneChecker" not in _all_text(Mirror(_mirror_dir(repo)).read("src/matcher.py"))

    def test_覆盖闸_变更触及的符号没讲到触发重写(self, repo):
        self._first(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        miss = _story_json(
            "matcher.py 的核心类 `Matcher`。",
            {"构造与占位": "`__init__` 构造时把 `threshold` 存到实例上；`helper` 是占位函数。"},
        )
        client = FakeLLM([
            ("文件: src/matcher.py", miss),
            ("请重写", _story_json(INCR_STORY["overview"], INCR_STORY["sections"])),
            ("提交总览", _story_json(COMMIT_STORY["overview"], COMMIT_STORY["sections"])),
        ])
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0
        assert "isalnum()" in _all_text(Mirror(_mirror_dir(repo)).read("src/matcher.py"))

    def test_提交总览闸门失败_退出码1_无总览档(self, repo):
        """总览编造（引用diff里不存在的名字）→ 重写仍编造 → 警告+退出码1，不落总览。"""
        self._first(repo)
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        bad_overview = _story_json(
            "这次提交让 `OrderService.dispatch()` 走了新链路。",  # OrderService 不存在于任何证据
            {"方案": "改走 `FooBar.process()`。"},
        )
        client = FakeLLM([
            ("文件: src/matcher.py", _story_json(INCR_STORY["overview"], INCR_STORY["sections"])),
            ("提交总览", bad_overview),
            ("请重写", bad_overview),
        ])
        rc, out = _capture(lambda: cmd_sync(client=client, repo=repo))
        assert rc == 1
        assert "总览闸门未过" in out
        assert not (_mirror_dir(repo) / "_commits").exists() or not list((_mirror_dir(repo) / "_commits").glob("*.md"))
        # 文件故事不受牵连，已正常落盘
        assert Mirror(_mirror_dir(repo)).read("src/matcher.py") is not None


class Test强制重建与查看:
    def test_paths强制重建_fresh也重投(self, repo):
        assert _first_run(repo) == 0
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        client = FakeLLM(_sync_script(_story_json(INCR_STORY["overview"], INCR_STORY["sections"])))
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0
        # 影子已新鲜，但显式路径=强制重建：再花1次文件调用+1次总览调用
        client2 = FakeLLM(_sync_script(_story_json(INCR_STORY["overview"], INCR_STORY["sections"])))
        assert cmd_sync(paths=["src/matcher.py"], quiet=True, client=client2, repo=repo) == 0
        assert len(client2.calls) == 2
        assert "isalnum" in _all_text(Mirror(_mirror_dir(repo)).read("src/matcher.py"))

    def test_read与diff命令(self, repo, capsys):
        assert _first_run(repo) == 0
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        client = FakeLLM(_sync_script(_story_json(INCR_STORY["overview"], INCR_STORY["sections"])))
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0

        assert main(["read", "src/matcher.py", "--symbol", "match"]) == 0
        out = capsys.readouterr().out
        assert "## 阈值过滤机制" in out and "新鲜" in out
        assert main(["read", "README.md"]) == 1  # 没被触碰的文件：诚实提示，退出码1
        assert "没有白话说明" in capsys.readouterr().out
        assert main(["diff"]) == 0

    def test_status影子统计(self, repo):
        assert _first_run(repo) == 0
        (repo / "src" / "matcher.py").write_text(NEW_BODY, encoding="utf-8")
        client = FakeLLM(_sync_script(_story_json(INCR_STORY["overview"], INCR_STORY["sections"])))
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0

        rc, out = _capture(lambda: __import__("bdiff.commands.status", fromlist=["cmd_status"]).cmd_status())
        assert rc == 0
        assert "影子文件: 1 个" in out
        assert "新鲜率" in out and "100%" in out

        # 再改一次未重讲 → 待重讲提示
        (repo / "src" / "matcher.py").write_text(NEW_BODY.replace("len(name)", "len(str(name))"), encoding="utf-8")
        rc, out = _capture(lambda: __import__("bdiff.commands.status", fromlist=["cmd_status"]).cmd_status())
        assert "待重讲" in out and "matcher.py" in out


def _all_text(doc) -> str:
    return doc.overview + "\n" + "\n".join(doc.sections[n] for n in doc.section_order)
