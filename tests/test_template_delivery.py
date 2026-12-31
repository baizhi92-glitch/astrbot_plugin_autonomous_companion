"""Run real guarded MCP and native messaging tools with both transports offline."""

import asyncio
import json
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from mcp.types import CallToolResult, TextContent, Tool

from astrbot.core.agent.mcp_client import MCPTool
from astrbot.core.agent.tool import ToolSet
from astrbot.core.astr_agent_runtime.tool_executor import FunctionToolExecutor
from astrbot.core.astr_agent_runtime.tools.message_tools import SendMessageToUserTool
from astrbot.core.platform.message_type import MessageType
from astrbot.core.provider.func_tool_manager import _PermissionGuardedTool
from data.plugins.astrbot_plugin_autonomous_companion.template_delivery import (
    attach_template_delivery,
    report_interrupted_delivery,
)

BASE = "http://127.0.0.1:8188/view?"


def _image(name):
    return {
        "type": "image",
        "url": f"{BASE}filename={name}.png&subfolder=Anima&type=output",
    }


def _finished(name):
    return {"status": "completed", "outputs": {"SaveImage": _image(name)}}


def _call_result(payload, *, error=False):
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(payload))], isError=error
    )


def _chat(*, private=False, server="ComfyUI生图", auto=False, allow=True):
    kind = MessageType.FRIEND_MESSAGE if private else MessageType.GROUP_MESSAGE
    extras = {"autonomous_companion": auto, "persona_custom_error_message": "original"}
    event = NS(
        get_message_type=lambda: kind,
        get_extra=extras.get,
        set_extra=extras.__setitem__,
        unified_msg_origin=f"qq:{kind.value}:123",
        is_stopped=lambda: False,
    )
    client = NS(
        call_tool_with_reconnect=AsyncMock(return_value=_call_result(_finished("one")))
    )
    manager = NS(
        _check_tool_permission=AsyncMock(return_value=None if allow else "denied")
    )
    tools = []
    for member in ("run_template", "run_templates"):
        fields = (
            {"name": {"type": "string"}, "wait": {"type": "boolean"}}
            if member == "run_template"
            else {"pipeline": {"type": "string"}}
        )
        raw = MCPTool(
            mcp_tool=Tool(
                name=member, inputSchema={"type": "object", "properties": fields}
            ),
            mcp_client=client,
            mcp_server_name=server,
        )
        tools.append(_PermissionGuardedTool(raw, manager))
    standard = ToolSet(tools=[*tools, SendMessageToUserTool()])
    req = NS(func_tool=standard)
    attach_template_delivery(event, req, {})
    send = AsyncMock(return_value=True)
    ctx = NS(
        context=NS(
            event=event,
            context=NS(send_message=send),
            send_to_user=True,
            _output_turn=None,
        ),
        tools=req.func_tool,
        tool_call_timeout=10,
        run_end_reason=None,
    )
    return NS(
        event=event,
        context=ctx,
        send=send,
        client=client,
        originals=standard,
        execute=client.call_tool_with_reconnect,
        manager=manager,
        extras=extras,
        single=req.func_tool.get_tool(tools[0].name),
        batch=req.func_tool.get_tool(tools[1].name),
    )


async def _run(tool, context, **kw):
    results = [
        value async for value in FunctionToolExecutor.execute(tool, context, **kw)
    ]
    assert len(results) == 1
    return results[0].content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize("private", [False, True])
async def test_current_chat_gets_finished_images_before_later_model_failure(private):
    chat = _chat(private=private)
    assert "send_to_chat" in chat.single.parameters["required"]
    original = chat.originals.get_tool(chat.single.name)
    assert "send_to_chat" not in original.parameters["properties"]
    for i in range(3):
        chat.execute.return_value = _call_result(_finished(str(i)))
        receipt = await _run(
            chat.single, chat.context, send_to_chat=True, name="sample"
        )
        assert json.loads(receipt)["chat_delivery"]["sent"] == [_image(str(i))["url"]]
        assert chat.send.await_count == i + 1
        session, chain = chat.send.await_args.args
        assert str(session) == chat.event.unified_msg_origin
        assert chain.chain[0].file == _image(str(i))["url"]
        assert chat.execute.await_args.kwargs["arguments"] == {
            "name": "sample",
            "wait": True,
        }
    assert chat.manager._check_tool_permission.await_count == 3
    chat.context.run_end_reason = "error"
    chat.context.run_error = "Error code: 429"
    report_interrupted_delivery(chat.event, chat.context)
    assert "已发出 3 张图" in chat.extras["persona_custom_error_message"]
    assert chat.context.run_error == "Error code: 429"


@pytest.mark.asyncio
async def test_batch_skips_intermediate_and_repeated_outputs():
    chat = _chat()
    plan = {
        "steps": [
            {"id": "draft"},
            {"id": "refined", "params": {"input": "@{step://draft/result/0}"}},
            {"id": "pair"},
        ]
    }
    payload = {
        "status": "completed",
        "steps": [
            {"id": "draft", **_finished("draft")},
            {"id": "refined", **_finished("first")},
            {
                "id": "pair",
                "status": "completed",
                "outputs": {
                    "out": {
                        "type": "image_list",
                        "items": [_image("second"), _image("third"), _image("first")],
                    }
                },
            },
        ],
    }
    chat.execute.return_value = _call_result(payload)
    for _ in range(2):
        value = await _run(
            chat.batch, chat.context, pipeline=json.dumps(plan), send_to_chat=True
        )
        assert json.loads(value)["chat_delivery"]["unconfirmed"] == []
    chat.send.assert_awaited_once()
    assert [part.file for part in chat.send.await_args.args[1].chain] == [
        _image(n)["url"] for n in ("first", "second", "third")
    ]


@pytest.mark.asyncio
async def test_partial_batch_keeps_only_completed_independent_outputs():
    chat = _chat()
    plan = {
        "steps": [
            {"id": "片头"},
            {"id": "草稿"},
            {"id": "加工", "params": {"source": "@{step://草稿/图片/0}"}},
        ]
    }
    payload = {
        "status": "failed",
        "error": "timeout",
        "failed_step": "加工",
        "steps": [
            {"id": "片头", **_finished("first")},
            {"id": "草稿", **_finished("draft")},
            {"id": "加工", "status": "failed", "error": "timeout"},
        ],
    }
    chat.execute.return_value = _call_result(payload)
    text = await _run(
        chat.batch, chat.context, pipeline=json.dumps(plan), send_to_chat=True
    )
    assert json.loads(text)["status"] == "failed"
    chat.send.assert_awaited_once()
    assert [item.file for item in chat.send.await_args.args[1].chain] == [
        _image("first")["url"]
    ]


@pytest.mark.asyncio
async def test_caller_cancellation_and_structured_only_result():
    chat = _chat()
    chat.execute.return_value = CallToolResult(
        content=[], structuredContent=_finished("structured")
    )
    turn = NS(done=False, cancellation_requested=True)
    chat.context.context._output_turn = turn
    await chat.single.call(chat.context, send_to_chat=True)
    chat.send.assert_not_awaited()
    chat.context.context._output_turn = None
    result = await chat.single.call(chat.context, send_to_chat=True)
    assert result.structuredContent["chat_delivery"]["sent"] == [
        _image("structured")["url"]
    ]
    chat.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_native_delivery_failure_does_not_discard_result_or_claim_success():
    chat = _chat()
    chat.send.side_effect = [False, True]
    text = await _run(chat.single, chat.context, send_to_chat=True)
    payload = json.loads(text)
    assert payload["outputs"] == _finished("one")["outputs"]
    assert payload["chat_delivery"] == {
        "sent": [],
        "unconfirmed": [_image("one")["url"]],
    }
    chat.context.run_end_reason = "error"
    report_interrupted_delivery(chat.event, chat.context)
    assert chat.extras["persona_custom_error_message"] == "original"
    chat.context.run_end_reason = None
    text = await _run(chat.single, chat.context, send_to_chat=True)
    assert json.loads(text)["chat_delivery"]["sent"] == [_image("one")["url"]]
    assert chat.send.await_count == 2


@pytest.mark.asyncio
async def test_blocked_or_unconfirmed_results_do_not_leak_to_chat():
    denied = _chat(allow=False)
    assert await _run(denied.single, denied.context, send_to_chat=True) == "denied"
    denied.execute.assert_not_awaited()
    denied.send.assert_not_awaited()
    for other in (_chat(server="other"), _chat(auto=True)):
        assert other.context.tools is other.originals
    chat = _chat()
    for kw in ({}, {"send_to_chat": False}, {"send_to_chat": "false"}):
        await _run(chat.single, chat.context, **kw)
    for payload in (
        {"status": "pending", "outputs": _finished("a")["outputs"]},
        {**_finished("a"), "error": "failed"},
        {
            "status": "completed",
            "outputs": {"text": {"type": "text", "value": _image("b")["url"]}},
        },
    ):
        chat.execute.return_value = _call_result(payload)
        await _run(chat.single, chat.context, send_to_chat=True)
    for unsafe in (
        "https://example.com/view?filename=test.png&type=output",
        BASE + "filename=foo.png&type=input",
        BASE + "filename=tmp.png&type=temp",
        BASE + "filename=%2e%2e%2fsecret.png&type=output",
        BASE + "filename=foo.png&type=output&subfolder=../private",
        BASE + "filename=foo.png&type=output&type=input",
    ):
        payload = _finished("a")
        payload["outputs"]["SaveImage"]["url"] = unsafe
        chat.execute.return_value = _call_result(payload)
        await _run(chat.single, chat.context, send_to_chat=True)
    chat.execute.return_value = _call_result(_finished("a"), error=True)
    await _run(chat.single, chat.context, send_to_chat=True)
    chat.execute.return_value = _call_result(_finished("a"))
    chat.context.context.send_to_user = False
    await _run(chat.single, chat.context, send_to_chat=True)
    chat.context.context.send_to_user = True
    stop = asyncio.Event()
    stop.set()
    chat.extras["_background_stop_signal"] = stop
    await _run(chat.single, chat.context, send_to_chat=True)
    stop.clear()
    chat.event.unified_msg_origin = "qq:GroupMessage:456"
    await _run(chat.single, chat.context, send_to_chat=True)
    chat.send.assert_not_awaited()
