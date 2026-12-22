"""hash锚定与manifest健康度：过期/缺失/孤儿全是机器事实。"""
import json

from pathlib import Path

from bdiff.manifest import Manifest, sha256_text


def test_md_path_mapping():
    m = Manifest(Path("/tmp/x"))
    assert m.md_path_for("src/a/Matcher.java") == "src/a/Matcher.md"
    assert m.md_path_for("src/x.py") == "src/x.md"
    assert m.md_path_for("README.md") == "README.md"
    assert m.md_path_for("Makefile") == "Makefile.md"


def test_hash锚定_过期识别(tmp_path):
    mirror = tmp_path / "demo.blang"
    mirror.mkdir()
    m = Manifest.load(mirror)
    e = m.set_entry("src/x.py", "sha256:old", "h", ["f"])
    assert m.get(m.md_path_for("src/x.py")) is e

    code_files = {"src/x.py": "sha256:changed"}
    h = m.health(tmp_path, code_files)
    assert h["stale"] == ["src/x.py"]


def test_hash锚定_新鲜识别(tmp_path):
    mirror = tmp_path / "demo.blang"
    mirror.mkdir()
    m = Manifest.load(mirror)
    h_now = sha256_text("content")
    m.set_entry("src/x.py", h_now, "h", ["f"])
    health = m.health(tmp_path, {"src/x.py": h_now})
    assert health["freshness"] == 1.0
    assert health["stale"] == []


def test_孤儿_代码删除后(tmp_path):
    mirror = tmp_path / "demo.blang"
    mirror.mkdir()
    m = Manifest.load(mirror)
    m.set_entry("src/gone.py", "sha256:any", "h", [])
    health = m.health(tmp_path, {})
    assert health["orphan_files"] == ["src/gone.py"]
    assert health["orphans"] == 1


def test_未覆盖_代码有镜像无(tmp_path):
    mirror = tmp_path / "demo.blang"
    mirror.mkdir()
    m = Manifest.load(mirror)
    health = m.health(tmp_path, {"src/new.py": "sha256:h"})
    assert health["missing"] == ["src/new.py"]
    assert health["coverage"] == 0.0


def test_持久化_roundtrip(tmp_path):
    mirror = tmp_path / "demo.blang"
    mirror.mkdir()
    m = Manifest.load(mirror)
    m.set_entry("src/x.py", "sha256:h1", "c1", ["f", "g"])
    m.save()
    m2 = Manifest.load(mirror)
    e = m2.get("src/x.md")
    assert e and e.code_hash == "sha256:h1" and set(e.sections) == {"f", "g"}


def test_level与project_roundtrip(tmp_path):
    mirror = tmp_path / "demo.blang"
    mirror.mkdir()
    m = Manifest.load(mirror)
    m.set_entry("src/util.py", "sha256:h", "c", [], level="brief")
    m.set_entry("src/main.py", "sha256:h2", "c", ["f"])
    m.project = {"classified_at": "t", "files": 2}
    m.save()
    m2 = Manifest.load(mirror)
    assert m2.get("src/util.md").level == "brief"
    assert m2.get("src/main.md").level == "core"
    assert m2.project == {"classified_at": "t", "files": 2}


def test_旧版manifest兼容_无level与project(tmp_path):
    mirror = tmp_path / "demo.blang"
    mirror.mkdir()
    old = {
        "generator": "bdiff/0.1",
        "entries": {
            "src/x.md": {
                "code": "src/x.py", "code_hash": "h", "commit": "c",
                "updated_at": "t", "sections": {},
            }
        },
    }
    (mirror / "manifest.json").write_text(json.dumps(old), encoding="utf-8")
    m = Manifest.load(mirror)
    assert m.entries["src/x.md"].level == "core"  # 旧档默认core
    assert m.project is None


def test_代码扩展名注册表是唯一事实源(tmp_path):
    # "什么是代码文件"只能定义在语言注册表一处：镜像命名、manifest键、引用搜索全部派生。
    # 未来新增语言适配器（如ruby）时，本测试自动覆盖新扩展名，防止某处漏改写死。
    from bdiff.langs import code_extensions
    from bdiff.mirror import Mirror

    mirror = tmp_path / "m.blang"
    mirror.mkdir()
    m = Manifest.load(mirror)
    mir = Mirror(mirror)
    assert ".py" in code_extensions()
    for ext in code_extensions():
        rel = f"a/b/x{ext}"
        assert m.md_path_for(rel) == "a/b/x.md", ext
        assert mir.path_for(rel) == mir.root / "a/b/x.md", ext
    # 未注册扩展名与md本身不换名
    assert m.md_path_for("a/b/y.json") == "a/b/y.json.md"
    assert m.md_path_for("a/b/z.md") == "a/b/z.md"
