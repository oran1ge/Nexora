# Nexora v0.1 API 设计

## 通用约定

HTTP API 的前缀为 `/api/v1`。除文件下载和 SSE 外使用 JSON。浏览器统一访问 Web 同源路径，Vite 开发代理转发至 Fastify。API 使用 Zod 校验路径、查询参数及请求体，拒绝多余字段。服务端校验资源的组和会话范围。默认使用回环地址，写请求接受同源浏览器来源。

列表响应采用 `{ items, nextCursor }`，按资源约定的稳定排序分页，`nextCursor: null` 表示结束。同步创建返回 `201`，受理任务、回答或活动轮次取消返回 `202`，归档和成员移除成功返回 `204`。

错误响应包含代码、用户可读消息和请求 ID。

```json
{
  "error": {
    "code": "TURN_ACTIVE",
    "message": "这个会话已有一个活动轮次。",
    "requestId": "req-42"
  }
}
```

| HTTP | 典型错误 |
| --- | --- |
| 400 | `VALIDATION_ERROR`、`INVALID_CURSOR` |
| 404 | `NOT_FOUND`，适用于不存在或归属不匹配的资源 |
| 409 | `TURN_ACTIVE`、`QUESTION_CLOSED`、`IDEMPOTENCY_CONFLICT`、`WORKFLOW_VERSION_CONFLICT`、`RESOURCE_IN_USE` |
| 410 | `ARTIFACT_DELETED`，删除记录只有元数据 |
| 422 | `WORKFLOW_INVALID`、`CAPABILITY_NOT_ALLOWED` |
| 503 | `MODEL_NOT_CONFIGURED` 或暂不可用的基础设施 |

异步执行错误写入已受理轮次的状态和事件。API 错误、消息和事件均只传输白名单字段。

## 配置与导航

表中路径省略 `/api/v1`。

| 方法及路径 | 请求与结果 |
| --- | --- |
| `GET /health` | 返回 `{ "status": "ok" }`，用于进程连通性验证。 |
| `GET /roles`、`GET /roles/:roleId` | 列表及模板详情。 |
| `POST /roles`、`PATCH /roles/:roleId` | 写入名称、描述、System Prompt、模型、Runtime 配置与工具权限。模型凭证由服务端解析。 |
| `DELETE /roles/:roleId` | 无启用成员引用时归档角色模板。 |
| `GET /groups`、`GET /groups/:groupId` | 列表及详情。组详情包含 `orchestratorId`、策略、默认工作流版本与成员。 |
| `POST /groups` | 提交名称、描述和有序 `members`（每项为 `{ memberKey, roleId }`），可指定组策略和 Orchestrator 模型。事务内自动生成 Orchestrator 和初始串行默认工作流。 |
| `PATCH /groups/:groupId`、`DELETE /groups/:groupId` | 更新可编辑组配置或归档。归档时检查是否有活动轮次。 |
| `POST /groups/:groupId/members`、`PATCH /groups/:groupId/members/:memberId` | 添加模板成员或更新启用状态与权限限制。 |
| `DELETE /groups/:groupId/members/:memberId` | 停用成员并保留引用。当前默认版本仍引用时返回冲突。 |
| `GET /groups/:groupId/workflows`、`GET /groups/:groupId/workflows/:versionId` | 查版本列表或一个已发布版本。 |
| `POST /groups/:groupId/workflows` | 发布 `workflowKey, name, nodes, edges, reworkRules, successConditions`。更新工作流时提供 `baseVersionId`，版本落后返回冲突。 |
| `PUT /groups/:groupId/default-workflow` | 提交 `{ workflowVersionId }`，设为该组默认版本。 |

## 会话、执行及产物

会话操作均带组前缀。下表的 `/sessions/:sessionId` 展开为 `/groups/:groupId/sessions/:sessionId`。

| 方法及路径 | 请求与结果 |
| --- | --- |
| `GET /groups/:groupId/sessions`、`POST /groups/:groupId/sessions` | 会话列表及新建。创建接受可选 `title`。 |
| `GET /sessions/:sessionId` | 会话快照、活动或最新轮次摘要、成员状态和 `lastEventId`，在同一读事务生成。等待输入时提供 `pendingQuestion`（`{ questionId, question, inputType }`）。 |
| `GET /sessions/:sessionId/messages` | 按会话读取 `public` 对话，支持按轮次筛选。 |
| `POST /sessions/:sessionId/messages` | `{ clientMessageId, content, artifactIds? }`。新建轮次并返回 `{ turnId, messageId }`。仅接纳已发布的同组产物引用。 |
| `GET /groups/:groupId/turns`、`GET /sessions/:sessionId/turns/:turnId` | 查询组内执行历史或指定轮次的快照、版本、节点状态与有效结果。 |
| `POST /sessions/:sessionId/turns/:turnId/answers` | `{ clientMessageId, questionId, answer }`。文本答案用 `{ type: "text", text }`，确认用 `{ type: "confirmation", confirmed }`。返回原轮次及新消息 ID。 |
| `POST /sessions/:sessionId/turns/:turnId/cancel` | 取消活动轮次。重复取消同一已取消轮次返回当前终态，其他终态返回冲突。 |
| `GET /sessions/:sessionId/runs`、`GET /sessions/:sessionId/runs/:runId` | 分页查尝试列表及详情。详情包含受控输入、状态、工具与日志事件、输出和产物引用。 |
| `GET /sessions/:sessionId/artifacts` | 产物元数据，可按 `turnId` 筛选。每项包含 `changeKind`、逻辑路径、生成 Run。修改和删除项包含 `baseArtifactId` 与 `baseSessionId`，供查看先前版本。 |
| `GET /sessions/:sessionId/artifacts/:artifactId/content` | 按 ID 和会话返回受控内容，附件下载设置 `Content-Disposition` 与 `X-Content-Type-Options: nosniff`。 |
| `GET /sessions/:sessionId/events?after=0` | 订阅该会话的 SSE，支持回放后继续接收实时事件。 |

用户新任务和回答共用会话范围的 `clientMessageId`（UUID）。重放首先比较请求指纹（操作、目标和规范化请求体），相同返回原结果，变更返回冲突。如会话仍有活动轮次，新的任务请求返回 `TURN_ACTIVE`。回答和取消动作经 Engine 检查当前版本。

成员状态按所选轮次投影。没有适用节点或节点已跳过时为 `idle`。待分配节点或等待执行的 Run 为 `pending`，执行中为 `running`，结束后显示最近有效状态。成员对应多个节点时优先展示运行中，再展示待执行，其余取最近一次终态。进度显示已解决节点数和运行事件。

## SSE 与重连

客户端先读会话快照，接着加载消息和产物列表，再用快照的 `lastEventId` 作为 `after` 订阅。列表读取与回放重叠时按资源 ID 合并。打开连接前验证会话和游标。浏览器重连带来的 `Last-Event-ID` 优先于查询参数。空会话和首次全量回放使用 `0`。非零游标必须属于该会话。

先注册内存唤醒，再按 `execution_events.id` 从游标后查询已提交事件。订阅期间每次唤醒继续按游标读库。连接以 UTF-8、`text/event-stream`、禁缓存和禁代理缓冲方式输出，每 15 秒发送注释心跳。关闭连接时清理订阅，慢客户端重连后按游标补齐。[Fastify Reply](https://fastify.dev/docs/latest/Reference/Reply/) · [WHATWG SSE](https://html.spec.whatwg.org/multipage/server-sent-events.html)

```text
id: 42
event: run.status_changed
data: {"sessionId":"8f70bca8-3b14-4d84-a1b7-3fe8f25efd2e","turnId":"6b9410b1-1868-4883-b194-f2a39a667ec1","runId":"0013940d-b53a-4d29-ac31-d770a5acebca","payload":{"status":"running"}}

```

| 事件 | 主要载荷及处理 |
| --- | --- |
| `turn.status_changed`、`node.status_changed`、`run.status_changed` | 状态、相关节点或运行 ID、可展示错误。更新任务进度和成员状态。 |
| `decision.accepted`、`decision.rejected` | 动作或拒绝原因代码，附可展示的调度说明。 |
| `message.created` | 正式对话消息的 ID 和类型，刷新或按 ID 去重对话。 |
| `artifact.committed` | 产物 ID、类型、变化及逻辑路径。刷新下载列表。 |
| `tool.started`、`tool.finished`、`run.log` | 规范化工具名、调用 ID、摘要、日志级别和截断输出。 |
| `message.delta` | 实时模型文字的 `messageId` 与 `text`。仅为暂态预览，无 `id` 行。正式消息提交后替换预览，取消或断线清除预览。 |

持久事件以 SSE ID 按会话去重。对话和详情接口提供重新加载所需的完整正式记录。状态、消息和产物快照以已提交数据为准，浏览器可从重放中恢复漏掉的更新。
