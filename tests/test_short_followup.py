"""Regressions for short autonomous follow-ups and their scheduling boundaries."""

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_autonomous import make_plugin, module


def reply(**fields):
    return SimpleNamespace(completion_text=json.dumps(fields, ensure_ascii=False))


@pytest.mark.asyncio
async def test_ephemeral_chat_does_not_replace_a_plan_or_return_after_silence():
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    state["future_task"] = "校对真正的长篇计划"
    cue = "突然又想到那个比喻"
    plugin.context.llm_generate.side_effect = [
        reply(action="chat"),
        reply(action="silent"),
    ]
    plugin.context.tool_loop_agent.return_value = reply(
        message="有点像月牙。", next_task=cue, continue_after_seconds=60
    )
    await plugin.turn(origin)
    assert state["next_task"] == cue
    assert state["future_task"] == "校对真正的长篇计划"
    await plugin.turn(origin)
    choice = plugin.context.llm_generate.await_args.kwargs["prompt"]
    assert choice.count(cue) == 1
    assert not state.get("short_followup") and not state["next_task"]
    assert not state["window_end"] and not state.get("window_admitted")
    assert not state["last_turn"]["continuation_scheduled"]
    assert "已安排" not in state["continuation_status"]
    assert state["future_task"] == "校对真正的长篇计划"
    event.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_cued_revisit_then_quiet_wait_then_chat_keeps_one_contact(monkeypatch):
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    clock = time.time()
    monkeypatch.setattr(time, "time", lambda: clock)
    event.owner = plugin
    event.send = module.AutonomousEvent.send.__get__(event)
    plugin.context.conversation_manager.get_conversation = AsyncMock(return_value=None)
    plugin.config.update(max_rounds=3, proactive_segment_interval_ms=0)
    plugin.context.llm_generate.side_effect = [
        reply(
            action="chat",
            next_task="还想接着聊刚才那个比喻",
            continue_after_seconds=70,
        ),
        reply(
            action="wait",
            self_state={"feeling": "有点犹豫"},
            next_task="再想想刚才那个比喻",
            continue_after_seconds=110,
        ),
        reply(action="chat"),
    ]
    plugin.context.tool_loop_agent.side_effect = [
        reply(message="我先看看。"),
        reply(message="我改主意啦。", continue_after_seconds=60),
    ]
    await plugin.turn(origin)
    assert state["next_due"] == clock + 70 and not state["future_task"]
    assert state["last_turn"]["continuation_scheduled"]
    end = state["window_end"]
    state = json.loads(json.dumps(state))
    plugin.states[origin] = event.state = state
    clock += 74
    await plugin.turn(origin)
    assert state["rounds"] == 2 and state["window_end"] == end
    assert state["next_due"] == clock + 110
    assert state["last_turn"]["trigger"] == "continuation"
    assert "74 秒" in plugin.context.llm_generate.await_args.kwargs["prompt"]
    assert state["inner_life"]["feeling"]["text"] == "有点犹豫"
    assert state["contact_rhythm"]["contacts"] == 1
    plugin.context.send_message.assert_awaited_once()
    plugin.context.tool_loop_agent.assert_awaited_once()
    clock += 112
    await plugin.turn(origin)
    prompt = plugin.context.llm_generate.await_args.kwargs["prompt"]
    assert "112 秒" in prompt and "上轮没有发消息" in prompt
    assert "有点犹豫" in prompt and "第 3 轮" in prompt
    assert state["rounds"] == 3 and not state["window_end"]
    assert not state.get("short_followup") and not state["future_task"]
    assert state["contact_rhythm"]["contacts"] == 1
    assert plugin.context.llm_generate.await_count == 3
    assert plugin.context.tool_loop_agent.await_count == 2
    assert plugin.context.send_message.await_count == 2


@pytest.mark.asyncio
async def test_chat_keeps_the_selected_delay_when_draft_uses_null(monkeypatch):
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    clock = time.time()
    monkeypatch.setattr(time, "time", lambda: clock)
    plugin.context.llm_generate.return_value = reply(
        action="chat",
        next_task="我还想接着聊那件小事",
        continue_after_seconds=75,
    )
    plugin.context.tool_loop_agent.return_value = reply(
        message="我还想起一件小事。", continue_after_seconds=None
    )

    await plugin.turn(origin)

    assert "我还想接着聊那件小事" in plugin.context.tool_loop_agent.await_args.kwargs[
        "prompt"
    ]
    assert state["next_task"] == "我还想接着聊那件小事"
    assert not state["short_followup"]["open"]
    assert state["next_due"] == clock + 75
    assert state["last_turn"]["continuation_scheduled"]
    event.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_followup_is_closed_when_the_conversation_persona_changes():
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    event.persona_id = "persona-a"
    plugin.context.llm_generate.return_value = reply(
        action="chat",
        next_task="还想接着说那件小事",
        continue_after_seconds=80,
    )
    plugin.context.tool_loop_agent.return_value = reply(message="等会儿再说。")

    await plugin.turn(origin)

    assert state["short_followup"]["persona"] == "persona-a"
    event.persona_id = "persona-b"
    await plugin.turn(origin)

    assert not state.get("short_followup") and not state["window_end"]
    assert "人格已变化" in state["continuation_status"]
    assert plugin.context.llm_generate.await_count == 1


@pytest.mark.asyncio
async def test_wait_does_not_flush_drafts_or_grant_a_budget_override_and_inbound_cancels():
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    plugin.config.update(ignore_budget_while_active=True, chat_planning=False)
    state["pending_message"] = {
        "content": "未发的草稿",
        "expires_at": time.time() + 500,
    }
    plugin.context.llm_generate.return_value = reply(
        action="wait", continue_after_seconds=50, next_task="想着窗外的光"
    )
    await plugin.turn(origin, preview=True)
    assert not state["window_end"] and not state.get("short_followup")
    await plugin.turn(origin)
    assert state["rounds"] == 1 and state["window_end"] > time.time()
    assert not module.active_budget_override(plugin, state)
    assert state["pending_message"]["content"] == "未发的草稿"
    assert not state["future_task"]
    plugin.context.tool_loop_agent.assert_not_awaited()
    event.send.assert_not_awaited()
    await plugin.observe(event)
    assert not state["window_end"] and not state["next_task"]
    assert not state.get("short_followup") and not state["future_task"]
    assert state["next_due"] > time.time() + 300


@pytest.mark.asyncio
async def test_topic_free_wait_does_not_schedule_or_mutate_durable_choices(monkeypatch):
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    clock = time.time()
    monkeypatch.setattr(time, "time", lambda: clock)
    state["future_task"] = "保留的长期计划"
    plugin.context.llm_generate.side_effect = [
        reply(
            action="wait",
            reason="我先缓一会儿",
            continue_after_seconds=50,
            future_task="不该替换长期计划",
            next_speak_minutes=30,
            rhythm_minutes=17,
            self_state={"feeling": "稍微犹豫"},
        ),
    ]

    await plugin.turn(origin)

    assert not state.get("short_followup") and not state["window_end"]
    assert state["next_task"] == ""
    assert "没有留下可接续的话头或未完成事项" in state["continuation_status"]
    assert state["future_task"] == "保留的长期计划"
    assert state["speak_schedule"] == []
    assert "rhythm_minutes" not in state
    assert "future_task" not in state["last_decision"]
    assert "self_state" not in state["last_decision"]
    assert state["inner_life"]["feeling"]["text"] == "稍微犹豫"

    assert plugin.context.tool_loop_agent.await_count == 0
    event.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_expired_followup_is_not_a_free_new_heartbeat(monkeypatch):
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    clock = time.time()
    monkeypatch.setattr(time, "time", lambda: clock)
    plugin.config.update(interval_minutes=60, jitter_minutes=0)
    plugin.context.llm_generate.return_value = reply(action="chat")
    plugin.context.tool_loop_agent.return_value = reply(
        message="看这条！", next_task="想到一个细节", continue_after_seconds=60
    )
    await plugin.turn(origin)
    clock += 901
    await plugin.run_due(origin)
    plugin.context.llm_generate.assert_awaited_once()
    plugin.context.tool_loop_agent.assert_awaited_once()
    event.send.assert_awaited_once()
    assert not state["next_task"] and not state.get("short_followup")
    assert state["next_due"] == clock - 901 + 3600
    assert "过期" in state["continuation_status"]
    assert not state["last_turn"]["continuation_scheduled"]
    assert state["last_turn"]["continuation_status"] == state["continuation_status"]
    clock = state["next_due"]
    plugin.context.llm_generate.return_value = reply(action="silent")
    await plugin.run_due(origin)
    assert plugin.context.llm_generate.await_count == 2
    assert state["last_turn"]["trigger"] == "heartbeat"
    assert "想到一个细节" not in plugin.context.llm_generate.await_args.kwargs["prompt"]
