import importlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from data.plugins.astrbot_plugin_autonomous_companion import companion_library
from data.plugins.astrbot_plugin_autonomous_companion.library import read_library_text


class SourceAPI:
    def __init__(self, works):
        self.works = works
        self.calls = []

    async def export_text_work_library(self, event, *, work_ids=None):
        self.calls.append(work_ids)
        rows = self.works
        if work_ids is not None:
            rows = [row for row in rows if row["id"] in work_ids]
        return {
            "available": True,
            "count": len(rows),
            "works": [dict(row) for row in rows],
        }


def make_owner(works):
    api = SourceAPI(works)
    meta = SimpleNamespace(
        activated=True,
        root_dir_name="astrbot_plugin_private_companion",
        name="PrivateCompanion",
        star_cls=SimpleNamespace(extension_api=api),
    )
    state = {"work_library": [], "library_removed": {}}
    owner = SimpleNamespace(
        config={"companion_integration": True},
        context=SimpleNamespace(get_all_stars=lambda: [meta]),
        states={"qq:FriendMessage:42": state},
        new_state=lambda: {"work_library": []},
        running={},
        chat_tasks={},
        save=AsyncMock(),
    )
    return owner, state, api


@pytest.fixture
def import_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(companion_library.StarTools, "get_data_dir", lambda _: tmp_path)
    monkeypatch.setattr(companion_library, "_event_for", lambda *args: object())
    return tmp_path


@pytest.mark.asyncio
async def test_import_copies_verified_text_and_repeat_is_skipped(import_setup):
    owner, state, api = make_owner([
        {"id": "source-1", "title": "一封信", "status": "finished",
         "revision": 2, "version_id": "version-2", "content": "正文第一行\n正文第二行"}
    ])

    receipt = await companion_library.import_companion_works(
        owner, "qq:FriendMessage:42", ["source-1"]
    )
    assert receipt["imported"] == 1
    assert receipt["skipped"] == 0
    item = state["work_library"][0]
    assert item["producer"] == "private_companion_import"
    assert item["source_work_id"] == "source-1"
    assert read_library_text(state, item["id"]).endswith("正文第一行\n正文第二行")
    assert item["path"].endswith(".txt")

    again = await companion_library.import_companion_works(
        owner, "qq:FriendMessage:42", ["source-1"]
    )
    assert again["imported"] == 0
    assert again["skipped"] == 1
    assert len(state["work_library"]) == 1
    assert api.calls == [None, ["source-1"], None, ["source-1"]]


@pytest.mark.asyncio
async def test_new_source_revision_imports_as_another_copy(import_setup):
    owner, state, api = make_owner([
        {"id": "source-1", "title": "一封信", "status": "finished",
         "revision": 1, "version_id": "version-1", "content": "旧正文"}
    ])
    await companion_library.import_companion_works(owner, "qq:FriendMessage:42", ["source-1"])
    api.works[0].update(revision=2, version_id="version-2", content="新正文")
    receipt = await companion_library.import_companion_works(
        owner, "qq:FriendMessage:42", ["source-1"]
    )
    assert receipt["imported"] == 1
    assert len(state["work_library"]) == 2


@pytest.mark.asyncio
async def test_import_rejects_a_version_changed_after_selection(import_setup):
    owner, state, _ = make_owner([
        {"id": "source-1", "title": "一封信", "status": "finished",
         "revision": 2, "version_id": "version-2", "content": "当前正文"}
    ])
    with pytest.raises(ValueError, match="刚有更新"):
        await companion_library.import_companion_works(
            owner, "qq:FriendMessage:42", ["source-1"],
            {"source-1": "version-1"},
        )
    assert state["work_library"] == []


@pytest.mark.asyncio
async def test_failed_multi_import_rolls_back_files_and_catalogue(import_setup):
    owner, state, _ = make_owner([
        {"id": "source-1", "title": "正常作品", "status": "finished",
         "revision": 1, "version_id": "version-1", "content": "有效正文"},
        {"id": "source-2", "title": "超长作品", "status": "finished",
         "revision": 1, "version_id": "version-2", "content": "字" * 200001},
    ])

    with pytest.raises(ValueError, match="超过 20 万字符"):
        await companion_library.import_companion_works(
            owner, "qq:FriendMessage:42", ["source-1", "source-2"]
        )
    assert state["work_library"] == []
    assert state.get("companion_imports", {}) == {}
    assert not list(import_setup.rglob("*.txt"))


@pytest.mark.asyncio
async def test_empty_source_and_duplicate_ids_are_rejected(import_setup):
    owner, _, _ = make_owner([])
    assert await companion_library.list_companion_works(owner, "qq:FriendMessage:42") == []
    with pytest.raises(ValueError, match="请选择 1～10"):
        await companion_library.import_companion_works(
            owner, "qq:FriendMessage:42", ["same", "same"]
        )


@pytest.mark.asyncio
async def test_private_companion_export_is_scoped_and_reads_selected_version(tmp_path, monkeypatch):
    source_root = Path(__file__).parents[4] / "data" / "plugins" / "astrbot_plugin_private_companion"
    monkeypatch.syspath_prepend(str(source_root))
    source_api = importlib.import_module("astrbot_host.integration_registry")
    content_library = importlib.import_module("companion_v2.conversation.content.library")

    database = tmp_path / "extensions" / "content" / "content_v2" / "works.sqlite3"
    database.parent.mkdir(parents=True)
    database.touch()
    context = SimpleNamespace(scope=SimpleNamespace(
        kind=SimpleNamespace(value="private"), native_scope_id="42",
        platform="qq", account_id="bot",
    ))
    application = SimpleNamespace(
        state="running", runtime=SimpleNamespace(data_root=tmp_path), messages=object(),
    )
    api = object.__new__(source_api.UnifiedCompanionExtensionAPI)
    api.controller = SimpleNamespace(_terminated=False)
    api._mobile_together = SimpleNamespace(
        _target_context=lambda user_id: (None, application, context) if user_id == "42" else None
    )
    event = SimpleNamespace(
        source_id="astrbot_plugin_autonomous_companion",
        session=SimpleNamespace(platform_id="qq"),
        message_obj=SimpleNamespace(self_id="bot", sender=SimpleNamespace(user_id="42")),
        get_sender_id=lambda: "42",
    )
    monkeypatch.setattr(content_library, "catalogue", lambda *_args: [{
        "work_id": "work-1", "title": "短篇", "work_type": "短篇小说",
        "state": "writing", "candidate_version": "candidate-2",
        "head_version": "head-1", "revision": 2, "created_at": "now",
    }])
    monkeypatch.setattr(content_library, "manuscript", lambda *_args: {
        "chapters": [{"title": "第一章", "text": "正文"}]
    })

    listed = await api.export_text_work_library(event)
    imported = await api.export_text_work_library(event, work_ids=["work-1"])
    assert listed["available"] is True
    assert listed["works"][0]["work_type"] == "短篇小说"
    assert imported["works"][0]["content"] == "## 第一章\n\n正文"
    assert imported["works"][0]["version_id"] == "candidate-2"

    event.message_obj.self_id = "another-bot"
    rejected = await api.export_text_work_library(event)
    assert rejected["available"] is False
