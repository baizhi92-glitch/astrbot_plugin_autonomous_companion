"""Exercise shared MCP recovery without a live ComfyUI server."""

import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from data.plugins.astrbot_plugin_autonomous_companion import service_check
from data.plugins.astrbot_plugin_autonomous_companion.mcp_recovery import (
    recover_template_tools,
)

SERVER = "ComfyUI生图"
NAMES = ("list_templates", "get_template", "run_template")


def _owner(tools, *, connected=True):
    manager = NS(
        get_full_tool_set=lambda: NS(tools=tools),
        mcp_client_dict={SERVER: object()} if connected else {},
        load_mcp_config=lambda: {"mcpServers": {SERVER: {"active": True}}},
        enable_mcp_server=AsyncMock(),
        disable_mcp_server=AsyncMock(),
    )
    owner = NS(
        context=NS(get_llm_tool_manager=lambda: manager),
        config={"template_mcp_server": SERVER},
        save=AsyncMock(),
    )
    return owner, manager


@pytest.mark.asyncio
@pytest.mark.parametrize("identity", ["guarded", "direct", "qualified"])
async def test_live_qualified_tools_never_interrupt_other_chats(identity):
    tools = []
    for name in NAMES:
        tool = NS(name="mcp__ivlsqx__" + name, active=True)
        if identity == "guarded":
            tool.resource_ref = NS(source="mcp", source_id=SERVER, name=name)
        elif identity == "direct":
            tool.mcp_server_name = SERVER
            tool.mcp_tool = NS(name=name)
        tools.append(tool)
    owner, manager = _owner(tools)
    state = {"comfyui_observation": {"status": "ready"}}
    result = await recover_template_tools(owner, state)
    manager.disable_mcp_server.assert_not_awaited()
    manager.enable_mcp_server.assert_not_awaited()
    assert "已加载" in result


@pytest.mark.asyncio
async def test_incomplete_connection_is_preserved_and_foreign_tools_do_not_count():
    tools = [
        NS(
            name=n,
            active=True,
            resource_ref=NS(source="mcp", source_id="other", name=n),
        )
        for n in NAMES
    ]
    tools.append(NS(name="mcp__ivlsqx__run_template", active=False))
    owner, manager = _owner(tools)
    result = await recover_template_tools(
        owner, {"comfyui_observation": {"status": "ready"}}
    )
    manager.disable_mcp_server.assert_not_awaited()
    manager.enable_mcp_server.assert_not_awaited()
    assert "run_template" in result


@pytest.mark.asyncio
async def test_simultaneous_wakeups_start_missing_server_once():
    tools = []
    owner, manager = _owner(tools, connected=False)

    async def start(*args, **kwargs):
        await asyncio.sleep(0)
        tools.extend(NS(name="mcp__ivlsqx__" + name, active=True) for name in NAMES)

    manager.enable_mcp_server.side_effect = start
    results = await asyncio.gather(
        *(
            recover_template_tools(owner, {"comfyui_observation": {"status": "ready"}})
            for _ in range(5)
        )
    )
    manager.enable_mcp_server.assert_awaited_once()
    assert all("齐全" in value or "已加载" in value for value in results)


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [True, False])
async def test_unrelated_round_cannot_reuse_old_readiness(enabled, monkeypatch):
    owner, _ = _owner([])
    owner.config["check_comfyui_each_round"] = enabled
    probe = AsyncMock()
    monkeypatch.setattr(service_check, "probe_comfyui", probe)
    state = {
        "comfyui_observation": {"checked_at": 12, "status": "ready"},
        "template_mcp_status": "previous observation",
    }
    await service_check.refresh_services(owner, state, [])
    probe.assert_not_awaited()
    assert state.get("comfyui_observation", {}).get("status") != "ready"
    assert "template_mcp_status" not in state
