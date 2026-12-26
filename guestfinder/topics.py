"""
Phase 1: turn a broad niche into specific topics.

You give a niche ("corporate"). Claude Haiku suggests narrower topics inside it
("waste to wealth", "private space companies"), and you choose which ones to
find guests in. Nobody is searched for yet: that is phase 2.

This file only talks to the AI. Reading and writing the Sheet is in sheet.py.
"""

from __future__ import annotations

import json
import re

import anthropic

# What the AI must return for each topic. The names match TOPIC_FIELDS in sheet.py.
_TOPIC_KEYS = ["topic", "covers", "why", "examples", "where_to_look"]

SCHEMA = {
    "type": "object",
    "properties": {
        "topics": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {key: {"type": "string"} for key in _TOPIC_KEYS},
                "required": _TOPIC_KEYS,
                "additionalProperties": False,
            },
        },
    },
    "required": ["topics"],
    "additionalProperties": False,
}

SYSTEM = """You help a podcast team in India decide where to look for guests.
They give you a broad niche. You suggest specific topics inside it, and they
choose the ones they want guests from. A later step searches each chosen topic
for real people, so every topic must work as a search on its own.

A good topic:
- Is narrow enough that someone could list the companies, institutions or
  people in it. "Technology" and "innovation" are too broad. "Companies turning
  waste into products" is right.
- Is wide enough to hold at least 20 possible guests in India.
- Has people with a story to tell: something built, discovered, risked or
  overcome, that a general audience would watch for an hour.
- Does not overlap much with the other topics you suggest.

Stay inside the niche you are given. Use what you are told about the show and
its taste to choose and order the topics, best fit first. The topics the team
chose before, and their notes, show what they like: carry over the reason they
liked a topic, not its subject. A topic they have not chosen is undecided, not
rejected, unless their note says so. Include one or two
topics the team may not have thought of.

For each topic write, in plain and short English:
- topic: a name of 2 to 6 words.
- covers: one sentence on who and what is included.
- why: one sentence on why it suits this show. Be specific to the show.
- examples: 2 or 3 real Indian companies, institutions or people in it, separated by
  commas. Only names you are sure exist. Leave it empty if you are not sure.
- where_to_look: 2 or 3 kinds of lists that name many of these people, such as
  a particular award, government programme, event or association."""


class TopicError(RuntimeError):
    """The AI could not suggest topics. The message says what to do about it."""


def topic_key(name: str) -> str:
    """Normalise a topic name, so "Waste-to-Wealth" and "waste to wealth" count as the same."""
    return " ".join(re.sub(r"[\W_]+", " ", str(name).lower()).split())


def build_prompt(niche: str, count: int, show: dict[str, str], existing: list[dict],
                 notes: str = "") -> str:
    """Write the request: the niche, the show, and the topics already in the Sheet."""
    parts = [f"Niche: {niche}"]
    if notes:
        parts.append(f"What the team wants from this niche: {notes}")
    if show:
        parts.append("About the show:\n" + json.dumps(show, ensure_ascii=False, indent=2))
    # Ticks and reasons from every niche so far, so each niche teaches the next one.
    picked = [_with_reason(t) for t in existing if t["picked"]]
    if picked:
        parts.append("Topics the team chose, in this niche and others. Learn their taste from "
                     "these:\n- " + "\n- ".join(picked))
    commented = [_with_reason(t) for t in existing if t["notes"] and not t["picked"]]
    if commented:
        parts.append("Topics they have not chosen but commented on:\n- " + "\n- ".join(commented))
    if existing:
        parts.append("Already on the list, under this niche or another, so do not suggest these "
                     "or close variations:\n- "
                     + "\n- ".join(t["topic"] for t in existing))
    parts.append(f"Suggest {count} topics.")
    return "\n\n".join(parts)


def _with_reason(topic: dict) -> str:
    """One earlier topic, with its niche, what it covers and the team's note if there is one."""
    line = f"{topic['niche']} / {topic['topic']}: {topic['covers']}"
    return line + (f" Their note: {topic['notes']}" if topic["notes"] else "")


def suggest_topics(client: anthropic.Anthropic, model: str, niche: str, count: int,
                   show: dict[str, str], existing: list[dict], notes: str = "") -> list[dict]:
    """Ask Claude for topics and return only the ones that are not in the Sheet yet."""
    try:
        response = client.messages.create(
            model=model, max_tokens=16000, system=SYSTEM,
            messages=[{"role": "user",
                       "content": build_prompt(niche, count, show, existing, notes)}],
            output_config={"effort": "medium",
                           "format": {"type": "json_schema", "schema": SCHEMA}})
    except anthropic.AuthenticationError as exc:
        raise TopicError("Claude rejected the API key. Check ANTHROPIC_API_KEY in .env") from exc
    except anthropic.RateLimitError as exc:
        raise TopicError("Claude is rate limiting this key. Wait a minute and try again.") from exc
    except anthropic.APIStatusError as exc:
        raise TopicError(f"Claude API error {exc.status_code}: {exc.message}") from exc
    except anthropic.APIConnectionError as exc:
        raise TopicError("Could not reach Claude. Check the internet connection.") from exc

    # Anything but a normal finish means the answer is missing or cut short.
    if response.stop_reason != "end_turn":
        raise TopicError(f"Claude did not finish (reason: {response.stop_reason}). Try again.")
    text = "".join(block.text for block in response.content if block.type == "text")
    try:
        suggested = json.loads(text)["topics"]
    except (json.JSONDecodeError, KeyError) as exc:
        raise TopicError("Claude's answer could not be read. Try again.") from exc

    seen = {topic_key(t["topic"]) for t in existing}
    fresh = []
    for item in suggested:
        key = topic_key(item["topic"])
        if key and key not in seen:
            seen.add(key)
            fresh.append(item)
    return fresh[:count]
