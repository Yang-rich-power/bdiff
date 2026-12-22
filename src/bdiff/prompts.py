"""prompt 模板：业务故事型投影（整文件一篇白话，禁止说明书化）。LLM 只产 JSON。"""
from __future__ import annotations

from .langs import Symbol

SIX_ELEMENTS = """写白话说明时锁定六要素（自然融入行文，不要分标题罗列）：
1. 设计：为何是此结构，备选方案为何不用。
2. 意图：解决谁的什么问题（从代码证据读；读不出就写"代码推断，待确认"，禁止编造）。
3. 差异：改前/改后的行为分别是什么，落到具体对象（哪个方法、哪个字段、哪个分支）。
4. 原因：为什么非改不可（引用证据：commit信息、调用方、测试）。
5. 细节：边界条件、隐含约定、坑。
6. 关键变量：阈值/开关/状态字段——当前值是什么、谁读它、动了会怎样。"""

READER_RULES = """读者设定（必须遵守）：
- 读者会 Python，但完全不了解这个项目和它的业务领域。
- 业务术语/项目内部术语第一次出现，必须用一句话就地解释，例如"BW序列（布林带宽，衡量波动率的指标）"。
- 禁止裸引用外部编号或内部文档（如"方案2.4""见设计文档3.2"），要么把结论直接讲清楚，要么删掉这个引用。"""

STYLE_RULES = f"""写作硬规则（机器校验，违反即打回重写）：
- 禁止论述体开头："该函数/该方法/此方法/这段逻辑/本文件/此类/本方法"起句一律禁止。
  直接用对象说话：写"matchOrderByPhone() 在号码为空时直接返回 None"，
  不要写"该函数首先判断号码……"。
- 讲差异必须落到具体对象：改前 X 的行为是什么、改后变成什么、谁受影响。
- 引用的符号名/文件路径/字段名必须真实存在于给出的代码或 diff 中，禁止编造名字。
- 人话。不用"遍历""进行""执行"堆砌；一句话讲一件事；单句别超过 60 字。
- 中文书写，代码标识符保留原文。

{READER_RULES}"""

SYSTEM_PROMPT = f"""你是代码的白话讲解员：把代码讲成人能看懂的业务故事，不是逐符号说明书。
审查对象是人，不是机器——你的产出会被机器闸门校验保真性，被人类校验可读性。
{SIX_ELEMENTS}

{STYLE_RULES}"""


def build_story_prompt(
    code_path: str,
    new_source: str,
    diff_text: str,
    symbols: list[Symbol],
    touched: list[str],
    context_text: str,
    existing_overview: str,
    existing_sections: dict[str, str],
    is_new_file: bool,
    commit_context: str = "",
) -> str:
    """整文件业务故事 user prompt：一次讲完整个文件，按业务主题分节。

    commit_context：本次提交的全景（提交信息+全部变更文件清单）——让单文件故事
    知道自己在这次改动里扮演什么角色（前因后果），而不是孤立讲一个文件。
    """
    syms = "\n".join(f"- {s.name} ({s.kind}, 第{s.start}-{s.end}行)" for s in symbols[:60]) or "- （无可识别符号）"
    diff_part = (
        f"\n本次 diff（改了什么，涉及符号: {', '.join(touched) if touched else '无'}）:\n```diff\n{diff_text}\n```\n"
        if diff_text.strip()
        else "\n本次 diff:（无——首次建档/快照复查，按当前代码现状直接讲，全文禁止出现"
        "改前/改后/diff/本次变更等变更对比表述）\n"
    )
    ctx = f"\n现场上下文（commit信息/调用方/测试等，只可引用其中真实存在的名字）:\n{context_text}\n" if context_text else ""
    cc = (
        f"\n本次提交全景（{code_path} 只是其中一员，讲它时结合这次改动的整体意图）:\n{commit_context}\n"
        if commit_context
        else ""
    )
    existing = ""
    if existing_overview or existing_sections:
        old_sections = "\n\n".join(f"## {k}\n{v}" for k, v in existing_sections.items())
        existing = f"""
镜像中已有这个故事的上一个版本（在其基础上改写：因本次变更而不准确的讲述必须更新，
未受影响的讲述保持原样;小节可增删合并）:
{existing_overview}

{old_sections}
"""
    touched_note = (
        f"\n硬性要求：本次变更涉及的符号 {', '.join(touched)} 必须在故事中讲到；"
        "涉及行为变更的，写清楚改前是什么行为、改后变成什么、谁受影响。" if touched else ""
    )
    return f"""文件: {code_path}{'（新文件）' if is_new_file else ''}
完整代码（当前状态）:
```
{new_source[:20000]}
```
文件内符号:
{syms}
{diff_part}{ctx}{cc}{existing}
任务：为这个文件写一篇完整的白话业务故事（不是逐符号说明书）。

overview：这个文件解决什么业务问题、在主流程的哪一步、上下游是谁（谁调用它、它调用谁），3-8句。
sections：按业务主题分节（人话标题，如"双路径开关""黄灯机制"），讲清关键机制、为什么这么设计、
边界与坑、关键开关。禁止按符号逐个罗列；琐碎符号（纯赋值构造器/getter/纯转发）并进相关正文一句话，
不单独成节；小节标题禁止直接用符号名。
{touched_note}
输出 JSON：{{"overview": "……", "sections": {{"人话标题": "正文", …}}}}"""


def build_commit_story_prompt(
    message: str,
    change_list: list[str],
    diff_overview: str,
    story_overviews: list[str],
) -> str:
    """提交总览 user prompt：讲清一次提交的前因后果/方案/流程/影响。

    首行固定"提交总览:"（FakeLLM 按此匹配；人读 diff 时这也是总览的标识）。
    """
    msgs = message[:1500] or "（提交信息缺失——从变更内容推断这次改动在解决什么问题）"
    changes = "\n".join(f"- {ln}" for ln in change_list)
    stories = "\n\n".join(f"- {s}" for s in story_overviews[:20]) or "- （无）"
    return f"""提交总览: {msgs}

本次提交改动的全部文件（新增/修改/删除）:
{changes}

各文件变更diff摘录（截断，用于核对细节，禁止引用此处不存在的名字）:
```diff
{diff_overview[:12000]}
```

各文件白话故事的总述（已逐文件生成，总览与它们保持一致，不要矛盾）:
{stories}

任务：为这次提交写一篇总览白话。人审代码时先读它建立全局认识，再逐文件看细节。
必须讲清四件事（自然融入行文，不要干巴巴列条目）：
1. 前因：为什么要做这次改动（解决了什么问题/什么需求）。
2. 方案：怎么解决的（整体思路，为什么这么改而不是别的改法——从diff证据推断，推断不出就写"代码推断，待确认"）。
3. 流程：改动覆盖了哪条链路（从哪到哪，各文件在链路上的分工）。
4. 后果：影响面与风险点（谁的行为变了、什么场景要重点验证）。

overview：2-5句，概括这次提交干了什么、为什么。
sections：按上述四件事分节或按你判断更好的叙事方式分节（人话标题）。

输出 JSON：{{"overview": "……", "sections": {{"人话标题": "正文", …}}}}"""


def build_story_rewrite_prompt(
    code_path: str,
    new_source: str,
    failed_checks: list[str],
    previous: str,
    touched: list[str],
) -> str:
    """闸门失败后的整篇重写 prompt：带上具体失败原因。"""
    touched_note = f"\n本次变更涉及的符号 {', '.join(touched)} 必须讲到。" if touched else ""
    return f"""你上一次为 {code_path} 写的白话故事没有通过机器校验。

失败原因:
{chr(10).join(f'- {r}' for r in failed_checks)}

你上次的产出:
{previous[:6000]}
{touched_note}
请重写整篇（overview + sections）。规则重申：
{STYLE_RULES}

文件最新代码:
```
{new_source[:20000]}
```
输出 JSON：{{"overview": "……", "sections": {{"人话标题": "正文", …}}}}"""
