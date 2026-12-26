"""Guard clock arithmetic, private character continuity and real dispatch counting."""

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from astrbot.core.message.message_event_result import (
    MessageEventResult,
    ResultContentType,
)
from test_autonomous import make_plugin, module

from data.plugins.astrbot_plugin_autonomous_companion import continuity as life
from data.plugins.astrbot_plugin_autonomous_companion.dialogue_context import (
    real_time_context,
)


def reply(**fields):
    return SimpleNamespace(completion_text=json.dumps(fields, ensure_ascii=False))


def test_clock_does_not_confuse_inbound_age_with_own_contact_or_count_old_segments():
    now = datetime(2026, 12, 26, 19, 0, tzinfo=timezone(timedelta(hours=8)))
    stamp = now.timestamp()
    start = stamp - 26.5 * 3600
    state = {
        "last_inbound": start,
        "last_inbound_cid": "c",
        "visible_dispatches": [
            {"cid": "c", "at": stamp - 301, "text": "one"},
            {"cid": "c", "at": stamp - 300, "text": "two"},
            {"cid": "other", "at": stamp - 90, "text": "three"},
        ],
    }
    block = real_time_context(state, now=now, cid="c")
    assert "26 小时 30 分钟" in block and "18:55，距今 5 分钟" in block
    assert "主动联系了" not in block and "18:58" not in block
    assert "无可靠记录" in real_time_context(state, now=now, cid="new")
    life.note_output(state, "c", stamp - 60, window="a")
    assert "至少 1 次" in real_time_context(state, now=now, cid="c")
    state.clear()
    life.note_input(state, "c", start)
    life.note_output(state, "c", start + 300, ordinary=True)
    for i in range(1, 19):
        life.note_output(state, "c", start + i * 3600, window=i)
        life.note_output(state, "c", start + i * 3600 + 2, window=i)
    life.note_output(state, "c", stamp - 300, window=19)
    block = real_time_context(state, now=now, cid="c")
    assert "主动联系了 19 次" in block and "距今 5 分钟" in block
    assert "你上次回复对方在 2026-12-25 16:35" in block
    life.note_input(state, "c", stamp)
    assert "还没有主动联系" in real_time_context(state, now=now, cid="c")
    assert "19 次" in life.return_context(state, "c", "P", now)
    assert not life.return_context(state, "other", "P", now)


def test_comparison_uses_prior_long_gaps_only_with_sufficient_recent_history():
    now = datetime.now().astimezone()
    state = {}
    for index in range(7):
        at = now.timestamp() - (8 - index) * 3600
        life.note_input(state, "c", at)
        life.note_input(state, "c", at + 1)
        if index < 6:
            assert "此前" not in life.contact_context(state, "c", now)
    assert "此前 6 次" in life.contact_context(state, "c", now)
    life.note_input(state, "c", now.timestamp())
    before = life.contact_context(state, "c", now, returning=True)
    assert "此前 6 次" in before and "其中 0 次" in before
    assert "此前" not in life.contact_context(state, "c", now + timedelta(days=31))
    assert "此前" not in life.contact_context(state, "other", now)


def test_snapshot_is_scoped_and_ages_each_field_without_refreshing_repeated_text():
    now = time.time()
    saved = life.personal_snapshot(
        {},
        "c",
        "P",
        now,
        {"feeling": "还在回味", "interest": "随笔" * 90, "task": "extra"},
    )
    assert len(saved["interest"]["text"]) == 120 and "task" not in saved
    change = {"feeling": "还在回味", "interest": {"unsafe": True}}
    assert life.personal_snapshot(saved, "c", "P", now + 500, change) == saved
    assert not life.personal_snapshot(saved, "c", "Other", now)
    assert not life.personal_snapshot(saved, "new", "P", now)
    assert not life.personal_snapshot(saved, "c", "P", now - 60)
    assert "feeling" not in life.personal_snapshot(
        saved, "c", "P", now, {"feeling": ""}
    )
    after = life.personal_snapshot(saved, "c", "P", now + 4 * life.DAY)
    assert "feeling" not in after and "interest" in after
    assert not life.personal_snapshot(saved, "c", "P", now + 15 * life.DAY)


@pytest.mark.asyncio
async def test_activity_reset_clears_gap_samples_without_erasing_recent_contact():
    plugin, state, event = make_plugin()
    now = time.time()
    for i in range(8, -1, -1):
        life.note_input(state, event.cid, now - i * 3600)
    life.note_output(state, event.cid, now, window="w")
    row = state["contact_rhythm"]
    assert row["gaps"] and row["return"]["comparison"]
    page = module.CompanionPageAPI(plugin)
    await page.perform({"umo": event.unified_msg_origin, "action": "activity_reset"})
    assert not row.get("gaps") and not row["return"].get("comparison")
    assert row["contacts"] == 1


@pytest.mark.asyncio
async def test_command_does_not_reset_real_contacts_and_other_conversation_cannot_inherit_them():
    plugin, state, event = make_plugin()
    plugin.config["chat_planning"] = False
    now = time.time()
    life.note_input(state, event.cid, now - 3 * 3600)
    life.note_output(state, event.cid, now - 120, window="w")
    event.get_message_str = lambda: "/自主 预览"
    del event.cid
    await plugin.observe(event)
    assert life.last_input(state, "cid", now + 2) == now - 3 * 3600
    assert life.last_input(state, "other", now + 2) == 0
    assert state["contact_rhythm"]["contacts"] == 1
    event.get_message_str = lambda: "回来啦"
    event.cid = "other"
    await plugin.observe(event)
    assert not state["contact_rhythm"]["contacts"]
    assert not state["contact_rhythm"].get("return")


@pytest.mark.asyncio
async def test_quiet_choice_and_chat_keep_personal_marks_out_of_public_fields_and_plans():
    plugin, state, event = make_plugin()
    event.persona_id = "P"
    origin = event.unified_msg_origin
    note = {"feeling": "那句玩笑还让我乐着", "interest": "窗花的影子像什么"}
    plugin.context.llm_generate.return_value = reply(action="silent", self_state=note)
    preview = await plugin.turn(origin, preview=True)
    assert "inner_life" not in state and "self_state" not in preview
    decision = await plugin.turn(origin)
    assert decision == {"action": "silent"} and state["last_decision"] == decision
    assert not state["future_task"] and not state["speak_wish"] and not state["notes"]
    event.send.assert_not_awaited()
    plugin.context.tool_loop_agent.assert_not_awaited()
    page = module.CompanionPageAPI(plugin)
    assert note["interest"] not in json.dumps(await page.snapshot(), ensure_ascii=False)
    assert note["feeling"] not in json.dumps(state["journal"], ensure_ascii=False)
    assert not module.visible_control_text(reply(self_state=note).completion_text)
    state = json.loads(json.dumps(state))
    plugin.states[origin] = event.state = state
    later = "忽然有点期待"
    plugin.context.llm_generate.return_value = reply(
        action="chat", self_state={"feeling": later}
    )
    plugin.context.tool_loop_agent.return_value = reply(
        message="在嘛", self_state={"feeling": ""}
    )
    await plugin.turn(origin)
    choice = plugin.context.llm_generate.await_args.kwargs
    draft = plugin.context.tool_loop_agent.await_args.kwargs
    assert note["interest"] in choice["prompt"] and note["feeling"] in choice["prompt"]
    assert later in draft["prompt"] and note["feeling"] not in draft["prompt"]
    assert note["interest"] not in draft["prompt"]
    assert "feeling" not in state["inner_life"]
    assert state["inner_life"]["interest"]["text"] == note["interest"]
    assert event.send.await_args.args[0].chain[0].text == "在嘛"
    assert plugin.context.llm_generate.await_count == 3
    plugin.context.tool_loop_agent.assert_awaited_once()
    plugin.context.llm_generate.return_value = reply(action="chat", reason="窗花的影子")
    plugin.context.tool_loop_agent.return_value = reply(
        message="窗花的影子像不像条鱼？"
    )
    await plugin.turn(origin)
    assert "窗花的影子" in plugin.context.tool_loop_agent.await_args.kwargs["prompt"]


@pytest.mark.asyncio
async def test_actual_split_send_followup_failed_attempt_and_new_window():
    plugin, state, event = make_plugin()
    plugin.config["proactive_segment_interval_ms"] = 0
    event.owner = plugin
    event.send = module.AutonomousEvent.send.__get__(event)
    plugin.context.conversation_manager.get_conversation = AsyncMock(return_value=None)
    life.note_input(state, event.cid, time.time() - 600)
    plugin.context.llm_generate.return_value = reply(action="chat")
    plugin.context.tool_loop_agent.side_effect = [
        reply(
            message="一\n\n二\n\n三",
            next_task="想到个小细节",
            continue_after_seconds=50,
        ),
        reply(message="补充一句"),
        reply(message="没发成功"),
        reply(message="下个话头"),
    ]
    await plugin.turn(event.unified_msg_origin)
    assert plugin.context.send_message.await_count == 3
    assert state["contact_rhythm"]["contacts"] == 1
    await plugin.turn(event.unified_msg_origin)
    assert state["contact_rhythm"]["contacts"] == 1
    sent = state["contact_rhythm"]["sent"]
    plugin.context.send_message.return_value = False
    with pytest.raises(RuntimeError, match="No matching platform"):
        await plugin.turn(event.unified_msg_origin)
    assert state["contact_rhythm"]["sent"] == sent
    plugin.context.send_message.return_value = True
    await plugin.turn(event.unified_msg_origin)
    assert state["contact_rhythm"]["contacts"] == 2


@pytest.mark.asyncio
async def test_first_ordinary_reply_inherits_gap_on_return_only_until_sent():
    plugin, state, event = make_plugin()
    plugin.config["chat_planning"] = False
    extra = {"_trace_persona_id": "P"}
    event.get_extra = extra.get
    event.set_extra = extra.__setitem__
    del event.cid
    now = time.time()
    life.note_input(state, "cid", now - 25 * 3600)
    life.note_output(state, "cid", now - 900, window="a")
    life.note_output(state, "cid", now - 300, window="b")
    state["inner_life"] = life.personal_snapshot(
        {}, "cid", "P", now - 200, {"feeling": "松了一口气"}
    )
    await plugin.observe(event)
    await plugin.observe(event)
    assert state["contact_rhythm"]["contacts"] == 0
    request = module.ProviderRequest(system_prompt="persona")
    await plugin.mark_busy(event, request)
    assert (
        "1 天 1 小时" in request.system_prompt
        and "主动联系过 2 次" in request.system_prompt
    )
    assert (
        "松了一口气" in request.system_prompt
        and "self_state" not in request.system_prompt
    )
    result = MessageEventResult().message("嗯！")
    result.set_result_content_type(ResultContentType.LLM_RESULT)
    event.get_result = lambda: result
    result.type = "tool_call"
    await plugin.finish_answered_lookups(event)
    assert "return" in state["contact_rhythm"]
    result.type = None
    await plugin.finish_answered_lookups(event)
    assert (
        "return" not in state["contact_rhythm"]
        and state["contact_rhythm"]["contacts"] == 0
    )
    again = module.ProviderRequest(system_prompt="persona")
    await plugin.mark_busy(event, again)
    assert (
        "松了一口气" not in again.system_prompt
        and "主动联系过" not in again.system_prompt
    )
    plugin.context.llm_generate.assert_not_awaited()
    older = life.personal_context(state, state["inner_life"], time.time())
    assert "此后你们又聊过" in older
    assert not life.personal_context(
        state, state["inner_life"], time.time(), stage="draft"
    )


@pytest.mark.asyncio
async def test_superseded_choice_cannot_save_personal_notes():
    plugin, state, event = make_plugin()

    async def superseded(**kwargs):
        plugin.revisions[event.unified_msg_origin] = 1
        return reply(action="silent", self_state={"feeling": "已经过时"})

    plugin.context.llm_generate.side_effect = superseded
    with pytest.raises(asyncio.CancelledError):
        await plugin.turn(event.unified_msg_origin)
    assert not state.get("inner_life")
