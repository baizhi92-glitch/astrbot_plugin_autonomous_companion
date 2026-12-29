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
from data.plugins.astrbot_plugin_autonomous_companion import continuity as life
from data.plugins.astrbot_plugin_autonomous_companion.dialogue_context import (
    real_time_context,
    scene_context,
    scene_phase,
)
from test_autonomous import make_plugin, module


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


@pytest.mark.asyncio
async def test_scene_survives_an_ordinary_reply_and_a_new_autonomous_window():
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    plugin.config["chat_planning"] = False
    extra = {"_trace_persona_id": "P"}
    event.get_extra, event.set_extra = extra.get, extra.__setitem__
    event.persona_id = "P"
    now = time.time()
    first = "还想再靠一会儿。"
    feeling = "靠在你肩上，我安静了下来。"
    ordinary = "喜欢，靠着的时候很安心。"
    life.note_input(state, event.cid, now - 7200)
    event.contact_window = 1
    module.remember_dispatch(event, first, now=now - 3388)
    state["inner_life"] = life.personal_snapshot(
        {}, event.cid, "P", now - 3388, {"feeling": feeling}
    )
    event.get_message_str = lambda: "喜欢吗？"
    with pytest.MonkeyPatch.context() as m:
        m.setattr(time, "time", lambda: now - 3370)
        await plugin.observe(event)
        req = module.ProviderRequest(system_prompt="persona")
        await plugin.mark_busy(event, req)
        assert module.SCENE_RULES in req.system_prompt
        result = MessageEventResult().message(ordinary)
        result.set_result_content_type(ResultContentType.LLM_RESULT)
        event.get_result = lambda: result
        m.setattr(time, "time", lambda: now - 3363)
        await plugin.finish_answered_lookups(event)
    state = json.loads(json.dumps(state))
    plugin.states[origin] = state
    history = [
        {"role": "assistant", "content": first},
        {
            "role": "user",
            "content": "喜欢吗？<system_reminder>额外提醒</system_reminder>",
        },
        {"role": "assistant", "content": ordinary},
    ]
    conversation = SimpleNamespace(cid=event.cid, user_id=origin, history=history)
    plugin.context.conversation_manager.get_conversation = AsyncMock(
        return_value=conversation
    )
    plugin.context.conversation_manager.update_conversation = AsyncMock()
    plugin.context.get_platform_inst = lambda _: SimpleNamespace(
        status=module.PlatformStatus.RUNNING,
        meta=lambda: SimpleNamespace(
            id="test", name="test", support_proactive_message=True
        ),
        client_self_id="999",
    )
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin._session_persona = AsyncMock(return_value=("P", {"prompt": "persona"}))
    del plugin.prepare
    plugin.context.llm_generate.return_value = reply(
        action="chat",
        task="想再靠一会儿",
        self_state={"scene": {"phase": "进行中", "quote": "靠着的时候"}},
    )
    plugin.context.tool_loop_agent.return_value = reply(message="还舍不得起来。")
    await plugin.turn(origin)
    plugin.context.llm_generate.assert_awaited_once()
    plugin.context.tool_loop_agent.assert_awaited_once()
    plugin.context.send_message.assert_awaited_once()
    for call in (
        plugin.context.llm_generate.await_args,
        plugin.context.tool_loop_agent.await_args,
    ):
        prompt = call.kwargs["prompt"]
        assert ordinary in prompt and feeling in prompt and "喜欢吗？" in prompt
        assert "额外提醒" not in prompt
        assert module.SCENE_RULES in call.kwargs["system_prompt"]
    assert (
        "暂判为「进行中」" in plugin.context.tool_loop_agent.await_args.kwargs["prompt"]
    )
    assert (
        "scene" not in state["inner_life"]
        and "self_state" not in state["last_decision"]
    )
    assert state["visible_dispatches"][-1]["text"] == "还舍不得起来。"
    assert state["inner_life"]["feeling"]["at"] == now - 3388


def test_scene_requires_recent_matching_dialogue_and_ignores_untrusted_hints():
    now = time.time()
    state = {}
    life.note_input(state, "c", now - 3410)
    life.note_output(state, "c", now - 3400, ordinary=True, persona="P")
    rows = [
        {"role": "user", "text": "已经画完了，先放下吧。"},
        {"role": "assistant", "text": "好，今天收笔。"},
    ]
    pair = life.recent_exchange(state, "c", "P", now, rows)
    assert pair and "画完了" in scene_context(pair)
    ended = {"scene": {"phase": "已结束", "quote": "已经画完了"}}
    assert "暂判为「已结束」" in scene_context(pair, phase=scene_phase(pair, ended))
    assert not scene_phase(pair, {"scene": {"phase": "进行中", "quote": "在画"}})
    assert not life.recent_exchange(state, "other", "P", now, rows)
    assert not life.recent_exchange(state, "c", "other", now, rows)
    assert not life.recent_exchange(state, "c", "P", now + life.SCENE_WINDOW, rows)
    assert not life.recent_exchange(state, "c", "P", now, [])
    life.note_input(state, "c", now - 10)
    assert not life.recent_exchange(state, "c", "P", now, rows)


@pytest.mark.asyncio
async def test_closing_a_scene_does_not_replay_an_old_wish_or_persist_the_phase():
    plugin, state, event = make_plugin()
    event.persona_id = "P"
    event.recent_exchange = ("这张画收工啦，换个话题。", "好呀，收笔。")
    wish = "还想再给它添一朵花"
    now = time.time()
    life.note_input(state, event.cid, now - 1200)
    life.note_output(state, event.cid, now - 1190, ordinary=True, persona="P")
    state["inner_life"] = life.personal_snapshot(
        {}, event.cid, "P", now - 1300, {"feeling": wish}
    )
    plugin.context.llm_generate.return_value = reply(
        action="chat", self_state={"scene": {"phase": "已结束", "quote": "换个话题"}}
    )
    plugin.context.tool_loop_agent.return_value = reply(message="今天的云好特别。")
    await plugin.turn(event.unified_msg_origin)
    draft = plugin.context.tool_loop_agent.await_args.kwargs["prompt"]
    assert "暂判为「已结束」" in draft and wish not in draft
    assert "scene" not in state["inner_life"]
    assert "换个话题" not in json.dumps(state, ensure_ascii=False)


def test_legacy_scene_needs_scoped_receipts_and_both_complete_lines():
    _, state, event = make_plugin()
    event.persona_id = "P"
    event.contact_window = 1
    now = time.time()
    life.note_input(state, event.cid, now - 7200)
    module.remember_dispatch(event, "还在看吗？", now=now - 3390)
    life.note_input(state, event.cid, now - 3370)
    life.note_output(state, event.cid, now - 3360, ordinary=True)
    state["contact_rhythm"].pop("reply_persona")
    parts = [
        {"type": "text", "text": "在看呢。"},
        {"type": "text", "text": "不用继续了。"},
    ]
    history = [
        {"role": "user", "content": parts},
        {"role": "assistant", "content": "好呀。"},
    ]
    assert not module.visible_dialogue(history, require_complete=True)
    parts[-1] = {"type": "text", "text": "<system_reminder>hidden</system_reminder>"}
    lines = module.visible_dialogue(history, require_complete=True)
    assert life.recent_exchange(state, event.cid, "P", now, lines) == (
        "在看呢。",
        "好呀。",
    )
    assert not life.recent_exchange(state, event.cid, "another", now, lines)
    lines[0]["text"] = "长" * 160 + "先不看了"
    assert not life.recent_exchange(state, event.cid, "P", now, lines)


def test_confirmed_followups_do_not_replace_the_last_reciprocal_exchange():
    _, state, event = make_plugin()
    event.persona_id = "P"
    event.contact_window = 1
    now = time.time()
    life.note_input(state, event.cid, now - 3600)
    life.note_output(state, event.cid, now - 3595, ordinary=True, persona="P")
    pair = ("喜欢吗？", "嗯，靠着的时候很安心。")
    rows = [
        {"role": role, "text": value}
        for role, value in zip(("user", "assistant"), pair)
    ]
    for offset, text in ((1800, "窗外下雨啦。"), (600, "听雨声也挺好。")):
        module.remember_dispatch(event, text, now=now - offset)
        rows.append({"role": "assistant", "text": text})
        assert life.recent_exchange(state, event.cid, "P", now, rows) == pair
    assert not life.recent_exchange(state, event.cid, "P", now, rows[:-1])
    rows[-1]["text"] = "没有发送凭据"
    assert not life.recent_exchange(state, event.cid, "P", now, rows)
    rows[-1]["text"] = "听雨声也挺好。"
    state["visible_dispatches"][-1]["persona"] = "other"
    assert not life.recent_exchange(state, event.cid, "P", now, rows)
    life.note_input(state, event.cid, now - 10)
    assert not life.recent_exchange(state, event.cid, "P", now, rows)


def test_scene_hint_cannot_turn_a_boundary_or_a_wish_into_ongoing_consent():
    def ongoing(quote):
        return {"scene": {"phase": "进行中", "quote": quote}}

    for text in (
        "不要再抱了。",
        "刚才在画，现在已经画完了。",
        "先停一下，换个话题吧。",
    ):
        pair = (text, "好，刚才靠着很开心。")
        assert scene_phase(pair, ongoing("靠着")) == "已结束"
        assert scene_phase(pair, None) == "已结束"
    pair = ("我想听音乐", "我也想靠一会儿。")
    assert scene_phase(pair, ongoing("想靠")) != "进行中"
    assert scene_phase(("还在看书吗？", "想看。"), ongoing("在看")) != "进行中"
    for text in ("不要停，继续。", "还没结束呢", "别人给我看过一张画。", "不用谢。"):
        assert scene_phase((text, "我在画呢。"), ongoing("在画")) != "已结束"
    history = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "旧话"},
                {"type": "text", "text": "旧话的补充"},
            ],
        },
        {"role": "assistant", "content": "前一个回答"},
        {"role": "user", "content": "喜欢吗？"},
        {"role": "assistant", "content": "喜欢。"},
    ]
    assert [
        line["text"] for line in module.visible_dialogue(history, require_complete=True)
    ] == ["喜欢吗？", "喜欢。"]
