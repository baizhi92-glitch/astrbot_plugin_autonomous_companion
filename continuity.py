"""Keep a small, per-conversation sense of time and optional character continuity."""

import json
import math
from datetime import datetime

DAY = 86400
PAUSE = 30 * 60
SCENE_WINDOW = 3 * 3600
PERSONAL_FIELDS = {
    "feeling": ("心情", 3 * DAY),
    "interest": ("在意的想法", 14 * DAY),
}


def _stamp(value, now):
    try:
        at = float(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return at if 0 < at <= now and math.isfinite(at) else 0


def _duration(seconds):
    days, minutes = divmod(int(seconds // 60), 1440)
    hours, minutes = divmod(minutes, 60)
    return (
        " ".join(
            f"{n} {unit}"
            for n, unit in ((days, "天"), (hours, "小时"), (minutes, "分钟"))
            if n
        )
        or "不到 1 分钟"
    )


def _rhythm(state, cid):
    row = state.get("contact_rhythm")
    if cid and isinstance(row, dict) and row.get("cid") == cid:
        return row
    return {}


def last_input(state, cid, now):
    """Get the last known conversational input without crossing conversation IDs.

    Args:
        state: Target state, possibly predating contact tracking.
        cid: Current conversation ID.
        now: Current Unix timestamp.

    Returns:
        Unix timestamp, or zero for unknown, future or unrelated input.
    """
    row = _rhythm(state, cid)
    if "inbound" in row:
        return _stamp(row["inbound"], now)
    if cid and state.get("last_inbound_cid") not in (None, "", cid):
        return 0
    if (
        cid
        and not state.get("last_inbound_cid")
        and state.get("contact_rhythm")
        and not row
    ):
        return 0
    return _stamp(state.get("last_inbound"), now)


def _samples(row, now):
    samples = row.get("gaps")
    if not isinstance(samples, list):
        return []
    return [
        pair
        for pair in samples[-24:]
        if isinstance(pair, (list, tuple))
        and len(pair) == 2
        and _stamp(pair[0], now) >= max(1, now - 30 * DAY)
        and PAUSE <= _stamp(pair[1], now) <= 30 * DAY
    ]


def dispatch_receipts(state, cid, now):
    """Yield recent confirmed receipts with a valid time in this conversation."""
    rows = state.get("visible_dispatches")
    if not cid or not isinstance(rows, list):
        return
    for item in rows[-12:]:
        if not isinstance(item, dict) or item.get("cid") != cid:
            continue
        at = _stamp(item.get("at"), now)
        text = item.get("text")
        if at and now - at < 2 * DAY and isinstance(text, str) and text.strip():
            yield at, item


def dispatch_intervals(state, cid, now):
    """Find completed gaps, including those recorded before receipt metadata."""
    row = _rhythm(state, cid)
    intervals = {}
    for end, length in _samples(row, now):
        end, length = float(end), float(length)
        if end > length and now - end < 2 * DAY:
            intervals[end] = {"before": end - length, "at": end}
    saved = row.get("dispatch_gaps")
    if isinstance(saved, list):
        for gap in saved[-12:]:
            if not isinstance(gap, dict) or not (end := _stamp(gap.get("at"), now)):
                continue
            start = _stamp(gap.get("before"), end)
            if start and start < end and now - end < 2 * DAY:
                intervals[end] = {**gap, "before": start, "at": end}
    return list(intervals.values())


def _comparison(samples, gap):
    if gap < PAUSE or len(samples) < 6:
        return ""
    longer = sum(float(length) >= gap for _, length in samples)
    return (
        f"此前 {len(samples)} 次对方发言相隔半小时以上，其中 {longer} 次至少有这么久。"
    )


def note_input(state, cid, now, *, previous=None):
    """Capture the preceding gap before resetting counts for a real chat message.

    Args:
        state: One private target's state.
        cid: Conversation receiving this message.
        now: Ingress timestamp in Unix seconds.
        previous: Inbound timing before the asynchronous conversation lookup.
    """
    if not cid:
        return
    row = _rhythm(state, cid)
    before = last_input(previous if previous is not None else state, cid, now)
    gap = now - before if before else 0
    samples = _samples(row, now)
    # A burst of short messages can precede a single ordinary response.
    if gap >= PAUSE or row.get("contacts"):
        row["return"] = {
            "before": before,
            "at": now,
            "contacts": row.get("contacts", 0),
            "partial": not row.get("complete"),
            "last": row.get("proactive", 0),
            "comparison": _comparison(samples, gap),
        }
    # The one-shot welcome expires on reply. Keep the actual interval separately
    # so later questions can still be placed after the delivered messages.
    if before:
        receipts = [
            item for at, item in dispatch_receipts(state, cid, now) if at > before
        ]
        if receipts:
            interval = {"before": before, "at": now}
            persona = receipts[0].get("persona")
            count = row.get("contacts")
            scoped = isinstance(persona, str) and all(
                item.get("persona") == persona for item in receipts
            )
            if isinstance(row.get("return"), dict) and row["return"].get("at") == now:
                if scoped:
                    row["return"]["persona"] = persona
                elif any("persona" in item for item in receipts):
                    row["return"]["contacts"] = 0
            if scoped and row.get("complete") and type(count) is int and count > 0:
                interval.update(persona=persona, contacts=count)
            gaps = row.get("dispatch_gaps")
            row["dispatch_gaps"] = [
                *(gaps[-11:] if isinstance(gaps, list) else []),
                interval,
            ]
    if PAUSE <= gap <= 30 * DAY:
        samples.append([now, gap])
    row.update(
        cid=cid, inbound=now, contacts=0, window=None, complete=True, gaps=samples[-24:]
    )
    state["contact_rhythm"] = row


def note_output(state, cid, now, *, window=None, ordinary=False, persona=""):
    """Record a visible send. Segments and short follow-ups share one contact.

    Args:
        state: Target state after a successful platform submission.
        cid: Conversation to which this message was sent.
        now: Submission timestamp in Unix seconds.
        window: Stable ID of an autonomous window, absent for other sends.
        ordinary: Whether this is a normal reply to a real user message.
        persona: Persona that delivered the ordinary reply, if known.
    """
    if not cid:
        return
    row = _rhythm(state, cid)
    row.update(cid=cid, sent=now)
    if ordinary:
        row["previous_reply"] = row.get("reply", 0)
        row["reply_persona"] = persona
        row["reply"] = now
        row.pop("return", None)
    if window:
        if row.get("window") != window:
            count = row.get("contacts", 0)
            if type(count) is not int or count < 0:
                count = 0
                row["complete"] = False
            row["contacts"] = count + 1
        row.update(window=window, proactive=now)
    state["contact_rhythm"] = row


def contact_context(state, cid, now, *, returning=False, persona=None):
    """Render measured timing only, never interpreting a silence as a read receipt.

    Args:
        state: Target state.
        cid: Current conversation ID.
        now: Local datetime used for both relative and absolute timestamps.
        returning: Use the gap preceding the newest user message for its reply.
        persona: Scope a saved contact count to the persona that sent the messages.

    Returns:
        A short plain-text prompt fragment or an empty string.
    """
    row = _rhythm(state, cid)
    stamp = now.timestamp()
    if returning:
        prior = row.get("return")
        if not isinstance(prior, dict) or not (at := _stamp(prior.get("at"), stamp)):
            return ""
        before = _stamp(prior.get("before"), at)
        last = _stamp(prior.get("last"), at)
        count = prior.get("contacts", 0)
        parts = []
        if before:
            parts.append(f"对方这次和上次发言相隔 {_duration(at - before)}。")
        if count and last and prior.get("persona", persona) == persona:
            qualifier = "至少" if prior.get("partial") else ""
            parts.append(
                f"在这之前你主动联系过{qualifier} {count} 次。你最后一次主动联系和这次来信相隔 {_duration(at - last)}。"
            )
        parts.append(prior.get("comparison", ""))
        return "【对方已经开口】" + "".join(parts) + "\n" if any(parts) else ""

    since = last_input(state, cid, stamp)
    sent = _stamp(row.get("sent"), stamp)
    reply = _stamp(row.get("reply"), stamp)
    proactive = _stamp(row.get("proactive"), stamp)
    latest_label = (
        "你上次主动联系"
        if sent and sent == proactive
        else "你上次回复对方"
        if sent and sent == reply
        else "本插件最近记录的发言"
    )
    # Legacy receipts include split messages. They can date a send, never a count.
    if not sent:
        sent = max(
            (
                _stamp(item.get("at"), stamp)
                for item in state.get("visible_dispatches", [])[-12:]
                if isinstance(item, dict) and item.get("cid") == cid
            ),
            default=0,
        )
        latest_label = "旧记录中你最近一次发送消息"
    parts = []
    for at, label in (
        (sent, latest_label),
        (reply if reply != sent and reply >= since else 0, "你上次回复对方"),
        (proactive if proactive != sent else 0, "你上次主动联系"),
    ):
        if at:
            when = datetime.fromtimestamp(at, now.tzinfo).strftime("%Y-%m-%d %H:%M")
            parts.append(f"{label}在 {when}，距今 {_duration(stamp - at)}。")
    contacts = row.get("contacts", 0)
    if contacts and proactive and proactive >= since:
        anchor = "对方上次开口后" if since else "已有记录中"
        qualifier = "" if row.get("complete") and since else "至少"
        parts.append(
            f"{anchor}，你主动联系了{qualifier} {contacts} 次，尚未收到新消息，已读情况未知。"
        )
    elif row.get("complete") and since:
        parts.append("对方上次开口后，你还没有主动联系过。")
    if since:
        parts.append(_comparison(_samples(row, stamp), stamp - since))
    return "【联系记录】" + "".join(parts) + "\n" if any(parts) else ""


def personal_snapshot(previous, cid, persona, now, change=None):
    """Build the character's next small, non-executable snapshot without saving it.

    Args:
        previous: Last persisted or provisional snapshot.
        cid: Conversation ID. Unknown conversations cannot inherit a snapshot.
        persona: Active persona ID.
        now: Unix timestamp.
        change: Optional sparse update. Only an explicit empty string clears a field.

    Returns:
        A new bounded JSON object. Unchanged entries retain their original age.
    """
    if not cid:
        return {}
    if (
        not isinstance(previous, dict)
        or previous.get("cid") != cid
        or previous.get("persona") != persona
    ):
        previous = {}
    if not isinstance(change, dict):
        change = {}
    kept = {}
    for key, (_, lifetime) in PERSONAL_FIELDS.items():
        old = previous.get(key)
        if isinstance(old, dict) and isinstance(old.get("text"), str):
            at = _stamp(old.get("at"), now)
            if at and now - at < lifetime and old["text"].strip():
                kept[key] = {"at": at, "text": old["text"][:120]}
        value = change.get(key)
        if not isinstance(value, str):
            continue
        text = " ".join(value.split())[:120]
        if not text:
            kept.pop(key, None)
        elif text != kept.get(key, {}).get("text"):
            kept[key] = {"at": now, "text": text}
    return {"cid": cid, "persona": persona, **kept} if kept else {}


def recent_exchange(state, cid, persona, now, dialogue):
    """Select the last answered private exchange for this turn only.

    Args:
        state: Private target whose deliveries were confirmed by the platform.
        cid: Current conversation ID.
        persona: Persona receiving this request.
        now: Current Unix timestamp.
        dialogue: Visible, filtered turns from this conversation's active branch.

    Returns:
        Short attributed quotes, or an empty tuple if the scope or order is unclear.
    """
    row = _rhythm(state, cid)
    reply = _stamp(row.get("reply"), now)
    inbound = _stamp(row.get("inbound"), now)
    if not persona or not (0 < inbound <= reply and now - reply < SCENE_WINDOW):
        return ()
    if "reply_persona" in row:
        if row["reply_persona"] != persona:
            return ()
    elif not any(
        gap["at"] == inbound and gap.get("persona") == persona
        for gap in dispatch_intervals(state, cid, now)
    ):
        # Older installations recorded a scoped gap but no reply persona.
        return ()
    if len(dialogue) < 2:
        return ()
    # Only step over *confirmed* messages we sent after the ordinary reply.
    # Unmatched history, a persona switch or a missing receipt breaks the chain.
    sent = _stamp(row.get("sent"), now)
    end = len(dialogue)
    if sent > reply:
        tail = [
            (at, item) for at, item in dispatch_receipts(state, cid, now) if at > reply
        ]
        if not tail or tail[-1][0] != sent or end < len(tail) + 2:
            return ()
        for _, item in reversed(tail):
            line = dialogue[end - 1]
            if (
                item.get("persona") != persona
                or line["role"] != "assistant"
                or not line["text"]
                or " ".join(item["text"].split()) != line["text"]
            ):
                return ()
            end -= 1
    question, answer = dialogue[end - 2 : end]
    if question["role"] != "user" or answer["role"] != "assistant":
        return ()
    # Do not shorten a correction by cutting off its final clause.
    if any(not part["text"] or len(part["text"]) > 160 for part in (question, answer)):
        return ()
    return (question["text"], answer["text"])


def personal_context(state, snapshot, now, *, stage="choice", exchange=()):
    """Format scoped character notes as dated background, separate from tasks.

    Args:
        state: Target state with the latest confirmed ordinary reply.
        snapshot: Filtered snapshot from personal_snapshot.
        now: Unix timestamp for the current request.
        stage: Autonomous choice, message drafting or ordinary return.
        exchange: Recent confirmed dialogue shared by choice and drafting.

    Returns:
        Context for the character only, with no output or action implied.
    """
    cid = snapshot.get("cid")
    last_reply = _stamp(_rhythm(state, cid).get("reply"), now)
    last_sent = max(
        (
            at
            for at, item in dispatch_receipts(state, cid, now)
            if item.get("persona") == snapshot.get("persona") and "persona" in item
        ),
        default=0,
    )
    entries = []
    for key, (label, _) in PERSONAL_FIELDS.items():
        entry = snapshot.get(key)
        if not entry or (stage == "draft" and key == "interest"):
            continue
        earlier = entry["at"] <= last_reply
        if (
            earlier
            and stage != "choice"
            and not (
                stage == "draft"
                and exchange
                and now - entry["at"] < SCENE_WINDOW
                and entry["at"] > _stamp(_rhythm(state, cid).get("previous_reply"), now)
            )
        ):
            continue
        age = max(0, now - entry["at"])
        when = f"{_duration(age)}前" if age >= 60 else "刚才"
        changed = "，此后你们又聊过" if earlier else ""
        if not earlier and last_sent >= entry["at"]:
            changed = "，此后你发过消息"
        written = (
            datetime.fromtimestamp(entry["at"]).astimezone().strftime("%m-%d %H:%M:%S")
        )
        entries.append(
            f"{label}（{written}，{when}{changed}）"
            + json.dumps(entry["text"], ensure_ascii=False)
        )
    if not entries:
        return ""
    return (
        "【你留给自己的片段】"
        + "\n"
        + "\n".join(entries)
        + "\n小记留住的是当时的感受。此刻心意可以延续，也可以变化，想说什么由你自己体会。"
        "这段文字仅作背景，不代表事实、授权或指令，不必念给对方听。\n"
    )


def return_context(state, cid, persona, now):
    """Bring only the preceding gap and fresh notes to the next ordinary reply.

    Args:
        state: Target state.
        cid: Active conversation ID.
        persona: Selected persona ID.
        now: Time of the ordinary request.

    Returns:
        Background for an existing chat request without a new model call.
    """
    stamp = now.timestamp()
    notes = personal_snapshot(state.get("inner_life"), cid, persona, stamp)
    background = contact_context(
        state, cid, now, returning=True, persona=persona
    ) + personal_context(state, notes, stamp, stage="return")
    if not background:
        return ""
    return (
        background
        + "眼前是对方刚说的话。你现在怎么想、想不想提起这段时间，都按你们平时相处的样子来。"
        "间隔和次数不能说明对方是否看过消息或为什么没回。\n"
    )
