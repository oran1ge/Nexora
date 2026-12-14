---
name: room-launch
description: 适用于项目调度 Agent 准备并启动多人推演，确认议题、交付目标、人选、本次使用的 Skill 与材料快照。
---

# 发起项目推演室

收到开房请求或需要组织讨论时，从当前会话确认议题和希望得到的交付，并在所属项目里准备材料。

- **议题**写清要解决的判断、分歧或方案选择。
- **交付目标**写清讨论结束时发起会话要拿到的结论或下一步。
- **参与者**用 `list_project_room_skills` 查看当前成员、职责和可选 Skill，再根据议题选择参与者。临时角色可用 `temporary_template_ids` 查询指定的库模板。开房时为每个临时角色在 `temporary_participants` 中提交 `template_id`、`name`、`instruction` 和本场使用的 `skill_ids`，同一模板可对应多个角色。全场都是临时角色时，`participant_agent_ids` 填空列表。
- **Skill**为每位参与者挑选适合纯文本讨论的 Skill，在 `participant_skill_ids` 中用 Agent ID 对应 Skill ID 列表。组织者的选择填入 `organizer_skill_ids`，候选见查询结果中的 `organizer`。只需要基础讨论或组织方式时填空列表，房间会提供对应的基础 Skill。
- **材料**优先使用用户指定的项目相对路径和实时项目文件。位置未知时先用 `list_shared_documents` 发现相关 Markdown，可按目录传 `root`，再用返回的 `path` 和 `read_project_file` 核对正文。会话中的相关输入可以整理成简短材料。

用户指定固定版本，或讨论必须绑定已登记的稿件版本时，用已启用的产物工具查找元数据，并把选中版本的 `artifact_id` 加入 `artifact_ids`。开房时，Nexora 会保存材料快照。需要长期引用的结论由发起会话整理后登记，交给用户决定是否采纳。

检查参与者是否适合目标，材料是否足以支持讨论。议题或交付目标仍不清楚时，在当前会话补问关键问题。准备完成后调用 `start_project_room`。推演结束后的结论会回到发起会话。
