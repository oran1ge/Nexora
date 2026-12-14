from langchain_core.utils.function_calling import convert_to_openai_tool

from nexora_demo.library_drafts import build_library_tools
from nexora_demo.mcp_connections import BUILTIN_MCP_CONNECTIONS, build_mcp_tools
from nexora_demo.plugins import PROJECT_TOOLS
from nexora_demo.project_tools import build_project_tools


def _schemas(tools):
    functions = [convert_to_openai_tool(tool)["function"] for tool in tools]
    return {function["name"]: function for function in functions}


def test_project_tool_schemas_describe_workflow_and_fields(tmp_path):
    agent = {
        "id": "orchestrator",
        "project_id": "project",
        "tool_ids": list(PROJECT_TOOLS),
        "skill_ids": ["room-launch"],
    }
    member = {**agent, "id": "member", "tool_ids": ["request_project_room"], "skill_ids": []}
    tools = build_project_tools(None, agent, tmp_path, allow_delegation=True)
    tools.extend(build_project_tools(None, member, tmp_path, allow_delegation=False, include_session_reader=True))
    schemas = _schemas(tools)

    for name, schema in schemas.items():
        for field, property_schema in schema["parameters"]["properties"].items():
            assert field != "runtime"
            assert property_schema.get("description"), f"{name}.{field}"

    assert "fixed" in schemas["read_project_artifact"]["description"]
    assert "live" in schemas["read_project_file"]["description"]
    assert "YAML" in schemas["list_shared_documents"]["description"]
    assert "draft" in schemas["register_project_document"]["description"]
    assert "overwrites" in schemas["write_project_file"]["description"]
    old_text = schemas["edit_project_file"]["parameters"]["properties"]["old_text"]
    assert "exactly once" in old_text["description"]
    assert "deleted=false" in schemas["delete_project_file"]["description"]
    assert "needs_confirmation" in schemas["delegate_project_agent"]["description"]
    assert "later turn" in schemas["wait_for_handoff_report"]["description"]
    assert "read_agent_skill(skill_id='room-launch')" in schemas["start_project_room"]["description"]
    assert "same run" in schemas["start_project_room"]["description"]
    assert "request_id" in schemas["request_project_room"]["description"]
    assert "queued" in schemas["request_project_room"]["description"]
    revision = schemas["update_project_plan"]["parameters"]["properties"]["expected_revision"]
    assert "read_project_plan" in revision["description"]


def test_library_and_mcp_schemas_describe_draft_status_and_remote_inputs():
    schemas = _schemas(build_library_tools(None, None) + build_mcp_tools(list(BUILTIN_MCP_CONNECTIONS[:1])))
    for name, schema in schemas.items():
        for field, property_schema in schema["parameters"]["properties"].items():
            assert field != "runtime"
            assert property_schema.get("description"), f"{name}.{field}"

    for name in ("draft_agent_template", "draft_agent_template_update", "draft_agent_combination"):
        assert "pending" in schemas[name]["description"]
    arguments = schemas["call_mcp_tool"]["parameters"]["properties"]["arguments"]
    assert "input_schema" in arguments["description"]


def test_standalone_skill_reader_exposes_only_model_inputs():
    from nexora_demo.project_tools import build_skill_reader

    assert build_skill_reader([]) is None
    assert build_skill_reader(["unknown-skill"]) is None

    tool = build_skill_reader(["room-launch"])
    assert tool is not None
    schema = convert_to_openai_tool(tool)["function"]
    assert schema["name"] == "read_agent_skill"
    properties = schema["parameters"]["properties"]
    assert set(properties) == {"skill_id", "path", "offset"}
    assert properties["path"]["default"] == "SKILL.md"
    assert "characters" in properties["offset"]["description"]
