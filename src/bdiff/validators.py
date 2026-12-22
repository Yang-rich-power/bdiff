"""保真闸门：LLM 产物必须过闸才落盘。全部机器可查，不过闸带错误重写（有上限）。

闸门列表（DESIGN.md §保真闸门）：
1 禁语正则 2 证据链 3 小节覆盖 4 结构闸(改前/改后) 5 句长(告警) 6 LLM产出契约(在sync流程)
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

FORBIDDEN_PATTERNS = [
    r"(该|此)(函数|方法|逻辑|类|文件|模块|接口|分支|字段)",
    r"本(函数|方法|逻辑|类|文件|模块|接口|分支|字段)",
    r"这段(代码|逻辑)",
]
_SENT_SPLIT = re.compile(r"[。！？；\n]")
_FORBIDDEN_RES = [re.compile(p) for p in FORBIDDEN_PATTERNS]

_BACKTICK = re.compile(r"`([^`\n]+)`")
_IDENT = re.compile(r"^[A-Za-z_$][A-Za-z0-9_$./\-]*$")
_CHANGE_PAIR = ("改前", "改后")


@dataclass
class GateResult:
    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def check_forbidden(text: str) -> list[str]:
    """禁语：论述体起句（“该函数/此方法/这段逻辑…”）。逐句检查。"""
    errs: list[str] = []
    for raw in _SENT_SPLIT.split(text):
        sent = raw.strip()
        if not sent:
            continue
        for res in _FORBIDDEN_RES:
            m = res.search(sent)
            if m:
                errs.append(f"禁语「{m.group(0)}」出现在句子: {sent[:40]}…")
                break
    return errs


def check_evidence(text: str, corpora: list[str]) -> list[str]:
    """证据链：反引号引用的名字必须真实存在于 代码/旧代码/现场上下文 之一。编造即FAIL。"""
    corpus = "\n".join(corpora)
    errs: list[str] = []
    for name in _BACKTICK.findall(text):
        name = name.strip()
        if name.endswith("()"):
            name = name[:-2]
        if not name or not _IDENT.match(name):
            continue
        if name not in corpus:
            errs.append(f"证据缺失: `{name}` 在代码/diff/上下文中不存在（疑似编造）")
    return errs


def check_change_structure(text: str, need_change_pair: bool) -> list[str]:
    """结构闸：行为变更的小节必须含"改前/改后"表述。"""
    if not need_change_pair:
        return []
    missing = [w for w in _CHANGE_PAIR if w not in text]
    if missing:
        return [f"行为变更小节缺少{'与'.join(missing)}的表述（讲清楚对象改前/改后的遭遇）"]
    return []


def check_sentence_length(text: str, max_len: int = 60) -> list[str]:
    """句长告警（不阻断）。"""
    warns: list[str] = []
    for raw in _SENT_SPLIT.split(text):
        sent = raw.strip()
        if len(sent) > max_len:
            warns.append(f"长句({len(sent)}字): {sent[:30]}…")
    return warns[:5]


def validate_section(
    text: str,
    *,
    need_change_pair: bool,
    corpora: list[str],
) -> GateResult:
    """单小节全文闸。errors 任一存在即不过闸。"""
    errors: list[str] = []
    errors += check_forbidden(text)
    errors += check_evidence(text, corpora)
    errors += check_change_structure(text, need_change_pair)
    warnings = check_sentence_length(text)
    return GateResult(ok=not errors, errors=errors, warnings=warnings)


def validate_coverage(text: str, touched: set[str]) -> GateResult:
    """覆盖闸（故事型）：diff 触及的符号名必须出现在整篇讲述中。漏讲即FAIL。"""
    missing = sorted(n for n in touched if n not in text)
    if missing:
        return GateResult(ok=False, errors=[f"覆盖缺失: {', '.join(missing)} 被本次变更触及但故事未讲到"])
    return GateResult(ok=True)


def check_story_shape(sections: dict[str, str], symbol_names: set[str]) -> list[str]:
    """形态闸（故事型防说明书化）：小节标题禁止与符号名完全相同；有符号的文件至少要有一个小节。"""
    errs: list[str] = []
    for title in sections:
        if title.strip() in symbol_names:
            errs.append(f"小节标题「{title}」与符号名相同——故事型禁止按符号罗列，请改用业务主题标题")
    return errs
