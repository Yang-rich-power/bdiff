"""prompt 模板测试：故事型场景指令 + 读者规则 + 提交总览。"""
from bdiff.langs import Symbol
from bdiff.prompts import (
    SYSTEM_PROMPT,
    build_commit_story_prompt,
    build_story_prompt,
    build_story_rewrite_prompt,
)

SYM = [Symbol("match", "method", 1, 5)]


def _build(diff_text: str, existing_ov: str = "", existing_secs: dict | None = None) -> str:
    return build_story_prompt(
        code_path="a.py",
        new_source="new code",
        diff_text=diff_text,
        symbols=SYM,
        touched=["match"],
        context_text="",
        existing_overview=existing_ov,
        existing_sections=existing_secs or {},
        is_new_file=False,
    )


class Test故事型场景指令:
    def test_无diff_禁止变更对比表述(self):
        p = _build("")
        assert "禁止出现" in p
        assert "改前/改后" in p  # 场景指令点名禁变更对比表述
        assert "```diff" not in p

    def test_有diff_带diff块与触及符号(self):
        p = _build("@@ -1,2 +1,2 @@\n-old\n+new")
        assert "```diff" in p
        assert "match" in p  # 触及符号必须讲到的硬性要求
        assert "改前" in p and "改后" in p

    def test_新文件_保留新文件标记(self):
        p = build_story_prompt("a.py", "new", "+++", SYM, ["match"], "", "", {}, True)
        assert "新文件" in p

    def test_已有故事_带上一版做底稿(self):
        p = _build("@@ -1 +1 @@\n-a\n+b", existing_ov="旧总述", existing_secs={"双路径开关": "旧正文"})
        assert "上一个版本" in p
        assert "旧总述" in p and "双路径开关" in p


class Test故事型读者规则:
    def test_系统prompt带读者设定与术语解释要求(self):
        assert "完全不了解这个项目" in SYSTEM_PROMPT
        assert "就地解释" in SYSTEM_PROMPT
        assert "禁止裸引用外部编号" in SYSTEM_PROMPT

    def test_story_prompt禁止说明书化(self):
        p = _build("")
        assert "不是逐符号说明书" in p
        assert "禁止按符号逐个罗列" in p
        assert "小节标题禁止直接用符号名" in p


class Test重写prompt:
    def test_带失败原因与上次产出与触及符号(self):
        p = build_story_rewrite_prompt("a.py", "new", ["证据链失败: 编造了foo"], "旧故事", ["match"])
        assert "证据链失败" in p
        assert "旧故事" in p
        assert "match" in p


class Test提交总览prompt:
    def test_前因后果四要素与全景输入(self):
        p = build_commit_story_prompt(
            message="收紧过滤规则",
            change_list=["修改 src/matcher.py", "新增 tests/test_match.py"],
            diff_overview="diff --git a/src/matcher.py\n+isalnum",
            story_overviews=["src/matcher.py: 按长度过滤名字。"],
        )
        assert p.startswith("提交总览: 收紧过滤规则")  # FakeLLM按此匹配
        assert "前因" in p and "方案" in p and "流程" in p and "后果" in p
        assert "修改 src/matcher.py" in p  # 全景清单进prompt
        assert "isalnum" in p
        assert "按长度过滤名字" in p  # 已生成故事的总述，保持一致

    def test_缺失message给出推断指令(self):
        p = build_commit_story_prompt("", ["修改 a.py"], "diff", [])
        assert "提交信息缺失" in p
        assert "推断" in p

    def test_证据链约束_禁止引用摘录外名字(self):
        p = build_commit_story_prompt("m", ["修改 a.py"], "diff", [])
        assert "禁止引用此处不存在的名字" in p
