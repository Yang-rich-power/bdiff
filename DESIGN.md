# bdiff 设计方案 —— 白话版Git（影子模式）

> 状态：设计定稿（2026-12-22 方向收敛：砍掉全量初始化，只做提交影子）。本文件是实现与后续迭代的唯一依据。

## 一句话定义

源仓库每次 git 提交的白话分身：**提交什么，影子讲什么**。每次提交两层产出——
各变更文件的白话故事 + 一篇**提交总览**（讲清前因/方案/流程/后果）；没被提交触碰过的文件没有影子（诚实，不回溯编造）。人的审查对象从代码换成白话——审每次提交"让行为变了什么、为什么"。

## 核心原则（顺序即优先级）

1. **保真高于生成**：审白话的前提是白话不撒谎。投影写偏/漏/编 = 审小说，比不审危险。核心资产是机器可验的保真闸门，不是生成能力。
2. **确定性归代码，LLM只填槽**：所有规则做成程序化校验，LLM产物必须过闸才落盘，不过闸带错误重写（有重试上限）。禁止纯prompt/skill软约束方案（用户明确否决，理由：易漂移）。
3. **现取不维护**：知识不建词典。每次sync顺着diff现场收集上下文（commit信息、调用方、被调方、测试、相关文档）。意图不设输入端：why从证据现读，读不出标"代码推断待确认"，不许编。
4. **影子只跟提交流走**：没有"全量首投"，没有"覆盖率"概念。理解项目来自干活过程，不来自读生成的长文（用户定论：不管什么风格，短时间都不可能让使用者了解细节）。

## 已锁定决策

| # | 决策 | 内容 |
|---|---|---|
| 1 | 形态 | CLI工具 `bdiff`，Python实现，体验对齐git子命令 |
| 2 | 影子仓库 | `<仓库名>.blang/`，与代码仓库同级，**本身是独立git仓库**，sync后自动commit（镜像的git历史=白话演进史） |
| 3 | 同路径映射 | `src/x/Matcher.java` ↔ `<镜像>/src/x/Matcher.md`，找说明=看同路径 |
| 4 | 无changes目录 | 白话diff = 镜像仓库自身的git diff，不生成独立报告 |
| 5 | 故事型投影 | 整文件一篇白话**业务故事**（假设读者会Python但完全不懂这个业务）：小节按业务主题组织（人话标题），禁止逐符号罗列；术语首次出现就地解释 |
| 6 | hash锚定新鲜度 | manifest记录代码文件内容hash；过期/孤儿是机器事实，不靠感觉 |
| 7 | 白话六要素 | 设计、意图、差异（改前/改后落到具体对象）、原因、细节、关键变量。**锁含量不锁格式** |
| 8 | 影子时点 | **无init命令**。`bdiff sync` 首跑自动建影子仓库+装hook（零LLM调用）；影子从安装后开始跟随提交，之前的代码没有影子 |
| 9 | 变更驱动 | 只投影**工作区vs HEAD**有变更的代码文件（hook在pre-commit触发，正对本次提交内容）；非代码文件不投影；删码即删影 |
| 10 | LLM接入 | OpenAI兼容API（智谱GLM兼容），base_url/api_key/model可配置 |
| 11 | hook环境隔离 | pre-commit运行时git导出GIT_INDEX_FILE等变量，bdiff所有git子进程一律剥离（否则镜像commit会污染源仓库index → invalid object） |
| 12 | 提交总览 | 每次真投影了新故事后生成一篇总览：`_commits/时间戳.md`（`_`开头字典序排最前，diff先读总览）。输入=commit message（pre-commit时读.COMMIT_EDITMSG）+变更全景+各文件故事；锁前因/方案/流程/后果四要素，不锁格式；轻闸门（禁语+证据链），证据含已过闸门的文件故事全文（增量diff视角窄，防误杀复述） |
| 13 | 幂等 | 已讲过且内容未变的文件跳过（不重投、不重复生成总览）；重复sync零LLM调用 |

## 用户明确否决的方案（不得回潮）

- ❌ **init + 全量首投影（`sync --all`）** → "通过init读懂项目"是伪需求：没人读13篇长文来了解项目，理解来自干活过程（2026-12-22 用户定论，分级投影/PROJECT.md/一句话档/目录归档全套随之砍除）
- ❌ changes/ 独立变更目录、独立报告页 → 白话diff就是镜像仓库的git diff
- ❌ 固定六段模板 → 锁内容要素，不锁分段格式
- ❌ 意图一等输入 → why从代码证据现读
- ❌ 手工维护业务词典 → 现取最新相关代码知识
- ❌ 纯prompt/skill实现 → 必须程序化，规则进代码
- ❌ 注释式论述体、逐符号说明书 → 禁语正则+形态闸拦截；小节标题禁止用符号名

## 命令设计

```
bdiff sync [路径…] [---dry-run]
    首跑：自动建影子仓库 + 装 pre-commit hook + SHADOW.md（零LLM）
    常规：投影本次变更（工作区vs HEAD）的代码文件；讲过但内容又变的（stale）兜底重讲
    显式路径：强制重建这几个文件的影子（跳过新鲜检查）
bdiff status        影子统计：影子文件数 / 新鲜率 / 孤儿数 / 待重讲清单
bdiff diff [range]  白话diff（镜像仓库git diff的包装美化）
bdiff read <路径>   看某文件的白话说明（标注新鲜/过期）
bdiff hook install/uninstall  手动装/卸pre-commit（sync首跑会自动装）
```

## md文件格式

```markdown
---
code: src/attribution/Matcher.java
code_hash: sha256:abcd…
commit: a1b2c3
generator: bdiff/0.3
---
# Matcher.java
<总述：解决什么业务问题、在主流程哪一步、上下游>

## 阈值过滤机制
<人话标题的业务主题小节：机制/为什么/坑/开关>

## 黄灯降级
…
```

- frontmatter由程序写入，LLM不可触碰
- 小节标题=人话短语（业务主题），LLM整篇一次产出（JSON：overview+sections）；**禁止**标题用符号名、按符号罗列
- 术语首次出现就地解释；禁止裸引用外部编号（"方案2.4"要么讲清要么不提）
- 影子仓库根说明文档命名 **SHADOW.md**（不占README.md：那是源仓库常见文件的影子位）

提交总览（`_commits/20261222-191625.md`，程序写入frontmatter，LLM只产正文）：

```markdown
---
kind: commit-story
when: 2026-12-22 19:16:25
files: 1
generator: "bdiff/0.4"
---
# 提交总览 2026-12-22 19:16:25
<总述：这次提交干了什么、为什么>

## 为什么要改
<前因：解决什么问题/什么需求>

## 方案与流程
<怎么解决的；改动覆盖哪条链路，各文件分工>

## 影响与验证
<后果：谁的行为变了、什么场景重点回归>
```

（小节标题是建议形态，LLM可按更好的叙事方式组织，锁四要素不锁格式）

## 影子同步流程（cmd_sync）

```
首跑（镜像不存在）→ git init镜像 + SHADOW.md + 装hook + 空manifest落盘 → "影子已开启"
常规：
  diffs = 工作区 vs HEAD（hook场景=本次提交内容）
  targets = 变更中的代码文件（is_code_file，注册表派生）
          ∪ stale（讲过但hash不匹配：闸门失败后已提交等漏网场景）
  删除的代码 → 影子md删除 + manifest移除
  每个target（已讲过且hash匹配→跳过，幂等）：
    故事生成（喂提交全景：message+变更清单）→ 保真闸门 → 带因重写(≤2) → 落盘 → hash锚定
  有新故事落盘 → 生成提交总览 _commits/时间戳.md（轻闸门，失败退出码1）
  镜像 commit（hook环境变量已剥离）
  失败的文件：旧说明保留、hash不锚定，退出码1（hook不阻断，提示补跑）
```

## manifest.json（影子仓库根）

```
md路径 → { code, code_hash, commit, updated_at, sections: [小节标题…] }
```

## 保真闸门（validators，全部机器可查）

1. **禁语正则**："该函数/此方法/这段逻辑/本文件/该方法"开头句 → FAIL
2. **证据链**：md中引用的符号名/文件路径必须真实存在于对应代码文件或diff → 编造即FAIL
3. **覆盖闸**：变更触及的符号必须出现在整篇讲述中 → 漏讲即FAIL
4. **结构闸**：涉及行为变更的文件必须含"改前/改后"表述
5. **句长检查**：超长句标红（告警级，不阻断）
6. **形态闸**：小节标题与符号名相同 → FAIL（防说明书化回潮）
7. **LLM产出契约**：结构化返回（JSON：overview+sections），解析失败即重试
8. quiz独立会话判卷 → **二期**

## 技术选型

- Python ≥3.10；核心零第三方依赖（git走subprocess，HTTP走urllib）
- 配置：`~/.bdiff/config.toml` + 环境变量覆盖（`BDIFF_API_BASE` / `BDIFF_API_KEY` / `BDIFF_MODEL`）
- 语言支持：LanguageAdapter架构+注册表唯一事实源（langs.py）。一期Python（缩进规则）/C系大括号规则（java/kt/cs/ts/js/go/c/cpp…，尽力匹配）。"代码文件"概念（投影范围、镜像命名、manifest键、引用搜索pathspec）全部从注册表派生

## 模块布局

```
bdiff/
├── DESIGN.md            ← 本文件
├── pyproject.toml       ← console_scripts: bdiff
├── src/bdiff/
│   ├── cli.py           子命令分发（sync/status/diff/read/hook）
│   ├── config.py        TOML+env
│   ├── gitrepo.py       git subprocess封装（hook环境变量剥离在此统一做）
│   ├── manifest.py      manifest读写、hash锚定、健康度
│   ├── langs.py         语言适配器注册表（唯一事实源）
│   ├── context.py       现取上下文收集
│   ├── llm.py           OpenAI兼容客户端（urllib、超时、重试）
│   ├── prompts.py       故事生成/重写prompt模板
│   ├── validators.py    保真闸门
│   ├── mirror.py        影子md读写、frontmatter、整篇故事落盘
│   └── commands/        sync/status/diff/read/hook
└── tests/               单测（不依赖网络，LLM调用全部FakeLLM脚本）+ 端到端
```

## 效果闸门（本项目自身的验收）

- 闸门失败路径全有单测
- 端到端：首跑→改代码→sync→影子commit可读、status数字正确（tests + testdata/run_demo.py）
- hook环境隔离回归测试（GIT_INDEX_FILE泄漏 → 源仓库index污染）
- 白话质量度量（二期quiz）：独立会话只读白话答题的命中率

## 二期（明确不做进一期）

quiz判卷、文件重命名/拆分的映射迁移提示、更多语言adapter、bdiff log/serve、按需项目速览（`bdiff overview`：读现影子拼项目地图，非首投）
