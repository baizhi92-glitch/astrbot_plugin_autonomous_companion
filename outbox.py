"""Reference-based sharing and its transport outcome bookkeeping."""

import base64
import hashlib
import time
import uuid
from pathlib import Path

from astrbot.api.star import StarTools
from astrbot.core.message.components import File, Image
from astrbot.core.message.message_event_result import MessageChain

from .creative_artifacts import (
    CREATIVE_ARTIFACT_MAX_BYTES,
    CREATIVE_ARTIFACT_TOOL,
    resolve_creative_artifact_path,
)
from .library import normalized_work_body, read_library_image, read_library_text


def shared_finished_works(states, origin):
    """Yield visible, verified finished manuscripts and generated images.

    Args:
        states: Source catalogues indexed by conversation origin.
        origin: Recipient whose local entries take precedence.

    Yields:
        Pairs of source origin and original work row.
    """
    local_ids = {row["id"] for row in states.get(origin, {}).get("work_library", [])}
    root = Path(StarTools.get_data_dir("astrbot_plugin_autonomous_companion")).resolve()
    for source, state in states.items():
        if source == origin:
            continue
        archived = state.get("library_archived", {})
        removed = state.get("library_removed", {})
        for row in state.get("work_library", []):
            identifier = row["id"]
            if (
                identifier in local_ids
                or identifier in removed
                or "id:" + identifier in archived
                or "hash:" + (row.get("content_hash") or "") in archived
                or "inline_content" in row
            ):
                continue
            path = Path(row.get("path") or "")
            try:
                limit = 1024 * 1024
                if (
                    row.get("kind") == "image"
                    and row.get("producer") == "run_template"
                    and row.get("archive_status") == "saved"
                ):
                    if (
                        path.parent != root / "images"
                        or path.resolve() != path
                        or path.suffix.lower() not in {".png", ".jpg", ".webp", ".gif"}
                        or path.stem != row.get("content_hash")
                    ):
                        continue
                    limit = 20 * 1024 * 1024
                elif row.get("kind") == "text" and row.get("status") == "finished":
                    if (
                        row.get("producer") == CREATIVE_ARTIFACT_TOOL
                        and path.suffix.lower() == ".md"
                    ):
                        resolve_creative_artifact_path(path, source)
                    elif row.get("producer") in {
                        "autonomous_save_work",
                        "chapter_compilation",
                    }:
                        folder = (
                            root
                            / "works"
                            / hashlib.sha256(source.encode()).hexdigest()[:16]
                        )
                        if (
                            path.parent not in {folder, folder / "drafts"}
                            or path.resolve() != path
                            or path.suffix.lower() not in {".md", ".txt"}
                        ):
                            continue
                    else:
                        continue
                else:
                    continue
                if (
                    not path.is_file()
                    or path.stat().st_nlink > 1
                    or path.stat().st_size > limit
                ):
                    continue
            except (ValueError, OSError, RuntimeError):
                continue
            local_ids.add(identifier)
            yield source, row


def share_status(state, row, *, foreign=False):
    """Describe submission evidence for this recipient, never another one."""
    if state.get("dispatched_work_hashes", {}).get(row.get("content_hash")) == "sent":
        return "sent"
    receipt = state.get("work_shares", {}).get(row["id"])
    if receipt in {"sent", "uncertain", "sending"}:
        return receipt
    for item in reversed(state.get("outbox", [])):
        if item.get("work_id") == row["id"] and item.get("status") in {
            "sent",
            "uncertain",
            "sending",
            "pending",
        }:
            return item["status"]
    return "unknown" if foreign else row.get("shared", "unknown")


def recent_share_works(state, origin, cid, now, *, states=None):
    """Select verified manuscripts and generated images for optional sharing.

    Args:
        state: Current target's catalogue and dispatch records.
        origin: Exact target origin used to validate owned files.
        cid: Current conversation identifier for legacy dispatch matching.
        now: Current Unix timestamp.
        states: Optional source catalogues for shared works.

    Returns:
        Candidate IDs mapped to titles and verified text or image references.
    """
    marks = state.get("library_archived", {})
    removed = state.get("library_removed", {})
    sent = {
        row.get("work_id")
        for row in state.get("outbox", [])
        if row.get("status") in {"pending", "sending", "sent", "uncertain"}
    }
    works = [(origin, row) for row in state.get("work_library", [])]
    if states:
        works.extend(shared_finished_works(states, origin))
    suppressed = {"sent", "sending", "uncertain"}
    shared_hashes = {
        row["content_hash"]
        for source, row in works
        if row.get("content_hash")
        and (
            share_status(state, row, foreign=source != origin) in suppressed
            or row.get("id") in sent
        )
    }
    dispatches = [
        row.get("text") or ""
        for row in state.get("visible_dispatches", [])
        if row.get("cid") == cid
    ]
    candidates = {}
    for source, row in sorted(
        works, key=lambda pair: pair[1].get("modified_at") or 0, reverse=True
    ):
        image = (
            row.get("kind") == "image"
            and row.get("producer") == "run_template"
            and row.get("archive_status") == "saved"
        )
        if (row.get("modified_at") or 0) > now or not (
            image
            or (
                row.get("producer")
                in {
                    "autonomous_save_work",
                    "chapter_compilation",
                    CREATIVE_ARTIFACT_TOOL,
                }
                and row.get("status") == "finished"
                and row.get("kind") == "text"
            )
        ):
            continue
        identifier, title, digest = (
            row.get("id"),
            row.get("title"),
            row.get("content_hash"),
        )
        if (
            not identifier
            or not title
            or identifier in removed
            or identifier in sent
            or share_status(state, row, foreign=source != origin) in suppressed
            or "id:" + identifier in marks
            or (digest and "hash:" + digest in marks)
            or digest in shared_hashes
        ):
            continue
        try:
            path = Path(row.get("path") or "")
            if image:
                root = (
                    Path(
                        StarTools.get_data_dir("astrbot_plugin_autonomous_companion")
                    ).resolve()
                    / "images"
                )
                if (
                    path.parent != root
                    or path.resolve() != path
                    or path.suffix.lower() not in {".png", ".jpg", ".webp", ".gif"}
                    or path.stem != digest
                    or not path.is_file()
                    or path.stat().st_nlink > 1
                    or path.stat().st_size > 20 * 1024 * 1024
                ):
                    continue
                candidates[identifier] = {
                    "title": title,
                    "body": "",
                    "image": True,
                    "foreign": source != origin,
                    "path": str(path),
                    "sha256": digest,
                }
                if len(candidates) == 3:
                    break
                continue
            if row["producer"] == CREATIVE_ARTIFACT_TOOL:
                if path.suffix.lower() != ".md":
                    continue
                resolve_creative_artifact_path(path, source)
            else:
                scope = hashlib.sha256(source.encode()).hexdigest()[:16]
                folder = (
                    Path(
                        StarTools.get_data_dir("astrbot_plugin_autonomous_companion")
                    ).resolve()
                    / "works"
                    / scope
                )
                if (
                    path.parent not in {folder, folder / "drafts"}
                    or path.resolve() != path
                    or not path.is_file()
                    or path.stat().st_nlink > 1
                ):
                    continue
            body = normalized_work_body(
                read_library_text(
                    state if source == origin else states[source],
                    identifier,
                    origin=source,
                ),
                title,
            )
        except (ValueError, OSError, KeyError, RuntimeError):
            continue
        if not body or any(body == item["body"] for item in candidates.values()):
            continue
        if any(body in text or f"《{title}》" in text for text in dispatches):
            continue
        candidates[identifier] = {"title": title, "body": body}
        if source != origin:
            candidates[identifier]["foreign"] = True
        if len(candidates) == 3:
            break
    return candidates


class DispatchOutcome:
    """Track attempted segments and transport results across interruptions."""

    def __init__(self) -> None:
        self.segments: list[MessageChain] = []
        self.sent: list[str] = []
        self.uncertain = False

    @property
    def complete(self) -> bool:
        return bool(self.segments) and len(self.sent) == len(self.segments)


def enqueue_work(state, identifier, *, origin=None, source_state=None):
    work = next(
        (
            w
            for w in (state if source_state is None else source_state).get(
                "work_library", []
            )
            if w["id"] == identifier
        ),
        None,
    )
    if work is None:
        raise ValueError("作品不存在，请刷新")
    box = state.setdefault("outbox", [])
    if state.get("work_shares", {}).get(identifier) in {
        "sending",
        "sent",
        "uncertain",
    } or any(
        item.get("work_id") == identifier
        and item["status"] in {"pending", "sending", "sent", "uncertain"}
        for item in box
    ):
        return
    retired = None
    if len(box) >= 20:
        retired = next((i for i in box if i["status"] in {"sent", "discarded"}), None)
        if retired is None:
            raise ValueError("成果箱已满，请先处理现有条目")
    snapshot = {"kind": work["kind"], "title": work["title"]}
    if work.get("producer") == CREATIVE_ARTIFACT_TOOL:
        path = resolve_creative_artifact_path(work.get("path"), origin)
        if not path.is_file() or path.stat().st_size > CREATIVE_ARTIFACT_MAX_BYTES:
            raise ValueError("创作产物缺失或超过分享限制")
    if isinstance(work.get("inline_content"), str):
        snapshot["content"] = work["inline_content"]
    elif work.get("path"):
        path = Path(work["path"])
        if not path.is_file() or path.stat().st_size > 20 * 1024 * 1024:
            raise ValueError("原文件不存在或超过20MB")
        raw = path.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        root = (
            Path(StarTools.get_data_dir("astrbot_plugin_autonomous_companion"))
            / "outbox_files"
        )
        root.mkdir(parents=True, exist_ok=True)
        target = root / (digest + path.suffix)
        if not target.exists():
            target.write_bytes(raw)
        snapshot.update(path=str(target.resolve()), filename=path.name, sha256=digest)
    else:
        snapshot["url"] = work.get("url", "")
    if retired is not None:
        box.remove(retired)
    box.append(
        {
            "id": uuid.uuid4().hex[:12],
            "work_id": identifier,
            "kind": work["kind"],
            "title": work["title"],
            "content": "",
            "reason": "从作品库加入待分享",
            "status": "pending",
            "created_at": time.time(),
            "snapshot": snapshot,
        }
    )


async def output_chain(owner, state, item):
    """Resolve a registered reference immediately before dispatch; never execute files.

    Args:
        owner: Plugin runtime.
        state: Target library and outbox.
        item: Pending reference or legacy text entry.

    Returns:
        Message chain appropriate for the work type.

    Raises:
        ValueError: Reference vanished or cannot be safely sent.
    """
    if not item.get("work_id"):
        return MessageChain().message(str(item.get("content") or ""))
    snapshot = item.get("snapshot")
    work = snapshot or next(
        (w for w in state.get("work_library", []) if w["id"] == item["work_id"]), None
    )
    if work is None:
        raise ValueError("原作品已不在作品库中，不发送猜测内容")
    digest = work.get("sha256")
    path = Path(work["path"]) if work.get("path") else None
    if (snapshot and path is not None) or digest is not None:
        if path is None or not path.is_file() or path.stat().st_size > 20 * 1024 * 1024:
            raise ValueError("原文件不存在或超过20MB")
        if not digest or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise ValueError("成果快照校验失败，未发送")
    if work["kind"] == "image":
        preview_state = (
            {"work_library": [{**work, "id": item["work_id"]}]} if snapshot else state
        )
        data = await read_library_image(
            preview_state,
            item["work_id"],
            str(owner.config.get("comfyui_url", "http://127.0.0.1:8188")),
        )
        encoded = data.split(",", 1)[1]
        if digest and hashlib.sha256(base64.b64decode(encoded)).hexdigest() != digest:
            raise ValueError("成果快照校验失败，未发送")
        return MessageChain(chain=[Image.fromBase64(encoded)])
    if work["kind"] == "text":
        if isinstance(work.get("content"), str):
            text = work["content"]
        elif snapshot and path is not None:
            raw = path.read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("成果快照校验失败，未发送")
            text = raw.decode("utf-8-sig")
        else:
            text = read_library_text(state, work["id"])
        if len(text) <= 8000:
            return MessageChain().message(text)
        if not work.get("path"):
            root = (
                Path(StarTools.get_data_dir("astrbot_plugin_autonomous_companion"))
                / "outbox_files"
            )
            root.mkdir(parents=True, exist_ok=True)
            path = root / (hashlib.sha256(text.encode()).hexdigest() + ".txt")
            path.write_text(text, encoding="utf-8")
            return MessageChain(
                chain=[File(name="作品正文.txt", file=str(path.resolve()))]
            )
    path = Path(work.get("path", ""))
    if not path.is_file() or path.stat().st_size > 20 * 1024 * 1024:
        raise ValueError("原文件不存在或超过20MB")
    if (
        work.get("sha256")
        and hashlib.sha256(path.read_bytes()).hexdigest() != work["sha256"]
    ):
        raise ValueError("成果快照校验失败，未发送")
    return MessageChain(
        chain=[File(name=work.get("filename", path.name), file=str(path.resolve()))]
    )
