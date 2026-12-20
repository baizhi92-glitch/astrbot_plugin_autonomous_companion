"""Small helpers for selecting the user notes shown in an autonomous turn."""

import math
import re


_CORE_PREFERENCE_MARKERS = (
    "联系",
    "消息",
    "短信",
    "电话",
    "发消息",
    "发信息",
    "别发",
    "不要发",
    "别找",
    "不要找",
    "打扰",
    "勿扰",
    "免打扰",
    "频率",
    "开口",
    "晚上",
    "夜里",
    "深夜",
    "凌晨",
    "半夜",
    "几点",
    "称呼",
    "叫我",
    "聊天",
    "说话",
    "语气",
    "口吻",
    "沟通",
    "敬语",
    "敬称",
    "回复时",
    "不要用",
    "别用",
    "隐私",
    "保密",
    "别提",
    "不要提",
    "不聊",
    "不想聊",
    "禁忌",
    "别催",
    "不要催",
    "别问",
    "不要问",
    "拒绝",
    "不希望",
)


def note_search_text(key: str, item: dict, value: str | None = None) -> str:
    """Build the text used for semantic and local note matching."""
    kind = str(item.get("kind") or "fact")
    content = value if value is not None else str(item.get("value") or "")
    return f"{key}（{kind}）：{content}".strip()


def is_core_preference(key: str, item: dict, value: str) -> bool:
    """Keep pinned preferences and clear interaction boundaries in every turn."""
    if item.get("pinned"):
        return True
    text = f"{key} {value}".casefold()
    return any(marker in text for marker in _CORE_PREFERENCE_MARKERS)


def lexical_similarity(query: str, document: str) -> float:
    """Return a lightweight overlap score for provider-free fallback search."""
    query_text = query.casefold()
    document_text = document.casefold()

    def tokens(text: str) -> set[str]:
        result = set(re.findall(r"[a-z0-9]+", text))
        for run in re.findall(r"[\u3400-\u9fff]+", text):
            result.update(run[index : index + 2] for index in range(len(run) - 1))
            if len(run) == 1:
                result.add(run)
        return result

    query_tokens = tokens(query_text)
    document_tokens = tokens(document_text)
    if not query_tokens or not document_tokens:
        return 0.0
    return len(query_tokens & document_tokens) / math.sqrt(
        len(query_tokens) * len(document_tokens)
    )


def cosine_similarity(left, right) -> float:
    """Compare two provider vectors, returning zero for incompatible values."""
    if not left or not right or len(left) != len(right):
        return 0.0
    try:
        dot = sum(float(a) * float(b) for a, b in zip(left, right))
        left_norm = math.sqrt(sum(float(value) ** 2 for value in left))
        right_norm = math.sqrt(sum(float(value) ** 2 for value in right))
    except (TypeError, ValueError):
        return 0.0
    if not left_norm or not right_norm:
        return 0.0
    return dot / (left_norm * right_norm)
