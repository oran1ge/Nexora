# Nexora v0.1 数据模型

## 身份与生命周期

`agent_roles` 保存可复用模板，`group_members` 表示一个组的角色实例配置。组中的 Orchestrator 由 `agent_groups.orchestrator_id` 唯一标识。一个 `group_session` 属于一个组，可以包含多轮任务。每一轮 `session_turn` 固定一个已发布的工作流版本，节点每次被分配时生成独立的 `task` 和 `agent_run`。

```mermaid
erDiagram
    agent_groups ||--o{ group_members : contains
    agent_roles ||--o{ group_members : templates
    agent_groups ||--|{ workflows : versions
    workflows ||--|{ workflow_nodes : defines
    workflows ||--o{ workflow_edges : defines
    agent_groups ||--o{ group_sessions : owns
    group_sessions ||--o{ session_turns : contains
    workflows ||--o{ session_turns : pinned_by
    session_turns ||--|{ workflow_node_runs : tracks
    workflow_node_runs ||--o{ tasks : attempts
    tasks ||--|| agent_runs : executes
    session_turns ||--o{ agent_messages : records
    session_turns ||--o{ execution_events : records
    agent_runs ||--o{ artifacts : produces
```

领域 ID 采用 UUID 文本。所有时间存 UTC Unix 毫秒，API 输出 ISO 8601。状态和配置使用有限枚举、SQLite 约束及 Zod schema。以 JSON 保存的策略、配置、输入和事件负载按类型校验。事件 ID 单独使用 SQLite 整数，API 与 SSE 以十进制字符串传输。

## 表和约束

### 配置

| 表 | 核心列 | 约束 |
| --- | --- | --- |
| `agent_roles` | `id, name, description, system_prompt, model_json, runtime_json, tool_permissions_json, archived_at` | 模板供多个组引用。归档前移除或停用所有启用成员引用。 |
| `agent_groups` | `id, name, description, orchestrator_id, orchestrator_config_json, dispatch_policy_json, default_workflow_version_id, archived_at` | `orchestrator_id` 和默认版本 ID 均不可空，Orchestrator ID 唯一且不可变。默认版本必须同组。 |
| `group_members` | `id, group_id, role_id, member_key, enabled, overrides_json` | `UNIQUE(group_id, member_key)`。停用保留历史。当前默认版本引用的成员须先从新默认版本中移出。 |
| `workflows` | `id, group_id, workflow_key, version, name, constraints_json, published_at` | `UNIQUE(group_id, workflow_key, version)`，每个 `id` 标识一份不可变版本。约束保存返工规则和成功条件。 |
| `workflow_nodes` | `workflow_version_id, node_key, group_id, member_id, position, optional, output_contract, max_attempts, max_failure_retries` | `PRIMARY KEY(workflow_version_id, node_key)`。成员和工作流归同组。 |
| `workflow_edges` | `workflow_version_id, from_node_key, to_node_key, allow_skipped, predicate_json` | 两端引用同一版本的节点，每对有向节点至多一条边。发布时校验无环及谓词字段。 |

组创建在同一事务内插入组、至少一个成员、初始串行工作流及其节点、依赖。使用 `(id, default_workflow_version_id)` 引用 `workflows(group_id, id)` 的延迟外键，在提交时检查归属和存在性。为被复合外键引用的列组声明对应的唯一约束。切换默认版本时校验所有目标成员仍可用。保留旧版本、角色和成员引用，归档后的组及其历史为只读。[SQLite 复合与延迟外键](https://sqlite.org/foreignkeys.html#fk_advanced)

### 会话与执行

| 表 | 核心列 | 约束 |
| --- | --- | --- |
| `group_sessions` | `id, group_id, title, created_at, updated_at` | 由组拥有。会话状态由活动轮次或最新轮次派生，空会话显示空闲。 |
| `session_turns` | `id, group_id, session_id, workflow_version_id, config_snapshot_json, status, state_version, claim_token, decisions_used, invalid_decisions, questions_used, pending_question_id, created_at, finished_at` | 兼作持久队列。快照包含 Orchestrator 配置和组策略、成员执行时的角色配置及权限、用户授权的历史产物。每会话至多一条活动轮次。等待输入时，待答问题 ID 指向同轮的公开问题消息。 |
| `workflow_node_runs` | `turn_id, workflow_version_id, node_key, status, attempts_used, failure_retries_used, reworks_used, effective_task_id` | 每轮每节点一条投影。有效结果指向同轮同节点的已完成任务。失效时清空该指针，保留尝试和事件。 |
| `tasks` | `id, turn_id, node_key, member_id, attempt, trigger, assignment_json, status, created_at, finished_at` | `UNIQUE(turn_id, node_key, attempt)`。包含经授权的输入来源、范围和指令。运行时身份由服务端签发。 |
| `agent_runs` | `id, task_id, status, runtime_type, runtime_version, model_id, output_json, error_json, started_at, finished_at` | `UNIQUE(task_id)`。每次尝试一份 Run。结果包括摘要、域结论和可信工具证据。 |
| `agent_messages` | `id, session_id, turn_id, task_id, run_id, from_kind, to_kind, kind, visibility, body_json, client_message_id, request_hash, created_at` | 用户请求 ID 在该会话内唯一。问题消息正文保存 `question` 和 `inputType`，消息 ID 即 `questionId`。角色分配和结果消息引用任务与运行。用户对话与运行详情按 `visibility` 查询。 |
| `artifacts` | `id, group_id, session_id, turn_id, run_id, logical_path, kind, change_kind, base_artifact_id, relative_path, mime_type, size_bytes, sha256, created_at` | 每运行每逻辑路径至多一条。修改和删除引用同组、同规范路径下获授权的已提交基准。删除记录为墓碑，旧文件字节继续保留。存储路径由服务端生成。 |
| `execution_events` | `id INTEGER PRIMARY KEY AUTOINCREMENT, session_id, turn_id, task_id, run_id, type, payload_json, created_at` | 事件只追加。按 `(session_id, id)` 查询 SSE 回放，按 `(run_id, id)` 查询运行日志。 |

活动轮次状态为 `queued`、`running`、`waiting_input`，对这些状态按 `session_id` 建立部分唯一索引。节点状态为 `pending`、`running`、`completed`、`failed`、`skipped`、`cancelled`，批准时节点进入 `running`，对应 Task 与 Run 先进入 `pending`。Task 与 Run 状态为 `pending`、`running`、`completed`、`failed`、`cancelled`，状态在同一事务更新。

对冗余的组、会话、轮次和执行标识使用能校验归属的复合外键。常用索引包括 `(group_id, updated_at, id)` 会话列表、`(status, created_at, id)` 队列、`(session_id, created_at, id)` 消息及历史轮次、`(turn_id, node_key, attempt)` 尝试历史、`(session_id, turn_id, created_at)` 产物。终态轮次可继续查询，默认版本切换和模板更新只影响之后开启的轮次。

## 事务与恢复

- 本地磁盘使用 SQLite，连接启用 `journal_mode=WAL`、`foreign_keys=ON` 与 `busy_timeout=2500`。复杂约束随 SQL 迁移校验，包含延迟外键的表重建应保留原约束。生产启动先运行迁移并检查外键，再开始监听和消费。短写事务用 `BEGIN IMMEDIATE`，模型、工具及文件 I/O 在事务外进行。[SQLite PRAGMA](https://sqlite.org/pragma.html) · [SQLite 事务](https://sqlite.org/lang_transaction.html)
- 创建轮次时，将用户消息、版本与配置快照、初始节点、队列状态和事件一并提交。重复请求按客户端消息 ID 和请求摘要识别，首次提交及重放返回同一轮次、消息 ID。
- 接收回答的事务先查会话的客户端消息 ID，再验证等待状态、问题 ID、答案类型及状态版本。写入答案后清空待答指针、增加状态版本、回队并追加事件。同一请求重放返回原响应，已处理问题收到另一条新回答时返回 `QUESTION_CLOSED`。
- 全局一个消费者按创建时间与 ID 领取队列项，将 `queued` 原子改为 `running` 并写入 `claim_token`。Engine 在决策、取消和完成时校验令牌、状态及预期版本。批准动作与 Task、Run、分配消息和状态事件一并提交。开始调用和提交结果各有状态门槛。
- 启动恢复按轮次事务处理 `running` 记录。在同一事务中使旧令牌失效、递增状态版本、更新中断尝试及节点、补记事件并回队。未开始的 `pending` Run 用原 ID 接续，已到 `running` 的 Run 和 Task 标记 `failed`，失败原因记为 `INTERRUPTED`。后续重试由 Orchestrator 提出并消耗预算。已提交的有效上游结果与 `waiting_input` 保留，迟到结果无法提交。
- 产物先在本机目录暂存，校验路径、大小与哈希后，用生成的 ID 命名，在同一文件系统内原子移动到 `artifacts`。只有 Engine 的成功结果事务提交元数据，记录才可查询或下载。崩溃前移动成功但缺少数据库引用的文件，在启动恢复后由存储层清理，现存产物行引用的历史字节继续保留。
- 落库事件与状态在同一事务提交。内存通知唤醒订阅者，回放以 SQLite 游标为准。模型草稿增量仅驻留连接，提交后的消息和终态可在重启后读取。

队列的范围为一个 Fastify 进程及其消费者。配置阶段本地探针已在 `better-sqlite3@13.2.0` 上核对 SQLite 3.54.1、延迟外键的事务提交与回滚，以及关闭重开后读取持久状态。
