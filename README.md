# bdiff · 白话版 Git（影子模式）

源仓库每次 git 提交的白话分身：**提交什么，影子讲什么**。
每次提交两层产出——各变更文件的白话故事 + 一篇**提交总览**（前因/方案/流程/后果）。
**人审白话，不审代码。**

## 解决什么问题

- **review 别人的 diff**：你真正想确认的是"这改动为什么做、让行为变了什么、影响谁"，而不是逐行读代码
- **追老项目的提交历史**：`bdiff diff` 先给提交总览再给文件细节，白话演进一目了然
- **AI 生成代码的验收**：白话说明由 LLM 生成、机器闸门把关，编造出来的一律打回

## 工作原理

```mermaid
flowchart LR
    A[代码仓库<br/>git commit] -->|"pre-commit hook<br/>bdiff sync"| B[白话影子仓库<br/>.blang 独立git]
    B -->|read / diff 白话| C[人]
    A -->|hash锚定| D[manifest.json<br/>机器事实账本]
```

- **无初始化**：`bdiff sync` 首跑自动建影子仓库+装钩子，零 LLM 调用；影子从安装后开始跟随提交
- 每次提交只投影**变更的代码文件**（1 文件 ≈ 1 次调用），改前改后写成业务故事；故事会喂入提交全景（提交信息+变更清单），知道自己在这次改动里的角色
- 每次提交另有一篇**总览**（`_commits/时间戳.md`）：前因（为什么改）、方案、流程（改动覆盖哪条链路）、后果（影响面与回归点）——综合各文件故事与提交信息推断，推断不出标"代码推断，待确认"
- `bdiff diff` 先总览后文件细节；frontmatter 的 hash 锚定行是机器事实，不进人的审查视野
- 没被提交触碰过的文件没有影子——诚实，不回溯编造；重复 sync 幂等（已讲过且内容未变 → 零调用）
- 代码删除 → 影子同步删除；孤儿检测靠 manifest 的 hash 锚定，不靠感觉

## 快速开始

```bash
pip install -e .               # 仓库根目录执行；Python >= 3.10，零第三方依赖
cd 你的项目
bdiff sync                     # 首跑：建影子仓库 + 装pre-commit钩子（零LLM调用）
# 之后正常写代码，git commit 时影子自动生成
```

审阅体验：

```bash
bdiff diff HEAD~3              # 白话版 diff：最近三次提交——先提交总览（前因后果），后文件细节
bdiff read src/main.py         # 某文件的白话故事（标注新鲜/过期）
bdiff status                   # 影子统计：文件数/新鲜率/孤儿
```

LLM 配置在 `~/.bdiff/config.toml`（OpenAI 兼容端点均可）：

```toml
[llm]
base_url = "https://open.bigmodel.cn/api/paas/v4"
api_key = "你的key"            # 或环境变量 BDIFF_API_KEY
model = "glm-4.5-air"

[sync]
timeout = 120
max_retries = 3
```

环境变量 `BDIFF_API_BASE` / `BDIFF_API_KEY` / `BDIFF_MODEL` 可覆盖配置文件。

## 命令一览

| 命令 | 作用 |
|---|---|
| `bdiff sync` | 投影本次变更（首跑自动建影子仓库+装钩子；变更落定后生成提交总览） |
| `bdiff sync <路径>…` | 强制重建指定文件的影子 |
| `bdiff sync --dry-run` | 只报告将做什么，不落盘 |
| `bdiff status` | 影子统计：文件数/新鲜率/孤儿/待重讲 |
| `bdiff read <路径>` | 看某文件的白话故事 |
| `bdiff diff [range]` | 白话版 diff（先提交总览，后文件细节） |
| `bdiff hook install/uninstall` | 手动装/卸 pre-commit 钩子 |

## pre-commit 钩子

首跑自动安装；也可 `bdiff hook install` 手动装。
每次 `git commit` 前自动同步被改文件，白话影子与代码**永远同commit演进**。
钩子**永不阻断提交**：同步失败只提示，不挡你的 commit；事后 `bdiff sync` 补齐。

## 质量：机器闸门，宁缺勿错

LLM 的产出过六道闸门：

1. **禁语**：不许"该函数用于…"式空话开头
2. **证据链**：提到的标识符必须在代码里真实存在，编造即打回
3. **覆盖**：本次变更触及的符号必须讲到
4. **结构**：涉及行为变更必须讲清"改前/改后"
5. **形态**：小节标题禁用符号名（防说明书化）
6. **契约**：结构化 JSON 返回，解析失败即重试

闸门失败带原因重写（最多 2 次），仍失败 → 该文件不落盘、不锚定 hash。
**宁可缺档，不给错的。**

提交总览走轻闸门（禁语+证据链）：总览里引用的名字必须真实出现在提交信息、
变更 diff 或已过闸门的文件故事里——编造"涉及 OrderService"这种不存在的东西会被拦截。

## 测试与开发

```bash
python3 -m pytest tests/       # 73 个测试全绿；LLM 全部 FakeLLM 脚本，不依赖网络
python3 testdata/run_demo.py   # 端到端演示：首跑→两次提交→总览+文件故事→白话diff
```

## 设计文档

[DESIGN.md](DESIGN.md) 是本项目的唯一设计依据：影子模式理念、变更驱动流程、
闸门设计、已锁定决策、用户否决清单（含"全量首投影"的否决理由）。

## 已知限制

- 影子只覆盖安装后的提交；之前的代码没有影子（设计如此，不回溯）
- 非代码文件（json/yaml/数据产物等）不投影
- 符号提取按语言注册表工作：Python（缩进规则）+ C/Java 系大括号语言（java/kotlin/cs/ts/js/go/c/cpp…，尽力匹配）；未注册语言按整文件讲解
- 每次提交的成本 ≈ 变更文件数 + 1 次 LLM 调用（提交总览）；闸门重写最多加 2 次/文件

## License

[MIT](LICENSE)
