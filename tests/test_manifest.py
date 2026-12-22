"""hash锚定与manifest健康度：过期/缺失/孤儿全是机器事实。"""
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
