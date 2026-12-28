"""Exercise real send receipts, the ordinary request hook and autonomous turns."""

import json
import time
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_autonomous import make_plugin, module

from data.plugins.astrbot_plugin_autonomous_companion import continuity as life
from data.plugins.astrbot_plugin_autonomous_companion import (
    dialogue_context as dialogue,
)

ZONE = timezone(timedelta(hours=8))
NOW = datetime(2026, 10, 11, 16, 40, tzinfo=ZONE)
STAMP = NOW.timestamp()
SAME = "又想抱抱你了。"
REPORT = "昨晚整理的相册已经放好了。"


def history_of(*texts):
    return [{"role": "assistant", "content": text} for text in texts]


def sent(state, at, text, trigger="heartbeat", *, window=None, persona="P"):
    event = SimpleNamespace(
        state=state,
        cid="cid",
        persona_id=persona,
        is_morning_report=trigger == "morning_report",
        manual_task=trigger == "manual",
        contact_window=window,
    )
    state["last_turn"] = {"trigger": trigger if window else "heartbeat"}
    dialogue.remember_dispatch(event, text, now=at)


def sequence():
    state = {}
    life.note_input(state, "cid", STAMP - 8 * 3600)
    sent(state, STAMP - 7 * 3600, SAME, window=1)
    sent(state, STAMP - 6 * 3600, REPORT, "morning_report")
    sent(state, STAMP - 3600, SAME, window=2)
    return state


def timeline(state, history, **kwargs):
    return dialogue.dispatched_context(
        state, "cid", history, persona="P", now=NOW, **kwargs
    )


def test_identical_deliveries_have_separate_times_and_a_report_is_not_a_contact():
    state = sequence()
    history = history_of(SAME, REPORT, SAME)
    before = deepcopy((state, history))
    view = timeline(state, history)
    assert "09:40:00" in view and "15:40:00" in view
    assert "10:40:00 早报" in view and view.count("主动轮") == 2
    assert "最后一条发言来自你" in view
    assert SAME not in view and REPORT not in view
    assert state["contact_rhythm"]["contacts"] == 2
    assert (state, history) == before
    # One copy is missing. Neither a user quotation nor a tool result counts.
    history = [
        {"role": "user", "content": SAME},
        {"role": "tool", "content": SAME},
        *history_of(REPORT, SAME),
    ]
    assert timeline(state, history).count(SAME) == 1
    assert timeline(state, []).count(SAME) == 2


def test_short_return_and_segments_stay_in_the_same_contact_without_claiming_a_read():
    state = {}
    life.note_input(state, "cid", STAMP - 500)
    sent(state, STAMP - 420, "小花", window=4)
    sent(state, STAMP - 419, "开了", window=4)
    sent(state, STAMP - 320, "好香", "continuation", window=4)
    life.note_input(state, "cid", STAMP - 250)
    life.note_output(state, "cid", STAMP - 240, ordinary=True)
    life.note_input(state, "cid", STAMP - 120)
    view = timeline(state, history_of("小花", "开了", "好香"), ordinary=True)
    assert "16:31:40" in view and "16:35:50" in view
    assert "短时续行" in view and "主动联系 1 次" in view
    assert "同次联系" in view
    assert "未读" not in view and "尚未收到新消息" not in view
    assert "最后一条发言来自你" not in view
    assert "短时续行" in timeline(state, history_of("小花", "开了", "好香"))


def test_scoping_and_expiry_survive_an_ordinary_reply_and_a_persona_change():
    state = sequence()
    sent(state, STAMP - 1800, "另一人格的原话", window=3, persona="other")
    life.note_input(state, "cid", STAMP - 20)
    assert "主动联系过 3 次" not in life.return_context(state, "cid", "P", NOW)
    life.note_output(state, "cid", STAMP - 15, ordinary=True)
    history = history_of(SAME, REPORT, SAME, "另一人格的原话")
    view = timeline(state, history, ordinary=True)
    assert "09:40:00" in view and "16:10:00" not in view
    assert "另一人格" not in view and "主动联系 3 次" not in view
    assert not dialogue.dispatched_context(
        state, "other", history, now=NOW, persona="P", ordinary=True
    )
    assert not dialogue.dispatched_context(
        state, "cid", history, now=NOW, persona="new", ordinary=True
    )
    assert not dialogue.dispatched_context(
        state, "cid", history, now=NOW + timedelta(days=3), persona="P", ordinary=True
    )
    assert "另一人格" not in timeline(state, [], ordinary=True)


def test_legacy_report_uses_a_confirmed_receipt_and_the_exact_history_and_clock():
    state = sequence()
    for row in state["visible_dispatches"]:
        for key in list(row):
            if key not in {"cid", "at", "text"}:
                del row[key]
    state["morning_report"] = {
        "text": REPORT,
        "at": STAMP - 6 * 3600 + 1,
        "status": "sent",
    }
    state["inner_life"] = life.personal_snapshot(
        {}, "cid", "P", STAMP - 7000, {"feeling": "有点想念"}
    )
    state["contact_rhythm"].update(
        inbound=STAMP - 300, contacts=0, gaps=[[STAMP - 600, 8 * 3600 - 600]]
    )
    history = history_of(SAME, REPORT, SAME)
    view = timeline(state, history, ordinary=True)
    assert "10:40:00 早报" in view and "16:30:00" in view and "08:40:00" in view
    assert "主动联系 3 次" not in view
    assert not timeline(state, [], ordinary=True)
    assert not dialogue.dispatched_context(
        state, "cid", history, now=NOW, persona="other", ordinary=True
    )
    state["morning_report"]["status"] = "uncertain"
    assert "早报" not in timeline(state, history, ordinary=True)
    state["morning_report"].update(status="sent", at=STAMP - 7200)
    assert "早报" not in timeline(state, history, ordinary=True)


@pytest.mark.asyncio
async def test_later_ordinary_requests_see_the_finished_interval_without_replaying_a_feeling():
    plugin, state, event = make_plugin()
    extra = {"_trace_persona_id": "P"}
    event.get_extra, event.set_extra = extra.get, extra.__setitem__
    now = time.time()
    life.note_input(state, event.cid, now - 7200)
    sent(state, now - 4000, SAME, window=1)
    sent(state, now - 3000, REPORT, "morning_report")
    state["inner_life"] = life.personal_snapshot(
        {}, event.cid, "P", now - 4500, {"feeling": "心里的话"}
    )
    life.note_input(state, event.cid, now - 200)
    history = [
        {"role": "user", "content": "晚安"},
        {"role": "assistant", "content": [{"type": "text", "text": SAME}]},
        *history_of(REPORT),
    ]
    for n in range(3):
        original = deepcopy(history)
        req = module.ProviderRequest(system_prompt="persona", contexts=history)
        await plugin.mark_busy(event, req)
        assert req.system_prompt.count("【发送时间线】") == 1
        assert "早报" in req.system_prompt and "主动轮" in req.system_prompt
        assert "尚未收到新消息" not in req.system_prompt
        assert ("心里的话" in req.system_prompt) == (n == 0)
        assert history == req.contexts == original
        life.note_output(state, event.cid, now - 190 + n * 10, ordinary=True)
        history.extend([{"role": "user", "content": "接着说"}, *history_of("嗯")])
        life.note_input(state, event.cid, now - 185 + n * 10)
    plugin.context.llm_generate.assert_not_awaited()
    plugin.context.send_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_intentional_same_words_reach_transport_after_a_dated_feeling():
    plugin, state, event = make_plugin()
    now = time.time()
    life.note_input(state, event.cid, now - 7200)
    state["inner_life"] = life.personal_snapshot(
        {}, event.cid, "P", now - 4500, {"feeling": "好想抱抱"}
    )
    event.persona_id = "P"
    event.owner = plugin
    event.send = module.AutonomousEvent.send.__get__(event)
    plugin.context.conversation_manager.get_conversation = AsyncMock(return_value=None)
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"chat"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text=json.dumps({"message": SAME})
    )
    await plugin.turn(event.unified_msg_origin)
    plugin.prepare.return_value = (event, {}, "provider", history_of(SAME), "")
    await plugin.turn(event.unified_msg_origin)
    assert plugin.context.send_message.await_count == 2
    assert [item["text"] for item in state["visible_dispatches"]] == [SAME, SAME]
    assert state["inner_life"]["feeling"]["at"] == now - 4500
    assert plugin.context.llm_generate.await_count == 2
    for call in (
        plugin.context.llm_generate.await_args,
        plugin.context.tool_loop_agent.await_args,
    ):
        assert (
            "【发送时间线】" in call.kwargs["prompt"]
            and "好想抱抱" in call.kwargs["prompt"]
        )
        assert "说过了也可以再说" in call.kwargs["system_prompt"]
        assert call.kwargs["contexts"] == history_of(SAME)
        assert SAME not in call.kwargs["prompt"]


def test_multiple_short_returns_and_an_outbox_delivery_have_separate_origins():
    state = {}
    life.note_input(state, "cid", STAMP - 360)
    sent(state, STAMP - 320, "今天又看到它了", window=1)
    life.note_input(state, "cid", STAMP - 300)
    life.note_output(state, "cid", STAMP - 285, ordinary=True)
    sent(state, STAMP - 200, "帮你拿过来了", "manual")
    event = SimpleNamespace(
        state=state, cid="cid", persona_id="P", is_outbox_dispatch=True
    )
    dialogue.remember_dispatch(event, "这是那张照片", now=STAMP - 180)
    life.note_input(state, "cid", STAMP - 160)
    view = timeline(
        state,
        history_of("今天又看到它了", "帮你拿过来了", "这是那张照片"),
        ordinary=True,
    )
    assert "16:34:40 主动轮" in view and "16:36:40 手动任务" in view
    assert "16:37:00 手动投递" in view
    assert view.count("对方再次开口") == 2
    assert view.count("主动联系 1 次") == 1
    assert not state["contact_rhythm"]["contacts"]


def test_a_send_after_a_feeling_is_evidence_of_a_send_only():
    state = {}
    note = life.personal_snapshot({}, "cid", "P", STAMP - 120, {"feeling": "还想聊聊"})
    sent(state, STAMP - 100, "另一个人说的", persona="other", window=1)
    sent(state, STAMP + 1, "时间不正确", window=2)
    assert "此后你发过消息" not in life.personal_context(state, note, STAMP)
    sent(state, STAMP - 10, REPORT, "morning_report")
    before = deepcopy(note)
    view = life.personal_context(state, note, STAMP)
    assert "此后你发过消息" in view and "还想聊聊" in view
    assert note == before
