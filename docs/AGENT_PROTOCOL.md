# Nexora v0.1 Agent 协议

## 通信拓扑

角色沿 Hub-and-Spoke 拓扑运行。组 Orchestrator 通过 Engine 获批后才能安排运行。Role Agent 接受一份有边界的任务，返回结果给原组 Orchestrator。后继角色从 Orchestrator 获得新的任务和授权。角色运行拥有独立 Session 和短期虚拟文件空间，组会话用于用户对话和轮次历史。

```mermaid
sequenceDiagram
    participant U as 用户
    participant O as 组 Orchestrator
    participant E as Workflow Engine
    participant D as Task Dispatcher
    participant R as Message Router
    participant A as 角色 A
    participant B as 角色 B
    U->>R: 提交用户消息
    R->>O: 转交已提交的组会话消息
    O->>E: 提议 dispatch A
    E-->>D: 提交 Task 和 Run
    D->>E: 领取 Run A
    D->>R: 读取已提交的分配
    R->>A: RunAssignment A
    A-->>R: RunResult A
    R-->>O: 已核对的角色结果
    O->>E: 提交 A 的结果
    E-->>O: 返回结算后的状态版本
    O->>E: 提议 dispatch B
    E-->>D: 提交 Task 和 Run
    D->>E: 领取 Run B
    D->>R: 读取已提交的分配
    R->>B: RunAssignment B，含经授权的 A 结果
    B-->>R: RunResult B
    R-->>O: 角色结果
    O->>E: 提交 B 的结果
    E-->>O: 返回结算后的状态版本
    O->>E: 提议 finish
    E-->>O: 提交轮次终态和最终消息
    O-->>R: 对话交付消息
    R-->>U: API / SSE
```

| 方向 | 消息类型 | 权限来源 |
| --- | --- | --- |
| 用户 → Orchestrator | `user_message`、`user_answer` | Fastify 验证组与会话归属，按当前轮次状态接纳。 |
| Orchestrator → 用户 | `orchestrator_question`、`orchestrator_final` | Engine 接受 `ask_user` 或 `finish` 后提交正式消息。调度说明随已提交事件推送。 |
| Orchestrator → Role Agent | `assignment` | Engine 创建 Task 和 Run，Router 通过 Dispatcher 使用受控运行身份交付分配。 |
| Role Agent → Orchestrator | `result` 和运行事件 | Adapter 的回调绑定运行身份，Router 把结果交回签发方。只读 UI 可以查询运行详情和接收经投影的事件。 |

Router 用服务端记录匹配 `groupId`、`sessionId`、`turnId`、`taskId`、`runId`、`memberId` 和签发的 `orchestratorId`。消息来源和接收方由启动路径确定。缺失绑定、错误消息方向、跨组引用或过期运行令牌均拒绝。角色工具集合只包含本角色已授权的能力，Dispatcher、Router、调度 API 和数据库句柄在运行时之外。

## 运行时接口

各运行时实现使用同一个 Nexora 接口。

```ts
interface RuntimeAdapter {
  run(assignment: RunAssignment, hooks: RunHooks): Promise<RunResult>
}
```

| 契约 | 内容 |
| --- | --- |
| `RunAssignment` | 组、会话、轮次、节点、成员、任务和运行标识，以及任务指令、角色快照（System Prompt、模型标识、Runtime 类型）、有界上下文、工具授权和生效的运行限制。 |
| `RunHooks` | `signal: AbortSignal`，以及接收规范化工具生命周期和日志的 `onEvent`。Broker 将服务端签发的运行身份与本 Run 可调用的工具绑定。 |
| `RunResult` | 成功包含短摘要和经校验的结构化输出，另附可信工具收集的暂存产物引用和执行证据。失败包含错误代码、用户可读说明和可重试分类。 |

每个 Run 使用新 SDK 执行上下文和独立 `StateBackend`。返工和重试创建新的 Run，从明确的上次结果与输入继续。公共协议中的内容与 SDK 的消息、工具和 checkpoint 类型各有适配边界。Deep Agents 绑定方式与已核验 SDK 版本见 [架构](ARCHITECTURE.md#deep-agents-委派验证)。

### 角色输出契约

| 节点 `outputContract` | 业务输出 | 可信绑定 |
| --- | --- | --- |
| `summary` | 摘要及可选报告产物。 | 产物引用由 Broker 收集。 |
| `candidate` | 实现摘要及候选文件清单。 | Artifact Store 在授权基准上应用本次文件变化，冻结候选清单，并按逻辑路径排序后用路径和文件哈希生成 `candidateDigest`。 |
| `review` | `reviewVerdict` 为 `approved` 或 `changes_requested`，附审查摘要及发现。 | 当前分配绑定 `candidateTaskId` 和 `candidateDigest`，Reviewer 只能审查获准的候选代码。 |
| `verification` | 测试说明及报告，`verificationVerdict` 为 `passed` 或 `failed`。 | 受控执行器将证据绑定当前 Run、`candidateTaskId` 和 `candidateDigest`，记录执行 ID、退出状态、耗时和截断的输出。 |

Runtime 的成功表示结构化结果可用。Tester 的真实测试失败或 Reviewer 要求修改仍是有效角色结果，由 Engine 的条件和终态校验决定后续动作。运行器缺失、调用超时、工具权限拒绝造成任务无法完成或输出 schema 不符时记录对应运行失败。

## 上下文与工具权限

Context Manager 在 Orchestrator 侧根据当前用户任务、允许的会话历史、有效上游任务、返工所指的审查结果及用户显式引用的同组产物装配输入。记录所采纳的 `taskId`、`artifactId` 和候选摘要。运行授权在任务分配时产生，随运行结束、取消或令牌失效而撤销。业务产物可通过同组授权在任务间共享。虚拟文件和运行内部消息保留在各自 Run 范围。

Developer 返工的可编辑基准是旧候选清单中明确授权的文件，审查报告只授予读取。暂存变化应用到该基准，未修改条目沿用原文件引用。技术失败重试从持久化的分配引用及仍有效的依赖重新装配输入和签发授权，每个 Run 使用自己的令牌。

工具有效权限取角色模板、组限制、成员限制、运行时支持与当前分配授权的交集。内置虚拟文件操作仅作用于当前运行的 `StateBackend`。持久操作使用以下 Nexora 工具。

| 工具 | 允许的操作和范围 |
| --- | --- |
| `read_artifact` | 读取本 Run 明确获准的产物 ID，返回限定大小的 UTF-8 文本。Reviewer 和 Tester 从候选清单取证。 |
| `stage_artifact` | 在 Run 中暂存创建、修改或删除记录。修改、删除需要授权的 `baseArtifactId`。输入为规范相对 POSIX 路径和 UTF-8 内容，每文件最多 256 KiB，每 Run 最多 20 个文件、合计 2 MiB。存储层拒绝绝对路径、父目录段，且用生成的标识写入产物根目录。 |
| `run_verification` | Tester 在每次尝试中可用一次。仅接受预设验证任务及当前分配的 `candidateDigest`，由服务端物化只读候选并运行固定测试命令。工具返回实际执行证据。 |

运行时文件输入与产物路径由服务端校验，物化与下载拒绝符号链接和越界。角色 SDK 不连接主机文件系统、命令解释器、外部工具服务或跨运行记忆。验证容器使用固定镜像、无网络、非特权用户、只读根文件系统、临时可写目录和受限 CPU、内存、进程数、输出及 90 秒上限。镜像包含可信测试夹具及依赖，挂载范围仅含候选文件，凭证和 Docker socket 留在容器外。验证器用 Run ID 管理容器，超时、取消和启动恢复均清理该 Run 对应的容器。环境不可用时返回 `VERIFIER_UNAVAILABLE`。[Docker 容器运行选项](https://docs.docker.com/engine/containers/run/)

建议运行默认值是每 Run 180 秒、48 个 SDK 执行步、24 次 Broker 工具调用。组和角色可在服务端硬上限内收紧。Dispatcher 的取消与超时传给 Adapter 和工具进程。Broker 在运行失效后拒绝继续操作，Engine 拒绝迟到结果。超时、执行步超限与取消用独立错误代码记录，失败重试预算由 [Workflow Engine](WORKFLOW_DESIGN.md) 执行。

用户在详情抽屉可查看规范化输入、可展示日志、经脱敏的工具参数和结果摘要、最终输出与产物。运行详情和 SSE 只使用允许的脱敏字段。角色 System Prompt 通过角色配置接口管理，凭证仅由服务端读取。
