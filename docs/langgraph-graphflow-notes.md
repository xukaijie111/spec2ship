# LangGraph「图流程」说明（Graph / StateGraph）

> 口头说的 **graphflow** 在本仓库里对应：**用 LangGraph 把多个步骤连成有分支的状态机**，代码在 `spec2ship/workflow.py`，节点实现在 `spec2ship/nodes.py`，状态类型在 `spec2ship/state.py`。  
> **注意**：当前 **`spec2ship/main.py` 对话式三阶段**与 **`build_graph()`** 是两套路径；图编译好后**尚未**在 CLI 里 `invoke`，本页描述的是 **LangGraph 脚手架**本身。

## 本仓库里的图长什么样

定义入口：`spec2ship/workflow.py` → `build_graph()` → `return graph.compile()`。

```mermaid
flowchart TD
  START([START]) --> parse_requirement
  parse_requirement -->|has_errors| END([END])
  parse_requirement -->|ok| generate_design
  generate_design -->|approval_decision| draft_or_human{approved?}
  draft_or_human -->|draft| END
  draft_or_human -->|approved| human_approve_design
  human_approve_design -->|approval_decision| draft_or_env{approved?}
  draft_or_env -->|draft| END
  draft_or_env -->|approved| prepare_environment
  prepare_environment --> implementation_plan
  implementation_plan --> END
```

### 边与条件（与源码一致）

| 起点 | 类型 | 条件 / 目标 |
|------|------|----------------|
| `START` | 普通边 | → `parse_requirement` |
| `parse_requirement` | 条件边 | `has_errors(state)` → `"error"` 则 `END`，否则 `"ok"` → `generate_design` |
| `generate_design` | 条件边 | `approval_decision(state)` → `"approved"` → `human_approve_design`，`"draft"` → `END` |
| `human_approve_design` | 条件边 | 同上 → `"approved"` → `prepare_environment`，`"draft"` → `END` |
| `prepare_environment` | 普通边 | → `implementation_plan` |
| `implementation_plan` | 普通边 | → `END` |

`approval_decision` / `has_errors` 定义在 `spec2ship/nodes.py`：

- `approval_decision`：`state.get("approved")` 为真则返回 `"approved"`，否则 `"draft"`（用于「是否继续往下走」）。
- `has_errors`：`bool(state.get("errors"))`。

## 各节点做什么（摘要）

| 节点 | 文件 | 作用摘要 |
|------|------|----------|
| `parse_requirement` | `nodes.py` | 校验输入，拼 `requirement_analysis` 文本，写 `execution_log`。失败时写 `errors`。 |
| `generate_design` | `nodes.py` | 根据 `skill_config` 等拼 `design_doc`（模板化说明，非 LLM）。 |
| `human_approve_design` | `nodes.py` | 仅打 `execution_log`（批准/拒绝 + comment）。 |
| `prepare_environment` | `nodes.py` | 按 skill 里 `repo`/`env` 尝试 clone、`setup_steps`、`health_checks`；失败写 `errors`。 |
| `implementation_plan` | `nodes.py` | 生成 `implementation_plan` 步骤列表与 `final_report` 字符串。 |

状态字段形状见 `spec2ship/state.py` 的 `Spec2ShipState`（`TypedDict`，多数键可选）。

## LangGraph 在干什么（读 upstream 的结论）

- **包**：[`langchain-ai/langgraph`](https://github.com/langchain-ai/langgraph)（Python 为主）。  
- **核心类型**：`langgraph.graph.StateGraph`（从 `langgraph.graph` 导出）。  
- **节点约定**：每个节点是 **`State -> Partial<State>`**（返回字典里**只包含要更新的字段**）；运行时把返回值**合并**进全局 state（各字段可配 reducer，默认多为「后者覆盖」）。见已安装包内 `StateGraph` 类文档字符串：  
  *“The signature of each node is `State -> Partial<State>`.”*  
- **边**：`add_edge` 固定跳转；`add_conditional_edges` 根据函数返回值选下一节点名（本仓库用 `"error"|"ok"`、`"approved"|"draft"` 等）。  
- **编译**：`graph.compile()` 得到可 `invoke` / `stream` 的对象（本仓库目前未在 `main` 里调用）。

官方文档入口：<https://docs.langchain.com/oss/python/langgraph/>

## 与 `main.py` 三阶段的关系（避免混淆）

| 机制 | 位置 | 说明 |
|------|------|------|
| **交互式三阶段** | `spec2ship/main.py` | `current_phase`: `analysis` / `plan` / `execute`，意图路由、QA 工具循环、`propose_operation` / `execute_operation` 等。 |
| **LangGraph 图** | `spec2ship/workflow.py` + `nodes.py` | 偏「从需求到环境到实施计划」的**另一条编排线**，依赖 `langgraph`，**未**在默认 CLI 路径挂载。 |

若要把两套合一，需要在 `main` 某阶段 `from spec2ship.workflow import build_graph` 后 `graph.invoke(state)`，并统一 `Spec2ShipState` 与 `state` 字典字段。

## 维护

- LangGraph 小版本升级时，以本机 `langgraph.graph` API 为准核对 `add_edge(START, ...)` 等是否仍兼容。  
- 本文档随 `workflow.py` / `nodes.py` 拓扑变更而更新。
