"""Deliver explicitly requested ComfyUI results during the originating tool call."""

import asyncio
import json
import logging
import re
from copy import deepcopy
from urllib.parse import parse_qsl, unquote, urlsplit

from mcp.types import CallToolResult, TextContent

from astrbot.core.agent.tool import FunctionTool, ToolSet
from astrbot.core.astr_agent_runtime.tools.message_tools import SendMessageToUserTool
from astrbot.core.persona_error_reply import set_persona_custom_error_message_on_event
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.message_type import MessageType

from .mcp_recovery import template_member

_LOG = logging.getLogger(__name__)
_SENT = "_companion_template_sent_count"
_SEND = "send_to_chat"


def _output_url(raw, base):
    if not isinstance(raw, str) or not raw or len(raw) > 4096:
        return None
    try:
        url = urlsplit(raw)
        if (
            url.scheme not in {"http", "https"}
            or not url.hostname
            or (url.scheme, url.hostname, url.port)
            != (base.scheme, base.hostname, base.port)
            or url.username is not None
            or url.password is not None
            or url.fragment
            or url.path != base.path.rstrip("/") + "/view"
        ):
            return None
        pairs = parse_qsl(
            url.query, keep_blank_values=True, strict_parsing=True, max_num_fields=3
        )
    except ValueError:
        return None
    params = dict(pairs)
    filename = params.get("filename", "")
    folder = params.get("subfolder", "")
    if (
        len(pairs) != len(params)
        or params.keys() - {"filename", "subfolder", "type"}
        or params.get("type") != "output"
        or not re.fullmatch(r"[^/\\:]+\.(?:png|jpe?g|gif|webp|avif)", filename, re.I)
        or folder.startswith("/")
        or any(part in {".", ".."} for part in folder.split("/"))
        or re.search(r"[\x00-\x1f\\:]", folder + filename)
    ):
        return None
    return folder, filename


def _completed_images(payload, args, base):
    if not isinstance(payload, dict):
        return {}
    steps = [payload]
    if "steps" in payload:
        # The batch can fail after completed independent steps. Keep the
        # failure intact and consider only the finished, requested outputs.
        if payload.get("status") not in {"completed", "failed"}:
            return {}
        pipeline = args.get("pipeline")
        if isinstance(pipeline, str):
            pipeline = json.loads(pipeline)
        plan = pipeline.get("steps") if isinstance(pipeline, dict) else None
        if not isinstance(plan, list) or not isinstance(payload["steps"], list):
            return {}
        # Only terminal steps are deliverables. A step referenced by an image
        # edit, upscaler or other downstream node is an intermediate result.
        inputs = json.dumps(
            [step.get("params") for step in plan if isinstance(step, dict)],
            ensure_ascii=False,
        )
        used = {unquote(key) for key in re.findall(r"@\{step://([^/}]+)/", inputs)}
        allowed = {
            str(step.get("id", "")).strip() for step in plan if isinstance(step, dict)
        }
        terminal = allowed - used - {"", payload.get("failed_step")}
        steps = [
            step
            for step in payload["steps"]
            if isinstance(step, dict) and step.get("id") in terminal
        ]
    images = {}
    for step in steps:
        outputs = step.get("outputs")
        if (
            step.get("status") != "completed"
            or step.get("error")
            or not isinstance(outputs, dict)
        ):
            continue
        for output in outputs.values():
            if not isinstance(output, dict):
                continue
            items = (
                output.get("items") if output.get("type") == "image_list" else [output]
            )
            if not isinstance(items, list):
                continue
            for item in items:
                if isinstance(item, dict) and item.get("type") == "image":
                    key = _output_url(item.get("url"), base)
                    if key:
                        images.setdefault(key, item["url"])
    return images


class _ChatTemplate(FunctionTool):
    """Keep permission checks inside the original tool and scope receipts to one request."""

    def __init__(self, tool, event, base, sent):
        parameters = deepcopy(tool.parameters)
        parameters.setdefault("properties", {})[_SEND] = {
            "type": "boolean",
            "description": (
                "用户想看这次成图或接着多画几张时填 true，成品会直接发到当前聊天。"
                "只保存、试运行、中间素材、发往别处或不确定能否展示时填 false。"
            ),
        }
        parameters.setdefault("required", []).append(_SEND)
        super().__init__(
            name=tool.name,
            description=tool.description
            + "\n根据用户意图选择 send_to_chat。查看 chat_delivery 回执，已发出的图片无需再发。",
            parameters=parameters,
            execution_timeout=tool.execution_timeout,
        )
        self.resource_ref = getattr(tool, "resource_ref", None)
        self._tool = tool
        self._event = event
        self._origin = event.unified_msg_origin
        self._base = base
        self._sent = sent

    async def call(self, context, **kwargs):
        """Run the authorized template and return a receipt before the next LLM request."""
        deliver = kwargs.pop(_SEND, False) is True
        if deliver and "wait" in self._tool.parameters.get("properties", {}):
            kwargs["wait"] = True
        result = await self._tool.call(context, **kwargs)
        if not deliver or not isinstance(result, CallToolResult) or result.isError:
            return result
        event = self._event
        sender = (
            context.tools.get_tool("send_message_to_user") if context.tools else None
        )
        stop = event.get_extra("_background_stop_signal")
        turn = getattr(context.context, "_output_turn", None)
        if (
            context.context.event is not event
            or event.unified_msg_origin != self._origin
            or not context.context.send_to_user
            or not isinstance(sender, SendMessageToUserTool)
            or not sender.active
            or event.is_stopped()
            or context.run_end_reason == "cancelled"
            or (turn is not None and (turn.done or turn.cancellation_requested))
            or (isinstance(stop, asyncio.Event) and stop.is_set())
        ):
            return result
        # Consume only the server's structured output, never URLs from arbitrary
        # text, Markdown, history, old task lookups or model-supplied arguments.
        try:
            if len(result.content) == 1 and isinstance(result.content[0], TextContent):
                payload = json.loads(result.content[0].text)
            elif not result.content and isinstance(result.structuredContent, dict):
                payload = dict(result.structuredContent)
            else:
                return result
            images = _completed_images(payload, kwargs, self._base)
        except (TypeError, ValueError, RecursionError):
            return result
        if not images:
            return result
        pending = {key: url for key, url in images.items() if key not in self._sent}
        if pending:
            try:
                receipt = await sender.call(
                    context,
                    messages=[
                        {"type": "image", "url": url} for url in pending.values()
                    ],
                )
            except Exception as exc:
                _LOG.warning("Template image delivery failed: %s", type(exc).__name__)
                receipt = None
            if receipt == f"Message sent to session {self._origin}":
                self._sent.update(pending)
                event.set_extra(_SENT, len(self._sent))
                _LOG.info(
                    "Delivered %d template images to the current chat", len(pending)
                )
            else:
                _LOG.warning(
                    "Delivery of %d template images was not confirmed", len(pending)
                )
        payload["chat_delivery"] = {
            "sent": [url for key, url in images.items() if key in self._sent],
            "unconfirmed": [
                url for key, url in images.items() if key not in self._sent
            ],
        }
        if not result.content:
            return result.model_copy(update={"structuredContent": payload})
        text = result.content[0].model_copy(
            update={"text": json.dumps(payload, ensure_ascii=False)}
        )
        return result.model_copy(update={"content": [text]})


def attach_template_delivery(event, req, config):
    """Expose an explicit send decision on ordinary, delivery-enabled chat requests.

    Args:
        event: Originating conversation event.
        req: Request with its final, permission-filtered tool set.
        config: Companion settings identifying the trusted MCP and output service.
    """
    tools = getattr(req, "func_tool", None)
    if (
        not tools
        or not config.get("enabled", True)
        or isinstance(event, AgentWakeupEvent)
        or event.get_extra("autonomous_companion")
        or event.get_message_type()
        not in {MessageType.FRIEND_MESSAGE, MessageType.GROUP_MESSAGE}
    ):
        return
    sender = tools.get_tool("send_message_to_user")
    if not isinstance(sender, SendMessageToUserTool) or not sender.active:
        return
    server = str(config.get("template_mcp_server", "ComfyUI生图")).strip()
    try:
        base = urlsplit(str(config.get("comfyui_url", "http://127.0.0.1:8188")).strip())
    except ValueError:
        return
    if not server or not base.hostname or base.scheme not in {"http", "https"}:
        return
    sent = set()
    replacements = []
    for tool in tools.tools:
        if (
            template_member(tool, server) in {"run_template", "run_templates"}
            and not tool.is_background_task
            and _SEND not in tool.parameters.get("properties", {})
        ):
            replacements.append(_ChatTemplate(tool, event, base, sent))
    if replacements:
        local = ToolSet(tools=list(tools.tools))
        for tool in replacements:
            local.add_tool(tool)
        req.func_tool = local
        event.set_extra(_SENT, 0)


def report_interrupted_delivery(event, run_context):
    """Clarify a failed follow-up without hiding the provider error in diagnostics.

    Args:
        event: Event that received confirmed image deliveries.
        run_context: The same run, with the host's final execution status.
    """
    count = event.get_extra(_SENT)
    if type(count) is int and count > 0 and run_context.run_end_reason == "error":
        reason = (
            "聊天请求排队超时了。"
            if "gateway_concurrency_limit" in (run_context.run_error or "")
            else "后续回复遇到错误。"
        )
        set_persona_custom_error_message_on_event(
            event, f"已发出 {count} 张图，{reason}"
        )
