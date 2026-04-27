# OpenCode 源码阅读笔记（速查）

> 用途：对齐 Spec2Ship 行为时**优先读本文**，不必每次翻完整 upstream。  
> 上游仓库：[opencode-ai/opencode](https://github.com/opencode-ai/opencode)（Go 实现）。  
> 本文档为**结构 + 行为要点摘要**，非逐行导读；细节以仓库 `main` 为准。

## 仓库与布局

- **语言 / 形态**：Go CLI；`internal/llm/` 下为模型、Provider、Agent、Prompt、Tools。
- **值得打开的路径**（按需下钻）：

| 路径 | 关注点 |
|------|--------|
| `internal/llm/prompt/coder.go` | **主 Coder 系统提示**（OpenAI / Anthropic 两套 `const`） |
| `internal/llm/prompt/prompt.go` 等 | 其它场景 prompt（标题、摘要、task 等） |
| `internal/llm/agent/agent.go` | Agent 主循环、与 LLM 的交互编排 |
| `internal/llm/agent/tools.go` / `agent-tool.go` | 工具注册、调度 |
| `internal/llm/tools/*.go` | 各工具实现：`view`（读文件）、`glob`、`grep`、`ls`、`bash`、`edit`/`patch`/`write` 等 |
| `internal/llm/provider/openai.go` 等 | 各厂商 API 细节（流式、tool 格式） |
| `internal/llm/models/models.go` | 模型/Provider 枚举与能力 |

## Coder 系统提示里与「读盘 / 别瞎编」强相关的策略（`coder.go`）

以下是对 `baseOpenAICoderPrompt` / `baseAnthropicCoderPrompt` **语义的压缩**，实现时请以源码为准：

1. **Agent 要跑完任务再交还用户**：多步推理 + 工具，直到问题解决。
2. **不确定文件内容或仓库结构时，必须用工具读**（如读文件 / 搜索），**禁止猜测、禁止编造**。
3. **工作路径**：涉及路径时倾向用**含工作目录的完整路径**；相对路径会被拼到 cwd。
4. **工具输出**：用户**看不到**工具完整输出时，模型需在回复里**概括**对用户有用的信息。
5. **verbosity**：CLI 场景强调**短回答**（与「多轮工具」并存——先工具取证，再简短总结）。
6. **Anthropic 版**另有：工作目录 `OpenCode.md` 自动进上下文、风格与「不要做多余解释」等条目。

**速记**：OpenCode 靠 **强 system + agent 多轮**，把模型推向「先 view/grep/ls，再回答」；不是单靠 `tool_choice` 一条配置。

## 工具面（与 Spec2Ship 对照）

Upstream 常见命名（见 `internal/llm/tools/`）：

| OpenCode（概念） | 典型用途 | Spec2Ship 侧近似 |
|------------------|----------|-------------------|
| `view` | 读文件，可 offset/limit | `read_file` |
| `glob` / `grep` / `ls` | 发现与搜索 | 暂无或部分由模型用 `read_file` 替代 |
| `bash` | 跑命令 | `run_commands`（`openai_tools`） |
| `write` / `edit` / `patch` | 改代码 | 由 `execute_operation` / operations 管线负责 |

官方文档入口（非源码）：[Tools | OpenCode](https://opencode.ai/docs/tools/)

## 与 Spec2Ship 对齐时的检查清单

- **QA / 工具循环**：若允许 `tool_choice: auto`，模型可能**首轮直接文本**；需 **system 明确要求「点名文件则必须先 read_file」**，或 **首轮无 tool 时纠偏/再请求**（Spec2Ship 已实现一轮纠偏 + 强化 prompt）。
- **任务流**：OpenCode 是**单 agent 多轮**；Spec2Ship 若拆成「路由 → 分析 → 方案 → 执行」，要在各阶段明确**何时允许纯文本结束**。
- **Skill**：OpenCode 侧更偏工具原语 + 文档上下文，不依赖独立 skill 路由工具。Spec2Ship 已移除 `load_skill` / `SPEC2SHIP_SKILL_PRE_ROUTE`，改为将工程 `skills` 目录内容预加载为提示词上下文。

## 链接（直接打开 raw / tree）

- Coder prompt 源码：  
  `https://github.com/opencode-ai/opencode/blob/main/internal/llm/prompt/coder.go`
- Tools 目录：  
  `https://github.com/opencode-ai/opencode/tree/main/internal/llm/tools`
- Agent 目录：  
  `https://github.com/opencode-ai/opencode/tree/main/internal/llm/agent`

## 维护说明

- **更新本文**：每次对照 upstream 有重大行为变更（prompt、工具名、agent 循环）时，改「日期 + 变更一行」即可。
- **上次摘要整理**：2026-04（基于 `main` 分支公开结构与 `coder.go` 片段阅读；未做全仓库 diff）。
