# Nexora v0.1 产品需求

## 产品定位

Nexora 是以 Agent Group 为核心的多智能体工作空间。一个组有唯一的 Orchestrator、可复用的角色成员、一份默认工作流和组级调度策略。用户在组内创建任务会话，与 Orchestrator 对话，并查看角色执行、交付文件和历史。各组拥有独立的会话、工作流、上下文及产物访问范围。

首版面向本机单用户 Demo。软件开发团队用于验证通用的组、角色、运行时和工作流接口。Writing、Research、Office 和自定义场景可沿用这些接口，分别配置角色、权限和工作流。

## v0.1 功能

| 功能 | 用户可以完成的操作 |
| --- | --- |
| 智能体组 | 创建、编辑、归档组，选择复用角色并管理成员、默认工作流和调度策略。创建组时自动生成稳定的 Orchestrator ID。 |
| 角色库 | 创建、查看、修改、归档模板，配置名称、描述、System Prompt、模型、工具权限、Runtime 类型及运行限制。 |
| 工作流 | 用表单编辑节点、依赖、跳过条件、分支及重试规则，发布版本并设为默认。 |
| 任务和对话 | 在组内新建会话，提交任务、回答 Orchestrator 的提问、取消活动轮次，在同一会话内发起后续任务。 |
| 执行观察 | 实时查看 Orchestrator 的调度说明、工作流进度、当前角色状态和产物。旧轮次可以从执行历史重新打开。 |
| 文件与结果 | 浏览新增、修改和删除的文件、代码、文档及测试结果，下载交付文件。可在同组后续任务中显式引用历史产物。 |

三栏布局借鉴 Codex 的工作区组织方式，各区域采用 Nexora 自有的视觉设计和组件。

| 区域 | 内容和操作 |
| --- | --- |
| 左侧 | 新建任务、智能体组列表、创建智能体组、角色库、工作流、项目、执行历史。组是主要导航，项目视图按组聚合含交付文件的会话。 |
| 中间 | 用户与 Orchestrator 的会话、流式文本、调度说明、任务进度、待回答问题和最终交付。会话内的每次新任务开启一个执行轮次，补充回答接续原轮次。 |
| 右侧 | Changes / Artifacts 展示文件及结果。Agent Group Members 展示成员名称、角色描述、状态、当前任务和进度。 |
| 执行详情抽屉 | 点击成员后查看当前或所选历史运行的任务、授权输入、实时日志、工具调用、输出和产物。角色交互经 Orchestrator 转交。 |

成员状态包括 `idle`、`pending`、`running`、`completed`、`failed`、`cancelled`。进度依据节点和运行事件更新。断线重连后恢复已提交的对话、状态和产物。

## 首个 Demo

预置 **Software Development Team**，包含 Architect、Developer、Reviewer 和 Tester。默认工作流顺序为 **Architect → Developer → Reviewer → Tester**。

演示输入为「帮我开发一个支持邮箱注册、登录和 JWT 鉴权的用户系统。」

1. Orchestrator 分析需求，调度 Architect 产出设计，再将设计和任务要求转交 Developer。
2. Developer 生成候选代码。Orchestrator 授权 Reviewer 读取指定版本并审查。
3. Reviewer 提出修改时，Orchestrator 可按规则调度 Developer 返工，并安排 Reviewer 审查新的候选版本。
4. Reviewer 通过后，Tester 验证同一候选版本并提交测试报告。Orchestrator 汇总交付、代码版本、实际测试结果和未解决的问题。

目标用户系统的基本行为包括邮箱注册、拒绝重复邮箱、凭正确凭据登录、使用有效 JWT 访问受保护端点，以及拒绝缺失或无效的凭据。四个角色均通过真实 Deep Agents Runtime 运行。验收记录包含实际模型运行、审查结论、测试执行及产物引用。

预设团队的验收夹具约定 Node.js 和 Fastify。测试导入候选的 `src/app.mjs`，用 `buildApp({ dbPath, jwtSecret })` 和临时库创建应用。测试提交含 `email` 与 `password` 的 JSON 到 `POST /register`、`POST /login`，使用登录返回的 `token` 请求受保护的 `GET /me`。

首版交付范围为本地 Web、SQLite、本地产物和串行执行。分布式队列、多实例调度、多租户、A2A、拖拽式编辑器及华为云 ECS 部署属于后续阶段。

## v0.1 验收

| 编号 | 可观察结果 | 主要阶段 |
| --- | --- | --- |
| A01 | 安装依赖和配置后，一条命令启动本地 Web 和 API。 | Phase 1、5 |
| A02 | 创建组可从 UI 完成并持久化。 | Phase 2、4 |
| A03 | 组创建后有唯一且稳定的 Orchestrator，重启或修改组配置后仍使用该 ID。 | Phase 2、5 |
| A04 | 一个角色模板可供不同组复用，历史运行保留执行时的配置。 | Phase 2 |
| A05 | 可发布工作流版本并指定组默认版本，历史引用可继续查看。 | Phase 3、4 |
| A06 | Orchestrator 根据任务及角色结果提出下一步，Demo 中出现基于 Reviewer 结果的返工。 | Phase 3、5 |
| A07 | Workflow Engine 拒绝越序、权限不足、非法跳过、超限重试和提前成功结束。 | Phase 3 |
| A08 | 角色工具与通道无法直接联系其他角色或启动子代理。 | Phase 2、5 |
| A09 | 运行记录可追溯任务分配、结果返回和下一次上下文授权，三者均经组 Orchestrator。 | Phase 2、5 |
| A10 | 浏览器通过 SSE 随运行更新成员、进度、产物和日志。 | Phase 4、5 |
| A11 | 软件开发团队完成真实模型调用、代码审查、实际测试和交付。 | Phase 5 |
| A12 | 重启后可查询聊天、工作流版本、运行、事件，并下载已交付文件。 | Phase 5 |

实施顺序、运行前置条件和验证用例见 [开发计划](DEVELOPMENT_PLAN.md)。
