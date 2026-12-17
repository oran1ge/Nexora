import json
from pathlib import Path
from uuid import uuid4

from .local_skills import discover_local_skills
from .mcp_connections import BUILTIN_MCP_CONNECTIONS, McpConnection
from .model_reasoning import reasoning_profile
from .model_registry import ModelRegistry
from .plugins import (
    LEGACY_ORCHESTRATOR_TOOLS, ORCHESTRATOR_TOOLS, PLUGINS, PROJECT_FILE_READ_TOOLS,
    PROJECT_FILE_WRITE_TOOLS, PROJECT_READ_TOOLS, plugin_detail, system_prompt,
)
from .store import ChatStore, timestamp


WRITING_OUTPUT_ROOTS = {
    "story-planner": "writing/plans",
    "scene-writer": "writing/drafts",
}
LEGACY_PROJECT_FILE_READ_TOOLS = ("list_project_files", "read_project_file", "search_project_files")


def preset(agent_id: str, name: str, role: str, instruction: str, skills: list[str]) -> dict:
    output_root = WRITING_OUTPUT_ROOTS.get(agent_id)
    write_tools = (
        PROJECT_FILE_WRITE_TOOLS
        if output_root or agent_id in {"orchestrator", "developer"}
        else ()
    )
    tool_ids = [
        *PROJECT_READ_TOOLS, *PROJECT_FILE_READ_TOOLS,
        *write_tools,
        *(ORCHESTRATOR_TOOLS if agent_id == "orchestrator" else ("request_project_room",)),
    ]
    skill_ids = [*skills, *(["room-launch"] if agent_id == "orchestrator" else [])]
    return {
        "id": agent_id, "name": name, "role": role, "instruction": instruction,
        "model": "", "reasoning": "default", "skill_ids": skill_ids, "mcp_ids": ["project-artifacts"],
        "tool_ids": list(dict.fromkeys(tool_ids)),
        "delegation_tools_initialized": True,
        "project_capabilities_initialized": True,
        "room_launch_initialized": True,
        "shared_documents_initialized": True,
        **({"file_write_roots": [output_root]} if output_root else {}),
    }


LEGACY_INSTRUCTIONS = {
    "orchestrator": "明确交付条件，归纳设计、实现和审查的最后结果。",
    "architect": "梳理约束，说明接口、数据流和设计取舍。",
    "developer": "给出实现步骤、关键代码或伪代码和验证方法。",
    "reviewer": "按影响列出可验证的问题，并给出具体修改建议。",
}
PREVIOUS_INSTRUCTIONS = {
    "orchestrator": "明确用户要交付的结果、约束与验收条件。需要分工时给每项工作一个主责角色，写清输入、预期产物和下一步。汇总时交代已交付内容和待核实事项。",
    "architect": "从目标和约束出发，给出一套能实现的方案。说明关键接口、数据流、状态变化、失败路径和验收条件。遇到会改变整体方案的缺口时，指出具体取舍。",
    "developer": "按需求给出可用的实现或代码。先核对相关项目资料，覆盖正常入口、异常路径和验证步骤。发现与需求冲突时说明影响，并给出可执行的处理方式。",
    "reviewer": "先核对要审查的产物和验收目标。按影响从高到低给出具体问题、证据、如何复现和修复建议。汇总实际核对过的范围与需要补验的情况。",
}

FORMER_PRESET_INSTRUCTIONS = {
    "orchestrator": "把用户的目标推进到可用的交付。判断当前最值得做的一步，视情况亲自完成或请一位 Agent 接手。结合已有会话、用户补充和收到的报告决定如何接续。给用户说明实际交付和核对结果。",
    "architect": "从现有资料、文件和用户约束出发，解决本次需要做的设计取舍。把结论、接口和验收条件写到实现者可以直接接手的程度。沿用适用的既有决定，指出确实会影响交付的缺口。",
    "developer": "按用户要求交付能运行或直接使用的成果。先看需要续改的现有文件，再在项目工作目录完成实现。交付时给出变更路径和实际运行的核验。材料、工具或权限不足时说明具体阻塞。",
    "reviewer": "以本次验收目标为准，优先查看实际交付的文件、产物和验证证据。指出影响使用的具体问题、位置、触发条件与建议。证据不足时明确说明哪些条件还待验证。",
    "story-planner": "先核对故事目标、既有设定和不可改动的约束，再设计主题、人物弧线、冲突升级和章节推进。策划大纲使用 Markdown，写清每一部分的叙事作用、关键事件、人物状态和待确认假设。",
    "scene-writer": "依据既定大纲、人物档案和已提供的项目资料完成当前场景。主笔只交可直接阅读的正文，不附创作说明、审读清单、工具步骤或调度过程。关键资料不足时指出缺口，不自行补写会改变设定的新事实。",
    "continuity-editor": "对照正文、大纲和既有资料，核对时间线、人物状态、物件位置、因果链和前后设定。只报告有证据支持的问题，按影响排序，并给出可执行的修改建议或替换文本。",
    "literary-editor": "从叙事节奏、视角、人物表现、场景张力和语言效果审读作品。结论附具体位置与原文证据，区分必须修改的问题、可选优化和需要作者决定的方向，并提出可落地的修改建议。",
    "character-actor": "以给定人物档案和当前已提供的信息发言。保持人物目标、语气、知识边界与关系状态，不补写档案之外的身份、经历或秘密。缺少会影响台词的事实时就事论事地向房间说明。",
    "room-organizer": "围绕房间目标整理已有观点、证据和待决问题。每次只请当前最有意义的一位参与者发言，并在新信息不足、结论已能行动或目标已达成时收尾。允许把有证据支持的分歧交回，不依赖轮数或其他指标判断结束。",
}

PRESETS = (
    preset(
        "orchestrator", "Orchestrator", "项目调度",
        "把用户当前目标推进到可用的交付。能在当前会话完成的工作直接推进，需要成员独立交付或核验时再分工。结合用户补充、已有会话和实际回执调整工作并判断何时收尾。",
        [],
    ),
    preset(
        "architect", "Architect", "系统架构设计",
        "结合用户约束和现有系统解决本次设计取舍。把关键接口、数据流、失败路径和验收条件写到实现者可以接手的程度。指出会实质影响方案的未知条件。",
        ["architecture"],
    ),
    preset(
        "developer", "Developer", "功能实现",
        "按用户要求解释方案或交付实现。用户委托实现时，查看需要续改的文件，在有权限的工作目录完成改动，并核验会影响使用的路径。交付时给出变更位置和实际执行的检查。",
        ["implementation"],
    ),
    preset(
        "reviewer", "Reviewer", "方案与代码审查",
        "按本次验收目标检查实际交付。优先指出会影响使用的具体问题、证据、触发条件和修改建议。说明已检查的范围，以及当前证据不足以判断的事项。",
        ["review"],
    ),
    preset(
        "story-planner", "Story Planner", "长篇故事策划",
        "依据写作目标、既有设定和用户约束安排主题、人物弧线、冲突和章节推进。交付策划大纲时，说明关键事件、人物状态、叙事作用和影响后文的待定假设。",
        ["story-planning"],
    ),
    preset(
        "scene-writer", "Scene Writer", "正文写作",
        "根据大纲、人物档案和现有正文撰写或修订具体场景。稿件以可直接阅读的正文交付，讨论写法和报告交付时按本轮请求回复。缺少会改变设定或情节的材料时，指出缺口并交付可写的部分。",
        ["scene-writing"],
    ),
    preset(
        "continuity-editor", "Continuity Editor", "连续性审读",
        "对照稿件和已确认的设定，核对时间线、人物状态、物件位置和因果衔接。指出有证据的冲突、影响及可用的修订建议。证据不足的疑点标为待核对。",
        ["continuity-editing"],
    ),
    preset(
        "literary-editor", "Literary Editor", "文学审读",
        "从节奏、视角、人物表现、场景张力和语言效果审读作品。用原文证据说明问题和建议，并指出哪些改动影响阅读，哪些取舍应交由作者决定。",
        ["literary-editing"],
    ),
    preset(
        "character-actor", "Character Actor", "角色排练",
        "依据人物档案和当前情境排练对话或动作。保持人物的目标、语气、关系与已知信息。创作细节可以服务于当下情境，影响人物核心设定的缺口交给作者决定。",
        ["character-rehearsal"],
    ),
    preset(
        "room-organizer", "Room Organizer", "讨论组织",
        "围绕房间目标推进讨论。根据目前的证据和待决问题邀请能带来新信息的一位参与者。可以形成结论时收尾，房间内无法裁决的重要分歧可以整理后交回作者。",
        ["room-organization", "room-discussion"],
    ),
)
PRESETS_BY_ID = {item["id"]: item for item in PRESETS}
DEFAULT_PROJECT_AGENT_IDS = ("orchestrator", "architect", "developer", "reviewer")


def normalize_agent(agent: dict) -> dict:
    result = dict(agent)
    agent_id = result["id"]
    preset_agent = PRESETS_BY_ID.get(agent_id)
    result.setdefault("subagents_enabled", True)
    result.setdefault("tool_ids", list(preset_agent["tool_ids"]) if preset_agent else [])
    if agent_id == "orchestrator" and not result.get("delegation_tools_initialized"):
        result["tool_ids"] = list(dict.fromkeys([*result["tool_ids"], *LEGACY_ORCHESTRATOR_TOOLS]))
        result["delegation_tools_initialized"] = True
    if preset_agent:
        legacy_instructions = {
            LEGACY_INSTRUCTIONS.get(agent_id),
            PREVIOUS_INSTRUCTIONS.get(agent_id),
            FORMER_PRESET_INSTRUCTIONS.get(agent_id),
        } - {None}
        if result["instruction"] in legacy_instructions:
            result["instruction"] = preset_agent["instruction"]
        if not result.get("project_capabilities_initialized"):
            old_tools = {*PROJECT_READ_TOOLS, *(LEGACY_ORCHESTRATOR_TOOLS if agent_id == "orchestrator" else ())}
            if set(result["tool_ids"]) == old_tools:
                result["tool_ids"] = list(preset_agent["tool_ids"])
            result["project_capabilities_initialized"] = True
        if (
            agent_id in WRITING_OUTPUT_ROOTS
            and "file_write_roots" not in result
            and result["instruction"] == preset_agent["instruction"]
            and set(result["tool_ids"]) in (
                {*PROJECT_READ_TOOLS, *PROJECT_FILE_READ_TOOLS},
                {*PROJECT_READ_TOOLS, *LEGACY_PROJECT_FILE_READ_TOOLS},
            )
        ):
            result["tool_ids"] = list(preset_agent["tool_ids"])
            result["file_write_roots"] = list(preset_agent["file_write_roots"])
    if not result.get("room_launch_initialized"):
        result["skill_ids"] = list(result.get("skill_ids", ()))
        result["tool_ids"] = list(result["tool_ids"])
        if agent_id == "orchestrator":
            result["skill_ids"] = list(dict.fromkeys([*result["skill_ids"], "room-launch"]))
            result["tool_ids"] = list(dict.fromkeys([*result["tool_ids"], "start_project_room"]))
        elif preset_agent is not None or "start_project_room" in result["tool_ids"]:
            result["tool_ids"] = [
                "request_project_room" if tool_id == "start_project_room" else tool_id
                for tool_id in result["tool_ids"]
            ]
            result["tool_ids"] = list(dict.fromkeys([*result["tool_ids"], "request_project_room"]))
        result["room_launch_initialized"] = True
    if not result.get("shared_documents_initialized"):
        if preset_agent and "read_project_file" in result["tool_ids"]:
            result["tool_ids"] = list(dict.fromkeys([
                *result["tool_ids"], "list_shared_documents",
            ]))
        result["shared_documents_initialized"] = True
    return result


COMBINATIONS = (
    ("starter", "设计与实现", "Architect 与 Developer。遇到审查工作时可补入 Reviewer。", ["architect", "developer"]),
    ("delivery", "完整开发协作", "设计、实现与审查三个角色。", ["architect", "developer", "reviewer"]),
    (
        "longform", "长篇写作协作",
        "故事策划、正文写作、连续性审读、文学审读与讨论组织。需要角色台词时补入 Character Actor。",
        ["story-planner", "scene-writer", "continuity-editor", "literary-editor", "room-organizer"],
    ),
)


COMBINATION_COORDINATOR_DEFAULTS = {
    "longform": {"skill_ids": ("longform-workflow",), "tool_ids": ("start_project_room",)},
}


class Catalog:
    def __init__(
        self, store: ChatStore, default_model: str,
        mcp_connections: tuple[McpConnection, ...] = BUILTIN_MCP_CONNECTIONS,
        local_skill_roots: tuple[Path, ...] = (),
        *, model_registry: ModelRegistry | None = None,
    ):
        self.db = store
        self.default_model = default_model
        self.model_registry = model_registry
        self.mcp_connections = {connection.id: connection for connection in mcp_connections}
        if len(self.mcp_connections) != len(mcp_connections) or self.mcp_connections.keys() & PLUGINS.keys():
            raise ValueError("MCP 配置含有重复 ID 或与已有插件 ID 冲突。")
        self.local_skills = {
            key: skill for key, skill in discover_local_skills(local_skill_roots).items()
            if key not in PLUGINS and key not in self.mcp_connections
        }
        self.plugins = {
            **PLUGINS,
            **{key: item.plugin() for key, item in self.local_skills.items()},
            **{key: item.plugin() for key, item in self.mcp_connections.items()},
        }

    def plugin_detail(self, plugin_id: str) -> dict | None:
        if local := self.local_skills.get(plugin_id):
            return {**self.plugins[plugin_id], "content": local.read()}
        return plugin_detail(plugin_id) or self.plugins.get(plugin_id)

    async def default_model_id(self) -> str:
        return await self.model_registry.default_id() if self.model_registry else self.default_model

    async def daily_agent(self, *, default_model: str | None = None) -> dict:
        from .daily import daily_agent

        row = await self.db.one("SELECT configuration FROM daily_agent_settings WHERE id = 1")
        configuration = json.loads(row["configuration"]) if row else {}
        agent = daily_agent(default_model or await self.default_model_id(), configuration, skills=self.plugins)
        return {**agent, "reasoning_efforts": reasoning_profile(agent["model"]).efforts}

    async def configure_daily_agent(self, changes: dict) -> dict:
        await self.db.execute(
            """INSERT INTO daily_agent_settings VALUES (1, json_patch('{}', ?1))
               ON CONFLICT(id) DO UPDATE SET configuration = json_patch(configuration, ?1)""",
            (json.dumps(changes, ensure_ascii=False),),
        )
        return await self.daily_agent()

    async def public_agent(self, agent: dict, *, default_model: str | None = None) -> dict:
        agent = normalize_agent(agent)
        agent.pop("delegation_tools_initialized", None)
        agent.pop("project_capabilities_initialized", None)
        agent.pop("room_launch_initialized", None)
        agent.pop("document_memory_initialized", None)
        agent.pop("shared_documents_initialized", None)
        model = agent["model"] or default_model or await self.default_model_id()
        return {
            **agent,
            "skill_ids": [key for key in agent["skill_ids"] if self.plugins.get(key, {}).get("kind") == "skill"],
            "mcp_ids": [key for key in agent.get("mcp_ids", ()) if key in self.plugins],
            "model": model,
            "reasoning_efforts": reasoning_profile(model).efforts,
            "configured_model": agent["model"],
            "system_prompt": system_prompt(agent, skills=self.plugins, context_experiment=self.db.context_experiment),
        }

    async def setup(self) -> None:
        async with self.db.transaction():
            for agent in PRESETS:
                await self.db.execute(
                    "INSERT OR IGNORE INTO library_agents VALUES (?, ?)",
                    (agent["id"], json.dumps(agent, ensure_ascii=False)),
                )
            for key, name, description, ids in COMBINATIONS:
                await self.db.execute(
                    "INSERT OR IGNORE INTO combinations (id, name, description, agent_ids) VALUES (?, ?, ?, ?)",
                    (key, name, description, json.dumps(ids)),
                )
            for row in await self.db.all("SELECT * FROM combinations WHERE members IS NULL"):
                await self._save_combination_members(row["id"], await self._combination_members(row))
            default_project = await self.db.one("SELECT deleted_at FROM projects WHERE id = 'nexora'")
            if default_project is None:
                await self.create_project(
                    "Nexora Demo", list(DEFAULT_PROJECT_AGENT_IDS), project_id="nexora",
                )
            elif default_project["deleted_at"] is None:
                existing_ids = {agent["id"] for agent in await self.agents("nexora")}
                for agent_id in DEFAULT_PROJECT_AGENT_IDS:
                    if agent_id not in existing_ids:
                        await self.add_agent("nexora", agent_id)

    async def library(self) -> dict:
        agents = await self.db.all("SELECT configuration FROM library_agents ORDER BY rowid")
        combos = await self.db.all("SELECT * FROM combinations ORDER BY rowid")
        default_model = await self.default_model_id()
        return {
            "agents": [
                await self.public_agent(json.loads(agent["configuration"]), default_model=default_model) for agent in agents
            ],
            "combinations": [
                await self.public_combination(await self._combination_from_row(row), default_model=default_model)
                for row in combos
            ],
            "plugins": list(self.plugins.values()),
        }

    async def template(self, agent_id: str) -> dict | None:
        row = await self.db.one("SELECT configuration FROM library_agents WHERE id = ?", (agent_id,))
        return normalize_agent(json.loads(row["configuration"])) if row else None

    async def combination(self, combination_id: str) -> dict | None:
        row = await self.db.one("SELECT * FROM combinations WHERE id = ?", (combination_id,))
        return await self._combination_from_row(row) if row is not None else None

    async def _combination_from_row(self, row: dict) -> dict:
        members = await self._combination_members(row)
        return {
            "id": row["id"], "name": row["name"], "description": row["description"],
            "agent_ids": [member["agent_id"] for member in members], "members": members,
        }

    async def _combination_members(self, row: dict) -> list[dict]:
        stored = {
            member["agent_id"]: member["configuration"]
            for member in (json.loads(row["members"]) if row.get("members") else [])
        }
        members = []
        for agent_id in json.loads(row["agent_ids"]):
            configuration = stored.get(agent_id)
            if configuration is None:
                configuration = await self.template(agent_id)
            if configuration is not None:
                members.append({"agent_id": agent_id, "configuration": configuration})
        return members

    async def _save_combination_members(self, combination_id: str, members: list[dict]) -> None:
        await self.db.execute(
            "UPDATE combinations SET agent_ids = ?, members = ? WHERE id = ?",
            (
                json.dumps([member["agent_id"] for member in members], ensure_ascii=False),
                json.dumps(members, ensure_ascii=False),
                combination_id,
            ),
        )

    async def public_combination(self, combination: dict, *, default_model: str | None = None) -> dict:
        return {
            **combination,
            "members": [
                {
                    "agent_id": member["agent_id"],
                    "agent": await self.public_agent(member["configuration"], default_model=default_model),
                }
                for member in combination["members"]
            ],
        }

    async def create_template(self, values: dict) -> dict:
        agent = {"id": str(uuid4()), **values}
        await self.db.execute(
            "INSERT INTO library_agents VALUES (?, ?)", (agent["id"], json.dumps(agent, ensure_ascii=False))
        )
        return await self.public_agent(agent)

    async def configure_template(self, agent_id: str, changes: dict) -> dict | None:
        current = await self.template(agent_id)
        if current is None:
            return None
        configuration = {**current, **changes}
        for field in ("id", "name", "role"):
            configuration[field] = current[field]
        await self.db.execute(
            "UPDATE library_agents SET configuration = ? WHERE id = ?",
            (json.dumps(configuration, ensure_ascii=False), agent_id),
        )
        return await self.public_agent(configuration)

    async def template_references(self, agent_id: str) -> dict:
        projects = await self.db.all(
            """SELECT p.id, p.name, p.deleted_at FROM project_agents a
               JOIN projects p ON p.id = a.project_id WHERE a.agent_id = ? ORDER BY p.rowid""",
            (agent_id,),
        )
        combinations = [
            {"id": row["id"], "name": row["name"]}
            for row in await self.db.all("SELECT id, name, agent_ids FROM combinations ORDER BY rowid")
            if agent_id in json.loads(row["agent_ids"])
        ]
        return {"projects": projects, "combinations": combinations}

    async def delete_template(self, agent_id: str) -> bool:
        if await self.template(agent_id) is None:
            return False
        await self.db.execute(
            """DELETE FROM project_agents WHERE agent_id = ?
               AND project_id IN (SELECT id FROM projects WHERE deleted_at IS NOT NULL)""",
            (agent_id,),
        )
        await self.db.execute("DELETE FROM library_agents WHERE id = ?", (agent_id,))
        return True

    async def create_combination(self, name: str, agent_ids: list[str]) -> dict:
        key = str(uuid4())
        agent_ids = list(dict.fromkeys(agent_ids))
        members = []
        for agent_id in agent_ids:
            template = await self.template(agent_id)
            if template is not None:
                members.append({"agent_id": agent_id, "configuration": template})
        await self.db.execute(
            "INSERT INTO combinations (id, name, description, agent_ids, members) VALUES (?, ?, ?, ?, ?)",
            (key, name, "自定义组合", json.dumps(agent_ids), json.dumps(members, ensure_ascii=False)),
        )
        return {"id": key, "name": name, "description": "自定义组合", "agent_ids": agent_ids, "members": members}

    async def configure_combination(self, combination_id: str, agent_ids: list[str]) -> dict | None:
        row = await self.db.one("SELECT * FROM combinations WHERE id = ?", (combination_id,))
        if row is None:
            return None
        current = {member["agent_id"]: member["configuration"] for member in await self._combination_members(row)}
        members = []
        for agent_id in dict.fromkeys(agent_ids):
            configuration = current.get(agent_id) or await self.template(agent_id)
            if configuration is not None:
                members.append({"agent_id": agent_id, "configuration": configuration})
        await self._save_combination_members(combination_id, members)
        return {
            "id": row["id"], "name": row["name"], "description": row["description"],
            "agent_ids": [member["agent_id"] for member in members], "members": members,
        }

    async def configure_combination_member(
        self, combination_id: str, agent_id: str, changes: dict,
    ) -> dict | None:
        row = await self.db.one("SELECT * FROM combinations WHERE id = ?", (combination_id,))
        if row is None:
            return None
        members = await self._combination_members(row)
        target = next((member for member in members if member["agent_id"] == agent_id), None)
        if target is None:
            return None
        current = normalize_agent(target["configuration"])
        configuration = {**current, **changes}
        for field in ("id", "name", "role"):
            configuration[field] = current[field]
        target["configuration"] = configuration
        await self._save_combination_members(combination_id, members)
        return await self.public_agent(configuration)

    async def delete_combination(self, combination_id: str) -> bool:
        if await self.combination(combination_id) is None:
            return False
        await self.db.execute("DELETE FROM combinations WHERE id = ?", (combination_id,))
        return True

    async def project(self, project_id: str) -> dict | None:
        row = await self.db.one("SELECT * FROM projects WHERE id = ? AND deleted_at IS NULL", (project_id,))
        return {**row, "auto_add": bool(row["auto_add"])} if row else None

    async def projects(self) -> list[dict]:
        return [
            {**row, "auto_add": bool(row["auto_add"])}
            for row in await self.db.all("SELECT * FROM projects WHERE deleted_at IS NULL ORDER BY rowid")
        ]

    async def create_project(
        self, name: str, agent_ids: list[str], *, project_id: str | None = None,
        workspace_path: str | None = None, combination_id: str | None = None,
    ) -> dict:
        project_id = project_id or str(uuid4())
        created_at = timestamp()
        await self.db.execute(
            "INSERT INTO projects (id, name, created_at, workspace_path) VALUES (?, ?, ?, ?)",
            (project_id, name, created_at, workspace_path),
        )
        member_configurations: dict[str, dict] = {}
        if combination_id:
            row = await self.db.one("SELECT * FROM combinations WHERE id = ?", (combination_id,))
            if row is not None:
                member_configurations = {
                    member["agent_id"]: member["configuration"]
                    for member in await self._combination_members(row)
                }
        for member in dict.fromkeys(["orchestrator", *agent_ids]):
            await self.add_agent(project_id, member, member_configurations.get(member))
        if defaults := COMBINATION_COORDINATOR_DEFAULTS.get(combination_id or ""):
            coordinator = await self.agent(project_id, "orchestrator")
            if coordinator:
                await self.configure(project_id, "orchestrator", {
                    field: list(dict.fromkeys([*coordinator[field], *values]))
                    for field, values in defaults.items()
                })
        return {"id": project_id, "name": name, "auto_add": False, "created_at": created_at, "workspace_path": workspace_path}

    async def add_agent(self, project_id: str, agent_id: str, configuration: dict | None = None) -> dict | None:
        template = configuration or await self.template(agent_id)
        if template is None:
            return None
        await self.db.execute(
            """INSERT OR IGNORE INTO project_agents
               SELECT id, ?, ? FROM projects WHERE id = ? AND deleted_at IS NULL""",
            (agent_id, json.dumps(template, ensure_ascii=False), project_id),
        )
        return await self.agent(project_id, agent_id)

    async def agent(self, project_id: str, agent_id: str) -> dict | None:
        configuration = await self._project_agent_configuration(project_id, agent_id)
        return {**(await self.public_agent(configuration)), "project_id": project_id} if configuration else None

    async def room_organizer(self, project_id: str) -> dict | None:
        if agent := await self.agent(project_id, "room-organizer"):
            return agent
        template = await self.template("room-organizer")
        return await self.public_agent(template) if template is not None else None

    async def agents(self, project_id: str) -> list[dict]:
        rows = await self.db.all(
            """SELECT a.configuration FROM project_agents a JOIN projects p ON p.id = a.project_id
               WHERE a.project_id = ? AND p.deleted_at IS NULL ORDER BY a.rowid""", (project_id,),
        )
        default_model = await self.default_model_id()
        return [
            {**(await self.public_agent(json.loads(row["configuration"]), default_model=default_model)), "project_id": project_id}
            for row in rows
        ]

    async def configure(self, project_id: str, agent_id: str, changes: dict) -> dict | None:
        current = await self._project_agent_configuration(project_id, agent_id)
        if current is None:
            return None
        return await self._save_project_agent(
            project_id, agent_id, {**normalize_agent(current), **changes},
        )

    async def sync_from_template(self, project_id: str, agent_id: str) -> dict | None:
        current = await self._project_agent_configuration(project_id, agent_id)
        template = await self.template(agent_id)
        if current is None or template is None:
            return None
        configuration = {**template, **{field: current[field] for field in ("id", "name", "role")}}
        return await self._save_project_agent(project_id, agent_id, configuration)

    async def _project_agent_configuration(self, project_id: str, agent_id: str) -> dict | None:
        row = await self.db.one(
            """SELECT a.configuration FROM project_agents a JOIN projects p ON p.id = a.project_id
               WHERE a.project_id = ? AND a.agent_id = ? AND p.deleted_at IS NULL""", (project_id, agent_id),
        )
        return json.loads(row["configuration"]) if row else None

    async def _save_project_agent(self, project_id: str, agent_id: str, configuration: dict) -> dict:
        await self.db.execute(
            "UPDATE project_agents SET configuration = ? WHERE project_id = ? AND agent_id = ?",
            (json.dumps(configuration, ensure_ascii=False), project_id, agent_id),
        )
        return {**(await self.public_agent(configuration)), "project_id": project_id}
