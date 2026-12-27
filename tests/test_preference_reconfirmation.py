"""Protect automatic preferences when an informal reminder refers to an old note."""

import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_autonomous import make_plugin, module


def _preference(quote, **overrides):
    return {
        "kind": "preference",
        "source": "chat",
        "value": quote,
        "evidence": quote,
        "confirmed": True,
        "confirmed_at": 1,
        "updated_at": 1,
        "voice_cid": "cid",
        "title": "以前的标题",
        "summary": "她写下的具体偏好。",
        **overrides,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("prior", "reminder", "subject"),
    [
        ("没事，叫哥哥", "那你还不叫哥哥", "哥哥"),
        ("我希望你讲题先说结论", "讲题我还是更想先听结论", "结论"),
    ],
)
async def test_reconfirmation_preserves_the_card_without_refreshing_the_profile(
    prior, reminder, subject
):
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    refreshes = []
    plugin.schedule_user_impression = refreshes.append
    # The older quote can belong to an earlier window of this same private chat.
    manager = plugin.context.conversation_manager
    manager.get_filtered_conversations = AsyncMock(
        return_value=(
            [
                SimpleNamespace(cid=event.cid, user_id=origin, persona_id=None),
                SimpleNamespace(cid="same", user_id=origin, persona_id=None),
                SimpleNamespace(cid="another", user_id="another-user", persona_id=None),
                SimpleNamespace(
                    cid="switched", user_id=origin, persona_id="other-persona"
                ),
            ],
            4,
        )
    )
    previous = _preference(prior, previous="原来的说法", changed_at=1, voice_cid="same")
    state["notes"] = {
        "saved": previous.copy(),
        "manual": _preference(reminder, source="manual"),
        "pinned": _preference(reminder, pinned=True),
        "foreign": _preference(reminder, voice_cid="another"),
        "unknown": _preference(reminder, voice_cid=""),
        "switched": _preference(reminder, voice_cid="switched"),
        "withdrawn": _preference(reminder, retracted=True),
        "unconfirmed": _preference(reminder, confirmed=False),
        "private": _preference(reminder + "，手机号12345678901"),
    }
    signature = module.user_impression_signature(state)
    plugin.chat_note_evidence[origin] = [(1, reminder, time.time() - 26)]
    plugin.context.llm_generate.side_effect = [
        SimpleNamespace(
            completion_text=json.dumps(
                {
                    "note_updates": [
                        {
                            "key": "偏好",
                            "kind": "preference",
                            "evidence": reminder,
                            "value": "希望这样相处",
                            "confirmed": True,
                        }
                    ]
                }
            )
        ),
        SimpleNamespace(
            completion_text=json.dumps(
                {
                    "checks": [
                        {
                            "index": 0,
                            "owner": "user",
                            "verdict": "preference",
                            "supported": True,
                            "subject": subject,
                            "reconfirm": 1,
                        }
                    ]
                }
            )
        ),
    ]
    await plugin.review_chat_note_evidence(origin)
    assert plugin.context.llm_generate.await_count == 2
    extraction, check = plugin.context.llm_generate.await_args_list
    assert prior not in extraction.kwargs["prompt"]
    offered = json.loads(check.kwargs["prompt"])["candidates"][0]
    assert offered["previous_quotes"] == [{"id": 1, "quote": prior}]
    assert (
        manager.get_filtered_conversations.await_args.kwargs["include_history"] is False
    )
    assert state["last_note_review"]["added"] == 0
    assert state["last_note_review"]["updated"] == 1
    assert not refreshes and signature == module.user_impression_signature(state)
    updated = state["notes"]["saved"].copy()
    assert updated.pop("updated_at") == updated.pop("confirmed_at") > 1
    assert updated == {
        k: v for k, v in previous.items() if k not in {"updated_at", "confirmed_at"}
    }
    assert not event.send.called


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "decision", "edit"),
    [
        ("那你还不叫哥哥", {"owner": "other"}, False),
        ("那你还不叫哥哥", {"owner": None}, False),
        ("那你还不叫哥哥", {"supported": False}, False),
        ("那你还不叫哥哥", {"reconfirm": True}, False),
        ("那你还不叫哥哥", {"reconfirm": 2}, False),
        ("那你还不叫哥哥", {"subject": "姐姐"}, False),
        ("那你还不叫哥哥", {}, True),
        ("不要再叫哥哥", {}, False),
        ("今天就叫哥哥", {}, False),
        ("你喜欢叫哥哥", {}, False),
        ("叫哥哥好吗？", {}, False),
        ("那你还不叫哥哥，别记下来", {}, False),
    ],
)
async def test_bad_reconfirmation_never_creates_a_new_note_or_overwrites_an_edit(
    text, decision, edit
):
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.schedule_user_impression = lambda *_: pytest.fail("unexpected rewrite")
    state["notes"] = {"saved": _preference("没事，叫哥哥")}
    plugin.chat_note_evidence[origin] = [(1, text, time.time() - 26)]

    async def generate(**kwargs):
        if kwargs["system_prompt"] == module.CHAT_NOTE_PROMPT:
            payload = {
                "note_updates": [
                    {
                        "key": "称呼",
                        "value": "称呼对方为哥哥",
                        "kind": "preference",
                        "confirmed": True,
                        "evidence": text,
                    }
                ]
            }
        else:
            if edit:
                state["notes"]["saved"].update(summary="手动更新")
            payload = {
                "checks": [
                    {
                        "index": 0,
                        "owner": "user",
                        "verdict": "preference",
                        "subject": "哥哥",
                        "supported": True,
                        "reconfirm": 1,
                        **decision,
                    }
                ]
            }
        return SimpleNamespace(completion_text=json.dumps(payload))

    plugin.context.llm_generate.side_effect = generate
    await plugin.review_chat_note_evidence(origin)
    existing = _preference("没事，叫哥哥")
    if edit:
        existing["summary"] = "手动更新"
    assert state["notes"] == {"saved": existing}
    assert not state["last_note_review"]["updated"]
    assert not state["last_note_review"]["added"]
