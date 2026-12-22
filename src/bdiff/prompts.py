"""prompt 模板：白话六要素 + 禁论述体规则。LLM 只产出指定小节的正文，JSON 返回。"""
from __future__ import annotations

from .langs import Symbol

SIX_ELEMENTS = """写白话说明时锁定六要素（自然融入行文，不要分标题罗列）：
1. 设计：为何是此结构，备选方案为何不用。
2. 意图：解决谁的什么问题（从代码证据读；读不出就写"代码推断，待确认"，禁止编造）。
3. 差异：改前/改后的行为分别是什么，落到具体对象（哪个方法、哪个字段、哪个分支）。
4. 原因：为什么非改不可（引用证据：commit信息、调用方、测试）。
5. 细节：边界条件、隐含约定、坑。
6. 关键变量：阈值/开关/状态字段——当前值是什么、谁读它、动了会怎样。"""

STYLE_RULES = """写作硬规则（机器校验，违反即打回重写）：
- 禁止论述体开头："该函数/该方法/此方法/这段逻辑/本文件/此类/本方法"起句一律禁止。
  直接用对象说话：写"matchOrderByPhone() 在号码为空时直接返回 None"，
  不要写"该函数首先判断号码……"。
- 讲差异必须落到具体对象：改前 X 的行为是什么、改后变成什么、谁受影响。
- 引用的符号名/文件路径/字段名必须真实存在于给出的代码或 diff 中，禁止编造名字。
- 人话。不用"遍历""进行""执行"堆砌；一句话讲一件事；单句别超过 60 字。
- 中文书写，代码标识符保留原文。"""

SYSTEM_PROMPT = f"""你是代码变更的白话投影员：把代码 diff 投影成人能审的白话文。
审查对象是人，不是机器——你的产出会被机器闸门校验保真性，被人类校验可读性。
{SIX_ELEMENTS}

{STYLE_RULES}"""

PROJECT_MAP_SYSTEM_PROMPT = """你是软件项目结构分析员。根据文件清单给项目分级，只输出 JSON，不输出其他文字。
规则：
- core 只列理解项目脉络必须精读的文件（业务主流程、架构承重点），宁缺勿滥，一般不超过清单的三分之一。
- brief 是边缘文件（工具类/配置/胶水代码），每个配一句白话作用说明（不超过40字）；从文件名和符号名推断，推断不出就写"作用待确认"。
- 路径只能取自清单，禁止编造路径。
- 中文书写，代码标识符保留原文。"""


def build_project_map_prompt(file_index: dict[str, str], total: int | None = None) -> str:
    """项目分级 user prompt。file_index 有序：代码文件在前（调用方排好）；total=全仓文件数。"""
    items = list(file_index.items())  # 保序，禁止重排
    total_n = total if total is not None else len(items)
    lines = [f"- {p}" + (f"  符号: {s}" if s else "") for p, s in items]
    note = ""
    if total_n > len(items):
        note = (
            f"\n（共{total_n}个文件，此处仅列前{len(items)}个——代码优先；"
            "未列出的文件会兜底一句话档。大目录只抽样展示了部分（目录条目标了总数），"
            "这类目录建议直接用目录路径整体归档）"
        )
    return f"""项目分级清单（共{total_n}个文件）{note}:
{chr(10).join(lines)}

请分级：
- core: 理解项目脉络必须精读的文件，路径数组。
- brief: 边缘文件，对象为 路径 → 一句话作用。路径可以是文件，也可以是目录（以/结尾，
  表示"该目录下所有非代码文件都是这个性质"，程序会展开锚定整目录）。

输出 JSON：{{"overview": "项目脉络总述：架构分层、核心主流程、数据怎么流，3-8句", "core": ["..."], "brief": {{"路径或目录/": "一句话"}}}}"""


def _hunks_text(diff_lines: list[str]) -> str:
    return "\n".join(diff_lines)


def build_section_prompt(
    code_path: str,
    old_source: str,
    new_source: str,
    diff_text: str,
    targets: list[Symbol],
    context_text: str,
    existing_sections: dict[str, str],
    is_new_file: bool,
) -> str:
    """生成小节正文用的 user prompt。只要求写 targets 列出的符号。"""
    target_lines = []
    for s in targets:
        body = _extract(new_source, s)
        existing = existing_sections.get(s.name)
        seg = [f"### 目标符号: {s.name} (第{s.start}-{s.end}行, {s.kind})"]
        seg.append("新代码:\n```")
        seg.append(body)
        seg.append("```")
        if existing:
            seg.append(f"镜像中现有说明（在其基础上改，不要推翻未涉及的部分）:\n{existing}")
        target_lines.append("\n".join(seg))

    old_part = f"改前完整代码:\n```\n{old_source}\n```\n" if not is_new_file else "（新文件，无改前代码）\n"
    ctx = f"\n现场上下文（commit信息/调用方/测试等，只可引用其中真实存在的名字）:\n{context_text}\n" if context_text else ""
    if diff_text.strip():
        diff_part = f"本次 diff:\n```diff\n{diff_text}\n```\n"
    else:
        diff_part = (
            "本次 diff:（无——全量建档/快照复查，不存在变更）\n"
            "场景指令：按当前代码现状直接写行为说明；全文禁止出现"
            "\"改前/改后/diff/本次变更/未改动/行为一致\"等变更对比表述，"
            "也不要解释为什么没有 diff。\n"
        )
    return f"""文件: {code_path}{'（新文件）' if is_new_file else ''}
{old_part}
{diff_part}{ctx}
需要撰写白话说明的符号（只写这些，每个都写）:
{chr(10).join(target_lines)}

输出 JSON：键为符号名，值为该符号的白话说明正文（纯文本，不要 markdown 标题，可以用普通段落与列表）。
例: {{"matchByName": "……"}}"""


def build_overview_prompt(code_path: str, new_source: str, symbols: list[Symbol], is_new_file: bool) -> str:
    syms = "\n".join(f"- {s.name} ({s.kind}, {s.start}-{s.end})" for s in symbols[:50]) or "- （无可识别符号）"
    return f"""文件: {code_path}{'（新文件）' if is_new_file else ''}
文件内容:
```
{new_source[:8000]}
```
文件内符号:
{syms}

输出 JSON：{{"overview": "文件总述正文"}}。总述说明这个文件负责什么业务行为、在系统里的位置，3-6句。"""


def build_rewrite_prompt(
    code_path: str, target_symbol: str, new_source: str, diff_text: str, failed_checks: list[str], previous: str
) -> str:
    """闸门失败后的重写 prompt：带上具体失败原因。"""
    return f"""你上一次为 {code_path} 中 {target_symbol} 写的白话说明没有通过机器校验。

失败原因:
{chr(10).join(f'- {r}' for r in failed_checks)}

你上次的产出:
{previous[:3000]}

请重写。规则重申：
{STYLE_RULES}

只针对符号 {target_symbol}，其最新代码:
```
{_extract(new_source, None)}
```
相关 diff:
```diff
{diff_text}
```
输出 JSON：{{"{target_symbol}": "……"}}"""


def _extract(source: str, s: Symbol | None) -> str:
    if s is None:
        return source[:6000]
    lines = source.splitlines()
    lo = max(s.start - 1, 0)
    hi = min(s.end, len(lines))
    return "\n".join(lines[lo:hi])
