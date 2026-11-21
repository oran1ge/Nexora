# Nexora v0.1 工作流设计

## 混合调度契约

Workflow 定义可用成员、节点、默认顺序、依赖、分支、重试与成功条件。Orchestrator 根据用户要求、已授权上下文和实际角色结果提出决策。Workflow Engine 校验并执行合法决策，通过事务持有工作流状态的写入权。模型决策只是一项提议。

发布版本是有向无环图。每个节点绑定一个启用的组成员，包含顺序、可选标记、结果契约、`maxAttempts` 和 `maxFailureRetries`。到达同一节点的多条依赖按 AND 判断。默认顺序提供给 Orchestrator 参考，最终可执行性取决于当前依赖和规则。返工规则单独描述何时重新打开节点，依赖图保持无环。

### 定义验证

- 版本至少有一个节点。检查唯一节点键、顺序、图是否成环、跨组成员、节点结果契约与可用工具、次数上限及所有引用。
- 无附加条件的边要求来源节点 `completed`，显式允许时也可接受可选来源的 `skipped`。条件边还要求来源有效结果的指定枚举字段等于配置值。来源被跳过时条件边不成立。条件只读取已声明的结果字段，表达式采用枚举匹配。
- 条件分支通过多条条件边连接不同节点。未命中条件的可选分支可显式 `skip`，命中分支的后续节点仍逐一校验。配置表单展示条件不成立时的依赖影响。
- 返工条件必须来自目标节点的后继，包含受支持的输出谓词和独立的次数上限。每轮固定一个工作流版本和成员权限快照。

## 决策协议

决策模型输出一个包含 `decision` 的结构化对象。Engine 以严格 Zod 判别联合核对形状，并使用服务端的 `turnId`、`claimToken` 和 `expectedStateVersion` 核对当前状态。每项决策带一段面向用户的短 `rationale`，合法决策的说明会被记录和展示。

| 动作 | 特有字段 | 合法条件及效果 |
| --- | --- | --- |
| `dispatch` | `nodeKey, instruction` | 节点 `pending`，成员和权限有效，依赖与条件已满足，尝试数未达上限，无待执行或运行中的尝试。创建 Task、Run 和分配消息。 |
| `skip` | `nodeKey` | 节点 `pending` 且可选，直接上游均已 `completed` 或 `skipped`，当前无活动尝试。节点变为 `skipped`，下游边按自己的跳过条件校验。 |
| `retry` | `nodeKey, mode, instruction` | 当前轮次已领取且无活动尝试。`failure` 要求节点 `failed`，最近一次为可重试的执行失败。`rework` 要求节点 `completed`，对应后继的有效结果满足返工条件。两者均校验当前依赖、独立预算及总尝试上限。获批后节点进入 `running`，新 Task 与 Run 进入 `pending`。 |
| `ask_user` | `question, inputType` | 当前无活动尝试和待答问题，剩余提问次数大于零。`inputType` 为 `text` 或 `confirmation`。落库问题和 `questionId`，轮次进入 `waiting_input`。 |
| `finish` | `outcome, summary` | 当前无活动尝试和待答问题。成功结束要求所有必需节点完成、可选节点已完成或跳过、成功条件成立。失败结束保存明确原因及已有的证据和交付。 |

`finish.outcome` 为 `completed` 或 `failed`。最终正文和产物链接以 Engine 事务提交为准，交付引用由服务端从当前有效结果计算。

## 状态与执行

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running: 领取
    running --> waiting_input: ask_user
    waiting_input --> queued: 接收有效回答
    running --> queued: 启动恢复
    running --> completed: finish 成功
    running --> failed: finish 失败或系统终止
    queued --> cancelled: 取消
    running --> cancelled: 取消
    waiting_input --> cancelled: 取消
```

1. 单队列消费者领取一个轮次。Orchestrator 读取带版本的状态视图，包括合法候选节点、尝试预算、有效任务输出和用户消息。调用模型前持久扣减决策预算。
2. Orchestrator 用 Context Manager 选择授权输入，提交决策和版本。Engine 检查定义、状态与权限。批准执行时，在同一事务登记 Task、Run、分配消息和事件。
3. Dispatcher 领取 `pending` Run 后开始单角色调用。结果经 Router 返回 Orchestrator，Engine 校验领取令牌与产物范围后更新 Task、Run、节点和结果事件。结果提交后重新读取视图。
4. `ask_user` 释放执行槽。回答必须匹配轮次、`questionId` 和类型。答案、状态、回队事件一次提交。外部 `cancel` 命令经 Engine 提交终态，将未结算的节点、Task 和 Run 标记为 `cancelled`，再通知 Dispatcher 中止。取消同时清除领取令牌和待答问题指针。
5. `finish` 先用同一套规则预校验。Orchestrator 可从无工具的文本模型调用流式生成交付草稿。Engine 提交前复验状态和版本，将终态、正式消息与事件一次提交。文字生成失败时可用已验证的决策摘要提交，预览用正式消息替换。取消后清除预览。

组级默认预算为 24 次决策、每次决策 30 秒、连续 2 次无效决策终止、最多 2 次提问、最终文字生成 30 秒。非法决策及解析错误记录 `decision.rejected`，一次合法决策清零连续无效计数。最后一次决策仅受理 `finish`，为已完成的节点留出提交交付的机会。若最终决策超时或不合法，由 Engine 以 `DECISION_LIMIT` 落库失败状态和已取得的证据。终态失败时，未开始的待执行节点记为 `cancelled`，保留已结算节点的状态。服务重启、用户回答、重试和返工均沿用同一轮持久化计数。

运行超时、暂态提供商错误和 `INTERRUPTED` 默认可以提议技术失败重试。配置缺失、权限拒绝和 `VERIFIER_UNAVAILABLE` 结束当前尝试并记录具体原因。Engine 从失败分类判断可重试性，角色运行上限见 [Agent 协议](AGENT_PROTOCOL.md#上下文与工具权限)。

## Software Development Team 流程

| 节点 | 成员 | 门槛 | 有效输出 |
| --- | --- | --- | --- |
| `architect` | Architect | 用户任务已入队。 | 设计摘要和文档。 |
| `developer` | Developer | Architect 完成。 | 候选文件及服务端生成的 `candidateDigest`。 |
| `reviewer` | Reviewer | Developer 完成，当前候选存在。 | 对该候选的 `reviewVerdict` 和审查报告。 |
| `tester` | Tester | Reviewer 完成且 `reviewVerdict == approved`。 | 对同一候选的 `verificationVerdict` 和实际执行证据。 |

四个节点均必需。Architect 和 Tester 各最多 2 次尝试，Developer 和 Reviewer 各最多 3 次，分别允许最多 1 次技术失败重试。工作流允许 Developer 返工 1 次，条件为当前 Reviewer 对当前 Developer 候选返回 `changes_requested`。成功结束还要求 Tester 对该候选返回 `passed`。

Engine 在 Developer 返工和 Tester 调度时校验 Reviewer 的结果是否绑定当前有效的 Developer Task 与候选摘要。成功结束时还校验当前有效 Tester Run 的受控执行证据绑定同一个 Task 和候选摘要。即使文件哈希未变，新候选的 Task ID 也会变化，旧审查及测试证据无法满足新候选的门槛。

返工由 Orchestrator 提议 `retry(developer, rework)`。Engine 在批准事务中使 Developer 旧有效结果及 Reviewer、Tester 等所有后继有效结果失效，将后继节点恢复为 `pending`，保留尝试计数、日志和文件。Developer 的新分配携带旧候选基准的读写权限和对应审查报告的读取权限。返工授权引用随新分配保留。Developer 完成后，Reviewer 通过 `dispatch` 取得新的任务和候选。新审查通过才允许 Tester 执行。若仍需修改或验证未通过，Orchestrator 汇总失败原因。

核心测试覆盖越序、非法跳过、条件不匹配、结果归属、跨组节点、超限重试、返工后旧批准失效、重复或迟到结果及提前结束。Phase 5 用真实运行事件验收返工和同一候选的审查、测试、交付链路。
