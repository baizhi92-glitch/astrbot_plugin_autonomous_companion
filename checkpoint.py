"""Durable per-task execution checkpoints."""

import copy
import json
import re
import time
import uuid

from .action_context import completed_action_match
from .cancellations import cancelled_match
from .compiled_work import CHAPTER_NUMBER, chapter_identity, draft_sections
from .library import normalized_work_body, read_library_text
from .planning import blocked_project_task

# A suggestion does not consume an attempt. Only actually resuming counts.
MAX_CHECKPOINT_RESUMES = 4

# Older prompts let a conversational share become a resumable task title.
WORK_SHARE_TASK = re.compile(
    r"(?:主动)?分享\s*(?:(?:今天写的|刚写好的|(?:已|已经)?定稿的)"
    r"(?:短文|短篇)?\s*)?《([^》\r\n]{1,200})》\s*"
    r"(?:的)?\s*(?:全文|正文|片段|节选)?"
    r"(?:[，,]\s*(?:作为|当作|换掉)[^\r\n]{1,80})?[。！!]?"
)


def retire_legacy_share_checkpoints(state):
    """Close old conversational shares even if they were labelled actions."""
    records = [state.get("execution_checkpoint", {})]
    records.extend(state.get("execution_checkpoints", {}).values())
    retired = set()
    for record in records:
        task = str(record.get("task") or "").strip()
        if (
            record.get("pending")
            and not record.get("project_id")
            and WORK_SHARE_TASK.fullmatch(task)
        ):
            record.update(pending=False, manual_review=False)
            retired.add(task)
    for field in ("future_task", "next_task"):
        if str(state.get(field) or "").strip() in retired:
            state[field] = ""
    for task in retired:
        clear_task_failure(state, task)


def save_checkpoint(event):
    task = getattr(event, "checkpoint_task", "")
    project_id = getattr(event, "project_id", "")
    project = (
        next(
            (p for p in event.state.get("projects", []) if p.get("id") == project_id),
            None,
        )
        if project_id
        else None
    )
    if task and (
        not project_id or project and project.get("status") in {"active", "paused"}
    ):
        previous = event.state.get("execution_checkpoints", {}).get(
            getattr(event, "checkpoint_id", ""), {}
        )
        if not previous:
            previous = getattr(event, "resumed_checkpoint_limits", {})
        event.state["execution_checkpoint"] = {
            "task": task,
            "task_id": getattr(event, "checkpoint_id", ""),
            "cid": event.cid,
            "persona": str(getattr(event, "persona_id", "") or ""),
            "shelved": getattr(event, "checkpoint_shelved", False),
            "updated_at": time.time(),
            "contract": copy.deepcopy(getattr(event, "execution_contract", {})),
            "receipts": copy.deepcopy(getattr(event, "action_receipts", [])[-40:]),
            "media_deliveries": getattr(event, "media_deliveries", 0),
            "manual_review": getattr(event, "checkpoint_manual_review", False),
            "pending": getattr(event, "checkpoint_pending", True),
            "project_id": getattr(event, "project_id", ""),
            "next_attempt_at": previous.get("next_attempt_at", 0),
            "resume_count": previous.get("resume_count", 0),
        }
        checkpoints = event.state.setdefault("execution_checkpoints", {})
        identifier = getattr(event, "checkpoint_id", "")
        if identifier:
            checkpoints[identifier] = copy.deepcopy(event.state["execution_checkpoint"])
            event.state["execution_checkpoints"] = dict(list(checkpoints.items())[-20:])


MAX_TASK_FAILURES = 20


def note_task_failure(state, task: str, reason: str, now=None) -> int:
    """Record that one concrete goal ended without evidence.

    The record is deliberately readable rather than a hard limit: the next
    round shows her "you already tried this N times, here is why it failed"
    and lets her decide whether to change approach or drop the goal.

    Args:
        state: Per-target state.
        task: The goal text that failed.
        reason: Why verification did not pass.
        now: Optional clock.

    Returns:
        The updated failure count for that goal.
    """
    key = str(task or "")[:200]
    if not key:
        return 0
    now = time.time() if now is None else now
    records = state.get("task_failures")
    if not isinstance(records, dict):
        records = {}
    entry = records.get(key) or {}
    records[key] = {
        "count": int(entry.get("count", 0) or 0) + 1,
        "reason": str(reason or "")[:200],
        "at": now,
    }
    state["task_failures"] = dict(
        sorted(records.items(), key=lambda kv: kv[1].get("at", 0))[-MAX_TASK_FAILURES:]
    )
    return state["task_failures"][key]["count"]


def clear_task_failure(state, task: str) -> None:
    """Forget one goal's failure streak once it finally worked."""
    records = state.get("task_failures")
    if isinstance(records, dict):
        records.pop(str(task or "")[:200], None)


def is_pure_chat(event) -> bool:
    """Report whether a finished round did nothing but talk.

    Args:
        event: Finished turn event.

    Returns:
        True when the round carried no execution contract, produced no tool
        receipt and left nothing pending. Such a round is a reply, not a task
        that anyone could resume.
    """
    contract = getattr(event, "execution_contract", None) or {}
    if isinstance(contract, dict):
        # 纯聊天轮的契约是 {"mode": "reply", "steps": []}：看着非空，其实没动作。
        chat_only = not contract.get("steps") and str(
            contract.get("mode", "") or ""
        ) in {"", "reply"}
    else:
        chat_only = not contract
    return (
        chat_only
        and not getattr(event, "action_receipts", None)
        and not getattr(event, "checkpoint_pending", False)
    )


def drop_chat_checkpoint(state, identifier: str) -> bool:
    """Remove the checkpoint record a pure-chat round left behind.

    Chat rounds reuse the checkpoint pipeline, so without this every ordinary
    reply becomes a "task" row: the history fills with identical titles and
    real tasks get pushed out by the 20-entry cap.

    Args:
        state: Per-target state.
        identifier: Checkpoint id of the finished round.

    Returns:
        True when a record was removed.
    """
    removed = False
    history = state.get("execution_checkpoints")
    if isinstance(history, dict) and identifier in history:
        history.pop(identifier, None)
        removed = True
    legacy = state.get("execution_checkpoint")
    if isinstance(legacy, dict) and legacy.get("task_id") == identifier:
        state.pop("execution_checkpoint", None)
        removed = True
    return removed


def resume_checkpoint(event, task, *, selected=None):
    """Restore only the chosen record for this conversation and persona.

    Args:
        event: Active execution event.
        task: Exact goal, never a related chat topic.
        selected: Specific eligible checkpoint chosen during this turn.

    Returns:
        Whether the saved execution contract was restored.
    """
    persona = str(getattr(event, "persona_id", "") or "")
    saved = event.state.get("execution_checkpoint", {})
    candidates = [
        item
        for item in event.state.get("execution_checkpoints", {}).values()
        if isinstance(item, dict)
        and item.get("pending")
        and item.get("task") == task
        and item.get("cid") == event.cid
        and item.get("persona", persona) == persona
    ]
    if selected is not None:
        saved = selected
    elif candidates:
        saved = max(candidates, key=lambda item: item.get("updated_at", 0))
    event.checkpoint_task = task
    event.resumed_checkpoint_limits = {}
    if (
        not saved.get("pending", True)
        or saved.get("task") != task
        or saved.get("cid") != event.cid
        or saved.get("persona", persona) != persona
    ):
        event.checkpoint_id = uuid.uuid4().hex
        return False
    event.checkpoint_id = saved.get("task_id") or uuid.uuid4().hex
    event.resumed_checkpoint_limits = {
        "next_attempt_at": saved.get("next_attempt_at", 0),
        "resume_count": saved.get("resume_count", 0),
    }
    event.action_receipts = copy.deepcopy(saved.get("receipts", []))
    event.media_deliveries = saved.get("media_deliveries", 0)
    event.execution_contract = copy.deepcopy(saved.get("contract", {}))
    return bool(event.execution_contract)


def chapter_save_target(task):
    """Parse only save-only tasks, not requests to write, edit or send a chapter."""
    match = re.fullmatch(
        r"保存\s*(?:《([^》]+)》|([^《》]+?))\s*草稿\s*[。.]?", task.strip()
    )
    if not match:
        return None
    title = (match[1] or match[2]).strip()
    if re.fullmatch(rf"第{CHAPTER_NUMBER}[章节段回]", title):
        identity = chapter_identity(f"chapter·{title}")
        return ("", identity[1]) if identity else None
    if (match[1] or "·" in title) and re.fullmatch(
        rf"[^，。、；：:！!？?]+?第{CHAPTER_NUMBER}[章节段回]", title
    ):
        return chapter_identity(title)
    return None


def reconcile_saved_chapters(state, cid):
    """Close stale save-only checkpoints using their own verified local outputs.

    Args:
        state: Per-conversation catalogue and task state.
        cid: Current conversation identity.

    Returns:
        Tasks closed without re-executing any tool.
    """
    closed = set()
    works = {item["id"]: item for item in state.get("work_library", [])}
    records = [
        *state.get("execution_checkpoints", {}).values(),
        state.get("execution_checkpoint", {}),
    ]
    for record in records:
        task = record.get("task", "")
        if (
            not record.get("pending")
            or record.get("cid") != cid
            or not (target := chapter_save_target(task))
        ):
            continue
        series, ordinal = target
        matches = set()
        for receipt in record.get("receipts", []):
            if receipt.get("tool") != "autonomous_save_work":
                continue
            try:
                result = json.loads(receipt.get("result", ""))
                if not isinstance(result, dict) or result.get("saved") is not True:
                    continue
                work_id = result.get("work_id")
                work = works.get(work_id)
                if (
                    not work
                    or work.get("producer") != "autonomous_save_work"
                    or work.get("path") != result.get("path")
                    or not work.get("path")
                    or work.get("title") != result.get("title")
                ):
                    continue
                content = normalized_work_body(
                    read_library_text(state, work_id), work["title"]
                )
            except (ValueError, TypeError, OSError, KeyError):
                continue
            if not content:
                continue
            identity = chapter_identity(work["title"])
            if (
                identity
                and identity[1] == ordinal
                and (not series or identity[0] == series)
            ):
                matches.add(identity[0])
            elif (
                series
                and work["title"] == series
                and any(n == ordinal for n, _, _ in draft_sections(series, content))
            ):
                matches.add(series)
        if len(matches) == 1:
            record.update(pending=False, manual_review=False)
            closed.add(task)
    for task in closed:
        clear_task_failure(state, task)
    for field in ("future_task", "next_task"):
        if state.get(field) in closed:
            state[field] = ""
    return sorted(closed)


def next_checkpoint(
    state, cid, now=None, *, persona_id=None, task=None, selected=None, after_id=None
):
    """Pick the least recently updated eligible task, not the last task forever.

    Args:
        state: Per-target task index.
        cid: Current conversation identity.
        now: Optional clock.
        persona_id: Current persona for scoped checkpoints.
        task: Restrict to an explicitly selected goal when provided.
        selected: Revalidate the exact record offered before a model call.
        after_id: Rotate optional suggestions after a previously ignored item.

    Returns:
        An eligible pending checkpoint or None.
    """
    now = time.time() if now is None else now
    index = dict(state.get("execution_checkpoints", {}))
    legacy = state.get("execution_checkpoint", {})
    if legacy.get("task") and not index:
        index[legacy.get("task_id", "legacy")] = legacy
    candidates = [
        item
        for item in index.values()
        if isinstance(item, dict)
        and (selected is None or item is selected)
        and item.get("pending")
        and item.get("cid") == cid
        and (persona_id is None or item.get("persona", persona_id) == persona_id)
        and isinstance(item.get("task"), str)
        and item["task"].strip()
        and (task is None or item["task"] == task)
        and not item.get("shelved")
        and not item.get("manual_review")
        and not cancelled_match(state, item["task"])
        and not (
            not item.get("project_id")
            and WORK_SHARE_TASK.fullmatch(str(item.get("task") or "").strip())
        )
        and int(item.get("resume_count", 0)) < MAX_CHECKPOINT_RESUMES
        and item.get("next_attempt_at", 0) <= now
        and not blocked_project_task(
            state, item.get("task", ""), item.get("project_id", "")
        )
        and not completed_action_match(state, item.get("task"))
        and (
            not item.get("project_id")
            or any(
                project.get("id") == item["project_id"]
                and project.get("status") == "active"
                and project.get("retry_after", 0) <= now
                for project in state.get("projects", [])
            )
        )
    ]
    if not candidates:
        return None
    candidates.sort(key=lambda item: item.get("updated_at") or 0)
    if after_id:
        for index, item in enumerate(candidates):
            if (item.get("task_id") or "legacy") == after_id:
                # Leave a heartbeat free of reminders when there is just one.
                if len(candidates) == 1:
                    return None
                return candidates[(index + 1) % len(candidates)]
    return candidates[0]


def count_checkpoint_resume(state, task: str, *, selected=None) -> int:
    """Count one automatic resume against a pending checkpoint.

    Args:
        state: Per-target task index.
        task: Task text identifying the resumed checkpoint.
        selected: Count only this checkpoint and its matching legacy copy.

    Returns:
        The highest resume count recorded for that task.
    """
    count = 0
    records = [
        *state.get("execution_checkpoints", {}).values(),
        state.get("execution_checkpoint"),
    ]
    seen = set()
    for item in records:
        if not isinstance(item, dict) or id(item) in seen or item.get("task") != task:
            continue
        if (
            selected is not None
            and item is not selected
            and (
                not selected.get("task_id")
                or item.get("task_id") != selected["task_id"]
                or item.get("cid") != selected.get("cid")
                or item.get("persona") != selected.get("persona")
            )
        ):
            continue
        seen.add(id(item))
        item["resume_count"] = int(item.get("resume_count", 0)) + 1
        count = max(count, item["resume_count"])
    return count


def checkpoint_context(event):
    return {
        "task_id": getattr(event, "checkpoint_id", ""),
        "task": getattr(event, "checkpoint_task", ""),
        "contract": getattr(event, "execution_contract", {}),
        "receipts": [
            {
                "tool": r["tool"],
                "status": r["status"],
                "call_key": r.get("call_key", "legacy_unknown"),
                "result": r.get("result", "")[:4000],
            }
            for r in getattr(event, "action_receipts", [])[-20:]
        ],
        "artifacts": [
            item
            for item in event.state.get("task_artifacts", [])
            if item.get("task_id") == getattr(event, "checkpoint_id", None)
        ],
    }
