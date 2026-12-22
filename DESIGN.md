# bdiff 设计方案 —— 白话版Git

> 状态：设计定稿（2026-12-22 与用户讨论收敛）。本文件是实现与后续迭代的唯一依据。

## 一句话定义

给代码仓库建一个**平行维护的白话镜像仓库**：同路径、同结构，一份代码文件对应一份人话说明；代码变更被投影成白话变更。**人的审查对象从代码换成白话文**——不再审代码，审白话：设计、意图、差异、原因、细节、关键变量。

## 核心原则（顺序即优先级）

1. **保真高于生成**：审白话的前提是白话不撒谎。投影写偏/漏/编 = 审小说，比不审危险。核心资产是机器可验的保真闸门，不是生成能力。
2. **确定性归代码，LLM只填槽**：所有规则做成程序化校验，LLM产物必须过闸才落盘，不过闸带错误重写（有重试上限）。禁止纯prompt/skill软约束方案（用户明确否决，理由：易漂移）。
3. **现取不维护**：知识不建词典。每次sync顺着diff现场收集上下文（commit信息、调用方、被调方、测试、相关文档）。意图不设输入端：why从证据现读，读不出标"代码推断待确认"，不许编。

## 已锁定决策

| # | 决策 | 内容 |
|---|---|---|
| 1 | 形态 | CLI工具 `bdiff`，Python实现，体验对齐git子命令 |
| 2 | 镜像仓库 | `<仓库名>.blang/`，与代码仓库同级，**本身是独立git仓库**，sync后自动commit（镜像的git历史=白话演进史） |
| 3 | 同路径映射 | `src/x/Matcher.java` ↔ `<镜像>/src/x/Matcher.md`，找说明=看同路径 |
| 4 | 无changes目录 | 白话diff = 镜像仓库自身的git diff，不生成独立报告 |
| 5 | 小节锚定 | md按代码实体分节（`## 符号名`）；sync**只重写受影响小节，禁止整文件重写**（保证镜像diff干净对应代码diff） |
| 6 | hash锚定新鲜度 | manifest记录代码文件内容hash；过期/缺失/孤儿全部是机器事实，不靠感觉 |
| 7 | 白话六要素 | 设计（为何此结构、备选为何不用）、意图（解决谁的什么问题）、差异（改前/改后落到具体对象）、原因（非改不可的证据）、细节（边界/隐含约定/坑）、关键变量（阈值/开关/字段：当前值、动了会怎样）。**锁含量不锁格式**（用户明确否决固定模板分段） |
| 8 | 首次按需 | init只建骨架；sync支持 `--all` / 指定路径 / 默认增量，不追求一次铺满 |
| 9 | LLM接入 | OpenAI兼容API（智谱GLM兼容），base_url/api_key/model可配置 |

## 用户明确否决的方案（不得回潮）

- ❌ changes/ 独立变更目录、独立报告页 → 白话diff就是镜像仓库的git diff
- ❌ 固定六段模板（一句话+行为变化+为什么+波及…） → 锁内容要素，不锁分段格式
- ❌ 意图一等输入（提交时喂一句话） → why从代码证据现读
- ❌ 手工维护业务词典 → 现取最新相关代码知识
- ❌ 纯prompt/skill实现 → 必须程序化，规则进代码
- ❌ 注释式论述体（"该函数遍历X调用Y"） → 禁语正则拦截；讲解必须落到具体对象改前/改后的遭遇

## 命令设计

```
bdiff init                扫描代码树，建镜像骨架 + manifest（不调LLM）
bdiff sync [--all|路径…]  增量投影：变更定位→小节重写→过闸→落盘→镜像自动commit
bdiff status              覆盖率 / 新鲜率 / 孤儿数（健康度三数字）
bdiff diff [range]        白话diff（镜像仓库git diff的包装美化）
bdiff read <路径>         看某文件的白话说明
```

## md文件格式

```markdown
---
code: src/attribution/Matcher.java
code_hash: sha256:abcd…
commit: a1b2c3
generator: bdiff/0.1
---
# Matcher.java
<文件总述：负责什么业务行为>

## matchOrderByPhone()
<人话说明，含行为/关键变量>

## matchByName()
…
```

- frontmatter由程序写入，LLM不可触碰
- 节标题=符号名，程序解析锚定，LLM只产出小节正文

## manifest.json（镜像仓库根）

```
md路径 → { code, code_hash, commit, updated_at, sections: {符号名: 状态} }
```

## 保真闸门（validators，全部机器可查）

1. **禁语正则**："该函数/此方法/这段逻辑/本文件/该方法"开头句 → FAIL
2. **证据链**：md中引用的符号名/文件路径必须真实存在于对应代码文件或diff → 编造即FAIL
3. **小节覆盖**：代码diff触及的符号（来自 `git diff -U0` hunk头 + 语言adapter解析）必须都有对应更新小节 → 漏即FAIL
4. **结构闸**：涉及行为变更的小节必须含"改前/改后"表述
5. **句长检查**：超长句标红（告警级，不阻断）
6. **LLM产出契约**：结构化返回（JSON：每小节正文），解析失败即重试
7. quiz独立会话判卷 → **二期**

## 技术选型

- Python ≥3.10；核心零第三方依赖（git走subprocess，HTTP走urllib）
- 配置：`~/.bdiff/config.toml` + 环境变量覆盖（`BDIFF_API_BASE` / `BDIFF_API_KEY` / `BDIFF_MODEL`）
- 语言支持：LanguageAdapter架构，一期Python/Java（正则符号提取）；其他语言降级为仅文件级总述（诚实标注无小节）

## 模块布局

```
bdiff/
├── DESIGN.md            ← 本文件
├── pyproject.toml       ← console_scripts: bdiff
├── src/bdiff/
│   ├── cli.py           子命令分发
│   ├── config.py        TOML+env
│   ├── gitrepo.py       git subprocess封装（代码仓库+镜像仓库）
│   ├── manifest.py      manifest读写、hash锚定
│   ├── langs/           base + python + java adapter
│   ├── context.py       现取上下文收集
│   ├── llm.py           OpenAI兼容客户端（urllib、超时、重试）
│   ├── prompts.py       生成/重写prompt模板（六要素+禁论述体规则）
│   ├── validators.py    保真闸门
│   ├── mirror.py        镜像md读写、frontmatter、小节锚定
│   └── commands/        init/sync/status/diff/read
└── tests/               单测（不依赖网络，LLM调用全部mock）+ 端到端
```

## 效果闸门（本项目自身的验收）

- 闸门失败路径全有单测
- 真实样例仓库端到端：init→改代码→sync→镜像diff可读、status数字正确
- 白话质量度量（二期quiz）：独立会话只读白话答题的命中率

## 二期（明确不做进一期）

quiz判卷、文件重命名/拆分的映射迁移提示、更多语言adapter、bdiff log/serve
