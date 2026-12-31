"""Recover configured template MCP discovery after its service starts late."""

import asyncio
import time

from astrbot.core.agent.mcp_client import MCPTool


def template_member(tool, server: str, *, legacy: bool = False) -> str:
    """Resolve the original name of an active tool from the selected server.

    Args:
        tool: Registered MCP tool or its permission wrapper.
        server: Exact configured server name.
        legacy: Accept unqualified names for discovery only on older hosts.
    """
    if not server or not getattr(tool, "active", True):
        return ""
    ref = getattr(tool, "resource_ref", None)
    if ref is not None:
        if getattr(ref, "source", None) == "mcp" and ref.source_id == server:
            return ref.name
        return ""
    origin = getattr(tool, "mcp_server_name", None)
    if origin is not None:
        return (
            getattr(getattr(tool, "mcp_tool", None), "name", "")
            if origin == server
            else ""
        )
    alias = getattr(tool, "name", "")
    namespace = getattr(MCPTool, "server_namespace", None)
    if namespace and alias.startswith("mcp__"):
        prefix = f"mcp__{namespace(server)}__"
        return alias.removeprefix(prefix) if alias.startswith(prefix) else ""
    return alias if legacy else ""


async def recover_template_tools(owner, state):
    """Start an enabled template server only if its shared client is absent.

    Args:
        owner: Plugin runtime using AstrBot's shared tool manager.
        state: Current target state with latest service observation.

    Returns:
        A readable recovery outcome; never submits an image generation request.
    """
    name = str(owner.config.get("template_mcp_server", "ComfyUI生图")).strip()
    if not name:
        return "未指定模板 MCP，未自动重连"
    if state.get("comfyui_observation", {}).get("status") != "ready":
        return "模板工具缺失，尚无本轮 ComfyUI 就绪结果，未重连"
    manager = owner.context.get_llm_tool_manager()

    def missing_tools():
        return sorted(
            {"list_templates", "get_template", "run_template"}
            - {
                template_member(tool, name, legacy=True)
                for tool in manager.get_full_tool_set().tools
            }
        )

    if not hasattr(owner, "template_recovery_lock"):
        owner.template_recovery_lock = asyncio.Lock()
        owner.template_recovery_at = 0
    async with owner.template_recovery_lock:
        missing = missing_tools()
        if not missing:
            return "模板工具已加载"
        servers = manager.load_mcp_config().get("mcpServers", {})
        config = servers.get(name)
        if not isinstance(config, dict) or not config.get("active", True):
            return "指定模板 MCP 未配置或已停用，不自动启用"
        # The client is shared across conversations. A hidden tool, a partial
        # registration or a busy connection never authorizes a disconnect.
        if name in manager.mcp_client_dict:
            return "保留已有模板连接，当前不可用的工具有 " + ", ".join(missing)
        now = time.monotonic()
        if owner.template_recovery_at and now - owner.template_recovery_at < 60:
            return "模板 MCP 重连冷却中"
        owner.template_recovery_at = now
        try:
            await manager.enable_mcp_server(name, config, timeout=15)
            missing = missing_tools()
            return (
                "模板 MCP 已重连，工具齐全"
                if not missing
                else "MCP 已连接但未发现工具：" + ", ".join(missing)
            )
        except Exception as exc:
            owner.logger.warning("Template MCP recovery failed for %s: %s", name, exc)
            return (
                "模板 MCP 重连失败："
                + type(exc).__name__
                + "；保留任务，不把查询节点当作已学工作流"
            )
