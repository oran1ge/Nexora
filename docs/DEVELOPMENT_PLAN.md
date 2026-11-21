# Nexora v0.1 开发计划

目标是在本机运行可验证的多智能体软件开发工作区。各阶段完成自己的验证后再进入下一阶段。产品验收编号见 [PRD](PRD.md#v01-验收)。

## Phase 0 · 工作区与设计

- [x] 检查工作目录和版本控制。当前目录起始为空。
- [x] 明确组、Orchestrator、Workflow Engine 和 Message Router 的职责、数据约束及恢复策略。
- [x] 查阅官方 SDK、数据库、Web 和 SSE 资料，核对发布包。用独立临时目录检验默认委派、工具排除、直接调用拒绝、执行步限制，以及 SQLite WAL、事务回滚和重开持久化。
- [x] 交付七份设计文档及 pnpm 工作区根配置。将应用启动、生产迁移和联网模型验证列入后续阶段。

设计入口为 [架构](ARCHITECTURE.md)。实施时以 [数据模型](DATA_MODEL.md)、[通信与运行协议](AGENT_PROTOCOL.md)、[工作流](WORKFLOW_DESIGN.md) 和 [API](API_DESIGN.md) 为模块边界。

## Phase 1 · 基础工程

| 工作项 | 主要位置 | 退出条件 |
| --- | --- | --- |
| 前后端和工具链 | `apps/web`、`apps/server`、根 `package.json` | 固定依赖与锁文件，配置 Vite 同源代理。基于 Node.js 26 LTS 和 pnpm 11.22.0，根 `pnpm dev` 一次启动 Web 与 API。 |
| SQLite 与迁移 | `packages/storage/src/database`、`packages/storage/drizzle` | Drizzle Schema 覆盖设计的核心表。SQL 迁移保留复合、延迟外键与部分唯一索引。测试空库迁移、重复执行、WAL、外键和重开读取。 |
| 基础 HTTP | `apps/server/src`、`packages/shared/src` | 健康检查、请求校验、错误格式和请求 ID 可测试。记录数据库路径和监听端口，写入 `.env.example`。 |
| SSE 基础设施 | `apps/server/src`、`packages/storage/src` | 用测试会话验证实时通知、按 ID 回放、隔离、慢连接退出和断线清理。 |

阶段检查包括 `pnpm lint`、`pnpm typecheck`、`pnpm test`、`pnpm build`，并通过 `pnpm dev` 打开 Web 和 `/api/v1/health`。这些命令在本阶段接入根脚本。

## Phase 2 · 单角色真实闭环

| 工作项 | 主要位置 | 退出条件 |
| --- | --- | --- |
| 角色、组与成员 | `packages/agent/src`、`packages/storage/src/repositories`、`apps/server/src` | CRUD 可从 HTTP 验证。同一角色被两个组复用。组创建与默认版本一起提交，组编辑后 Orchestrator ID 稳定。 |
| Runtime 与权限 | `packages/agent/src/runtime-adapter`、`packages/adapters/deep-agents/src` | 锁定 SDK 和 peer 依赖。对默认与受控工具列表、直接工具调用拒绝、隔离状态、时间与步数上限、取消、权限和产物路径编写测试。 |
| 路由、队列与 Agent Run | `packages/core/src`、`apps/server/src` | Queue、Engine 最小入口、Router、Dispatcher 和 Context Manager 连通。测试跨组、伪造运行身份、过期结果及幂等提交。 |
| 单节点联调 | `packages/core/src/workflow-engine`、`packages/core/src/orchestrator` | 在 Engine 正式入口先交付单节点的 `dispatch` 与 `finish`。配置真实模型后验证用户消息、决策、角色运行、结果、最终消息和 SQLite 记录。 |

Phase 2 记录 `NEXORA_ORCHESTRATOR_MODEL`、`NEXORA_ROLE_MODEL` 和服务端 `OPENAI_API_KEY` 的配置方式。模型 ID 由运行环境选择。运行时单元测试使用离线模型输入，`pnpm test:live` 使用环境提供的模型与凭证。联网验收保存运行 ID、模型标识和事件序列，凭证由服务端环境读取。

## Phase 3 · 工作流与混合调度

| 工作项 | 主要位置 | 退出条件 |
| --- | --- | --- |
| 工作流发布 | `packages/core/src/workflow-engine`、`packages/storage/src`、`apps/server/src` | 支持发布、验证 DAG、条件与版本，切换默认版本后旧轮次仍保留原定义。 |
| 五种动作与状态 | `packages/shared/src`、`packages/core/src/workflow-engine` | 扩展同一验证入口，覆盖调度、跳过、重试、等待用户、成功和失败结束。验证非法跳过、越序、状态版本不符和预算耗尽。 |
| 结果依赖和返工 | `packages/core/src`、`packages/storage/src` | 旧 Reviewer 结论随候选失效，新审查方可解锁 Tester。失败、取消、重启及迟到结果保留可解释记录。 |
| 预设 Software Development Team | `apps/server` 的种子配置 | `pnpm db:seed` 幂等建立四个角色模板、一个组和有界返工规则。 |

阶段测试使用注入到正式端口的测试适配器复现失败、非法决策和返工时序。真实演示使用官方 Adapter，界面读取服务端执行状态。

## Phase 4 · Web 工作台

| 工作项 | 主要位置 | 退出条件 |
| --- | --- | --- |
| 三栏工作台与导航 | `apps/web/src` | 完成组优先导航、项目和执行历史，为角色库和组成员提供表单，采用 Nexora 自有界面样式。 |
| 对话与工作流页面 | `apps/web/src` | 新建会话、提交轮次、回答或取消，支持工作流表单、版本发布和默认版本选择。 |
| 执行与文件面板 | `apps/web/src` | 成员状态、进度、产物和详情抽屉连接同一组会话。历史可切换轮次和尝试，支持文件预览和下载。 |
| SSE 与交付流 | `apps/web/src`、`apps/server/src` | 展示实时进度和 Orchestrator 文本。验证切换会话、刷新、断线重连、回放去重以及最终消息替换临时文本。 |

浏览器测试以真实 HTTP 和 SSE 接口验证快照与增量一致性。受控端到端测试使用专用测试库，单独运行联网 Demo。

## Phase 5 · 端到端验证与交付

1. 以仓库中的可信测试夹具和固定基础镜像提供 `pnpm demo:prepare`，生成本机验证镜像。用固定 `node --test` 命令验证邮箱注册、重复注册、登录和 JWT 行为。测试只加载约定的候选入口，依赖和测试用例随镜像固定。预检 Docker daemon、模型配置和数据目录。UI 与 API 可独立于验证镜像启动。
2. 为闭环测试准备全新 SQLite 和产物目录。启动 Web/API、运行 `pnpm db:seed`，从 UI 验证新建组，选择预置的 Software Development Team。
3. 提交「帮我开发一个支持邮箱注册、登录和 JWT 鉴权的用户系统。」留存四角色真实 Run、Orchestrator 转交记录、SSE 推送、候选文件与测试输出。验证关联的审查、运行器证据与最终交付使用同一 `candidateDigest`。
4. 在真实模型运行中验证返工。若基准任务首轮审查通过，再运行带两阶段交付要求的用例。用户要求初稿先交付源代码，并将 `docs/USAGE.md` 作为 Reviewer 检查的交付项，缺失则在返工补齐。依据真实 Reviewer 结论与 Engine 事件确认旧审查结论失效、Developer 再执行、Reviewer 重审、Tester 解锁或被阻止。
5. 核对 Reviewer 可触发返工、脚本越过依赖时被拒绝、角色缺少委派入口及产物授权同组生效。另用独立测试验证跨组访问、崩溃中断后重排及 SSE 断线重放。
6. 停止并重启服务，沿用同一数据库和产物目录。再次读取会话、工作流版本、运行详情和事件，下载最终文件并核对 SHA-256。
7. 在根 `README.md` 提供安装与启动、环境设置、可信镜像准备、种子数据、标准任务、返工用例、历史恢复和已知限制的可复制步骤。

| 证据 | 覆盖验收 |
| --- | --- |
| 本地启动、UI 新建组、组身份和角色复用 | A01–A04 |
| 历史版本查询、合法与非法决策、审查返工 | A05–A07 |
| 受控工具集合、拒绝直接调用、任务和结果转交记录 | A08–A09 |
| 浏览器实时进度、断线回放、实际模型和验证器结果 | A10–A11 |
| 数据库与产物目录重开、历史详情和文件校验 | A12 |
