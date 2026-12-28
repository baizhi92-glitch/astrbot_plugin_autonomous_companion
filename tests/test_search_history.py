"""Only an old, completed incidental lookup may be shortened for this model call."""

import json
import time
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_autonomous import make_plugin, module

from astrbot.core.agent.message import Message, dump_messages, load_messages
from astrbot.core.agent.runners.tool_loop_agent_runner import ToolLoopAgentRunner
from astrbot.core.astr_agent_runtime.history import ConversationHistoryObserver
from data.plugins.astrbot_plugin_autonomous_companion import continuity as life

REPORT = "你要看的相片整理好啦。"
TERM = "呼噜"
PAGE = "旧网页里有好多同样的词" * 500


def call(name, query, key):
    return [
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "type": "function",
                    "id": key,
                    "function": {
                        "name": name,
                        "arguments": json.dumps({"query": query}),
                    },
                }
            ],
        },
        {"role": "tool", "tool_call_id": key, "content": PAGE},
    ]


def old_messages():
    history = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": TERM},
                {"type": "text", "text": "extra"},
            ],
        },
        *call("search_meme_wiki", TERM, "dictionary"),
        *call("web_search_tavily", TERM + " 是什么网络用语", "page"),
        {"role": "assistant", "content": [{"type": "text", "text": "困了吗"}]},
        {"role": "assistant", "content": REPORT},
    ]
    history[2]["content"] = f"词库里没有收录「{TERM}」。"
    return history


async def setup(history, question="早上好"):
    plugin, state, event = make_plugin()
    event.persona_id = "P"
    extra = {"_trace_persona_id": "P"}
    event.get_extra, event.set_extra = extra.get, extra.__setitem__
    event.get_message_str = lambda: question
    now = time.time()
    life.note_input(state, event.cid, now - 3600)
    module.remember_dispatch(event, REPORT, now=now - 600)
    life.note_input(state, event.cid, now - 60)
    req = module.ProviderRequest(
        prompt=question, contexts=history, conversation=SimpleNamespace(cid=event.cid)
    )
    await plugin.mark_busy(event, req)
    runner = ToolLoopAgentRunner()
    runner.req = req
    runner.provider = SimpleNamespace(provider_config={})
    session = SimpleNamespace(
        umo=event.unified_msg_origin, is_main=True, _runner=runner
    )
    context = SimpleNamespace(
        event=event, _output_turn=SimpleNamespace(session=session)
    )
    runner.run_context = SimpleNamespace(
        context=context,
        messages=[
            Message(role="system", content=req.system_prompt),
            *load_messages(history),
            Message(role="user", content=question),
        ],
    )
    return plugin, event, runner


@pytest.mark.asyncio
async def test_only_outgoing_model_copy_changes_even_on_retry_and_cancel():
    history = old_messages()
    original = deepcopy(history)
    plugin, event, runner = await setup(history)
    untouched = ToolLoopAgentRunner._sanitize_contexts_for_provider
    run = runner.run_context
    writer = Mock(closed=False)
    observer = ConversationHistoryObserver(writer, runner.req)
    observer.runtime_context = run
    before = dump_messages(run.messages, include_temporary=True)
    await plugin.begin_search_view(event, run)
    observer("hook")
    assert writer.stage_history.call_args.args[0] == before[1:]
    assert ToolLoopAgentRunner._sanitize_contexts_for_provider is untouched
    view = runner._sanitize_contexts_for_provider(run.messages)
    assert view[3].content != original[2]["content"]
    assert len(view[5].content) < 100 and PAGE not in str(view)
    assert [m.role for m in view] == [m.role for m in run.messages]
    assert [m.tool_call_id for m in view] == [m.tool_call_id for m in run.messages]
    assert all(
        old is new
        for i, (old, new) in enumerate(zip(run.messages, view, strict=True))
        if i not in (3, 5)
    )
    assert dump_messages(run.messages, include_temporary=True) == before
    assert runner.req.contexts == original
    current = load_messages(call("web_search_tavily", TERM, "fresh"))
    run.messages.extend(current)
    view = runner._sanitize_contexts_for_provider(run.messages)
    assert view[-1].content == PAGE and view[-1] is current[-1]
    retry = runner._build_tool_requery_context(["web_search_tavily"])
    retried = runner._sanitize_contexts_for_provider(retry)
    assert len(retried[5]["content"]) < 100 and retry[5]["content"] == PAGE
    assert retried[-2]["content"] == PAGE
    run.messages.append(Message(role="user", content="刚才网址也给我看看"))
    assert runner._sanitize_contexts_for_provider(run.messages)[5].content == PAGE
    await plugin.end_search_view(event, run, None)
    assert "_sanitize_contexts_for_provider" not in vars(runner)
    assert runner._sanitize_contexts_for_provider(run.messages)[5].content == PAGE
    assert history == original


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "unfinished",
        "not_delivered",
        "ask_result",
        "topic",
        "user_requested",
        "different_query",
        "different_tool",
        "bad_id",
        "bad_json",
        "wrong_session",
        "new_persona",
        "missing_runner",
        "autonomous",
        "not_a_miss",
        "disabled",
    ],
)
async def test_leave_relevant_incomplete_and_unrelated_work_alone(case):
    history = old_messages()
    question = "早上好"
    if case == "unfinished":
        del history[5]
    if case == "not_delivered":
        history[-1]["content"] = "不是主动发的消息"
    if case == "ask_result":
        question = "你查到的结果呢"
    if case == "topic":
        question = f"那个{TERM}怎么说"
    if case == "user_requested":
        history[0]["content"] = f"查一下{TERM}"
    if case == "different_query":
        history[3:5] = call("web_search_tavily", "明天的天气", "page")
    if case == "different_tool":
        history[3:5] = call("work_list", TERM, "page")
    if case == "bad_id":
        history[4]["tool_call_id"] = "no"
    if case == "bad_json":
        history[1]["tool_calls"][0]["function"]["arguments"] = "{"
    if case == "not_a_miss":
        history[2]["content"] = "确有词条"
    plugin, event, runner = await setup(history, question)
    run = runner.run_context
    if case == "wrong_session":
        runner.req.conversation.cid = "elsewhere"
    if case == "new_persona":
        event.set_extra("_trace_persona_id", "other")
    if case == "missing_runner":
        run.context._output_turn = None
    if case == "autonomous":
        event.set_extra("autonomous_companion", True)
    if case == "disabled":
        plugin.config["enabled"] = False
    await plugin.begin_search_view(event, run)
    assert runner._sanitize_contexts_for_provider(run.messages) is run.messages
    assert "_sanitize_contexts_for_provider" not in vars(runner)
