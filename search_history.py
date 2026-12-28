"""Keep settled incidental searches out of the current provider's reading copy.

The native history observer persists edits to both request.contexts and
run_context.messages. Only adapt this private turn's outbound conversion, and
fall back to the original input if the host or message layout is unfamiliar.
"""

import json
import re
import time

from .continuity import dispatch_intervals, dispatch_receipts
from .dialogue_context import _same_persona

_REFERENCE = re.compile(
    r"查|搜|结果|梗|百科|网页|链接|出处|引用|来源|原文|资料|网址|什么意思|怎么解释|"
    r"\b(?:search|source|link|result|meaning|wiki)s?\b",
    re.IGNORECASE,
)


def _text(message):
    content = message.content
    if isinstance(content, list):
        content = getattr(content[0], "text", "") if content else ""
    return content.strip() if isinstance(content, str) else ""


def _query(request, result, name):
    if (
        request.role != "assistant"
        or not request.tool_calls
        or len(request.tool_calls) != 1
        or result.role != "tool"
        or not result.tool_call_id
        or not isinstance(result.content, str)
    ):
        return ""
    call = request.tool_calls[0]
    if isinstance(call, dict):
        function = call.get("function")
        key = call.get("id")
    else:
        function = call.function.model_dump()
        key = call.id
    if (
        key != result.tool_call_id
        or not isinstance(function, dict)
        or function.get("name") != name
    ):
        return ""
    try:
        args = json.loads(function.get("arguments"))
    except (TypeError, ValueError, RecursionError):
        return ""
    query = args.get("query") if isinstance(args, dict) else None
    return query.strip().casefold() if isinstance(query, str) else ""


def _completed_pairs(history, delivered, question):
    """Match a bare expression, lookup miss, related web result and final reply."""
    if not delivered or not question.strip() or _REFERENCE.search(question):
        return []
    last_delivery = max(
        (
            i
            for i, msg in enumerate(history)
            if msg.role == "assistant"
            and not msg.tool_calls
            and _text(msg) in delivered
        ),
        default=-1,
    )
    pairs = []
    for i in range(last_delivery - 5):
        if history[i].role != "user":
            continue
        user, wiki, miss, web, page, answer = history[i : i + 6]
        term = _query(wiki, miss, "search_meme_wiki")
        if (
            not term
            or term != _text(user).casefold()
            or term in question.casefold()
            or "没有收录" not in miss.content
            or term not in miss.content.casefold()
            or term not in _query(web, page, "web_search_tavily")
            or miss.tool_call_id == page.tool_call_id
            or answer.role != "assistant"
            or answer.tool_calls
            or not _text(answer)
            or _text(answer) in delivered
            or getattr(answer, "_no_save", False)
            or len(page.content) < 300
        ):
            continue
        pairs.extend(
            ((miss, "历史查词未收录。"), (page, "此前查词时的网页结果，正文已折叠。"))
        )
    return pairs


def _runner(event, run_context):
    """Resolve the owning main turn only. Never patch a class or another session."""
    context = getattr(run_context, "context", None)
    session = getattr(getattr(context, "_output_turn", None), "session", None)
    runner = getattr(session, "_runner", None)
    if (
        getattr(context, "event", None) is event
        and getattr(session, "is_main", False)
        and getattr(session, "umo", None) == event.unified_msg_origin
        and getattr(runner, "run_context", None) is run_context
    ):
        return runner
    return None


class _SearchView:
    """Project exact old result objects or the runner's aligned retry copies."""

    def __init__(self, runner, replacements):
        self.prepare = runner._sanitize_contexts_for_provider
        self.run = runner.run_context
        self.anchor = self.run.messages[-1]
        self.replacements = {
            id(item): (item, item.content, short) for item, short in replacements
        }

    def __call__(self, contexts):
        # A steered message may ask about a previously unrelated lookup.
        messages = self.run.messages
        latest = next(
            (msg for msg in reversed(messages) if getattr(msg, "role", "") == "user"),
            None,
        )
        if latest is not self.anchor or not isinstance(contexts, list):
            return self.prepare(contexts)
        projected = contexts
        for index, (original, current) in enumerate(
            zip(messages, contexts, strict=False)
        ):
            match = self.replacements.get(id(original))
            if not match or original is not match[0] or original.content != match[1]:
                continue
            if current is original and callable(getattr(current, "model_copy", None)):
                copy = current.model_copy(update={"content": match[2]})
            elif isinstance(current, dict) and current == original.model_dump():
                copy = {**current, "content": match[2]}
            else:
                continue
            if projected is contexts:
                projected = list(contexts)
            projected[index] = copy
        return self.prepare(projected)


def attach_search_view(event, run_context, state, cid, persona):
    """Install a turn-local view only for settled searches before a real delivery."""
    runner = _runner(event, run_context)
    if (
        runner is None
        or not callable(getattr(runner, "_sanitize_contexts_for_provider", None))
        or "_sanitize_contexts_for_provider" in vars(runner)
    ):
        return
    req = runner.req
    if getattr(getattr(req, "conversation", None), "cid", None) != cid:
        return
    messages = run_context.messages
    offset = int(bool(req.system_prompt))
    if (
        not messages
        or messages[-1].role != "user"
        or getattr(messages[-1], "_no_save", False)
        or len(messages) != offset + len(req.contexts) + 1
    ):
        return
    history = messages[offset:-1]
    if not any(msg.role == "tool" for msg in history):
        return
    now = time.time()
    gaps = dispatch_intervals(state, cid, now)
    spoken = {
        _text(msg) for msg in history if msg.role == "assistant" and not msg.tool_calls
    }
    delivered = {
        item["text"].strip()
        for at, item in dispatch_receipts(state, cid, now)
        if item["text"].strip() in spoken
        and _same_persona(state, cid, persona, item, True)
        and any(gap["before"] < at <= gap["at"] for gap in gaps)
    }
    replacements = _completed_pairs(history, delivered, event.get_message_str())
    if replacements:
        runner._sanitize_contexts_for_provider = _SearchView(runner, replacements)


def detach_search_view(event, run_context):
    """Release only the view still owned by this turn, including cancellation."""
    runner = _runner(event, run_context)
    if isinstance(
        getattr(runner, "_sanitize_contexts_for_provider", None), _SearchView
    ):
        del runner._sanitize_contexts_for_provider
