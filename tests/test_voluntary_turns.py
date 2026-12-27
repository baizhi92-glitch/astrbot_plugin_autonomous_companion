"""Behavioral checks for spontaneous turns alongside unfinished work."""

import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from test_autonomous import make_plugin, module

from data.plugins.astrbot_plugin_autonomous_companion import works


def reply(**payload):
    return SimpleNamespace(completion_text=json.dumps(payload, ensure_ascii=False))


def pending(state, event):
    record = {
        "task_id": "draft-one",
        "task": "改写小说的开头并保存为草稿",
        "cid": event.cid,
        "pending": True,
        "contract": {
            "mode": "action",
            "steps": [
                {
                    "goal": "保存修改",
                    "tools": ["autonomous_save_work"],
                    "accept": "success",
                }
            ],
        },
        "receipts": [
            {
                "tool": "autonomous_read_work",
                "status": "success",
                "result": '{"ok":true,"content":"不能出现在闲聊里的旧稿正文"}',
            }
        ],
    }
    state["execution_checkpoints"] = {record["task_id"]: record}
    state["future_task"] = record["task"]
    return record


@pytest.mark.asyncio
async def test_pending_work_is_optional_even_when_a_chat_thought_mentions_the_title():
    plugin, state, event = make_plugin()
    job = pending(state, event)
    plugin.config["general_execution_contract"] = True
    plugin.context.llm_generate.return_value = reply(action="chat", task=job["task"])
    plugin.context.tool_loop_agent.return_value = reply(message="想坐在这陪一会儿。")
    await plugin.turn(event.unified_msg_origin)
    plugin.context.llm_generate.assert_awaited_once()
    prompt = plugin.context.llm_generate.await_args.kwargs["prompt"]
    assert "resume_id" in prompt and prompt.count(job["task"]) == 1
    params = plugin.context.tool_loop_agent.await_args.kwargs
    assert module.CHAT_PROMPT in params["system_prompt"]
    assert "不能出现在闲聊里的旧稿正文" not in params["prompt"]
    assert event.send.await_args.args[0].get_plain_text() == "想坐在这陪一会儿。"
    assert state["execution_checkpoints"] == {"draft-one": job}
    assert not job.get("resume_count")


@pytest.mark.asyncio
async def test_short_chat_gets_its_own_choice_and_no_old_job_prompt():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.side_effect = [
        reply(action="chat", next_task="聊画笔", continue_after_seconds=60),
        reply(action="silent", self_state={"feeling": "心情松快了"}),
    ]
    plugin.context.tool_loop_agent.return_value = reply(message="我刚拿起笔。")
    await plugin.turn(event.unified_msg_origin)
    job = pending(state, event)
    await plugin.turn(event.unified_msg_origin)
    assert state["last_turn"]["trigger"] == "continuation"
    assert state["last_turn"]["status"] == "silent"
    choice = plugin.context.llm_generate.await_args.kwargs["prompt"]
    assert "聊画笔" in choice and job["task"] not in choice
    assert state["inner_life"]["feeling"]["text"] == "心情松快了"
    assert state["execution_checkpoints"]["draft-one"]["pending"]
    plugin.context.tool_loop_agent.assert_awaited_once()


@pytest.mark.asyncio
async def test_blocked_edit_keeps_personal_words_and_does_not_claim_success():
    plugin, state, event = make_plugin()
    job = pending(state, event)
    plugin.config["natural_task_closing"] = True
    plugin.context.llm_generate.return_value = reply(
        action="tools", resume_id="draft-one"
    )
    message = "哥哥……我听见了。我在这儿，先不逼你回答。"
    plugin.context.tool_loop_agent.return_value = reply(
        message=message, future_task="", self_state={"feeling": "有点心疼"}
    )
    await plugin.turn(event.unified_msg_origin)
    assert (
        "不能出现在闲聊里的旧稿正文"
        in plugin.context.tool_loop_agent.await_args.kwargs["prompt"]
    )
    assert state["last_turn"]["verification"] == "unverified"
    assert state["last_turn"]["status"] == "blocked"
    assert not state.get("completed_actions")
    assert state["inner_life"]["feeling"]["text"] == "有点心疼"
    event.send.assert_awaited_once()
    assert event.send.await_args.args[0].get_plain_text() == message
    plugin.context.llm_generate.assert_awaited_once()
    saved = state["execution_checkpoints"][job["task_id"]]
    assert saved["receipts"] == job["receipts"] and saved["resume_count"] == 1
    assert not state["future_task"]
    assert module.next_checkpoint(state, event.cid, now=time.time() + 86400) is None


@pytest.mark.asyncio
async def test_failed_upload_preserves_the_authored_explanation_without_a_second_closing():
    plugin, state, event = make_plugin()
    plugin.config["natural_task_closing"] = True
    plugin.context.llm_generate.return_value = reply(action="tools", task="上传附件")
    text = "附件没发出去，这个接口只支持群聊。"

    async def run(**kwargs):
        event.action_receipts.append({"tool": "upload", "status": "failed"})
        return reply(message=text, blocked_reason="私聊不支持")

    plugin.context.tool_loop_agent.side_effect = run
    await plugin.turn(event.unified_msg_origin)
    assert event.send.await_args.args[0].get_plain_text() == text
    assert state["last_turn"]["status"] == "blocked"
    plugin.context.llm_generate.assert_awaited_once()


@pytest.mark.asyncio
async def test_draft_progress_is_real_body_change_never_final_publication(
    tmp_path, monkeypatch
):
    plugin, state, event = make_plugin()
    event.owner = plugin
    monkeypatch.setattr(works.StarTools, "get_data_dir", lambda _: tmp_path)
    tool = works.SaveWorkTool(event)
    created = await tool.call(None, "风", "开头。", mode="draft")
    saved = json.loads(created)
    path = Path(saved["path"])
    original = path.read_bytes()
    duplicate = await tool.call(
        None, "风", "风\n\n开头。", mode="draft", work_id=saved["work_id"]
    )
    assert json.loads(duplicate)["changed"] is False
    assert path.read_bytes() == original and len(state["saved_works"]) == 1
    edited = await tool.call(
        None, "风", "风\n\n风拂过。", mode="draft", work_id=saved["work_id"]
    )
    assert path.read_text(encoding="utf-8").strip() == "风\n\n风拂过。"
    assert len(state["saved_works"]) == 2
    assert module.receipt_status(tool.name, duplicate) == "observed"
    assert module.receipt_status(tool.name, created) == "success"
    assert module.receipt_status(tool.name, edited) == "success"
    assert state["work_library"][-1]["status"] == "drafting"
    event.execution_contract = {
        "mode": "action",
        "steps": [{"goal": "改稿", "tools": [tool.name], "accept": "success"}],
    }
    event.action_receipts = [
        {
            "tool": tool.name,
            "status": module.receipt_status(tool.name, edited),
            "result": edited,
        }
    ]
    assert module.execution_verdict(event, "contract")[0] == "verified"
    event.execution_contract["steps"][0]["accept"] = "completed"
    assert module.execution_verdict(event, "contract")[0] != "verified"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "value",
    ["随便说两句。", '{"message":{"content":"随便说两句。","format_marker":null}}'],
)
async def test_unformatted_dialogue_inherits_the_decision_without_an_extra_call(value):
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.side_effect = [
        reply(action="chat", next_task="想聊下雨的声音", continue_after_seconds=60),
        reply(message="别改写我", next_task="", continue_after_seconds=0),
    ]
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(completion_text=value)
    await plugin.turn(event.unified_msg_origin)
    assert state["next_task"] == "想聊下雨的声音"
    assert state["short_followup"]["due"] == state["short_followup"]["at"] + 60
    assert event.send.await_args.args[0].get_plain_text() == "随便说两句。"
    plugin.context.llm_generate.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "reason", ["foreign", "cooldown", "limit", "shelved", "persona", "wrong_id"]
)
async def test_unavailable_jobs_cannot_be_resumed_from_decision_text(reason):
    plugin, state, event = make_plugin()
    job = pending(state, event)
    job.update(
        {
            "foreign": {"cid": "another"},
            "cooldown": {"next_attempt_at": time.time() + 3600},
            "limit": {"resume_count": 4},
            "shelved": {"shelved": True},
            "persona": {"persona": "another"},
            "wrong_id": {},
        }[reason]
    )
    plugin.context.llm_generate.return_value = reply(
        action="tools",
        task=job["task"],
        resume_id="invented" if reason == "wrong_id" else job["task_id"],
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["last_turn"]["status"] == "silent"
    if reason != "wrong_id":
        assert (
            job["task"] not in plugin.context.llm_generate.await_args.kwargs["prompt"]
        )
    plugin.context.tool_loop_agent.assert_not_awaited()
    event.send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("success", [True, False])
async def test_success_announcement_requires_real_receipt(success):
    plugin, state, event = make_plugin()
    job = pending(state, event)
    plugin.context.llm_generate.return_value = reply(
        action="create", resume_id=job["task_id"]
    )

    async def run(**kwargs):
        if success:
            event.action_receipts.append(
                {"tool": "autonomous_save_work", "status": "success"}
            )
        return reply(success_message="开头改好了。")

    plugin.context.tool_loop_agent.side_effect = run
    await plugin.turn(event.unified_msg_origin)
    assert state["execution_checkpoints"]["draft-one"]["pending"] is not success
    delivered = [call.args[0].get_plain_text() for call in event.send.await_args_list]
    assert ("开头改好了。" in delivered) is success


@pytest.mark.asyncio
async def test_explicit_stop_and_missing_cue_still_end_the_short_window():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = reply(
        action="chat", next_task="还有一句感想", continue_after_seconds=60
    )
    plugin.context.tool_loop_agent.return_value = reply(
        message="先到这里。", continue_after_seconds=0
    )
    await plugin.turn(event.unified_msg_origin)
    assert not state.get("short_followup") and not state["next_task"]
    plugin.context.llm_generate.return_value = reply(
        action="chat", continue_after_seconds=60
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text="先到这里。"
    )
    await plugin.turn(event.unified_msg_origin)
    assert not state.get("short_followup") and not state["next_task"]


@pytest.mark.asyncio
async def test_repair_cannot_invent_a_stop_for_a_missing_control_field():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.side_effect = [
        reply(action="chat", next_task="想分享一个细节", continue_after_seconds=60),
        reply(message="还没说完。", continue_after_seconds=0, next_task=""),
    ]
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"还没说完。"'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["next_task"] == "想分享一个细节"
    assert state["last_turn"]["continuation_scheduled"]
    assert event.send.await_args.args[0].get_plain_text() == "还没说完。"


@pytest.mark.asyncio
async def test_consumed_cue_cannot_be_rearmed_by_time_alone():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.side_effect = [
        reply(action="chat", next_task="聊昨晚那团云", continue_after_seconds=60),
        reply(action="chat"),
    ]
    plugin.context.tool_loop_agent.side_effect = [
        reply(message="好像一头鲸。"),
        reply(message="我说完啦。", continue_after_seconds=60),
    ]
    await plugin.turn(event.unified_msg_origin)
    assert state["next_task"] == "聊昨晚那团云"
    await plugin.turn(event.unified_msg_origin)
    assert not state["next_task"] and not state.get("short_followup")
    assert event.send.await_count == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", ["decision", "action", "action_null"])
async def test_letting_go_only_retires_the_chosen_job(stage):
    plugin, state, event = make_plugin()
    job = pending(state, event)
    state["future_task"] = "整理今天拍的照片"
    plugin.context.llm_generate.return_value = reply(
        action="tools",
        resume_id=job["task_id"],
        **({"future_task": ""} if stage != "action" else {}),
    )
    plugin.context.tool_loop_agent.return_value = reply(
        message="我想先去散步。",
        **(
            {"future_task": "" if stage == "action" else None}
            if stage != "decision"
            else {}
        ),
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["future_task"] == "整理今天拍的照片"
    assert state["execution_checkpoints"][job["task_id"]]["shelved"]
    assert module.next_checkpoint(state, event.cid, now=time.time() + 1800) is None
    assert event.send.await_args.args[0].get_plain_text() == "我想先去散步。"


@pytest.mark.asyncio
async def test_legacy_job_does_not_lose_its_attempt_limit_when_assigned_an_id():
    plugin, state, event = make_plugin()
    job = pending(state, event)
    state.pop("execution_checkpoints")
    job.pop("task_id")
    job["resume_count"] = 3
    state["execution_checkpoint"] = job
    plugin.context.llm_generate.return_value = reply(action="tools", resume_id="legacy")
    plugin.context.tool_loop_agent.return_value = reply(message="我再想想。")
    await plugin.turn(event.unified_msg_origin)
    assert state["execution_checkpoint"]["resume_count"] == 4
    assert module.next_checkpoint(state, event.cid, now=time.time() + 1800) is None


@pytest.mark.asyncio
async def test_ignored_options_rotate_without_spending_a_retry():
    plugin, state, event = make_plugin()
    job = pending(state, event)
    other = dict(job, task_id="second", task="校对图注", updated_at=1)
    state["execution_checkpoints"]["second"] = other
    plugin.context.llm_generate.return_value = reply(action="silent")
    await plugin.turn(event.unified_msg_origin)
    await plugin.turn(event.unified_msg_origin)
    first, second = plugin.context.llm_generate.await_args_list
    assert (
        job["task"] in first.kwargs["prompt"]
        and other["task"] not in first.kwargs["prompt"]
    )
    assert (
        job["task"] not in second.kwargs["prompt"]
        and other["task"] in second.kwargs["prompt"]
    )
    assert not any(
        j.get("resume_count") for j in state["execution_checkpoints"].values()
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "raw",
    [
        "想起一个笑话。<think>私下的想法</think>",
        "我先睡了。\nmanual_plan_completed: true",
        "我先睡了。\nresume_id: private",
        "给你看看。\nself_state：心情小记",
    ],
)
async def test_loose_control_fields_and_internal_thoughts_do_not_become_dialogue(raw):
    plugin, _, _ = make_plugin()
    plugin.context.llm_generate.return_value = reply(message="只给你看这句。")
    value = await plugin.control_output(
        SimpleNamespace(completion_text=raw), "provider", "action"
    )
    assert value["message"] == "只给你看这句。"


@pytest.mark.asyncio
async def test_broken_success_only_reply_cannot_be_converted_to_unverified_dialogue():
    plugin, state, event = make_plugin()
    job = pending(state, event)
    plugin.context.llm_generate.side_effect = [
        reply(action="tools", resume_id=job["task_id"]),
        reply(message="我改完了。", future_task="莫名其妙的任务"),
    ]
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"success_message":"我改完了。"'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["last_turn"]["status"] == "blocked"
    assert not any(
        call.args[0].get_plain_text() == "我改完了。"
        for call in event.send.await_args_list
    )
    assert state["future_task"] == job["task"]


@pytest.mark.asyncio
async def test_draft_title_can_change_without_claiming_a_body_revision(
    tmp_path, monkeypatch
):
    plugin, state, event = make_plugin()
    event.owner = plugin
    monkeypatch.setattr(works.StarTools, "get_data_dir", lambda _: tmp_path)
    tool = works.SaveWorkTool(event)
    saved = json.loads(await tool.call(None, "原名", "原文。", mode="draft"))
    raw = await tool.call(
        None, "新名", "原名\n\n原文。", mode="draft", work_id=saved["work_id"]
    )
    result = json.loads(raw)
    assert result["changed"] is False and result["title_changed"] is True
    assert state["work_library"][0]["title"] == "新名"
    assert Path(saved["path"]).read_text(encoding="utf-8") == "新名\n\n原文。"
    assert module.receipt_status(tool.name, raw) == "observed"


def test_draft_receipt_never_proves_final_delivery_even_without_a_contract():
    _, _, event = make_plugin()
    result = json.dumps(
        {
            "work_id": "id",
            "saved": True,
            "path": "draft.md",
            "status": "drafting",
            "changed": True,
        }
    )
    event.action_receipts = [
        {"tool": "autonomous_save_work", "status": "success", "result": result}
    ]
    event.checkpoint_task = "保存《风》草稿"
    assert module.execution_verdict(event, "save")[0] == "verified"
    event.checkpoint_task = "将草稿改完并保存为定稿"
    assert module.execution_verdict(event, "save")[0] != "verified"
    assert module.execution_verdict(event, "save", long_task=True)[0] != "verified"
    event.execution_contract = {
        "mode": "action",
        "steps": [
            {
                "goal": "保存成品定稿",
                "tools": ["autonomous_save_work"],
                "accept": "success",
            }
        ],
    }
    assert module.execution_verdict(event, "contract")[0] != "verified"


@pytest.mark.asyncio
async def test_tool_only_closing_uses_current_evidence_and_no_old_conversation():
    plugin, state, event = make_plugin()
    plugin.config.update(natural_task_closing=True, task_completion_message=True)
    old = "昨晚的盖饭已经聊完了。"
    plugin.prepare.return_value = (
        event,
        {"prompt": "persona"},
        "provider",
        [{"role": "assistant", "content": old}],
        "",
    )
    plugin.context.llm_generate.side_effect = [
        reply(action="tools", task="翻一下桌面上的清单"),
        SimpleNamespace(completion_text="清单有两行。"),
    ]

    async def run(**kwargs):
        event.action_receipts.append(
            {"tool": "lookup", "result": "本次清单有两行", "status": "success"}
        )
        return reply(message="")

    plugin.context.tool_loop_agent.side_effect = run
    await plugin.turn(event.unified_msg_origin)
    closing = plugin.context.llm_generate.await_args.kwargs
    assert old not in str(closing)
    assert "本次清单有两行" in str(closing)
    assert event.send.await_args.args[0].get_plain_text() == "清单有两行。"


@pytest.mark.asyncio
async def test_unsupported_guard_rewrite_cannot_replace_personal_words_or_write_private_notes():
    plugin, state, event = make_plugin()
    job = pending(state, event)
    event.owner = plugin
    event.send = module.AutonomousEvent.send.__get__(event)
    event.get_platform_name = lambda: "test"
    event.persona_id = "persona"
    event.message_obj = SimpleNamespace(message_id="test-01")
    event.memory_write_bridge = SimpleNamespace(
        record_bot_action=AsyncMock(), record_visible_turn=AsyncMock(return_value=True)
    )
    plugin.context.conversation_manager.get_conversation = AsyncMock(return_value=None)
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    message = "我在这儿，你慢慢来。"
    plugin.context.llm_generate.side_effect = [
        reply(
            action="tools",
            resume_id=job["task_id"],
            self_state={"interest": "我的小小秘密"},
        ),
        reply(claims=["你在赶路"], text="明天再说。"),
    ]
    plugin.context.tool_loop_agent.return_value = reply(
        message=message, self_state={"feeling": "一时的心情"}
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["last_turn"]["status"] == "blocked"
    assert plugin.context.send_message.await_args.args[1].get_plain_text() == message
    assert state["visible_dispatches"][-1]["text"] == message
    assert state["inner_life"]["feeling"]["text"] == "一时的心情"
    event.memory_write_bridge.record_visible_turn.assert_awaited_once()
    assert (
        event.memory_write_bridge.record_visible_turn.await_args.kwargs["content"]
        == message
    )
    calls = str(event.memory_write_bridge.record_bot_action.await_args_list) + str(
        event.memory_write_bridge.record_visible_turn.await_args_list
    )
    assert "一时的心情" not in calls and "我的小小秘密" not in calls


@pytest.mark.asyncio
async def test_chat_about_an_active_project_does_not_resume_its_checkpoint():
    plugin, state, event = make_plugin()
    job = pending(state, event)
    job["project_id"] = "p"
    state["projects"] = [
        {"id": "p", "title": "小说的开头", "goal": job["task"], "status": "active"}
    ]
    plugin.context.llm_generate.return_value = reply(action="chat", task=job["task"])
    plugin.context.tool_loop_agent.return_value = reply(
        message="我在想一个故事为什么会有开头。"
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["last_turn"]["status"] == "completed"
    assert "last_attempt_at" not in state["projects"][0]
    assert not state["execution_checkpoints"]["draft-one"].get("resume_count")
    assert (
        module.CHAT_PROMPT
        in plugin.context.tool_loop_agent.await_args.kwargs["system_prompt"]
    )
    event.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_shelving_private_writing_neither_retries_nor_prompts_a_status_message():
    plugin, state, event = make_plugin()
    job = pending(state, event)
    job["receipts"] = []
    plugin.context.llm_generate.return_value = reply(
        action="create", resume_id=job["task_id"]
    )
    plugin.context.tool_loop_agent.return_value = reply(
        message="", future_task="", self_state={"interest": "想换一支画笔"}
    )
    await plugin.turn(event.unified_msg_origin)
    plugin.context.tool_loop_agent.assert_awaited_once()
    assert state["execution_checkpoints"]["draft-one"]["shelved"]
    assert not state["future_task"]
    assert state["inner_life"]["interest"]["text"] == "想换一支画笔"
    event.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_plain_control_repair_never_publishes_private_notes():
    plugin, state, event = make_plugin()
    private = "只给自己留的这点小心情"
    raw = '{"self_state":{"feeling":"' + private + '"}'
    plugin.context.llm_generate.return_value = reply(
        message=private, self_state={"feeling": private}
    )
    assert module.visible_control_text(raw) == ""
    action = await plugin.control_output(
        SimpleNamespace(completion_text=raw), "provider", "action"
    )
    assert not action.get("message")
    assert action.get("self_state") == {"feeling": private}
    event.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_spoken_text_inside_a_wrapper_does_not_include_provider_reasoning():
    plugin, _, event = make_plugin()
    raw = reply(
        message={
            "content": "<think>我的内部想法</think>我刚想起你。",
            "format_marker": None,
        }
    )
    assert module.visible_control_text(raw.completion_text) == "我刚想起你。"
    result = await plugin.control_output(raw, "provider", "action", event)
    assert result["message"] == "我刚想起你。"
    plugin.context.llm_generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_explicitly_shelved_personal_task_needs_no_retry_or_failure_notice():
    plugin, state, event = make_plugin()
    job = pending(state, event)
    job["task"] = state["future_task"] = "整理照片并保存清单"
    job["receipts"] = []
    job["contract"]["steps"][0].update(goal="写清单", tools=["save_list"])
    plugin.context.llm_generate.return_value = reply(
        action="tools", resume_id=job["task_id"], future_task=""
    )
    plugin.context.tool_loop_agent.return_value = reply(message="", future_task=None)
    await plugin.turn(event.unified_msg_origin)
    plugin.context.tool_loop_agent.assert_awaited_once()
    assert state["execution_checkpoints"]["draft-one"]["shelved"]
    assert not state["future_task"]
    assert state["last_turn"]["status"] == "blocked"
    event.send.assert_not_awaited()


@pytest.mark.parametrize(
    "goal,passed",
    [
        ("改写草稿，暂不定稿", True),
        ("更新草稿，不用发送", True),
        ("保存为草稿，暂不发布，但需发给对方", False),
        ("修订草稿后定稿，不用发送", False),
    ],
)
def test_draft_proof_respects_what_the_task_actually_requires(goal, passed):
    _, _, event = make_plugin()
    event.action_receipts = [{"tool": "autonomous_save_work", "status": "success"}]
    event.checkpoint_task = goal
    assert (module.execution_verdict(event, "save")[0] == "verified") is passed
    event.execution_contract = {
        "mode": "action",
        "steps": [
            {"goal": goal, "tools": ["autonomous_save_work"], "accept": "success"}
        ],
    }
    assert (module.execution_verdict(event, "contract")[0] == "verified") is passed
