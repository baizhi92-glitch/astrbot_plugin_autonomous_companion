"""关于用户的统一记录：偏好、事实与爱好共用一份清单。

偏好（preference）约束她怎么对待用户；事实（fact）与爱好（interest）描述
用户这个人。三者放在同一个映射里，用 kind 区分，避免两套结构重复维护。
"""

import hashlib
import json
import re
import time

# Only parse the whole statement; a scope, qualifier, or extra instruction
# must not disappear when two preferences are compared.
_PREFERENCE_ADDRESS = re.compile(
    r"(?P<future>以后|今后|往后)?(?:请)?(?P<change>改)?(?:叫|称呼)我\s*"
    r"(?P<name>[\w·-]{1,32})"
)
_PREFERENCE_REGISTER = re.compile(
    r"(?P<scope>平时|以后|今后|往后)?(?:和我聊天|跟我聊天|聊天)(?:的时候|时)?"
    r"\s*[,，]?\s*(?:请)?(?:别用|不要用|不用)(?P<form>敬语|敬称)"
)
_PREFERENCE_FORMAT = re.compile(
    r"(?:(?P<scope>交付[^，,。；;！？]{1,30}?)(?:的时候|时)\s*[,，]?\s*)?"
    r"(?:以后|今后|往后)?默认(?P<change>改)?用\s*"
    r"(?P<format>纯文本|Markdown|PDF|CSV|JSON|HTML|DOCX|XLSX|TXT)",
    re.IGNORECASE,
)
_PREFERENCE_RECURRING = re.compile(
    r"(?:每次|凡是)(?P<scope>[^，,。；;！？]{2,55}?)\s*[,，]?\s*"
    r"(?:一律|都)(?P<action>[^，,。；;！？]{2,90})"
)

NOTE_KINDS = ("preference", "fact", "interest")

NOTE_KIND_LABELS = {"preference": "偏好", "fact": "事实", "interest": "爱好"}
IMPRESSION_VERSION = 3


def prompt_notes(state: dict) -> dict:
    """Return notes eligible for conversation context, excluding withdrawn claims."""
    notes = state.get("notes")
    if not isinstance(notes, dict):
        return {}
    return {
        key: item
        for key, item in notes.items()
        if isinstance(item, dict) and not item.get("retracted")
    }


def impression_notes(state: dict) -> list[dict[str, str]]:
    """Return the confirmed source notes used to describe the user's profile."""
    rows = []
    for key, item in prompt_notes(state).items():
        value = str(item.get("value") or "").strip()
        kind = note_kind(item)
        if not value or (kind != "preference" and not item.get("confirmed")):
            continue
        row = {"key": str(key)[:80], "kind": kind, "value": value[:600]}
        if item.get("source") == "chat" and value in str(item.get("evidence") or ""):
            row["speaker"] = "user"
            if kind == "interest" and item.get("discussion_topic"):
                row["discussion_topic"] = item["discussion_topic"]
        rows.append(row)
    return sorted(rows, key=lambda row: (row["kind"], row["key"], row["value"]))


def user_impression_signature(state: dict) -> str:
    """Fingerprint the current verified notes and the summary prompt version."""
    payload = {
        "version": IMPRESSION_VERSION,
        "notes": impression_notes(state),
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def preference_identity(value: str) -> tuple[tuple[str, str], str, bool]:
    """Compare preferences without dropping qualifiers or guessing synonyms.

    Args:
        value: A complete user statement, not a model-generated label.

    Returns:
        A scoped topic, comparable value, and whether replacement is explicit.
    """
    text = value.strip().rstrip("。.!！；;").rstrip()
    match = _PREFERENCE_ADDRESS.fullmatch(text)
    if match and not re.search(
        r"时候|之后|之前|场合|面前|以后|以外|或者|还是|时就|就好|就行|然后|可以|帮我|不要|别用|都行|"
        r"\b(?:when|only|except|before|after)\b",
        match["name"],
    ):
        return ("address", ""), match["name"], bool(match["change"] and match["future"])
    match = _PREFERENCE_REGISTER.fullmatch(text)
    if match:
        return ("register", match["scope"] or ""), match["form"], False
    match = _PREFERENCE_FORMAT.fullmatch(text)
    if match:
        return (
            ("format", match["scope"] or ""),
            match["format"].upper(),
            bool(match["change"]),
        )
    match = _PREFERENCE_RECURRING.fullmatch(text)
    if match:
        return ("recurring", match["scope"].rstrip()), match["action"], False
    return ("literal", text), "", False


def note_kind(item) -> str:
    """Normalize a note's kind to one of the supported labels.

    Args:
        item: Stored note mapping.

    Returns:
        ``preference``, ``fact`` or ``interest``; unknown values fall back to fact.
    """
    kind = item.get("kind") if isinstance(item, dict) else None
    return kind if kind in NOTE_KINDS else "fact"


def free_note_key(notes: dict, key: str) -> str:
    """Find a key that is not used yet, appending a counter when needed.

    Args:
        notes: Target note mapping.
        key: Preferred key.

    Returns:
        A key that does not collide with existing rows.
    """
    candidate = key
    index = 0
    while candidate in notes:
        index += 1
        candidate = f"{key[:76]}（{index}）"
    return candidate


def migrate_user_notes(state: dict) -> bool:
    """Fold the old separate preference and impression stores into one list.

    Preferences become ``kind=preference`` notes and stay confirmed, since they
    may only come from the user's own wording; impressions keep their kind and
    confirmation state.

    Args:
        state: Per-conversation state, updated in place.

    Returns:
        Whether anything was migrated.
    """
    if not isinstance(state, dict):
        return False
    notes = state.get("notes")
    if not isinstance(notes, dict):
        notes = {}
    migrated = False
    legacy_prefs = state.pop("preferences", None)
    if isinstance(legacy_prefs, dict) and legacy_prefs:
        migrated = True
        for key, pref in legacy_prefs.items():
            if not isinstance(pref, dict):
                continue
            value = str(pref.get("value") or "").strip()
            if not value:
                continue
            entry = {
                "value": value[:600],
                "kind": "preference",
                "confirmed": True,
                "evidence": str(pref.get("evidence") or "").strip()[:300]
                or "用户手动添加",
                "source": str(pref.get("source") or "explicit_user"),
                "created_at": pref.get("created_at")
                or pref.get("updated_at")
                or time.time(),
                "updated_at": pref.get("updated_at") or time.time(),
                "pinned": bool(pref.get("pinned", False)),
            }
            if pref.get("previous"):
                entry["previous"] = str(pref["previous"])[:600]
            if pref.get("changed_at"):
                entry["changed_at"] = pref["changed_at"]
            notes[free_note_key(notes, str(key).strip()[:80] or "偏好")] = entry
    legacy_notes = state.pop("impressions", None)
    if isinstance(legacy_notes, dict) and legacy_notes:
        migrated = True
        for key, item in legacy_notes.items():
            if not isinstance(item, dict):
                continue
            value = str(item.get("value") or "").strip()
            if not value:
                continue
            entry = {
                "value": value[:600],
                "kind": note_kind(item),
                "confirmed": bool(item.get("confirmed")),
                "evidence": str(item.get("evidence") or "").strip()[:300]
                or "用户手动添加",
                "source": str(item.get("source") or "chat"),
                "created_at": item.get("created_at")
                or item.get("updated_at")
                or time.time(),
                "updated_at": item.get("updated_at") or time.time(),
                "pinned": bool(item.get("pinned", False)),
            }
            if item.get("confirmed_at"):
                entry["confirmed_at"] = item["confirmed_at"]
            if item.get("previous"):
                entry["previous"] = str(item["previous"])[:600]
            if item.get("changed_at"):
                entry["changed_at"] = item["changed_at"]
            notes[free_note_key(notes, str(key).strip()[:80] or "印象")] = entry
    state["notes"] = notes
    return migrated
