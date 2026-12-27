"""
Phase 1: turn a broad niche into specific topics.

You give a niche ("corporate"). Claude Haiku suggests narrower topics inside it
("waste to wealth", "private space companies"), and you choose which ones to
find guests in. Real people are searched for afterwards, in research.py.
"""

from __future__ import annotations

import json
import re

from .ai import AI, TEXT, many, record

# What the AI must return for each topic. The names match TOPIC_FIELDS in sheet.py.
SCHEMA = record(topics=many(record(topic=TEXT, covers=TEXT, why=TEXT, examples=TEXT,
                                   where_to_look=TEXT)))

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
- where_to_look: 2 or 3 kinds of pages that tell these people's stories by name, such as
  a particular award, newspaper series or event. Never annual reports or tenders.

When the team names things they want from the niche, every one of them must appear as a
topic of its own, first in the list, even if something similar is already on the list."""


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
                     "or close variations, unless the team asked for it above:\n- "
                     + "\n- ".join(t["topic"] for t in existing))
    parts.append(f"Suggest {count} topics.")
    return "\n\n".join(parts)


def _with_reason(topic: dict) -> str:
    """One earlier topic, with its niche, what it covers and the team's note if there is one."""
    line = f"{topic['niche']} / {topic['topic']}: {topic['covers']}"
    return line + (f" Their note: {topic['notes']}" if topic["notes"] else "")


def suggest_topics(ai: AI, niche: str, count: int, show: dict[str, str], existing: list[dict],
                   notes: str = "") -> list[dict]:
    """Ask Claude for topics and return only the ones that are not in the Sheet yet."""
    suggested = ai.ask("topics", SYSTEM, build_prompt(niche, count, show, existing, notes),
                       SCHEMA)["topics"]
    seen = {topic_key(t["topic"]) for t in existing}
    fresh = []
    for item in suggested:
        key = topic_key(item["topic"])
        if key and key not in seen:
            seen.add(key)
            fresh.append(item)
    return fresh[:count]
