"""构造注入 prompt 的工具 schema 列表。"""
from collections.abc import Mapping
from typing import cast

from tools.registry import ToolGateway
from tools.route import ToolRouter


def build_tool_schemas(
    state: Mapping[str, object],
    router: ToolRouter,
    gw: ToolGateway,
) -> list[dict[str, object]]:
    """按用户意图挑 Top-8 工具，并追加 list_tools 元工具。"""
    profile = cast(Mapping[str, object] | None, state.get("profile"))
    category = ""
    if profile is not None:
        value = profile.get("category", "")
        category = value if isinstance(value, str) else ""
    intent = f"{category} {state.get('user_query', '')}"
    picked = router.route(intent, k=8)
    schemas: list[dict[str, object]] = [gw.schema(n) for n in picked]
    schemas.append({
        "name": "list_tools",
        "description": "按关键词搜索全部工具元数据。当上面 8 个工具都不适用时调用。",
        "args": {"keyword": "str"},
    })
    return schemas
