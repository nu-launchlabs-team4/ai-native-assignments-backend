"""Group students' misconceptions into the few a class shares, for the professor's insights.

One model call per set of misconceptions, cached by the exact set, so it runs again only when
a new summary arrives. If the model can't answer, identical misconceptions are grouped as a
fallback, so the insights still load.
"""

import hashlib
import json
import logging
import re
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ValidationError

from app.ai.llm import AIUnavailableError, Turn, get_llm

logger = logging.getLogger(__name__)

PROMPT = Path(__file__).parent / "prompts" / "misconceptions.txt"
MAX_TOKENS = 1500
MAX_LABEL_CHARS = 80
# The text of each misconception the model reads, so a long one can't crowd out the rest.
MAX_TEXT_CHARS = 400
# Only groups this big are "shared": a misconception one student had is in their summary.
MIN_GROUP = 2
CACHE_SIZE = 256
JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


@dataclass(frozen=True)
class Group:
    label: str
    # Positions in the list that was grouped.
    members: tuple[int, ...]


class _Reply(BaseModel):
    groups: list[dict[str, object]] = []


_cache: "OrderedDict[str, tuple[Group, ...]]" = OrderedDict()


def group_misconceptions(texts: list[str]) -> list[Group]:
    """The misconceptions at least two students share, biggest first. Members are positions in
    `texts`."""
    if len(texts) < MIN_GROUP:
        return []
    # Group the texts in a fixed order, so the cache holds one answer for one set of texts.
    order = sorted(range(len(texts)), key=lambda index: texts[index])
    ordered = [texts[index] for index in order]
    key = hashlib.sha256(json.dumps(ordered).encode()).hexdigest()
    cached = _cache.get(key)
    if cached is None:
        cached = tuple(_ask_model(ordered) or _identical(ordered))
        _cache[key] = cached
        if len(_cache) > CACHE_SIZE:
            _cache.popitem(last=False)
    groups = [
        Group(label=group.label, members=tuple(sorted(order[member] for member in group.members)))
        for group in cached
        if len(group.members) >= MIN_GROUP
    ]
    return sorted(groups, key=lambda group: (-len(group.members), group.label))


def _ask_model(texts: list[str]) -> list[Group] | None:
    numbered = "\n".join(f"{i}. {text[:MAX_TEXT_CHARS]}" for i, text in enumerate(texts, start=1))
    try:
        reply = get_llm().reply(
            system=f"{PROMPT.read_text(encoding='utf-8')}\n\nThe misconceptions:\n{numbered}",
            turns=[Turn(role="user", content="Group them as JSON.")],
            max_tokens=MAX_TOKENS,
        )
    except AIUnavailableError as exc:
        logger.warning("Misconceptions not grouped by the model: %s", exc)
        return None
    return parse_groups(reply, len(texts))


def parse_groups(reply: str, count: int) -> list[Group] | None:
    """The groups in the model's reply, with 1-based numbers turned into 0-based positions.
    Unknown or repeated numbers are dropped. None if the reply isn't the JSON asked for."""
    match = JSON_OBJECT.search(reply)
    if match is None:
        return None
    try:
        parsed = _Reply.model_validate(json.loads(match.group()))
    except (json.JSONDecodeError, ValidationError):
        return None
    seen: set[int] = set()
    groups: list[Group] = []
    for item in parsed.groups:
        label = str(item.get("label") or "").strip()[:MAX_LABEL_CHARS]
        raw = item.get("members")
        members = [
            number - 1
            for number in (raw if isinstance(raw, list) else [])
            if isinstance(number, int) and 1 <= number <= count and number - 1 not in seen
        ]
        seen.update(members)
        if label and members:
            groups.append(Group(label=label, members=tuple(members)))
    return groups


def _identical(texts: list[str]) -> list[Group]:
    """Without the model: misconceptions worded the same way, ignoring case and spacing."""
    by_text: dict[str, list[int]] = {}
    for index, text in enumerate(texts):
        by_text.setdefault(" ".join(text.lower().split()), []).append(index)
    return [Group(label=texts[m[0]][:MAX_LABEL_CHARS], members=tuple(m)) for m in by_text.values()]
