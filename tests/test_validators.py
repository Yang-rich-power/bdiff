"""保真闸门失败路径：每个闸门都有 FAIL 用例与 PASS 用例。"""
from bdiff.validators import (
    check_change_structure,
    check_evidence,
    check_forbidden,
    check_sentence_length,
    validate_coverage,
    check_story_shape,
    validate_section,
)


class TestForbidden:
    def test_该函数起句_FAIL(self):
        errs = check_forbidden("该函数首先判断号码是否为空。")
        assert errs

    def test_此方法与这段逻辑_FAIL(self):
        assert check_forbidden("此方法返回长度比较结果。这段逻辑用于过滤。")

    def test_本文件_FAIL(self):
        assert check_forbidden("本文件负责匹配。")

    def test_正常白话_PASS(self):
        assert check_forbidden("match() 在 name 为空时返回 False，否则比较长度与阈值。") == []


class TestEvidence:
    corpora = [
        "class Matcher:\n    def match(self, name):\n        return len(name) >= self.threshold",
        "commit abc 拆分匹配逻辑",
        "diff:\n-threshold = 5\n+threshold = 3",
    ]

    def test_真实符号_PASS(self):
        assert check_evidence("`match` 使用 `self.threshold` 判断。", self.corpora) == []

    def test_编造符号_FAIL(self):
        errs = check_evidence("`matchByPhone()` 被调用。", self.corpora)
        assert errs and "matchByPhone" in errs[0]

    def test_编造文件路径_FAIL(self):
        errs = check_evidence("见 `src/order/Refund.java`。", self.corpora)
        assert errs


class TestChangeStructure:
    def test_行为变更缺改前改后_FAIL(self):
        assert check_change_structure("现在阈值是3。", True)

    def test_行为变更含改前改后_PASS(self):
        assert check_change_structure("改前阈值是5，改后是3，低于3的名字不再命中。", True) == []

    def test_新增符号不要求_PASS(self):
        assert check_change_structure("全新小节。", False) == []


class TestSentenceLength:
    def test_长句告警不阻断(self):
        warns = check_sentence_length("这是一个" + "很长" * 40 + "的句子。")
        assert warns


class TestValidateSection:
    def test_综合不过闸(self):
        r = validate_section("该函数遍历列表。引用 `notExist()`。", need_change_pair=True, corpora=["code"])
        assert not r.ok
        assert len(r.errors) >= 2

    def test_综合过闸(self):
        r = validate_section(
            "match() 改前用5做下限，改后降到3；调用方 `match` 的测试覆盖了空名场景。",
            need_change_pair=True,
            corpora=["def match(): pass"],
        )
        assert r.ok, r.errors


class TestCoverage:
    def test_漏讲触及符号_FAIL(self):
        r = validate_coverage("只讲了 `a` 的变化。", {"a", "b"})
        assert not r.ok and "b" in r.errors[0]

    def test_触及符号都讲到_PASS(self):
        assert validate_coverage("`a` 和 `b` 都变了。", {"a", "b"}).ok


class TestStoryShape:
    def test_标题等于符号名_FAIL(self):
        errs = check_story_shape({"match": "正文"}, {"match"})
        assert errs and "match" in errs[0]

    def test_人话标题_PASS(self):
        assert check_story_shape({"双路径开关": "正文", "S2计算站怎么跑": "正文"}, {"match", "CalcStation"}) == []
        assert check_story_shape({}, {"match"}) == []  # 无小节由覆盖闸/调用方约束，这里不拦
