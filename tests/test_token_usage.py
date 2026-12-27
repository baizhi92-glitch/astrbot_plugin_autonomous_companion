"""Daily provider-reported token accounting tests."""

from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

from data.plugins.astrbot_plugin_autonomous_companion import daily
from data.plugins.astrbot_plugin_autonomous_companion.main import AutonomousCompanion


def test_add_token_usage_accumulates_actual_provider_usage(monkeypatch):
    monkeypatch.setattr(
        daily,
        "datetime",
        SimpleNamespace(
            now=lambda: datetime.fromisoformat("2026-11-29T23:59:00+08:00")
        ),
    )
    state = {}
    daily.add_token_usage(
        state,
        SimpleNamespace(
            usage=SimpleNamespace(input_other=10, input_cached=3, output=5)
        ),
    )
    daily.add_token_usage(
        state,
        SimpleNamespace(
            data={"token_usage": {"input_other": 7, "input_cached": 2, "output": 4}}
        ),
    )
    assert state["token_usage"] == {
        "day": "2026-11-29",
        "input_other": 17,
        "input_cached": 5,
        "output": 9,
        "unknown_calls": 0,
        "calls": 2,
    }


def test_add_token_usage_resets_at_local_date_and_marks_missing_as_unknown(monkeypatch):
    clock = {"now": datetime.fromisoformat("2026-11-29T23:59:00+08:00")}
    monkeypatch.setattr(daily, "datetime", SimpleNamespace(now=lambda: clock["now"]))
    state = {
        "token_usage": {
            "day": "2026-11-28",
            "input_other": 99,
            "input_cached": 20,
            "output": 30,
            "unknown_calls": 2,
            "calls": 3,
        }
    }
    usage = daily.add_token_usage(state, SimpleNamespace(usage=None))
    assert usage == {
        "day": "2026-11-29",
        "input_other": 0,
        "input_cached": 0,
        "output": 0,
        "unknown_calls": 1,
        "calls": 0,
    }
    clock["now"] = datetime.fromisoformat("2026-11-30T00:01:00+08:00")
    usage = daily.add_token_usage(
        state,
        SimpleNamespace(usage=SimpleNamespace(input_other=1, input_cached=0, output=2)),
    )
    assert usage["day"] == "2026-11-30"
    assert usage["input_other"] == 1 and usage["output"] == 2


def test_response_repair_call_is_counted_once():
    import asyncio
    import json

    owner = object.__new__(AutonomousCompanion)
    owner.states = {"origin": {}}
    owner.context = SimpleNamespace(
        llm_generate=AsyncMock(
            return_value=SimpleNamespace(
                completion_text=json.dumps({"message": "ok"}),
                usage=SimpleNamespace(input_other=4, input_cached=2, output=3),
            )
        )
    )
    owner.logger = SimpleNamespace(
        warning=lambda *_args: None, info=lambda *_args: None
    )
    event = SimpleNamespace(unified_msg_origin="origin")
    result = asyncio.run(
        owner.control_output(
            SimpleNamespace(completion_text='{"message":"ok"'),
            "provider",
            "action",
            event,
        )
    )
    assert result["message"] == "ok"
    assert owner.states["origin"]["token_usage"]["input_other"] == 4
