"""prompt 模板测试：场景指令按 diff 有无正确切换。"""
from bdiff.langs import Symbol
from bdiff.prompts import build_section_prompt, build_rewrite_prompt

SYM = [Symbol("match", "method", 1, 5)]


def _build(diff_text: str) -> str:
    return build_section_prompt(
        code_path="a.py",
        old_source="old",
        new_source="new code",
        diff_text=diff_text,
        targets=SYM,
        context_text="",
        existing_sections={},
        is_new_file=False,
    )


class Test场景指令:
    def test_无diff_注入禁止变更对比表述的场景指令(self):
        p = _build("")
        assert "场景指令" in p
        assert "禁止出现" in p
        assert "全量建档" in p

    def test_无diff_空白diff同样视为无变更(self):
        p = _build("   \n  ")
        assert "场景指令" in p

    def test_有diff_不注入场景指令(self):
        p = _build("@@ -1,2 +1,2 @@\n-old\n+new")
        assert "场景指令" not in p
        assert "```diff" in p

    def test_新文件_保留新文件标记(self):
        p = build_section_prompt("a.py", "", "new", "+++ new", SYM, "", {}, True)
        assert "新文件" in p


class Test重写prompt:
    def test_带失败原因与上次产出(self):
        p = build_rewrite_prompt("a.py", "match", "new", "diff", ["证据链失败: 编造了foo"], "旧说明")
        assert "证据链失败" in p
        assert "旧说明" in p
        assert "match" in p
