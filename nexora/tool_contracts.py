"""Read-only tool signatures and docstrings exposed by the library detail API."""

from __future__ import annotations

import ast
from pathlib import Path

from .local_shell import EXECUTE_TOOL_DESCRIPTION


TOOL_SOURCE_FILES = ("project_tools.py", "project_files.py")


def _decorator_name(node: ast.expr) -> str | None:
    target = node.func if isinstance(node, ast.Call) else node
    if isinstance(target, ast.Name):
        return target.id
    if isinstance(target, ast.Attribute):
        return target.attr
    return None


def _display_decorator(node: ast.expr) -> str:
    if isinstance(node, ast.Call) and _decorator_name(node) == "tool":
        # Keep schema parsing options out of the public signature display.
        keywords = [keyword for keyword in node.keywords if keyword.arg != "parse_docstring"]
        node = ast.Call(func=node.func, args=node.args, keywords=keywords) if node.args or keywords else node.func
    return f"@{ast.unparse(node)}"


def _parameter_rows(node: ast.FunctionDef | ast.AsyncFunctionDef) -> list[dict]:
    arguments = node.args
    positional = [*arguments.posonlyargs, *arguments.args]
    defaults: list[ast.expr | None] = [None] * (
        len(positional) - len(arguments.defaults)
    )
    defaults.extend(arguments.defaults)
    entries: list[tuple[ast.arg, ast.expr | None]] = list(zip(positional, defaults))
    if arguments.vararg is not None:
        entries.append((arguments.vararg, None))
    entries.extend(zip(arguments.kwonlyargs, arguments.kw_defaults))
    if arguments.kwarg is not None:
        entries.append((arguments.kwarg, None))

    rows = []
    for argument, default in entries:
        annotation = ast.unparse(argument.annotation) if argument.annotation else None
        if argument.arg == "runtime" or "ToolRuntime" in (annotation or ""):
            continue
        rows.append(
            {
                "name": argument.arg,
                "annotation": annotation,
                "default": ast.unparse(default) if default is not None else None,
                "required": default is None,
            }
        )
    return rows


def _signature(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    parameters: list[dict],
) -> str:
    values = []
    for parameter in parameters:
        text = parameter["name"]
        if parameter["annotation"]:
            text += f": {parameter['annotation']}"
        if parameter["default"] is not None:
            text += f" = {parameter['default']}"
        values.append(text)
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{prefix} {node.name}({', '.join(values)}){returns}"


def _contract(
    node: ast.FunctionDef | ast.AsyncFunctionDef,
    module: str,
) -> dict:
    parameters = _parameter_rows(node)
    return {
        "name": node.name,
        "module": module,
        "decorators": [_display_decorator(decorator) for decorator in node.decorator_list],
        "signature": _signature(node, parameters),
        "is_async": isinstance(node, ast.AsyncFunctionDef),
        "returns": ast.unparse(node.returns) if node.returns else None,
        "parameters": parameters,
        "docstring": ast.get_docstring(node, clean=True) or "",
    }


def _discover_contracts() -> dict[str, dict]:
    contracts = {}
    directory = Path(__file__).parent
    for filename in TOOL_SOURCE_FILES:
        tree = ast.parse((directory / filename).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not any(
                _decorator_name(decorator) == "tool"
                for decorator in node.decorator_list
            ):
                continue
            contracts[node.name] = _contract(node, filename)
    return contracts


TOOL_CONTRACTS = {
    **_discover_contracts(),
    "execute": {
        "name": "execute",
        "module": "local_shell.py",
        "decorators": ["@tool"],
        "signature": "def execute(command: str, timeout: int | None = None) -> str",
        "is_async": False,
        "returns": "str",
        "parameters": [
            {
                "name": "command",
                "annotation": "str",
                "default": None,
                "required": True,
            },
            {
                "name": "timeout",
                "annotation": "int | None",
                "default": "None",
                "required": False,
            },
        ],
        "docstring": EXECUTE_TOOL_DESCRIPTION,
    },
}
