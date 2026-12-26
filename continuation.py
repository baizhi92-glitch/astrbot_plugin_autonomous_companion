"""One bounded chance to reconsider, separate from durable plans and drafts."""

import json
import math


def pending(state):
    """Check for a saved short wake, including legacy records awaiting cleanup.

    Args:
        state: A private target's scheduler state.

    Returns:
        Whether a wake is pending. The caller checks the deadline separately.
        The scheduler retires legacy topic-free records before dispatch.
    """
    record = state.get("short_followup")
    if record is None:
        return bool(state.get("next_task"))
    return bool(
        isinstance(record, dict)
        and state.get("window_end")
        and record.get("until") == state["window_end"]
        and (record.get("open") or state.get("next_task"))
    )


def matches(state, event):
    """Check a saved follow-up against the current conversation and persona.

    Args:
        state: Per-target state, possibly predating scoped follow-ups.
        event: The freshly resolved autonomous event.

    Returns:
        Whether the short cue belongs to this conversation and persona.
    """
    record = state.get("short_followup")
    if record is None:
        return True
    return (
        isinstance(record, dict)
        and record.get("until") == state.get("window_end")
        and bool(event.cid)
        and record.get("cid") == event.cid
        and record.get("persona") == str(getattr(event, "persona_id", "") or "")
    )


def close_window(state, status):
    """Release just the short window, leaving independent plans and alarms intact.

    Args:
        state: Mutable scheduler state for the private target.
        status: Human-readable reason for ending the window.
    """
    state.pop("short_followup", None)
    state.update(
        next_task="", window_end=0, window_admitted=False, continuation_status=status
    )
    last_turn = state.get("last_turn")
    if isinstance(last_turn, dict):
        last_turn.update(continuation_scheduled=False, continuation_status=status)


def schedule(state, event, *, action, delay, cue, now, limit, blocked=False):
    """Schedule a fresh choice only when there is a thought or unfinished task to revisit.

    Args:
        state: State after the current choice, including the regular wake time.
        event: Current event with the conversation and persona binding.
        action: The action actually taken in the current round.
        delay: Optional number of seconds until the next choice.
        cue: Short-lived thought or unfinished task to revisit. Required for every action.
        now: End of this round in Unix seconds.
        limit: Maximum window rounds, including the initial choice.
        blocked: Whether execution was blocked.
    """
    cue = cue.strip()[:2000] if isinstance(cue, str) else ""
    if blocked:
        close_window(state, "本轮受阻，未安排短时续行")
    elif type(delay) not in (int, float) or not 0 <= delay < math.inf:
        close_window(state, "续行间隔无效，未安排短时续行")
    elif not delay:
        close_window(state, "本轮结束，未安排短时续行")
    elif not cue:
        close_window(state, "没有留下可接续的话头或未完成事项，未安排短时续行")
    elif state["rounds"] >= limit:
        close_window(state, "本次窗口已达轮数上限，短时续行结束")
    else:
        seconds = max(30, min(300, delay))
        due = now + seconds
        if due >= state["window_end"]:
            close_window(state, "所选时间超出本次窗口，短时续行结束")
            return
        record = {
            "cid": event.cid,
            "persona": str(getattr(event, "persona_id", "") or ""),
            "at": now,
            "due": due,
            "until": state["window_end"],
            "regular_due": state["next_due"],
            "action": action,
            "open": not cue,
            "sent": action != "wait"
            and event.deliveries > getattr(event, "tool_notice_deliveries", 0),
        }
        state.update(
            short_followup=record,
            next_task=cue,
            next_due=due,
            continuation_status=f"已安排第 {state['rounds'] + 1} 轮，约 {seconds:g} 秒后再决定",
        )


def choice_context(state, *, now, current, limit, deadline, continuing):
    """Describe actual elapsed time and what is still possible in this window.

    Args:
        state: Per-target state with an optional cue from the previous choice.
        now: Current Unix timestamp.
        current: One-based position of this choice in the window.
        limit: Maximum number of window rounds.
        deadline: Absolute end of this window, or the projected end in a preview.
        continuing: Whether this choice belongs to a previous round.

    Returns:
        A short prompt block with no inferred motive or prescribed response.
    """
    parts = []
    if continuing:
        record = state.get("short_followup") or {}
        if record:
            elapsed = max(0, int(now - record["at"]))
            parts.append(f"距上轮结束已过 {elapsed} 秒。")
            if record["action"] == "wait":
                parts.append("上轮没有发消息，你只给自己留了点时间。")
            elif record["sent"]:
                parts.append("上轮已有消息交给平台，是否已读未知。")
            else:
                parts.append("上轮没有记录到发给对方的正文。")
            if record["due"] > now + 1:
                parts.append(
                    f"这次提前醒来，距原定时间还有 {math.ceil(record['due'] - now)} 秒。"
                )
        if cue := state.get("next_task"):
            parts.append(
                f"刚才留的念头（仅供参考）：{json.dumps(cue, ensure_ascii=False)}。"
            )
        parts.append(
            "过了这一会儿，你现在还想说或做什么？可以改变主意，也可以到这里就好。"
        )
    remaining = min(300, math.ceil(deadline - now) - 1)
    parts.append(f"本窗口第 {current} 轮，最多 {limit} 轮。")
    if current < limit and remaining >= 30:
        parts.append(f"想再留点时间的话，可在 30～{remaining} 秒后再决定。")
    else:
        parts.append("这是本窗口最后一次选择，照常做当下想做的事就好。")
    return "".join(parts) + "\n"
