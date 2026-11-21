# Nexora v0.1 架构

## 系统边界

首版采用 pnpm monorepo。React Web 和 Fastify API 在本机运行。API 进程内运行一个队列消费者，按顺序执行各轮任务，等待用户回答时释放执行槽。每个 Agent Group 的 Orchestrator 由组记录中的稳定 ID 和组级配置标识。服务可按需构造该组逻辑实例，所有决策以该 ID 归属记录。

```mermaid
flowchart LR
    U["React 工作台"] -->|"用户消息、查询"| A["Fastify API"]
    A -->|"读取历史、推送 SSE"| U
    A -->|"创建轮次、回答、取消"| E["Workflow Engine"]
    A -->|"用户消息路由"| M["Message Router"]
    Q["队列消费者"] --> O["组 Orchestrator"]
    O -->|"结构化决策"| E
    E -->|"已批准的执行计划"| D["Task Dispatcher"]
    O -->|"授权上下文"| C["Context Manager"]
    C --> M
    D -->|"经 Router 分配"| M
    M -->|"独立 Agent Run"| R["Runtime Adapter"]
    R -->|"结果和运行事件"| M
    M -->|"归还同一个组 Orchestrator"| O
    O -->|"提交结果"| E
    E --> S[("SQLite")]
    C --> F["本地产物库"]
```

| 模块 | 职责与权限 |
| --- | --- |
| Agent Group / Role Registry | 管理组和可复用的角色模板，维护成员与默认工作流。发布配置与运行时状态分别经各自服务写入。 |
| Orchestrator | 读取解释用户任务所需的快照和角色结果，调用决策模型提出动作，选择上下文，向用户提问和生成交付说明。通过只读查询与 Engine 命令接口工作。 |
| Workflow Engine | 对动作、组成员、依赖、条件、次数和版本进行确定性校验。Engine 的事务入口处理状态转换、队列和运行领取、恢复、取消及终态。 |
| Task Dispatcher | 根据已批准的运行计划驱动一次执行、限制时间并接收取消。输入与结果经过 Message Router，完成时由 Orchestrator 提交给 Engine。 |
| Message Router | 校验组、会话、轮次、任务和运行的绑定关系，只允许用户、Orchestrator、角色之间的协议方向。 |
| Context Manager | 从有效上游结果、用户会话内容与显式引用的同组产物构建有界上下文，生成按运行绑定的读取和执行授权。 |
| Runtime Adapter / Tool Broker | Adapter 将任务、运行事件和结果映射到单角色 SDK。Broker 执行有权限的文件、报告和验证工具，凭服务端运行身份校验请求。 |
| Storage / SSE | SQLite 保存领域状态、队列与可重放事件，本地文件系统保存产物字节。内存保存连接、取消信号和唤醒通知。客户端以 SQLite 读模型恢复。 |

## 工程结构

下列目录随实施阶段建立。业务契约按包公开入口导出。

```text
apps/
  web/                          React、Vite、SSE 消费
  server/                       Fastify、路由、依赖组装、队列启动
packages/
  shared/src/                   Zod schema、DTO、领域枚举
  agent/src/                    role-registry、agent-group、runtime-adapter
  core/src/                     orchestrator、workflow-engine、task-dispatcher、
                                message-router、context-manager
  adapters/deep-agents/src/     单角色 SDK 与模型提供商集成
  storage/src/                  database、repositories、artifact-store
  storage/drizzle/              受版本控制的数据库迁移
data/                          本机 SQLite 及其辅助文件
artifacts/                     本机存储的产物
```

`shared` 供前后端共用。核心业务依赖自有契约和存储接口，`apps/server` 注入具体实现。LangChain、LangGraph 和模型提供商类型只进入 SDK 集成包。配置更新、模型调用、工具执行与状态提交均有各自入口。

## 已核对的技术选型

查证日期为 2026-11-22。本机版本为 Node.js 26.6.0 和 pnpm 11.22.0。

| 模块 | v0.1 选择和证据 |
| --- | --- |
| Node.js / pnpm | Node.js 26 LTS、pnpm 11。Phase 1 建立锁文件，按包配置必要的原生依赖构建许可。[Node.js 发布计划](https://nodejs.org/en/about/previous-releases) · [pnpm 11](https://pnpm.io/blog/releases/11.0) |
| Web | React、TypeScript、Vite，Tailwind CSS 使用 Vite 插件，shadcn/ui 使用 Vite 安装路径。[Vite](https://vite.dev/guide/) · [Tailwind CSS](https://tailwindcss.com/docs/installation/using-vite) · [shadcn/ui](https://ui.shadcn.com/docs/installation/vite) |
| API 和 SSE | Fastify 配合 Zod 边界校验。SSE 采用标准 `EventSource`，Fastify 完成校验后可通过 `reply.hijack()` 接管响应，并在连接断开时清理订阅。[Fastify Reply](https://fastify.dev/docs/latest/Reference/Reply/) · [WHATWG SSE](https://html.spec.whatwg.org/multipage/server-sent-events.html) |
| 数据库 | `drizzle-orm@0.45.4` 的 `drizzle-orm/better-sqlite3`，配合 `better-sqlite3@13.2.0`、`drizzle-kit@0.31.11`。所查的 Drizzle `node-sqlite` 安装说明使用 RC 版本。本机加载选定驱动并验证了 WAL、2,500 ms busy timeout、延迟外键回滚和重开持久化。[Drizzle SQLite](https://orm.drizzle.team/docs/sqlite/get-started-sqlite) · [SQLite WAL](https://sqlite.org/wal.html) · [SQLite 外键](https://sqlite.org/foreignkeys.html) |
| Role Runtime | 官方 npm 包 `deepagents@1.17.0`，已安装并执行本地 SDK 探针。使用 Node 入口的 `createDeepAgent` 与 `StateBackend`，每次运行有独立状态。LangGraph 负责 SDK 内部执行。[官方 JS 仓库](https://github.com/langchain-ai/deepagentsjs) · [1.17.0 发布记录](https://github.com/langchain-ai/deepagentsjs/releases/tag/deepagents%401.17.0) · [Backends](https://docs.langchain.com/oss/javascript/deepagents/backends#statebackend) |
| 决策与交付文本 | Orchestrator 通过独立模型接口获取结构化动作，用 Zod 严格校验。首条集成路径使用 `@langchain/openai`，选择环境中支持工具调用和结构化输出的模型。交付文字可通过模型流返回。[ChatOpenAI 集成](https://docs.langchain.com/oss/javascript/integrations/chat/openai) · [结构化输出](https://docs.langchain.com/oss/javascript/langchain/structured-output) |

## Deep Agents 委派验证

发布包的公开 API 支持 `registerHarnessProfile`。已用独立临时目录中的离线模型桩对照运行 `deepagents@1.17.0`，观察如下。

| 配置 | 本机观察 |
| --- | --- |
| `subagents: []` | 模型仍收到 `task`。 |
| 再设置 `generalPurposeSubagent: { enabled: false }` | 默认 general-purpose 实例禁用，`task` 仍在模型工具列表。 |
| 再设置 `excludedTools: ["task", "execute"]` | 模型工具列表移除两个工具。测试桩主动回传 `task` 工具调用时，SDK 返回错误。显式的 `recursionLimit` 达到上限时会终止运行。 |

JS 版发布包仍注册同步委派中间件，因此同时禁用默认子代理、传空列表、排除委派和命令工具。Adapter 在构造角色实例前注册以下 profile。

```ts
registerHarnessProfile("openai", {
  generalPurposeSubagent: { enabled: false },
  excludedTools: ["task", "execute"],
})
```

用 `@langchain/openai@1.8.5` 的实际 `ChatOpenAI` 对象和离线 HTTP 传输进一步验证了绑定。按 `openai:<modelId>` 单独注册时，请求仍带 `task`。在 provider 键 `openai` 注册以上配置后，出站工具 schema 中没有 `task` 或 `execute`，且保留虚拟文件能力。角色配置只可选择服务端支持的模型与工具。先通过工具集合和直接调用拒绝测试，再启用该 Adapter。异步子代理、动态解释器、跨运行记忆及模型提供商托管工具均保持关闭。Nexora 的 Router、Broker 和产物访问规则独立于 SDK。[发布源码 agent.ts](https://github.com/langchain-ai/deepagentsjs/blob/67d83a25ac29617c46e71a0e1f749f12a1dc53f6/libs/deepagents/src/agent.ts) · [发布源码 subagents.ts](https://github.com/langchain-ai/deepagentsjs/blob/67d83a25ac29617c46e71a0e1f749f12a1dc53f6/libs/deepagents/src/middleware/subagents.ts)

Phase 0 的两种探针均使用 SDK 真实执行循环和离线输入。联网模型和完整团队执行分别由 Phase 2 和 Phase 5 验证。

| 方案 | 取舍 |
| --- | --- |
| 官方 JS SDK 直接接入 Adapter（首选） | 同进程部署，业务与 SDK 解耦。公开配置和本机测试已覆盖关键委派边界。 |
| 官方 Python SDK + FastAPI | 若后续锁定的 JS 版本无法满足边界或缺少必要能力，可用同一 Adapter 契约接入单角色 Python Runtime 服务。调度和业务 API 仍由 Nexora 提供。引入服务会增加部署和故障恢复成本。[Python Deep Agents](https://docs.langchain.com/oss/python/deepagents/overview) |

## 执行与授权

- `session_turns` 是 SQLite 持久队列。消费者领取一轮，Engine 用短事务更新状态和写入可回放事件，模型、工具和文件 I/O 在事务外执行。重启时按持久状态恢复，详见 [数据模型](DATA_MODEL.md)。
- 角色在独立 `StateBackend` 中使用虚拟文件工具。要持久化文件，角色经受控工具提交暂存产物。后继角色持有 Orchestrator 签发的本轮授权后才能读取。凭证来自服务端环境，运行输入和事件仅包含受控字段。
- Phase 5 的本机执行验证选用受控容器任务，固定镜像与测试命令，使用只读候选输入、禁网和资源上限。业务应用和数据库仍为本机进程。浏览器与 API 默认绑定回环地址。部署 ECS 时另行确定网络和访问控制。[Docker 容器运行选项](https://docs.docker.com/engine/containers/run/)

通信和工具权限见 [Agent 协议](AGENT_PROTOCOL.md)。动作校验与返工语义见 [工作流设计](WORKFLOW_DESIGN.md)。浏览器接入见 [API 设计](API_DESIGN.md)。
