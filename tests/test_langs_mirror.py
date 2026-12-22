"""语言adapter：符号区间与diff触及定位；镜像小节锚定：只重写受影响小节。"""
from bdiff.gitrepo import FileDiff, Hunk
from bdiff.langs import PythonAdapter, JavaAdapter, adapter_for, precise_touched
from bdiff.mirror import MirrorDoc

PY_SRC = (
    "import os\n"
    "\n"
    "class Matcher:\n"
    "    def __init__(self, t):\n"
    "        self.t = t\n"
    "\n"
    "    def match(self, name):\n"
    "        if not name:\n"
    "            return False\n"
    "        return len(name) >= self.t\n"
    "\n"
    "def helper():\n"
    "    pass\n"
)

JAVA_SRC = (
    "package a;\n"
    "public class Matcher {\n"
    "    private int threshold = 5;\n"
    "\n"
    "    public boolean match(String phone) {\n"
    "        if (phone == null) { return false; }\n"
    "        return phone.length() >= threshold;\n"
    "    }\n"
    "}\n"
)


class TestPython:
    def test_区间提取(self):
        syms = {s.name: (s.start, s.end) for s in PythonAdapter().symbols(PY_SRC)}
        assert syms["Matcher"][0] == 3 and syms["Matcher"][1] == 11
        assert syms["match"][0] == 7 and syms["match"][1] == 11
        assert syms["__init__"][0] == 4
        assert syms["helper"][0] == 12

    def test_hunk落方法体_触及方法不含类(self):
        fd = FileDiff("x.py", [Hunk(9, 1, 9, 1)], False, False, False)
        touched = precise_touched(PythonAdapter().symbols(PY_SRC), fd.hunks)
        assert [s.name for s in touched] == ["match"]

    def test_hunk落字段区_触及方法(self):
        src2 = PY_SRC.replace("        self.t = t\n", "        self.t = t\n        self.count = 0\n")
        fd = FileDiff("x.py", [Hunk(6, 1, 5, 0)], False, False, False)
        syms = PythonAdapter().symbols(src2)
        touched = precise_touched(syms, fd.hunks)
        assert {s.name for s in touched} == {"__init__"}

    def test_未知语言降级(self):
        a = adapter_for("x.xyz")
        assert a.symbols("anything") == []


class TestJava:
    def test_区间提取(self):
        syms = {s.name: (s.start, s.end) for s in JavaAdapter().symbols(JAVA_SRC)}
        assert syms["Matcher"] == (2, 9)
        assert syms["match"][0] == 5 and syms["match"][1] == 8

    def test_触及定位(self):
        fd = FileDiff("x.java", [Hunk(6, 1, 6, 1)], False, False, False)
        touched = precise_touched(JavaAdapter().symbols(JAVA_SRC), fd.hunks)
        assert [s.name for s in touched] == ["match"]

    def test_构造器并入类小节_不撞名(self):
        src = JAVA_SRC.replace(
            "    private int threshold = 5;\n",
            "    private int threshold = 5;\n\n    public Matcher(int t) { this.threshold = t; }\n",
        )
        names = [s.name for s in JavaAdapter().symbols(src)]
        assert names.count("Matcher") == 1

    def test_字符串里的花括号不干扰(self):
        src = JAVA_SRC.replace("return phone.length() >= threshold;", 'return "{brace}".length() >= threshold;')
        syms = {s.name: (s.start, s.end) for s in JavaAdapter().symbols(src)}
        assert syms["match"][1] == 8


class TestMirrorSections:
    DOC = (
        "---\ncode: src/x.py\ncode_hash: sha256:aa\ncommit: h1\ngenerator: bdiff/0.1\n---\n"
        "# x.py\n文件总述。\n"
        "## a()\n旧A正文。\n"
        "## b()\n旧B正文。\n"
    )

    def test_parse_roundtrip(self):
        doc = MirrorDoc.parse(self.DOC)
        assert doc.code_path == "src/x.py"
        assert doc.code_hash == "sha256:aa"
        assert doc.overview == "文件总述。"
        assert doc.sections["a()"] == "旧A正文。"
        assert doc.section_order == ["a()", "b()"]

    def test_write_story整篇替换_保留frontmatter(self, tmp_path):
        from bdiff.mirror import Mirror
        (tmp_path / "src").mkdir()
        (tmp_path / "src" / "x.md").write_text(self.DOC, encoding="utf-8")
        m = Mirror(tmp_path)
        m.write_story("src/x.py", "新总述。", {"双路径开关": "新正文。"})
        text = (tmp_path / "src" / "x.md").read_text(encoding="utf-8")
        doc = MirrorDoc.parse(text)
        assert doc.overview == "新总述。"
        assert doc.sections == {"双路径开关": "新正文。"}
        assert doc.code_hash == "sha256:aa"  # frontmatter不动
        assert "旧B正文" not in text  # 整篇替换：旧小节不残留

    def test_frontmatter程序写入_LLM不可触碰(self):
        doc = MirrorDoc.parse(self.DOC)
        doc.code_hash = "sha256:bb"
        doc.commit = "h2"
        text = doc.render()
        assert text.startswith("---\ncode: src/x.py\ncode_hash: sha256:bb\ncommit: h2\ngenerator: bdiff/0.1\n---\n")
