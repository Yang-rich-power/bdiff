"""分级投影：首投分类→核心全投影/边缘一句话档；触碰升级；强制建档；PROJECT.md。"""
import json

import pytest

from bdiff.cli import main
from bdiff.commands.init import cmd_init
from bdiff.commands.sync import _classify_project, _need_classify, cmd_sync
from bdiff.manifest import Manifest, sha256_text
from bdiff.mirror import Mirror

from conftest import FakeLLM, git

UTILS_BODY = (
    "def fmt(ts):\n"
    "    return str(ts)\n"
    "\n"
    "def parse(s):\n"
    "    return int(s)\n"
)
UTILS_NEW = (
    "def fmt(ts):\n"
    "    return str(ts) + 'Z'\n"
    "\n"
    "def parse(s):\n"
    "    return int(s)\n"
)

GOOD_SECTIONS = {
    "Matcher": "matcher.py 的核心类，负责按 `threshold` 过滤名字。",
    "__init__": "构造时把 `threshold` 存到实例上。",
    "match": "`match` 在名字为空时返回 False，否则比较长度与 `threshold`。",
    "helper": "占位工具函数，当前无业务调用方。",
    "fmt": "`fmt` 把时间戳转成字符串。",
    "parse": "`parse` 把字符串转回整数。",
}


def _j(obj):
    return json.dumps(obj, ensure_ascii=False)


def _section_script():
    return [(f"目标符号: {name}", _j({name: text})) for name, text in GOOD_SECTIONS.items()]


def _setup_tiered(repo):
    """matcher=核心全投影，date_helper=边缘一句话档，README=边缘一句话档。"""
    (repo / "src" / "util").mkdir(parents=True)
    (repo / "src" / "util" / "date_helper.py").write_text(UTILS_BODY, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "add utils")
    cmd_init(quiet=True)
    script = [
        (
            "项目分级清单",
            _j({
                "overview": "demo项目：核心是名字匹配，工具函数在util下。",
                "core": ["src/matcher.py"],
                "brief": {
                    "src/util/date_helper.py": "日期格式化小工具，与主流程无关。",
                    "README.md": "项目说明文档，不含代码逻辑。",
                },
            }),
        ),
        ("文件总述", _j({"overview": "匹配器：按名字长度过滤。"})),
        *_section_script(),
    ]
    client = FakeLLM(script)
    assert cmd_sync(all_files=True, quiet=True, client=client, repo=repo) == 0
    return client


class Test首投分级:
    def test_核心全投影_边缘一句话档_PROJECTmd生成(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        client = _setup_tiered(repo)
        mirror_dir = repo.parent / "demo.blang"

        pm = (mirror_dir / "PROJECT.md").read_text(encoding="utf-8")
        assert "项目脉络" in pm and "核心是名字匹配" in pm
        assert "- src/matcher.py" in pm
        assert "src/util/date_helper.py — 日期格式化小工具" in pm

        mdoc = Mirror(mirror_dir).read("src/matcher.py")
        assert set(mdoc.section_order) == {"Matcher", "__init__", "match", "helper"}
        udoc = Mirror(mirror_dir).read("src/util/date_helper.py")
        assert udoc.overview == "日期格式化小工具，与主流程无关。"
        assert udoc.section_order == []  # 一句话档：无符号小节

        m = Manifest.load(mirror_dir)
        assert m.entries["src/util/date_helper.md"].level == "brief"
        assert m.entries["src/matcher.md"].level == "core"
        assert m.project and m.project["files"] == 3
        # 分级只花1次调用；小节调用全部集中在核心文件
        assert sum(1 for _, u in client.calls if "项目分级清单" in u) == 1
        assert all("matcher" in u for _, u in client.calls if "目标符号" in u)

    def test_已分级后再all_补新文件且不重新分类(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        _setup_tiered(repo)
        mirror_dir = repo.parent / "demo.blang"
        (repo / "src" / "auth.py").write_text("def login(u):\n    return bool(u)\n", encoding="utf-8")
        client = FakeLLM([
            ("文件总述", _j({"overview": "登录入口。"})),
            ("目标符号: login", _j({"login": "`login` 非空用户即放行。"})),
        ])
        assert cmd_sync(all_files=True, quiet=True, client=client, repo=repo) == 0
        assert all("项目分级清单" not in u for _, u in client.calls)  # 跳过分类调用
        mdoc = Mirror(mirror_dir).read("src/auth.py")
        assert "login" in mdoc.section_order  # 新文件默认全投影

    def test_分类失败_降级全投影_下次重试分级(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        (repo / "src" / "util").mkdir(parents=True)
        (repo / "src" / "util" / "date_helper.py").write_text(UTILS_BODY, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "add utils")
        cmd_init(quiet=True)

        def script(system, user):
            if "项目分级清单" in user:
                return "这不是JSON输出"
            if "目标符号" in user:
                for name, text in GOOD_SECTIONS.items():
                    if f"目标符号: {name}" in user:
                        return _j({name: text})
            if "文件总述" in user:
                return _j({"overview": "文件总述占位。"})
            raise AssertionError(f"FakeLLM脚本未覆盖: {user[:120]}")

        client = FakeLLM(script)
        assert cmd_sync(all_files=True, quiet=True, client=client, repo=repo) == 0
        mirror_dir = repo.parent / "demo.blang"
        assert not (mirror_dir / "PROJECT.md").exists()  # 分类失败不生成总览
        m = Manifest.load(mirror_dir)
        assert m.project is None
        assert _need_classify(mirror_dir, m)  # 下次--all会重试
        udoc = Mirror(mirror_dir).read("src/util/date_helper.py")
        assert set(udoc.section_order) == {"fmt", "parse"}  # 降级：全部全投影


class Test升级与强制建档:
    def test_触碰一句话档_自动升级全投影(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        _setup_tiered(repo)
        mirror_dir = repo.parent / "demo.blang"
        pm_before = (mirror_dir / "PROJECT.md").read_text(encoding="utf-8")

        (repo / "src" / "util" / "date_helper.py").write_text(UTILS_NEW, encoding="utf-8")
        client = FakeLLM([
            ("目标符号: fmt", _j({"fmt": "`fmt` 改前直接转字符串，改后末尾追加 `Z` 字符。"})),
            ("目标符号: parse", _j({"parse": GOOD_SECTIONS["parse"]})),
        ])
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0

        udoc = Mirror(mirror_dir).read("src/util/date_helper.py")
        assert "追加 `Z`" in udoc.sections["fmt"]
        assert udoc.sections["parse"] == GOOD_SECTIONS["parse"]
        m = Manifest.load(mirror_dir)
        assert m.entries["src/util/date_helper.md"].level == "core"  # 升级
        assert udoc.code_hash == sha256_text(UTILS_NEW)
        # 总览不自动更新（局限：重分级需删PROJECT.md重跑--all）
        assert (mirror_dir / "PROJECT.md").read_text(encoding="utf-8") == pm_before

    def test_sync指定路径_一句话档强制完整建档(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        _setup_tiered(repo)
        mirror_dir = repo.parent / "demo.blang"
        client = FakeLLM(_section_script())
        assert cmd_sync(paths=["src/util/date_helper.py"], quiet=True, client=client, repo=repo) == 0
        udoc = Mirror(mirror_dir).read("src/util/date_helper.py")
        assert set(udoc.section_order) == {"fmt", "parse"}
        m = Manifest.load(mirror_dir)
        assert m.entries["src/util/date_helper.md"].level == "core"

    def test_sync指定路径_已完整建档的文件不空跑(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        _setup_tiered(repo)
        client = FakeLLM([])  # 若误触发建档会因脚本未覆盖而报错
        assert cmd_sync(paths=["src/matcher.py"], quiet=True, client=client, repo=repo) == 0

    def test_一句话档未触碰_增量sync不升级(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        _setup_tiered(repo)
        mirror_dir = repo.parent / "demo.blang"
        udoc_before = Mirror(mirror_dir).read("src/util/date_helper.py")
        client = FakeLLM([])
        assert cmd_sync(quiet=True, client=client, repo=repo) == 0  # 无变更，无事发生
        udoc = Mirror(mirror_dir).read("src/util/date_helper.py")
        assert udoc.section_order == udoc_before.section_order == []
        m = Manifest.load(mirror_dir)
        assert m.entries["src/util/date_helper.md"].level == "brief"


class Test中断持久化:
    def test_中途崩溃_分级与已完成文件已落盘_重跑不重复花钱(self, repo, monkeypatch):
        monkeypatch.chdir(repo)
        from bdiff.mirror import Mirror as _Mirror
        orig = _Mirror.write_sections
        calls = {"n": 0}

        def boom(self, rel, updates):
            calls["n"] += 1
            if calls["n"] >= 1:  # 第一个核心文件写小节时模拟进程被杀
                raise RuntimeError("模拟进程被杀")
            return orig(self, rel, updates)

        monkeypatch.setattr(_Mirror, "write_sections", boom)
        (repo / "src" / "util").mkdir(parents=True)
        (repo / "src" / "util" / "date_helper.py").write_text(UTILS_BODY, encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "add utils")
        cmd_init(quiet=True)
        script = [
            ("项目分级清单", _j({
                "overview": "demo项目：核心是名字匹配。",
                "core": ["src/matcher.py"],
                "brief": {"src/util/date_helper.py": "日期格式化小工具。"},
            })),
            ("文件总述", _j({"overview": "匹配器。"})),
            *_section_script(),
        ]
        client = FakeLLM(script)
        mirror_dir = repo.parent / "demo.blang"
        with pytest.raises(RuntimeError):
            cmd_sync(all_files=True, quiet=True, client=client, repo=repo)

        m = Manifest.load(mirror_dir)
        assert m.project is not None  # 分级标记已先落盘
        assert m.get("src/util/date_helper.md").level == "brief"  # 一句话档已锚定
        assert m.get("src/matcher.md").code_hash == ""  # 崩溃文件未锚定，重跑会补
        assert _need_classify(mirror_dir, m) is False  # 重跑不再重新分类


class Test清单排序与截断兜底:
    def test_代码优先排序_截断外产物自动一句话档零LLM(self, tmp_path):
        # data排在前面模拟字母序陷阱：分类清单必须代码优先，产物截断外零LLM调用
        files = [f"data/b{i:03d}.json" for i in range(305)] + ["src/main.py"]
        for rel in files:
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("{}", encoding="utf-8")
        (tmp_path / "src" / "main.py").write_text("def main():\n    pass\n", encoding="utf-8")

        client = FakeLLM([
            ("项目分级清单", _j({"overview": "主线在main.py。", "core": ["src/main.py"], "brief": {}})),
        ])
        mirror_dir = tmp_path / "m.blang"
        mirror_dir.mkdir()
        manifest = Manifest.load(mirror_dir)
        pmap = _classify_project(client, tmp_path, Mirror(mirror_dir), manifest, "h", files, quiet=True)

        assert pmap["core"] == ["src/main.py"]
        assert len(client.calls) == 1  # 只有分类1次调用，305个产物文件零LLM
        user = client.calls[0][1]
        assert "src/main.py" in user
        assert "data/b000.json" in user and "data/b200.json" not in user  # 每目录抽样10个
        assert "data/" in user and "共305个" in user  # 目录总数标注，LLM可整体归档
        d = Mirror(mirror_dir).read("data/b200.json")  # 抽样外：自动一句话档
        assert d is not None and "截断" in d.overview and "sync" in d.overview
        assert manifest.get("data/b200.json.md").level == "brief"
        assert manifest.get("data/b000.json.md").level == "brief"  # 清单内未标记的也兜底

    def test_每目录抽样_公平分配_总数标注(self, tmp_path):
        # 程序只管机械公平：每目录非代码文件抽样≤10并标注目录总数；语义判断全归LLM
        def make(rel, text="{}"):
            p = tmp_path / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")

        files = (
            [f"output/snapshots/s{i:02d}.json" for i in range(20)]  # 20个：抽样10+总数标注
            + [f"config/c{i}.yaml" for i in range(6)]  # 6个：全进清单
            + [f"notes/n{i:02d}.txt" for i in range(19)]  # 19个：抽样10
            + ["src/main.py"]
        )
        for rel in files:
            make(rel)
        make("src/main.py", "def main():\n    pass\n")

        client = FakeLLM([
            ("项目分级清单", _j({"overview": "o", "core": ["src/main.py"], "brief": {}})),
        ])
        mirror_dir = tmp_path / "m.blang"
        mirror_dir.mkdir()
        manifest = Manifest.load(mirror_dir)
        pmap = _classify_project(client, tmp_path, Mirror(mirror_dir), manifest, "h", files, quiet=True)

        assert pmap["core"] == ["src/main.py"]
        user = client.calls[0][1]
        assert "config/c0.yaml" in user  # 少量配置目录全进清单
        assert "output/snapshots/s00.json" in user and "output/snapshots/s19.json" not in user  # 抽样10个
        assert "output/snapshots/" in user and "共20个" in user  # 目录总数标注，LLM可整体归档
        assert "notes/n00.txt" in user and "notes/n15.txt" not in user  # 每目录最多10个
        d = Mirror(mirror_dir).read("output/snapshots/s15.json")  # 抽样外：兜底一句话档
        assert d is not None and manifest.get("output/snapshots/s15.json.md").level == "brief"

    def test_清单内未标记的非代码文件兜底一句话档_不进全投影(self, repo):
        # LLM看了清单但没标记的“其他”文件：兜底一句话档，绝不进全投影循环烧LLM
        # （真投教训：114个黑板快照混进清单位，LLM漏标后逐个全投影，一小时烧掉600次调用）
        (repo / "src" / "util").mkdir(parents=True)
        (repo / "src" / "util" / "date_helper.py").write_text(UTILS_BODY, encoding="utf-8")
        snap = repo / "data" / "snap"
        snap.mkdir(parents=True)
        for i in range(130):
            (snap / f"s{i:03d}.json").write_text(_j({"i": i}), encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "add snaps")
        cmd_init(quiet=True)
        # 脚本只覆盖分类+matcher投影：任何s*.json进全投影循环都会AssertionError
        script = [
            (
                "项目分级清单",
                _j({
                    "overview": "demo项目：核心是名字匹配。",
                    "core": ["src/matcher.py"],
                    "brief": {"src/util/date_helper.py": "日期格式化小工具。"},
                }),
            ),
            ("文件总述", _j({"overview": "匹配器：按名字长度过滤。"})),
            *_section_script(),
        ]
        client = FakeLLM(script)
        assert cmd_sync(all_files=True, quiet=True, client=client, repo=repo) == 0
        mirror_dir = repo.parent / (repo.name + ".blang")
        m = Manifest.load(mirror_dir)
        for i in (0, 65, 129):
            e = m.get(f"data/snap/s{i:03d}.json.md")
            assert e is not None and e.level == "brief" and e.code_hash
        d = Mirror(mirror_dir).read("data/snap/s000.json")
        assert d is not None and "讲解" in d.overview and "sync" in d.overview
        # 分类prompt里每目录只抽样10个：s000在清单，s100不在
        assert "s000.json" in client.calls[0][1] and "s100.json" not in client.calls[0][1]

    def test_目录级归档_LLM语义判断_程序机械展开(self, repo):
        # LLM在目录粒度做语义归档（"这些是黑板快照"），程序机械展开锚定整目录——职责分明
        (repo / "src" / "util").mkdir(parents=True)
        (repo / "src" / "util" / "date_helper.py").write_text(UTILS_BODY, encoding="utf-8")
        snap = repo / "data" / "snap"
        snap.mkdir(parents=True)
        for i in range(15):
            (snap / f"s{i:02d}.json").write_text(_j({"i": i}), encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "add snaps")
        cmd_init(quiet=True)
        # 脚本不含任何s*.json文件级投影请求：目录展开若失败退回全投影会AssertionError
        script = [
            (
                "项目分级清单",
                _j({
                    "overview": "demo项目：核心是名字匹配。",
                    "core": ["src/matcher.py"],
                    "brief": {
                        "src/util/date_helper.py": "日期格式化小工具。",
                        "data/snap/": "决策流程的黑板快照。",
                    },
                }),
            ),
            ("文件总述", _j({"overview": "匹配器。"})),
            *_section_script(),
        ]
        client = FakeLLM(script)
        assert cmd_sync(all_files=True, quiet=True, client=client, repo=repo) == 0
        mirror_dir = repo.parent / (repo.name + ".blang")
        m = Manifest.load(mirror_dir)
        for i in (0, 7, 12):  # 抽样内+抽样外都应被目录归档覆盖
            e = m.get(f"data/snap/s{i:02d}.json.md")
            assert e is not None and e.level == "brief" and e.code_hash
        d = Mirror(mirror_dir).read("data/snap/s07.json")
        assert d is not None and "黑板快照" in d.overview  # LLM的话，不是程序兜底文案
        root = (mirror_dir / "PROJECT.md").read_text(encoding="utf-8")
        assert "边缘目录" in root and "data/snap/" in root and "黑板快照" in root


class TestReadOverview:
    def test_有总览_输出PROJECTmd(self, repo, monkeypatch, capsys):
        monkeypatch.chdir(repo)
        _setup_tiered(repo)
        assert main(["read", "--overview"]) == 0
        out = capsys.readouterr().out
        assert "PROJECT 总览" in out and "核心文件" in out and "边缘文件" in out

    def test_无总览_提示先sync_all(self, repo, monkeypatch, capsys):
        monkeypatch.chdir(repo)
        cmd_init(quiet=True)
        assert main(["read", "--overview"]) == 1
        assert "sync --all" in capsys.readouterr().out

    def test_read一句话档_带档位标注(self, repo, monkeypatch, capsys):
        monkeypatch.chdir(repo)
        _setup_tiered(repo)
        assert main(["read", "src/util/date_helper.py"]) == 0
        out = capsys.readouterr().out
        assert "一句话档" in out and "自动升级" in out
