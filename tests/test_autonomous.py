import asyncio
import importlib.util
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp.types import CallToolResult, TextContent

from data.plugins.astrbot_plugin_autonomous_companion.diagnostics import (
    livingmemory_probe,
)

SPEC = importlib.util.spec_from_file_location(
    "data.plugins.astrbot_plugin_autonomous_companion.main",
    Path(__file__).parents[1] / "main.py",
)
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


def make_plugin():
    plugin = object.__new__(module.AutonomousCompanion)
    plugin.config = {"targets": ["test:FriendMessage:123"], "enabled": True}
    plugin.config["show_tool_calls"] = False
    plugin.config["ignore_budget_while_active"] = False
    plugin.config["general_execution_contract"] = False
    plugin.config["natural_task_closing"] = False
    # 默认关闭昼夜分池，让既有预算用例与真实时钟无关；分池与早报另有专门用例。
    plugin.config["split_night_budget"] = False
    plugin.config["morning_report_enabled"] = False
    plugin.logger = logging.getLogger("test")
    plugin.stopping = False
    plugin.revisions = {}
    plugin.running = {}
    plugin.chat_tasks = {}
    plugin.inbound_evidence = {}
    plugin.chat_note_evidence = {}
    plugin.chat_note_conversation_ids = {}
    plugin.chat_note_tasks = {}
    plugin.chat_note_retry_after = {}
    plugin.chat_note_last_added = {}
    plugin.note_impression_tasks = {}
    plugin.note_impression_revisions = {}
    plugin.busy = {}
    plugin.save = AsyncMock()
    plugin.context = SimpleNamespace(
        get_all_stars=lambda: [],
        get_config=lambda *_: {"provider_settings": {"show_tool_use_status": False}},
        register_web_api=lambda *args: None,
        platform_manager=SimpleNamespace(platform_insts=[]),
        conversation_manager=SimpleNamespace(
            get_curr_conversation_id=AsyncMock(return_value="cid")
        ),
        llm_generate=AsyncMock(),
        tool_loop_agent=AsyncMock(),
        send_message=AsyncMock(return_value=True),
    )
    state = plugin.new_state()
    plugin.states = {"test:FriendMessage:123": state}
    event = SimpleNamespace(
        unified_msg_origin="test:FriendMessage:123",
        revision=0,
        cid="cid",
        state=state,
        send=AsyncMock(),
        session="test:FriendMessage:123",
        deliveries=0,
        clear_result=lambda: None,
        plugins_name=None,
        get_sender_id=lambda: "123",
        get_sender_name=lambda: "朋友",
        get_self_id=lambda: "999",
        get_message_str=lambda: "在",
        get_extra=lambda *_: False,
    )
    plugin.prepare = AsyncMock(
        return_value=(event, {"prompt": "persona"}, "provider", [], "memory")
    )
    plugin.tools = lambda *_: module.ToolSet()
    return plugin, state, event


@pytest.mark.asyncio
async def test_generated_image_archive_survives_producer_offline(tmp_path, monkeypatch):
    import base64

    from data.plugins.astrbot_plugin_autonomous_companion import library

    monkeypatch.setattr(library.StarTools, "get_data_dir", lambda _: tmp_path)
    raw = b"\x89PNG\r\n\x1a\nimage-bytes"
    reader = AsyncMock(
        return_value="data:image/png;base64," + base64.b64encode(raw).decode()
    )
    original = library.read_library_image
    monkeypatch.setattr(library, "read_library_image", reader)
    state = {
        "work_library": [
            {
                "id": "image",
                "kind": "image",
                "url": "http://127.0.0.1:8188/view?filename=x.png",
            }
        ]
    }
    await library.archive_library_images(state, "http://127.0.0.1:8188", {"image"})
    item = state["work_library"][0]
    assert Path(item["path"]).read_bytes() == raw
    assert item["archive_status"] == "saved"
    monkeypatch.setattr(library, "read_library_image", original)
    assert (
        await original(state, "image", "http://offline.invalid")
        == "data:image/png;base64," + base64.b64encode(raw).decode()
    )


@pytest.mark.asyncio
async def test_semantic_cancel_tool_stops_selected_task_and_preserves_unrelated_work():
    plugin, state, event = make_plugin()
    event.get_extra = lambda key: None
    event.get_message_str = lambda: "网络已经好了，这个以后不用折腾了"
    task = "复测8.8.8.8延迟"
    state["future_task"] = task
    state["execution_checkpoints"] = {
        "ping": {"task": task, "pending": True},
        "story": {"task": "写故事", "pending": True},
    }
    listed = json.loads(await plugin.autonomous_task_control(event, "list", []))
    selected = next(item for item in listed["tasks"] if item["task"] == task)
    result = json.loads(
        await plugin.autonomous_task_control(
            event, "cancel", [selected["id"]], "这个以后不用折腾了"
        )
    )
    assert result["ok"]
    assert not state["future_task"]
    assert not state["execution_checkpoints"]["ping"]["pending"]
    assert state["execution_checkpoints"]["story"]["pending"]
    assert state["cancelled_tasks"]


@pytest.mark.asyncio
async def test_cancel_tool_requires_current_user_evidence_and_known_handles():
    plugin, state, event = make_plugin()
    event.get_extra = lambda key: None
    event.get_message_str = lambda: "你好"
    state["future_task"] = "task"
    result = json.loads(
        await plugin.autonomous_task_control(event, "cancel", ["invented"], "别做了")
    )
    assert not result["ok"] and state["future_task"] == "task"


@pytest.mark.parametrize(
    "text", ["不要再测了", "不用复测了", "别测试了", "停止ping", "测试取消"]
)
def test_explicit_stop_testing_removes_old_checkpoint(text):
    from data.plugins.astrbot_plugin_autonomous_companion.cancellations import (
        cancel_from_user_text,
        cancelled_match,
    )

    task = "复测到8.8.8.8的延迟与抖动，对比15:03结果"
    state = {
        "future_task": task,
        "execution_checkpoint": {"task": task},
        "execution_checkpoints": {
            "test": {"task": task, "pending": True},
            "story": {"task": "写小说", "pending": True},
        },
    }
    assert cancel_from_user_text(state, text)
    assert not state["future_task"]
    assert "execution_checkpoint" not in state
    assert "test" not in state["execution_checkpoints"]
    assert "story" in state["execution_checkpoints"]
    assert cancelled_match(state, task)


def test_testing_question_does_not_cancel_existing_work():
    from data.plugins.astrbot_plugin_autonomous_companion.cancellations import (
        cancel_from_user_text,
    )

    state = {"future_task": "复测8.8.8.8延迟"}
    assert not cancel_from_user_text(state, "测试结果怎么样？")
    assert state["future_task"]


@pytest.mark.asyncio
async def test_library_manual_add_archive_restore_preserves_original(tmp_path):
    plugin, state, event = make_plugin()
    page = module.CompanionPageAPI(plugin)
    path = tmp_path / "original.txt"
    path.write_text("source", encoding="utf-8")
    state["work_library"] = [
        {
            "id": "original",
            "kind": "text",
            "title": "Original",
            "path": str(path),
            "content_hash": "hash",
        }
    ]
    await page.perform(
        {"umo": event.unified_msg_origin, "action": "work_archive", "ids": ["original"]}
    )
    assert state["library_archived"]["hash:hash"]
    assert path.read_text(encoding="utf-8") == "source"
    await page.perform(
        {"umo": event.unified_msg_origin, "action": "work_restore", "ids": ["original"]}
    )
    assert not state["library_archived"]
    await page.perform(
        {
            "umo": event.unified_msg_origin,
            "action": "work_add_text",
            "title": "Manual",
            "content": "body",
        }
    )
    await page.perform(
        {
            "umo": event.unified_msg_origin,
            "action": "work_add_text",
            "title": "Manual",
            "content": "body",
        }
    )
    assert len(state["work_library"]) == 2


@pytest.mark.parametrize("copies", [1, 2, 3])
def test_title_prefixed_local_text_matches_synced_body(tmp_path, copies):
    from data.plugins.astrbot_plugin_autonomous_companion.library import (
        refresh_text_fingerprints,
    )

    path = tmp_path / "chapter.txt"
    path.write_text("短篇·第一段\n\n" * copies + "实际正文", encoding="utf-8")
    state = {
        "work_library": [
            {"id": "local", "title": "短篇·第一段", "kind": "text", "path": str(path)},
            {
                "id": "remote",
                "title": "短篇·第一段",
                "kind": "text",
                "inline_content": "实际正文",
            },
        ]
    }
    refresh_text_fingerprints(state)
    assert (
        state["work_library"][0]["content_hash"]
        == state["work_library"][1]["content_hash"]
    )


def test_compile_chapters_orders_deduplicates_and_rejects_conflicts(
    tmp_path, monkeypatch
):
    from data.plugins.astrbot_plugin_autonomous_companion import compiled_work

    monkeypatch.setattr(compiled_work.StarTools, "get_data_dir", lambda _: tmp_path)
    state = {
        "work_library": [
            {
                "id": "two",
                "title": "短篇·第二段",
                "kind": "text",
                "inline_content": "结尾",
            },
            {
                "id": "one",
                "title": "短篇·第一段",
                "kind": "text",
                "inline_content": "开头",
            },
            {
                "id": "duplicate",
                "title": "短篇·第一段",
                "kind": "text",
                "inline_content": "短篇·第一段\n\n开头",
            },
        ]
    }
    result = compiled_work.compile_chapters(state, "session", "短篇")
    text = Path(result["path"]).read_text(encoding="utf-8")
    assert text.index("开头") < text.index("结尾")
    assert text.count("开头") == 1
    assert (
        compiled_work.compile_chapters(state, "session", "短篇")["id"] == result["id"]
    )
    state["work_library"].append(
        {
            "id": "conflict",
            "title": "短篇·第二段",
            "kind": "text",
            "inline_content": "另一个结尾",
        }
    )
    with pytest.raises(ValueError, match="不同版本"):
        compiled_work.compile_chapters(state, "session", "短篇")
    with pytest.raises(ValueError, match="至少"):
        compiled_work.compile_chapters(
            state, "session", "短篇", ["two", "conflict"][:1]
        )
    state["work_library"].append(
        {
            "id": "three",
            "title": "短篇·第三段",
            "kind": "text",
            "inline_content": "第三段",
        }
    )
    with pytest.raises(ValueError, match="缺号"):
        compiled_work.compile_chapters(state, "session", "短篇", ["one", "three"])


def test_compile_mixed_manuscript_keeps_draft_and_requires_version_selection(
    tmp_path, monkeypatch
):
    from data.plugins.astrbot_plugin_autonomous_companion import compiled_work

    monkeypatch.setattr(compiled_work.StarTools, "get_data_dir", lambda _: tmp_path)
    state = {
        "work_library": [
            {
                "id": "draft",
                "kind": "text",
                "title": "长篇",
                "status": "drafting",
                "inline_content": "长篇\n\n# 长篇\n\n## 第一节 出发\n原文一\n\n## 第二节 路上\n原文二",
            },
            {
                "id": "old",
                "kind": "text",
                "title": "长篇",
                "inline_content": "## 第二节 路上\n另一版本",
            },
            {
                "id": "three",
                "kind": "text",
                "title": "长篇·第三章 抵达",
                "inline_content": "原文三",
            },
        ]
    }
    with pytest.raises(ValueError, match="不同版本"):
        compiled_work.compile_chapters(state, "session", "长篇")
    receipt = compiled_work.compile_chapters(
        state, "session", "长篇", ["draft", "three"]
    )
    text = Path(receipt["path"]).read_text(encoding="utf-8")
    assert receipt["chapters"] == 3
    assert text.index("原文一") < text.index("原文二") < text.index("原文三")
    assert state["work_library"][-1]["status"] == "drafting"
    assert not state.get("library_archived")


def test_reconcile_only_exact_saved_chapters(tmp_path):
    from data.plugins.astrbot_plugin_autonomous_companion.checkpoint import (
        reconcile_saved_chapters,
    )

    path = tmp_path / "novel.md"
    path.write_text("正文", encoding="utf-8")
    title = "长篇·第四章 最后一页"
    receipt = {
        "tool": "autonomous_save_work",
        "status": "observed",
        "result": json.dumps(
            {"saved": True, "work_id": "four", "path": str(path), "title": title}
        ),
    }
    tasks = [
        "保存第四章草稿",
        "保存第五章草稿",
        "保存《别的作品·第四章》草稿",
        "保存第四章草稿并发送",
    ]
    records = {
        task: {"task": task, "cid": "cid", "pending": True, "receipts": [receipt]}
        for task in tasks
    }
    state = {
        "execution_checkpoints": records,
        "future_task": tasks[0],
        "work_library": [
            {
                "id": "four",
                "title": title,
                "kind": "text",
                "path": str(path),
                "producer": "autonomous_save_work",
            }
        ],
    }
    assert reconcile_saved_chapters(state, "other") == []
    assert reconcile_saved_chapters(state, "cid") == tasks[:1]
    assert state["future_task"] == ""
    assert [r["pending"] for r in records.values()] == [False, True, True, True]
    records[tasks[0]]["pending"] = True
    path.unlink()
    assert reconcile_saved_chapters(state, "cid") == []


@pytest.mark.asyncio
async def test_save_only_round_rejects_wrong_chapter_before_touching_files():
    plugin, state, event = make_plugin()
    event.owner = plugin
    event.checkpoint_task = "保存第四章草稿"
    wrapped = module.BudgetTool(module.SaveWorkTool(event), event)
    replies = [
        reply
        async for reply in wrapped.call(
            None, title="长篇·第五章 新章", content="正文", mode="draft"
        )
    ]
    assert json.loads(replies[0])["saved"] is False
    assert not state.get("saved_works")


@pytest.mark.asyncio
async def test_save_work_cannot_overwrite_manuscript_with_new_chapter(
    tmp_path, monkeypatch
):
    from data.plugins.astrbot_plugin_autonomous_companion import works

    plugin, _, event = make_plugin()
    event.owner = plugin
    monkeypatch.setattr(works.StarTools, "get_data_dir", lambda _: tmp_path)
    tool = works.SaveWorkTool(event)
    saved = json.loads(
        await tool.call(None, title="长篇", content="## 第一节\n原文", mode="draft")
    )
    original = Path(saved["path"]).read_bytes()
    for mode in ("draft", "final"):
        with pytest.raises(ValueError, match="不同章节"):
            await tool.call(
                None,
                title="长篇·第二章 新章",
                content="新章",
                mode=mode,
                work_id=saved["work_id"],
            )
    assert Path(saved["path"]).read_bytes() == original


@pytest.mark.asyncio
async def test_read_work_is_scoped_to_indexed_text_and_reads_manuscript_by_id(
    tmp_path, monkeypatch
):
    import hashlib

    from data.plugins.astrbot_plugin_autonomous_companion import compiled_work, works

    plugin, state, event = make_plugin()
    event.owner = plugin
    monkeypatch.setattr(works.StarTools, "get_data_dir", lambda _: tmp_path)
    monkeypatch.setattr(compiled_work.StarTools, "get_data_dir", lambda _: tmp_path)
    root = (
        tmp_path
        / "works"
        / hashlib.sha256(event.unified_msg_origin.encode()).hexdigest()[:16]
    )
    root.mkdir(parents=True)
    chapters = []
    for n, title in enumerate(("三厘米·第一章 序", "三厘米·第二章 岸"), 1):
        path = root / f"chapter-{n}.txt"
        path.write_text(f"{title}\n\n原文第{n}章。", encoding="utf-8")
        module.register_local_work(
            state, str(path), "autonomous_save_work", title, status="finished"
        )
        chapters.append(state["work_library"][-1]["id"])
    duplicate_path = root / "chapter-2-older.txt"
    duplicate_path.write_text("三厘米·第二章 旧版\n\n不同的旧稿。", encoding="utf-8")
    module.register_local_work(
        state,
        str(duplicate_path),
        "autonomous_save_work",
        "三厘米·第二章 旧版",
        status="drafting",
    )
    outside = tmp_path / "private.txt"
    outside.write_text("not indexed", encoding="utf-8")

    reader = works.ReadWorkTool(event)
    listed = json.loads(await reader.call(None, query="三厘米"))
    assert set(chapters).issubset({row["work_id"] for row in listed["works"]})
    body = json.loads(await reader.call(None, work_id=chapters[0]))
    assert body["content"].endswith("原文第1章。")
    assert "not indexed" not in json.dumps(listed)
    assert not json.loads(await reader.call(None, query="private"))["works"]
    assert not json.loads(await reader.call(None, work_id="../private.txt"))["ok"]
    with pytest.raises(ValueError, match="存在不同版本"):
        module.compile_chapters(state, event.unified_msg_origin, "三厘米")


@pytest.mark.asyncio
async def test_read_work_only_exposes_shareable_foreign_manuscripts(
    tmp_path, monkeypatch
):
    import hashlib

    from data.plugins.astrbot_plugin_autonomous_companion import works

    plugin, state, event = make_plugin()
    event.owner = plugin
    source = "test:FriendMessage:other"
    source_state = plugin.states[source] = plugin.new_state()
    monkeypatch.setattr(works.StarTools, "get_data_dir", lambda _: tmp_path)
    folder = tmp_path / "works" / hashlib.sha256(source.encode()).hexdigest()[:16]
    folder.mkdir(parents=True)
    ids = {}
    for title, status in (
        ("定稿", "finished"),
        ("草稿", "drafting"),
        ("归档", "finished"),
        ("目录外", "finished"),
        ("已移出", "finished"),
    ):
        path = (tmp_path if title == "目录外" else folder) / f"{title}.txt"
        path.write_text(f"{title}\n\n可核对的原文。", encoding="utf-8")
        module.register_local_work(
            source_state, str(path), "autonomous_save_work", title, status=status
        )
        ids[title] = source_state["work_library"][-1]["id"]
    source_state["library_archived"] = {"id:" + ids["归档"]: True}
    source_state["library_removed"] = {ids["已移出"]: True}

    reader = works.ReadWorkTool(event)
    lookup = json.loads(await reader.call(None, query="《定稿》"))
    assert [row["work_id"] for row in lookup["works"]] == [ids["定稿"]]
    assert lookup["works"][0]["shared_from_other_session"]
    body = json.loads(await reader.call(None, work_id=ids["定稿"], offset=4))
    assert body["content"] == "可核对的原文。"
    for title in ("草稿", "归档", "目录外", "已移出"):
        assert not json.loads(await reader.call(None, query=title))["works"]
        assert not json.loads(await reader.call(None, work_id=ids[title]))["ok"]
    state["library_archived"] = {"id:" + ids["定稿"]: True}
    assert not json.loads(await reader.call(None, work_id=ids["定稿"]))["ok"]


def test_legacy_conversational_share_action_checkpoints_are_retired():
    from data.plugins.astrbot_plugin_autonomous_companion.checkpoint import (
        next_checkpoint,
        retire_legacy_share_checkpoints,
    )

    titles = (
        "分享今天写的短文《下午三点以后》，作为自己的近况",
        "分享刚写好的《下午三点以后》，换掉反复提的调色话题",
        "分享已定稿的短文《下午三点以后》",
    )
    records = {
        str(i): {
            "task": title,
            "pending": True,
            "cid": "cid",
            "contract": {"mode": "action"},
        }
        for i, title in enumerate(titles)
    }
    other = {"task": "分享《成稿》后发送邮件", "pending": True, "cid": "cid"}
    state = {
        "execution_checkpoints": {**records, "other": other},
        "execution_checkpoint": dict(records["0"]),
        "future_task": titles[0],
    }
    assert next_checkpoint(state, "cid") is other
    retire_legacy_share_checkpoints(state)
    assert all(not record["pending"] for record in records.values())
    assert not state["execution_checkpoint"]["pending"]
    assert not state["future_task"]
    assert other["pending"]


@pytest.mark.asyncio
async def test_finalizing_chapters_automatically_updates_one_visible_collection(
    tmp_path, monkeypatch
):
    from data.plugins.astrbot_plugin_autonomous_companion import works

    plugin, state, event = make_plugin()
    event.owner = plugin
    monkeypatch.setattr(works.StarTools, "get_data_dir", lambda _: tmp_path)
    tool = works.SaveWorkTool(event)
    one = json.loads(await tool.call(None, title="长篇·第一章 起点", content="原文一"))
    three = json.loads(
        await tool.call(None, title="长篇·第三章 路上", content="原文三", mode="draft")
    )
    assert not any(row.get("compilation") for row in state["work_library"])
    two = json.loads(await tool.call(None, title="长篇·第二章 出发", content="原文二"))
    first = next(
        row for row in state["work_library"] if row.get("finished_chapter_collection")
    )
    assert first["chapter_count"] == 2
    assert first["status"] != "finished"
    assert "原文三" not in Path(first["path"]).read_text(encoding="utf-8")
    assert "id:" + three["work_id"] not in state["library_archived"]
    await tool.call(
        None, title="长篇·第三章 路上", content="原文三", work_id=three["work_id"]
    )
    visible = [
        row
        for row in state["work_library"]
        if "id:" + row["id"] not in state["library_archived"]
    ]
    assert len(visible) == 1
    assert visible[0]["chapter_count"] == 3
    assert set(visible[0]["chapter_ids"]) == {
        one["work_id"],
        two["work_id"],
        three["work_id"],
    }
    assert all(Path(row["path"]).is_file() for row in (one, two, three, first))


@pytest.mark.asyncio
async def test_completed_project_stops_requested_extra_chapter():
    plugin, state, event = make_plugin()
    state["projects"] = [
        {
            "id": "story",
            "title": "Station story",
            "status": "active",
            "next_step": "write ending",
        }
    ]
    state["manual_plan"] = "finish Station story"
    state["manual_project_id"] = "story"
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "message": "",
                "summary": "ending written",
                "continue_after_seconds": 90,
                "next_task": "write another chapter",
                "future_task": "continue story",
                "project_updates": [
                    {
                        "id": "story",
                        "status": "completed",
                        "next_step": "",
                        "progress": "complete ending",
                    }
                ],
            }
        )
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["projects"][0]["status"] == "completed"
    assert (
        not state["next_task"] and not state["future_task"] and not state["manual_plan"]
    )


@pytest.mark.asyncio
async def test_next_chat_round_sees_actual_dispatch_even_without_history_or_journal():
    from data.plugins.astrbot_plugin_autonomous_companion.dialogue_context import (
        remember_dispatch,
    )

    plugin, state, event = make_plugin()
    remember_dispatch(event, "不催了，明天再看也行。")
    state["journal"] = [{"action": "tool_result", "summary": "noise"}] * 16
    state["manual_plan"] = "连续骚扰对方"
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"先接着做点自己的事。","summary":"自然交流"}'
    )
    await plugin.turn(event.unified_msg_origin)
    prompt = plugin.context.tool_loop_agent.call_args.kwargs["prompt"]
    assert "不催了，明天再看也行。" in prompt
    assert "最后一条发言来自你" in prompt
    assert "不要马上催看" not in prompt


@pytest.mark.asyncio
async def test_autonomous_chat_keeps_its_own_words_wish_and_continuation():
    plugin, state, event = make_plugin()
    umo = event.unified_msg_origin
    heard = "我刚看错了，这几张才是那只猫。"
    previous = "那只猫的尾巴是白的。"
    history = [
        {"role": "user", "content": "这几张才是它哦"},
        {"role": "assistant", "content": heard},
        {"role": "assistant", "content": previous},
    ]
    state.update(
        last_inbound=time.time() - 600,
        last_inbound_cid=event.cid,
        next_task="聊聊猫",
        future_task="聊聊猫",
        speak_wish="还想听听猫的事",
        window_end=time.time() + 300,
    )
    module.remember_dispatch(event, previous)
    for action in ("dispatch_attempt", "dispatched"):
        plugin.journal(state, action, previous)
    module.record_evidence(state, "dispatch", previous)
    plugin.prepare.return_value = (event, {}, "provider", history, "")
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.context.conversation_manager.get_conversation = AsyncMock(return_value=None)
    event.owner = plugin
    event.send = module.AutonomousEvent.send.__get__(event)
    decision = SimpleNamespace(
        completion_text='{"action":"chat","task":"聊聊猫","future_task":"再说一次","next_check_minutes":5,"next_speak_minutes":5}'
    )
    draft = "这回认准啦，以后不会再把别的猫当成它了。"
    plugin.context.llm_generate.return_value = decision
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "message": draft,
                "summary": "已告诉对方",
                "next_task": "再解释一次",
                "continue_after_seconds": 45,
                "future_task": "下次继续解释",
                "next_speak_minutes": 5,
                "speak_wish": draft,
            }
        )
    )
    await plugin.turn(umo)
    plugin.context.send_message.assert_awaited_once()
    plugin.context.llm_generate.assert_awaited_once()
    assert state["last_turn"]["status"] == "completed"
    assert state["last_decision"]["action"] == "chat"
    assert state["next_task"] == "再解释一次"
    assert 0 < state["next_due"] - time.time() <= 45
    assert state["future_task"] == "下次继续解释"
    assert state["speak_schedule"] and state["speak_wish"] == draft
    assert not state.get("execution_checkpoints") and not state.get(
        "execution_checkpoint"
    )
    assert [item["text"] for item in state["visible_dispatches"]] == [previous, draft]
    for call in (
        plugin.context.llm_generate.await_args_list[0],
        plugin.context.tool_loop_agent.await_args,
    ):
        assert previous not in call.kwargs["prompt"]
        assert previous in str(call.kwargs["contexts"])
        assert "旧话题只有具体新进展" not in call.kwargs["prompt"]
        assert "核对这次主动发言是否重复" not in call.kwargs["system_prompt"]


@pytest.mark.asyncio
async def test_followup_preserves_an_intentional_repeated_paragraph_before_splitting():
    plugin, state, event = make_plugin()
    event.owner = plugin
    event.send = module.AutonomousEvent.send.__get__(event)
    plugin.config["proactive_segment_interval_ms"] = 0
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.context.conversation_manager.get_conversation = AsyncMock(return_value=None)
    older = "你可以先用现成的茶粉试一杯，看看甜度。"
    latest = "如果你嫌甜，第二杯直接把水加到两倍。\n\n也可以拿冰块来调浓度。"
    history = [
        {"role": "user", "content": "茶粉要怎么冲？"},
        {"role": "assistant", "content": older},
    ]
    plugin.prepare.return_value = (event, {}, "provider", history, "")
    plugin.context.llm_generate.side_effect = [
        SimpleNamespace(completion_text='{"action":"chat","task":"补充比例"}'),
        SimpleNamespace(completion_text='{"claims":[],"text":"随意改写"}'),
    ]
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text=json.dumps({"message": older + "\n\n" + latest})
    )
    await plugin.turn(event.unified_msg_origin)
    assert plugin.context.llm_generate.await_count == 2
    check = json.loads(plugin.context.llm_generate.await_args.kwargs["prompt"])
    assert check == {"draft": older + "\n\n" + latest, "latest_user_message": ""}
    assert [row["text"] for row in state["visible_dispatches"]] == [
        older,
        *latest.split("\n\n"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["manual", "appointment", "chat"])
async def test_repeat_is_not_a_veto_on_chat_reminders_or_manual_requests(kind):
    plugin, state, event = make_plugin()
    text = "记得带伞。"
    module.remember_dispatch(event, text)
    if kind == "manual":
        state["manual_plan"] = "聊天"
    elif kind == "appointment":
        state["appointments"] = [
            {
                "id": "a",
                "title": "带伞",
                "status": "pending",
                "due_at": time.time() + 180,
            }
        ]
    else:
        state["future_task"] = "整理故事草稿"
        state["speak_wish"] = "问下周想看的电影"
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"chat","task":"打招呼"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text=json.dumps({"message": text})
    )
    await plugin.turn(event.unified_msg_origin)
    event.send.assert_awaited_once()
    assert event.send.await_args.args[0].chain[0].text == text
    assert plugin.context.llm_generate.await_count == (0 if kind == "manual" else 1)
    if kind == "chat":
        assert state["future_task"] == "整理故事草稿"
        assert state["speak_wish"] == "问下周想看的电影"


def test_only_missing_dispatches_from_this_exchange_supplement_history():
    _, state, event = make_plugin()
    answer = "刚才看到的是一只黑猫。"
    module.remember_dispatch(event, answer)
    assert answer not in module.dispatched_context(state, "other", [])
    assert answer in module.dispatched_context(state, event.cid, [])
    history = [{"role": "assistant", "content": answer}]
    assert answer not in module.dispatched_context(state, event.cid, history)
    state["last_inbound"] = time.time() + 1
    history.append({"role": "user", "content": "刚刚说的是什么猫来着？"})
    supplement = module.dispatched_context(state, event.cid, history)
    assert "最后一条发言来自对方" in supplement and answer not in supplement
    state["last_inbound"] = 0
    state["visible_dispatches"][0]["at"] -= 3 * 86400
    assert answer not in module.dispatched_context(state, event.cid, [])


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["chat", "create", "silent"])
async def test_ordinary_chat_does_not_inherit_work_instructions_or_project_archives(
    action, monkeypatch
):
    plugin, state, event = make_plugin()
    plugin.config["extra_prompt"] = "按我们自己的习惯说话"
    monkeypatch.setattr(
        module,
        "load_skill_context",
        AsyncMock(return_value=("FULL_SKILL_GUIDE", ["working_skill"])),
    )
    state["projects"] = [
        {
            "id": "a",
            "title": "进行中的书",
            "status": "active",
            "next_step": "看第二章",
            "progress": "当前草稿正文",
            "artifact": "local-work-1",
            "history": [{"progress": "上个版本的长稿" * 200}],
        },
        {
            "id": "p",
            "title": "暂停的稿件",
            "status": "paused",
            "history": [{"progress": "很久以前的内容" * 200}],
        },
    ]
    state["stalls"] = {"old": {"reason": "历史错误" * 200, "until": 0}}
    state["task_failures"] = {
        "很早以前的任务": {"reason": "历史错误", "at": time.time()}
    }
    state["future_task"] = "本周整理车票"
    state["cancelled_tasks"] = [{"text": "已取消的旧请求" * 100, "at": time.time()}]
    state["speak_wish"] = "这件事我一直记得。"
    module.remember_dispatch(event, state["speak_wish"])
    plugin.today_record(state, "tool", "旧调用里的内容")
    decision = {"action": action, "task": "还惦记之前的事"}
    if action == "create":
        decision.update(project_id="a", task="接着写书")
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps(decision)
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"还想聊那件事。"}'
    )
    await plugin.turn(event.unified_msg_origin)
    choice = plugin.context.llm_generate.await_args.kwargs
    assert "进行中的书" in choice["prompt"] and "working_skill" in choice["prompt"]
    assert (
        "当前草稿正文" not in choice["prompt"]
        and "FULL_SKILL_GUIDE" not in choice["system_prompt"]
    )
    assert "这件事我一直记得。" in choice["prompt"]
    assert state["speak_wish"] == "这件事我一直记得。"
    assert (
        state["projects"][1]["status"] == "paused" and state["projects"][0]["history"]
    )
    calls = [choice]
    if action == "silent":
        event.send.assert_not_awaited()
        plugin.context.tool_loop_agent.assert_not_awaited()
    else:
        run = plugin.context.tool_loop_agent.await_args.kwargs
        calls.append(run)
        if action == "create":
            assert "当前草稿正文" in run["prompt"] and "local-work-1" in run["prompt"]
            assert "FULL_SKILL_GUIDE" in run["system_prompt"]
        else:
            assert (
                "进行中的书" not in run["prompt"]
                and "旧调用里的内容" not in run["prompt"]
            )
            assert "FULL_SKILL_GUIDE" not in run["system_prompt"]
            assert module.CHAT_PROMPT in run["system_prompt"]
            assert module.PLANNING_PROMPT not in run["system_prompt"]
            assert "模板工具连接情况" not in run["prompt"]
            event.send.assert_awaited_once()
    for call in calls:
        assert call["system_prompt"].startswith("persona")
        assert "按我们自己的习惯说话" in call["prompt"] and "memory" in call["prompt"]
        for leak in (
            "暂停的稿件",
            "上个版本的长稿",
            "很久以前的内容",
            "历史错误",
            "已取消的旧请求",
            "很早以前的任务",
            "优先参考最久未尝试的项目",
            "没有新东西就沉默",
        ):
            assert leak not in call["prompt"]


@pytest.mark.asyncio
@pytest.mark.parametrize("with_task", [False, True])
async def test_spontaneous_chat_can_mention_an_action_without_becoming_a_tool_task(
    with_task,
):
    plugin, state, event = make_plugin()
    plugin.config["general_execution_contract"] = True
    thought = "想聊聊画一张画的感觉"
    decision = {"action": "chat", "task" if with_task else "reason": thought}
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps(decision)
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"啊，我又想起这事了。"}'
    )
    event.owner = plugin
    event.send = module.AutonomousEvent.send.__get__(event)
    plugin.context.conversation_manager.get_conversation = AsyncMock(return_value=None)
    await plugin.turn(event.unified_msg_origin)
    plugin.context.llm_generate.assert_awaited_once()
    plugin.context.tool_loop_agent.assert_awaited_once()
    request = plugin.context.tool_loop_agent.await_args.kwargs
    assert (
        thought in request["prompt"] and module.CHAT_PROMPT in request["system_prompt"]
    )
    assert not state.get("task_failures") and not state.get("execution_checkpoints")
    assert state["visible_dispatches"][-1]["text"] == "啊，我又想起这事了。"


@pytest.mark.asyncio
async def test_morning_proactive_round_marks_last_night_as_history(monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion import dialogue_context

    tz = timezone(timedelta(hours=8))
    current = datetime(2026, 11, 23, 10, 53, tzinfo=tz)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return current if tz is None else current.astimezone(tz)

    monkeypatch.setattr(dialogue_context, "datetime", Clock)
    plugin, state, event = make_plugin()
    state["last_inbound"] = datetime(2026, 11, 22, 23, 57, tzinfo=tz).timestamp()
    state["future_task"] = "问哥哥能不能加双蛋"
    history = [
        {"role": "assistant", "content": "哥哥快带我去吃烧鸭饭"},
        {"role": "user", "content": "走走"},
        {"role": "assistant", "content": "那我出门等哥哥啦"},
    ]
    plugin.prepare.return_value = (event, {"prompt": "小凌"}, "provider", history, "")
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"chat","task":"换个贴合当下的新话题"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"","summary":"没有合适的话，先不发"}'
    )

    await plugin.turn(event.unified_msg_origin)

    for call in (
        plugin.context.llm_generate.call_args,
        plugin.context.tool_loop_agent.call_args,
    ):
        assert call.kwargs["contexts"] == history
        assert call.kwargs["prompt"].startswith(
            "【现实时间】2026-11-23T10:53:00+08:00（星期一"
        )
        assert "距今 10 小时 56 分钟，不是今天的消息" in call.kwargs["prompt"]
        assert "新的主动轮，不在旧续行窗口内" in call.kwargs["prompt"]
        assert "共同经历以确实发生过的事为准" in call.kwargs["system_prompt"]
        assert module.AUTONOMOUS_DIALOGUE_PROMPT in call.kwargs["system_prompt"]
    event.send.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "share",
        "skip",
        "quiet",
        "invented",
        "uncertain",
        "stale",
        "no_receipt",
        "missing_fields",
    ],
)
async def test_optional_work_sharing_uses_existing_chat_and_dispatch_receipts(
    tmp_path, monkeypatch, case
):
    import hashlib

    from data.plugins.astrbot_plugin_autonomous_companion import outbox

    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    monkeypatch.setattr(outbox.StarTools, "get_data_dir", lambda _: tmp_path)
    folder = tmp_path / "works" / hashlib.sha256(origin.encode()).hexdigest()[:16]
    folder.mkdir(parents=True)
    for title, status in (
        ("成稿", "finished"),
        ("私稿", "drafting"),
        ("归档", "finished"),
    ):
        path = folder / f"{title}.txt"
        path.write_text(title + "\n\n原文里的那一句。", encoding="utf-8")
        module.register_local_work(
            state, str(path), "autonomous_save_work", title, status=status
        )
    work, _, archived = state["work_library"]
    state["library_archived"] = {"id:" + archived["id"]: True}
    decision = {"action": "chat", "task": "随便聊几句"}
    if case == "quiet":
        decision["notify"] = False
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps(decision)
    )
    if case in {"stale", "missing_fields"}:
        goal = "分享《成稿》全文"
        decision.update(action="tools", task=goal)
        plugin.context.llm_generate.return_value.completion_text = json.dumps(decision)
        state["execution_checkpoints"] = {
            "old": {
                "task_id": "old",
                "task": goal,
                "cid": event.cid,
                "pending": True,
                "contract": {"mode": "reply", "steps": []},
                "receipts": [{"tool": "read_template_doc", "status": "interrupted"}],
            }
        }
        state["future_task"] = goal
    result = {"message": "", "summary": "模型声称已分享全文"}
    if case not in {"skip", "missing_fields"}:
        result.update(
            message="《成稿》里这句我还挺喜欢的。",
            share_work_id=work["id"],
            share_mode="full" if case == "stale" else "excerpt",
            share_excerpt="自己编的一句" if case == "invented" else "原文里的那一句。",
        )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text=json.dumps(result)
    )

    async def send(chain, *, outcome):
        outcome.segments = [chain]
        if case == "uncertain":
            outcome.uncertain = True
        elif case != "no_receipt":
            outcome.sent = [chain.chain[0].text]
        return outcome

    event.send.side_effect = send
    await plugin.turn(origin)
    decision_prompt = plugin.context.llm_generate.call_args.kwargs["prompt"]
    assert "作品库定稿，可选话题" in decision_prompt
    assert "私稿" not in decision_prompt and "归档" not in decision_prompt
    assert not state.get("outbox")
    if case in {"stale", "missing_fields"}:
        assert state["last_turn"]["action"] == "chat"
        assert not state["future_task"]
        assert module.next_checkpoint(state, event.cid) is None
    if case != "skip":
        assert "模型声称" not in state["last_turn"]["summary"]
    if case in {"share", "uncertain", "stale", "no_receipt"}:
        chain = event.send.call_args.args[0]
        assert chain.chain[0].text.endswith("\n\n原文里的那一句。")
        actual = state["work_library"][0]
        assert actual["shared"] == {
            "uncertain": "uncertain",
            "no_receipt": "unknown",
        }.get(case, "sent")
        if case == "no_receipt":
            assert "没有发送成功回执" in state["last_turn"]["summary"]
        else:
            assert state["last_autonomous_work_share"] > 0
            assert not outbox.recent_share_works(state, origin, event.cid, time.time())
    else:
        event.send.assert_not_awaited()
        assert not state.get("pending_message")
        assert state["work_library"][0]["shared"] == "unknown"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["full", "image"])
async def test_shared_work_is_delivered_once_per_recipient(tmp_path, monkeypatch, mode):
    import hashlib

    from data.plugins.astrbot_plugin_autonomous_companion import outbox

    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    source = "other:FriendMessage:2"
    source_state = plugin.states[source] = plugin.new_state()
    monkeypatch.setattr(outbox.StarTools, "get_data_dir", lambda _: tmp_path)
    folder = tmp_path / "works" / hashlib.sha256(source.encode()).hexdigest()[:16]
    folder.mkdir(parents=True)
    for title, producer, status in [
        ("成稿", "autonomous_save_work", "finished"),
        ("私稿", "autonomous_save_work", "drafting"),
        ("参考", "safe_read", "finished"),
    ]:
        path = folder / f"{title}.txt"
        path.write_text(title + "\n\n这是原文。", encoding="utf-8")
        module.register_local_work(
            source_state, str(path), producer, title, status=status
        )
    work = source_state["work_library"][0]
    if mode == "image":
        import base64

        raw = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a6mQAAAAASUVORK5CYII="
        )
        digest = hashlib.sha256(raw).hexdigest()
        path = tmp_path / "images" / (digest + ".png")
        path.parent.mkdir()
        path.write_bytes(raw)
        work.update(
            kind="image",
            producer="run_template",
            archive_status="saved",
            path=str(path),
            content_hash=digest,
        )
    work["shared"] = "sent"
    assert list(outbox.shared_finished_works(plugin.states, origin)) == [(source, work)]
    assert outbox.share_status(state, work, foreign=True) == "unknown"
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps({"action": "chat", "task": "聊聊作品"})
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "message": "读读《成稿》吧。",
                "share_work_id": work["id"],
                "share_mode": mode,
            }
        )
    )

    async def send(chain, *, outcome):
        outcome.segments = [chain]
        outcome.sent = [chain.chain[0].text]

    event.send.side_effect = send
    await plugin.turn(origin)
    chain = event.send.call_args.args[0].chain
    if mode == "image":
        from astrbot.core.message.components import Image

        assert isinstance(chain[-1], Image)
    else:
        assert chain[0].text.endswith("这是原文。")
    assert not state.get("work_library")
    assert outbox.share_status(state, work, foreign=True) == "sent"
    assert not outbox.recent_share_works(
        state, origin, event.cid, time.time(), states=plugin.states
    )
    assert outbox.share_status({}, work, foreign=True) == "unknown"
    assert work["shared"] == "sent"


@pytest.mark.asyncio
async def test_verified_execution_survives_later_chat_and_is_not_repeated():
    plugin, state, event = make_plugin()
    goal = "保存调研报告"
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps({"action": "tools", "task": goal})
    )

    async def finish(**kwargs):
        kwargs["event"].action_receipts.append(
            {
                "tool": "autonomous_save_work",
                "status": "verified",
                "result": '{"saved":true,"title":"调研报告","path":"report.md"}',
            }
        )
        return SimpleNamespace(completion_text='{"summary":"已保存","message":""}')

    plugin.context.tool_loop_agent.side_effect = finish
    await plugin.turn(event.unified_msg_origin)
    assert state["completed_actions"][-1]["task"] == goal
    state["last_turn"] = {"action": "chat", "status": "completed"}
    state["execution_checkpoints"]["stale"] = {
        "task": goal,
        "pending": True,
        "cid": event.cid,
    }
    event.set_extra = lambda *_: None
    request = SimpleNamespace(system_prompt="")
    await plugin.mark_busy(event, request)
    assert "执行已核验：保存调研报告" in request.system_prompt
    plugin.context.tool_loop_agent.reset_mock()
    decision = await plugin.turn(event.unified_msg_origin)
    assert decision["action"] == "silent"
    plugin.context.tool_loop_agent.assert_not_awaited()


def test_structured_success_result_is_not_a_failure_because_its_text_mentions_one():
    result = json.dumps({"status": "completed", "result": "Old error: now repaired"})
    assert module.receipt_status("tool", result) == "verified"
    assert module.receipt_status("tool", result, True) == "failed"


@pytest.mark.asyncio
async def test_dashboard_controls_only_interrupt_the_selected_project():
    plugin, state, event = make_plugin()
    page = module.CompanionPageAPI(plugin)
    umo = event.unified_msg_origin
    state["projects"] = [
        {"id": "running", "title": "Running project", "status": "active"},
        {"id": "other", "title": "Other project", "status": "active"},
    ]
    state["last_turn"] = {"status": "running", "project_id": "running"}
    run = asyncio.create_task(asyncio.Event().wait())
    plugin.running[umo] = run
    try:
        await page.perform({"umo": umo, "action": "project_delete", "id": "other"})
        assert not run.done()
        await page.perform(
            {"umo": umo, "action": "project", "id": "running", "status": "paused"}
        )
        assert run.cancelled()
        assert state["projects"][0]["status"] == "paused"
    finally:
        if not run.done():
            run.cancel()
        await asyncio.gather(run, return_exceptions=True)


def test_dispatch_context_is_bounded_and_current_conversation_only():
    from data.plugins.astrbot_plugin_autonomous_companion.dialogue_context import (
        dispatched_context,
        remember_dispatch,
    )

    _, state, event = make_plugin()
    for i in range(20):
        remember_dispatch(event, str(i) + "x" * 1000)
    assert len(state["visible_dispatches"]) == 12
    other = dispatched_context(state, "different-cid")
    assert "xxxxxxxx" not in other
    assert len(dispatched_context(state, event.cid)) < 14000


def test_proactive_segments_preserve_paragraph_content_and_code():
    from data.plugins.astrbot_plugin_autonomous_companion.message_segments import (
        split_proactive_text,
    )

    text = "睡前看看吧。\n\n" + "车站没有人。" * 80 + "\n\n明天再聊。"
    parts = split_proactive_text(text, 100)
    assert len(parts) > 3
    assert all(len(part) <= 100 for part in parts)
    assert "".join(parts) == text.replace("\n\n", "")
    code = "```python\n" + "print(1)\n" * 100 + "```"
    assert split_proactive_text(code) == [code]


@pytest.mark.asyncio
async def test_proactive_plain_dispatch_splits_without_splitting_media():
    plugin, state, event = make_plugin()
    plugin.config["proactive_segment_interval_ms"] = 0
    plugin.deliver_segment = AsyncMock()
    await plugin.deliver(event, module.MessageChain().message("第一段。\n\n第二段。"))
    assert plugin.deliver_segment.await_count == 2
    assert plugin.deliver_segment.await_args_list[0].args[1].chain[0].text == "第一段。"
    plugin.deliver_segment.reset_mock()
    await plugin.deliver(event, module.MessageChain().message("简短一句。"))
    plugin.deliver_segment.assert_awaited_once()


@pytest.mark.asyncio
async def test_continuous_manual_chat_cannot_finish_after_first_send_or_drift_next_task():
    plugin, state, event = make_plugin()
    state["manual_plan"] = "连续骚扰对方"
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "message": "又想到一个想告诉你的事。",
                "summary": "交流一次",
                "manual_plan_completed": True,
                "continue_after_seconds": 0,
                "next_task": "写小说第四段",
                "future_task": "",
            }
        )
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["manual_plan"] == "连续骚扰对方"
    assert "继续原手动聊天目标" in state["next_task"]
    assert "第四段" not in state["next_task"]
    assert 80 < state["next_due"] - time.time() <= 90
    assert state["last_turn"]["continuation_scheduled"] is True
    assert state["last_turn"]["manual_task_pending"] is True


@pytest.mark.asyncio
async def test_foreign_project_update_does_not_block_chat_delivery():
    plugin, state, event = make_plugin()
    state["manual_plan"] = "连续骚扰对方"
    state["projects"] = [
        {"id": "local", "title": "Local story", "status": "active", "progress": "keep"}
    ]
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "message": "刚想到一句话想告诉你。",
                "summary": "聊天",
                "continue_after_seconds": 90,
                "next_task": "继续自然交流",
                "project_updates": [
                    {"id": "external_eefc654c672f7455", "progress": "foreign draft"}
                ],
            }
        )
    )
    await plugin.turn(event.unified_msg_origin)
    event.send.assert_awaited_once()
    assert state["projects"][0]["progress"] == "keep"
    assert len(state["projects"]) == 1
    assert "external_eefc654c672f7455" in state["last_turn"]["project_update_warning"]
    assert state["last_turn"]["status"] != "failed"


@pytest.mark.parametrize("task", ["连续骚扰对方", "连续找白骚扰", "继续和对方聊聊天"])
@pytest.mark.asyncio
async def test_plain_manual_chat_skips_external_contract_and_old_clarification(task):
    plugin, state, event = make_plugin()
    plugin.config["general_execution_contract"] = True
    state["manual_plan"] = task
    state["execution_checkpoint"] = {
        "task": task,
        "cid": "cid",
        "pending": True,
        "contract": {
            "mode": "action",
            "steps": [
                {
                    "goal": "澄清",
                    "tools": [],
                    "accept": "observed",
                    "criterion": "用户回应",
                }
            ],
        },
    }
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"刚想到一个想跟你说的事。","summary":"自然聊天","continue_after_seconds":90,"next_task":"补充一个新想法"}'
    )
    await plugin.turn(event.unified_msg_origin)
    plugin.context.llm_generate.assert_not_called()
    assert state["last_turn"]["action"] == "chat"
    assert event.execution_contract == {"mode": "reply", "steps": []}
    event.send.assert_awaited()


@pytest.mark.parametrize(
    "task", ["连续找白骚扰并画一张图", "聊天后保存文件", "查询天气", "给对方发送文件"]
)
def test_mixed_external_tasks_are_not_plain_conversation(task):
    assert not module.is_plain_conversation(task)


@pytest.mark.asyncio
async def test_quiet_manual_reply_is_blocked_without_unrelated_background_work():
    plugin, state, event = make_plugin()
    plugin.config["general_execution_contract"] = True
    state["manual_plan"] = "连续找白聊聊天"
    state["last_turn"] = {"status": "running"}
    state["companion_status"] = "陪伴插件暂缓：private_companion_quiet_hours"
    event.companion_adapter = SimpleNamespace(quiet=True, prompt="旧项目：车站短篇")
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"mode":"reply","steps":[]}'
    )
    await plugin.execute_turn(
        event.unified_msg_origin,
        False,
        event,
        {"prompt": "persona"},
        "provider",
        [],
        "memory",
    )
    plugin.context.tool_loop_agent.assert_not_called()
    assert state["last_turn"]["status"] == "blocked"
    assert "private_companion_quiet_hours" in state["last_turn"]["blocked_reason"]
    assert state["manual_plan"] == "连续找白聊聊天"


@pytest.mark.asyncio
async def test_livingmemory_bridge_selection_and_assistant_recording():
    plugin, state, event = make_plugin()
    living = SimpleNamespace(
        autonomous_recall=AsyncMock(return_value="scoped memory"),
        autonomous_record=AsyncMock(),
    )
    meta = SimpleNamespace(
        activated=True,
        name="LivingMemory",
        root_dir_name="astrbot_plugin_livingmemory",
        star_cls=living,
    )
    plugin.context.get_all_stars = lambda: [meta]
    bridge = plugin.memory_bridge(event)
    assert (
        await bridge.compose_context(
            query="topic", session_context={}, top_k=6, max_chars=5000
        )
        == "scoped memory"
    )
    living.autonomous_recall.assert_awaited_once_with(
        event, query="topic", top_k=6, max_chars=5000
    )
    await bridge.record_visible_turn(role="assistant", content="sent")
    living.autonomous_record.assert_awaited_once_with(event, content="sent")
    with pytest.raises(ValueError):
        await bridge.record_visible_turn(role="user", content="fake heartbeat")
    event.plugins_name = ["Other"]
    assert plugin.memory_bridge(event) is None
    event.plugins_name = None
    plugin.config["livingmemory_integration"] = False
    assert plugin.memory_bridge(event) is None


@pytest.mark.parametrize("text", ["[]", "hello", '{"action":"silent"} trailing'])
def test_invalid_control_is_rejected(text):
    with pytest.raises(ValueError):
        module.parse_object(text)


def test_fenced_control_is_accepted():
    assert (
        module.parse_object('```json\n{"action":"silent"}\n```')["action"] == "silent"
    )


def test_chat_planning_accepts_json_followed_by_model_explanation():
    assert module.parse_chat_planning_object(
        '{"note_updates": []}\n整理完成，未发现新的长期信息。'
    ) == {"note_updates": []}
    assert module.parse_chat_planning_object(
        '```json\n{"note_updates": []}\n```\n整理完成。'
    ) == {"note_updates": []}


@pytest.mark.asyncio
async def test_web_action_uses_real_astrbot_request_json_contract():
    from starlette.requests import Request

    from astrbot.api.web import PluginRequest, bind_request_context

    plugin, state, event = make_plugin()
    payload = json.dumps(
        {"umo": event.unified_msg_origin, "action": "plan", "value": "web plan"}
    ).encode()

    async def receive():
        return {"type": "http.request", "body": payload, "more_body": False}

    raw = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/action",
            "headers": [(b"content-type", b"application/json")],
            "query_string": b"",
            "scheme": "http",
            "server": ("localhost", 6185),
        },
        receive,
    )
    with bind_request_context(PluginRequest(raw)):
        result = await module.CompanionPageAPI(plugin).action()
    assert result["status"] == "ok"
    assert state["future_task"] == "web plan"


@pytest.mark.asyncio
async def test_silent_does_not_execute_or_send():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent"}'
    )
    await plugin.turn(event.unified_msg_origin)
    plugin.context.tool_loop_agent.assert_not_called()
    event.send.assert_not_called()
    assert not state["next_task"]
    assert state["next_due"] > time.time()


@pytest.mark.asyncio
async def test_preview_does_not_start_window_or_execute():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"create","task":"write"}'
    )
    await plugin.turn(event.unified_msg_origin, preview=True)
    assert state["window_end"] == 0
    assert state["rounds"] == 0
    plugin.context.tool_loop_agent.assert_not_called()


@pytest.mark.asyncio
async def test_continues_without_user_reply_and_keeps_budget():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"create","task":"write"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "message": "a story",
                "summary": "wrote a story",
                "continue_after_seconds": 60,
                "next_task": "illustrate it",
            }
        )
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["next_task"] == "illustrate it"
    assert state["rounds"] == 1
    state["tool_calls"] = 3
    await plugin.turn(event.unified_msg_origin)
    assert state["rounds"] == 2
    assert state["tool_calls"] == 3
    assert event.send.await_count == 2
    assert "wrote a story" in plugin.context.llm_generate.call_args.kwargs["prompt"]


@pytest.mark.asyncio
async def test_max_rounds_ends_continuation():
    plugin, state, event = make_plugin()
    plugin.config["max_rounds"] = 1
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"tools","task":"search"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"","summary":"searched","continue_after_seconds":30,"next_task":"more"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["next_task"] == ""


@pytest.mark.asyncio
async def test_invalid_action_output_never_leaks_control():
    plugin, _, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"chat"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text="internal control failure"
    )
    await plugin.turn(event.unified_msg_origin)
    assert plugin.context.tool_loop_agent.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["revision", "conversation", "disable", "remove"])
async def test_stale_turn_cannot_send(change):
    plugin, _, event = make_plugin()
    if change == "revision":
        plugin.revisions[event.unified_msg_origin] = 1
    elif change == "conversation":
        plugin.context.conversation_manager.get_curr_conversation_id.return_value = (
            "new"
        )
    elif change == "disable":
        plugin.config["enabled"] = False
    else:
        plugin.config["targets"] = []
    with pytest.raises(asyncio.CancelledError):
        await plugin.deliver(event, module.MessageChain().message("stale"))
    plugin.context.send_message.assert_not_called()


@pytest.mark.asyncio
async def test_tool_budget_is_shared_and_does_not_double_forward_direct_result(
    monkeypatch,
):
    plugin, state, event = make_plugin()
    event.owner = plugin
    plugin.config["max_tool_calls"] = 1
    executed = []

    async def execute(*args, **kwargs):
        executed.append(True)
        yield None
        yield CallToolResult(content=[TextContent(type="text", text="done")])

    monkeypatch.setattr(module.FunctionToolExecutor, "execute", execute)
    tool = module.FunctionTool(name="test", description="test", parameters={})
    first = module.BudgetTool(tool, event)
    second = module.BudgetTool(tool, event)
    results = [r async for r in first.call(None)]
    assert len(results) == 1
    denied = [r async for r in second.call(None)]
    assert "exhausted" in denied[0].content[0].text
    assert len(executed) == 1
    assert state["tool_calls"] == 1


@pytest.mark.asyncio
async def test_inbound_cancels_running_and_clears_continuation():
    plugin, state, event = make_plugin()
    task = asyncio.create_task(asyncio.sleep(60))
    plugin.running[event.unified_msg_origin] = task
    event.get_extra = lambda _: False
    event.get_sender_id = lambda: "123"
    event.get_sender_name = lambda: "user"
    event.get_self_id = lambda: "bot"
    event.get_message_str = lambda: "hello"
    state["next_task"] = "old task"
    await plugin.observe(event)
    await asyncio.gather(task, return_exceptions=True)
    assert task.cancelled()
    assert not state["next_task"]
    assert state["identity"]["bot_id"] == "bot"
    note_task = plugin.chat_note_tasks.pop(event.unified_msg_origin)
    note_task.cancel()
    await asyncio.gather(note_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_dispatch_failure_is_not_recorded_as_visible_message():
    plugin, state, event = make_plugin()
    plugin.context.send_message.return_value = False
    with pytest.raises(RuntimeError):
        await plugin.deliver(event, module.MessageChain().message("hello"))
    assert event.deliveries == 0
    assert state["journal"][-1]["action"] == "dispatch_attempt"


@pytest.mark.asyncio
async def test_dispatch_appends_assistant_only_and_records_memory():
    plugin, _, event = make_plugin()
    event.message_obj = SimpleNamespace(message_id="event")
    event.persona_id = "persona"
    event.get_platform_name = lambda: "test"
    event.get_sender_id = lambda: "123"
    event.get_self_id = lambda: "bot"
    manager = plugin.context.conversation_manager
    manager.get_conversation = AsyncMock(
        return_value=SimpleNamespace(history='[{"role":"user","content":"old"}]')
    )
    manager.update_conversation = AsyncMock()
    bridge = SimpleNamespace(record_visible_turn=AsyncMock())
    plugin.memory_bridge = lambda _: bridge
    await plugin.deliver(event, module.MessageChain().message("hello"))
    history = manager.update_conversation.call_args.kwargs["history"]
    assert history == [
        {"role": "user", "content": "old"},
        {"role": "assistant", "content": "hello"},
    ]
    bridge.record_visible_turn.assert_awaited_once()
    recorded = bridge.record_visible_turn.call_args.kwargs
    assert recorded["role"] == "assistant"
    assert recorded["content"] == "hello"
    assert recorded["metadata"]["cid"] == "cid"


@pytest.mark.asyncio
async def test_only_the_current_dispatch_carries_the_rolling_read_binding():
    plugin, state, event = make_plugin()
    event.owner = plugin
    event.message_obj = SimpleNamespace(message_id="event")
    event.memory_turn_key = "turn"
    event.persona_id = "persona"
    event.get_platform_name = lambda: "test"
    event.send = module.AutonomousEvent.send.__get__(event)
    plugin.context.conversation_manager.get_conversation = AsyncMock(return_value=None)
    bridge = SimpleNamespace(
        capabilities={"rolling_context"}, record_visible_turn=AsyncMock(return_value=1)
    )
    event.memory_read_bridge = event.memory_write_bridge = bridge
    state["pending_message"] = {
        "content": "earlier",
        "saved_at": time.time(),
        "expires_at": time.time() + 300,
    }
    await plugin.flush_pending_message(state, event)
    await plugin.deliver(event, module.MessageChain().message("current"))
    event.memory_read_bridge = None
    await plugin.deliver(event, module.MessageChain().message("fallback"))
    receipts = [call.kwargs for call in bridge.record_visible_turn.await_args_list]
    assert [r["content"] for r in receipts] == ["earlier", "current", "fallback"]
    assert [r["metadata"]["thread_current"] for r in receipts] == [False, True, False]
    assert all(r["metadata"]["turn_key"] == "turn" for r in receipts)


@pytest.mark.asyncio
async def test_budget_wrapper_with_real_astrbot_executor():
    plugin, state, event = make_plugin()
    event.get_result = lambda: None
    event.owner = plugin
    seen = []

    async def handler(actual_event):
        seen.append(actual_event)
        return "tool output"

    tool = module.FunctionTool(
        name="real", description="test", parameters={}, handler=handler
    )
    wrapper = module.BudgetTool(tool, event)
    context = SimpleNamespace(context=SimpleNamespace(event=event), tool_call_timeout=5)
    results = [
        result async for result in module.FunctionToolExecutor.execute(wrapper, context)
    ]
    assert results[0].content[0].text == "tool output"
    assert seen == [event]
    assert state["tool_calls"] == 1


@pytest.mark.asyncio
async def test_prepare_reads_scoped_memory_and_real_platform_identity():
    plugin, state, _ = make_plugin()
    del plugin.prepare
    state["identity"] = {"user_id": "123", "user_name": "user", "bot_id": "bot"}
    from astrbot.core.platform.platform_metadata import PlatformMetadata

    platform_meta = PlatformMetadata(name="aiocqhttp", id="test", description="test")
    platform = SimpleNamespace(
        status=module.PlatformStatus.RUNNING,
        meta=lambda: platform_meta,
        client_self_id="fallback",
    )
    plugin.context.get_platform_inst = lambda _: platform
    plugin.context.get_config = lambda _: {"admins_id": ["123"]}
    plugin.context.conversation_manager.get_conversation = AsyncMock(
        return_value=SimpleNamespace(
            persona_id="persona", history='[{"role":"user","content":"story"}]'
        )
    )
    plugin.context.persona_manager = SimpleNamespace(
        resolve_selected_persona=AsyncMock(
            return_value=(
                "persona",
                {"prompt": "actual persona", "tools": None},
                False,
            )
        )
    )
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    bridge = SimpleNamespace(compose_context=AsyncMock(return_value="remembered fact"))
    plugin.context.get_all_stars = lambda: [
        SimpleNamespace(
            activated=True,
            name="MemoryCompanion",
            root_dir_name="astrbot_plugin_memory_companion",
            star_cls=SimpleNamespace(memory_companion=bridge),
        )
    ]
    event, persona, provider, history, memory = await plugin.prepare(
        "test:FriendMessage:123"
    )
    assert memory == "remembered fact"
    assert event.get_self_id() == "bot"
    assert event.get_sender_id() == "123"
    assert event.get_platform_name() == "aiocqhttp"
    assert event.role == "admin"
    scope = bridge.compose_context.call_args.kwargs["session_context"]
    assert scope["user_id"] == "123" and scope["bot_id"] == "bot"
    assert scope["session_id"] == "test:FriendMessage:123"
    assert history == [{"role": "user", "content": "story"}]
    assert persona["prompt"] == "actual persona"
    assert provider == "provider"


@pytest.mark.asyncio
async def test_restart_does_not_replay_interrupted_action():
    plugin, state, event = make_plugin()
    state.update(inflight=True, next_task="potential side effect", next_due=0)
    state["future_task"] = "future creative project"
    plugin.get_kv_data = AsyncMock(return_value=plugin.states)
    plugin.scheduler = AsyncMock()
    await plugin.initialize()
    assert not state["inflight"]
    assert not state["next_task"]
    assert state["next_due"] > time.time()
    assert state["future_task"] == "future creative project"
    await plugin.terminate()


def test_qq_number_automatically_resolves_without_enable_command():
    plugin, _, _ = make_plugin()
    plugin.config["targets"] = ["123", "123"]
    plugin.context.platform_manager.platform_insts = [
        SimpleNamespace(
            meta=lambda: SimpleNamespace(id="qq_instance", name="aiocqhttp")
        )
    ]
    assert plugin.target_origins() == ["qq_instance:FriendMessage:123"]
    assert plugin.config["enabled"]


def test_multiple_platforms_require_explicit_route_for_numeric_target():
    plugin, _, _ = make_plugin()
    plugin.config["targets"] = ["123"]
    plugin.context.platform_manager.platform_insts = [
        SimpleNamespace(meta=lambda: SimpleNamespace(id="one", name="aiocqhttp")),
        SimpleNamespace(meta=lambda: SimpleNamespace(id="two", name="aiocqhttp")),
    ]
    assert plugin.target_origins() == []
    plugin.config["platform_id"] = "two"
    assert plugin.target_origins() == ["two:FriendMessage:123"]


@pytest.mark.asyncio
async def test_silent_can_remember_plan_for_next_hour():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {"action": "silent", "future_task": "write the next chapter"}
        )
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["future_task"] == "write the next chapter"
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert (
        "write the next chapter"
        in plugin.context.llm_generate.call_args.kwargs["prompt"]
    )
    assert state["future_task"] == "write the next chapter"


@pytest.mark.asyncio
async def test_completed_plan_is_cleared():
    plugin, state, event = make_plugin()
    state["future_task"] = "write chapter"
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"create","task":"write chapter"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"done","summary":"finished","future_task":""}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["future_task"] == ""


@pytest.mark.asyncio
async def test_exhausted_window_keeps_unfinished_plan():
    plugin, state, event = make_plugin()
    plugin.config["max_rounds"] = 1
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"create"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"","summary":"drafted","continue_after_seconds":30,"next_task":"illustrate chapter"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["next_task"] == ""
    assert state["future_task"] == "illustrate chapter"


@pytest.mark.asyncio
async def test_preview_does_not_change_future_plan():
    plugin, state, event = make_plugin()
    state["future_task"] = "original"
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","future_task":"changed"}'
    )
    await plugin.turn(event.unified_msg_origin, preview=True)
    assert state["future_task"] == "original"


def test_projects_update_preserves_existing_progress_and_rejects_unknown_id():
    state = {}
    module.apply_plan(
        state,
        {
            "project_updates": [
                {"title": "Story", "goal": "write", "progress": "chapter one"}
            ]
        },
    )
    project_id = state["projects"][0]["id"]
    module.apply_plan(
        state, {"project_updates": [{"id": project_id, "next_step": "chapter two"}]}
    )
    assert state["projects"][0]["progress"] == "chapter one"
    with pytest.raises(ValueError):
        module.apply_plan(
            state,
            {
                "future_task": "changed",
                "project_updates": [{"id": "missing", "title": "no"}],
            },
        )
    assert "future_task" not in state


def test_project_history_duplicate_capacity_and_long_progress_are_safe():
    import copy

    state = {}
    module.apply_plan(
        state, {"project_updates": [{"title": "Story", "progress": "original"}]}
    )
    identifier = state["projects"][0]["id"]
    module.apply_plan(
        state, {"project_updates": [{"title": "Story", "progress": "revision"}]}
    )
    assert len(state["projects"]) == 1
    assert state["projects"][0]["history"][0]["progress"] == "original"
    before = copy.deepcopy(state)
    with pytest.raises(ValueError, match="6000"):
        module.apply_plan(
            state, {"project_updates": [{"id": identifier, "progress": "x" * 6001}]}
        )
    assert state == before
    for i in range(4):
        module.apply_plan(state, {"project_updates": [{"title": f"Other {i}"}]})
    before = copy.deepcopy(state)
    with pytest.raises(ValueError, match="5"):
        module.apply_plan(
            state,
            {"future_task": "changed", "project_updates": [{"title": "Overflow"}]},
        )
    assert state == before


def test_project_completion_is_phase_gated_and_rejects_remaining_step():
    state = {
        "projects": [
            {
                "id": "p",
                "title": "Story",
                "status": "active",
                "next_step": "chapter two",
            }
        ]
    }
    update = {"id": "p", "status": "completed", "next_step": ""}
    module.apply_plan(state, {"project_updates": [update]}, allow_completion=False)
    assert state["projects"][0]["status"] == "active"
    module.apply_plan(
        state, {"project_updates": [{**update, "next_step": "still unfinished"}]}
    )
    assert state["projects"][0]["status"] == "active"
    module.apply_plan(state, {"project_updates": [update]})
    assert state["projects"][0]["status"] == "completed"


@pytest.mark.asyncio
async def test_decision_cannot_persist_premature_project_progress_or_completion():
    plugin, state, event = make_plugin()
    state["projects"] = [
        {"id": "p", "title": "Story", "status": "active", "progress": "original"}
    ]
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "action": "silent",
                "project_updates": [
                    {
                        "id": "p",
                        "status": "completed",
                        "progress": "fabricated",
                        "artifact": "fake.txt",
                    }
                ],
            }
        )
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["projects"][0]["status"] == "active"
    assert state["projects"][0]["progress"] == "original"
    assert not state["projects"][0].get("artifact")


@pytest.mark.asyncio
async def test_manual_project_binding_and_editing_paused_progress():
    plugin, state, event = make_plugin()
    state["projects"] = [
        {"id": "p", "title": "Story", "status": "paused", "progress": "original"}
    ]
    page = module.CompanionPageAPI(plugin)
    with pytest.raises(ValueError, match="暂停"):
        await page.perform(
            {
                "umo": event.unified_msg_origin,
                "action": "plan",
                "value": "unrelated wording",
                "project_id": "p",
            }
        )
    await page.perform(
        {
            "umo": event.unified_msg_origin,
            "action": "project_edit",
            "id": "p",
            "progress": "corrected",
        }
    )
    assert state["projects"][0]["progress"] == "corrected"
    assert state["projects"][0]["history"][0]["progress"] == "original"
    await page.perform(
        {
            "umo": event.unified_msg_origin,
            "action": "project",
            "id": "p",
            "status": "active",
        }
    )
    await page.perform(
        {
            "umo": event.unified_msg_origin,
            "action": "plan",
            "value": "unrelated wording",
            "project_id": "p",
        }
    )
    assert state["manual_project_id"] == "p"
    await page.perform(
        {
            "umo": event.unified_msg_origin,
            "action": "project",
            "id": "p",
            "status": "paused",
        }
    )
    assert not state["manual_plan"]


@pytest.mark.asyncio
async def test_blocked_project_counts_failure_and_schedules_cooldown():
    plugin, state, event = make_plugin()
    state["projects"] = [
        {"id": "p", "title": "Story", "status": "active", "progress": "old"}
    ]
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"create","task":"continue Story","project_id":"p","notify":false}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"","summary":"blocked","blocked_reason":"dependency unavailable","project_updates":[{"id":"p","status":"completed","next_step":""}]}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["projects"][0]["status"] == "active"
    assert state["projects"][0]["failure_count"] == 1
    assert state["projects"][0]["retry_after"] > time.time()


@pytest.mark.asyncio
async def test_resumed_blocker_is_reported_once_and_new_progress_still_sends():
    plugin, state, event = make_plugin()
    event.owner = plugin
    event.send = module.AutonomousEvent.send.__get__(event)
    plugin.context.conversation_manager.get_conversation = AsyncMock(return_value=None)
    task = "核对资料"
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"tools","resume_id":"job"}'
    )
    state["execution_checkpoints"] = {
        "job": {
            "task_id": "job",
            "task": task,
            "pending": True,
            "cid": event.cid,
            "contract": {
                "mode": "action",
                "steps": [
                    {"goal": "核对资料", "tools": ["lookup"], "accept": "success"}
                ],
            },
            "receipts": [{"tool": "lookup", "status": "attempted"}],
        }
    }
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":""}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert plugin.context.send_message.await_count == 1
    state["execution_checkpoints"]["job"]["next_attempt_at"] = 0
    state["last_inbound"] = time.time() + 1
    event.deliveries = 0
    await plugin.turn(event.unified_msg_origin)
    assert plugin.context.send_message.await_count == 1
    assert state["task_failures"][task]["count"] == 2
    assert "暂无新进展" in state["last_turn"]["no_message_reason"]
    assert state["execution_checkpoints"]["job"]["pending"]
    assert state["future_task"] == task
    state["checkpoint_streak"] = 0
    state["execution_checkpoints"]["job"]["next_attempt_at"] = 0

    async def succeed(**kwargs):
        event.action_receipts.append({"tool": "lookup", "status": "success"})
        return SimpleNamespace(completion_text='{"message":"新数据终于出来了。"}')

    plugin.context.tool_loop_agent.side_effect = succeed
    await plugin.turn(event.unified_msg_origin)
    assert plugin.context.send_message.await_count == 2
    assert not state["execution_checkpoints"]["job"]["pending"]
    assert task not in state["task_failures"]


@pytest.mark.asyncio
async def test_checkpoint_streak_yields_to_fresh_decision():
    plugin, state, event = make_plugin()
    state["checkpoint_streak"] = 2
    state["execution_checkpoints"] = {
        "job": {"task": "old task", "pending": True, "cid": "cid"}
    }
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","reason":"fresh choice"}'
    )
    result = await plugin.turn(event.unified_msg_origin)
    assert result["reason"] == "fresh choice"
    assert state["checkpoint_streak"] == 0
    plugin.context.tool_loop_agent.assert_not_called()


@pytest.mark.parametrize("status", ["paused", "completed", "cancelled"])
def test_model_cannot_resume_or_overwrite_inactive_project(status):
    state = {
        "projects": [
            {
                "id": "story",
                "title": "Story",
                "status": status,
                "progress": "saved draft",
            }
        ]
    }
    module.apply_plan(
        state,
        {
            "project_updates": [
                {"id": "story", "status": "active", "progress": "stale rewrite"}
            ]
        },
    )
    assert state["projects"][0]["status"] == status
    assert state["projects"][0]["progress"] == "saved draft"


@pytest.mark.asyncio
async def test_project_full_lifecycle_with_round_and_persistence():
    plugin, state, event = make_plugin()
    page = module.CompanionPageAPI(plugin)
    await page.perform(
        {
            "umo": event.unified_msg_origin,
            "action": "project_add",
            "title": "Story",
            "goal": "write chapters",
        }
    )
    identifier = state["projects"][0]["id"]
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "action": "create",
                "task": "continue story",
                "project_id": identifier,
                "notify": False,
            }
        )
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "message": "",
                "summary": "draft",
                "project_updates": [
                    {
                        "id": identifier,
                        "progress": "chapter one",
                        "next_step": "chapter two",
                    }
                ],
            }
        )
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["projects"][0]["progress"] == "chapter one"
    assert state["projects"][0]["last_progress_at"] > 0
    # Exercise the actual serialization used by save, without writing user KV data.
    plugin.store_lock = asyncio.Lock()
    plugin.put_kv_data = AsyncMock()
    await module.AutonomousCompanion.save(plugin)
    restored = plugin.put_kv_data.call_args.args[1][event.unified_msg_origin]
    assert restored["projects"][0]["next_step"] == "chapter two"
    await page.perform(
        {
            "umo": event.unified_msg_origin,
            "action": "project",
            "id": identifier,
            "status": "completed",
        }
    )
    plugin.context.tool_loop_agent.reset_mock()
    await plugin.turn(event.unified_msg_origin)
    plugin.context.tool_loop_agent.assert_not_called()
    assert state["projects"][0]["status"] == "completed"
    await page.perform(
        {"umo": event.unified_msg_origin, "action": "project_delete", "id": identifier}
    )
    assert not state["projects"]
    await page.perform(
        {
            "umo": event.unified_msg_origin,
            "action": "project_add",
            "title": "Story",
            "goal": "write chapters",
        }
    )
    assert len(state["projects"]) == 1
    assert state["projects"][0]["id"] != identifier


@pytest.mark.asyncio
async def test_pause_project_stops_queued_checkpoint_and_preserves_draft():
    from data.plugins.astrbot_plugin_autonomous_companion.checkpoint import (
        next_checkpoint,
    )

    plugin, state, event = make_plugin()
    state["projects"] = [
        {
            "id": "story",
            "title": "Long story",
            "goal": "write chapters",
            "status": "active",
            "progress": "chapter one",
        }
    ]
    state["manual_plan"] = "continue Long story"
    state["future_task"] = "continue Long story"
    state["execution_checkpoints"] = {
        "job": {
            "task": "chapter two",
            "project_id": "story",
            "pending": True,
            "cid": "cid",
        }
    }
    await module.CompanionPageAPI(plugin).perform(
        {
            "umo": event.unified_msg_origin,
            "action": "project",
            "id": "story",
            "status": "paused",
        }
    )
    assert next_checkpoint(state, "cid") is None
    assert not state["manual_plan"] and not state["future_task"]
    assert state["projects"][0]["progress"] == "chapter one"
    await module.CompanionPageAPI(plugin).perform(
        {
            "umo": event.unified_msg_origin,
            "action": "project",
            "id": "story",
            "status": "active",
        }
    )
    assert state["projects"][0]["progress"] == "chapter one"
    assert next_checkpoint(state, "cid")["task"] == "chapter two"


@pytest.mark.asyncio
async def test_model_can_schedule_later_check_without_sending():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","next_check_minutes":120}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert 7190 < state["next_due"] - time.time() <= 7200
    event.send.assert_not_called()


@pytest.mark.asyncio
async def test_background_work_updates_project_without_message():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"create","notify":false}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "message": "should not send",
                "summary": "drafted",
                "project_updates": [{"title": "Story", "progress": "actual draft"}],
            }
        )
    )
    await plugin.turn(event.unified_msg_origin)
    event.send.assert_not_called()
    assert state["projects"][0]["progress"] == "actual draft"
    with pytest.raises(RuntimeError):
        await plugin.deliver(event, module.MessageChain().message("tool output"))


@pytest.mark.asyncio
async def test_answered_lookup_does_not_reopen_chat_or_consume_background_events():
    from astrbot.core.message.message_event_result import (
        MessageEventResult,
        ResultContentType,
    )

    plugin, state, event = make_plugin()
    extra = {}
    event.get_extra = extra.get
    event.set_extra = extra.__setitem__
    event.message_obj = SimpleNamespace(message_id="lookup")
    original_due = state["next_due"]
    state["last_inbound"] = time.time()
    for query in ("search_meme_wiki", "web_search_tavily"):
        search = SimpleNamespace(name=query)
        await plugin.tool_completed(
            event,
            search,
            {},
            CallToolResult(content=[TextContent(type="text", text=query)]),
        )
    assert len(state["events"]) == 2
    assert state["last_inbound"] + 180 <= state["next_due"] < original_due
    result = MessageEventResult().message("done")
    event.get_result = lambda: result
    await plugin.finish_answered_lookups(event)
    assert len(state["events"]) == 2
    result.set_result_content_type(ResultContentType.LLM_RESULT)
    result.type = "tool_call"
    await plugin.finish_answered_lookups(event)
    assert len(state["events"]) == 2
    result.type = None
    await plugin.finish_answered_lookups(event)
    assert not state["events"] and state["next_due"] == original_due

    extra.clear()
    for text in ("answered", '{"status":"pending","task_id":"running"}'):
        await plugin.tool_completed(
            event,
            search,
            {},
            CallToolResult(content=[TextContent(type="text", text=text)]),
        )
    await plugin.notify_event(event.unified_msg_origin, "finished", event_id="external")
    for tool in (
        SimpleNamespace(name="web_search", is_background_task=True),
        SimpleNamespace(name="publish_page"),
    ):
        await plugin.tool_completed(
            event,
            tool,
            {},
            CallToolResult(content=[TextContent(type="text", text="other")]),
        )
    scheduled = state["next_due"] = time.time() + 150
    await plugin.finish_answered_lookups(event)
    assert [row["source"] for row in state["events"]] == [
        "ordinary_chat_tool",
        "external",
        "ordinary_chat_tool",
        "ordinary_chat_tool",
    ]
    assert "running" in state["events"][0]["text"]
    assert state["next_due"] == scheduled


@pytest.mark.asyncio
async def test_event_wakes_once_and_is_consumed_only_after_success():
    plugin, state, event = make_plugin()
    assert await plugin.notify_event(
        event.unified_msg_origin, "image complete", event_id="job-1"
    )
    assert not await plugin.notify_event(
        event.unified_msg_origin, "image complete", event_id="job-1"
    )
    assert state["next_due"] - time.time() <= 30
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text="invalid"
    )
    with pytest.raises(ValueError):
        await plugin.turn(event.unified_msg_origin)
    assert len(state["events"]) == 1
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert not state["events"]
    assert not await plugin.notify_event(
        event.unified_msg_origin, "image complete", event_id="job-1"
    )


@pytest.mark.asyncio
async def test_event_arriving_during_generation_is_retained():
    plugin, state, event = make_plugin()

    async def generate(**kwargs):
        await plugin.notify_event(
            event.unified_msg_origin, "new result", event_id="late"
        )
        return SimpleNamespace(completion_text='{"action":"silent"}')

    plugin.context.llm_generate.side_effect = generate
    await plugin.turn(event.unified_msg_origin)
    assert state["events"][0]["id"] == "late"
    assert state["next_due"] - time.time() <= 30


@pytest.mark.asyncio
async def test_chat_note_review_is_independent_of_project_planning(monkeypatch):
    plugin, state, event = make_plugin()
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    event.get_message_str = lambda: "以后聊天请叫我小满。"
    plugin.chat_note_evidence[event.unified_msg_origin] = [
        (1, "以后聊天请叫我小满。", time.time() - 30)
    ]
    plugin.revisions[event.unified_msg_origin] = 1
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.context.llm_generate.side_effect = [
        SimpleNamespace(
            completion_text=json.dumps(
                {
                    "future_task": "write a story",
                    "project_updates": [{"title": "Story", "next_step": "draft"}],
                    "note_updates": [
                        {
                            "key": "称呼",
                            "value": "她的称呼是小满",
                            "kind": "preference",
                            "evidence": "以后聊天请叫我小满",
                        }
                    ],
                }
            )
        ),
        SimpleNamespace(
            completion_text=json.dumps(
                {
                    "note_updates": [
                        {
                            "key": "称呼",
                            "value": "她的称呼是小满",
                            "kind": "preference",
                            "evidence": "以后聊天请叫我小满",
                        }
                    ]
                },
                ensure_ascii=False,
            )
        ),
    ]
    plugin.schedule_user_impression = lambda *_: None
    await plugin.plan_from_chat(
        event,
        "I could write one.",
        1,
        user_texts_override=["以后聊天请叫我小满。"],
    )
    await plugin.review_chat_note_evidence(event.unified_msg_origin)
    assert state["future_task"] == "write a story"
    assert state["notes"]["以后聊天请叫我小满"]["value"] == "以后聊天请叫我小满"
    assert state["notes"]["以后聊天请叫我小满"]["kind"] == "preference"


@pytest.mark.asyncio
async def test_chat_note_is_saved_even_when_an_unrelated_plan_field_is_invalid(
    monkeypatch,
):
    plugin, state, event = make_plugin()
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    event.get_message_str = lambda: "我希望你回答更简洁。"
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.chat_note_evidence[event.unified_msg_origin] = [
        (1, "我希望你回答更简洁。", time.time() - 30)
    ]
    plugin.revisions[event.unified_msg_origin] = 1
    plugin.context.llm_generate.side_effect = [
        SimpleNamespace(
            completion_text=json.dumps(
                {
                    "note_updates": [
                        {
                            "key": "回答方式",
                            "value": "更简洁",
                            "kind": "preference",
                            "evidence": "我希望你回答更简洁。",
                        }
                    ],
                    "project_updates": [{"id": "unknown-project", "progress": "bad"}],
                },
                ensure_ascii=False,
            )
        ),
        SimpleNamespace(
            completion_text=json.dumps(
                {
                    "note_updates": [
                        {
                            "key": "回答方式",
                            "value": "更简洁",
                            "kind": "preference",
                            "evidence": "我希望你回答更简洁。",
                        }
                    ]
                },
                ensure_ascii=False,
            )
        ),
    ]
    plugin.schedule_user_impression = lambda *_: None

    await plugin.plan_from_chat(
        event,
        "明白。",
        1,
        user_texts_override=["我希望你回答更简洁。"],
    )
    assert not state["notes"]
    assert state["projects"] == []
    await plugin.review_chat_note_evidence(event.unified_msg_origin)

    assert state["notes"]["我希望你回答更简洁。"]["value"] == "我希望你回答更简洁。"
    assert plugin.context.llm_generate.await_count == 2


@pytest.mark.asyncio
async def test_chat_note_review_keeps_new_messages_while_model_is_running(monkeypatch):
    plugin, state, event = make_plugin()
    first = "我希望你回复更简洁。"
    second = "我希望你回复时先给结论。"
    origin = event.unified_msg_origin
    plugin.chat_note_evidence[origin] = [(1, first, time.time() - 30)]
    plugin.revisions[origin] = 1
    plugin.schedule_user_impression = lambda *_: None
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    started = asyncio.Event()
    finish = asyncio.Event()

    async def generate(**_kwargs):
        if not started.is_set():
            started.set()
            await finish.wait()
            text = first
        else:
            text = second
        return SimpleNamespace(
            completion_text=json.dumps(
                {
                    "note_updates": [
                        {
                            "key": "回复方式",
                            "value": text,
                            "kind": "preference",
                            "evidence": text,
                        }
                    ]
                },
                ensure_ascii=False,
            )
        )

    plugin.context.llm_generate.side_effect = generate
    plugin.queue_chat_note_review(origin)
    task = plugin.chat_note_tasks[origin]
    await started.wait()
    plugin.chat_note_evidence[origin].append((2, second, time.time() - 30))
    plugin.revisions[origin] = 2
    plugin.queue_chat_note_review(origin)
    assert not task.cancelled()
    finish.set()
    await task

    assert state["notes"][first]["value"] == first
    assert state["notes"][second]["value"] == second
    assert origin not in plugin.chat_note_evidence


@pytest.mark.asyncio
async def test_chat_note_review_keeps_evidence_after_repeated_model_failure(
    monkeypatch,
):
    plugin, _, event = make_plugin()
    origin = event.unified_msg_origin
    evidence = "我希望你回复更简洁。"
    plugin.chat_note_evidence[origin] = [(1, evidence, time.time() - 30)]
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.context.llm_generate.side_effect = RuntimeError("provider unavailable")
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())

    await plugin.review_chat_note_evidence(origin)

    assert plugin.context.llm_generate.await_count == 3
    assert plugin.chat_note_evidence[origin][0][1] == evidence
    assert plugin.chat_note_retry_after[origin] > time.time()


@pytest.mark.asyncio
async def test_daily_notes_survive_empty_model_results_and_storage_round_trip(tmp_path):
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    storage = tmp_path / "state.json"
    refreshes = []

    async def put(key, value):
        assert key == "state_v1"
        storage.write_text(json.dumps(value), encoding="utf-8")

    plugin.store_lock = asyncio.Lock()
    plugin.put_kv_data = put
    plugin.save = module.AutonomousCompanion.save.__get__(plugin)
    plugin.schedule_user_impression = refreshes.append
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"note_updates":[]}'
    )

    async def review(*messages):
        for message in messages:
            event.get_message_str = lambda text=message: text
            await plugin.observe(event)
        plugin.chat_note_evidence[origin] = [
            (revision, text, at - 25)
            for revision, text, at in plugin.chat_note_evidence[origin]
        ]
        await asyncio.wait_for(plugin.chat_note_tasks[origin], 2)
        assert origin not in plugin.chat_note_evidence
        return json.loads(storage.read_text(encoding="utf-8"))[origin]

    drink = "小梨，我平时喝咖啡不加糖。"
    saved = await review(drink, "我最爱吃辣！", "发给我看看")
    assert {n["value"] for n in saved["notes"].values()} == {drink, "我最爱吃辣！"}
    assert all(n["confirmed"] for n in saved["notes"].values())
    assert saved["last_note_review"]["added"] == 2
    assert saved["last_note_review"]["local"] == 2
    assert refreshes == [origin]

    repeated = await review("我平时喝咖啡不加糖", "我最爱吃辣。")
    assert repeated["notes"] == saved["notes"]
    assert repeated["last_note_review"]["unchanged"] == 2
    assert refreshes == [origin]
    assert state["notes"] == repeated["notes"]


@pytest.mark.asyncio
async def test_chat_notes_recover_only_direct_habits_and_respect_withdrawals():
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.schedule_user_impression = lambda *_: None
    statements = [
        "我一直喝的一款卡布奇诺，家里人带来的",
        "其实我一般4点醒",
        "别一直重复",
        "我今天想吃火锅",
        "我朋友说，我喜欢喝绿茶",
        "如果我爱吃辣，会怎么样？",
        "我喜欢咖啡吗？",
        "我不喜欢又",
        "我喜欢奶茶，这是测试。",
        "我喜欢草莓。",
        "刚才那句是假的，别记。",
        "我喜欢用密码123456。",
    ]
    plugin.chat_note_evidence[origin] = [
        (index, text, time.time() - 30) for index, text in enumerate(statements)
    ]
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "note_updates": [
                    {"key": "口味", "value": text, "evidence": text, "kind": "interest"}
                    for text in (
                        "我不喜欢又",
                        "我喜欢奶茶",
                        "我喜欢草莓。",
                        "我喜欢咖啡",
                    )
                ]
            }
        )
    )
    await plugin.review_chat_note_evidence(origin)
    assert {n["value"] for n in state["notes"].values()} == {
        "我一直喝的一款卡布奇诺",
        "其实我一般4点醒",
        "别一直重复",
    }


@pytest.mark.asyncio
async def test_chat_note_review_retries_without_crossing_conversation_boundaries():
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    plugin.schedule_user_impression = lambda *_: None
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"note_updates":[]}'
    )
    lookup = plugin.context.conversation_manager.get_curr_conversation_id
    plugin.chat_note_conversation_ids[origin] = event.cid
    original = [(1, "我爱喝红茶", time.time() - 25)]
    plugin.chat_note_evidence[origin] = original.copy()
    lookup.side_effect = OSError("unavailable")
    await plugin.review_chat_note_evidence(origin)
    assert plugin.chat_note_evidence[origin] == original
    assert plugin.chat_note_retry_after[origin] > time.time()
    plugin.context.llm_generate.assert_not_awaited()

    lookup.side_effect = None
    lookup.return_value = "different-chat"
    await plugin.review_chat_note_evidence(origin)
    assert origin not in plugin.chat_note_evidence
    assert origin not in plugin.chat_note_retry_after
    assert not state["notes"]
    plugin.context.llm_generate.assert_not_awaited()

    event.cid = "different-chat"
    event.get_message_str = lambda: "我喜欢听爵士乐"
    state.update(pause_mode="all", pause_until=time.time() + 60)
    await plugin.observe(event)
    assert origin not in plugin.chat_note_evidence
    assert origin not in plugin.chat_note_tasks


@pytest.mark.asyncio
async def test_missing_note_array_does_not_swallow_an_explicit_habit(monkeypatch):
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.context.llm_generate.return_value = SimpleNamespace(completion_text="{}")
    refreshes = []
    plugin.schedule_user_impression = refreshes.append
    message = "我平时喝咖啡不加糖"
    plugin.chat_note_evidence[origin] = [(1, message, time.time() - 26)]
    await plugin.review_chat_note_evidence(origin)
    assert state["last_note_review"]["model_failed"]
    assert state["notes"]["咖啡"]["value"] == message
    assert plugin.chat_note_evidence[origin]

    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "note_updates": [
                    {
                        "key": "咖啡",
                        "kind": "interest",
                        "value": "爱加糖",
                        "evidence": message,
                    }
                ]
            }
        )
    )
    await plugin.review_chat_note_evidence(origin)
    assert len(state["notes"]) == 1
    assert state["notes"]["咖啡"]["value"] == message
    assert not state["last_note_review"]["model_failed"]
    assert origin not in plugin.chat_note_evidence
    assert refreshes == [origin]


@pytest.mark.asyncio
async def test_a_single_adjacent_retraction_excludes_the_note_until_confirmation():
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"note_updates":[]}'
    )
    refreshes = []
    plugin.schedule_user_impression = refreshes.append
    now = time.time()
    text = "每次整理资料都保留来源。"
    for revision, message, at in (
        (1, text, now - 82),
        (2, "这个是测试插件的能力", now - 30),
    ):
        plugin.chat_note_evidence[origin] = [(revision, message, at)]
        await plugin.review_chat_note_evidence(origin)
        if revision == 1:
            assert text in plugin.user_notes_context(state)
            assert module.impression_notes(state)

    (key,) = state["notes"]
    assert state["notes"][key]["confirmed"] is False
    assert text not in plugin.user_notes_context(state)
    assert not module.impression_notes(state)
    assert refreshes == [origin, origin]
    await module.CompanionPageAPI(plugin).perform(
        {"action": "note_confirm", "umo": origin, "key": key, "confirmed": True}
    )
    assert text in plugin.user_notes_context(state)
    assert len(module.impression_notes(state)) == 1


def test_daily_changes_require_one_matching_unprotected_subject_and_scope():
    def collect(notes, *messages):
        return module.review_note_updates(
            notes, [], list(messages), "", collect_daily=True
        )[0]

    original = collect({}, "我爱吃辣", "我平时喝咖啡不加糖", "我一般4点醒")
    assert len(original) == 3
    changed = collect(original, "我不喜欢吃辣了", "我平时喝咖啡加糖", "我一般5点醒")
    assert set(changed) == set(original)
    for key, row in changed.items():
        assert row["previous"] == original[key]["value"]
        assert row["created_at"] == original[key]["created_at"]
    assert len(collect(changed, "我平时喝咖啡加冰", "我每天7点起床")) == 5
    for key, row in changed.items():
        if row["kind"] == "interest":
            row["pinned"] = True
        else:
            row["source"] = "manual"
    assert (
        collect(changed, "我喜欢吃辣", "我平时喝咖啡不加糖", "我一般6点醒") == changed
    )


@pytest.mark.asyncio
async def test_casual_opinions_keep_the_quote_and_ignore_temporary_instructions():
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    state["identity"] = {"user_name": "小林"}
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    refreshes = []
    plugin.schedule_user_impression = refreshes.append

    async def review(messages, candidates):
        plugin.chat_note_evidence[origin] = [
            (i, text, time.time() - 30) for i, text in enumerate(messages)
        ]
        plugin.context.llm_generate.return_value = SimpleNamespace(
            completion_text=json.dumps({"note_updates": candidates})
        )
        await plugin.review_chat_note_evidence(origin)

    coffee = "我喜欢喝咖啡哦"
    await review(
        [coffee],
        [
            {
                "key": "喜欢喝咖啡",
                "value": "喜欢喝咖啡",
                "kind": "interest",
                "evidence": coffee,
                "confirmed": True,
            }
        ],
    )
    (drink,) = state["notes"].values()
    assert drink["evidence"] == coffee
    assert drink["title"] == "咖啡口味"
    assert drink["summary"] == "小林喜欢喝咖啡。"
    temporary = "梨不要主动去写"
    game = "还有丝之歌很好玩"
    messages = [
        temporary,
        "我试试插件可以自动写吗",
        "没在喝，刚和朋友玩了深海迷航",
        game,
    ]
    await review(
        messages,
        [
            {
                "key": "不主动写便签",
                "value": temporary,
                "kind": "preference",
                "evidence": temporary,
                "confirmed": True,
            },
            {
                "key": "喜欢丝之歌",
                "value": game,
                "kind": "interest",
                "evidence": game,
                "confirmed": True,
            },
        ],
    )
    assert len(state["notes"]) == 2
    saved = state["notes"]["丝之歌"]
    assert saved["evidence"] == game
    assert saved["kind"] == "interest" and saved["confirmed"]
    assert saved["summary"] == "小林觉得丝之歌很好玩。"
    assert state["last_note_review"]["rejected"] == 1
    await review(["我喜欢喝咖啡", "《丝之歌》真的很好玩！"], [])
    assert len(state["notes"]) == 2
    assert state["last_note_review"]["unchanged"] == 2
    assert refreshes == [origin, origin]
    await review(["丝之歌不好玩了"], [])
    assert state["notes"]["丝之歌"]["previous"] == game
    assert state["notes"]["丝之歌"]["evidence"] == "丝之歌不好玩了"
    assert refreshes == [origin, origin, origin]
    await review(["我喜欢看篮球", "我不喜欢玩篮球"], [])
    assert {row["value"] for row in state["notes"].values()} >= {
        "我喜欢看篮球",
        "我不喜欢玩篮球",
    }


@pytest.mark.asyncio
async def test_verified_notes_do_not_need_stock_phrases_or_trust_a_model_rewrite():
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    state["identity"] = {"user_name": "小林"}
    refreshes = []
    plugin.schedule_user_impression = refreshes.append
    messages = [
        "磨砂纸摸起来那种沙沙的阻力太戳我的点了",
        "一戴入耳式耳机耳朵就疼",
        "聊到难过的事陪我安静坐会儿就够了",
    ]
    candidates = [
        {
            "key": "纸张触感",
            "kind": "interest",
            "value": "对方喜欢磨砂纸摸起来沙沙的阻力感。",
        },
        {"key": "耳机", "kind": "fact", "value": "对方因耳病每天只能用外放。"},
        {
            "key": "难过时的陪伴",
            "kind": "preference",
            "value": "对方聊到难过的事时，希望有人安静地陪一会儿。",
        },
    ]
    for candidate, message in zip(candidates, messages, strict=True):
        candidate.update(evidence=message, confirmed=True)
    decisions = [
        {"index": 0, "verdict": "interest", "subject": "磨砂纸", "supported": True},
        {"index": 1, "verdict": "fact", "subject": "入耳式耳机", "supported": False},
        {"index": 2, "verdict": "preference", "subject": "难过的事", "supported": True},
    ]
    plugin.chat_note_evidence[origin] = [
        (i, text, time.time() - 30) for i, text in enumerate(messages)
    ]
    plugin.context.llm_generate.side_effect = [
        SimpleNamespace(completion_text=json.dumps({"note_updates": candidates})),
        SimpleNamespace(completion_text=json.dumps({"checks": decisions})),
    ]
    await plugin.review_chat_note_evidence(origin)
    assert refreshes == [origin]
    assert {n["evidence"] for n in state["notes"].values()} == set(messages)
    assert state["last_note_review"]["semantic"] == 3
    assert state["notes"]["磨砂纸"]["title"] == "纸张触感"
    assert state["notes"]["磨砂纸"]["summary"] == "小林喜欢磨砂纸摸起来沙沙的阻力感。"
    assert state["notes"]["入耳式耳机"]["value"] == messages[1]
    assert "耳病" not in json.dumps(state, ensure_ascii=False)
    assert "外放" not in plugin.user_notes_context(state)
    assert len(module.impression_notes(state)) == 3
    assert plugin.context.llm_generate.await_count == 2
    assert not plugin.context.send_message.called


def test_checked_details_survive_short_repetitions_and_follow_up_questions():
    from data.plugins.astrbot_plugin_autonomous_companion.note_cards import NoteCheck

    short = "我喜欢喝咖啡哦"
    notes, _ = module.review_note_updates({}, [], [short], "", collect_daily=True)
    detail = "我喜欢喝咖啡，尤其是带有坚果香气的深烘豆"
    opinion = "这首歌《橘海》确实很对我的胃口"
    messages = [detail, opinion + "，你觉得呢？"]
    proposals = [
        {
            "key": "咖啡口味",
            "kind": "interest",
            "evidence": detail,
            "confirmed": True,
            "value": "对方喜欢喝咖啡，尤其偏爱有坚果香气的深烘豆。",
        },
        {
            "key": "橘海",
            "kind": "interest",
            "evidence": messages[1],
            "confirmed": True,
            "value": "对方觉得《橘海》很合口味。",
        },
    ]
    notes, counts = module.review_note_updates(
        notes,
        proposals,
        messages,
        "",
        collect_daily=True,
        checks={
            0: NoteCheck("interest", True, "咖啡", ""),
            1: NoteCheck("interest", True, "橘海", ""),
        },
    )
    assert (counts["added"], counts["updated"]) == (1, 1)
    assert notes["咖啡"]["previous"] == short
    assert notes["咖啡"]["evidence"] == detail
    assert "坚果香气" in notes["咖啡"]["summary"]
    assert notes["橘海"]["evidence"] == opinion
    repeated, counts = module.review_note_updates(
        notes, [], ["我喜欢喝咖啡"], "", collect_daily=True
    )
    assert repeated == notes and counts["unchanged"] == 1


@pytest.mark.asyncio
async def test_second_review_cannot_write_after_a_conversation_switch():
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    text = "薄荷味的东西我一概绕道走"
    plugin.chat_note_evidence[origin] = [(1, text, time.time() - 22)]
    plugin.chat_note_conversation_ids[origin] = event.cid
    plugin.schedule_user_impression = lambda *_: pytest.fail("unexpected profile write")

    async def generate(**kwargs):
        if kwargs["system_prompt"] == module.CHAT_NOTE_PROMPT:
            response = {
                "note_updates": [
                    {
                        "key": "薄荷口味",
                        "value": "对方不喜欢薄荷味。",
                        "kind": "interest",
                        "evidence": text,
                        "confirmed": True,
                    }
                ]
            }
        else:
            plugin.context.conversation_manager.get_curr_conversation_id.return_value = "other"
            response = {
                "checks": [
                    {
                        "index": 0,
                        "verdict": "interest",
                        "supported": True,
                        "subject": "薄荷",
                        "stance": "dislike",
                    }
                ]
            }
        return SimpleNamespace(completion_text=json.dumps(response))

    plugin.context.llm_generate.side_effect = generate
    await plugin.review_chat_note_evidence(origin)
    assert plugin.context.llm_generate.await_count == 2
    assert not state["notes"] and "last_note_review" not in state
    assert origin not in plugin.chat_note_evidence


def test_model_verification_cannot_bypass_ownership_privacy_or_scope():
    from data.plugins.astrbot_plugin_autonomous_companion.note_cards import NoteCheck

    for message, quote in (
        ("你觉得这支香水怎么样？", "你觉得这支香水怎么样"),
        ("我朋友喜欢这支香水", "我朋友喜欢这支香水"),
        ("你喜欢喝咖啡", "你喜欢喝咖啡"),
        ("梨，你最喜欢无糖茶", "你最喜欢无糖茶"),
        ("我记得你偏爱白桃", "我记得你偏爱白桃"),
        ("你的爱好是听音乐", "你的爱好是听音乐"),
        ("你最喜欢的饮料是红茶", "你最喜欢的饮料是红茶"),
        ("你喜欢我买的蛋糕", "你喜欢我买的蛋糕"),
        ("你喜欢我喜欢的香水", "你喜欢我喜欢的香水"),
        ("梨，你说你最爱喝红茶", "你说你最爱喝红茶"),
        ("小梨你喜欢吃草莓", "小梨你喜欢吃草莓"),
        ("听说，红茶很好喝", "红茶很好喝"),
        ("刚和朋友玩了深海迷航", "刚和朋友玩了深海迷航"),
        ("我不喜欢这个颜色", "喜欢这个颜色"),
        ("我喜欢喝果茶，但只在夏天", "我喜欢喝果茶"),
        ("我家住在幸福路23号", "我家住在幸福路23号"),
        ("我喜欢吃草莓，别记下来", "我喜欢吃草莓"),
        ("这个是假设，汽车模型很耐玩", "汽车模型很耐玩"),
        ("老王说，扑克牌很好玩", "扑克牌很好玩"),
        ("想知道星露谷好不好玩", "想知道星露谷好不好玩"),
    ):
        candidate = {
            "key": "标题",
            "kind": "interest",
            "value": "对方喜欢这件事。",
            "evidence": quote,
            "confirmed": True,
        }
        saved, _ = module.review_note_updates(
            {},
            [candidate],
            [message],
            "",
            collect_daily=True,
            checks={0: NoteCheck("interest", True, quote[-2:], "")},
        )
        assert not saved, message


def test_user_choices_can_mention_the_character_without_inheriting_her_tastes():
    from data.plugins.astrbot_plugin_autonomous_companion.note_cards import NoteCheck

    for text, kind, subject, keep in (
        ("你平时都喝拿铁", "fact", "拿铁", False),
        ("我更喜欢你直接给我重点", "preference", "重点", True),
        ("你老是重复提醒让我很烦", "preference", "提醒", True),
        ("你习惯发一大段文字，这样我看着特别累", "preference", "文字", True),
        ("你每次发歌都只发一首就好", "preference", "发歌", True),
        ("你喜欢我叫你小梨", "preference", "小梨", False),
        ("你喜欢喝咖啡，我更喜欢红茶", "interest", "红茶", True),
        ("我喜欢你写的《天窗》里那缕光", "interest", "那缕光", True),
        ("你喜欢的那首曲子真好听", "interest", "曲子", True),
    ):
        candidate = {
            "key": subject,
            "kind": kind,
            "value": text,
            "evidence": text,
            "confirmed": True,
        }
        notes, _ = module.review_note_updates(
            {},
            [candidate],
            [text],
            "梨",
            collect_daily=True,
            checks={0: NoteCheck(kind, False, subject, "")},
        )
        assert bool(notes) is keep, text
        if keep:
            assert next(iter(notes.values()))["evidence"] == text


def test_two_speakers_keep_the_quote_but_only_the_users_side_reaches_the_profile():
    for text, own, other in (
        ("梨，你喜欢喝咖啡，而我喜欢红茶。", "我喜欢红茶", "咖啡"),
        ("我喜欢红茶，但你喜欢咖啡", "我喜欢红茶", "咖啡"),
        ("你爱喝咖啡，我喜欢红茶，但只在冬天", "我喜欢红茶，但只在冬天", "咖啡"),
        ("你喜欢咖啡，但我不喜欢咖啡", "我不喜欢咖啡", "咖啡"),
        ("你喜欢咖啡我更喜欢红茶", "我更喜欢红茶", "咖啡"),
        ("我喜欢红茶而你喜欢咖啡", "我喜欢红茶", "咖啡"),
    ):
        candidate = {
            "key": other,
            "kind": "interest",
            "value": "对方喜欢喝咖啡。",
            "evidence": text,
            "confirmed": True,
        }
        decision = {
            "index": 0,
            "owner": "user",
            "verdict": "interest",
            "supported": True,
            "subject": other,
            "stance": "like",
        }
        notes, _ = module.review_note_updates(
            {},
            [candidate],
            [text],
            "梨",
            collect_daily=True,
            checks=module.parse_note_checks({"checks": [decision]}, {0: candidate}),
        )
        (note,) = notes.values()
        assert note["value"] == own and note["evidence"] == text
        assert note["summary"] != candidate["value"]
        rows = module.impression_notes({"notes": notes})
        assert rows[0]["value"] == own and rows[0]["speaker"] == "user"
        assert module.card_input([note], [], "小满")["notes"][0]["quote"] == own
        if other not in own:
            assert other not in json.dumps(rows, ensure_ascii=False)
        else:
            assert "不喜欢" in note["summary"] and note["taste_stance"] == "dislike"

    first = "你喜欢咖啡，我更喜欢红茶"
    original, _ = module.review_note_updates({}, [], [first], "", collect_daily=True)
    assert original["红茶"]["value"] == "我更喜欢红茶"
    assert original["红茶"]["evidence"] == first
    repeated, counts = module.review_note_updates(
        original, [], ["我更喜欢红茶，你喜欢咖啡"], "", collect_daily=True
    )
    assert repeated == original and counts["unchanged"] == 1
    updated, counts = module.review_note_updates(
        original, [], ["你喜欢咖啡，我不喜欢红茶了"], "", collect_daily=True
    )
    assert counts["updated"] == 1 and counts["added"] == 0
    assert updated["红茶"]["previous"] == "我更喜欢红茶"
    assert updated["红茶"]["value"] == "我不喜欢红茶了"
    assert not module.review_note_updates(
        {}, [], ["你每次喝咖啡都加糖"], "", collect_daily=True
    )[0]

    for owner in ("other", "unclear"):
        text = "喜欢重烘焙咖啡的是隔壁小林"
        candidate.update(evidence=text)
        checks = module.parse_note_checks(
            {"checks": [dict(decision, owner=owner)]}, {0: candidate}
        )
        assert checks[0].verdict == "skip"
        assert not module.review_note_updates(
            {}, [candidate], [text], "梨", collect_daily=True, checks=checks
        )[0]


def test_chat_note_evidence_is_checked_per_user_message():
    reported = "我朋友说‘我喜欢爵士’"
    preference = "我更喜欢你直接给我重点"
    state = {}
    module.apply_plan(
        state,
        {
            "note_updates": [
                {
                    "key": "回答方式",
                    "value": preference,
                    "kind": "preference",
                    "evidence": preference,
                }
            ]
        },
        user_text="\n".join((reported, preference)),
        user_texts=[reported, preference],
    )
    assert state["notes"][preference]["value"] == preference


def test_chat_note_keeps_complete_scoped_preference_sentence():
    text = "交付表格时，先给预览。"
    state = {}
    module.apply_plan(
        state,
        {
            "note_updates": [
                {
                    "key": "表格交付",
                    "value": "先给预览",
                    "kind": "preference",
                    "evidence": text,
                }
            ]
        },
        user_text=text,
    )
    assert state["notes"][text]["value"] == text


@pytest.mark.asyncio
async def test_superseded_chat_planning_does_not_write(monkeypatch):
    plugin, state, event = make_plugin()
    monkeypatch.setattr(module.asyncio, "sleep", AsyncMock())
    event.get_message_str = lambda: "old message"
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.revisions[event.unified_msg_origin] = 1
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"future_task":"stale"}'
    )
    await plugin.plan_from_chat(event, "old reply", 0)
    assert state["future_task"] == ""


class PageConfig(dict):
    def save_config(self):
        self.saved = True


def page_settings_groups(page: str) -> str:
    """返回 app.js 里设置分组表的源码片段（分组改名不该让测试失效）。"""
    start = page.index("const groups = [")
    return page[start : page.index("const names = {")]


def test_companion_integration_is_in_page_settings_group():
    page = (Path(__file__).parents[1] / "pages" / "我只在乎你" / "app.js").read_text(
        encoding="utf-8"
    )
    assert '"companion_integration"' in page_settings_groups(page)
    assert 'companion_integration: "可选适配我会永远陪着你"' in page


def test_self_scheduled_speak_settings_are_exposed_in_page():
    page = (Path(__file__).parents[1] / "pages" / "我只在乎你" / "app.js").read_text(
        encoding="utf-8"
    )
    groups = page_settings_groups(page)
    for key in (
        "self_scheduled_speak",
        "next_speak_min_minutes",
        "next_speak_max_minutes",
        "speak_wish_ttl_hours",
    ):
        assert '"' + key + '"' in groups
        assert key + ":" in page
    schema = json.loads(
        (Path(__file__).parents[1] / "_conf_schema.json").read_text(encoding="utf-8")
    )
    for key in (
        "self_scheduled_speak",
        "next_speak_min_minutes",
        "next_speak_max_minutes",
        "speak_wish_ttl_hours",
    ):
        assert key in schema


@pytest.mark.asyncio
async def test_page_config_validates_entire_patch_before_save():
    plugin, _, _ = make_plugin()
    plugin.config = PageConfig(plugin.config)
    page = module.CompanionPageAPI(plugin)
    with pytest.raises(ValueError):
        await page.update_config({"enabled": False, "targets": "123"})
    assert plugin.config["enabled"] is True
    plugin.context.platform_manager.platform_insts = [
        SimpleNamespace(meta=lambda: SimpleNamespace(id="test", name="aiocqhttp"))
    ]
    await page.update_config({"targets": ["123"], "platform_id": "test"})
    assert plugin.target_origins() == ["test:FriendMessage:123"]
    assert plugin.config.saved


@pytest.mark.asyncio
async def test_page_config_rejects_out_of_range_speak_window():
    plugin, _, _ = make_plugin()
    plugin.config = PageConfig(plugin.config)
    page = module.CompanionPageAPI(plugin)
    with pytest.raises(ValueError):
        await page.update_config({"next_speak_max_minutes": 5000})
    with pytest.raises(ValueError):
        await page.update_config(
            {"next_speak_min_minutes": 600, "next_speak_max_minutes": 60}
        )
    with pytest.raises(ValueError):
        await page.update_config({"self_scheduled_speak": "yes"})
    await page.update_config(
        {
            "self_scheduled_speak": False,
            "next_speak_min_minutes": 10,
            "next_speak_max_minutes": 720,
        }
    )
    assert plugin.config["self_scheduled_speak"] is False
    assert plugin.config["next_speak_max_minutes"] == 720


@pytest.mark.asyncio
async def test_page_can_edit_plan_and_pause_project():
    plugin, state, event = make_plugin()
    page = module.CompanionPageAPI(plugin)
    await page.perform(
        {"umo": event.unified_msg_origin, "action": "plan", "value": "future work"}
    )
    assert state["future_task"] == "future work"
    state["projects"] = [{"id": "one", "title": "Story", "status": "active"}]
    await page.perform(
        {
            "umo": event.unified_msg_origin,
            "action": "project",
            "id": "one",
            "status": "paused",
        }
    )
    assert state["projects"][0]["status"] == "paused"
    with pytest.raises(ValueError):
        await page.perform({"umo": "other:FriendMessage:1", "action": "now"})


@pytest.mark.asyncio
async def test_page_does_not_edit_plan_during_execution():
    plugin, _, event = make_plugin()
    plugin.running[event.unified_msg_origin] = object()
    with pytest.raises(ValueError):
        await module.CompanionPageAPI(plugin).perform(
            {"umo": event.unified_msg_origin, "action": "plan", "value": "race"}
        )


@pytest.mark.asyncio
async def test_native_page_discovery_and_routes():
    from astrbot.dashboard.services.plugin_page_service import PluginPageService

    service = PluginPageService(SimpleNamespace())
    service.resolve_plugin_pages_root = AsyncMock(
        return_value=Path(__file__).parents[1] / "pages"
    )
    pages = await service.discover_plugin_pages(SimpleNamespace())
    assert [page.name for page in pages] == ["我只在乎你"]
    plugin, _, _ = make_plugin()
    plugin.context.register_web_api = AsyncMock()
    page = module.CompanionPageAPI(plugin)
    # Registration is synchronous in AstrBot.
    routes = []
    plugin.context.register_web_api = lambda *args: routes.append(args)
    page.register()
    assert any(route[0] == "/AutonomousCompanion/page/snapshot" for route in routes)
    assert any(
        route[0] == "/astrbot_plugin_autonomous_companion/page/config"
        for route in routes
    )
    state = plugin.states["test:FriendMessage:123"]
    old = {
        "kind": "interest",
        "value": "我喜欢喝咖啡哦",
        "evidence": "我喜欢喝咖啡哦",
        "confirmed": True,
        "source": "chat",
    }
    state["identity"] = {"user_name": "小林"}
    state["notes"] = {"喝咖啡哦": old.copy(), "手写": dict(old, source="manual")}
    signature = module.user_impression_signature(state)
    snapshot = await page.snapshot()
    assert snapshot["data"]["targets"] == ["test:FriendMessage:123"]
    cards = snapshot["data"]["sessions"][0]["state"]["notes"]
    assert cards["喝咖啡哦"]["title"] == "咖啡口味"
    assert cards["喝咖啡哦"]["summary"] == "小林喜欢喝咖啡。"
    assert "summary" not in cards["手写"]
    assert state["notes"]["喝咖啡哦"] == old
    assert module.user_impression_signature(state) == signature


def attach_companion(plugin, *, allowed=True):
    api = SimpleNamespace(
        bridge_lifecycle_status=lambda: {"active": True},
        prepare_proactive_chat=AsyncMock(
            return_value={
                "enabled": True,
                "allowed": allowed,
                "token": "reservation" if allowed else "",
                "prompt_fragment": "current mood and schedule",
                "reason": "busy",
            }
        ),
        notify_external_activity_started=lambda *args, **kwargs: {},
        notify_external_activity_ended=lambda *args: True,
        cancel_proactive_chat=AsyncMock(return_value=True),
        notify_proactive_chat_sent=AsyncMock(return_value={"recorded": True}),
        record_external_realtime_continuity=lambda *args, **kwargs: {},
    )
    plugin.context.get_all_stars = lambda: [
        SimpleNamespace(
            activated=True,
            root_dir_name="astrbot_plugin_private_companion",
            name="PrivateCompanion",
            star_cls=SimpleNamespace(extension_api=api),
        )
    ]
    return api


@pytest.mark.asyncio
async def test_companion_context_injected_and_reservation_released():
    plugin, state, event = make_plugin()
    api = attach_companion(plugin)
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert (
        "current mood and schedule"
        in plugin.context.llm_generate.call_args.kwargs["prompt"]
    )
    api.cancel_proactive_chat.assert_awaited_once_with(
        event.unified_msg_origin, token="reservation"
    )
    assert state["companion_status"] == "已连接陪伴插件"


@pytest.mark.asyncio
async def test_companion_explicit_deferral_is_not_bypassed():
    plugin, state, event = make_plugin()
    attach_companion(plugin, allowed=False)
    decision = await plugin.turn(event.unified_msg_origin)
    assert decision["action"] == "silent"
    plugin.context.llm_generate.assert_not_called()
    assert "暂缓" in state["companion_status"]


@pytest.mark.asyncio
async def test_companion_failure_keeps_standalone_usable():
    plugin, state, event = make_plugin()
    api = attach_companion(plugin)
    api.prepare_proactive_chat.side_effect = RuntimeError("unavailable")
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent"}'
    )
    await plugin.turn(event.unified_msg_origin)
    plugin.context.llm_generate.assert_awaited_once()
    assert "降级" in state["companion_status"]


def test_creation_and_local_work_tools_do_not_require_companion():
    from data.plugins.astrbot_plugin_autonomous_companion.works import SaveWorkTool

    plugin, _, event = make_plugin()
    assert SaveWorkTool(event).name == "autonomous_save_work"
    assert "本地作品库" in module.DECISION_PROMPT
    assert (
        "不要预设题材、类型、叙述人称、文体、篇幅、情绪色调或固定文风"
        in module.ACTION_PROMPT
    )
    assert "质量优先于凑字数" in module.ACTION_PROMPT


@pytest.mark.asyncio
async def test_companion_is_optional_and_disabled_plugin_is_ignored():
    plugin, state, event = make_plugin()
    api = attach_companion(plugin)
    metadata = plugin.context.get_all_stars()[0]
    metadata.activated = False
    plugin.context.get_all_stars = lambda: [metadata]
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent"}'
    )
    await plugin.turn(event.unified_msg_origin)
    api.prepare_proactive_chat.assert_not_called()
    assert state["companion_status"] == "独立运行"


@pytest.mark.asyncio
async def test_companion_preview_does_not_reserve_or_notify():
    plugin, _, event = make_plugin()
    api = attach_companion(plugin)
    api.get_realtime_context = lambda *args, **kwargs: {"prompt": "scene"}
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent"}'
    )
    await plugin.turn(event.unified_msg_origin, preview=True)
    api.prepare_proactive_chat.assert_not_called()
    api.notify_proactive_chat_sent.assert_not_called()


@pytest.mark.asyncio
async def test_companion_records_delivery_and_cleans_up_on_exception():
    plugin, _, event = make_plugin()
    api = attach_companion(plugin)
    adapter = module.CompanionAdapter(plugin, event)
    await adapter.begin()
    adapter.sent.append("actual dispatched text")
    api.notify_proactive_chat_sent.side_effect = RuntimeError("record error")
    await adapter.finish()
    api.notify_proactive_chat_sent.assert_awaited_once()
    api.cancel_proactive_chat.assert_awaited_once()


@pytest.mark.asyncio
async def test_quiet_hours_allow_only_background_work():
    plugin, _, event = make_plugin()
    api = attach_companion(plugin, allowed=False)
    api.prepare_proactive_chat.return_value["reason"] = "private_companion_quiet_hours"
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"create","notify":true}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"do not send","summary":"drafted"}'
    )
    await plugin.turn(event.unified_msg_origin)
    event.send.assert_not_called()
    assert event.quiet


@pytest.mark.asyncio
async def test_page_project_add_delete_and_progress_timestamp():
    plugin, state, event = make_plugin()
    page = module.CompanionPageAPI(plugin)
    await page.perform(
        {
            "umo": event.unified_msg_origin,
            "action": "project_add",
            "title": "Story",
            "goal": "write",
        }
    )
    project_id = state["projects"][0]["id"]
    module.apply_plan(
        state, {"project_updates": [{"id": project_id, "progress": "new draft"}]}
    )
    assert state["projects"][0]["last_progress_at"] > 0
    await page.perform(
        {"umo": event.unified_msg_origin, "action": "project_delete", "id": project_id}
    )
    assert state["projects"] == []


@pytest.mark.asyncio
async def test_decision_detail_and_project_failure_tracking():
    plugin, state, event = make_plugin()
    state["projects"] = [{"id": "story", "title": "Story", "status": "active"}]
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"create","reason":"continue story","project_id":"story"}'
    )
    plugin.context.tool_loop_agent.side_effect = RuntimeError("tool failed")
    await plugin.run_due(event.unified_msg_origin)
    assert state["last_turn"]["status"] == "failed"
    assert state["projects"][0]["failure_count"] == 1


@pytest.mark.asyncio
async def test_diagnostics_marks_bad_platform_without_model_call():
    plugin, _, _ = make_plugin()
    plugin.context.get_platform_inst = lambda _: None
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="model")
    plugin.context.conversation_manager.get_conversation = AsyncMock(return_value=None)
    report = (await module.CompanionPageAPI(plugin).diagnostics())["data"]
    assert report["targets"][0]["checks"][0]["status"] == "error"
    plugin.context.llm_generate.assert_not_called()


def test_daily_rollover_and_outbox_dedup():
    from data.plugins.astrbot_plugin_autonomous_companion.daily import (
        retain_outputs,
        usage_for,
    )

    state = {"usage": {"day": "2000-01-01", "tools": 90}}
    assert usage_for(state)["tools"] == 0
    retain_outputs(state, [{"title": "Story", "content": "finished story"}])
    retain_outputs(state, [{"title": "Again", "content": "finished story"}])
    assert len(state["outbox"]) == 1
    assert state["outbox"][0]["status"] == "pending"


@pytest.mark.asyncio
async def test_pause_all_and_resume_from_page():
    plugin, state, event = make_plugin()
    page = module.CompanionPageAPI(plugin)
    await page.perform(
        {
            "umo": event.unified_msg_origin,
            "action": "pause",
            "mode": "all",
            "minutes": 60,
        }
    )
    assert state["pause_until"] > time.time()
    await plugin.run_due(event.unified_msg_origin)
    plugin.prepare.assert_not_called()
    await page.perform({"umo": event.unified_msg_origin, "action": "resume"})
    assert state["pause_until"] == 0


@pytest.mark.asyncio
async def test_quiet_output_retained_and_daily_round_limit():
    plugin, state, event = make_plugin()
    state.update(pause_mode="messages", pause_until=time.time() + 100)
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"create"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"finished draft","summary":"done"}'
    )
    await plugin.turn(event.unified_msg_origin)
    # Quiet-turn drafts are kept as a pending message, not fake outbox 成果.
    assert state.get("outbox", []) == []
    assert state["pending_message"]["content"] == "finished draft"
    event.send.assert_not_called()
    assert state["usage"]["rounds"] == 1
    plugin.config["daily_round_limit"] = 1
    await plugin.run_due(event.unified_msg_origin)
    assert state["next_due"] > time.time() + 60
    assert plugin.context.tool_loop_agent.await_count == 1


@pytest.mark.asyncio
async def test_outbox_cannot_resend_uncertain_or_paused():
    plugin, state, event = make_plugin()
    page = module.CompanionPageAPI(plugin)
    state["outbox"] = [{"id": "one", "status": "uncertain", "content": "hello"}]
    with pytest.raises(ValueError):
        await page.perform(
            {
                "umo": event.unified_msg_origin,
                "action": "outbox",
                "id": "one",
                "operation": "send",
            }
        )
    state["outbox"][0]["status"] = "pending"
    state["pause_until"] = time.time() + 60
    with pytest.raises(ValueError):
        await page.perform(
            {
                "umo": event.unified_msg_origin,
                "action": "outbox",
                "id": "one",
                "operation": "send",
            }
        )


@pytest.mark.asyncio
async def test_daily_tool_budget_blocks_execution():
    from data.plugins.astrbot_plugin_autonomous_companion.daily import usage_for

    plugin, state, event = make_plugin()
    plugin.config["daily_tool_limit"] = 1
    usage_for(state)["tools"] = 1
    event.owner = plugin
    tool = module.BudgetTool(
        module.FunctionTool(name="test", description="test", parameters={}), event
    )
    results = [result async for result in tool.call(None)]
    assert "Daily tool budget" in results[0].content[0].text
    assert state["tool_calls"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_manual_outbox_dispatch_tracks_success_or_uncertainty(fails):
    plugin, state, event = make_plugin()
    plugin.context.send_message.side_effect = (
        RuntimeError("transport") if fails else None
    )
    state["outbox"] = [
        {"id": "output", "content": "finished work", "status": "pending"}
    ]
    page = module.CompanionPageAPI(plugin)
    body = {
        "umo": event.unified_msg_origin,
        "action": "outbox",
        "id": "output",
        "operation": "send",
    }
    if fails:
        with pytest.raises(RuntimeError):
            await page.perform(body)
        assert state["outbox"][0]["status"] == "uncertain"
    else:
        await page.perform(body)
        assert state["outbox"][0]["status"] == "sent"
    assert plugin.prepare.await_args.kwargs["memory_enabled"] is False
    assert event.unified_msg_origin not in plugin.running
    with pytest.raises(ValueError):
        await page.perform(body)


def test_daily_settings_and_outbox_ui_are_connected():
    root = Path(__file__).parents[1] / "pages" / "我只在乎你"
    html = (root / "index.html").read_text(encoding="utf-8")
    app = (root / "app.js").read_text(encoding="utf-8")
    library = (root / "library.js").read_text(encoding="utf-8")
    assert "./plans.js" in html and "./library.js" in html
    assert "data-outbox-send" in library and "data-outbox-retry" in library
    assert (
        '"ignore_budget_while_active","daily_check_limit","daily_round_limit","daily_tool_limit","daily_message_limit"'
        in app
    )


def test_ui_is_split_into_five_single_purpose_views():
    import re

    root = Path(__file__).parents[1] / "pages" / "我只在乎你"
    html = (root / "index.html").read_text(encoding="utf-8")
    assert html.count('role="tab"') == 5
    for name in ("overview", "plans", "works", "activity", "settings"):
        assert f'id="{name}"' in html
    assert "daily-ui.js" not in html
    assert not (root / "daily-ui.js").exists()
    assert "./common.js" in html
    for asset in re.findall(r'src="\./([^"]+)"', html) + re.findall(
        r'href="\./([^"]+)"', html
    ):
        assert (root / asset).is_file(), asset
    app = (root / "app.js").read_text(encoding="utf-8")
    assert "workspace-content" not in app and "renderDailyAndOutbox" not in app
    assert 'id="works-target"' in html and 'id="plans-target"' in html
    assert 'id="usage"' in html and 'id="overview-target"' in html
    assert "function selectedSession" in app


def test_adaptive_rhythm_bounds_and_disable():
    plugin, state, _ = make_plugin()
    plugin.update_rhythm(
        state, {"rhythm_minutes": 2, "rhythm_reason": "continue creating"}
    )
    assert state["rhythm_minutes"] == 10
    assert 600 <= plugin.interval(state) <= 1200
    plugin.update_rhythm(state, {"rhythm_minutes": 999, "rhythm_reason": "rest"})
    assert state["rhythm_minutes"] == 180
    plugin.config["adaptive_frequency"] = False
    assert 3000 <= plugin.interval(state) <= 4200


def test_topic_cancellation_cannot_reduce_global_contact_frequency():
    plugin, state, _ = make_plugin()
    plugin.update_rhythm(
        state,
        {
            "rhythm_minutes": 120,
            "rhythm_reason": "用户说不用一直画新画，减少主动打扰",
            "rhythm_scope": "topic",
        },
    )
    assert "rhythm_minutes" not in state
    assert "单一主题" in state["rhythm_ignored_reason"]


def test_pinned_notes_survive_updates_and_are_kept_without_a_cap():
    state = {
        "notes": {"称呼": {"value": "原来的称呼", "kind": "preference", "pinned": True}}
    }
    for index in range(15):
        text = f"我朋友养了只叫团子{index}的猫"
        module.apply_plan(
            state,
            {
                "note_updates": [
                    {"key": text, "value": text, "kind": "fact", "evidence": text},
                ]
            },
            user_text=text,
        )
    text = "以后聊天不要改称呼"
    module.apply_plan(
        state,
        {
            "note_updates": [
                {"key": "称呼", "value": text, "kind": "preference", "evidence": text},
                {"key": "称呼", "drop": True, "evidence": text},
            ]
        },
        user_text=text,
    )
    assert len(state["notes"]) == 16
    assert state["notes"]["称呼"]["value"] == "原来的称呼"


@pytest.mark.parametrize(
    ("text", "evidence", "kind"),
    [
        ("今晚帮我找几首歌", "今晚帮我找几首歌", "interest"),
        ("我今天不想听歌", "我今天不想听歌", "preference"),
        ("我朋友喜欢爵士乐", "我朋友喜欢爵士乐", "interest"),
        ("我朋友说，我喜欢爵士乐", "我喜欢爵士乐", "interest"),
        ("我今天整理作品库", "我今天整理作品库", "fact"),
        ("她说：『我喜欢爵士乐』", "我喜欢爵士乐", "interest"),
        ("我喜欢爵士乐吗？", "我喜欢爵士乐吗？", "interest"),
        ("我不喜欢蓝调，只是在问爵士乐", "喜欢蓝调", "interest"),
        ("以后要补录几张照片", "以后要补录几张照片", "preference"),
        ("我有一只猫", "我有一只猫", None),
        (
            "那个出问题的插件不再用了，也不打算继续修",
            "那个出问题的插件不再用了",
            "preference",
        ),
        ("我今天看到一只猫", "我今天看到一只猫", "fact"),
        ("我朋友说，我养了只猫", "我养了只猫", "fact"),
        ("我叫他来聊天", "我叫他来聊天", "fact"),
        ("我希望你帮我回答一下这道题。", "我希望你帮我回答一下这道题。", "preference"),
    ],
)
def test_unrelated_mentions_never_become_automatic_notes(text, evidence, kind):
    state = {}
    module.apply_plan(
        state,
        {
            "future_task": "保留独立计划",
            "note_updates": [
                {
                    "key": "模型标题",
                    "value": "模型误写",
                    "kind": kind,
                    "evidence": evidence,
                },
            ],
        },
        user_text=text,
    )
    assert not state.get("notes")
    assert state["future_task"] == "保留独立计划"


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("以后叫我白。", "preference"),
        ("我喜欢听爵士乐。", "preference"),
        ("我不喜欢蓝调！", "preference"),
        ("我在青州工作。", "fact"),
        ("I like jazz.", "preference"),
        ("发歌一次就够。", "preference"),
        ("同一件事不要重复提醒。", "preference"),
        ("别乱动工作流。", "preference"),
        ("以后交付成品前要自己验收。", "preference"),
        ("说话别太狠。", "preference"),
        ("我上班不能戴耳机。", "fact"),
        ("我打3D游戏容易眩晕。", "fact"),
        ("我的学历是中专。", "fact"),
        ("我平时用 c2a。", "fact"),
        ("我住在青州。", "fact"),
        ("我朋友养了只叫团子的猫。", "fact"),
        ("交付表格时先给预览。", "preference"),
        ("交付表格时，先给预览。", "preference"),
        ("每次整理资料都保留来源。", "preference"),
        ("以后优先给可复制的纯文本。", "preference"),
        ("默认用公制单位。", "preference"),
        ("When you summarize articles, always include sources.", "preference"),
        ("我不太喜欢恐怖片。", "interest"),
        ("我平时爱听游戏原声。", "interest"),
        ("我更喜欢你直接给我重点。", "preference"),
        ("我希望你回答更简洁。", "preference"),
        ("我不希望你每次都先铺垫很久。", "preference"),
        ("我不喜欢每次都要解释背景。", "preference"),
        ("你每次先给我结论。", "preference"),
        ("我算是科幻电影爱好者。", "interest"),
        ("我通勤时不方便听语音。", "fact"),
        ("我通常用平板做笔记。", "fact"),
    ],
)
def test_clear_long_term_notes_accept_original_sentence_punctuation(text, kind):
    state = {}
    module.apply_plan(
        state,
        {
            "note_updates": [
                {"key": "模型标题", "value": "模型改写", "kind": kind, "evidence": text}
            ]
        },
        user_text=text,
    )
    (note,) = state["notes"].values()
    assert note["value"] == note["evidence"] == text
    assert note["kind"] == kind


@pytest.mark.parametrize(
    ("message", "evidence", "kind", "bot_name", "quote"),
    [
        (
            "宝贝我希望你回答更简洁。",
            "我希望你回答更简洁",
            "preference",
            "",
            "宝贝我希望你回答更简洁。",
        ),
        (
            "小可爱，我不太喜欢恐怖片！",
            "我不太喜欢恐怖片！",
            "interest",
            "",
            "小可爱，我不太喜欢恐怖片！",
        ),
        (
            "月栀我在青州工作。",
            "我在青州工作",
            "fact",
            "月栀",
            "月栀我在青州工作。",
        ),
        (
            "@纸飞机：我8点上班然后16点下班。",
            "我8点上班然后16点下班",
            "fact",
            "",
            "@纸飞机：我8点上班然后16点下班。",
        ),
        (
            "老婆，我通常用平板做笔记，写完会备份。",
            "我通常用平板做笔记",
            "fact",
            "",
            "老婆，我通常用平板做笔记",
        ),
        (
            "亲爱的，以后交付表格时，先给预览。",
            "以后交付表格时，先给预览。",
            "preference",
            "",
            "亲爱的，以后交付表格时，先给预览。",
        ),
        (
            "纸飞机，我喜欢喝无糖茶。",
            "我喜欢喝无糖茶。",
            "interest",
            "",
            "我喜欢喝无糖茶。",
        ),
    ],
)
def test_chat_notes_accept_literal_statements_with_vocatives(
    message, evidence, kind, bot_name, quote
):
    state = {}
    module.apply_plan(
        state,
        {
            "note_updates": [
                {
                    "key": "模型标题",
                    "value": "模型改写",
                    "kind": kind,
                    "evidence": evidence,
                }
            ]
        },
        user_text=message,
        note_bot_name=bot_name,
    )
    (note,) = state["notes"].values()
    assert note["value"] == note["evidence"] == quote
    assert note["kind"] == kind


@pytest.mark.parametrize(
    ("text", "evidence", "kind"),
    [
        ("我喜欢爵士乐吗？", "我喜欢爵士乐吗？", "preference"),
        ("我喜欢爵士乐？", "我喜欢爵士乐", "preference"),
        ("我今天喜欢听爵士乐。", "我今天喜欢听爵士乐。", "preference"),
        ("如果我喜欢爵士乐。", "我喜欢爵士乐。", "preference"),
        ("我朋友说，我住在青州。", "我住在青州。", "fact"),
        ("假设，我住在青州。", "我住在青州。", "fact"),
        ("我住在幸福路23号。", "我住在幸福路23号。", "fact"),
        ("我不喜欢爵士乐。", "喜欢爵士乐。", "preference"),
        ("我下班了。", "我下班了。", "fact"),
        ("今天发图一次就够。", "今天发图一次就够。", "preference"),
        ("记得发文件。", "记得发文件。", "preference"),
        ("以后把这个任务做完。", "以后把这个任务做完。", "preference"),
        ("以后先改这个项目的图。", "以后先改这个项目的图。", "preference"),
        ("以后发这首歌时先给歌词。", "以后发这首歌时先给歌词。", "preference"),
        ("这周，默认用 Markdown。", "默认用 Markdown。", "preference"),
        (
            "我不太喜欢恐怖片，不过那是在说电影里的角色。",
            "我不太喜欢恐怖片",
            "interest",
        ),
        ("我挺喜欢科幻片，是吗？", "我挺喜欢科幻片", "interest"),
        ("我挺喜欢科幻片！？", "我挺喜欢科幻片！", "interest"),
        ("也许，我喜欢喝茶", "我喜欢喝茶", "interest"),
        ("我没说，我喜欢吃辣", "我喜欢吃辣", "interest"),
        ("同学说过。我喜欢咖啡。", "我喜欢咖啡。", "interest"),
        ("我爱吃辣，别记下来", "我爱吃辣", "interest"),
        ("我喜欢喝茶，但只在冬天。", "我喜欢喝茶", "interest"),
        ("我平时可能爱听游戏原声。", "我平时可能爱听游戏原声。", "interest"),
        ("我通勤时不方便听语音。", "我通勤时不方便听语音。", "interest"),
        (
            "以后统一把 API key 写在页首。",
            "以后统一把 API key 写在页首。",
            "preference",
        ),
        ("My friend said, I enjoy jazz.", "I enjoy jazz.", "interest"),
        ("交付表格时，默认用纯文本。", "默认用纯文本。", "preference"),
        ("拿不准的话，默认用纯文本。", "默认用纯文本。", "preference"),
        ("以后改叫我小满，只在私聊。", "以后改叫我小满", "preference"),
        ("宝贝我不喜欢无糖茶。", "我喜欢无糖茶。", "preference"),
        ("小梨我朋友喜欢爵士乐。", "我朋友喜欢爵士乐。", "interest"),
        ("梨我朋友说，我喜欢爵士乐。", "我喜欢爵士乐。", "interest"),
        ("亲爱的，要是我喜欢无糖茶。", "我喜欢无糖茶。", "interest"),
        ("宝贝，这周，我希望你回答更简洁。", "我希望你回答更简洁。", "preference"),
        ("小可爱，我8点上班然后这周16点下班。", "我8点上班然后这周16点下班。", "fact"),
        ("梨我喜欢无糖茶吗？", "我喜欢无糖茶", "interest"),
        ("纸飞机我喜欢喝无糖茶。", "我喜欢喝无糖茶。", "interest"),
    ],
)
def test_broader_notes_still_require_literal_non_sensitive_statements(
    text, evidence, kind
):
    state = {}
    module.apply_plan(
        state,
        {
            "note_updates": [
                {
                    "key": "模型标题",
                    "value": evidence,
                    "kind": kind,
                    "evidence": evidence,
                }
            ]
        },
        user_text=text,
    )
    assert not state.get("notes")


def test_automatic_notes_keep_literal_meaning_and_do_not_override_manual_rows():
    state = {
        "notes": {
            "语气": {"value": "旧偏好", "kind": "preference", "source": "manual"},
            "爵士乐": {"value": "我喜欢爵士乐", "kind": "interest", "source": "chat"},
        }
    }
    module.apply_plan(
        state,
        {
            "note_updates": [
                {
                    "key": "语气",
                    "value": "正式",
                    "kind": "preference",
                    "evidence": "以后聊天语气自然一点",
                },
                {
                    "key": "团子",
                    "value": "白养了猫",
                    "kind": "fact",
                    "confirmed": True,
                    "evidence": "我朋友养了只叫团子的猫",
                },
                {"key": "爵士乐", "drop": True, "evidence": "我不喜欢爵士乐"},
                {
                    "key": "白",
                    "value": "Bot 叫白",
                    "kind": "fact",
                    "confirmed": True,
                    "evidence": "我叫白",
                },
            ]
        },
        user_text="今天先聊作品。我叫白，我朋友养了只叫团子的猫。以后聊天语气自然一点。我不喜欢爵士乐。",
    )
    assert set(state["notes"]) == {"语气", "爵士乐", "团子", "白"}
    assert state["notes"]["语气"]["value"] == "旧偏好"
    assert state["notes"]["爵士乐"]["value"] == "我喜欢爵士乐"
    assert state["notes"]["白"]["value"] == "我叫白"
    assert (
        state["notes"]["团子"]["value"]
        == state["notes"]["团子"]["evidence"]
        == "我朋友养了只叫团子的猫"
    )


def test_logged_work_schedule_candidate_keeps_original_wording():
    message = "梨我是现在是8点上班然后16点下班"
    state = {}
    module.apply_plan(
        state,
        {
            "note_updates": [
                {
                    "key": "上班时间",
                    "value": "现在是8点上班、16点下班，到家比之前说的班次早；之后约提醒、算他到没到家都按这个班次来。",
                    "kind": "fact",
                    "evidence": "我是现在是8点上班然后16点下班",
                    "confirmed": True,
                }
            ]
        },
        user_text=message,
    )

    assert list(state["notes"]) == ["工作时间"]
    note = state["notes"]["工作时间"]
    assert note["value"] == note["evidence"] == message
    assert note["confirmed"] is True


def test_repeated_work_schedule_updates_the_existing_fact():
    old_schedule = "我8点上班然后15点下班"
    message = "梨我是现在是8点上班然后16点下班"
    state = {
        "notes": {
            "工作时间": {
                "value": old_schedule,
                "kind": "fact",
                "confirmed": True,
                "evidence": old_schedule,
                "source": "chat",
                "created_at": 1,
                "updated_at": 2,
                "confirmed_at": 2,
            }
        }
    }
    update = {
        "note_updates": [
            {
                "key": "上班时间",
                "value": "夸大的模型改写内容",
                "kind": "fact",
                "evidence": "我是现在是8点上班然后16点下班",
                "confirmed": True,
            }
        ]
    }

    module.apply_plan(state, update, user_text=message)

    assert list(state["notes"]) == ["工作时间"]
    note = state["notes"]["工作时间"]
    assert note["value"] == note["evidence"] == message
    assert note["previous"] == old_schedule
    assert note["created_at"] == 1
    first_update = note["updated_at"]

    repeated_message = "亲爱的，我是现在是8点上班然后16点下班"
    repeated = {
        "note_updates": [
            {
                "key": "工作时间",
                "value": "模型改写不应覆盖原话",
                "kind": "fact",
                "evidence": repeated_message,
            }
        ]
    }
    module.apply_plan(state, repeated, user_text=repeated_message)

    assert list(state["notes"]) == ["工作时间"]
    note = state["notes"]["工作时间"]
    assert note["value"] == note["evidence"] == repeated_message
    assert note["previous"] == old_schedule
    assert note["created_at"] == 1
    assert note["confirmed"] is True
    assert note["updated_at"] >= first_update


def test_one_off_work_shift_is_not_saved_as_a_regular_schedule():
    message = "我今天8点上班然后16点下班"
    state = {}
    module.apply_plan(
        state,
        {
            "note_updates": [
                {
                    "key": "工作时间",
                    "value": "每次都上这个班",
                    "kind": "fact",
                    "evidence": message,
                    "confirmed": True,
                }
            ]
        },
        user_text=message,
    )
    assert not state.get("notes")


@pytest.mark.parametrize(
    ("saved", "repeated"),
    [
        ("以后叫我白。", "请称呼我白！"),
        ("聊天别用敬语。", "跟我聊天的时候不用敬语。"),
        ("默认用 Markdown。", "以后默认用markdown！"),
        ("每次整理资料都保留来源。", "凡是整理资料，一律保留来源！"),
        ("梨以后叫我白。", "宝贝，请称呼我白！"),
        ("@纸飞机，我喜欢喝无糖茶。", "我喜欢喝无糖茶。"),
        ("一句没在规则里的偏好。", "一句没在规则里的偏好！"),
    ],
)
def test_equivalent_preferences_do_not_add_rows_or_rewrite_evidence(saved, repeated):
    original = {
        "value": saved,
        "evidence": saved,
        "kind": "preference",
        "source": "chat",
    }
    state = {"notes": {"旧标签": original.copy()}}
    module.apply_plan(
        state,
        {
            "note_updates": [
                {
                    "key": "新标签",
                    "value": "模型改写",
                    "kind": "preference",
                    "evidence": repeated,
                }
            ]
        },
        user_text=repeated,
    )
    assert state["notes"] == {"旧标签": original}


@pytest.mark.parametrize(
    ("saved", "new"),
    [
        ("交付表格时先给预览。", "交付表格时先给数据来源。"),
        ("交付表格时默认用 CSV。", "交付文档时默认改用 PDF。"),
        ("以后叫我白。", "以后叫我小满。"),
        ("以后叫我白。", "以后改叫我小满就好。"),
        ("和我聊天时不用敬语。", "和我聊天时请用敬语。"),
    ],
)
def test_preference_key_collision_keeps_different_rules(saved, new):
    state = {
        "notes": {"同名": {"value": saved, "kind": "preference", "source": "chat"}}
    }
    module.apply_plan(
        state,
        {
            "note_updates": [
                {
                    "key": "同名",
                    "value": "模型改写",
                    "kind": "preference",
                    "evidence": new,
                }
            ]
        },
        user_text=new,
    )
    assert state["notes"]["同名"]["value"] == saved
    assert {row["value"] for row in state["notes"].values()} == {saved, new}


@pytest.mark.parametrize(
    "guard", [None, "manual", "explicit_user", "pinned", "ambiguous"]
)
def test_explicit_preference_change_requires_one_unprotected_same_scope_target(guard):
    saved = "以后叫我白。"
    new = "以后改叫我小满。"
    original = {"value": saved, "kind": "preference", "source": "chat", "created_at": 1}
    if guard in {"manual", "explicit_user"}:
        original["source"] = guard
    if guard == "pinned":
        original["pinned"] = True
    state = {"notes": {"称呼": original.copy()}}
    if guard == "ambiguous":
        state["notes"]["另一条称呼"] = {**original, "value": "以后叫我阿白。"}
    module.apply_plan(
        state,
        {
            "note_updates": [
                {
                    "key": "新标签",
                    "value": "模型改写",
                    "kind": "preference",
                    "evidence": new,
                }
            ]
        },
        user_text=new,
    )
    if guard:
        assert new not in {row["value"] for row in state["notes"].values()}
        assert state["notes"]["称呼"] == original
    else:
        assert list(state["notes"]) == ["称呼"]
        row = state["notes"]["称呼"]
        assert row["value"] == row["evidence"] == new
        assert row["previous"] == saved
        assert row["created_at"] == 1


def test_preference_context_dedupes_old_rows_without_showing_superseded_rules():
    plugin, state, _ = make_plugin()
    state["notes"] = {
        "固定称呼": {"kind": "preference", "value": "请称呼我小满！", "pinned": True},
        "重复称呼": {
            "kind": "preference",
            "value": "以后改叫我小满。",
            "updated_at": 2,
        },
        "交付文档时默认用 Markdown。": {
            "kind": "preference",
            "source": "chat",
            "value": "交付文档时默认改用 PDF。",
            "previous": "交付文档时默认用 Markdown。",
        },
        "表格格式": {"kind": "preference", "value": "交付表格时默认用 CSV。"},
    }
    context = plugin.user_notes_context(state)
    assert "固定称呼" in context and "重复称呼" not in context
    assert "PDF" in context and "CSV" in context and "Markdown" not in context
    assert len(state["notes"]) == 4


def test_note_drop_needs_user_evidence_and_value_is_required():
    state = {
        "notes": {
            "宠物": {
                "value": "养猫",
                "kind": "fact",
                "confirmed": True,
                "updated_at": 1,
            }
        }
    }
    module.apply_plan(
        state,
        {
            "note_updates": [
                {"key": "宠物", "evidence": "助手觉得不该记这条", "drop": True}
            ]
        },
        user_text="今天好累",
    )
    assert "宠物" in state["notes"]
    with pytest.raises(ValueError):
        module.apply_plan(
            state,
            {"note_updates": [{"key": "居住", "evidence": "今天好累"}]},
            user_text="今天好累",
        )


def test_legacy_preferences_and_impressions_fold_into_one_note_list():
    state = {
        "preferences": {
            "作息": {
                "value": "十一点后别发消息",
                "evidence": "十一点以后别理我",
                "updated_at": 5,
                "pinned": True,
            }
        },
        "impressions": {
            "宠物": {
                "value": "养了一只叫团子的橘猫",
                "kind": "fact",
                "confirmed": True,
                "evidence": "我家团子",
                "updated_at": 6,
            },
            "工作": {
                "value": "可能在做设计",
                "kind": "fact",
                "confirmed": False,
                "evidence": "又要改稿",
                "updated_at": 7,
            },
        },
    }
    assert module.migrate_user_notes(state) is True
    assert "preferences" not in state and "impressions" not in state
    assert state["notes"]["作息"]["kind"] == "preference"
    assert state["notes"]["作息"]["confirmed"] is True
    assert state["notes"]["作息"]["pinned"] is True
    assert state["notes"]["宠物"]["kind"] == "fact"
    assert state["notes"]["宠物"]["confirmed"] is True
    assert state["notes"]["工作"]["confirmed"] is False
    # 迁移可重复执行，不会翻倍
    assert module.migrate_user_notes(state) is False
    assert len(state["notes"]) == 3
    # 同名不同来源不互相覆盖
    state["preferences"] = {
        "宠物": {"value": "用户手动改过", "evidence": "用户手动添加"}
    }
    assert module.migrate_user_notes(state) is True
    assert len(state["notes"]) == 4
    assert state["notes"]["宠物"]["value"] == "养了一只叫团子的橘猫"


def test_user_notes_context_separates_the_three_groups():
    plugin, state, _ = make_plugin()
    now = time.time()
    state["notes"] = {
        "作息": {
            "value": "十一点后别发消息",
            "kind": "preference",
            "confirmed": True,
            "evidence": "十一点以后别理我",
            "updated_at": now,
        },
        "宠物": {
            "value": "养了一只叫团子的橘猫",
            "kind": "fact",
            "confirmed": True,
            "evidence": "我家团子",
            "updated_at": now,
        },
        "音乐": {
            "value": "喜欢 city pop",
            "kind": "interest",
            "confirmed": True,
            "evidence": "最近在循环",
            "updated_at": now,
        },
        "工作": {
            "value": "可能在做设计",
            "kind": "fact",
            "confirmed": False,
            "evidence": "又要改稿",
            "updated_at": now,
        },
    }
    block = plugin.user_notes_context(state)
    preference_part, _, rest = block.partition("已确认的事实与爱好")
    known_part, _, guess_part = rest.partition("还没确认")
    assert "作息（偏好）：十一点后别发消息" in preference_part
    assert "宠物（事实）" in known_part and "音乐（爱好）" in known_part
    assert "可能在做设计" in guess_part
    assert "可能在做设计" not in preference_part + known_part
    assert "必须遵守" in block
    assert "用户现在的说法一律优先于记录" in block
    empty = plugin.user_notes_context({})
    assert "暂无记录" in empty and "不要编造" in empty


def test_user_notes_context_flags_only_stale_unpinned_preferences():
    plugin, state, _ = make_plugin()
    old = time.time() - 200 * 86400
    state["notes"] = {
        "作息": {
            "value": "十一点后别发消息",
            "kind": "preference",
            "confirmed": True,
            "updated_at": old,
        },
        "称呼": {
            "value": "叫她小满",
            "kind": "preference",
            "confirmed": True,
            "updated_at": old,
            "pinned": True,
        },
        "宠物": {"value": "养猫", "kind": "fact", "confirmed": True, "updated_at": old},
    }
    block = plugin.user_notes_context(state)
    assert block.count("天未更新，可能过时") == 1


@pytest.mark.asyncio
async def test_decision_prompt_carries_notes_and_keeps_guesses_out_of_facts():
    plugin, state, event = make_plugin()
    now = time.time()
    state["notes"] = {
        "作息": {
            "value": "十一点后别发消息",
            "kind": "preference",
            "confirmed": True,
            "evidence": "十一点以后别理我",
            "updated_at": now,
        },
        "宠物": {
            "value": "养了一只叫团子的橘猫",
            "kind": "fact",
            "confirmed": True,
            "evidence": "我家团子",
            "updated_at": now,
        },
        "工作": {
            "value": "可能在做设计",
            "kind": "fact",
            "confirmed": False,
            "evidence": "又要改稿",
            "updated_at": now,
        },
    }
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","reason":"她在忙"}'
    )
    await plugin.turn(event.unified_msg_origin)
    call = plugin.context.llm_generate.call_args.kwargs
    assert "- 作息（偏好）：十一点后别发消息" in call["prompt"]
    assert "- 宠物（事实）：养了一只叫团子的橘猫" in call["prompt"]
    assert "还没确认" in call["prompt"]
    # 原话不外泄，只留整理后的结论
    assert "我家团子" not in call["prompt"]
    assert "尊重对方明确提出的偏好" in call["system_prompt"]
    assert "只当猜测" in call["system_prompt"]


def test_chat_planning_prompt_limits_automatic_note_scope():
    plan_prompt = module.CHAT_PLANNING_PROMPT
    note_prompt = module.CHAT_NOTE_PROMPT
    assert "不要输出 note_updates" in plan_prompt
    assert "note_updates" not in note_prompt.split("只输出 JSON 对象", 1)[0]
    assert "preference_updates" not in note_prompt
    assert "只能从 user_messages 提取" in note_prompt
    assert "问题、猜测、转述" in note_prompt
    assert "不要自动删除记录" in note_prompt
    assert "保留主语、否定、条件和时间范围" in note_prompt
    assert "每轮最多 3 条" in note_prompt


@pytest.mark.asyncio
async def test_note_page_actions_save_edit_pin_confirm_delete():
    plugin, state, event = make_plugin()
    page = module.CompanionPageAPI(plugin)
    umo = event.unified_msg_origin
    await page.perform(
        {
            "umo": umo,
            "action": "note_save",
            "key": "宠物",
            "value": "养了一只叫团子的橘猫",
            "kind": "fact",
        }
    )
    note = state["notes"]["宠物"]
    assert note["kind"] == "fact" and note["confirmed"] is False
    assert note["source"] == "manual" and note["evidence"] == "用户手动添加"
    await page.perform(
        {"umo": umo, "action": "note_confirm", "key": "宠物", "confirmed": True}
    )
    assert state["notes"]["宠物"]["confirmed"] is True
    assert "confirmed_at" in state["notes"]["宠物"]
    await page.perform(
        {"umo": umo, "action": "note_pin", "key": "宠物", "pinned": True}
    )
    assert state["notes"]["宠物"]["pinned"] is True
    await page.perform(
        {
            "umo": umo,
            "action": "note_save",
            "key": "养宠",
            "replace_key": "宠物",
            "value": "养了两只猫",
            "kind": "fact",
        }
    )
    assert "宠物" not in state["notes"]
    assert state["notes"]["养宠"]["previous"] == "养了一只叫团子的橘猫"
    # 偏好类型自动视为已确认，且不会被降级成猜测
    await page.perform(
        {
            "umo": umo,
            "action": "note_save",
            "key": "作息",
            "value": "十一点后别发消息",
            "kind": "preference",
            "confirmed": False,
        }
    )
    assert state["notes"]["作息"]["kind"] == "preference"
    assert state["notes"]["作息"]["confirmed"] is True
    with pytest.raises(ValueError):
        await page.perform(
            {"umo": umo, "action": "note_save", "key": "空内容", "value": ""}
        )
    with pytest.raises(ValueError):
        await page.perform(
            {
                "umo": umo,
                "action": "note_save",
                "key": "x",
                "value": "y",
                "kind": "mood",
            }
        )
    with pytest.raises(ValueError):
        await page.perform(
            {"umo": umo, "action": "note_confirm", "key": "不存在", "confirmed": True}
        )
    with pytest.raises(ValueError):
        await page.perform(
            {"umo": umo, "action": "note_confirm", "key": "养宠", "confirmed": "yes"}
        )
    with pytest.raises(ValueError):
        await page.perform(
            {"umo": umo, "action": "note_pin", "key": "养宠", "pinned": "yes"}
        )
    state["manual_plan"] = "keep task"
    state["notes"] = {
        f"k{index}": {"value": f"v{index}", "kind": "fact", "confirmed": True}
        for index in range(24)
    }
    # 没有条数上限：第 25 条照样能加
    await page.perform(
        {"umo": umo, "action": "note_save", "key": "第二十五条", "value": "也记着"}
    )
    assert len(state["notes"]) == 25
    await page.perform({"umo": umo, "action": "note_delete", "key": "k0"})
    assert "k0" not in state["notes"] and len(state["notes"]) == 24
    assert state["manual_plan"] == "keep task"


@pytest.mark.asyncio
async def test_old_preference_and_impression_actions_still_work_as_aliases():
    plugin, state, event = make_plugin()
    page = module.CompanionPageAPI(plugin)
    umo = event.unified_msg_origin
    await page.perform(
        {
            "umo": umo,
            "action": "preference_save",
            "key": "作息",
            "value": "十一点后别发消息",
        }
    )
    assert state["notes"]["作息"]["kind"] == "preference"
    assert state["notes"]["作息"]["confirmed"] is True
    await page.perform(
        {"umo": umo, "action": "preference_pin", "key": "作息", "pinned": True}
    )
    assert state["notes"]["作息"]["pinned"] is True
    await page.perform(
        {
            "umo": umo,
            "action": "impression_save",
            "key": "宠物",
            "value": "养猫",
            "kind": "interest",
        }
    )
    assert state["notes"]["宠物"]["kind"] == "interest"
    await page.perform(
        {"umo": umo, "action": "impression_confirm", "key": "宠物", "confirmed": True}
    )
    assert state["notes"]["宠物"]["confirmed"] is True
    await page.perform({"umo": umo, "action": "impression_delete", "key": "宠物"})
    await page.perform({"umo": umo, "action": "preference_delete", "key": "作息"})
    assert not state["notes"]


def _at(weekday, hour):
    """构造某个星期几的整点时间戳（从周一起算，避开具体日历）。"""
    from datetime import datetime, timedelta

    base = datetime(2026, 11, 2, hour, 30)
    return time.mktime(
        (base + timedelta(days=(weekday - base.weekday()) % 7)).timetuple()
    )


def test_activity_records_by_hour_and_keeps_weekends_separate():
    state = {}
    # 半衰期拉到十年，先把衰减放到一边，只看分桶是否正确
    for _ in range(6):
        module.record_activity(state, _at(0, 21), 3650)
    for _ in range(3):
        module.record_activity(state, _at(5, 23), 3650)
    activity = state["activity"]
    assert activity["samples"] == 9
    assert activity["weekday"][21] == pytest.approx(1, rel=0.01)
    assert activity["weekend"][23] == pytest.approx(1, rel=0.01)
    assert activity["weekday"][23] == pytest.approx(0, abs=0.001)
    info = module.activity_summary(state, 30, _at(5, 23))
    assert info["observed_day_count"] == 2
    assert info["enough"] is False
    assert info["active"] == []


def test_activity_says_nothing_before_enough_samples():
    plugin, state, _ = make_plugin()
    for _ in range(3):
        module.record_activity(state, _at(1, 9), 30)
    info = module.activity_summary(state, 30)
    assert info["enough"] is False
    assert info["active"] == []
    block = plugin.activity_context(state)
    assert "看不出规律" in block
    assert "用户常在线：" not in block
    assert "不要主动开口" in block
    # 自己约过时间不是熬夜打扰他的理由。
    assert "你自己约过的时间也不算例外" in block


def test_activity_fades_old_samples_but_keeps_the_shape():
    now = time.time()
    bins = [0.0] * 24
    bins[9] = 10.0
    state = {
        "activity": {
            "weekday": bins,
            "weekend": [0.0] * 24,
            "samples": 10,
            "updated_at": now - 60 * 86400,
        }
    }
    short_half = module.activity_summary(state, 30)
    long_half = module.activity_summary(state, 60)
    # 半衰期 30 天，60 天前的样本只剩四分之一
    assert short_half["hours"][9] == pytest.approx(2.5, rel=0.03)
    assert long_half["hours"][9] == pytest.approx(5.0, rel=0.03)
    assert short_half["active"] == ["09:00–10:00"]


def test_activity_merges_a_range_that_crosses_midnight():
    bins = [0.0] * 24
    for hour in (22, 23, 0, 1):
        bins[hour] = 5.0
    state = {
        "activity": {
            "weekday": bins,
            "weekend": [0.0] * 24,
            "samples": 20,
            "updated_at": time.time(),
        }
    }
    info = module.activity_summary(state, 30)
    assert "22:00–02:00" in info["active"]


def test_activity_does_not_invent_a_weekend_shift_from_two_peaks():
    weekday = [0.0] * 24
    for hour in (8, 12, 21):
        weekday[hour] = 6.0
    weekend = [0.0] * 24
    for hour in (23, 0):
        weekend[hour] = 6.0
    state = {
        "activity": {
            "weekday": weekday,
            "weekend": weekend,
            "samples": 30,
            "updated_at": time.time(),
        }
    }
    info = module.activity_summary(state, 30)
    # 一天分成好几簇时，圆均值会算出没意义的偏移，宁可不提
    assert info["weekend_shift"] == ""


def test_activity_reports_the_shift_when_both_sides_are_tight():
    weekday = [0.0] * 24
    weekday[8] = 20.0
    weekend = [0.0] * 24
    weekend[11] = 20.0
    state = {
        "activity": {
            "weekday": weekday,
            "weekend": weekend,
            "samples": 40,
            "updated_at": time.time(),
        }
    }
    assert (
        module.activity_summary(state, 30)["weekend_shift"]
        == "周末比工作日晚约 3.0 小时"
    )


def test_activity_keeps_the_longest_quiet_stretches_only():
    bins = [0.0] * 24
    for hour in (9, 13, 21):
        bins[hour] = 10.0
    state = {
        "activity": {
            "weekday": bins,
            "weekend": [0.0] * 24,
            "samples": 40,
            "updated_at": time.time(),
        }
    }
    info = module.activity_summary(state, 30)
    assert info["quiet"] == ["14:00–21:00", "22:00–09:00"]


def test_activity_context_quotes_the_user_words_and_keeps_the_rules():
    plugin, state, _ = make_plugin()
    state["activity"] = {
        "weekday": [0.0] * 24,
        "weekend": [0.0] * 24,
        "samples": 0,
        "updated_at": 0.0,
        "note": "我通常凌晨一点才睡，七点起",
    }
    block = plugin.activity_context(state)
    assert "用户自己说的作息：我通常凌晨一点才睡，七点起" in block
    assert "看不出规律" in block
    assert "不要用作息推断她的心情" in block


@pytest.mark.asyncio
async def test_night_shift_is_saved_before_followup_chat_and_used_in_active_context(
    monkeypatch,
):
    plugin, state, event = make_plugin()
    original = "最近我在上夜班"
    waiting = asyncio.create_task(asyncio.sleep(3600))
    plugin.chat_tasks[event.unified_msg_origin] = waiting
    event.get_message_str = lambda: original
    await plugin.observe(event)
    plugin.save.assert_awaited()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    event.get_message_str = lambda: "早上好"
    await plugin.observe(event)
    row = state["recent_night_shift"]
    assert row["evidence"] == original
    assert row["expires_at"] - row["recorded_at"] == 7 * 86400
    assert not state.get("notes")
    block = plugin.activity_context(state)
    assert "近期安排【夜班】" in block and original in block
    assert "不能推断用户此刻在上班" in block
    monkeypatch.setattr(module.time, "time", lambda: row["expires_at"])
    assert original not in plugin.activity_context(state)


@pytest.mark.parametrize(
    "text",
    [
        "如果我最近上夜班。",
        "朋友说。我最近上夜班。",
        "我最近上夜班吗？",
        "我朋友最近上夜班。",
        "我昨天上夜班。",
        "我最近不再上夜班？",
    ],
)
def test_recent_shift_ignores_unconfirmed_or_other_people(text):
    state = {}
    module.observe_recent_schedule(state, text, time.time())
    assert "recent_night_shift" not in state


def test_recent_shift_respects_scope_and_end_of_arrangement():
    now = datetime(2026, 12, 9, 9).timestamp()  # Wednesday in server local time.
    state = {}
    module.observe_recent_schedule(state, "这周我都上夜班。", now)
    weekly = state["recent_night_shift"]
    assert datetime.fromtimestamp(weekly["expires_at"]) == datetime(2026, 12, 14, 12)
    module.observe_recent_schedule(state, "今晚我上夜班。", now + 1)
    module.observe_recent_schedule(state, "我上完夜班了。", now + 2)
    assert state["recent_night_shift"] == weekly
    module.observe_recent_schedule(state, "我换回白班了。", now + 3)
    assert "recent_night_shift" not in state
    module.observe_recent_schedule(state, "明晚我上夜班。", now)
    row = state["recent_night_shift"]
    assert datetime.fromtimestamp(row["starts_at"]) == datetime(2026, 12, 10)
    assert datetime.fromtimestamp(row["expires_at"]) == datetime(2026, 12, 11, 12)
    module.observe_recent_schedule(state, "我上完夜班了。", now + 1)
    assert state["recent_night_shift"] == row
    module.observe_recent_schedule(state, "我上完夜班了。", row["starts_at"] + 1)
    assert "recent_night_shift" not in state


@pytest.mark.asyncio
async def test_observe_records_activity_for_each_inbound_message():
    plugin, state, event = make_plugin()
    await plugin.observe(event)
    activity = state["activity"]
    assert activity["samples"] == 1
    stamp = time.localtime(activity["updated_at"])
    bins = activity["weekend"] if stamp.tm_wday >= 5 else activity["weekday"]
    assert bins[stamp.tm_hour] == pytest.approx(1.0)
    assert state["last_inbound"] > 0


@pytest.mark.asyncio
async def test_activity_page_actions_save_note_and_reset_statistics():
    plugin, state, event = make_plugin()
    page = module.CompanionPageAPI(plugin)
    umo = event.unified_msg_origin
    for _ in range(4):
        module.record_activity(state, _at(2, 8), 30)
    await page.perform(
        {"umo": umo, "action": "activity_note", "note": "  我一般八点到公司  "}
    )
    assert state["activity"]["note"] == "我一般八点到公司"
    await page.perform({"umo": umo, "action": "activity_reset"})
    assert state["activity"]["samples"] == 0
    assert state["activity"]["weekday"][8] == 0
    # 清空统计不等于抹掉用户说过的作息
    assert state["activity"]["note"] == "我一般八点到公司"


def test_global_frequency_requires_user_evidence_and_expires():
    plugin, state, _ = make_plugin()
    payload = {
        "rhythm_minutes": 90,
        "rhythm_reason": "用户希望少点消息",
        "rhythm_scope": "global",
        "rhythm_evidence": "今天少找我一点",
    }
    plugin.update_rhythm(state, payload)
    assert "rhythm_minutes" not in state
    plugin.update_rhythm(state, payload, user_text="今天少找我一点，我有事")
    assert state["rhythm_minutes"] == 90
    assert state["rhythm_expires_at"] > time.time()
    state["rhythm_expires_at"] = time.time() - 1
    assert 3000 <= plugin.interval(state) <= 4200


@pytest.mark.asyncio
async def test_preview_does_not_adjust_rhythm_but_silent_does():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","rhythm_minutes":90,"rhythm_reason":"wait for fresh ideas"}'
    )
    await plugin.turn(event.unified_msg_origin, preview=True)
    assert "rhythm_minutes" not in state
    await plugin.turn(event.unified_msg_origin)
    assert state["rhythm_minutes"] == 90
    assert 4800 <= state["next_due"] - time.time() <= 6000


def test_rhythm_preserves_one_shot_and_event_priority():
    plugin, state, _ = make_plugin()
    state["next_due"] = time.time() + 600
    plugin.update_rhythm(
        state,
        {"rhythm_minutes": 90, "rhythm_reason": "slower", "next_check_minutes": 10},
    )
    assert state["next_due"] - time.time() < 601
    state["events"] = [{"id": "event"}]
    plugin.update_rhythm(state, {"rhythm_minutes": 90, "rhythm_reason": "slower"})
    assert state["next_due"] - time.time() <= 30


def test_speak_commitment_bounds_cancel_and_gate():
    plugin, state, _ = make_plugin()
    plugin.update_speak_commitment(state, {"next_speak_minutes": True})
    assert not state.get("next_speak_at")
    assert state["journal"][-1]["action"] == "speak_ignored"
    plugin.update_speak_commitment(state, {"next_speak_minutes": 2})
    assert 5 * 60 - 1 < state["next_speak_at"] - time.time() <= 5 * 60
    plugin.update_speak_commitment(state, {"next_speak_minutes": 9999})
    assert state["next_speak_at"] - time.time() <= 1440 * 60
    plugin.update_speak_commitment(
        state, {"next_speak_minutes": 45, "next_speak_reason": "晚饭后想聊聊今天的进展"}
    )
    # 新约定排队，不再顶掉最早那条：45 分钟这条要在队列里，真正唤醒仍看最早。
    scheduled = [
        item
        for item in plugin.speak_schedule(state)
        if item["reason"] == "晚饭后想聊聊今天的进展"
    ]
    assert scheduled and 44 * 60 < scheduled[0]["at"] - time.time() <= 45 * 60
    assert 5 * 60 - 1 < state["next_speak_at"] - time.time() <= 5 * 60
    assert state["journal"][-1]["action"] == "speak_scheduled"
    plugin.update_speak_commitment(state, {"next_speak_minutes": 0})
    assert not state.get("next_speak_at")
    assert state["journal"][-1]["action"] == "speak_cancelled"
    plugin.config["self_scheduled_speak"] = False
    plugin.update_speak_commitment(state, {"next_speak_minutes": 30})
    assert not state.get("next_speak_at")


def test_speak_commitment_accepts_numeric_strings_from_models():
    plugin, state, _ = make_plugin()
    plugin.update_speak_commitment(state, {"next_speak_minutes": "45"})
    assert 44 * 60 < state["next_speak_at"] - time.time() <= 45 * 60
    plugin.update_speak_commitment(state, {"next_speak_minutes": "0"})
    assert not state.get("next_speak_at")
    plugin.update_speak_commitment(state, {"next_speak_minutes": "soon"})
    assert not state.get("next_speak_at")
    assert state["journal"][-1]["action"] == "speak_ignored"
    plugin.update_speak_commitment(state, {"next_speak_minutes": float("nan")})
    assert not state.get("next_speak_at")
    assert state["journal"][-1]["action"] == "speak_ignored"


def test_bad_speak_value_never_breaks_a_round_that_already_produced_a_reply():
    plugin, state, _ = make_plugin()
    # 行动路径在发送消息前写入约定；无法识别的值必须只是忽略，不能抛错。
    plugin.update_speak_commitment(state, {"next_speak_minutes": {"bad": 1}})
    assert not state.get("next_speak_at")
    assert state["speak_ignored_reason"]


def test_speak_commitment_waits_for_pause():
    plugin, state, _ = make_plugin()
    state.update(pause_until=time.time() + 3600, pause_mode="all")
    plugin.update_speak_commitment(
        state, {"next_speak_minutes": 30, "next_speak_reason": "想分享进展"}
    )
    assert state["next_speak_at"] == state["pause_until"]


def test_wake_at_honors_self_scheduled_opening():
    plugin, state, _ = make_plugin()
    state["next_due"] = time.time() + 3600
    state["next_speak_at"] = time.time() + 600
    assert plugin.wake_at(state) == state["next_speak_at"]
    state["next_speak_at"] = time.time() + 7200
    assert plugin.wake_at(state) == state["next_due"]
    state.pop("next_speak_at")
    assert plugin.wake_at(state) == state["next_due"]


def test_wake_at_never_delays_immediate_wake():
    plugin, state, _ = make_plugin()
    # next_due 0 means "wake now" (立即判断 / page "now"); a pending future
    # opening must not postpone it.
    state["next_due"] = 0
    state["next_speak_at"] = time.time() + 60
    assert plugin.wake_at(state) == 0
    state.pop("next_due")
    assert plugin.wake_at(state) == 0
    state["next_speak_at"] = time.time() - 5
    assert plugin.wake_at(state) == 0


def test_disabled_self_scheduled_speak_drops_pending_commitment():
    plugin, state, _ = make_plugin()
    state["next_speak_at"] = time.time() - 1
    state["next_speak_reason"] = "想聊聊"
    plugin.config["self_scheduled_speak"] = False
    assert plugin.consume_speak_commitment(state) == ""
    assert not state.get("next_speak_at")
    assert state["journal"][-1]["action"] == "speak_dropped"


def test_consume_speak_commitment_pops_due_only():
    plugin, state, _ = make_plugin()
    assert plugin.consume_speak_commitment(state) == ""
    state["next_speak_at"] = time.time() + 600
    assert plugin.consume_speak_commitment(state) == ""
    assert state["next_speak_at"]
    state["next_speak_at"] = time.time() - 1
    state["next_speak_reason"] = "想分享刚写完的一段"
    reason = plugin.consume_speak_commitment(state)
    assert reason == "想分享刚写完的一段"
    assert not state.get("next_speak_at")
    assert state["last_speak_commitment"]["reason"] == "想分享刚写完的一段"
    assert state["journal"][-1]["action"] == "speak_due"


@pytest.mark.asyncio
async def test_speak_due_round_shows_commitment_in_decision_prompt():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","reason":"暂时没有新内容"}'
    )
    await plugin.turn(event.unified_msg_origin, speak_due="想分享刚想到的结尾")
    prompt = plugin.context.llm_generate.call_args.kwargs["prompt"]
    assert "你自己约定的开口时间" in prompt
    assert "想分享刚想到的结尾" in prompt


@pytest.mark.asyncio
async def test_pending_speak_commitment_visible_and_decision_can_reschedule():
    plugin, state, event = make_plugin()
    state["next_speak_at"] = time.time() + 1800
    state["next_speak_reason"] = "睡前道晚安"
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","reason":"等到约定时间再说","next_speak_minutes":60,"next_speak_reason":"晚安提前一点"}'
    )
    await plugin.turn(event.unified_msg_origin)
    prompt = plugin.context.llm_generate.call_args.kwargs["prompt"]
    assert "已和自己约定" in prompt
    assert "睡前道晚安" in prompt
    # 新的约定排在原有那条后面，两条都在；唤醒时间仍取最早的"睡前道晚安"。
    reasons = [item["reason"] for item in plugin.speak_schedule(state)]
    assert "睡前道晚安" in reasons and "晚安提前一点" in reasons
    rescheduled = next(
        item
        for item in plugin.speak_schedule(state)
        if item["reason"] == "晚安提前一点"
    )
    assert 59 * 60 < rescheduled["at"] - time.time() <= 60 * 60
    assert state["next_speak_reason"] == "睡前道晚安"


@pytest.mark.asyncio
async def test_action_result_can_schedule_next_speak():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"create","task":"写一段短文","reason":"有想写的内容"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"跟你说个刚想到的点子","summary":"分享了点子","next_speak_minutes":120,"next_speak_reason":"两小时后说读后感"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert 119 * 60 < state["next_speak_at"] - time.time() <= 120 * 60
    assert state["next_speak_reason"] == "两小时后说读后感"


@pytest.mark.asyncio
async def test_preview_does_not_store_speak_commitment():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","reason":"preview only","next_speak_minutes":30}'
    )
    await plugin.turn(event.unified_msg_origin, preview=True)
    assert not state.get("next_speak_at")
    await plugin.turn(event.unified_msg_origin)
    assert state["next_speak_at"] > time.time()


@pytest.mark.asyncio
async def test_run_due_defers_and_drops_speak_commitment():
    plugin, state, _ = make_plugin()
    umo = "test:FriendMessage:123"
    state.update(
        pause_until=time.time() + 3600,
        pause_mode="all",
        next_due=time.time() + 3600,
    )
    state["next_speak_at"] = time.time() + 60
    await plugin.run_due(umo)
    assert state["next_speak_at"] == state["pause_until"]
    state.update(pause_until=0, pause_mode="", next_due=time.time() + 60)
    state["usage"] = {"day": time.strftime("%Y-%m-%d"), "checks": 999}
    state["next_speak_at"] = time.time() + 60
    state["next_speak_reason"] = "想聊聊"
    await plugin.run_due(umo)
    assert not state.get("next_speak_at")
    assert state["journal"][-1]["action"] == "speak_dropped"


@pytest.mark.asyncio
async def test_run_due_fires_committed_opening_and_actually_speaks():
    """到点真正唤醒并开口：约定被消耗、提示词带标记、消息真的发出。"""
    plugin, state, event = make_plugin()
    state["next_due"] = time.time() + 3600
    state["next_speak_at"] = time.time() - 1
    state["next_speak_reason"] = "想聊聊今天的小事"
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"chat","task":"说说今天的小事","reason":"到点开口"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"刚才突然想起一件小事，想说说。","summary":"到点说了句话"}'
    )
    await plugin.run_due(event.unified_msg_origin)
    assert not state.get("next_speak_at")
    assert state["last_turn"]["trigger"] == "speak"
    prompt = plugin.context.llm_generate.call_args.kwargs["prompt"]
    assert "已到你自己约定的开口时间" in prompt
    assert "想聊聊今天的小事" in prompt
    texts = [
        "".join(getattr(part, "text", "") for part in call.args[0].chain)
        for call in event.send.await_args_list
    ]
    assert any("刚才突然想起一件小事" in text for text in texts)


@pytest.mark.asyncio
async def test_speak_wish_is_kept_across_rounds_and_shown_to_her():
    """她想说却没说出口的话要跨轮保留，并在下一轮提示词里让她自己看到。"""
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","reason":"还没到时候","speak_wish":"想问问她面试结果，别显得催"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["speak_wish"] == "想问问她面试结果，别显得催"
    assert state["speak_wish_at"] <= time.time()
    assert any(item["action"] == "wish_kept" for item in state["journal"])
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","reason":"还是先不说"}'
    )
    await plugin.turn(event.unified_msg_origin)
    prompt = plugin.context.llm_generate.call_args.kwargs["prompt"]
    assert "你之前留给自己的念头" in prompt
    assert "面试结果" in prompt
    assert state["speak_wish"] == "想问问她面试结果，别显得催"


def test_speak_wish_repeat_counts_shelvings_and_replaces_on_new_note():
    plugin, state, _ = make_plugin()
    plugin.update_speak_wish(state, {"speak_wish": "想聊聊那本书的结尾"})
    first = state["speak_wish_at"]
    # 同一轮内决策与行动都复述同一句，不该重复计数
    plugin.update_speak_wish(state, {"speak_wish": "想聊聊那本书的结尾"})
    assert state["speak_wish_kept"] == 0
    # 到了下一轮还惦记着，才算搁置一轮
    state["speak_wish_kept_at"] = time.time() - 120
    plugin.update_speak_wish(state, {"speak_wish": "想聊聊那本书的结尾"})
    assert state["speak_wish_kept"] == 1
    assert state["speak_wish_at"] == first
    plugin.update_speak_wish(state, {"speak_wish": "换成想问问她今天累不累"})
    assert state["speak_wish"] == "换成想问问她今天累不累"
    assert state["speak_wish_kept"] == 0


def test_speak_wish_can_be_dropped_expired_and_gated():
    plugin, state, _ = make_plugin()
    plugin.update_speak_wish(state, {"speak_wish": "想说的话"})
    plugin.update_speak_wish(state, {"speak_wish_clear": True})
    assert not state.get("speak_wish")
    assert state["journal"][-1]["action"] == "wish_cleared"
    plugin.update_speak_wish(state, {"speak_wish": "还惦记着一句晚安"})
    state["speak_wish_at"] = time.time() - 25 * 3600
    plugin.expire_speak_wish(state)
    assert not state.get("speak_wish")
    assert state["journal"][-1]["action"] == "wish_faded"
    plugin.update_speak_wish(state, {"speak_wish": "新念头"})
    plugin.config["self_scheduled_speak"] = False
    plugin.update_speak_wish(state, {"speak_wish": "关掉后不该记"})
    assert state["speak_wish"] == "新念头"


@pytest.mark.asyncio
async def test_committed_opening_releases_the_held_note():
    """到点真的说了话，心里那句话就算说完了，不能继续挂着提醒她。"""
    plugin, state, event = make_plugin()
    state.update(
        next_due=time.time() + 3600,
        next_speak_at=time.time() - 1,
        speak_wish="想跟她说说今天的小事",
        speak_wish_at=time.time() - 600,
    )
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"chat","task":"说说今天的小事","reason":"到点开口"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"今天有件小事想跟你说。","summary":"说了"}'
    )

    async def submit(chain, **kwargs):
        return await plugin.deliver(event, chain, **kwargs)

    event.send.side_effect = submit
    await plugin.run_due(event.unified_msg_origin)
    assert not state.get("speak_wish")
    assert any(item["action"] == "wish_spoken" for item in state["journal"])


@pytest.mark.asyncio
async def test_opening_without_reason_still_counts_as_her_own_commitment():
    """只约了时间没写原因时，这一轮仍是"到点开口"，不能被当成普通唤醒。"""
    plugin, state, event = make_plugin()
    state.update(next_due=time.time() + 3600, next_speak_at=time.time() - 1)
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","reason":"暂时没话"}'
    )
    await plugin.run_due(event.unified_msg_origin)
    prompt = plugin.context.llm_generate.call_args.kwargs["prompt"]
    assert "已到你自己约定的开口时间" in prompt
    assert state["last_turn"]["trigger"] == "speak"


@pytest.mark.asyncio
async def test_silent_round_keeps_the_held_note():
    plugin, state, event = make_plugin()
    state.update(
        next_due=time.time() + 3600,
        next_speak_at=time.time() - 1,
        speak_wish="想跟她说说今天的小事",
        speak_wish_at=time.time() - 60,
    )
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","reason":"她好像很忙，先不说"}'
    )
    await plugin.run_due(event.unified_msg_origin)
    assert state["speak_wish"] == "想跟她说说今天的小事"


@pytest.mark.asyncio
async def test_plain_decision_is_repaired_before_execution():
    plugin, _, event = make_plugin()
    plugin.context.llm_generate.side_effect = [
        SimpleNamespace(completion_text="我想继续写昨天的故事。"),
        SimpleNamespace(
            completion_text='{"action":"create","task":"continue story","reason":"unfinished"}'
        ),
    ]
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"a story","summary":"written"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert plugin.context.tool_loop_agent.await_count == 1
    assert event.send.await_count == 1


@pytest.mark.asyncio
async def test_completed_task_entry_is_removed_before_now_action():
    plugin, _, event = make_plugin()
    task = asyncio.create_task(asyncio.sleep(0))
    await task
    plugin.running[event.unified_msg_origin] = task
    result = await module.CompanionPageAPI(plugin).perform(
        {"umo": event.unified_msg_origin, "action": "now"}
    )
    assert result["status"] == "ok"
    assert event.unified_msg_origin not in plugin.running


@pytest.mark.asyncio
async def test_manual_plan_survives_automatic_plan_replacement():
    plugin, state, event = make_plugin()
    await module.CompanionPageAPI(plugin).perform(
        {"umo": event.unified_msg_origin, "action": "plan", "value": "write my story"}
    )
    module.apply_plan(state, {"future_task": ""})
    assert state["future_task"] == "write my story"
    assert state["manual_plan"] == "write my story"


@pytest.mark.asyncio
async def test_manual_task_bypasses_discretionary_silence():
    plugin, state, event = make_plugin()
    state["manual_plan"] = "send a new thought"
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"new thought","summary":"sent","manual_plan_completed":true}'
    )
    await plugin.turn(event.unified_msg_origin)
    plugin.context.llm_generate.assert_not_called()
    plugin.context.tool_loop_agent.assert_awaited_once()
    assert not state["manual_plan"]
    event.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_blocked_manual_task_is_retained():
    plugin, state, event = make_plugin()
    state["manual_plan"] = "draw a picture"
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"","summary":"unavailable","blocked_reason":"image tool disabled","manual_plan_completed":true}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["manual_plan"] == "draw a picture"
    assert state["last_turn"]["status"] == "blocked"
    assert "image tool disabled" in state["plan_status"]


@pytest.mark.asyncio
async def test_explicit_continuous_manual_task_schedules_when_model_omits_delay():
    plugin, state, event = make_plugin()
    state["manual_plan"] = "连续主动聊天"
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"a new thought","summary":"one message"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["next_task"]
    assert 85 <= state["next_due"] - time.time() <= 90
    await plugin.turn(event.unified_msg_origin)
    assert state["rounds"] == 2
    assert event.send.await_count == 2
    assert "第 3 轮" in state["continuation_status"]


@pytest.mark.asyncio
async def test_tool_notice_sent_without_arguments_or_raw_result():
    plugin, _, event = make_plugin()
    plugin.config["show_tool_calls"] = True
    plugin.context.get_config = lambda *_: {
        "provider_settings": {"show_tool_use_status": True}
    }
    plugin.deliver = AsyncMock()
    await plugin.tool_notice(event, "llm_poke_user", "开始调用")
    plugin.deliver.assert_awaited_once()
    event.quiet = True
    await plugin.tool_notice(event, "llm_poke_user", "已返回")
    assert plugin.deliver.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "show_call,show_result,expected",
    [(False, False, 0), (False, True, 0), (True, False, 1), (True, True, 2)],
)
async def test_native_astrbot_tool_visibility_switch_matrix(
    show_call, show_result, expected
):
    plugin, _, event = make_plugin()
    plugin.context.get_config = lambda *_: {
        "provider_settings": {
            "show_tool_use_status": show_call,
            "show_tool_call_result": show_result,
        }
    }
    plugin.deliver = AsyncMock()
    await plugin.tool_notice(event, "port_check", "开始调用")
    await plugin.tool_notice(event, "port_check", "返回结果", "x" * 200)
    assert plugin.deliver.await_count == expected
    if show_call and show_result:
        chain = plugin.deliver.call_args.args[1]
        text = chain.get_plain_text()
        assert text == "🔨 调用工具: port_check\n📎 返回结果: " + "x" * 67 + "..."


@pytest.mark.asyncio
async def test_service_rechecked_each_round_and_change_visible(monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion import service_check

    plugin, state, _ = make_plugin()
    state["next_task"] = "等待 ComfyUI 启动后补画"
    probe = AsyncMock(
        side_effect=[
            {"status": "unknown", "detail": "connection refused", "checked_at": 1},
            {"status": "ready", "detail": "responded", "checked_at": 2},
        ]
    )
    monkeypatch.setattr(service_check, "probe_comfyui", probe)
    first = await service_check.refresh_services(plugin, state, [])
    second = await service_check.refresh_services(plugin, state, [])
    assert "unknown" in first and "ready" in second
    assert state["comfyui_observation"]["changed"]
    assert probe.await_count == 2
    assert "不要再催用户开启" in second


@pytest.mark.asyncio
async def test_unrelated_task_does_not_probe(monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion import service_check

    plugin, state, _ = make_plugin()
    probe = AsyncMock()
    monkeypatch.setattr(service_check, "probe_comfyui", probe)
    await service_check.refresh_services(plugin, state, [])
    probe.assert_not_called()


@pytest.mark.asyncio
async def test_invalid_service_address_is_unknown():
    from data.plugins.astrbot_plugin_autonomous_companion.service_check import (
        probe_comfyui,
    )

    result = await probe_comfyui("file:///bad")
    assert result["status"] == "unknown"


@pytest.mark.asyncio
async def test_generic_file_condition_detects_change_without_reading_content(tmp_path):
    from data.plugins.astrbot_plugin_autonomous_companion.conditions import (
        refresh_conditions,
    )

    plugin, state, event = make_plugin()
    path = tmp_path / "output.txt"
    plugin.config["condition_file_roots"] = [str(tmp_path)]
    state["conditions"] = [{"id": "output", "kind": "file", "path": str(path)}]
    await refresh_conditions(plugin, event, {})
    assert state["condition_observations"][0]["detail"]["exists"] is False
    path.write_text("actual output", encoding="utf-8")
    await refresh_conditions(plugin, event, {})
    observation = state["condition_observations"][0]
    assert observation["changed"]
    assert observation["detail"]["exists"]
    assert "actual output" not in json.dumps(observation)


@pytest.mark.asyncio
async def test_unapproved_tool_condition_never_executes():
    from data.plugins.astrbot_plugin_autonomous_companion.conditions import (
        refresh_conditions,
    )

    plugin, state, event = make_plugin()
    plugin.tools = lambda *_: pytest.fail("must not resolve unapproved tool")
    state["conditions"] = [
        {
            "id": "job",
            "kind": "tool",
            "tool": "generate_image",
            "args": {"job_id": "real-id"},
        }
    ]
    await refresh_conditions(plugin, event, {})
    assert state["condition_observations"][0]["status"] == "unknown"


@pytest.mark.asyncio
async def test_file_outside_roots_is_unknown(tmp_path):
    from data.plugins.astrbot_plugin_autonomous_companion.conditions import (
        refresh_conditions,
    )

    plugin, state, event = make_plugin()
    state["conditions"] = [
        {"id": "file", "kind": "file", "path": str(tmp_path / "missing")}
    ]
    await refresh_conditions(plugin, event, {})
    assert state["condition_observations"][0]["status"] == "unknown"


def test_conditions_are_persisted_and_validation_is_atomic():
    state = {}
    module.apply_plan(
        state,
        {
            "conditions": [
                {"id": "job", "kind": "http", "url": "http://127.0.0.1:1234/tasks/id"}
            ]
        },
    )
    assert state["conditions"][0]["id"] == "job"
    with pytest.raises(ValueError):
        module.apply_plan(
            state, {"future_task": "bad", "conditions": [{"kind": "submit"}]}
        )
    assert "future_task" not in state


def test_repeated_failure_cooldown_and_evidence_sources():
    from data.plugins.astrbot_plugin_autonomous_companion.lifecycle import (
        note_failure,
        record_evidence,
    )

    state = {}
    for _ in range(3):
        failure = note_failure(state, "image:job", "service unavailable")
    assert failure["count"] == 3
    assert failure["until"] > time.time()
    different = note_failure(state, "image:job", "different error")
    assert different["count"] == 1
    record_evidence(state, "model_report", "saved work")
    record_evidence(state, "work_saved", "actual file receipt")
    assert state["evidence"][0]["source"] != state["evidence"][1]["source"]


def test_appointment_evidence_and_resolution_stop_reminders():
    from data.plugins.astrbot_plugin_autonomous_companion.lifecycle import (
        due_appointments,
    )

    state = {}
    module.apply_plan(
        state,
        {
            "appointment_updates": [
                {"title": "面试", "due_at": time.time() + 1200, "evidence": "明天面试"}
            ]
        },
        user_text="我明天面试",
    )
    assert len(due_appointments(state)) == 1
    identifier = state["appointments"][0]["id"]
    module.apply_plan(
        state,
        {
            "appointment_updates": [
                {
                    "id": identifier,
                    "status": "resolved",
                    "result": "通过了",
                    "evidence": "面试通过了",
                }
            ]
        },
        user_text="面试通过了",
    )
    assert not due_appointments(state)
    assert state["appointments"][0]["result"] == "通过了"


def test_appointment_does_not_invent_user_evidence():
    state = {}
    module.apply_plan(
        state,
        {
            "appointment_updates": [
                {"title": "考试", "due_at": time.time() + 1000, "evidence": "明天考试"}
            ]
        },
        user_text="你好",
    )
    assert state["appointments"] == []


@pytest.mark.asyncio
async def test_three_real_tool_failures_block_identical_call():
    from data.plugins.astrbot_plugin_autonomous_companion.lifecycle import (
        note_failure,
        tool_key,
    )

    plugin, state, event = make_plugin()
    event.owner = plugin
    key = tool_key("test", {})
    for _ in range(3):
        note_failure(state, key, "same failure")
    tool = module.BudgetTool(
        module.FunctionTool(name="test", description="test", parameters={}), event
    )
    results = [result async for result in tool.call(None)]
    assert results[0].isError
    assert state["tool_calls"] == 0


@pytest.mark.asyncio
async def test_null_optional_action_fields_do_not_break_continuation():
    plugin, state, event = make_plugin()
    state["manual_plan"] = "连续主动聊天"
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"hello","summary":null,"next_task":null,"blocked_reason":null,"continue_after_seconds":null}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["next_task"]
    assert state["next_due"] > time.time()
    event.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_nontext_next_task_is_validated_before_strip():
    plugin, state, event = make_plugin()
    state["manual_plan"] = "连续主动聊天"
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"hello","next_task":123}'
    )
    with pytest.raises(ValueError, match="next_task"):
        await plugin.turn(event.unified_msg_origin)


@pytest.mark.asyncio
async def test_template_mcp_recovers_only_configured_enabled_service():
    from data.plugins.astrbot_plugin_autonomous_companion.mcp_recovery import (
        recover_template_tools,
    )

    plugin, state, _ = make_plugin()
    state["comfyui_observation"] = {"status": "ready"}
    tools = []

    async def enable(*args, **kwargs):
        tools.extend(
            SimpleNamespace(name=name, active=True)
            for name in ("list_templates", "get_template", "run_template")
        )

    manager = SimpleNamespace(
        get_full_tool_set=lambda: SimpleNamespace(tools=tools),
        load_mcp_config=lambda: {"mcpServers": {"ComfyUI生图": {"active": True}}},
        mcp_client_dict={},
        enable_mcp_server=AsyncMock(side_effect=enable),
        disable_mcp_server=AsyncMock(),
    )
    plugin.context.get_llm_tool_manager = lambda: manager
    assert "工具齐全" in await recover_template_tools(plugin, state)
    await recover_template_tools(plugin, state)
    manager.enable_mcp_server.assert_awaited_once()


@pytest.mark.asyncio
async def test_template_mcp_does_not_enable_disabled_server():
    from data.plugins.astrbot_plugin_autonomous_companion.mcp_recovery import (
        recover_template_tools,
    )

    plugin, state, _ = make_plugin()
    state["comfyui_observation"] = {"status": "ready"}
    manager = SimpleNamespace(
        get_full_tool_set=lambda: SimpleNamespace(tools=[]),
        load_mcp_config=lambda: {"mcpServers": {"ComfyUI生图": {"active": False}}},
        enable_mcp_server=AsyncMock(),
    )
    plugin.context.get_llm_tool_manager = lambda: manager
    assert "已停用" in await recover_template_tools(plugin, state)
    manager.enable_mcp_server.assert_not_called()


@pytest.mark.asyncio
async def test_any_user_message_prioritizes_chat_without_deleting_task():
    plugin, state, event = make_plugin()
    event.get_extra = lambda _: False
    event.get_sender_name = lambda: "user"
    event.get_self_id = lambda: "bot"
    event.get_message_str = lambda: "先别弄了"
    state.update(
        manual_plan="连续主动", next_task="continue", window_end=time.time() + 900
    )
    await plugin.observe(event)
    assert state["manual_plan"] == "连续主动"
    assert not state["next_task"]
    assert not state.get("pause_until")
    assert state["next_due"] > time.time()


@pytest.mark.asyncio
async def test_input_status_notice_does_not_cancel_proactive():
    plugin, state, event = make_plugin()
    event.message_obj = SimpleNamespace(
        raw_message={
            "post_type": "notice",
            "notice_type": "notify",
            "sub_type": "input_status",
        }
    )
    state.update(next_task="continue", window_end=time.time() + 900)
    await plugin.observe(event)
    assert state["next_task"] == "continue"
    assert not plugin.revisions


@pytest.mark.asyncio
async def test_cancel_temporary_task_clears_resume_state():
    plugin, state, event = make_plugin()
    state.update(
        manual_plan="temporary",
        future_task="temporary",
        next_task="continue",
        execution_checkpoint={"pending": True},
        window_end=time.time() + 900,
    )
    await module.CompanionPageAPI(plugin).perform(
        {"umo": event.unified_msg_origin, "action": "cancel_plan"}
    )
    assert not state["manual_plan"] and not state["next_task"]
    assert "execution_checkpoint" not in state


@pytest.mark.asyncio
async def test_deleted_project_is_not_recreated_by_old_model_context():
    plugin, state, event = make_plugin()
    state["projects"] = [{"id": "old", "title": "旧项目", "status": "active"}]
    await module.CompanionPageAPI(plugin).perform(
        {"umo": event.unified_msg_origin, "action": "project_delete", "id": "old"}
    )
    module.apply_plan(
        state, {"project_updates": [{"title": "旧项目", "goal": "again"}]}
    )
    assert not state["projects"]


def test_cancelled_task_cannot_reappear_in_future_plan():
    from data.plugins.astrbot_plugin_autonomous_companion.cancellations import (
        clear_cancelled_work,
        remember_cancellation,
    )

    state = {
        "future_task": "服务恢复后给白画张新画",
        "execution_checkpoint": {"task": "给白画张新画"},
    }
    remember_cancellation(state, ["给白画张新画"])
    clear_cancelled_work(state)
    assert not state["future_task"]
    assert "execution_checkpoint" not in state
    module.apply_plan(state, {"future_task": "服务恢复后给白画张新画"})
    assert not state["future_task"]


def test_cancelling_one_drawing_does_not_cancel_all_future_art():
    from data.plugins.astrbot_plugin_autonomous_companion.cancellations import related

    assert not related("给白画张新画", "给白画一张不同风景")


def test_missing_tool_weather_query_is_not_automatically_verified():
    from data.plugins.astrbot_plugin_autonomous_companion.execution_proof import (
        execution_verdict,
    )

    event = SimpleNamespace(
        action_receipts=[],
        execution_contract={
            "mode": "action",
            "steps": [
                {
                    "goal": "查询天气",
                    "tools": [],
                    "accept": "observed",
                    "kind": "external",
                }
            ],
        },
    )
    assert execution_verdict(event, "contract")[0] == "unexecuted"


@pytest.mark.asyncio
async def test_outbox_snapshot_preserves_file_when_original_changes(
    tmp_path, monkeypatch
):
    from data.plugins.astrbot_plugin_autonomous_companion import outbox

    monkeypatch.setattr(outbox.StarTools, "get_data_dir", lambda _: tmp_path / "store")
    original = tmp_path / "code.py"
    original.write_text("original", encoding="utf-8")
    state = {
        "work_library": [
            {"id": "code", "kind": "code", "title": "code", "path": str(original)}
        ]
    }
    outbox.enqueue_work(state, "code")
    original.write_text("changed", encoding="utf-8")
    chain = await outbox.output_chain(
        SimpleNamespace(config={}), state, state["outbox"][0]
    )
    assert Path(chain.chain[0].file).read_text(encoding="utf-8") == "original"


@pytest.mark.asyncio
async def test_long_synced_novel_exports_complete_file(tmp_path, monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion import outbox

    monkeypatch.setattr(outbox.StarTools, "get_data_dir", lambda _: tmp_path)
    body = "正文" * 5000
    state = {
        "work_library": [
            {"id": "novel", "kind": "text", "title": "novel", "inline_content": body}
        ]
    }
    outbox.enqueue_work(state, "novel")
    chain = await outbox.output_chain(
        SimpleNamespace(config={}), state, state["outbox"][0]
    )
    assert Path(chain.chain[0].file).read_text(encoding="utf-8") == body


def test_checkpoint_selection_rotates_between_pending_tasks():
    from data.plugins.astrbot_plugin_autonomous_companion.checkpoint import (
        next_checkpoint,
    )

    state = {
        "execution_checkpoints": {
            "a": {"task": "one", "cid": "cid", "pending": True, "updated_at": 1},
            "b": {"task": "two", "cid": "cid", "pending": True, "updated_at": 2},
        }
    }
    assert next_checkpoint(state, "cid")["task"] == "one"
    state["execution_checkpoints"]["a"]["next_attempt_at"] = time.time() + 100
    assert next_checkpoint(state, "cid")["task"] == "two"


@pytest.mark.asyncio
async def test_cancelled_task_cannot_be_saved_as_memo():
    from data.plugins.astrbot_plugin_autonomous_companion.cancellations import (
        remember_cancellation,
    )

    plugin, state, event = make_plugin()
    event.owner = plugin
    remember_cancellation(state, ["给白画张新画"])
    tool = module.BudgetTool(
        module.FunctionTool(name="pc_manage_memo", description="memo", parameters={}),
        event,
    )
    results = [item async for item in tool.call(None, content="恢复后给白画张新画")]
    assert results[0].isError
    assert state["tool_calls"] == 0


def test_dialogue_step_does_not_require_fake_tool_receipt():
    from data.plugins.astrbot_plugin_autonomous_companion.execution_proof import (
        execution_verdict,
    )

    event = SimpleNamespace(
        action_receipts=[{"tool": "memo", "status": "success"}],
        execution_contract={
            "mode": "action",
            "steps": [
                {"goal": "记录", "tools": ["memo"], "accept": "success"},
                {
                    "goal": "向用户打招呼",
                    "tools": [],
                    "accept": "observed",
                    "kind": "reply",
                },
            ],
        },
    )
    assert execution_verdict(event, "contract")[0] == "verified"


def test_embedded_page_uses_sandbox_compatible_dialogs():
    import re

    root = Path(__file__).parents[1] / "pages" / "我只在乎你"
    assert "./dialogs.js" in (root / "index.html").read_text(encoding="utf-8")
    for name in ("app.js", "plans.js", "library.js"):
        script = (root / name).read_text(encoding="utf-8")
        assert not re.search(r"\b(?:confirm|prompt)\s*\(", script)
    assert (
        'await pageConfirm("停止此项目并删除进展记录？已保存的作品文件不会删除。")'
        in (root / "plans.js").read_text(encoding="utf-8")
    )


def test_library_backfills_real_receipts_and_text_read(tmp_path):
    from data.plugins.astrbot_plugin_autonomous_companion.library import (
        backfill_library,
        read_library_text,
    )

    text = tmp_path / "novel.md"
    text.write_text("实际小说正文", encoding="utf-8")
    state = {
        "journal": [
            {
                "action": "tool_result",
                "summary": "safe_write: "
                + json.dumps({"ok": True, "data": {"ok": True, "file": str(text)}}),
            }
        ],
        "last_turn": {
            "tool_receipts": [
                {
                    "tool": "run_template",
                    "result": json.dumps(
                        {
                            "status": "completed",
                            "outputs": {
                                "one": {
                                    "type": "image",
                                    "url": "http://localhost/view?filename=new.png",
                                }
                            },
                        }
                    ),
                }
            ]
        },
    }
    assert backfill_library(state) == 2
    assert backfill_library(state) == 0
    work = next(w for w in state["work_library"] if w["kind"] == "text")
    assert read_library_text(state, work["id"]) == "实际小说正文"
    with pytest.raises(ValueError):
        read_library_text(state, "not-an-indexed-path")


@pytest.mark.asyncio
async def test_real_library_work_can_be_added_to_outbox(tmp_path):
    from data.plugins.astrbot_plugin_autonomous_companion.library import (
        catalogue_receipt,
    )

    plugin, state, event = make_plugin()
    file = tmp_path / "story.txt"
    file.write_text("完整作品", encoding="utf-8")
    catalogue_receipt(state, "safe_write", json.dumps({"ok": True, "file": str(file)}))
    result = await module.CompanionPageAPI(plugin).perform(
        {
            "umo": event.unified_msg_origin,
            "action": "work_to_outbox",
            "id": state["work_library"][0]["id"],
        }
    )
    assert result["status"] == "ok"
    assert state["outbox"][0]["work_id"] == state["work_library"][0]["id"]


@pytest.mark.asyncio
async def test_reference_outbox_sends_code_as_file_and_deduplicates(tmp_path):
    from data.plugins.astrbot_plugin_autonomous_companion.library import (
        register_local_work,
    )
    from data.plugins.astrbot_plugin_autonomous_companion.outbox import (
        enqueue_work,
        output_chain,
    )

    plugin, state, _ = make_plugin()
    path = tmp_path / "hello.py"
    path.write_text("print('hello')", encoding="utf-8")
    register_local_work(state, str(path), "safe_write")
    identifier = state["work_library"][0]["id"]
    enqueue_work(state, identifier)
    enqueue_work(state, identifier)
    assert len(state["outbox"]) == 1
    chain = await output_chain(plugin, state, state["outbox"][0])
    assert type(chain.chain[0]).__name__ == "File"
    assert chain.chain[0].name == "hello.py"


@pytest.mark.asyncio
async def test_reference_outbox_fails_if_source_disappears():
    from data.plugins.astrbot_plugin_autonomous_companion.outbox import output_chain

    plugin, state, _ = make_plugin()
    with pytest.raises(ValueError, match="原作品"):
        await output_chain(plugin, state, {"work_id": "missing"})


@pytest.mark.asyncio
async def test_gallery_reads_cached_image_through_indexed_id(tmp_path, monkeypatch):
    import hashlib

    from data.plugins.astrbot_plugin_autonomous_companion import library

    monkeypatch.setattr(library.StarTools, "get_data_dir", lambda _: tmp_path)
    url = "http://127.0.0.1:8188/view?filename=picture.png&type=output"
    cache = tmp_path / "gallery" / (hashlib.sha256(url.encode()).hexdigest() + ".bin")
    cache.parent.mkdir()
    cache.write_bytes(b"\x89PNG\r\n\x1a\nactual test image bytes")
    state = {"work_library": [{"id": "one", "kind": "image", "url": url}]}
    result = await library.read_library_image(state, "one", "http://127.0.0.1:8188")
    assert result.startswith("data:image/png;base64,")
    with pytest.raises(ValueError):
        await library.read_library_image(state, "one", "http://different-server:8188")


@pytest.mark.asyncio
async def test_text_discovery_runs_without_manual_rescan(tmp_path, monkeypatch):
    import hashlib

    from data.plugins.astrbot_plugin_autonomous_companion import library

    plugin, state, event = make_plugin()
    scope = hashlib.sha256(event.unified_msg_origin.encode()).hexdigest()[:16]
    root = tmp_path / "works" / scope
    root.mkdir(parents=True)
    (root / "novel.md").write_text("小说完整正文", encoding="utf-8")
    monkeypatch.setattr(library.StarTools, "get_data_dir", lambda _: tmp_path)
    plugin.context.get_platform_inst = lambda _: None
    plugin.context.conversation_manager.get_conversation = AsyncMock(return_value=None)
    assert await library.discover_text_works(plugin, event.unified_msg_origin) == 1
    assert (
        library.read_library_text(state, state["work_library"][0]["id"])
        == "小说完整正文"
    )


@pytest.mark.asyncio
async def test_legacy_work_root_is_found_when_persona_name_changes(
    tmp_path, monkeypatch
):
    from data.plugins.astrbot_plugin_autonomous_companion import library

    plugin, state, event = make_plugin()
    legacy = tmp_path / "old-persona" / "works"
    legacy.mkdir(parents=True)
    (legacy / "第三层蓝.md").write_text("真实正文", encoding="utf-8")
    plugin.config["work_library_roots"] = [str(legacy)]
    monkeypatch.setattr(
        library.StarTools, "get_data_dir", lambda _: tmp_path / "plugin"
    )
    plugin.context.get_platform_inst = lambda _: SimpleNamespace(
        meta=lambda: SimpleNamespace(name="test")
    )
    plugin.context.conversation_manager.get_conversation = AsyncMock(
        return_value=SimpleNamespace(persona_id=None)
    )
    plugin.context.persona_manager = SimpleNamespace(
        resolve_selected_persona=AsyncMock(return_value=("白香夜梨", {}, False))
    )
    assert await library.discover_text_works(plugin, event.unified_msg_origin) == 1
    assert state["work_library"][0]["kind"] == "text"
    assert (
        library.read_library_text(state, state["work_library"][0]["id"]) == "真实正文"
    )


@pytest.mark.asyncio
async def test_companion_bookshelf_check_only_lists_works_until_explicit_import():
    from data.plugins.astrbot_plugin_autonomous_companion.companion_library import (
        sync_companion_library,
    )

    plugin, state, event = make_plugin()
    from astrbot.core.platform.platform_metadata import PlatformMetadata

    plugin.context.get_platform_inst = lambda _: SimpleNamespace(
        meta=lambda: PlatformMetadata(name="aiocqhttp", description="test", id="test"),
        client_self_id="bot",
    )
    api = attach_companion(plugin)
    api.export_text_work_library = AsyncMock(
        return_value={
            "available": True,
            "works": [
                {
                    "id": "novel",
                    "title": "小说",
                    "status": "finished",
                    "revision": 1,
                    "version_id": "version-1",
                }
            ],
        }
    )
    assert await sync_companion_library(plugin, event.unified_msg_origin) == 1
    assert state.get("work_library", []) == []
    assert "可手动导入" in state["companion_library_status"]
    await sync_companion_library(plugin, event.unified_msg_origin)
    assert state.get("work_library", []) == []


def test_general_library_indexes_script_image_and_program_bundle(tmp_path):
    from data.plugins.astrbot_plugin_autonomous_companion.library import (
        catalogue_receipt,
        download_library_file,
        read_library_text,
    )

    script = tmp_path / "tool.py"
    script.write_text("print('hello')", encoding="utf-8")
    image = tmp_path / "art.png"
    image.write_bytes(b"\x89PNG\r\n\x1a\nimage")
    bundle = tmp_path / "program.zip"
    bundle.write_bytes(b"PK-test")
    state = {}
    assert (
        catalogue_receipt(
            state,
            "some_generator",
            json.dumps(
                {"success": True, "files": [str(script), str(image), str(bundle)]}
            ),
        )
        == 3
    )
    assert {w["kind"] for w in state["work_library"]} == {"code", "image", "file"}
    code = next(w for w in state["work_library"] if w["kind"] == "code")
    assert read_library_text(state, code["id"]) == "print('hello')"
    assert download_library_file(state, code["id"])["filename"] == "tool.py"


def test_code_executor_saved_path_is_indexed_only_if_actual_file_exists(tmp_path):
    from data.plugins.astrbot_plugin_autonomous_companion.library import (
        catalogue_receipt,
    )

    file = tmp_path / "script.js"
    file.write_text("hello", encoding="utf-8")
    state = {}
    assert catalogue_receipt(state, "execute_python_code", f"saved: {file} 5\n") == 1
    assert (
        catalogue_receipt(
            state, "execute_python_code", f"saved: {tmp_path / 'missing.py'} 5\n"
        )
        == 0
    )


@pytest.mark.asyncio
async def test_action_records_tools_without_forcing_different_image_workflow():
    plugin, state, event = make_plugin()
    plugin.config["check_comfyui_each_round"] = False
    state["manual_plan"] = "补画"
    plugin.tools = lambda *_: module.ToolSet(
        [
            module.FunctionTool(
                name="pc_generate_photo",
                description="configured image generator",
                parameters={},
            )
        ]
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"","summary":"checked"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["available_tool_names"] == ["pc_generate_photo"]
    prompt = plugin.context.tool_loop_agent.call_args.kwargs["prompt"]
    # Current guidance (ComfyUI 降级文案) keeps the same intent: prefer the
    # learned skill matching the task and never switch workflows because a
    # tool name looks specialized.
    assert "沿用与任务匹配的已学技能" in prompt
    assert "不因工具名字看似专用而擅自改换工作流" in prompt
    assert "如果有 pc_generate_photo" not in prompt
    assert "pc_generate_photo" in prompt


@pytest.mark.asyncio
async def test_native_skills_are_listed_before_loading_the_guide_for_work(monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion import skill_context

    plugin, state, event = make_plugin()
    skill = SimpleNamespace(
        name="learned-template",
        description="use templates",
        path="D:/skills/template/SKILL.md",
        source_type="local_only",
        active=True,
    )
    monkeypatch.setattr(
        skill_context.SkillManager, "list_skills", lambda *args, **kwargs: [skill]
    )
    monkeypatch.setattr(
        skill_context,
        "build_skills_prompt",
        lambda skills: "SKILL CATALOGUE: learned-template",
    )
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert "learned-template" in plugin.context.llm_generate.call_args.kwargs["prompt"]
    assert (
        "SKILL CATALOGUE"
        not in plugin.context.llm_generate.call_args.kwargs["system_prompt"]
    )
    assert state["available_skill_names"] == ["learned-template"]


@pytest.mark.asyncio
async def test_drawing_promise_without_tools_cannot_complete_manual_task():
    plugin, state, event = make_plugin()
    state["manual_plan"] = "给我画张画"
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"画好了","summary":"完成","manual_plan_completed":true}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert plugin.context.tool_loop_agent.await_count == 2
    event.send.assert_awaited_once()
    assert state["manual_plan"] == "给我画张画"
    assert state["last_turn"]["verification"] == "unexecuted"


@pytest.mark.asyncio
async def test_actual_image_receipt_allows_completion_without_replaying():
    plugin, state, event = make_plugin()
    state["manual_plan"] = "给我画张画"

    async def execute(**kwargs):
        event.action_receipts.append({"tool": "run_template", "status": "verified"})
        return SimpleNamespace(
            completion_text='{"message":"","summary":"已出图","manual_plan_completed":true}'
        )

    plugin.context.tool_loop_agent.side_effect = execute
    await plugin.turn(event.unified_msg_origin)
    assert plugin.context.tool_loop_agent.await_count == 1
    assert not state["manual_plan"]
    event.send.assert_awaited_once()


def test_template_task_id_is_pending_not_completion():
    from data.plugins.astrbot_plugin_autonomous_companion.execution_proof import (
        receipt_status,
    )

    assert (
        receipt_status("run_template", '{"status":"completed","outputs":[]}')
        == "unverified"
    )
    assert receipt_status("run_template", '{"task_id":"one"}') == "pending"
    assert (
        receipt_status(
            "run_template", '{"status":"completed","outputs":["result.png"]}'
        )
        == "verified"
    )


@pytest.mark.asyncio
async def test_ui_operation_matrix_changes_expected_state():
    plugin, state, event = make_plugin()
    page = module.CompanionPageAPI(plugin)
    umo = event.unified_msg_origin
    for action, extra in [
        ("plan", {"value": "manual task"}),
        (
            "conditions",
            {
                "value": [
                    {"id": "http", "kind": "http", "url": "http://localhost/status"}
                ]
            },
        ),
        ("project_add", {"title": "Project", "goal": "finish"}),
        ("rhythm_reset", {}),
        ("pause", {"minutes": 60, "mode": "messages"}),
        ("resume", {}),
        ("stop", {}),
        ("now", {}),
    ]:
        result = await page.perform({"umo": umo, "action": action, **extra})
        assert result["status"] == "ok"
    assert state["next_due"] == 0
    assert state["manual_plan"] == "manual task"
    assert state["conditions"][0]["id"] == "http"
    project = state["projects"][0]
    await page.perform(
        {"umo": umo, "action": "project", "id": project["id"], "status": "paused"}
    )
    assert state["projects"][0]["status"] == "paused"
    state["outbox"] = [{"id": "one", "status": "pending", "content": "work"}]
    await page.perform(
        {"umo": umo, "action": "outbox", "id": "one", "operation": "discard"}
    )
    assert state["outbox"][0]["status"] == "discarded"
    state["appointments"] = [{"id": "appointment", "status": "pending"}]
    await page.perform(
        {
            "umo": umo,
            "action": "appointment_status",
            "id": "appointment",
            "status": "resolved",
        }
    )
    assert state["appointments"][0]["status"] == "resolved"


@pytest.mark.asyncio
async def test_ui_preview_returns_decision_and_releases_busy_slot():
    plugin, _, event = make_plugin()
    plugin.turn = AsyncMock(return_value={"action": "silent"})
    result = await module.CompanionPageAPI(plugin).perform(
        {"umo": event.unified_msg_origin, "action": "preview"}
    )
    assert result["data"]["decision"]["action"] == "silent"
    assert event.unified_msg_origin not in plugin.running


def test_delivered_image_does_not_verify_an_unfinished_contract():
    from data.plugins.astrbot_plugin_autonomous_companion.execution_proof import (
        execution_verdict,
    )

    event = SimpleNamespace(
        checkpoint_task="给我画张画",
        media_deliveries=1,
        action_receipts=[
            {"tool": "run_template", "status": "verified"},
            {"tool": "search_tags", "status": "attempted"},
        ],
        execution_contract={
            "mode": "action",
            "steps": [
                {"goal": "检索标签", "tools": ["search_tags"], "accept": "observed"},
                {"goal": "生成画作", "tools": ["run_template"], "accept": "completed"},
                {
                    "goal": "发送图片",
                    "tools": ["pc_send_current_media"],
                    "accept": "success",
                },
            ],
        },
    )
    assert execution_verdict(event, "contract")[0] != "verified"


def test_generic_contract_requires_each_tool_goal_not_unrelated_success():
    from data.plugins.astrbot_plugin_autonomous_companion.execution_proof import (
        execution_verdict,
        validate_contract,
    )

    contract = validate_contract(
        {
            "mode": "action",
            "steps": [
                {
                    "goal": "查询设备",
                    "tools": ["device_status"],
                    "accept": "observed",
                    "criterion": "取得当前状态",
                },
                {
                    "goal": "设置温度",
                    "tools": ["set_temperature"],
                    "accept": "success",
                    "criterion": "设备确认修改",
                },
            ],
        },
        ["device_status", "set_temperature"],
    )
    event = SimpleNamespace(
        execution_contract=contract,
        action_receipts=[{"tool": "device_status", "status": "success"}],
    )
    assert execution_verdict(event, "contract")[0] == "unverified"
    event.action_receipts.append({"tool": "set_temperature", "status": "success"})
    assert execution_verdict(event, "contract")[0] == "verified"


@pytest.mark.asyncio
async def test_plugin_identity_available_in_normal_chat():
    plugin, _, event = make_plugin()
    event.get_message_str = lambda: "我只在乎你插件在哪里"
    event.get_extra = lambda _: False
    event.set_extra = lambda *args: None
    request = module.ProviderRequest(system_prompt="persona")
    await plugin.mark_busy(event, request)
    assert "data/plugins/astrbot_plugin_autonomous_companion" in request.system_prompt
    assert "不是‘我会永远陪着你’的别称" in request.system_prompt


@pytest.mark.asyncio
async def test_late_identity_has_real_absolute_plugin_directory():
    plugin, _, event = make_plugin()
    event.get_message_str = lambda: "我只在乎你插件在哪里"
    event.get_extra = lambda _: False
    request = module.ProviderRequest(system_prompt="other enrichment")
    await plugin.preserve_local_plugin_identity(event, request)
    assert str(Path(module.__file__).resolve().parent) in request.system_prompt
    assert "中文显示名不是磁盘目录名" in request.system_prompt


@pytest.mark.asyncio
async def test_partial_task_with_media_still_sends_truthful_closing():
    plugin, state, event = make_plugin()
    state["manual_plan"] = "画张画"
    plugin.config["general_execution_contract"] = True
    plugin.tools = lambda *_: module.ToolSet(
        [module.FunctionTool(name="lookup", description="lookup", parameters={})]
    )
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "mode": "action",
                "steps": [
                    {
                        "goal": "检查素材",
                        "tools": ["lookup"],
                        "accept": "observed",
                        "criterion": "读取结果",
                    }
                ],
            }
        )
    )

    async def execute(**kwargs):
        event.media_deliveries = 1
        event.action_receipts.append({"tool": "other", "status": "unverified"})
        return SimpleNamespace(completion_text='{"message":"","summary":"done"}')

    plugin.context.tool_loop_agent.side_effect = execute
    await plugin.turn(event.unified_msg_origin)
    event.send.assert_awaited_once()
    assert "部分步骤" in event.send.call_args.args[0].get_plain_text()
    assert not state["manual_plan"]
    assert state["execution_checkpoint"]["manual_review"]
    assert not state["execution_checkpoint"]["pending"]


@pytest.mark.asyncio
@pytest.mark.parametrize("draft", ["", "《旧稿》里写着我编的一句。"])
async def test_missing_manuscript_closing_does_not_send_invented_text(draft):
    plugin, state, event = make_plugin()
    state["manual_plan"] = "核对《旧稿》"
    plugin.config["natural_task_closing"] = True

    async def execute(**kwargs):
        event.action_receipts.append(
            {
                "tool": module.READ_WORK_TOOL,
                "status": "observed",
                "result": '{"ok": true, "works": [{"work_id": "draft"}]}',
            }
        )
        return SimpleNamespace(completion_text=json.dumps({"message": draft}))

    plugin.context.tool_loop_agent.side_effect = execute
    await plugin.turn(event.unified_msg_origin)
    assert event.send.call_args.args[0].get_plain_text() == "这次没读到原稿。"
    plugin.context.llm_generate.assert_not_called()


@pytest.mark.asyncio
async def test_authored_dialogue_is_not_rewritten_out_of_sync_with_plan():
    plugin, state, event = make_plugin()
    plugin.config["natural_task_closing"] = True
    state["manual_plan"] = "聊聊天"
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"任务完成，请查收","summary":"chat"}'
    )
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text="刚想跟你说这个。"
    )
    await plugin.turn(event.unified_msg_origin)
    assert event.send.call_args.args[0].get_plain_text() == "任务完成，请查收"
    plugin.context.llm_generate.assert_not_called()


@pytest.mark.asyncio
async def test_generated_artifact_is_task_bound_and_sent_only_once():
    from data.plugins.astrbot_plugin_autonomous_companion.artifacts import (
        SendArtifactTool,
        register_artifacts,
    )

    plugin, state, event = make_plugin()
    event.owner = plugin
    event.checkpoint_task = "new drawing"
    items = register_artifacts(
        event,
        "run_template",
        json.dumps(
            {
                "status": "completed",
                "outputs": {
                    "image": {
                        "type": "image",
                        "url": "http://localhost/view?filename=new.png",
                    }
                },
            }
        ),
    )
    tool = SendArtifactTool(event)
    event.checkpoint_task = "other task"
    assert not json.loads(await tool.call(None, items[0]["id"]))["success"]
    event.checkpoint_task = "new drawing"
    assert json.loads(await tool.call(None, items[0]["id"]))["sent"]
    assert not json.loads(await tool.call(None, items[0]["id"]))["success"]
    event.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_post_delivery_regenerated_artifact_is_not_sent():
    """Media regenerated after a successful delivery must not be appended."""
    from data.plugins.astrbot_plugin_autonomous_companion.artifacts import (
        SendArtifactTool,
        register_artifacts,
    )

    plugin, state, event = make_plugin()
    event.owner = plugin
    event.checkpoint_task = "lying in bed photo"

    async def send_through_delivery(chain):
        await plugin.deliver(event, chain)

    event.send = send_through_delivery

    def receipt(*names):
        return json.dumps(
            {
                "status": "completed",
                "outputs": {
                    name: {
                        "type": "image",
                        "url": f"http://localhost/view?filename={name}.png",
                    }
                    for name in names
                },
            }
        )

    batch = register_artifacts(event, "run_template", receipt("first", "second"))
    tool = SendArtifactTool(event)
    assert json.loads(await tool.call(None, batch[0]["id"]))["sent"]
    # 拦截基准随事件走：产物登记和首次投递同属一轮事件（artifacts.py 读 event）。
    assert getattr(event, "first_media_delivery_at", 0)
    # Same-batch siblings were registered before the first delivery: allowed.
    assert json.loads(await tool.call(None, batch[1]["id"]))["sent"]
    assert event.media_deliveries == 2

    # A new generation registered after the delivery (e.g. an interrupted extra
    # call that later resumed) must not become an unexpected extra picture.
    later = register_artifacts(event, "run_template", receipt("third"))
    later[0]["registered_at"] = event.first_media_delivery_at + 1
    blocked = json.loads(await tool.call(None, later[0]["id"]))
    assert not blocked["success"]
    assert "拦截" in blocked["reason"]
    assert event.media_deliveries == 2


@pytest.mark.asyncio
async def test_duplicate_call_key_does_not_block_different_arguments(monkeypatch):
    plugin, state, event = make_plugin()
    event.owner = plugin
    from data.plugins.astrbot_plugin_autonomous_companion.lifecycle import tool_key

    event.action_receipts = [
        {
            "tool": "query",
            "call_key": tool_key("query", {"id": "old"}),
            "status": "success",
            "result": "old result",
        }
    ]
    called = []

    async def execute(*args, **kwargs):
        called.append(kwargs)
        yield CallToolResult(
            content=[TextContent(type="text", text='{"success":true}')]
        )

    monkeypatch.setattr(module.FunctionToolExecutor, "execute", execute)
    wrapped = module.BudgetTool(
        module.FunctionTool(name="query", description="query", parameters={}), event
    )
    first = [r async for r in wrapped.call(None, id="old")]
    assert "不重复提交" in first[0].content[0].text
    assert not called
    _ = [r async for r in wrapped.call(None, id="new")]
    assert len(called) == 1


def test_same_task_wording_new_checkpoint_has_different_identity():
    from data.plugins.astrbot_plugin_autonomous_companion.checkpoint import (
        resume_checkpoint,
    )

    event = SimpleNamespace(state={}, cid="one")
    assert not resume_checkpoint(event, "draw")
    first = event.checkpoint_id
    event.state = {}
    assert not resume_checkpoint(event, "draw")
    assert event.checkpoint_id != first


def test_checkpoint_exact_task_and_conversation_isolation():
    from data.plugins.astrbot_plugin_autonomous_companion.checkpoint import (
        resume_checkpoint,
        save_checkpoint,
    )

    event = SimpleNamespace(
        state={},
        cid="one",
        checkpoint_task="work",
        execution_contract={"mode": "action", "steps": []},
        action_receipts=[{"tool": "submit", "status": "pending", "result": "job-id"}],
    )
    save_checkpoint(event)
    restored = SimpleNamespace(state=event.state, cid="one")
    assert resume_checkpoint(restored, "work")
    assert restored.action_receipts[0]["result"] == "job-id"
    assert not resume_checkpoint(
        SimpleNamespace(state=event.state, cid="other"), "work"
    )
    assert not resume_checkpoint(
        SimpleNamespace(state=event.state, cid="one"), "different"
    )


@pytest.mark.asyncio
async def test_resume_supplies_existing_output_and_excludes_completed_tool():
    plugin, state, event = make_plugin()
    state["manual_plan"] = "把结果发给我"
    contract = {
        "mode": "action",
        "steps": [
            {
                "goal": "生成结果",
                "tools": ["create_result"],
                "accept": "completed",
                "criterion": "有产物",
            },
            {
                "goal": "发送结果",
                "tools": ["send_result"],
                "accept": "success",
                "criterion": "发送回执",
            },
        ],
    }
    state["execution_checkpoint"] = {
        "task": state["manual_plan"],
        "cid": "cid",
        "pending": True,
        "contract": contract,
        "receipts": [
            {
                "tool": "create_result",
                "status": "verified",
                "result": "real-output-path",
            }
        ],
    }
    plugin.tools = lambda *_: module.ToolSet(
        [
            module.FunctionTool(name=name, description=name, parameters={})
            for name in ("create_result", "send_result")
        ]
    )

    async def execute(**kwargs):
        assert [t.name for t in kwargs["tools"].tools] == ["send_result"]
        assert "real-output-path" in kwargs["prompt"]
        event.action_receipts.append({"tool": "send_result", "status": "success"})
        return SimpleNamespace(
            completion_text='{"message":"","manual_plan_completed":true}'
        )

    plugin.context.tool_loop_agent.side_effect = execute
    await plugin.turn(event.unified_msg_origin)
    assert not state["execution_checkpoint"]["pending"]
    assert not state["manual_plan"]


@pytest.mark.asyncio
async def test_arbitrary_action_uses_generic_contract_without_keyword_match():
    plugin, state, event = make_plugin()
    plugin.config["general_execution_contract"] = True
    state["manual_plan"] = "把温度调到二十度"
    plugin.tools = lambda *_: module.ToolSet(
        [
            module.FunctionTool(
                name="set_temperature", description="adjust", parameters={}
            )
        ]
    )
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "mode": "action",
                "steps": [
                    {
                        "goal": "调节温度",
                        "tools": ["set_temperature"],
                        "accept": "success",
                        "criterion": "设备确认",
                    }
                ],
            }
        )
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"调好了","manual_plan_completed":true}'
    )
    await plugin.turn(event.unified_msg_origin)
    event.send.assert_awaited_once()
    assert state["manual_plan"]
    assert state["last_turn"]["verification"] == "unexecuted"


def test_active_window_ignores_budget_but_expiry_restores_it():
    from data.plugins.astrbot_plugin_autonomous_companion.daily import (
        exhausted,
        usage_for,
    )

    plugin, state, _ = make_plugin()
    plugin.config.update(ignore_budget_while_active=True, daily_message_limit=1)
    usage_for(state)["messages"] = 10
    assert exhausted(plugin, state, "messages", "daily_message_limit", 200)
    state.update(rounds=1, window_end=time.time() + 60, window_admitted=True)
    assert not exhausted(plugin, state, "messages", "daily_message_limit", 200)
    assert usage_for(state)["messages"] == 10
    state["window_end"] = 0
    assert exhausted(plugin, state, "messages", "daily_message_limit", 200)


@pytest.mark.asyncio
async def test_preview_never_runs_registered_dependency_tools(monkeypatch):
    plugin, state, event = make_plugin()
    state["conditions"] = [
        {"id": "job", "kind": "tool", "tool": "query_job", "args": {}}
    ]
    monkeypatch.setattr(
        module,
        "refresh_conditions",
        AsyncMock(side_effect=AssertionError("preview must not query")),
    )
    monkeypatch.setattr(
        module,
        "recover_template_tools",
        AsyncMock(side_effect=AssertionError("preview must not reconnect")),
    )
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent"}'
    )
    await plugin.turn(event.unified_msg_origin, preview=True)
    assert state.get("progress") is None


@pytest.mark.asyncio
async def test_tool_status_not_written_as_conversation_or_companion_speech():
    plugin, state, event = make_plugin()
    event.companion_adapter = SimpleNamespace(sent=[])
    await plugin.deliver(
        event, module.MessageChain(type="tool_call").message("🔨 调用工具: test")
    )
    assert event.companion_adapter.sent == []
    assert state["journal"][-1]["action"] == "tool_notice"


@pytest.mark.asyncio
async def test_pause_during_cancel_preserves_user_resume_time():
    plugin, state, event = make_plugin()

    async def interrupted(*args, **kwargs):
        plugin.revisions[event.unified_msg_origin] = 1
        state.update(
            pause_until=time.time() + 3600,
            pause_mode="all",
            next_due=time.time() + 3600,
        )
        raise asyncio.CancelledError()

    plugin.turn = interrupted
    with pytest.raises(asyncio.CancelledError):
        await plugin.run_due(event.unified_msg_origin)
    assert state["next_due"] >= state["pause_until"] - 1


@pytest.mark.asyncio
async def test_config_rejects_inconsistent_frequency_without_mutating():
    plugin, _, _ = make_plugin()
    plugin.config = PageConfig(plugin.config)
    with pytest.raises(ValueError, match="自主频率"):
        await module.CompanionPageAPI(plugin).update_config(
            {"frequency_min_minutes": 100, "frequency_max_minutes": 20}
        )
    assert "frequency_min_minutes" not in plugin.config


def test_optional_plan_nulls_are_omitted_not_crashes():
    state = {"future_task": "keep"}
    module.apply_plan(
        state, {"future_task": None, "conditions": None, "project_updates": None}
    )
    assert state["future_task"] == "keep"


@pytest.mark.asyncio
async def test_user_message_during_format_repair_prevents_stale_send():
    plugin, state, event = make_plugin()
    state["manual_plan"] = "write"
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text="plain reply"
    )

    async def repair(*args):
        plugin.revisions[event.unified_msg_origin] = 1
        return {"message": "stale repaired answer"}

    plugin.control_output = repair
    with pytest.raises(asyncio.CancelledError):
        await plugin.turn(event.unified_msg_origin)
    event.send.assert_not_called()


@pytest.mark.asyncio
async def test_first_round_does_not_gain_override_before_budget_admission():
    from data.plugins.astrbot_plugin_autonomous_companion.daily import usage_for

    plugin, state, event = make_plugin()
    plugin.config.update(ignore_budget_while_active=True, daily_round_limit=1)
    usage_for(state)["rounds"] = 1
    result = await plugin.turn(event.unified_msg_origin)
    assert result["action"] == "silent"
    plugin.prepare.assert_not_called()
    assert not state.get("window_admitted")


@pytest.mark.asyncio
async def test_terminate_unregisters_only_own_page_handlers():
    plugin, _, _ = make_plugin()
    plugin.worker = None
    plugin.page_api = module.CompanionPageAPI(plugin)

    def unrelated():
        return None

    plugin.context.registered_web_apis = [
        ("/own", plugin.page_api.snapshot, ["GET"], ""),
        ("/other", unrelated, ["GET"], ""),
    ]
    await plugin.terminate()
    assert [entry[0] for entry in plugin.context.registered_web_apis] == ["/other"]


@pytest.mark.asyncio
async def test_work_tool_writes_complete_text_with_receipt(tmp_path, monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion.works import (
        SaveWorkTool,
        StarTools,
    )

    plugin, state, event = make_plugin()
    event.owner = plugin
    monkeypatch.setattr(StarTools, "get_data_dir", lambda _: tmp_path)
    receipt = json.loads(
        await SaveWorkTool(event).call(None, title="第三层蓝", content="真正的完整正文")
    )
    assert (
        Path(receipt["path"]).read_text(encoding="utf-8")
        == "第三层蓝\n\n真正的完整正文"
    )
    assert state["saved_works"][0]["saved"] is True
    assert state["journal"][-1]["action"] == "work_saved"


@pytest.mark.asyncio
@pytest.mark.parametrize("fails", [False, True])
async def test_work_optional_companion_sync_preserves_local_file(
    tmp_path, monkeypatch, fails
):
    from data.plugins.astrbot_plugin_autonomous_companion.works import (
        SaveWorkTool,
        StarTools,
    )

    plugin, state, event = make_plugin()
    event.owner = plugin
    api = attach_companion(plugin)
    api.import_completed_text_work = AsyncMock(
        return_value={"saved": True, "project_id": "shelf-one"}
    )
    if fails:
        api.import_completed_text_work.side_effect = RuntimeError("host offline")
    monkeypatch.setattr(StarTools, "get_data_dir", lambda _: tmp_path)
    receipt = json.loads(
        await SaveWorkTool(event).call(None, title="Story", content="full text")
    )
    assert Path(receipt["path"]).is_file()
    assert receipt["companion"]["saved"] is (not fails)
    api.import_completed_text_work.assert_awaited_once()
    assert api.import_completed_text_work.call_args.kwargs["content"] == "full text"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("task", "message", "manual", "expect_send"),
    [
        ("更新小说", "", False, False),
        ("更新小说", "NO_REPLY", False, False),
        ("保存第四章草稿", "", False, False),
        ("更新小说", "给你看看这段。", False, True),
        ("更新小说", "", True, True),
    ],
)
async def test_autonomous_save_respects_silence_and_explicit_sharing(
    task, message, manual, expect_send
):
    plugin, state, event = make_plugin()
    plugin.config["task_completion_message"] = True
    plugin.config["natural_task_closing"] = not manual
    if manual:
        state["manual_plan"] = task
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps({"action": "tools", "task": task})
    )
    if task == "保存第四章草稿":
        contract = {
            "mode": "action",
            "steps": [
                {
                    "goal": "读取原文",
                    "tools": ["autonomous_read_file"],
                    "accept": "observed",
                    "criterion": "读取第四章",
                }
            ],
        }
        state["execution_checkpoint"] = {
            "task": task,
            "cid": event.cid,
            "pending": True,
            "contract": contract,
        }

    async def execute(**kwargs):
        event.action_receipts.extend(
            [
                {"tool": "list_models", "status": "unverified", "result": "models"},
                {
                    "tool": "autonomous_save_work",
                    "status": "observed",
                    "result": '{"saved":true}',
                },
            ]
        )
        return SimpleNamespace(
            completion_text=json.dumps({"message": message, "summary": "已保存草稿"})
        )

    plugin.context.tool_loop_agent.side_effect = execute
    await plugin.turn(event.unified_msg_origin)
    assert event.send.await_count == int(expect_send)
    if message and expect_send:
        assert event.send.call_args.args[0].get_plain_text() == message
    # Every autonomous attempt, including a draft resume, is her choice.
    assert plugin.context.llm_generate.await_count == int(not manual)


@pytest.mark.asyncio
async def test_autonomous_save_tool_notices_stay_private():
    plugin, _, event = make_plugin()
    plugin.context.get_config = lambda *_: {
        "provider_settings": {"show_tool_call_result": True}
    }
    plugin.deliver = AsyncMock()
    await plugin.tool_notice(event, "autonomous_save_work", "开始调用")
    await plugin.tool_notice(
        event, "autonomous_save_work", "返回结果", "stored locally"
    )
    event.checkpoint_task = "保存第四章草稿"
    await plugin.tool_notice(event, "list_models", "开始调用")
    plugin.deliver.assert_not_awaited()
    event.manual_task = True
    await plugin.tool_notice(event, "autonomous_save_work", "开始调用")
    plugin.deliver.assert_awaited_once()


@pytest.mark.asyncio
async def test_tool_work_without_message_still_reaches_user():
    """A round that ran tools silently must not end on the tool bubble alone."""
    plugin, state, event = make_plugin()
    plugin.config["task_completion_message"] = True
    plugin.config["natural_task_closing"] = False
    event.action_receipts = []
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"tools","task":"翻一下工作目录里的文件","reason":"看看有什么"}'
    )

    async def execute(**kwargs):
        event.action_receipts.append(
            {
                "tool": "autonomous_dsh_task",
                "status": "verified",
                "result": "listed 12 files",
            }
        )
        return SimpleNamespace(completion_text='{"message":"","summary":"翻了目录"}')

    plugin.context.tool_loop_agent.side_effect = execute
    await plugin.turn(event.unified_msg_origin)
    event.send.assert_awaited_once()
    sent = "".join(part.text for part in event.send.call_args.args[0].chain)
    assert sent.strip()
    assert sent.strip() != "NO_REPLY"


@pytest.mark.asyncio
async def test_tool_work_delivery_tool_does_not_double_send():
    """When the tool itself sent the message, no extra closing text is added."""
    plugin, state, event = make_plugin()
    plugin.config["task_completion_message"] = True
    plugin.config["natural_task_closing"] = False
    event.action_receipts = []
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"tools","task":"把结果告诉对方","reason":"想说的话"}'
    )

    async def execute(**kwargs):
        event.action_receipts.append(
            {"tool": "send_message_to_user", "status": "success", "result": "sent"}
        )
        return SimpleNamespace(completion_text='{"message":"","summary":"说了"}')

    plugin.context.tool_loop_agent.side_effect = execute
    await plugin.turn(event.unified_msg_origin)
    event.send.assert_not_called()


@pytest.mark.asyncio
async def test_tool_work_respects_quiet_round():
    """Background-only rounds still stay silent even after silent tool work."""
    plugin, state, event = make_plugin()
    plugin.config["task_completion_message"] = True
    plugin.config["natural_task_closing"] = False
    event.action_receipts = []

    async def execute(**kwargs):
        event.action_receipts.append(
            {"tool": "autonomous_dsh_task", "status": "verified", "result": "done"}
        )
        return SimpleNamespace(completion_text='{"message":"","summary":"后台"}')

    plugin.context.tool_loop_agent.side_effect = execute
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"tools","task":"后台整理文件","notify":false,"reason":"只后台"}'
    )
    await plugin.turn(event.unified_msg_origin)
    event.send.assert_not_called()


@pytest.mark.asyncio
async def test_failed_tool_work_is_reported_not_swallowed():
    """A failed tool with no model text still owes the user an honest word."""
    plugin, state, event = make_plugin()
    plugin.config["task_completion_message"] = True
    plugin.config["natural_task_closing"] = False
    event.action_receipts = []
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"tools","task":"跑个脚本试试","reason":"好奇"}'
    )

    async def execute(**kwargs):
        event.action_receipts.append(
            {"tool": "autonomous_dsh_task", "status": "failed", "result": "exit code 1"}
        )
        return SimpleNamespace(completion_text='{"message":"","summary":"失败"}')

    plugin.context.tool_loop_agent.side_effect = execute
    await plugin.turn(event.unified_msg_origin)
    event.send.assert_awaited_once()
    sent = "".join(part.text for part in event.send.call_args.args[0].chain)
    assert "没弄成" in sent
    assert "还没完成" not in sent


@pytest.mark.asyncio
async def test_chat_round_query_tool_is_not_forced_to_speak():
    """Chat rounds may query context and stay silent without a forced message."""
    plugin, state, event = make_plugin()
    plugin.config["task_completion_message"] = True
    plugin.config["natural_task_closing"] = False
    event.action_receipts = []
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"chat","task":"看看他最近在聊什么","reason":"想他了"}'
    )

    async def execute(**kwargs):
        event.action_receipts.append(
            {"tool": "search_tags", "status": "unverified", "result": "some tags"}
        )
        return SimpleNamespace(completion_text='{"message":"","summary":"查了查"}')

    plugin.context.tool_loop_agent.side_effect = execute
    await plugin.turn(event.unified_msg_origin)
    event.send.assert_not_called()


def test_legacy_quiet_drafts_migrate_on_load():
    """Legacy 本轮暂存成果 entries become one pending message at load."""
    plugin, state, event = make_plugin()
    old = time.time() - 80000
    state["outbox"] = [
        {
            "id": "a",
            "title": "本轮暂存成果",
            "content": "旧话",
            "artifact": "",
            "reason": "本轮只后台工作或消息预算已满",
            "status": "pending",
            "created_at": old,
        },
        {
            "id": "b",
            "title": "本轮暂存成果",
            "content": "新话",
            "artifact": "",
            "reason": "本轮只后台工作或消息预算已满",
            "status": "pending",
            "created_at": old + 100,
        },
        {
            "id": "c",
            "title": "正常作品",
            "content": "",
            "artifact": "x.png",
            "reason": "从作品库加入待分享",
            "status": "pending",
            "created_at": old,
            "work_id": "w1",
        },
    ]
    plugin.migrate_legacy_drafts(state)
    assert state["pending_message"]["content"] == "新话"
    titles = [item["title"] for item in state["outbox"]]
    assert titles == ["正常作品"]
    assert all("本轮暂存成果" not in t for t in titles)


@pytest.mark.asyncio
async def test_quiet_turn_draft_is_pending_message_not_outbox():
    """A quiet turn's chat draft must not masquerade as an outbox 成果."""
    plugin, state, event = make_plugin()
    event.action_receipts = []
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"chat","task":"后台随便聊聊","notify":false,"reason":"只后台"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"晚安，做个好梦。","summary":"后台说了句晚安"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["pending_message"]["content"] == "晚安，做个好梦。"
    assert state.get("outbox", []) == []
    event.send.assert_not_called()


@pytest.mark.asyncio
async def test_pending_draft_waits_for_a_speaking_round():
    """沉默不代替她开口：草稿留住，等下一轮她真的说话时再补。"""
    plugin, state, event = make_plugin()
    state["pending_message"] = {
        "content": "之前想说的",
        "saved_at": time.time(),
        "expires_at": time.time() + 3600,
        "source_task": "旧",
    }
    event.action_receipts = []
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","reason":"这轮想安静"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert state["pending_message"]["content"] == "之前想说的"
    event.send.assert_not_called()

    # Picking chat is still tentative. An empty final message must not flush a draft.
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"chat"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"","self_state":{"feeling":"想再待一会儿"}}'
    )
    await plugin.turn(event.unified_msg_origin)
    event.send.assert_not_awaited()
    assert state["pending_message"]["content"] == "之前想说的"

    # 下一轮她真的开口，才轮到旧草稿补发。
    state["rounds"] = 0
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"chat","task":"正常说话"}'
    )
    plugin.context.tool_loop_agent.return_value = SimpleNamespace(
        completion_text='{"message":"新的一句","summary":"done"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert "pending_message" not in state
    texts = [
        "".join(getattr(p, "text", "") for p in c.args[0].chain)
        for c in event.send.await_args_list
    ]
    assert "之前想说的" in texts


@pytest.mark.asyncio
async def test_unexpired_quiet_draft_is_not_discarded_for_matching_past_text():
    plugin, state, event = make_plugin()
    module.remember_dispatch(event, "我还想看一遍。")
    state["pending_message"] = {
        "content": "我还想看一遍。",
        "saved_at": time.time(),
        "expires_at": time.time() + 120,
    }
    await plugin.flush_pending_message(state, event)
    event.send.assert_awaited_once()
    assert event.send.await_args.args[0].chain[0].text == "我还想看一遍。"
    assert "pending_message" not in state


@pytest.mark.asyncio
async def test_expired_pending_message_is_dropped():
    """Expired drafts are discarded, never sent stale."""
    plugin, state, event = make_plugin()
    state["pending_message"] = {
        "content": "过时的话",
        "saved_at": time.time() - 90000,
        "expires_at": time.time() - 1,
        "source_task": "旧",
    }
    event.action_receipts = []
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent","reason":"沉默"}'
    )
    await plugin.turn(event.unified_msg_origin)
    assert "pending_message" not in state
    event.send.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("crossed_day", [True, False])
async def test_pending_message_is_not_replayed_after_midnight_or_new_inbound(
    crossed_day,
):
    plugin, state, event = make_plugin()
    now = time.time()
    state["pending_message"] = {
        "content": "哥哥能不能再加个双蛋",
        "saved_at": now - (86400 if crossed_day else 30),
        "expires_at": now + 3600,
    }
    state["last_inbound"] = 0 if crossed_day else now - 10

    await plugin.flush_pending_message(state, event)

    assert "pending_message" not in state
    event.send.assert_not_awaited()


@pytest.mark.asyncio
async def test_pending_message_discard_action():
    """The page can drop a stored draft explicitly."""
    from data.plugins.astrbot_plugin_autonomous_companion.page_api import (
        CompanionPageAPI,
    )

    plugin, state, event = make_plugin()
    state["pending_message"] = {
        "content": "话",
        "saved_at": time.time(),
        "expires_at": time.time() + 3600,
        "source_task": "旧",
    }
    api = CompanionPageAPI(plugin)
    await api.perform(
        {"action": "pending_message_discard", "umo": event.unified_msg_origin}
    )
    assert "pending_message" not in state


def test_silent_work_receipts_selection():
    """Only real, non-delivery work counts as owing the user words."""
    delivery = module._delivery_tool_names({})
    work = module.silent_work_receipts
    assert (
        len(work([{"tool": "autonomous_dsh_task", "status": "verified"}], delivery))
        == 1
    )
    assert (
        len(work([{"tool": "autonomous_dsh_task", "status": "failed"}], delivery)) == 1
    )
    assert (
        len(work([{"tool": "autonomous_dsh_task", "status": "unverified"}], delivery))
        == 1
    )
    assert work([{"tool": "send_message_to_user", "status": "success"}], delivery) == []
    assert (
        work([{"tool": "autonomous_send_artifact", "status": "success"}], delivery)
        == []
    )
    assert (
        work([{"tool": "autonomous_dsh_task", "status": "attempted"}], delivery) == []
    )
    assert (
        len(work([{"tool": "autonomous_dsh_task", "status": "pending"}], delivery)) == 1
    )
    overridden = module._delivery_tool_names(
        {"delivery_tools": ["Autonomous_Dsh_Task"]}
    )
    assert (
        work([{"tool": "autonomous_dsh_task", "status": "verified"}], overridden) == []
    )


@pytest.mark.asyncio
async def test_companion_shelf_import_keeps_full_body_and_deduplicates(
    monkeypatch, tmp_path
):
    from data.plugins.astrbot_plugin_autonomous_companion import companion_library
    from data.plugins.astrbot_plugin_autonomous_companion.library import (
        read_library_text,
    )

    monkeypatch.setattr(companion_library.StarTools, "get_data_dir", lambda _: tmp_path)
    monkeypatch.setattr(companion_library, "_event_for", lambda *args: object())
    exported = {
        "available": True,
        "works": [
            {
                "id": "one",
                "title": "Story",
                "work_type": "短篇小说",
                "content": "complete body",
                "status": "finished",
                "revision": 1,
                "version_id": "version-1",
            }
        ],
    }
    api = SimpleNamespace(export_text_work_library=AsyncMock(return_value=exported))
    meta = SimpleNamespace(
        activated=True,
        root_dir_name="astrbot_plugin_private_companion",
        name="PrivateCompanion",
        star_cls=SimpleNamespace(extension_api=api),
    )
    state = {"work_library": [], "library_removed": {}}
    owner = SimpleNamespace(
        config={"companion_integration": True},
        states={"test:FriendMessage:123": state},
        new_state=dict,
        running={},
        chat_tasks={},
        save=AsyncMock(),
        context=SimpleNamespace(get_all_stars=lambda: [meta]),
    )
    first = await companion_library.import_companion_works(
        owner, "test:FriendMessage:123", ["one"]
    )
    second = await companion_library.import_companion_works(
        owner, "test:FriendMessage:123", ["one"]
    )
    assert first["imported"] == 1 and second["skipped"] == 1
    assert len(state["work_library"]) == 1
    assert read_library_text(state, state["work_library"][0]["id"]).endswith(
        "complete body"
    )


@pytest.mark.asyncio
async def test_timeout_killed_round_leaves_honest_pending_message():
    """A turn killed by the timeout must not vanish silently."""
    plugin, state, event = make_plugin()
    # The round did real work before the timeout killed it.
    state["last_turn"] = {
        "status": "running",
        "action": "tools",
        "task": "整理模型对比",
        "background": False,
        "tool_receipts": [{"tool": "safe_write", "status": "verified"}],
    }

    async def timing_out_turn(umo, preview=False, **kwargs):
        await asyncio.sleep(60)

    plugin.turn = timing_out_turn
    plugin.number = lambda key, default, lo, hi: (
        0 if key == "turn_timeout_seconds" else default
    )
    await plugin.run_due(event.unified_msg_origin)
    assert state["pending_message"]["content"]
    assert "打断" in state["pending_message"]["content"]
    assert state["last_error"]


@pytest.mark.asyncio
async def test_timeout_note_not_added_for_quiet_or_receiptless_rounds():
    """No pending note when the round was quiet or did no real work."""
    plugin, state, event = make_plugin()

    async def timing_out_turn(umo, preview=False, **kwargs):
        await asyncio.sleep(60)

    plugin.turn = timing_out_turn
    plugin.number = lambda key, default, lo, hi: (
        0 if key == "turn_timeout_seconds" else default
    )
    # Quiet round: background=True -> no note.
    state["last_turn"] = {
        "status": "running",
        "background": True,
        "tool_receipts": [{"tool": "x", "status": "verified"}],
    }
    await plugin.run_due(event.unified_msg_origin)
    assert "pending_message" not in state
    # No receipts at all -> no note.
    state["last_turn"] = {"status": "running", "background": False, "tool_receipts": []}
    await plugin.run_due(event.unified_msg_origin)
    assert "pending_message" not in state


@pytest.mark.asyncio
async def test_dispatched_local_media_is_registered_into_work_library(
    tmp_path, monkeypatch
):
    """Archive local media before a transport can consume the original."""
    plugin, state, event = make_plugin()
    event.autonomous_strict_tool_results = True
    from astrbot.api.message_components import File, Image, Record, Video
    from data.plugins.astrbot_plugin_autonomous_companion import library

    monkeypatch.setattr(library.StarTools, "get_data_dir", lambda _: tmp_path / "store")

    art = tmp_path / "art.png"
    art.write_bytes(b"\x89PNG\r\n\x1a\npng")
    doc = tmp_path / "notes.bin"
    doc.write_bytes(b"\x00notes")
    audio = tmp_path / "my sound.wav"
    audio.write_bytes(b"RIFF-test")
    video = tmp_path / "my video.mp4"
    video.write_bytes(b"test-video")

    async def submit(*_):
        for path in (art, audio, video):
            path.unlink()
        return True

    plugin.context.send_message.side_effect = submit
    await plugin.deliver_segment(
        event,
        module.MessageChain(
            chain=[
                Image.fromFileSystem(str(art)),
                Record.fromFileSystem(str(audio)),
                Video.fromFileSystem(str(video)),
                File(name="notes.bin", file=str(doc)),
            ]
        ),
    )

    dispatched = [
        w for w in state["work_library"] if w["producer"] == "actual_output_dispatch"
    ]
    works = {w["title"]: w for w in dispatched}
    assert {"art.png", "my sound.wav", "my video.mp4", "notes.bin"} <= works.keys()
    for name, data in {
        "art.png": b"\x89PNG\r\n\x1a\npng",
        "my sound.wav": b"RIFF-test",
        "my video.mp4": b"test-video",
    }.items():
        assert works[name]["archive_status"] == "saved"
        assert Path(works[name]["path"]).read_bytes() == data
    assert all(w["status"] == "recorded" for w in dispatched)
    assert event.media_deliveries == 1


@pytest.mark.asyncio
async def test_ordinary_chat_result_media_is_not_automatically_archived(
    tmp_path, monkeypatch
):
    from astrbot.api.message_components import Image
    from data.plugins.astrbot_plugin_autonomous_companion import library

    plugin, state, event = make_plugin()
    monkeypatch.setattr(library.StarTools, "get_data_dir", lambda _: tmp_path / "store")
    art = tmp_path / "chart.png"
    art.write_bytes(b"\\x89PNG\\r\\n\\x1a\\nchart")
    chain = module.MessageChain(chain=[Image.fromFileSystem(str(art))])

    # Ordinary AstrBot and command results have no automatic archive hook.
    assert not hasattr(plugin, "archive_chat_media")
    assert not any(
        item.get("producer") == "actual_output_dispatch"
        for item in state.get("work_library", [])
    )

    # Real user-chat dispatches are never treated as autonomous作品保存.
    plugin.context.send_message.return_value = True
    await plugin.deliver_segment(event, chain)
    assert not any(
        item.get("producer") == "actual_output_dispatch"
        for item in state.get("work_library", [])
    )

    # Only the plugin's own autonomous dispatch may archive sent output.
    event.autonomous_strict_tool_results = True
    await plugin.deliver_segment(event, chain)
    assert any(
        item.get("producer") == "actual_output_dispatch"
        for item in state["work_library"]
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("submitted", [True, False])
async def test_proactive_media_shares_only_after_submission(
    tmp_path, monkeypatch, submitted
):
    import hashlib

    from astrbot.api.message_components import Image
    from data.plugins.astrbot_plugin_autonomous_companion import library, outbox

    plugin, state, event = make_plugin()
    monkeypatch.setattr(library.StarTools, "get_data_dir", lambda _: tmp_path / "store")
    art = tmp_path / "chart.png"
    raw = b"\x89PNG\r\n\x1a\nchart"
    art.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    chain = module.MessageChain(chain=[Image.fromFileSystem(str(art))])
    event.autonomous_strict_tool_results = True
    plugin.context.send_message.return_value = submitted
    if submitted:
        await plugin.deliver(event, chain)
    else:
        with pytest.raises(RuntimeError, match="No matching platform"):
            await plugin.deliver(event, chain)
    work = {"id": "other-copy", "content_hash": digest}
    assert outbox.share_status(state, work, foreign=True) == (
        "sent" if submitted else "unknown"
    )
    assert outbox.share_status({}, work, foreign=True) == "unknown"


@pytest.mark.asyncio
async def test_proactive_full_text_marks_work_but_title_alone_does_not(tmp_path):
    plugin, state, event = make_plugin()
    path = tmp_path / "draft.txt"
    body = "完整原文不是一句标题，也不能只发正文的一小段就算整件作品已经送达。"
    path.write_text(body, encoding="utf-8")
    module.register_local_work(
        state, str(path), "autonomous_save_work", "完稿", status="finished"
    )
    work = state["work_library"][0]
    event.autonomous_strict_tool_results = True
    plugin.context.send_message.return_value = True
    await plugin.deliver(event, module.MessageChain().message("我刚写完《完稿》。"))
    assert work["shared"] == "unknown"
    await plugin.deliver(
        event, module.MessageChain().message("给你看《完稿》。\n\n" + body)
    )
    assert work["shared"] == "sent"


@pytest.mark.asyncio
async def test_dispatched_remote_media_is_not_registered(tmp_path):
    """URL-only image references have no local file and must stay out of the library."""
    plugin, state, event = make_plugin()
    from astrbot.api.message_components import Image

    await plugin.deliver_segment(
        event,
        module.MessageChain(
            chain=[Image(file="http://127.0.0.1:8188/view?filename=x.png")]
        ),
    )

    assert state.get("work_library", []) == []


@pytest.mark.asyncio
async def test_proactive_round_gets_a_precise_refusal_from_private_only_tools():
    plugin, state, event = make_plugin()
    event.get_extra = lambda key: key == "autonomous_companion"
    refused = json.loads(
        await module.AutonomousCompanion.autonomous_long_task(plugin, event, "list")
    )
    assert refused["ok"] is False and refused["guard"] is True
    assert "主动回轮" in refused["error"] and "真实私聊" in refused["error"]
    assert "别重试" in refused["hint"]
    refused = json.loads(
        await module.AutonomousCompanion.autonomous_task_control(
            plugin, event, "list", []
        )
    )
    assert refused["ok"] is False and refused["guard"] is True
    # 没登记的会话也要说清是"不在名单里"，而不是含糊的"只支持已配置对象"。
    event.get_extra = lambda key: False
    event.unified_msg_origin = "test:FriendMessage:999"
    refused = json.loads(
        await module.AutonomousCompanion.autonomous_long_task(plugin, event, "list")
    )
    assert refused["guard"] is True
    assert "不在配置的私聊对象里" in refused["error"]


def test_default_prompts_encourage_real_tool_use_without_flattery():
    from data.plugins.astrbot_plugin_autonomous_companion import planning

    text = module.DECISION_PROMPT
    # Preserve initiative while grounding it in purpose, scope and actual context.
    assert "在已授权的范围内使用本轮工具" in text
    assert "技能和项目只是可用的资源" in text
    assert "对方没回本身不要求你做什么" in text
    assert "只想后台创作时填 notify=false" in text
    assert "不要填 platform" in module.ACTION_PROMPT
    assert "一天最多一首" in module.ACTION_PROMPT
    assert "本轮就动手做" in planning.PLANNING_PROMPT
    assert "没有实际推进就不要为了填满一轮而调用" in planning.PLANNING_PROMPT
    assert "可先用片段试写" in planning.PLANNING_PROMPT
    assert "不需要等用户明确要求" in planning.PLANNING_PROMPT
    assert "每个阶段都应服务于整体故事，最终按计划收束" in planning.PLANNING_PROMPT
    assert "整部作品保持 active" in planning.PLANNING_PROMPT
    assert "有意留白或开放结尾也可以成立" in planning.PLANNING_PROMPT
    assert "是否分享另外判断" in module.DECISION_PROMPT
    assert "保存不等于必须发送" in planning.PLANNING_PROMPT
    assert (
        "不要预设题材、类型、叙述人称、文体、篇幅、情绪色调或固定文风"
        in module.ACTION_PROMPT
    )
    assert "质量优先于凑字数" in module.ACTION_PROMPT
    assert (
        "没有默认文风、题材、叙事人称、情绪基调或固定体裁" in planning.PLANNING_PROMPT
    )


def test_silence_and_continuation_semantics_are_spelled_out():
    assert "silent 会结束当前短时续行" in module.DECISION_PROMPT
    assert "也不会在沉默时替你发出去" in module.DECISION_PROMPT
    assert "对方开口时回到你们的对话" in module.DECISION_PROMPT
    assert "只要想聊就可以选 chat" in module.DECISION_PROMPT
    assert "想接着说就接着说" in module.AUTONOMOUS_DIALOGUE_PROMPT
    assert "只填 continue_after_seconds" in module.TURN_OUTPUT
    assert "具体工作续行要两个字段一起给" in module.TURN_OUTPUT
    assert "对方发来消息时会中断原续行" in module.TURN_OUTPUT
    for prompt in (
        module.DECISION_PROMPT,
        module.ACTION_PROMPT,
        module.CHAT_PROMPT,
        module.TURN_OUTPUT,
    ):
        assert "必须有新进展" not in prompt
        assert "换个角度说同一件事不算新东西" not in prompt
        assert "一条只装一件事" not in prompt


def test_pending_checkpoint_stops_auto_resuming_after_the_cap():
    from data.plugins.astrbot_plugin_autonomous_companion import (
        checkpoint as checkpoint_module,
    )

    plugin, state, event = make_plugin()
    state["execution_checkpoints"] = {
        "cp1": {
            "task": "证明发歌功能正常",
            "task_id": "cp1",
            "cid": "cid",
            "updated_at": time.time(),
            "contract": {
                "mode": "action",
                "steps": [{"goal": "放一首新歌", "tools": ["play_song_by_name"]}],
            },
            "receipts": [],
            "media_deliveries": 0,
            "pending": True,
            "project_id": "",
            "next_attempt_at": 0,
        }
    }
    # 断点没有时间过期机制：不限次数的话，同一件事能被自动续跑几个小时。
    for _ in range(checkpoint_module.MAX_CHECKPOINT_RESUMES):
        assert module.next_checkpoint(state, "cid") is not None
        module.count_checkpoint_resume(state, "证明发歌功能正常")
    assert module.next_checkpoint(state, "cid") is None


def test_today_digest_lists_what_the_bot_already_did():
    plugin, state, event = make_plugin()
    # 还没做过任何事：不占位、不编内容。
    assert plugin.today_digest(state) == ""

    plugin.today_record(state, "song", "温柔 五月天")
    plugin.today_record(state, "song", "温柔 五月天")
    plugin.today_record(state, "song", "倔强 五月天")
    plugin.today_slot(state)["tools"]["play_song_by_name"] = 3
    plugin.journal(state, "dispatched", "今天发了两首歌")
    plugin.journal(state, "silent", "他在忙，不打扰")

    text = plugin.today_digest(state)
    assert "【今天你自己已经做过的事】" in text
    # 同一首重复发过两次，必须自己看得见。
    assert "《温柔 五月天》（2 次）" in text
    assert "《倔强 五月天》" in text
    assert "play_song_by_name×3" in text
    assert "主动开口 1 次" in text and "沉默 1 次" in text
    assert "不要再做第二遍" not in text and "没有新东西就沉默" not in text


@pytest.mark.asyncio
async def test_identical_silent_choices_count_per_turn_and_recover_on_reload():
    plugin, state, event = make_plugin()
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text='{"action":"silent"}'
    )
    for _ in range(3):
        await plugin.turn(event.unified_msg_origin)
    event.send.assert_not_awaited()
    plugin.context.tool_loop_agent.assert_not_awaited()
    assert state["today"]["silent"] == 3
    assert [item["kind"] for item in state["today"]["items"]] == ["silent"] * 3

    # Older builds coalesced identical summaries. Only today's explicit choices count.
    state["today"]["silent"] = 1
    state["today"]["items"] = state["today"]["items"][:1]
    state["journal"].insert(
        0, {"time": "2000-01-01T23:00:00+08:00", "action": "silent"}
    )
    plugin.journal(state, "night_silent", "quiet hour")
    plugin.journal(state, "wait", "short follow-up")
    plugin.get_kv_data = AsyncMock(return_value=plugin.states)
    plugin.scheduler = AsyncMock()
    await plugin.initialize()
    try:
        assert state["today"]["silent"] == 3
        assert "沉默 3 次" in plugin.today_digest(state)
    finally:
        await plugin.terminate()

    # A trimmed journal cannot invalidate the accumulated daily count.
    state["journal"] = state["journal"][-1:]
    await plugin.initialize()
    try:
        assert state["today"]["silent"] == 3
    finally:
        await plugin.terminate()


def test_today_ledger_resets_on_a_new_day():
    plugin, state, event = make_plugin()
    plugin.today_record(state, "song", "倔强 五月天")
    assert state["today"]["items"]
    state["today"]["day"] = "2000-01-01"
    # 换天就清空，不能把昨天的账算到今天头上。
    assert plugin.today_digest(state) == ""
    assert plugin.today_slot(state)["day"] != "2000-01-01"


def test_brief_tool_args_keeps_the_meaningful_argument():
    assert (
        module.brief_tool_args({"song_name": "温柔 五月天", "platform": "网易点歌"})
        == "温柔 五月天"
    )
    assert module.brief_tool_args('{"path": "D:/a/b.txt"}') == "D:/a/b.txt"
    assert module.brief_tool_args({}) == ""
    assert module.brief_tool_args("not json") == "not json"


class _ScopeGuard:
    def __enter__(self):
        return None

    def __exit__(self, *exc):
        return False


def _native_scopes():
    return SimpleNamespace(
        adapter_access=lambda *a, **k: _ScopeGuard(),
        resolve_event_memory_access=AsyncMock(
            return_value=SimpleNamespace(
                allowed=True, scope="scoped", persona_id="persona"
            )
        ),
        is_event_memory_allowed=lambda *a, **k: True,
        resolve_memory_scope=lambda *a, **k: "scoped",
        get_persona_id=AsyncMock(return_value="persona"),
    )


@pytest.mark.asyncio
async def test_livingmemory_native_bridge_recalls_and_records_inside_its_scope():
    engine = SimpleNamespace(
        search_memories=AsyncMock(
            return_value=[
                SimpleNamespace(content="白喜欢五月天", metadata={}),
                SimpleNamespace(content="  ", metadata={}),
            ]
        ),
        add_memory=AsyncMock(return_value=7),
    )
    processor = SimpleNamespace(
        build_memory_from_structured_data=lambda **kw: (
            "MEM:" + kw["structured_data"]["summary"],
            {"importance": 0.4},
            0.4,
        )
    )
    living = SimpleNamespace(
        initializer=SimpleNamespace(memory_engine=engine, memory_processor=processor),
        config_manager={"filtering_settings": {}},
        context=object(),
    )
    event = SimpleNamespace(unified_msg_origin="香夜梨:FriendMessage:123")
    bridge = module.LivingMemoryNativeBridge(living, event, _native_scopes())

    text = await bridge.compose_context(query="音乐 偏好", top_k=6, max_chars=100)
    # 空内容不占行；作用域和人格按 LivingMemory 自己解析的结果传下去。
    assert text == "- 白喜欢五月天"
    assert engine.search_memories.await_args.kwargs["session_id"] == "scoped"
    assert engine.search_memories.await_args.kwargs["persona_id"] == "persona"

    await bridge.record_visible_turn(role="assistant", content="  我刚放了首歌  ")
    written = engine.add_memory.await_args.kwargs
    assert written["content"] == "MEM:我刚放了首歌"
    assert written["session_id"] == "scoped" and written["persona_id"] == "persona"
    assert written["metadata"]["memory_origin"] == "autonomous_companion"

    with pytest.raises(ValueError):
        await bridge.record_visible_turn(role="user", content="不该只记用户这边")


@pytest.mark.asyncio
async def test_memory_bridge_prefers_hooks_then_native_then_companion():
    plugin, state, event = make_plugin()

    hooked = SimpleNamespace(
        autonomous_recall=AsyncMock(return_value="x"), autonomous_record=AsyncMock()
    )
    plugin.context.get_all_stars = lambda: [
        SimpleNamespace(
            activated=True,
            name="LivingMemory",
            root_dir_name="astrbot_plugin_livingmemory",
            star_cls=hooked,
        )
    ]
    bridge = plugin.memory_bridge(event)
    assert isinstance(bridge, module.LivingMemoryBridge)
    assert event.state["memory_provider"] == "LivingMemory"

    bare = SimpleNamespace(initializer=SimpleNamespace())
    plugin.context.get_all_stars = lambda: [
        SimpleNamespace(
            activated=True,
            name="LivingMemory",
            root_dir_name="astrbot_plugin_livingmemory",
            star_cls=bare,
        )
    ]
    plugin.livingmemory_scopes = lambda meta: _native_scopes()
    bridge = plugin.memory_bridge(event)
    # 没有专用接口时用原生服务，而不是悄悄退回 MemoryCompanion。
    assert isinstance(bridge, module.LivingMemoryNativeBridge)
    assert event.state["memory_provider"] == "LivingMemory"

    plugin.livingmemory_scopes = lambda meta: None
    plugin.context.get_all_stars = lambda: [
        SimpleNamespace(
            activated=True,
            name="LivingMemory",
            root_dir_name="astrbot_plugin_livingmemory",
            star_cls=bare,
        ),
        SimpleNamespace(
            activated=True,
            name="MemoryCompanion",
            root_dir_name="astrbot_plugin_memory_companion",
            star_cls=SimpleNamespace(memory_companion="companion-api"),
        ),
    ]
    bridge = plugin.memory_bridge(event)
    assert bridge == "companion-api"
    assert "接口不完整" in event.state["livingmemory_status"]


@pytest.mark.asyncio
async def test_memory_bridge_connects_perspective_memory_without_importing_it():
    plugin, _, event = make_plugin()
    bound = SimpleNamespace(
        compose_context=AsyncMock(return_value="核心记忆与观点"),
        record_visible_turn=AsyncMock(),
    )
    facade = SimpleNamespace(
        api_version=1,
        for_conversation=lambda cid: bound if cid == "cid" else None,
    )
    provider = SimpleNamespace(
        activated=True,
        name="astrbot_plugin_perspective_memory",
        star_cls=SimpleNamespace(perspective_memory=facade),
    )
    plugin.context.get_all_stars = lambda: [provider]

    bridge = plugin.memory_bridge(event)

    assert isinstance(bridge, module.CheckedPerspectiveMemoryBridge)
    assert bridge._bridge is bound
    assert event.state["memory_provider"] == "拾光印象"
    assert event.state["perspective_memory_status"] == "已连接"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change",
    [
        "disabled",
        "not_initialized",
        "excluded",
        "plugin_set_changed",
        "plugin_set_unknown",
        "replaced",
        "rebound",
        "terminated",
        "switch_off",
    ],
)
async def test_perspective_bridge_stops_when_plugin_changes_mid_turn(change):
    plugin, _, event = make_plugin()
    bound = SimpleNamespace(
        compose_context=AsyncMock(return_value="不能再读的内容"),
        record_visible_turn=AsyncMock(return_value=7),
    )
    facade = SimpleNamespace(api_version=1, for_conversation=lambda _cid: bound)
    perspective_plugin = SimpleNamespace(perspective_memory=facade)
    meta = SimpleNamespace(
        activated=True,
        initialized=True,
        name="astrbot_plugin_perspective_memory",
        star_cls=perspective_plugin,
    )
    plugin.context.get_all_stars = lambda: [meta]
    bridge = plugin.memory_bridge(event)

    if change == "disabled":
        meta.activated = False
    elif change == "not_initialized":
        meta.initialized = False
    elif change == "excluded":
        event.plugins_name = ["other_plugin"]
    elif change == "plugin_set_changed":
        plugin.context.get_config = lambda _umo: {"plugin_set": ["other_plugin"]}
    elif change == "plugin_set_unknown":
        plugin.context.get_config = lambda _umo: (_ for _ in ()).throw(
            RuntimeError("session config unavailable")
        )
    elif change == "replaced":
        plugin.context.get_all_stars = lambda: [
            SimpleNamespace(
                activated=True,
                initialized=True,
                name="astrbot_plugin_perspective_memory",
                star_cls=SimpleNamespace(perspective_memory=facade),
            )
        ]
    elif change == "rebound":
        replacement = SimpleNamespace(
            compose_context=AsyncMock(return_value="替换后的记忆连接"),
            record_visible_turn=AsyncMock(return_value=8),
        )
        facade.for_conversation = lambda _cid: replacement
        plugin.memory_bridge(event)
    elif change == "terminated":
        perspective_plugin._terminated = True
    elif change == "switch_off":
        plugin.config["perspective_memory_integration"] = False

    with pytest.raises(RuntimeError, match="拾光印象"):
        await bridge.compose_context(query="topic", session_context={})
    assert await bridge.record_visible_turn(role="assistant", content="已发送") is None
    bound.compose_context.assert_not_awaited()
    bound.record_visible_turn.assert_not_awaited()


@pytest.mark.asyncio
async def test_perspective_memory_is_optional_and_honors_session_plugin_set():
    plugin, _, event = make_plugin()
    companion = SimpleNamespace(memory_companion="companion-api")
    plugin.context.get_all_stars = lambda: [
        SimpleNamespace(
            activated=True,
            name="astrbot_plugin_perspective_memory",
            star_cls=SimpleNamespace(
                perspective_memory=SimpleNamespace(
                    api_version=1,
                    for_conversation=lambda _: SimpleNamespace(
                        compose_context=AsyncMock(), record_visible_turn=AsyncMock()
                    ),
                )
            ),
        ),
        SimpleNamespace(
            activated=True,
            name="MemoryCompanion",
            root_dir_name="astrbot_plugin_memory_companion",
            star_cls=companion,
        ),
    ]
    event.plugins_name = ["AutonomousCompanion", "MemoryCompanion"]

    assert plugin.memory_bridge(event) == "companion-api"
    assert event.state["memory_provider"] == "MemoryCompanion"
    assert event.state["perspective_memory_status"] == "被当前会话的插件集排除"

    plugin.config["perspective_memory_integration"] = False
    event.plugins_name = None
    assert plugin.memory_bridge(event) == "companion-api"


@pytest.mark.asyncio
async def test_perspective_memory_waits_for_plugin_initialization():
    plugin, _, event = make_plugin()
    waiting = SimpleNamespace(
        activated=True,
        initialized=False,
        name="astrbot_plugin_perspective_memory",
        star_cls=SimpleNamespace(
            perspective_memory=SimpleNamespace(
                api_version=1,
                for_conversation=lambda _: SimpleNamespace(
                    compose_context=AsyncMock(), record_visible_turn=AsyncMock()
                ),
            )
        ),
    )
    fallback = SimpleNamespace(
        activated=True,
        initialized=True,
        name="MemoryCompanion",
        root_dir_name="astrbot_plugin_memory_companion",
        star_cls=SimpleNamespace(memory_companion="legacy-api"),
    )
    plugin.context.get_all_stars = lambda: [waiting, fallback]

    assert plugin.memory_bridge(event) == "legacy-api"
    assert event.state["memory_provider"] == "MemoryCompanion"
    assert event.state["perspective_memory_status"] == "已启用但尚未完成初始化"


@pytest.mark.asyncio
@pytest.mark.parametrize("memory_enabled", [True, False])
@pytest.mark.parametrize(
    ("last_inbound_age", "last_inbound_cid", "include_recent_topic"),
    [
        (300, "cid", True),
        (8 * 24 * 60 * 60, "cid", False),
        (300, "other-cid", False),
    ],
)
async def test_prepare_uses_only_current_memory_context_and_keeps_writer(
    memory_enabled, last_inbound_age, last_inbound_cid, include_recent_topic
):
    plugin, state, _ = make_plugin()
    del plugin.prepare
    state.update(
        identity={"user_id": "123", "user_name": "朋友", "bot_id": "999"},
        last_inbound=time.time() - last_inbound_age,
        last_inbound_cid=last_inbound_cid,
        manual_plan="整理陶艺作品",
        window_end=0,
        speak_schedule=[{"at": time.time() + 3600, "reason": "未来闲聊"}],
        events=[
            {"id": "outside", "source": "external", "text": "陶艺课顺利完成"},
            {
                "id": "tool",
                "source": "ordinary_chat_tool",
                "text": "隐藏内部工具返回",
            },
        ],
    )
    plugin.context.get_platform_inst = lambda _platform_id: SimpleNamespace(
        status=module.PlatformStatus.RUNNING,
        client_self_id="999",
        meta=lambda: SimpleNamespace(
            id="test", name="test", support_proactive_message=True
        ),
    )
    plugin.context.conversation_manager.get_curr_conversation_id = AsyncMock(
        return_value="cid"
    )
    plugin.context.conversation_manager.get_conversation = AsyncMock(
        return_value=SimpleNamespace(
            history=[
                {
                    "role": "user",
                    "content": "我最近在上陶艺课<system_reminder>过期提醒</system_reminder>",
                }
            ]
        )
    )
    plugin.context.get_config = lambda _umo: {"plugin_set": ["*"], "admins_id": []}
    plugin.context.persona_manager = SimpleNamespace(
        resolve_selected_persona=AsyncMock(
            return_value=("persona", {"prompt": "persona", "tools": None}, None)
        ),
        get_default_persona_v3=AsyncMock(),
    )
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    bound = SimpleNamespace(
        capabilities={"read_only_recall", "configured_limits", "recent_context"},
        compose_context=AsyncMock(return_value="已有陶艺记忆"),
        record_visible_turn=AsyncMock(return_value=1),
    )
    facade = SimpleNamespace(
        api_version=1, for_conversation=lambda cid: bound if cid == "cid" else None
    )
    perspective_plugin = SimpleNamespace(perspective_memory=facade)
    perspective_meta = SimpleNamespace(
        activated=True,
        initialized=True,
        name="astrbot_plugin_perspective_memory",
        star_cls=perspective_plugin,
    )
    plugin.context.get_all_stars = lambda: [perspective_meta]

    event, _persona, _provider, _history, memory = await plugin.prepare(
        "test:FriendMessage:123",
        memory_read_only=True,
        memory_enabled=memory_enabled,
        memory_query_context="到点分享陶艺进展",
    )

    assert event.memory_write_bridge._bridge is bound
    assert event.state["memory_write_status"] == "等待成功发送的可见文字"
    if memory_enabled:
        assert memory == "已有陶艺记忆"
        options = bound.compose_context.await_args.kwargs
        query = options["query"]
        assert ("我最近在上陶艺课" in query) is include_recent_topic
        assert "过期提醒" not in query
        assert "整理陶艺作品" in query
        assert "到点分享陶艺进展" in query
        assert "陶艺课顺利完成" in query
        assert "隐藏内部工具返回" not in query
        assert "未来闲聊" not in query
        assert options["touch"] is False
        assert options["session_context"]["recent_proactive"] is True
        assert options["session_context"]["recent_history"] == _history
        if include_recent_topic:
            plugin.context.conversation_manager.get_conversation.return_value.history.append(
                {"role": "assistant", "content": "这次做了什么陶器？"}
            )
            await plugin.prepare("test:FriendMessage:123", memory_read_only=True)
            answered_query = bound.compose_context.await_args.kwargs["query"]
            assert "我最近在上陶艺课" not in answered_query
            assert (
                "整理陶艺作品" in answered_query and "陶艺课顺利完成" in answered_query
            )
    else:
        assert memory == ""
        assert event.state["memory_status"] == "本轮流程不使用记忆检索"
        bound.compose_context.assert_not_awaited()


@pytest.mark.asyncio
async def test_inactive_livingmemory_does_not_hijack_the_memory_bridge():
    plugin, state, event = make_plugin()
    plugin.context.get_all_stars = lambda: [
        SimpleNamespace(
            activated=False,
            name="LivingMemory",
            root_dir_name="astrbot_plugin_livingmemory",
            star_cls=SimpleNamespace(),
        ),
        SimpleNamespace(
            activated=True,
            name="MemoryCompanion",
            root_dir_name="astrbot_plugin_memory_companion",
            star_cls=SimpleNamespace(memory_companion="companion-api"),
        ),
    ]
    # 只开一个记忆插件时，停用的 LivingMemory 不能把桥抢走。
    assert plugin.memory_bridge(event) == "companion-api"
    assert event.state["memory_provider"] == "MemoryCompanion"


def test_native_bridge_detects_group_chat_from_event_or_origin():
    bridge = module.LivingMemoryNativeBridge(None, SimpleNamespace(), None)
    bridge.event = SimpleNamespace(get_message_type=lambda: "GroupMessage")
    assert bridge._is_group_chat() is True
    bridge.event = SimpleNamespace(unified_msg_origin="香夜梨:FriendMessage:123")
    assert bridge._is_group_chat() is False
    bridge.event = SimpleNamespace(unified_msg_origin="香夜梨:GroupMessage:999")
    assert bridge._is_group_chat() is True


@pytest.mark.asyncio
async def test_native_bridge_falls_back_to_older_livingmemory_helpers():
    class _OldEngine:
        def __init__(self):
            self.search_kwargs = None
            self.add_kwargs = None

        async def search_memories(self, *, query, k, session_id, persona_id=None):
            if persona_id is not None:
                raise TypeError("unexpected keyword argument 'persona_id'")
            self.search_kwargs = {"query": query, "k": k, "session_id": session_id}
            return [SimpleNamespace(content="旧版记忆", metadata={})]

        async def add_memory(self, *, content, session_id, importance, metadata):
            self.add_kwargs = {
                "content": content,
                "session_id": session_id,
                "importance": importance,
                "metadata": metadata,
            }
            return 11

    engine = _OldEngine()
    living = SimpleNamespace(
        initializer=SimpleNamespace(memory_engine=engine, memory_processor=None),
        config_manager={},
        context=object(),
    )
    event = SimpleNamespace(
        unified_msg_origin="香夜梨:FriendMessage:123", persona_id="persona-from-event"
    )
    # 旧版 LivingMemory：没有合并解析入口，也没有 get_persona_id。
    scopes = SimpleNamespace(
        adapter_access=lambda *a, **k: _ScopeGuard(),
        resolve_event_memory_access=None,
        is_event_memory_allowed=lambda *a, **k: True,
        resolve_memory_scope=lambda *a, **k: "scoped",
        get_persona_id=None,
    )
    bridge = module.LivingMemoryNativeBridge(living, event, scopes)

    text = await bridge.compose_context(query="旧版", top_k=5, max_chars=100)
    assert text == "- 旧版记忆"
    assert engine.search_kwargs == {"query": "旧版", "k": 5, "session_id": "scoped"}

    await bridge.record_visible_turn(role="assistant", content="旧版写入")
    assert engine.add_kwargs["content"] == "旧版写入"
    assert engine.add_kwargs["session_id"] == "scoped"
    assert engine.add_kwargs["metadata"]["memory_origin"] == "autonomous_companion"


def test_livingmemory_scopes_bundle_tolerates_missing_helpers():
    empty = module.LivingMemoryScopes(SimpleNamespace(), SimpleNamespace())
    assert not empty.usable
    assert empty.resolve_event_memory_access is None

    def _noop(*args, **kwargs):
        return None

    full = module.LivingMemoryScopes(
        SimpleNamespace(
            adapter_access=_noop,
            resolve_event_memory_access=_noop,
            is_event_memory_allowed=_noop,
            resolve_memory_scope=_noop,
        ),
        SimpleNamespace(get_persona_id=_noop),
    )
    assert full.usable


def test_livingmemory_scopes_returns_none_when_helpers_incomplete(monkeypatch):
    plugin, _, _ = make_plugin()
    meta = SimpleNamespace(root_dir_name="astrbot_plugin_livingmemory")

    def fake_import(name):
        return SimpleNamespace()

    monkeypatch.setattr(module, "importlib", SimpleNamespace(import_module=fake_import))
    # 旧版模块缺助手时降级返回 None，而不是把 AttributeError 炸穿整轮。
    assert plugin.livingmemory_scopes(meta) is None


@pytest.mark.asyncio
async def test_native_bridge_hands_memory_time_to_livingmemory_formatter():
    engine = SimpleNamespace(
        search_memories=AsyncMock(
            return_value=[
                SimpleNamespace(
                    content="他说烧鸭饭的卤汁很够味",
                    metadata={"create_time": 1762930000.0},
                    final_score=0.9,
                )
            ]
        )
    )
    living = SimpleNamespace(
        initializer=SimpleNamespace(memory_engine=engine, memory_processor=None),
        config_manager={},
        context=object(),
    )
    event = SimpleNamespace(unified_msg_origin="x:FriendMessage:1", persona_id="p")
    seen = {}

    def fake_format(memories, *, max_chars=3000):
        seen["memories"] = memories
        return "格式化后的记忆"

    scopes = SimpleNamespace(
        adapter_access=lambda *a, **k: _ScopeGuard(),
        resolve_event_memory_access=None,
        is_event_memory_allowed=lambda *a, **k: True,
        resolve_memory_scope=lambda *a, **k: "s",
        get_persona_id=None,
        format_memories_for_injection=fake_format,
    )
    bridge = module.LivingMemoryNativeBridge(living, event, scopes)

    assert (
        await bridge.compose_context(query="烧鸭饭", top_k=5, max_chars=800)
        == "格式化后的记忆"
    )
    # 写入时间必须原样交给渲染器，否则模型只能自己猜"昨天"。
    assert seen["memories"][0]["timestamp"] == 1762930000.0
    assert seen["memories"][0]["content"] == "他说烧鸭饭的卤汁很够味"


@pytest.mark.asyncio
async def test_native_bridge_fallback_keeps_memory_date():
    engine = SimpleNamespace(
        search_memories=AsyncMock(
            return_value=[
                SimpleNamespace(
                    content="今天中午吃了烧鸭饭",
                    metadata={"create_time": 1762930000.0},
                    final_score=0.5,
                )
            ]
        )
    )
    living = SimpleNamespace(
        initializer=SimpleNamespace(memory_engine=engine, memory_processor=None),
        config_manager={},
        context=object(),
    )
    event = SimpleNamespace(unified_msg_origin="x:FriendMessage:1", persona_id="p")
    # 旧版没有渲染器可借：降级路径也必须自己带上日期。
    scopes = SimpleNamespace(
        adapter_access=lambda *a, **k: _ScopeGuard(),
        resolve_event_memory_access=None,
        is_event_memory_allowed=lambda *a, **k: True,
        resolve_memory_scope=lambda *a, **k: "s",
        get_persona_id=None,
        format_memories_for_injection=None,
    )
    bridge = module.LivingMemoryNativeBridge(living, event, scopes)

    text = await bridge.compose_context(query="烧鸭饭", top_k=5, max_chars=200)
    assert "- [" in text
    assert "今天中午吃了烧鸭饭" in text


def test_is_quiet_hour_detects_the_sleep_band():
    from data.plugins.astrbot_plugin_autonomous_companion import activity

    now = time.mktime((2026, 11, 12, 5, 30, 0, 0, 0, -1))
    state = {"activity": activity.blank()}
    # 样本不足时不许猜"他在睡觉"，否则会误判成整晚都不说话。
    assert activity.is_quiet_hour(state, 3650, now) is False

    entry = activity.blank()
    entry["samples"] = 40
    entry["weekday"] = [10.0] * 24
    entry["weekday"][5] = 0.0
    entry["updated_at"] = now
    state["activity"] = entry
    assert activity.is_quiet_hour(state, 3650, now) is False  # Legacy histogram.
    day = datetime.fromtimestamp(now).date().toordinal()
    entry["observed_days"] = [day - 1, day - 2, day - 3]
    assert activity.is_quiet_hour(state, 3650, now) is True
    state["last_inbound"] = now - 60
    assert activity.is_quiet_hour(state, 3650, now) is False
    state.pop("last_inbound")
    daytime = time.mktime((2026, 11, 12, 14, 0, 0, 0, 0, -1))
    assert activity.is_quiet_hour(state, 3650, daytime) is False


def test_activity_separates_weekend_nights_and_preserves_manual_note():
    from data.plugins.astrbot_plugin_autonomous_companion import activity

    base = datetime(2026, 11, 2)
    state = {"activity": {**activity.blank(), "note": "周末作息不同"}}
    for offset, hour in [(0, 21), (1, 21), (2, 21), (5, 1), (6, 1), (12, 1)]:
        stamp = (base + timedelta(days=offset, hours=hour)).timestamp()
        activity.record(state, stamp, 30)
    weekday = (base + timedelta(days=14, hours=1)).timestamp()
    weekend = (base + timedelta(days=19, hours=1)).timestamp()
    assert activity.summary(state, 30, weekday)["day_type"] == "工作日"
    assert activity.summary(state, 30, weekend)["day_type"] == "周末"
    assert activity.is_quiet_hour(state, 30, weekday)
    assert not activity.is_quiet_hour(state, 30, weekend)
    assert not activity.is_quiet_hour(state, 30, weekday + 200 * 86400)
    assert state["activity"]["note"] == "周末作息不同"


def test_night_deferral_stops_at_end_of_night_window(monkeypatch):
    plugin, state, _ = make_plugin()
    moment = datetime(2026, 11, 12, 6, 30)

    class Clock(datetime):
        @classmethod
        def now(cls):
            return moment

    monkeypatch.setattr(module, "datetime", Clock)
    monkeypatch.setattr(module, "is_quiet_hour", lambda *_: True)
    assert (
        plugin.next_active_timestamp(state)
        == moment.replace(hour=8, minute=0).timestamp()
    )


@pytest.mark.asyncio
async def test_synthetic_wakeup_does_not_count_as_user_activity():
    plugin, state, event = make_plugin()
    event.event_kind = "agent_wakeup"
    before = state.get("last_inbound")
    await plugin.observe(event)
    assert state.get("last_inbound") == before
    assert not state.get("activity", {}).get("samples")


def test_night_window_bounds_the_quiet_rule():
    plugin, state, _ = make_plugin()
    # 默认夜间窗口 23:00-08:00：只有这个窗口里的"安静小时"才算他在睡觉。
    assert plugin.inside_night_window(4) is True
    assert plugin.inside_night_window(7) is True
    assert plugin.inside_night_window(23) is True
    assert plugin.inside_night_window(12) is False
    # 白天发言少的时段不该被当成本该沉默：安静的下午不是睡觉。
    assert plugin.inside_night_window(20) is False


@pytest.mark.asyncio
async def test_night_guard_defers_speaking_commitments():
    plugin, state, event = make_plugin()
    plugin.quiet_hour_now = lambda state: True
    plugin.next_active_timestamp = lambda state: time.time() + 3 * 3600
    state["appointments"] = []
    state["speak_schedule"] = [
        {"at": time.time() - 10, "reason": "凌晨的约定", "set_at": time.time() - 600}
    ]
    await plugin.run_due(event.unified_msg_origin)

    # 他睡着的时候不开主动轮，也不把到点的约定兑现成一条消息。
    plugin.prepare.assert_not_called()
    assert state["speak_schedule"][0]["at"] > time.time() + 3600
    assert any(j.get("action") == "night_silent" for j in state.get("journal", []))


@pytest.mark.asyncio
async def test_night_guard_steps_aside_for_a_user_appointment():
    plugin, state, event = make_plugin()
    plugin.quiet_hour_now = lambda state: True
    state["appointments"] = [
        {
            "id": "a1",
            "title": "叫他起床",
            "due_at": time.time() + 600,
            "status": "pending",
        }
    ]
    # 用户自己要求的这个点，就不算打扰。
    assert plugin.user_appointment_due(state) is True
    state["appointments"][0]["status"] = "resolved"
    assert plugin.user_appointment_due(state) is False


def test_old_or_already_reminded_appointment_cannot_bypass_quiet_hours():
    plugin, state, _ = make_plugin()
    now = time.time()
    state["appointments"] = [
        {"status": "pending", "due_at": now - 86400 * 30},
        {"status": "pending", "due_at": now + 60, "reminded_at": now},
    ]
    assert not plugin.user_appointment_due(state)


def test_expired_appointments_do_not_hold_all_slots():
    now = time.time()
    state = {
        "appointments": [
            {"id": str(i), "title": str(i), "status": "pending", "due_at": now - 90000}
            for i in range(20)
        ]
    }
    module.apply_plan(
        state,
        {
            "appointment_updates": [
                {
                    "title": "Meeting",
                    "due_at": now + 300,
                    "evidence": "Tomorrow meeting",
                }
            ]
        },
        user_text="Tomorrow meeting",
    )
    assert len(state["appointments"]) == 20
    assert state["appointments"][-1]["title"] == "Meeting"


def test_target_routes_are_canonical_and_do_not_parse_embedded_friend_markers():
    plugin, _, _ = make_plugin()
    plugin.config.update(
        platform_id="qq",
        targets=[
            "000123",
            "qq:FriendMessage:123",
            ":FriendMessage:123",
            "qq:FriendMessage:",
            "qq:GroupMessage:123:FriendMessage:456",
            "qq:FriendMessage:not-a-number",
            "telegram:FriendMessage:some:opaque:id",
        ],
    )
    plugin.context.platform_manager.platform_insts = [
        SimpleNamespace(meta=lambda: SimpleNamespace(id="qq", name="aiocqhttp")),
        SimpleNamespace(meta=lambda: SimpleNamespace(id="telegram", name="telegram")),
    ]
    assert plugin.target_origins() == [
        "qq:FriendMessage:123",
        "telegram:FriendMessage:some:opaque:id",
    ]
    plugin.config.update(platform_id="telegram", targets=["123"])
    assert plugin.target_origins() == []


@pytest.mark.asyncio
async def test_guard_uses_only_real_recent_same_conversation_evidence():
    plugin, _, event = make_plugin()
    plugin.context.get_current_chat_provider_id = AsyncMock(return_value="provider")
    plugin.context.llm_generate.return_value = SimpleNamespace(
        completion_text=json.dumps(
            {
                "claims": ["你正在吃饭"],
                "text": "你可以晚点看。",
            }
        )
    )
    event.get_message_str = lambda: "合成任务提示，不是用户原话"
    assert (
        await plugin._guard_user_state_claims("你正在吃饭。", event) == "你可以晚点看。"
    )
    assert (
        json.loads(plugin.context.llm_generate.call_args.kwargs["prompt"])[
            "latest_user_message"
        ]
        == ""
    )
    umo = event.unified_msg_origin
    plugin.inbound_evidence = {umo: (0, "another-cid", time.time(), "我在家")}
    await plugin._guard_user_state_claims("你正在吃饭。", event)
    assert (
        json.loads(plugin.context.llm_generate.call_args.kwargs["prompt"])[
            "latest_user_message"
        ]
        == ""
    )
    plugin.inbound_evidence[umo] = (0, event.cid, time.time(), "我在吃饭")
    await plugin._guard_user_state_claims("你正在吃饭。", event)
    assert (
        json.loads(plugin.context.llm_generate.call_args.kwargs["prompt"])[
            "latest_user_message"
        ]
        == "我在吃饭"
    )


@pytest.mark.asyncio
async def test_due_opening_beats_ready_long_task_and_preserves_job():
    plugin, state, event = make_plugin()
    now = time.time()
    state["speak_schedule"] = [
        {"at": now - 10, "reason": "say hello", "set_at": now - 600}
    ]
    state["long_tasks"] = [
        {"id": "job", "status": "queued", "next_due": now - 10, "updated_at": now - 20}
    ]
    state["next_due"] = now + 3000
    plugin.turn = AsyncMock(return_value={"action": "silent"})
    await plugin.run_due(event.unified_msg_origin)
    plugin.turn.assert_awaited_once_with(
        event.unified_msg_origin, speak_due="say hello"
    )
    assert state["long_tasks"][0]["status"] == "queued"
    assert now < plugin.wake_at(state) <= now + 65


@pytest.mark.asyncio
async def test_scheduler_releases_running_slot_if_final_persistence_fails():
    plugin, state, event = make_plugin()
    umo = event.unified_msg_origin
    plugin.running[umo] = asyncio.current_task()
    plugin.turn = AsyncMock(return_value={"action": "silent"})

    async def phase(_, phase, __):
        if phase == "idle":
            raise OSError("mocked storage failure")

    plugin.phase = phase
    with pytest.raises(OSError):
        await plugin.run_due(umo)
    assert not state["inflight"]
    assert umo not in plugin.running


def test_similar_commitments_merge_into_one():
    plugin, state, _ = make_plugin()
    texts = [
        "他五点半下工，六点前后问一句今天怎么样，只问一次。",
        "他五点半下工，约六点多自然问一句今天怎么样，顺带提煮面和体检、合同。",
        "她今天头一天上工，五点半下工，六点前后问一句今天怎么样最自然。",
    ]
    for index, reason in enumerate(texts):
        plugin.update_speak_commitment(
            state, {"next_speak_minutes": 45 + index, "next_speak_reason": reason}
        )
    # 三句话说的是同一件事：只留一个闹钟，不是三个。
    assert len(plugin.speak_schedule(state)) == 1
    assert state["journal"][-1]["action"] == "speak_merged"


def test_different_commitments_stay_separate():
    plugin, state, _ = make_plugin()
    plugin.update_speak_commitment(
        state, {"next_speak_minutes": 30, "next_speak_reason": "晚上八点提醒他喝药"}
    )
    plugin.update_speak_commitment(
        state, {"next_speak_minutes": 35, "next_speak_reason": "明早七点叫他起床"}
    )
    assert len(plugin.speak_schedule(state)) == 2


def test_cancel_one_commitment_by_description():
    plugin, state, _ = make_plugin()
    plugin.update_speak_commitment(
        state, {"next_speak_minutes": 30, "next_speak_reason": "晚上八点提醒他喝药"}
    )
    plugin.update_speak_commitment(
        state, {"next_speak_minutes": 40, "next_speak_reason": "明早七点叫他起床"}
    )
    # 她自己撤掉其中一条，不需要经过用户同意。
    plugin.update_speak_commitment(state, {"cancel_speak_reason": "提醒喝药"})
    left = [item["reason"] for item in plugin.speak_schedule(state)]
    assert left == ["明早七点叫他起床"]
    assert state["journal"][-1]["action"] == "speak_cancelled"


def test_speak_cancellation_uses_stable_id_and_preserves_other_slots():
    plugin, state, _ = make_plugin()
    state["next_speak_at"] = time.time() + 1500
    state["next_speak_reason"] = "他大概在弄吃的，过一会儿再问一句面吃上没有"
    identifier = plugin.speak_schedule(state)[0]["id"]
    assert f"[{identifier}]" in plugin.speak_plan_text(state)
    plugin.update_speak_commitment(
        state, {"next_speak_minutes": 60, "next_speak_reason": "提醒喝药"}
    )
    assert plugin.speak_schedule(state)[0]["id"] == identifier
    payload = {
        "cancel_speak_id": identifier,
        "cancel_speak_reason": "泡面已说过，不再重复",
    }
    plugin.update_speak_commitment(state, payload)
    journal_length = len(state["journal"])
    plugin.update_speak_commitment(
        state, {**payload, "cancel_speak_reason": "提醒喝药"}
    )
    assert len(state["journal"]) == journal_length
    assert [item["reason"] for item in plugin.speak_schedule(state)] == ["提醒喝药"]


@pytest.mark.parametrize(
    "description", ["问面吃上没有（泡面已说过，不再重复）", "问面吃上没有(泡面已说过)"]
)
def test_legacy_speak_cancellation_ignores_parenthetical_explanation(description):
    plugin, state, _ = make_plugin()
    plugin.update_speak_commitment(
        state,
        {
            "next_speak_minutes": 25,
            "next_speak_reason": "他大概在弄吃的，过一会儿再问一句面吃上没有",
        },
    )
    plugin.update_speak_commitment(state, {"cancel_speak_reason": description})
    assert not plugin.speak_schedule(state)
    assert state["journal"][-1]["action"] == "speak_cancelled"


def test_cancel_miss_is_journaled_not_silent():
    plugin, state, _ = make_plugin()
    plugin.update_speak_commitment(
        state, {"next_speak_minutes": 30, "next_speak_reason": "晚上八点提醒他喝药"}
    )
    plugin.update_speak_commitment(state, {"cancel_speak_reason": "陪他打游戏"})
    # 找不到也要留下痕迹，且不能误删别的约定。
    assert len(plugin.speak_schedule(state)) == 1
    assert state["journal"][-1]["action"] == "speak_cancel_missed"


def test_mask_digits_keeps_shape_without_the_number():
    from data.plugins.astrbot_plugin_autonomous_companion.diagnostics import mask_digits

    assert (
        mask_digits("香夜梨:FriendMessage:3403811093") == "香夜梨:FriendMessage:34***93"
    )
    # 短号本来就不是账号，不该被动
    assert mask_digits("短号 123") == "短号 123"


def test_redact_drops_secret_fields():
    from data.plugins.astrbot_plugin_autonomous_companion.diagnostics import redact

    out = redact({"api_key": "sk-live", "nested": {"token": "abc"}, "keep": "v"})
    assert out["api_key"] == "***"
    assert out["nested"]["token"] == "***"
    assert out["keep"] == "v"


def test_export_masks_a_bare_account_number():
    from data.plugins.astrbot_plugin_autonomous_companion.diagnostics import redact

    # targets 里是裸号（没有冒号），曾经漏出去过，别再漏。
    out = redact({"targets": ["3403811093"], "platform_id": "香夜梨"})
    assert out["targets"] == ["34***93"]
    assert out["platform_id"] == "香夜梨"


def test_export_masks_secrets_and_keeps_the_useful_parts(tmp_path, monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion import diagnostics

    plugin, state, event = make_plugin()
    plugin.config["llm_api_key"] = "sk-abcdef1234567890"
    plugin.config["webhook_secret"] = "topsecret"
    monkeypatch.setattr(diagnostics.StarTools, "get_data_dir", lambda _: tmp_path)
    plugin.journal(state, "silent", "他在忙，没打扰")
    plugin.update_speak_commitment(
        state, {"next_speak_minutes": 30, "next_speak_reason": "六点问他下工"}
    )

    result = diagnostics.write_export(plugin, event.unified_msg_origin)
    markdown = Path(result["markdown"]).read_text(encoding="utf-8")
    raw = Path(result["json"]).read_text(encoding="utf-8")

    # 密钥绝不出门
    assert "sk-abcdef1234567890" not in raw
    assert "topsecret" not in raw
    assert "***" in raw
    # 但该有的都在，否则等于没导出
    assert "插件版本" in markdown
    assert "他在忙，没打扰" in markdown
    assert "六点问他下工" in markdown
    assert result["session_count"] == 1


@pytest.mark.asyncio
async def test_page_api_exports_a_diagnostic_bundle(tmp_path, monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion import diagnostics

    plugin, state, event = make_plugin()
    monkeypatch.setattr(diagnostics.StarTools, "get_data_dir", lambda _: tmp_path)
    page = module.CompanionPageAPI(plugin)

    result = await page.perform(
        {"umo": event.unified_msg_origin, "action": "export_diagnostics"}
    )
    assert result["status"] == "ok"
    assert Path(result["data"]["markdown"]).exists()
    assert Path(result["data"]["json"]).exists()

    # 不给对象也要能导（页面按钮不传 umo）：导出全部。
    everything = await page.perform({"action": "export_diagnostics"})
    assert everything["status"] == "ok"
    assert everything["data"]["session_count"] >= 1


def test_identifies_livingmemory_by_any_identity():
    from data.plugins.astrbot_plugin_autonomous_companion.diagnostics import (
        identifies_plugin,
    )

    assert identifies_plugin(
        SimpleNamespace(root_dir_name="astrbot_plugin_livingmemory"), "livingmemory"
    )
    # 解压出来的目录名千奇百怪，靠 metadata 里的 name / display_name 也要认得出。
    assert identifies_plugin(
        SimpleNamespace(
            root_dir_name="LivingMemory-main", name="astrbot_plugin_livingmemory"
        ),
        "livingmemory",
    )
    assert identifies_plugin(
        SimpleNamespace(display_name="LivingMemory"), "livingmemory"
    )
    assert not identifies_plugin(
        SimpleNamespace(name="astrbot_plugin_music"), "livingmemory"
    )


@pytest.mark.asyncio
async def test_memory_bridge_finds_a_renamed_livingmemory_folder():
    plugin, state, event = make_plugin()
    plugin.context.get_all_stars = lambda: [
        SimpleNamespace(
            activated=True,
            name="astrbot_plugin_livingmemory",
            display_name="LivingMemory",
            root_dir_name="LivingMemory-main",
            star_cls=SimpleNamespace(
                autonomous_recall=AsyncMock(), autonomous_record=AsyncMock()
            ),
        )
    ]
    # 目录名不同也要接上，否则用户会看到"装了却显示未连接"。
    bridge = plugin.memory_bridge(event)
    assert isinstance(bridge, module.LivingMemoryBridge)
    assert event.state["memory_provider"] == "LivingMemory"


def test_livingmemory_probe_reports_a_missing_plugin():
    plugin, state, event = make_plugin()
    plugin.context.get_all_stars = lambda: []
    probe = livingmemory_probe(plugin, event.unified_msg_origin)
    assert probe["结论"].startswith("没找到 LivingMemory")


@pytest.mark.parametrize(
    ("plugin_set", "expected"),
    [
        (["MemoryCompanion"], "LivingMemory 被当前会话的插件集排除"),
        ("unavailable", "无法确认当前会话的插件范围"),
    ],
)
def test_livingmemory_probe_checks_the_live_plugin_set(plugin_set, expected):
    plugin, _, event = make_plugin()
    plugin.context.get_all_stars = lambda: [
        SimpleNamespace(
            activated=True,
            initialized=True,
            name="astrbot_plugin_livingmemory",
            root_dir_name="astrbot_plugin_livingmemory",
            star_cls=SimpleNamespace(
                autonomous_recall=AsyncMock(), autonomous_record=AsyncMock()
            ),
        )
    ]
    if plugin_set == "unavailable":
        plugin.context.get_config = lambda _umo: (_ for _ in ()).throw(
            RuntimeError("session config unavailable")
        )
    else:
        plugin.context.get_config = lambda _umo: {"plugin_set": plugin_set}

    probe = livingmemory_probe(plugin, event.unified_msg_origin)

    assert expected in probe["结论"]


def test_livingmemory_probe_reports_memorycompanion_fallback():
    plugin, _, event = make_plugin()
    bridge = SimpleNamespace()
    plugin.context.get_all_stars = lambda: [
        SimpleNamespace(
            name="MemoryCompanion",
            display_name="MemoryCompanion",
            root_dir_name="astrbot_plugin_memory_companion",
            activated=True,
            initialized=True,
            star_cls=SimpleNamespace(memory_companion=bridge),
        )
    ]
    plugin.context.get_config = lambda _umo: {"plugin_set": ["*"]}

    probe = livingmemory_probe(plugin, event.unified_msg_origin)

    assert probe["接口"] == "MemoryCompanion 独立接口"
    assert "可用" in probe["结论"]


def test_livingmemory_probe_explains_an_incomplete_interface(monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion import diagnostics

    plugin, state, event = make_plugin()
    plugin.context.get_all_stars = lambda: [
        SimpleNamespace(
            activated=True,
            name="astrbot_plugin_livingmemory",
            display_name="LivingMemory",
            version="2.10.0",
            root_dir_name="astrbot_plugin_livingmemory",
            star_cls=SimpleNamespace(),
        )
    ]

    def boom(name):
        raise ImportError(name)

    monkeypatch.setattr(diagnostics.importlib, "import_module", boom)
    probe = livingmemory_probe(plugin, event.unified_msg_origin)
    assert probe["结论"].startswith("接口不完整")
    assert probe["缺少"]


def test_livingmemory_probe_reports_a_disabled_plugin():
    plugin, state, event = make_plugin()
    plugin.context.get_all_stars = lambda: [
        SimpleNamespace(
            activated=False,
            name="astrbot_plugin_livingmemory",
            root_dir_name="astrbot_plugin_livingmemory",
            star_cls=SimpleNamespace(),
        )
    ]
    probe = livingmemory_probe(plugin, event.unified_msg_origin)
    assert "未启用" in probe["结论"]


def test_trim_caps_a_runaway_field():
    from data.plugins.astrbot_plugin_autonomous_companion.diagnostics import _trim

    long_text = "啊" * 9000
    trimmed = _trim(long_text, limit=4000)
    assert len(trimmed) < 5000
    assert "截断" in trimmed

    trimmed_list = _trim(list(range(500)), items=200)
    assert len(trimmed_list) == 201
    assert "还有 300 条" in trimmed_list[-1]


def test_log_tail_keeps_only_relevant_lines(tmp_path, monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion import diagnostics

    folder = tmp_path / "logs"
    folder.mkdir()
    (folder / "astrbot.log").write_text(
        "\n".join(
            [
                "[INFO] 别的插件在聊天：今天吃什么",
                "[INFO] astrbot_plugin_autonomous_companion: 心跳开始",
                "[ERRO] LivingMemory 读取失败",
                "Traceback (most recent call last):",
                "[INFO] 另一条无关的噪音",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(diagnostics, "_logs_dir", lambda: folder)
    tail = diagnostics._log_tail()
    body = "\n".join(tail["内容"])
    # 只留和本插件/记忆/异常有关的行，别把别人的私聊内容带出去。
    assert "心跳开始" in body
    assert "LivingMemory 读取失败" in body
    assert "Traceback" in body
    assert "今天吃什么" not in body
    assert "无关的噪音" not in body


def test_export_carries_every_state_field_not_just_the_summary(tmp_path, monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion import diagnostics

    plugin, state, event = make_plugin()
    state["usage"] = {"day": "2026-11-14", "rounds": 9, "messages": 31}
    state["projects"] = [{"id": "p1", "title": "车站短篇", "status": "paused"}]
    state["stalls"] = {"k": {"signature": "abc"}}
    monkeypatch.setattr(diagnostics.StarTools, "get_data_dir", lambda _: tmp_path)
    monkeypatch.setattr(diagnostics, "_logs_dir", lambda: None)

    result = diagnostics.write_export(plugin, event.unified_msg_origin)
    report = json.loads(Path(result["json"]).read_text(encoding="utf-8"))
    full = report["完整状态"][0]["状态"]

    # 摘要只挑常见字段，排障要看全量：一个都不能少。
    assert set(full) == set(state)
    assert full["usage"]["rounds"] == 9
    assert full["projects"][0]["title"] == "车站短篇"
    assert "usage" not in report["会话"][0]
    assert report["插件日志"]["说明"].startswith("没找到")


@pytest.mark.asyncio
async def test_page_api_export_embeds_the_self_check(tmp_path, monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion import diagnostics, page_api

    plugin, state, event = make_plugin()
    monkeypatch.setattr(diagnostics.StarTools, "get_data_dir", lambda _: tmp_path)
    monkeypatch.setattr(diagnostics, "_logs_dir", lambda: None)

    async def fake_checks(owner):
        return {
            "targets": [
                {
                    "target": "t",
                    "checks": [{"name": "平台", "status": "ok", "detail": "运行中"}],
                }
            ],
            "note": "只读自检",
        }

    monkeypatch.setattr(page_api, "inspect_runtime", fake_checks)
    page = module.CompanionPageAPI(plugin)
    result = await page.perform({"action": "export_diagnostics"})
    report = json.loads(Path(result["data"]["json"]).read_text(encoding="utf-8"))
    assert report["运行自检"]["targets"][0]["checks"][0]["name"] == "平台"


@pytest.mark.asyncio
async def test_memory_sample_reports_when_no_plugin_is_available():
    plugin, state, event = make_plugin()
    plugin.context.get_all_stars = lambda: []
    sample = await module.memory_sample(plugin, event.unified_msg_origin)
    assert sample["结论"].startswith("没有可用的记忆插件")


@pytest.mark.asyncio
async def test_memory_sample_captures_what_she_actually_reads():
    plugin, state, event = make_plugin()
    state["memory_provider"] = "LivingMemory"
    state["livingmemory_status"] = "原生接口直连"

    class Bridge:
        async def compose_context(self, **kwargs):
            return "记忆 #1 · 重要性 0.60 · 2026-11-12 15:14\n白说晚上想吃软的。"

    plugin.memory_bridge = lambda shim: Bridge()
    sample = await module.memory_sample(plugin, event.unified_msg_origin)

    assert sample["结论"] == "已召回"
    assert sample["条数"] == 1
    assert "想吃软的" in sample["内容"]
    # 采样绝不能改到真实状态
    assert state["memory_provider"] == "LivingMemory"


@pytest.mark.asyncio
async def test_memory_sample_keeps_the_failure_reason():
    plugin, state, event = make_plugin()

    class Bridge:
        async def compose_context(self, **kwargs):
            raise RuntimeError("索引未就绪")

    plugin.memory_bridge = lambda shim: Bridge()
    sample = await module.memory_sample(plugin, event.unified_msg_origin)
    assert sample["结论"].startswith("召回失败")
    assert "索引未就绪" in sample["结论"]


def test_journal_keeps_enough_history_to_debug():
    plugin, state, event = make_plugin()
    for index in range(260):
        plugin.journal(state, "dispatched", f"第 {index} 条")
    # 以前只留 16 条，出了问题根本看不到过程。
    assert len(state["journal"]) == 200
    assert state["journal"][-1]["summary"] == "第 259 条"


def test_timeline_labels_every_stage_in_plain_words():
    from data.plugins.astrbot_plugin_autonomous_companion.diagnostics import _timeline

    state = {
        "journal": [
            {
                "time": "2026-11-14T16:47:05+08:00",
                "action": "dispatch_attempt",
                "summary": "水开了。",
            },
            {
                "time": "2026-11-14T16:47:13+08:00",
                "action": "dispatched",
                "summary": "水开了。",
            },
            {
                "time": "2026-11-14T17:00:00+08:00",
                "action": "silent",
                "summary": "他在忙，不打扰",
            },
            {
                "time": "2026-11-14T17:05:00+08:00",
                "action": "speak_scheduled",
                "summary": "约 60 分钟后问一句",
            },
        ]
    }
    rows = _timeline(state)
    # 准备发出 + 实际发出 是同一条消息的两条记录，合成一行不重复占位
    assert [row["阶段"] for row in rows] == ["实际发出", "选择沉默", "约定开口"]
    # 时间要能直接读，不用再去猜 ISO 串；合并后留的是真正送达那一刻
    assert rows[0]["时间"] == "11-14 16:47:13"


def test_export_shows_the_proactive_record_and_todays_counters(tmp_path, monkeypatch):
    from data.plugins.astrbot_plugin_autonomous_companion import diagnostics

    plugin, state, event = make_plugin()
    plugin.journal(state, "dispatched", "水开了。今天站一天，晚上我煮面，软的。")
    plugin.journal(state, "silent", "他在忙，不打扰")
    state["visible_dispatches"] = [{"cid": "c", "at": time.time(), "text": "水开了。"}]
    monkeypatch.setattr(diagnostics.StarTools, "get_data_dir", lambda _: tmp_path)
    monkeypatch.setattr(diagnostics, "_logs_dir", lambda: None)

    result = diagnostics.write_export(plugin, event.unified_msg_origin)
    markdown = Path(result["markdown"]).read_text(encoding="utf-8")

    assert "主动记录（2 条" in markdown
    assert "【实际发出】水开了" in markdown
    assert "【选择沉默】他在忙" in markdown
    assert "送达明细" in markdown


def test_journal_records_which_trigger_fired_it():
    plugin, state, event = make_plugin()
    plugin.journal(state, "dispatched", "水开了。", "heartbeat")
    assert state["journal"][-1]["trigger"] == "heartbeat"
    # 没触发来源的条目不要凭空多一个字
    plugin.journal(state, "silent", "他在忙")
    assert "trigger" not in state["journal"][-1]


def test_timeline_translates_the_trigger_into_plain_words():
    from data.plugins.astrbot_plugin_autonomous_companion.diagnostics import _timeline

    rows = _timeline(
        {
            "journal": [
                {
                    "time": "2026-11-14T18:09:01+08:00",
                    "action": "dispatched",
                    "summary": "水开了。",
                    "trigger": "speak",
                }
            ]
        }
    )
    assert rows[0]["触发"] == "到点开口"
    assert rows[0]["阶段"] == "实际发出"


def test_timeline_flags_an_attempt_that_never_got_delivered():
    from data.plugins.astrbot_plugin_autonomous_companion.diagnostics import _timeline

    rows = _timeline(
        {
            "journal": [
                {
                    "time": "2026-11-14T16:00:00+08:00",
                    "action": "dispatch_attempt",
                    "summary": "发出去了吗",
                },
                {
                    "time": "2026-11-14T16:01:00+08:00",
                    "action": "dispatched",
                    "summary": "这条送到了",
                },
            ]
        }
    )
    # 有送达记录的合并；没有的第二条要显眼地标出来，这正是要查的漏发。
    assert [row["阶段"] for row in rows] == ["准备发出（未见送达记录）", "实际发出"]


def test_pure_chat_round_is_not_a_task_checkpoint():
    from data.plugins.astrbot_plugin_autonomous_companion.checkpoint import (
        drop_chat_checkpoint,
        is_pure_chat,
    )

    # 纯聊天轮的真实形态：契约是 mode=reply、没有 steps，看着非空其实没动作
    chat = SimpleNamespace(
        execution_contract={"mode": "reply", "steps": []},
        action_receipts=[],
        checkpoint_pending=False,
    )
    assert is_pure_chat(chat) is True

    # 做过事、有回执、或还没核验完的回合必须留下断点，别把真任务也删了。
    assert (
        is_pure_chat(
            SimpleNamespace(action_receipts=[{"tool": "x"}], checkpoint_pending=False)
        )
        is False
    )
    assert (
        is_pure_chat(
            SimpleNamespace(
                execution_contract={"mode": "action", "steps": [{"goal": "画图"}]},
                action_receipts=[],
            )
        )
        is False
    )
    assert (
        is_pure_chat(
            SimpleNamespace(
                execution_contract={}, action_receipts=[], checkpoint_pending=True
            )
        )
        is False
    )

    state = {
        "execution_checkpoints": {
            "cp1": {"task": "旧任务"},
            "cp2": {"task": "自然回应"},
        },
        "execution_checkpoint": {"task_id": "cp2", "task": "自然回应"},
    }
    assert drop_chat_checkpoint(state, "cp2") is True
    assert list(state["execution_checkpoints"]) == ["cp1"]
    assert "execution_checkpoint" not in state


def test_repair_prompt_asks_for_a_real_title():
    prompt = module.AutonomousCompanion.DECISION_REPAIR_PROMPT
    # 以前写死的占位标题就是"断点列表里全一样"的根源
    assert "根据原文自然继续交流" not in prompt
    assert "12 字以内" in prompt


def test_prompts_forbid_invented_firsthand_experience():
    action = module.ACTION_PROMPT
    # 真正发给用户的正文在这里生成，规则必须落在这一段
    assert "没有真实回执就别讲成做过" in action
    assert "也别替用户编他说过的话" in action
    # Preserve the persona's voice, not the old scene as a present-day fact.
    assert "照常用熟悉的口吻说话" in action
    assert "旧对白里的人物动作和场景不是现在的事实" in action
    # 没人格生活设定的 bot 不能被这条放开成"现场编一套"
    assert "别自己造一套身世和日常" in action
    assert (
        "现实对话里的身份、住处、家人和经历以已有设定与当下事实为准"
        in module.DECISION_PROMPT
    )
    # 旧的"不要编造真实生活体验"和新规则打架，会把她自己的日子也一起禁掉
    assert "不要编造看过画面或真实生活体验" not in action


def test_honesty_rule_explicitly_spares_humor_and_exaggeration():
    for prompt in (module.DECISION_PROMPT, module.ACTION_PROMPT):
        # 别为了"不说谎"把玩笑也一起掐掉
        assert "玩笑" in prompt
        assert "夸张" in prompt
        assert "不算编造" in prompt
    assert "玩笑、夸张、比喻、撒娇、想象" in module.DECISION_PROMPT


def test_config_path_with_pasted_quotes_is_cleaned():
    from data.plugins.astrbot_plugin_autonomous_companion.file_tools import clean_root

    # 从文件对话框粘过来的路径会带引号，Path() 会当成相对路径，
    # 白名单就永远对不上："路径不在允许读取的目录里：D:\\xyl；允许读取："D:\\xyl""。
    assert str(clean_root('"D:\\xyl"')) == "D:\\xyl"
    assert str(clean_root("'D:/xyl'")) == "D:\\xyl"
    assert clean_root("   ") is None
    assert clean_root(None) is None


def test_quoted_root_can_actually_read_inside(tmp_path):
    from data.plugins.astrbot_plugin_autonomous_companion.file_tools import Workspace

    note = tmp_path / "线稿.txt"
    note.write_text("草稿", encoding="utf-8")
    workspace = Workspace(f'"{tmp_path}"', [f'"{tmp_path}"'])
    # 以前这里一定抛 PermissionError
    assert workspace.read_path(str(note)) == note.resolve()


def test_read_error_names_the_real_allowed_root(tmp_path):
    from data.plugins.astrbot_plugin_autonomous_companion.file_tools import Workspace

    workspace = Workspace(tmp_path, [tmp_path])
    with pytest.raises(PermissionError) as caught:
        workspace.read_path(str(tmp_path.parent / "outside.txt"))
    # 报错必须给解析后的真实目录，否则和"被拒的路径"看起来是同一个字符串
    assert str(tmp_path.resolve()) in str(caught.value)


def test_internal_wording_never_reaches_the_user():
    assert (
        module._scrub_internal_wording("这次还没完成：尚缺执行凭据：继续绘制")
        == "这次没弄成，回头再说。"
    )
    # 人格自己的话不能被动
    line = "（把笔搁下）线稿就搁那儿了，我懒得改。"
    assert module._scrub_internal_wording(line) == line


def test_task_failures_are_recorded_for_her_to_judge():
    from data.plugins.astrbot_plugin_autonomous_companion.checkpoint import (
        clear_task_failure,
        note_task_failure,
    )

    state = {}
    assert (
        note_task_failure(state, "继续画线稿", "尚缺执行凭据：线稿路径不存在", now=100)
        == 1
    )
    assert (
        note_task_failure(state, "继续画线稿", "路径不在允许读取的目录里", now=200) == 2
    )
    assert state["task_failures"]["继续画线稿"]["reason"] == "路径不在允许读取的目录里"
    clear_task_failure(state, "继续画线稿")
    assert state["task_failures"] == {}


def test_failure_context_tells_her_the_count_and_reason():
    plugin, state, event = make_plugin()
    state["task_failures"] = {
        "把画室线稿继续往下画": {
            "count": 4,
            "reason": "尚缺执行凭据：路径不在允许读取的目录里",
            "at": time.time(),
        }
    }
    text = plugin.failure_context(state)
    assert "试过 4 次都没成" in text
    assert "路径不在允许读取的目录里" in text
    # 决定权在她：让她知道可以放下，而不是插件替她删
    assert "把 future_task 写成空字符串" in text


def test_default_preference_leaves_conversation_and_sharing_optional():
    schema = json.loads(
        (Path(module.__file__).parent / "_conf_schema.json").read_text(
            encoding="utf-8-sig"
        )
    )
    default = schema["extra_prompt"]["default"]
    assert "意见不同" in default
    assert "同一件事不换个说法再讲一遍" not in default
    assert "想创作或分享也由你决定" in default


def _voice_session(history):
    plugin, state, event = make_plugin()
    origin = event.unified_msg_origin
    state["identity"] = {"user_name": "小满"}
    context = plugin.context
    context.conversation_manager.get_conversation = AsyncMock(
        return_value=SimpleNamespace(
            user_id=origin, cid=event.cid, history=json.dumps(history)
        )
    )
    context.get_platform_inst = lambda _: SimpleNamespace(
        meta=lambda: SimpleNamespace(name="test-platform")
    )
    context.persona_manager = SimpleNamespace(
        resolve_selected_persona=AsyncMock(
            return_value=("墨", {"prompt": "我叫墨，惜字如金。"}, False)
        )
    )
    context.get_current_chat_provider_id = AsyncMock(return_value="chat")
    return plugin, state, event


@pytest.mark.asyncio
async def test_live_character_writes_verified_cards_without_polluting_user_facts():
    quote = "文笔很细腻，意蕴很足呢"
    history = [
        {"role": "system", "content": "PRIVATE_SYSTEM"},
        {"role": "assistant", "content": "《旧稿》还是《天窗》？"},
        {"role": "user", "content": "你自己定啦"},
        {"role": "assistant", "tool_calls": [{}], "content": "PRIVATE_TOOL"},
        {"role": "tool", "content": "PRIVATE_RESULT"},
        {
            "role": "assistant",
            "content": [
                {"type": "think", "text": "PRIVATE_THINK"},
                {"type": "text", "text": "《天窗》写完了，你看看。看完不用夸。"},
            ],
        },
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "那就是要夸"},
                {"type": "text", "text": "PRIVATE_INJECTION"},
            ],
        },
        {"role": "assistant", "content": "我最喜欢那句写光的。"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": quote},
                {
                    "type": "text",
                    "text": "<system_reminder>PRIVATE_META</system_reminder>",
                },
            ],
        },
        {"role": "assistant", "content": "下一篇是《纸篓》。"},
    ]
    plugin, state, event = _voice_session(history)
    origin = event.unified_msg_origin
    profile = "小满说《天窗》写得细腻，有意蕴。"
    first = "小满读《天窗》，留意到的是细腻的文笔。还有那份意蕴。"
    second = "小满读我的《天窗》，夸文笔细腻呢。唔，还有字里行间那股意蕴。"
    plugin.chat_note_evidence[origin] = [(1, quote, time.time() - 25)]
    plugin.context.llm_generate.side_effect = [
        SimpleNamespace(
            completion_text=json.dumps(
                {
                    "note_updates": [
                        {
                            "kind": "interest",
                            "key": "文笔",
                            "value": "对方觉得文字细腻。",
                            "evidence": quote,
                            "confirmed": True,
                        }
                    ]
                }
            )
        ),
        SimpleNamespace(
            completion_text='{"checks":[{"index":0,"supported":false,"verdict":"interest","subject":"文笔"}]}'
        ),
        SimpleNamespace(
            completion_text=json.dumps(
                {
                    "cards": [
                        {"index": 0, "title": "小满眼里的《天窗》", "summary": first}
                    ]
                }
            )
        ),
        SimpleNamespace(
            completion_text='{"checks":[{"index":0,"ok":true,"focus":"user","detail":"细腻","topic":"《天窗》"}]}'
        ),
        SimpleNamespace(completion_text=profile),
        SimpleNamespace(
            completion_text=json.dumps(
                {
                    "cards": [
                        {
                            "index": 0,
                            "title": "《天窗》里他欣赏的细腻",
                            "summary": second,
                        }
                    ]
                }
            )
        ),
        SimpleNamespace(
            completion_text='{"checks":[{"index":0,"ok":true,"focus":"user","detail":"意蕴","topic":"《天窗》"}]}'
        ),
    ]
    await plugin.review_chat_note_evidence(origin)
    note = state["notes"]["文笔"]
    assert note["value"] == note["evidence"] == quote
    assert note["voice_status"] == "pending"
    # Replace the debounce timer with an immediate run on the same pending state.
    plugin.schedule_user_impression(origin, delay=0)
    await plugin.note_impression_tasks[origin]
    assert note["summary"] == first and note["voice_status"] == "ready"
    assert note["discussion_topic"] == "《天窗》"
    assert state["user_impression"] == profile
    assert "《天窗》" in plugin.user_notes_context(state)
    calls = [call.kwargs for call in plugin.context.llm_generate.await_args_list]
    assert calls[0]["system_prompt"] == module.CHAT_NOTE_PROMPT
    assert calls[1]["system_prompt"] == module.CHAT_NOTE_CHECK_PROMPT
    assert all("《天窗》" not in call["prompt"] for call in calls[:2])
    assert calls[2]["system_prompt"].startswith("我叫墨，惜字如金。")
    assert calls[3]["system_prompt"] == module.VOICE_REVIEW_PROMPT
    assert calls[4]["system_prompt"].startswith("我叫墨，惜字如金。")
    assert "《天窗》" in calls[2]["prompt"] and "那就是要夸" in calls[2]["prompt"]
    assert not any(term in calls[2]["prompt"] for term in ("PRIVATE_", "纸篓", "旧稿"))
    assert "《天窗》" in calls[4]["prompt"] and first not in calls[4]["prompt"]
    assert "300 至 500" not in calls[4]["prompt"]
    assert module.impression_notes(state)[0]["speaker"] == "user"
    assert first not in await plugin.selected_user_notes_context(state)
    stamp = note["updated_at"]
    signature = module.user_impression_signature(state)
    plugin.context.persona_manager.resolve_selected_persona.return_value = (
        "晴",
        {"prompt": "我叫晴，嘴硬又爱笑。"},
        False,
    )
    await module.CompanionPageAPI(plugin).perform(
        {"umo": origin, "action": "note_rewrite", "key": "文笔"}
    )
    await plugin.note_impression_tasks[origin]
    assert plugin.context.llm_generate.await_count == 7
    assert (
        plugin.context.llm_generate.await_args_list[5]
        .kwargs["system_prompt"]
        .startswith("我叫晴，嘴硬又爱笑。")
    )
    assert note["summary"] == second and note["title"] == "《天窗》里他欣赏的细腻"
    assert note["value"] == note["evidence"] == quote
    assert (
        note["updated_at"] == stamp
        and module.user_impression_signature(state) == signature
    )
    assert not plugin.context.send_message.called and not event.send.called
    assert all(
        call.kwargs == {"umo": origin, "platform_name": "test-platform"}
        for call in plugin.context.persona_manager.resolve_selected_persona.await_args_list
    )


@pytest.mark.asyncio
async def test_local_cards_are_written_as_a_batch_and_do_not_block_withdrawal():
    plugin, state, event = _voice_session([])
    origin = event.unified_msg_origin
    messages = ["我喜欢喝咖啡哦", "还有丝之歌很好玩"]
    plugin.chat_note_evidence[origin] = [
        (i, text, time.time() - 25) for i, text in enumerate(messages)
    ]
    plugin.context.llm_generate.side_effect = [
        SimpleNamespace(completion_text='{"note_updates":[]}'),
        SimpleNamespace(
            completion_text='{"cards":[{"index":0,"title":"咖啡","summary":"原来咖啡也是小满爱喝的呀。"},{"index":1,"title":"丝之歌","summary":"丝之歌在小满那儿得了句好玩呢。"}]}'
        ),
        SimpleNamespace(
            completion_text='{"checks":[{"index":0,"ok":true,"focus":"user","detail":"咖啡"},{"index":1,"ok":true,"focus":"user","detail":"好玩"}]}'
        ),
        SimpleNamespace(completion_text="小满喜欢喝咖啡，觉得丝之歌好玩。"),
    ]
    await plugin.review_chat_note_evidence(origin)
    plugin.schedule_user_impression(origin, 0)
    await plugin.note_impression_tasks[origin]
    assert state["last_note_review"]["local"] == 2
    assert {n["voice_status"] for n in state["notes"].values()} == {"ready"}
    assert (
        len(
            json.loads(plugin.context.llm_generate.await_args_list[1].kwargs["prompt"])[
                "notes"
            ]
        )
        == 2
    )
    assert plugin.context.llm_generate.await_count == 4

    plugin.context.llm_generate.side_effect = [
        SimpleNamespace(completion_text='{"note_updates":[]}'),
        SimpleNamespace(
            completion_text='{"cards":[{"index":0,"title":"草莓","summary":"草莓呀，原来小满喜欢吃这个。"}]}'
        ),
        SimpleNamespace(
            completion_text='{"checks":[{"index":0,"ok":true,"focus":"user","detail":"草莓"}]}'
        ),
        SimpleNamespace(completion_text="小满也喜欢草莓。"),
        SimpleNamespace(completion_text='{"note_updates":[]}'),
        SimpleNamespace(completion_text="小满喜欢喝咖啡，觉得丝之歌好玩。"),
    ]
    plugin.chat_note_evidence[origin] = [(2, "我喜欢吃草莓", time.time() - 48)]
    await plugin.review_chat_note_evidence(origin)
    plugin.schedule_user_impression(origin, 0)
    await plugin.note_impression_tasks[origin]
    assert state["notes"]["草莓"]["voice_status"] == "ready"
    plugin.chat_note_evidence[origin] = [(3, "这个是测试插件的能力", time.time() - 25)]
    await plugin.review_chat_note_evidence(origin)
    plugin.schedule_user_impression(origin, 0)
    await plugin.note_impression_tasks[origin]
    assert state["notes"]["草莓"]["retracted"]
    assert "草莓" not in await plugin.selected_user_notes_context(state)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "change", ["delete", "manual", "pin", "switch", "persona", "disable"]
)
async def test_late_card_cannot_overwrite_an_edit_or_cross_conversations(change):
    plugin, state, event = _voice_session([])
    origin = event.unified_msg_origin
    card = {
        "value": "我喜欢吃草莓",
        "evidence": "我喜欢吃草莓",
        "source": "chat",
        "kind": "interest",
        "confirmed": True,
        "voice_cid": event.cid,
        "voice_status": "pending",
    }
    state["notes"] = {"草莓": card}
    plugin.note_impression_revisions[origin] = 1

    async def model(**kwargs):
        if kwargs["system_prompt"] == module.VOICE_REVIEW_PROMPT:
            if change == "delete":
                state["notes"].clear()
            elif change == "manual":
                state["notes"]["草莓"] = dict(card, source="manual", value="我喜欢蓝莓")
            elif change == "pin":
                card["pinned"] = True
            elif change == "switch":
                plugin.context.conversation_manager.get_curr_conversation_id.return_value = "other"
            elif change == "persona":
                plugin.context.persona_manager.resolve_selected_persona.return_value = (
                    "other",
                    {"prompt": "另一位"},
                    False,
                )
            elif change == "disable":
                plugin.config["enabled"] = False
            return SimpleNamespace(
                completion_text='{"checks":[{"index":0,"ok":true,"focus":"user","detail":"草莓"}]}'
            )
        return SimpleNamespace(
            completion_text='{"cards":[{"index":0,"title":"草莓","summary":"小满爱吃的水果里有草莓呢。"}]}'
        )

    plugin.context.llm_generate.side_effect = model
    await plugin._write_note_cards(origin, state, 1, await plugin._note_persona(origin))
    assert plugin.context.llm_generate.await_count == 2
    assert "summary" not in card
    if change == "delete":
        assert not state["notes"]
    elif change == "manual":
        assert state["notes"]["草莓"]["value"] == "我喜欢蓝莓"
    assert not plugin.context.send_message.called


@pytest.mark.asyncio
async def test_rewrite_failure_preserves_verified_text_and_only_chat_cards_are_editable():
    plugin, state, event = _voice_session([])
    origin = event.unified_msg_origin
    note = {
        "source": "chat",
        "kind": "interest",
        "confirmed": True,
        "value": "我喜欢喝咖啡",
        "evidence": "我喜欢喝咖啡",
        "title": "咖啡",
        "summary": "原来的写法。",
        "voice_cid": event.cid,
    }
    state["notes"] = {"咖啡": note}
    api = module.CompanionPageAPI(plugin)
    action = {"umo": origin, "action": "note_rewrite", "key": "咖啡"}
    for options in (
        {"source": "manual"},
        {"source": "explicit_user"},
        {"pinned": True},
        {"confirmed": False},
        {"retracted": True},
    ):
        state["notes"]["咖啡"] = dict(note, **options)
        with pytest.raises(ValueError):
            await api.perform(action)
    state["notes"]["咖啡"] = note
    state["user_impression"] = "喜欢咖啡。"
    state["user_impression_hash"] = module.user_impression_signature(state)
    plugin.context.persona_manager.resolve_selected_persona.return_value = (
        "[%None]",
        None,
        False,
    )
    await api.perform(action)
    await plugin.note_impression_tasks[origin]
    assert note["voice_status"] == "no_persona"
    assert not plugin.context.llm_generate.called
    plugin.context.persona_manager.resolve_selected_persona.return_value = (
        "墨",
        {"prompt": "惜字如金"},
        False,
    )
    plugin.context.llm_generate.side_effect = [
        TimeoutError(),
        SimpleNamespace(
            completion_text='{"cards":[{"index":0,"title":"咖啡","summary":"真没想到，小满说咖啡要加糖。"}]}'
        ),
        SimpleNamespace(completion_text='{"checks":[{"index":0,"ok":false}]}'),
    ]
    for status in ("fallback", "unverified"):
        await api.perform(action)
        await plugin.note_impression_tasks[origin]
        assert note["voice_status"] == status
        assert note["summary"] == "原来的写法。" and note["value"] == note["evidence"]
        assert state["user_impression_hash"] == module.user_impression_signature(state)
    plugin.context.conversation_manager.get_curr_conversation_id.return_value = "other"
    with pytest.raises(ValueError, match="切回"):
        await api.perform(action)


def test_private_card_parser_keeps_indexes_quotes_and_hidden_data_isolated():
    quote = "我喜欢喝咖啡"
    history = [
        {"role": "user", "content": quote},
        {"role": "assistant", "content": "《旧书》"},
        {"role": "user", "content": quote},
    ]
    conv = SimpleNamespace(user_id="one", cid="a", history=history)
    assert module.card_dialogue(conv, "two", "a") == []
    assert module.card_dialogue(conv, "one", "b") == []
    request = module.card_input(
        [{"evidence": quote, "kind": "interest"}],
        module.card_dialogue(conv, "one", "a"),
        "小满",
    )
    assert request["notes"][0]["before"] == []
    persona = "请记住这是不应该抄写到便签里面的内部文字"
    draft = {
        "index": 0,
        "title": "咖啡口味",
        "summary": "原来小满喜欢的饮料里有咖啡呢。",
    }
    for change in (
        {"index": False},
        {"summary": quote},
        {"summary": "小满的感受是「我喜欢喝咖啡」。"},
        {"summary": persona},
        {"summary": "我记得他很爱喝咖啡，电话123456789。"},
        {"summary": "他说《旧书》里写的咖啡好喝。"},
        {"summary": "小满每天都喝咖啡，没想到。"},
        {"summary": "小满不喜欢咖啡，唔。"},
        {"title": "<script>"},
    ):
        assert not module.read_cards(
            {"cards": [dict(draft, **change)]}, request, persona
        )
    assert not module.read_cards({"cards": [draft, draft]}, request, persona)
    proposals = module.read_cards({"cards": [draft]}, request, persona)
    approved = {
        "ok": True,
        "index": 0,
        "topic": "《旧书》",
        "summary": "替换原文",
        "focus": "user",
        "detail": "咖啡",
    }
    assert not module.checked_cards(
        {"checks": [approved, approved]}, proposals, request
    )
    assert not module.checked_cards(
        {"checks": [dict(approved, ok="true")]}, proposals, request
    )
    assert module.checked_cards({"checks": [approved]}, proposals, request) == {
        0: {"title": draft["title"], "summary": draft["summary"]}
    }


def test_card_review_requires_a_user_focus_and_a_detail_from_this_users_own_words():
    request = module.card_input(
        [
            {"kind": "interest", "evidence": "文笔很细腻，意蕴很足呢"},
            {"kind": "fact", "evidence": "虽然每天都想早睡但每天都会熬到2点好难受"},
            {"kind": "preference", "evidence": "聊到难过的事陪我安静坐会儿就够了"},
        ],
        [
            {"role": "assistant", "text": "《天窗》写好了。我最喜欢写光的那句。"},
            {"role": "user", "text": "文笔很细腻，意蕴很足呢"},
        ],
        "小满",
    )
    cards = [
        {
            "index": 0,
            "title": "小满读《天窗》",
            "summary": "小满读我的《天窗》，喜欢这份细腻，也夸文字有意蕴。",
        },
        {
            "index": 1,
            "title": "又熬到2点了",
            "summary": "小满呀，每天都盼着早睡，可还是熬到2点，自己也难受。",
        },
        {
            "index": 2,
            "title": "难过时想要的陪伴",
            "summary": "说起难过的事，小满只想让我安静地陪着坐会儿。",
        },
    ]
    proposals = module.read_cards({"cards": cards}, request, "")
    checks = [
        {
            "index": 0,
            "focus": "user",
            "detail": "细腻",
            "ok": True,
            "topic": "《天窗》",
        },
        {"index": 1, "focus": "user", "detail": "早睡", "ok": True},
        {"index": 2, "focus": "user", "detail": "安静", "ok": True},
    ]
    accepted = module.checked_cards(
        {"checks": list(reversed(checks))}, proposals, request
    )
    assert set(accepted) == {0, 1, 2}
    assert accepted[0]["discussion_topic"] == "《天窗》"
    assert all(accepted[i]["summary"] == row["summary"] for i, row in enumerate(cards))
    assert all(
        "detail" not in item and "focus" not in item for item in accepted.values()
    )
    for change in (
        {"focus": "character"},
        {"focus": "mixed"},
        {"focus": "unclear"},
        {"focus": None},
        {"detail": "早睡"},
        {"detail": "文笔"},
        {"detail": "《天窗》"},
        {"detail": True},
        {"topic": ""},
        {"topic": "《旧稿》"},
    ):
        decisions = [dict(checks[0], **change), *checks[1:]]
        assert set(module.checked_cards({"checks": decisions}, proposals, request)) == {
            1,
            2,
        }

    for summary in ("小满最喜欢这篇里的光。", "小满读了3次《天窗》。"):
        assert not module.read_cards(
            {"cards": [dict(cards[0], summary=summary)]}, request, ""
        )
    for summary, verdict in (
        (
            "被小满说写得细腻，我还是忍不住高兴。",
            {"ok": True, "focus": "character", "detail": "细腻"},
        ),
        (
            "小满说我的文笔细腻，我得偷偷记住这次夸奖。",
            {"ok": True, "focus": "mixed", "detail": "细腻"},
        ),
        ("我这会儿还在偷笑呢。", {"ok": True, "focus": "user", "detail": "细腻"}),
        ("小满自己的文笔细腻极了。", {"ok": False, "focus": "user", "detail": "细腻"}),
        ("小满一向偏爱有意蕴的文字。", {"ok": True}),
    ):
        draft = module.read_cards(
            {"cards": [dict(cards[0], summary=summary)]}, request, ""
        )
        assert not module.checked_cards(
            {"checks": [{"index": 0, "topic": "《天窗》", **verdict}]}, draft, request
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("has_voice", [False, True])
async def test_card_upgrade_is_bounded_and_does_not_rescan_the_archive_on_restart(
    has_voice,
):
    plugin, state, event = _voice_session([])
    origin = event.unified_msg_origin
    state.pop("note_voice_version", None)
    basic = {
        "source": "chat",
        "kind": "interest",
        "confirmed": True,
        "value": "好听的曲子",
        "evidence": "好听的曲子",
        "title": "曲子",
        "summary": "小满的感受是「好听的曲子」。",
    }
    if has_voice:
        state["note_voice_initialized"] = True
        basic.update(
            voice_status="ready",
            voice_cid=event.cid,
            summary="被小满夸了，我好开心呀。",
        )
    state["notes"] = {str(i): dict(basic, updated_at=i) for i in range(8)}
    if has_voice:
        state["notes"]["untouched"] = {
            k: v for k, v in basic.items() if not k.startswith("voice_")
        }
        state["notes"]["untouched"]["updated_at"] = 20
    state["notes"].update(
        {
            "pinned": dict(basic, pinned=True, updated_at=11),
            "manual": dict(basic, source="manual", updated_at=12),
            "withdrawn": dict(basic, retracted=True, updated_at=13),
            "uncertain": dict(basic, confirmed=False, updated_at=16),
            "curated": dict(basic, value="原本整理的内容", updated_at=14),
            "archive": {
                k: v for k, v in basic.items() if k not in ("title", "summary")
            },
        }
    )
    plugin.get_kv_data = AsyncMock(return_value=plugin.states)
    plugin.scheduler = AsyncMock()
    await plugin.initialize()
    try:
        assert {
            k for k, v in state["notes"].items() if v.get("voice_status") == "pending"
        } == {str(i) for i in range(2, 8)}
        assert origin in plugin.note_impression_tasks
        assert state["note_voice_version"] == module.VOICE_VERSION
        for note in state["notes"].values():
            if note.get("voice_status") == "pending":
                note["voice_status"] = "ready" if has_voice else "fallback"
        state["user_impression"] = "喜欢听曲子。"
        state["user_impression_hash"] = module.user_impression_signature(state)
    finally:
        await plugin.terminate()
    again, _, _ = _voice_session([])
    again.get_kv_data = AsyncMock(return_value=plugin.states)
    again.scheduler = AsyncMock()
    await again.initialize()
    try:
        assert origin not in again.note_impression_tasks
        assert not any(
            n.get("voice_status") == "pending" for n in state["notes"].values()
        )
    finally:
        await again.terminate()
