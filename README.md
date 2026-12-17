# Nexora

Nexora 是一个以 Agent 为中心的协作工作台。React 工作区和 FastAPI 同源运行，Deep Agents 通过配置的模型网关执行，SQLite 保存项目、智能体、会话、排队状态、交接和产物。

后端代码位于 `nexora/`，前端位于 `web/`，测试位于 `tests/`。数据初始化脚本、部署脚本和设计文档分别位于 `scripts/`、`deploy/` 和 `docs/design/`。

## 启动

macOS 上双击项目根目录的 [start.command](start.command)，或在项目根目录的终端运行：

~~~sh
./start.command
~~~

脚本使用 uv 准备 Python 依赖，安装所需前端依赖，构建页面并在 8765 端口启动服务。打开终端显示的工作区地址即可。若需要更换端口，用 `NEXORA_PORT=8768 ./start.command`。同时运行多个实例时，每个实例使用自己的 SQLite 文件。

也可以在项目根目录手动启动。需要 Python 3.12、uv 和满足 Vite 要求的 Node.js。

~~~sh
uv sync --locked
npm --prefix web ci
npm --prefix web run build
uv run --locked uvicorn nexora.app:app --host 127.0.0.1 --port 8765 --timeout-graceful-shutdown 5
~~~

打开 [Nexora 工作台](http://127.0.0.1:8765/) 或 [FastAPI 接口文档](http://127.0.0.1:8765/docs)。服务启动时不带任何模型网关，也没有默认模型，需要在「设置 → 模型配置」里添加提供商和模型。也可以复制 `.env.example` 为 `.env`，用 `NEXORA_BASE_URL`、`NEXORA_MODEL` 和 `NEXORA_API_KEY` 预置一个环境网关。

本地数据库默认为 .data/nexora.sqlite3。会话、项目和追加成员在重启后保留。发布构建的前端文件位于 web/dist，由同一个 FastAPI 服务提供。服务器使用一个进程，以保持会话执行顺序和调度锁一致。部署到其它机器时，为数据库文件配置持久目录，并使用该机器可访问的模型网关。

## 演示：工作板任务筛选

1. 在项目根目录运行 `uv run --locked python scripts/seed_workboard_demo.py`。脚本可重复执行，只重置固定的 `workboard-demo` 演示项目；用 `--database /tmp/nexora-demo.sqlite3` 可写入其它 SQLite 文件。
2. 启动服务，侧栏选择项目「工作板筛选演示」→ 会话「工作板演示：跨端发布」→ 工作板「协作」。
3. 筛选栏应显示 `全部 5 / 待处理 1 / 进行中 1 / 受阻 1 / 已完成 1 / 已取消 1`。
4. 点「受阻」只剩「修复构建阻塞：依赖版本冲突」；点「查看交接记录」打开「协作详情」，可看到失败原因与来源/目标会话。

建议用 `--database /tmp/nexora-demo.sqlite3` 把演示数据写入独立演示库，避免污染日常数据。脚本会对目标库执行与启动服务相同的初始化（建表、迁移与默认项目）。

## 模型配置

左下角的「设置 → 模型配置」可以添加兼容 OpenAI Chat Completions 的提供商、注册模型并选择工作区默认模型。模型可指定使用 `max_tokens` 或 `max_completion_tokens`。提供商的 API Key 可留空，更改 API 根地址时可同时填写新密钥。配置由服务端保存在主数据库同目录的 `.nexora-<数据库文件名>-models`，随工作区迁移时一并复制。文件限服务账号访问，启用「本机 Bash」的命令以同一账号执行。

点击提供商旁的「返回模型列表」，会通过该服务商的 `/models` 接口获取全部分页并导入模型。重复点击不会覆盖已有模型参数，也不会改变工作区默认模型。

日常助手和留空模型 ID 的智能体使用工作区默认模型。没有设置默认模型时，发起对话会提示先配置模型。智能体单独填写的输出上限、超时和思考选项优先于模型设置，实际输出上限以提供商为准。

## 演示协作

1. 在项目会话里选「发起协作」并发送目标，例如「做一个能打开的个人博客，保存到项目工作目录」。
2. 问题交给项目的调度 Agent。它可以直接完成，也可以选一位 Agent 和具体会话派发任务。
3. 派发记录和报告回到调度会话。接手会话里的任务消息带有来源，可打开对应会话。涉及新增成员时，可在「工作板 → 协作」处理确认。
4. 接着在调度会话补充需求。修改某份已有交付时，调度 Agent 可以沿回执继续使用原会话。文件和验证证据可随报告查看。

普通对话和交接共用同一 Session 的 SQLite 队列。会话执行中，用户可以选择「排队」或「插队」。Enter 默认排队，「插队」会打断当前执行并优先处理新消息。聊天用 SSE 展示等待、模型提供的思考片段、实际工具活动和逐段生成的正文。完整回复、过程与耗时在执行成功后写入 SQLite。DeepSeek V4 默认使用低强度思考，思考详情在回复里按需展开。

新建项目时可以选择本地工作文件夹，或直接填写绝对路径。已有项目可从右侧项目视图的文件夹按钮修改，保存后下一次执行使用新目录。留空会使用 Nexora 的默认工作目录。

项目会话和日常对话都可从标题旁删除。删除会结束该会话的待处理工作并将它从列表移除。交接记录会标记「已删除」，已保存的报告、产物和本地文件保留。

项目树每个项目行都可打开删除确认。删除会结束项目内的执行和协作，并将项目及其会话从列表移除。本地工作文件夹和已保存的记录保留。

## 长篇写作协作

创建项目时，在「现成组合」选择「长篇写作协作」，再在项目里与调度 Agent 开始对话。组合带入故事策划、主笔、审读者和房间组织者。大纲、候选稿和定稿都使用项目工作目录里的 Markdown 文件，并通过普通项目会话、待办和交接推进。

旧版写作页面中的作品设定、大纲和各版稿件，可从对应项目的「工作板 → 概览 → 旧稿归档」下载。 [设计说明](docs/design/LONGFORM_WORKFLOW.md)

## 推演室

在所属项目的会话里告诉调度 Agent 要讨论什么。调度 Agent 先读取「发起项目推演」Skill，再根据任务确定参与者和所需材料并调用工具。普通项目成员可以向同项目的调度 Agent 提出推演请求。

从聊天中的房间链接进入推演会话。主聊天区显示公开发言，组织者在侧栏安排轮次并接受用户指导。推演可以暂停和恢复，完成后结论回到发起会话。旧版未关联会话的房间会在所属项目的「推演记录」会话显示链接。

开房材料可包含项目产物和经权限校验的文件快照。Git 工作区的文件快照可以附带基线和差异。房间使用文本模型调用，组织模型可在项目的 Room Organizer 配置中调整。

## 项目文档记忆（DBAM）

### 发现共享文档

将可复用的项目资料保存为 Markdown，用 `---` 包住文件开头的 YAML，再写正文。YAML 字段由 Agent 按任务填写。`list_shared_documents(root=".")` 按广度优先顺序扫描可读目录，返回项目相对路径和原始 YAML。可以用 `root` 缩小范围，再按返回路径调用 `read_project_file` 读取正文。

文件工具成功写入或编辑普通 Markdown 后，本轮对同一路径最多做一次内部自查，由 Agent 决定是否补充 YAML。

### 引用固定版本

需要固定版本快照时，可在「项目文件」打开 Markdown，在「版本与审核」里登记该文件。也可以为 Agent 显式启用 `register_project_document`。源文件保存在项目设置中选定的工作目录。使用默认工作目录时，各项目的源文件位于数据库旁的 `workspaces/` 下。登记后的快照、元数据和审核记录保存在 SQLite 中，默认是 `.data/nexora.sqlite3`，可通过 `NEXORA_DATABASE` 指定。

登记格式示例

```markdown
---
id: river-canon
type: story_canon
title: 渡船与河道设定
summary: 说明渡船班次、航线和停航条件。
version: 1
scope: [世界设定]
tags: [渡船, 连续性]
---
# 渡船与河道设定

入夜后只有一班渡船。
```

用 `list_project_artifacts` 的文档模式发现已登记版本，再用 `read_project_artifact` 按 `artifact_id` 读取快照。该 ID 可用于 Handoff 和推演室材料。修改后递增 `version` 并登记新版本，旧引用仍指向原快照。

登记后版本从「草稿」「未验证」开始。「版本与审核」记录用户的采纳决定、验证结果和理由。`dependencies` 可保存 `river-canon@1` 这样的版本引用。只填文档 ID 时，Nexora 在登记时绑定其当前已采纳版本。依赖有更新时，目录将相关文档标为待复核。

## 插件库与项目配置

在「插件库」浏览 Tools、Skills 和 MCP。在「工作板 → 智能体」打开成员详情，为当前项目实例选择能力。保存后从下一次执行起生效。也可在左侧「智能体」里修改库内模板，实例加入项目时复制该模板的初始配置。

在左侧「智能体」打开 Nexora 助手，编辑日常会话的工作方式、模型、思考设置和已启用的 Skills。保存后，已有日常会话的下一轮执行也会读取工作区配置。助手默认启用「配置 Agent」，在设计或调整智能体时可以读取提示词、能力选择和草稿交付指南。 [Agent 交互与配置](docs/design/AGENT_INTERACTION.md)

在项目 Agent 的「当前配置」中选择「同步最新模板」，可将该实例的角色指令、模型与能力配置更新为库内版本。同步会覆盖此实例的配置修改，并从下一次执行起生效。原会话可接着使用。

「查询项目交接」可按协作 ID 查看任务、状态和结果产物。「读取项目产物」支持用 `offset` 和 `limit` 分段读取长报告。

在插件库可以预览各 Skill 的适用场景与正文。内置描述来自各自 `SKILL.md` 的页头，启用后由 Agent 根据本轮任务按需加载正文。内置 Skills 与第三方许可证放在 `nexora/skills` 下。第三方条目包括固定版本的 [前端设计](https://github.com/anthropics/skills/blob/e4bb5d960d87126ff3b3a8af1a104b7db67560ba/skills/frontend-design/SKILL.md) 和 [交付前核验](https://github.com/obra/superpowers/blob/22f0b463e7a5e579904dd6211a520321035526f7/skills/verification-before-completion/SKILL.md)。

启动时会从项目目录和用户目录下的 `.agent/skills`、`.agents/skills` 查找本机 Skills。插件库会标记来源，并使用 `local-目录名` 作为 ID。Agent 启用后可以用 `read_agent_skill` 读取正文，并按相对路径读取同目录的文本参考。Skill 对外部工具的依赖由 Agent 实际配置决定。通过 `NEXORA_SKILL_DIRS` 可指定其他扫描目录，多个目录用系统路径分隔符连接。

### MCP

插件库提供 [OpenAI 开发者文档](https://developers.openai.com/learn/docs-mcp)、[Cloudflare Agents 文档](https://developers.cloudflare.com/agents/model-context-protocol/cloudflare/servers-for-cloudflare/) 和 [Context7](https://context7.com/docs/resources/all-clients)。各服务由 Agent 配置单独启用。模型用 `list_mcp_tools` 查找已启用服务和工具，再用 `call_mcp_tool` 提交本次调用的参数。原「项目产物」条目保留历史配置，产物查询由本地项目工具提供。

也可以在 `.env` 中设置 `NEXORA_MCP_CONFIG=mcp.json`，在 `mcp.json` 中加入自己的 Streamable HTTP 服务，重启后即可在插件库和 Agent 配置中看到。例如，本机服务监听 `127.0.0.1:8001/mcp` 时可以这样登记。

~~~json
[
  {
    "id": "team-docs",
    "name": "团队文档",
    "description": "查询团队维护的文档。",
    "url": "http://127.0.0.1:8001/mcp"
  }
]
~~~

服务需要 Bearer 凭据时，添加 `bearer_token_env` 指定环境变量名，并在启动前导出该变量。插件库展示连接名称、简介和可选来源链接，请求由后端发出。

## 调度 Agent 和本机工具

普通对话和「发起协作」共用调度工具。调度 Agent 向正在执行的角色会话派发新指令时，中断当前执行并优先处理新委派。任务完成、失败或被打断后，回执送回原调度会话。角色执行委派时，可以点「暂停委派」，在同一会话发送调整要求，再点「继续委派」接续原任务。调度 Agent 在暂停期间继续等待该项回执。

成员的最终回复是回执正文。成员写入文件时，在回复中附上实际路径，调度 Agent 根据需要读取和核对。

多步工作可以在 Orchestrator 会话中建立待办。「工作板 → 协作」显示所选会话的计划状态，展开每项可以打开实际接手的会话。同一待办可以多次派到同一 Agent 的不同会话。待办、派发和报告保存在 SQLite 中。

### 会话引用与反思

Orchestrator 根据前一份回执和下一项任务决定是否附带来源会话。在派发工具的 `reference_session_id` 中提供来源 Session ID 后，系统固定该会话最近两轮已归档的对话。接手会话直接展示公开消息、阶段说明、回复和反思的原文。每次工具调用显示工具名、关键参数和可展开的历史结果。

角色 Agent 通过 `read_session_tool_result` 按结果 ID 读取归档正文，也可用 `offset`、`limit` 读取片段。单次跨会话读取的返回超过 8,000 字符时，读取者做一次简短反思，在自己的聊天中显示为独立消息。此后交接如果引用到这轮对话，接手者也会看到这条反思。在界面中展开工具结果直接读取归档。

Orchestrator 在当前调度对话中复核角色和引用，派发时可通过 `dispatch_reflection` 记录一句复核结论。可以用「发起协作」让 Developer 先核对项目文件，再将 Developer 的会话作为参考交给 Reviewer 执行独立审查。

对照实验可通过 `NEXORA_CONTEXT_EXPERIMENT` 选择 A–E，默认 E。A 使用现有 Handoff，B 加入会话引用，C 加入历史工具读取反思，D 加入派发复核，E 让接手方通过引用继承公开反思。每组使用独立数据库并从网关归集该任务的所有模型请求用量，其中包括长结果读取触发的独立反思请求。

在「智能体」详情可以查看库内默认提示词与当前项目生效提示词。对已经加入项目的智能体，使用「编辑项目配置」可调整实例提示词和工具。

项目文件工具可直接列目录、搜索内容、分页读文件、写入或局部编辑。内置角色默认可读，Orchestrator 和 Developer 默认也可写。已有自定义配置可在 Agent 详情调整。工具路径相对于项目选中的工作文件夹。默认工作目录位于 SQLite 文件所在目录的 `workspaces` 下。

「本机 Bash」可在资料库 Agent 模板和项目 Agent 实例中单独启用，执行以项目实例配置为准。每次调用都在当前项目工作目录启动全新的前台 `bash -c`，支持复合命令、多行脚本、安装、构建和测试。每次调用独立管理工作目录和环境变量。标准输入已关闭。标准输出和标准错误各保留最后 64,000 字节，超出时提示截断。命令退出后返回输出与退出码。

`execute` 的 `timeout` 以秒计，默认 120 秒，单次调用最大 600 秒。超时会触发进程组清理，并返回退出码 124。部署时可用 `NEXORA_BASH_PATH` 和 `NEXORA_BASH_LOCALE` 指定子进程的 `PATH` 和语言环境。命令在 Nexora 服务账号的权限下前台运行。

## 开发与验证

~~~sh
npm --prefix web run dev
uv run --locked pytest -q
~~~

Vite 开发页面会将 API 请求代理到 8765 端口。自动化测试使用可控的 HTTP 网关与独立数据库，覆盖失败恢复、会话隔离和协作路由。

## 华为云 ECS 演示

在 Ubuntu 24.04 专用演示实例中运行 `sudo bash deploy/ecs-demo.sh`。脚本使用仓库中的前端构建产物，安装后端依赖并在首次部署时写入五条示例任务。服务监听 0.0.0.0 的 8765 端口。运行 `sudo bash deploy/verify-ecs-demo.sh` 检查页面、待办数据和交接记录。
