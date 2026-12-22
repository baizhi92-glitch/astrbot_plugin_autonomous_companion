"""Import readable text works from the optional Private Companion bookshelf."""

import asyncio
import hashlib
import re
import uuid
from datetime import datetime
from pathlib import Path

from astrbot.api.star import StarTools
from astrbot.core.platform.agent_wakeup_event import AgentWakeupEvent
from astrbot.core.platform.message_session import MessageSession

from .library import read_library_text, register_local_work, text_content_hash

_SOURCE = "astrbot_plugin_autonomous_companion"
_MAX_IMPORTS = 10
_MAX_TEXT_CHARS = 200000


def _private_companion(owner):
    """Find only the activated source plugin selected for this session."""
    for meta in owner.context.get_all_stars():
        if (meta.activated and getattr(meta, "root_dir_name", "") ==
                "astrbot_plugin_private_companion"):
            return meta
    return None


def _event_for(owner, umo, state, meta):
    """Build the same exact private session envelope used by other page actions."""
    session = MessageSession.from_str(umo)
    platform = owner.context.get_platform_inst(session.platform_id)
    if platform is None:
        raise ValueError("对应平台未加载，无法确认作品所属对象")
    event = AgentWakeupEvent(
        context=owner.context,
        session=session,
        platform_meta=platform.meta(),
        prompt="从当前私聊可访问的陪伴作品库导入文本作品",
        source="plugin",
        source_id=_SOURCE,
    )
    event.platform = event.platform_meta
    identity = state.get("identity", {})
    event.message_obj.self_id = identity.get("bot_id") or platform.client_self_id
    event.message_obj.sender.user_id = identity.get("user_id") or session.session_id
    selected = owner.context.get_config(umo).get("plugin_set", ["*"])
    event.plugins_name = None if "*" in selected else selected
    if event.plugins_name is not None and meta.name not in event.plugins_name:
        raise ValueError("本会话未启用陪伴插件，无法导入")
    return event


async def list_companion_works(owner, umo):
    """List source metadata that the current private V2 relationship may read."""
    state = owner.states.setdefault(umo, owner.new_state())
    if not owner.config.get("companion_integration", True):
        raise ValueError("陪伴适配已关闭")
    meta = _private_companion(owner)
    if meta is None:
        raise ValueError("没有找到已启用的陪伴插件")
    reader = getattr(getattr(meta.star_cls, "extension_api", None),
                     "export_text_work_library", None)
    if not callable(reader):
        raise ValueError("陪伴插件读取接口不可用，请重载陪伴插件后重试")
    event = _event_for(owner, umo, state, meta)
    result = await asyncio.wait_for(reader(event), 20)
    if not isinstance(result, dict) or result.get("available") is not True:
        raise ValueError("当前私聊无法读取陪伴作品库")
    works = result.get("works")
    if not isinstance(works, list):
        raise ValueError("陪伴作品目录格式异常")
    safe = []
    for work in works:
        if not isinstance(work, dict):
            continue
        identifier, title = work.get("id"), work.get("title")
        if not isinstance(identifier, str) or not identifier or not isinstance(title, str):
            continue
        safe.append({
            "id": identifier[:512],
            "title": title[:200],
            "work_type": str(work.get("work_type", ""))[:80],
            "status": "drafting" if work.get("status") == "drafting" else "finished",
            "revision": work.get("revision", 0),
            "version_id": str(work.get("version_id", ""))[:512],
        })
    return safe


def _safe_filename(title, identifier):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", title).strip(" ._")[:72]
    return f"{stem or '作品'}-{identifier[:12]}-{uuid.uuid4().hex[:8]}.txt"


async def import_companion_works(owner, umo, identifiers, expected_versions=None):
    """Copy up to ten selected current revisions into this session's work folder.

    Repeated imports of an already imported source work and revision are skipped.
    Imported bodies are real, verified local text files so normal work reading,
    compilation and preview features can use them after the source is offline.
    """
    if (not isinstance(identifiers, list) or not identifiers
            or len(identifiers) > _MAX_IMPORTS
            or any(not isinstance(item, str) or not item or len(item) > 512
                   for item in identifiers)
            or len(set(identifiers)) != len(identifiers)):
        raise ValueError("请选择 1～10 份作品")
    if expected_versions is not None and (
        type(expected_versions) is not dict
        or set(expected_versions) != set(identifiers)
        or any(type(version) is not str or not version or len(version) > 512
               for version in expected_versions.values())
    ):
        raise ValueError("作品清单已变化，请刷新后重选")
    state = owner.states.setdefault(umo, owner.new_state())
    if umo in owner.running or umo in owner.chat_tasks:
        raise ValueError("正在执行或整理，请稍后导入")
    works = await list_companion_works(owner, umo)
    selected = {work["id"]: work for work in works}
    if any(identifier not in selected for identifier in identifiers):
        raise ValueError("有作品已不可读取或目录已变化，请刷新后重选")
    meta = _private_companion(owner)
    event = _event_for(owner, umo, state, meta)
    reader = meta.star_cls.extension_api.export_text_work_library
    exported = await asyncio.wait_for(reader(event, work_ids=identifiers), 30)
    if (not isinstance(exported, dict) or exported.get("available") is not True
            or not isinstance(exported.get("works"), list)):
        raise ValueError("作品正文读取失败，未导入任何作品")
    contents = {row.get("id"): row for row in exported["works"]
                if isinstance(row, dict) and isinstance(row.get("content"), str)}
    if any(identifier not in contents for identifier in identifiers):
        raise ValueError("有作品正文不可读取，未导入任何作品")
    if expected_versions is not None and any(
        contents[identifier].get("version_id") != expected_versions[identifier]
        for identifier in identifiers
    ):
        raise ValueError("所选作品刚有更新，请刷新列表后重选")

    imported = state.setdefault("companion_imports", {})
    scope = hashlib.sha256(umo.encode()).hexdigest()[:16]
    root = (Path(StarTools.get_data_dir("astrbot_plugin_autonomous_companion")).resolve()
            / "works" / scope / "imports")
    receipts = []
    created = []
    added_ids = []
    added_keys = []
    previous_status = state.get("companion_library_status")
    try:
        for identifier in identifiers:
            row = contents[identifier]
            source_revision = str(row.get("version_id") or row.get("revision") or "")
            key = hashlib.sha256((identifier + "\0" + source_revision).encode()).hexdigest()
            existing = imported.get(key)
            if isinstance(existing, dict):
                local = next((work for work in state.get("work_library", [])
                              if work.get("id") == existing.get("local_id")), None)
                if local and local.get("path") and Path(local["path"]).is_file():
                    receipts.append({"id": local["id"], "title": local["title"], "duplicate": True})
                    continue
            title = str(row.get("title") or "未命名作品").strip()[:200]
            content = row["content"]
            if not title or not content.strip() or len(content) > _MAX_TEXT_CHARS:
                raise ValueError("作品标题或正文为空，或正文超过 20 万字符")
            path = root / _safe_filename(title, identifier)
            full_text = title + "\n\n" + content

            def write_verified(target=path, text=full_text):
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.parent.resolve() != root:
                    raise ValueError("导入目录异常")
                with target.open("x", encoding="utf-8", newline="") as stream:
                    stream.write(text)
                if target.read_bytes() != text.encode("utf-8"):
                    raise OSError("导入文件校验失败")

            await asyncio.to_thread(write_verified)
            created.append(path)
            register_local_work(state, str(path.resolve()), "private_companion_import", title,
                                status=row.get("status", "finished"))
            local = next(work for work in state["work_library"]
                         if work.get("path") == str(path.resolve()))
            local["source_plugin"] = "astrbot_plugin_private_companion"
            local["source_work_id"] = identifier
            local["source_revision"] = source_revision
            local["source_work_type"] = str(row.get("work_type", ""))[:80]
            local["content_hash"] = text_content_hash(content, title)
            imported[key] = {"local_id": local["id"], "imported_at": datetime.now().timestamp()}
            added_ids.append(local["id"])
            added_keys.append(key)
            receipts.append({"id": local["id"], "title": title, "duplicate": False})
        state["companion_library_status"] = (
            f"已导入 {sum(not row['duplicate'] for row in receipts)} 份陪伴作品"
        )
        await owner.save()
    except Exception:
        for path in created:
            path.unlink(missing_ok=True)
        state["work_library"] = [work for work in state.get("work_library", [])
                                 if work.get("id") not in set(added_ids)]
        for key in added_keys:
            imported.pop(key, None)
        if previous_status is None:
            state.pop("companion_library_status", None)
        else:
            state["companion_library_status"] = previous_status
        raise
    return {"imported": sum(not row["duplicate"] for row in receipts),
            "skipped": sum(row["duplicate"] for row in receipts), "works": receipts}


async def sync_companion_library(owner, umo):
    """Keep the old sync action as a metadata-only availability check.

    The dashboard receives a count and status. Work bodies are copied only by
    the explicit import action above.
    """
    state = owner.states.setdefault(umo, owner.new_state())
    try:
        works = await list_companion_works(owner, umo)
    except Exception as exc:
        state["companion_library_status"] = str(exc)[:200]
        return 0
    state["companion_library_status"] = f"陪伴作品库有 {len(works)} 份可读文本，可手动导入"
    return len(works)
