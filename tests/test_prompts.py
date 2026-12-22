"""prompt 模板测试：场景指令按 diff 有无正确切换。"""
from bdiff.langs import Symbol
from bdiff.prompts import (
    PROJECT_MAP_SYSTEM_PROMPT,
    build_project_map_prompt,
    build_section_prompt,
    build_rewrite_prompt,
)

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


class Test分级prompt:
    def test_含清单符号与输出契约(self):
        p = build_project_map_prompt({"src/main.py": "main()", "README.md": ""})
        assert "项目分级清单" in p
        assert "- src/main.py  符号: main()" in p
        assert "- README.md" in p
        assert '"overview"' in p and '"core"' in p and '"brief"' in p
        assert "一句话" in p
        assert "目录" in p  # brief支持目录级归档（以/结尾，程序机械展开）

    def test_超过300个文件截断并注明(self):
        # 截断职责在调用方（_classify_project按代码优先截）；prompt只负责如实标注
        idx = {f"f{i:03d}.py": "" for i in range(300)}
        p = build_project_map_prompt(idx, total=305)
        assert "共305个" in p and "仅列前300个" in p
        assert "f299.py" in p
        assert "一句话档" in p  # 截断外文件自动按一句话档处理

    def test_清单保序_调用方代码优先的顺序不被打乱(self):
        p = build_project_map_prompt({"data/a.json": "", "src/main.py": "main()"})
        assert p.index("data/a.json") < p.index("src/main.py")  # 传入顺序原样保留，禁止重排

    def test_系统prompt_只输出json与两级规则(self):
        assert "JSON" in PROJECT_MAP_SYSTEM_PROMPT
        assert "core" in PROJECT_MAP_SYSTEM_PROMPT and "brief" in PROJECT_MAP_SYSTEM_PROMPT
        assert "禁止编造路径" in PROJECT_MAP_SYSTEM_PROMPT
