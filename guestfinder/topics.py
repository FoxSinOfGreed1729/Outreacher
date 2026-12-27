"""
Turns a broad niche into specific topics, from what the web shows rather than from memory.

1. Plan searches for the niche. Everything the team asked for gets its own search.
2. Open the most useful pages and note the real people they name, and what kind of
   people they are. Plain code confirms each name and sentence is on the page.
3. Group those people into a few topics. A topic needs at least two of them, so an empty
   topic can't get in. Only something the team asked for is kept with fewer.
4. Search once more where a promising or requested topic is still thin, then group again.

The people found here are not proven yet. research.py checks them and picks each topic's winner.
"""

from __future__ import annotations

import json
import re

from .ai import NUMBER, TEXT, YES_NO, AIError, many, record
from .pages import MAX_TEXT, may_open
from .research import UNTRUSTED, Candidate, Researcher, numbered, person_key, unique

SEARCHES = 12
PAGES = 20  # opened per round
ENOUGH = 2  # real people a topic needs
SPARE = 3  # extra topics, in case some have no winner

PLAN = """You plan web searches to discover what kinds of remarkable people exist in a niche in India, for
a podcast team choosing topics. Write short, natural searches of 4 to 9 words that lead to
articles about named people and their stories.

- Everything the team asked for gets at least one search of its own. Do these first.
- Then cover the niche widely: different jobs, institutions, events and eras, including people
  who left, retired or started something of their own.
- Include one or two directions the team may not have thought of.
Never search for annual reports, tenders, job openings, stocks or definitions. Don't use quotation
marks, OR or site:.

asked_for: each separate kind of person or thing the team asked for, in their words, 1 to 8 words
each. Empty if they asked for nothing."""

PICK_PAGES = """You choose which search results to open. The aim is to discover kinds of people in a niche in
India, through articles that name real people and tell their stories. Prefer round-ups, profiles,
interviews and features. Avoid shops, job adverts, courses, tenders, PDFs, stock news and company
home pages. Cover every direction in the results, and anything the team asked for, before opening
a second page on the same one. Answer with the result numbers, best first."""

READ_PAGE = """You list the real people a web page tells about who fit a niche, for a podcast team in India. Leave
out anyone only quoted or mentioned in passing, and anyone the page says has died. Leave out serving
politicians. At most 10 people. An empty list is a good answer.

For each person:
- name: as written on the page, without rank or title.
- kind: the kind of person they are, in 2 to 6 words, such as "ISRO scientist turned founder".
- story: the most striking specific thing they did or lived through, in one short sentence.
- quote: one full sentence copied exactly from the page that shows this. Do not change a word.""" + UNTRUSTED

GROUP = """You help a podcast team in India decide where to look for guests. You get a niche and a numbered
list of real people found on web pages. Group them into specific topics the team can choose from.
A later step searches each chosen topic for more people like them.

A good topic:
- Comes from the people in the list. Never invent one that they don't show.
- Is narrow enough to search for, and wide enough to hold at least 20 possible guests in India.
  "Technology" is too broad. "Companies turning waste into products" is right.
- Has people with a story: something built, discovered, risked or overcome, that a general
  audience would watch for an hour.
- Does not overlap much with the other topics.

The team wants a few strong topics, each with one outstanding guest. What they asked for comes first.
Each numbered request must be inside a topic. Join related requests into one wider topic where that is
needed to leave room for at least one topic they did not ask for, and say in "covers" which kinds of
people it includes. Then order the rest by how well the stories suit the show. The topics the team
chose before, and their notes, show what they like: carry over the reason, not the subject. A topic
they have not chosen is undecided, not rejected, unless their note says so.

For each topic, in plain and short English:
- topic: a name of 2 to 6 words.
- covers: one sentence on who is included.
- people: the numbers of the people who belong in it, strongest story first. If one person is
  listed twice under different spellings, give only one of the numbers.
- requests: the numbers of the requests it covers. Empty if the team did not ask for it.

more_searches: up to 5 further searches, first for things the team asked for that have fewer than 3
people, then for promising topics that are still thin. Empty if nothing is missing."""

MATCH = """A podcast team asked for certain kinds of people. You get their numbered requests and the numbered
winners that were found. For each request, give the number of the winner who really is that kind of
person, or 0 if none is. Being in a related field is not enough."""

SCHEMAS = {
    "plan topics": record(asked_for=many(TEXT), searches=many(TEXT)),
    "pick topic pages": record(numbers=many(NUMBER)),
    "read topic page": record(people=many(record(name=TEXT, kind=TEXT, story=TEXT, quote=TEXT))),
    "group topics": record(topics=many(record(topic=TEXT, covers=TEXT, people=many(NUMBER),
                                              requests=many(NUMBER))),
                           more_searches=many(TEXT)),
    "match requests": record(matches=many(record(request=NUMBER, winner=NUMBER))),
}


def topic_key(name: str) -> str:
    """Normalise a topic name, so "Waste-to-Wealth" and "waste to wealth" count as the same."""
    return " ".join(re.sub(r"[\W_]+", " ", str(name).lower()).split())


def find_topics(work: Researcher, niche: str, count: int, existing: list[dict],
                notes: str = "") -> tuple[list[dict], list[str]]:
    """
    Search the web for a niche. Returns (topics, what the team asked for).

    There are a few more topics than ``count``, best first, in case some turn out to have no
    winner. Each has "known", the people found for it, and "requests", what it covers of the
    things the team asked for.
    """
    brief = build_prompt(niche, work.show, existing, notes)
    today = f"Today: {work.today}\n\n"
    work.say(f"Searching the web for topics in {niche}")
    plan = _ask(work, "plan topics", PLAN, f"{today}{brief}\n\nWrite {SEARCHES} searches.")
    searches = plan["searches"][:SEARCHES]
    requests = [r for r in plan["asked_for"] if r.strip()] if notes else []
    asked = "\n".join(f"{i}. {r}" for i, r in enumerate(requests, 1)) or "none"
    people: dict[str, dict] = {}
    opened: set[str] = set()
    grouped: dict = {"topics": []}
    for _ in range(2):
        found = [r for r in unique(work.search_all(searches)) if may_open(r.url) and r.url not in opened]
        urls = _pick(work, brief, found)
        opened.update(urls)
        before = len(people)
        for person in _read(work, niche, urls):
            people.setdefault(person_key(person["name"]), person)
        work.say(f"  {len(searches)} searches, looked at {len(urls)} page(s), "
                 f"found {len(people) - before} new people")
        if len(people) == before:
            break  # nothing new, so any first grouping stands
        listed = "\n".join(f"{i}. {p['name']}, {p['kind']}. {p['story']}"
                           for i, p in enumerate(people.values(), 1))
        try:
            grouped = _ask(work, "group topics", GROUP, f"{today}{brief}\n\nRequests:\n{asked}"
                           f"\n\nPeople found:\n{listed}\n\nSuggest up to {count + SPARE} topics. Fit "
                           f"every request into the first {max(count - 1, 1)}.")
        except AIError:
            if not grouped["topics"]:
                raise
            break  # keep the first grouping rather than lose the run
        searches = [s for s in grouped["more_searches"] if s.strip()][:5]
        if not searches:
            break
    if not people:
        raise AIError("The web search found no people in this niche. Try again, or add --notes.")
    return _topics(grouped["topics"], list(people.values()), requests,
                   [t for t in existing if t["niche"] == niche]), requests


def match_requests(work: Researcher, requests: list[str], winners: list[str]) -> list[int]:
    """For each request, the position of the winner who fits it, or -1 if none does."""
    result = [-1] * len(requests)
    if winners:
        numbers = "\n".join(f"{i}. {r}" for i, r in enumerate(requests, 1))
        listed = "\n".join(f"{i}. {w}" for i, w in enumerate(winners, 1))
        answer = _ask(work, "match requests", MATCH, f"Requests:\n{numbers}\n\nWinners:\n{listed}")
        for match in answer["matches"]:
            if 1 <= match["request"] <= len(requests) and 1 <= match["winner"] <= len(winners):
                result[match["request"] - 1] = match["winner"] - 1
    return result


def _pick(work: Researcher, brief: str, results: list) -> list[str]:
    """Choose which results to open."""
    results = results[:100]
    if len(results) <= PAGES:
        return [r.url for r in results]
    listed = "\n".join(f"{i}. {r.title} | {r.url}" for i, r in enumerate(results, 1))
    answer = _ask(work, "pick topic pages", PICK_PAGES, f"{brief}\n\nSearch results:\n{listed}\n\n"
                  f"Choose up to {PAGES}.", effort="low")
    return [r.url for r in numbered(answer["numbers"], results)][:PAGES]


def _read(work: Researcher, niche: str, urls: list[str]) -> list[dict]:
    """Open pages and list the people in them. Names and sentences not on the page are dropped."""
    def read(url: str) -> list[dict]:
        page = work.reader.open(url)
        if not page:
            return []
        answer = _ask(work, "read topic page", READ_PAGE,
                      f"Niche: {niche}\nPage: {page.title}\n\n{page.text[:MAX_TEXT]}", effort="low")
        return [{**p, "url": url} for p in answer["people"]
                if person_key(p["name"]) and page.about(p["name"]) and page.has(p["quote"])]
    return [person for people in work.each(read, urls) for person in people]


def _topics(grouped: list[dict], people: list[dict], requests: list[str],
            existing: list[dict]) -> list[dict]:
    """Turn the AI's groups into topics. Drops repeats, and topics without enough real people."""
    seen = {topic_key(t["topic"]) for t in existing}
    topics = []
    for item in grouped:
        key, members = topic_key(item["topic"]), numbered(item["people"], people)
        asked = numbered(item["requests"], requests)
        if not key or key in seen or (len(members) < ENOUGH and not asked):
            continue
        seen.add(key)
        topics.append({"topic": item["topic"], "covers": item["covers"], "requests": asked,
                       "known": [Candidate(p["name"], p["kind"], p["story"], [p["url"]]) for p in members]})
    return sorted(topics, key=lambda t: not t["requests"])  # what the team asked for comes first


def _ask(work: Researcher, step: str, system: str, prompt: str, effort: str = "medium") -> dict:
    return work.ai.ask(step, system, prompt, SCHEMAS[step], effort)


def build_prompt(niche: str, show: dict[str, str], existing: list[dict],
                 notes: str = "") -> str:
    """Describe the niche, the show, and the topics already in the Sheet."""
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
    # Only this tab counts as repeats, so renaming an old tab is a clean way to start again.
    listed = [t["topic"] for t in existing if t["niche"] == niche]
    if listed:
        parts.append("Already on the list, so do not suggest these or close variations:\n- "
                     + "\n- ".join(listed))
    return "\n\n".join(parts)


def _with_reason(topic: dict) -> str:
    """One earlier topic, with its niche, what it covers and the team's note if there is one."""
    line = f"{topic['niche']} / {topic['topic']}: {topic['covers']}"
    if topic.get("person"):
        line += f" Guest: {topic['person']}. {topic['episode']}"
    return line + (f" Their note: {topic['notes']}" if topic["notes"] else "")
