# bdiff · 白话版 Git

给代码仓库建一个平行的**白话镜像**：代码怎么改，镜像里的白话说明就怎么跟着改。
**人审白话，不审代码。**

## 解决什么问题

- **review 别人的 diff**：几十行代码 diff，你真正想确认的是"这改动让行为变了什么"，而不是逐行读代码
- **接手老项目**：想知道每个文件、每个函数是干嘛的，而不是先啃两周源码
- **AI 生成代码的验收**：白话说明由 LLM 生成、机器闸门把关，编造出来的一律打回

## 工作原理

```mermaid
flowchart LR
    A[代码仓库<br/>.git] -->|"bdiff sync<br/>diff定位→白话重写→机器闸门"| B[白话镜像仓库<br/>.blang 独立git]
    B -->|read / diff --白话| C[人]
    A -->|hash锚定| D[manifest.json<br/>机器事实账本]
```

- 每个代码文件对应镜像里一个 `.md`：frontmatter 是**程序写入**的锚定（`code_hash` + `commit`，LLM 不可触碰），正文是按符号分节（`## 函数名/类名`）的白话讲解
- sync 时**只重写受影响小节**：镜像的 git diff 干净对应代码的 diff
- [manifest.json](DESIGN.md) 是机器事实账本：hash 不匹配 = 过期；代码没了 = 孤儿；不靠感觉

## 分级投影：首投不逐文件全讲

初始化最怕 700 个文件每个都生成大篇讲解——又贵又没人看。bdiff 首投先做**一次**项目分级：

1. **分类**（1 次 LLM 调用，清单代码文件优先、产物类殿后）→ 生成 [`PROJECT.md`](DESIGN.md)：项目脉络总述 + 核心文件清单 + 边缘文件一句话清单
2. **核心文件**（业务主流程/架构承重点）→ 全符号投影
3. **边缘文件**（工具类/配置/数据产物）→ 一句话档：只有一句"这是干嘛的"，零额外调用
4. 边缘文件被 diff 触碰 → **自动升级**为全投影——有必要再慢慢补讲解
5. `bdiff sync <路径>` 强制完整建档；`bdiff read --overview` 看项目地图

```bash
bdiff read --overview          # 项目长什么样、主流程怎么走
bdiff read src/main.py         # 某文件白话讲解（[全投影]/[一句话档] 会标注）
bdiff diff HEAD~1              # 白话版 diff：这次提交让行为变了什么
```

## 快速开始

```bash
pip install -e .               # 仓库根目录执行；Python >= 3.10，零第三方依赖
cd 你的项目
bdiff init                     # 建镜像骨架 + manifest（不调LLM）
bdiff sync --all               # 首投：分级 → 核心/边缘分级投影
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
| `bdiff init` | 扫描代码树，建镜像骨架 + manifest（不调 LLM） |
| `bdiff sync` | 增量投影：只处理本次变更的文件 |
| `bdiff sync --all` | 全量体检：补缺档/过期档（首投自动分级） |
| `bdiff sync <路径>…` | 强制对指定文件完整建档（一句话档会升级） |
| `bdiff status` | 健康度三数字：覆盖率 / 新鲜率 / 孤儿数 |
| `bdiff read <路径>` | 看某文件的白话说明 |
| `bdiff read --overview` | 看项目总览 PROJECT.md |
| `bdiff diff [range]` | 白话版 diff |
| `bdiff hook install/uninstall` | 装/卸 pre-commit 钩子 |

## pre-commit 钩子

```bash
bdiff hook install
```

每次 `git commit` 自动增量同步被改文件，白话镜像与代码**永远同commit演进**。
钩子**永不阻断提交**：同步失败只提示，不挡你的 commit。

## 质量：机器闸门，宁缺勿错

LLM 的每段产出过四道闸门：

1. **禁语**：不许"该函数用于…"式空话开头
2. **证据链**：提到的标识符必须在代码里真实存在，编造即打回
3. **结构**：节标题 = 符号名，程序解析锚定
4. **覆盖**：目标符号必须全部产出

闸门失败带原因重写（最多 2 次），仍失败 → 该文件不落盘、不锚定 hash。
**宁可缺档，不给错的。**

## 测试与开发

```bash
python3 -m pytest tests/
```

73 个测试全绿；所有 LLM 交互走 FakeLLM 脚本，**不依赖网络与真实 key**。

## 设计文档

[DESIGN.md](DESIGN.md) 是本项目的唯一设计依据：问题定义、原则（白话镜像与代码同 commit 演进）、
分级投影、闸门设计、已锁定决策。

## 已知限制

- PROJECT.md 不会随后续 diff 自动更新；重新分级 = 删除 PROJECT.md 后重跑 `bdiff sync --all`
- 首投分类清单容量：代码文件最多 300 个、非代码文件按目录抽样（每目录 ≤10 个并标注总数）总量最多 120 个；LLM 可返回**目录级归档**（"该目录全是黑板快照"），程序机械展开锚定整目录；抽样外与 LLM 未标记的非代码文件兜底为诚实一句话档（零 LLM 调用），绝不进全投影循环
- 符号提取按语言注册表工作：Python（缩进规则）+ C/Java 系大括号语言（java/kotlin/cs/ts/js/go/c/cpp…，尽力匹配）；未注册语言按整文件讲解。镜像命名、引用搜索等全部从注册表派生，加新语言适配器一处生效
- 大仓库首投仍需几十次 LLM 调用（核心文件数 × 符号数），增量同步只花小节级调用

## License

[MIT](LICENSE)
