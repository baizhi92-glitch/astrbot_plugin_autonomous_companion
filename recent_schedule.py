"""Short-lived schedule notes backed by the user's own statements."""

import re
from datetime import datetime, time, timedelta

_NIGHT_SHIFT = re.compile(
    r"(?P<period>最近这几天|这几天|最近|这段时间|这一阵|这周|本周|今晚|今天|明晚|明天)?"
    r"\s*(?P<subject>我)?\s*(?P<after>最近这几天|这几天|最近|这段时间|这一阵|这周|本周|今晚|今天|明晚|明天)?"
    r"\s*(?:都|一直|还|得|要|又|开始|在|正在|是|轮到|连着|连续){0,5}"
    r"(?:上|值|排|轮)?夜班(?:了|呢|中)?"
)
_END_SHIFT = re.compile(
    r"(?:我\s*)?(?:(?:以后|最近|这周|本周|接下来|现在)\s*)?"
    r"(?:不用再?上夜班|不再上夜班|不上夜班了|"
    r"(?:已经|终于)?(?:换回|改回|换成|改成|调回|转回|转)白班(?:了)?)"
)
_SHIFT_FINISHED = re.compile(r"(?:我)?(?:已经|终于)?(?:上完夜班|夜班(?:已经)?结束)了")
_UNSAFE_TURN = re.compile(
    r"[?？“”「」『』\"`]|假如|假设|如果|要是|开玩笑|台词|转述|举例|比如|他说|她说|我说过|"
    r"(?:朋友|同事|家人|老板).{0,12}(?:说|问|写)|可能|说不定|不确定|不是我|传话"
)


def observe_recent_schedule(state: dict, text: str, at: float) -> None:
    """Record or end a night-shift arrangement from complete literal clauses.

    Args:
        state: The current private conversation's planning state.
        text: Real inbound user wording, never a generated reply or wakeup prompt.
        at: Unix timestamp of receipt, interpreted in the server's local time.
    """
    old = state.get("recent_night_shift")
    if isinstance(old, dict) and old.get("expires_at", 0) <= at:
        state.pop("recent_night_shift", None)
    if not text or _UNSAFE_TURN.search(text) or text.lstrip().startswith("/"):
        return
    now = datetime.fromtimestamp(at)
    for sentence in re.split(r"[。！!；;\n]+", text):
        evidence = sentence.strip()
        current = state.get("recent_night_shift")
        if _END_SHIFT.fullmatch(evidence) or (
            _SHIFT_FINISHED.fullmatch(evidence)
            and isinstance(current, dict)
            and not current.get("multi_day")
            and current.get("starts_at", 0) <= at
        ):
            state.pop("recent_night_shift", None)
            continue
        match = _NIGHT_SHIFT.fullmatch(evidence)
        if not match or (match["period"] and match["after"]):
            continue
        period = match["period"] or match["after"] or ""
        if not (match["subject"] or period):
            continue
        multi_day = period in {
            "最近这几天",
            "这几天",
            "最近",
            "这段时间",
            "这一阵",
            "这周",
            "本周",
        }
        if (
            isinstance(current, dict)
            and current.get("multi_day")
            and current.get("expires_at", 0) > at
            and not multi_day
        ):
            # A short check-in about one shift does not erase the wider arrangement.
            continue
        if period in {"这周", "本周"}:
            # A Sunday night shift may run into Monday morning.
            end_date = now.date() + timedelta(days=7 - now.weekday())
            expires = datetime.combine(end_date, time(12)).timestamp()
            starts = at
        elif period in {"今晚", "今天", "明晚", "明天"}:
            day = now.date() + timedelta(days=int(period in {"明晚", "明天"}))
            starts = max(at, datetime.combine(day, time.min).timestamp())
            expires = datetime.combine(day + timedelta(days=1), time(12)).timestamp()
        else:
            starts, expires = at, at + (7 if period else 1) * 86400
        state["recent_night_shift"] = {
            "evidence": evidence,
            "recorded_at": at,
            "starts_at": starts,
            "expires_at": expires,
            "multi_day": multi_day,
        }
