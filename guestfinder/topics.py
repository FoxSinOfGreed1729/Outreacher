"""
Turns a broad niche into specific topics, from what the web shows rather than from memory.

1. Plan searches for the niche. Everything the team asked for gets its own search.
2. Open the most useful pages and note the real people they name, and what kind of
   people they are. Plain code confirms each name and sentence is on the page.
3. Group those people into topics. A topic needs at least two of them, so an empty
   topic can't get in. Only something the team asked for by name is kept with fewer.
4. Search once more where a promising or requested topic is still thin, then group again.

The people found here are only examples. research.py proves people one by one afterwards.
"""

from __future__ import annotations

import json
import re

from .ai import NUMBER, TEXT, YES_NO, AIError, many, record
from .pages import MAX_TEXT, may_open
from .research import UNTRUSTED, Researcher, numbered, person_key, unique

SEARCHES = 12
PAGES = 20  # opened per round
ENOUGH = 2  # real people a topic needs

PLAN = """You plan web searches to discover what kinds of remarkable people exist in a niche in India, for
a podcast team choosing topics. Write short, natural searches of 4 to 9 words that lead to
articles about named people and their stories.

- Everything the team asked for gets at least one search of its own. Do these first.
- Then cover the niche widely: different jobs, institutions, events and eras, including people
  who left, retired or started something of their own.
- Include one or two directions the team may not have thought of.
Never search for annual reports, tenders, job openings, stocks or definitions. Don't use quotation
marks, OR or site:."""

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

Put first what the team asked for: every single thing they named must be a topic of its own, even
if few or no people were found, or something similar is already on the list. Then order by how well
the stories suit the show. The topics the team chose before, and their notes, show what they like:
carry over the reason, not the subject. A topic they have not chosen is undecided, not rejected,
unless their note says so.

For each topic, in plain and short English:
- topic: a name of 2 to 6 words.
- covers: one sentence on who is included.
- why: one sentence on why it suits this show, pointing to a story in the list.
- people: the numbers of the people who belong in it, strongest story first. If one person is
  listed twice under different spellings, give only one of the numbers.
- asked_for: true only if the team named it in what they want from this niche.

more_searches: up to 5 further searches, first for things the team asked for that have fewer than 3
people, then for promising topics that are still thin. Empty if nothing is missing."""

SCHEMAS = {
    "plan topics": record(searches=many(TEXT)),
    "pick topic pages": record(numbers=many(NUMBER)),
    "read topic page": record(people=many(record(name=TEXT, kind=TEXT, story=TEXT, quote=TEXT))),
    "group topics": record(topics=many(record(topic=TEXT, covers=TEXT, why=TEXT, people=many(NUMBER),
                                              asked_for=YES_NO)),
                           more_searches=many(TEXT)),
}


def topic_key(name: str) -> str:
    """Normalise a topic name, so "Waste-to-Wealth" and "waste to wealth" count as the same."""
    return " ".join(re.sub(r"[\W_]+", " ", str(name).lower()).split())


def find_topics(work: Researcher, niche: str, count: int, existing: list[dict],
                notes: str = "") -> list[dict]:
    """Search the web for a niche and return new topics, each with real people as examples."""
    brief = build_prompt(niche, work.show, existing, notes)
    today = f"Today: {work.today}\n\n"
    work.say(f"Searching the web for topics in {niche}")
    searches = _ask(work, "plan topics", PLAN, f"{today}{brief}\n\nWrite {SEARCHES} searches.")[
        "searches"][:SEARCHES]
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
            grouped = _ask(work, "group topics", GROUP, f"{today}{brief}\n\nPeople found:\n{listed}"
                           f"\n\nSuggest up to {count} topics.")
        except AIError:
            if not grouped["topics"]:
                raise
            break  # keep the first grouping rather than lose the run
        searches = [s for s in grouped["more_searches"] if s.strip()][:5]
        if not searches:
            break
    if not people:
        raise AIError("The web search found no people in this niche. Try again, or add --notes.")
    if not notes:  # nothing was asked for, so every topic needs real people
        grouped["topics"] = [{**t, "asked_for": False} for t in grouped["topics"]]
    return _topics(grouped["topics"], list(people.values()), existing)[:count]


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


def _topics(grouped: list[dict], people: list[dict], existing: list[dict]) -> list[dict]:
    """Turn the AI's groups into rows. Drops repeats, and topics without enough real people."""
    seen = {topic_key(t["topic"]) for t in existing}
    rows = []
    for item in grouped:
        key, members = topic_key(item["topic"]), numbered(item["people"], people)
        if not key or key in seen or (len(members) < ENOUGH and not item["asked_for"]):
            continue
        seen.add(key)
        rows.append({
            "topic": item["topic"], "covers": item["covers"], "why": item["why"],
            "examples": "\n".join(f"{p['name']}, {p['kind']}" for p in members[:4])
                        or "Nobody found yet. You asked for this one, so it is kept.",
            "where_to_look": "\n".join(dict.fromkeys(p["url"] for p in members[:4]))})
    return rows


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
    if existing:
        parts.append("Already on the list, under this niche or another, so do not suggest these "
                     "or close variations, unless the team asked for it above:\n- "
                     + "\n- ".join(t["topic"] for t in existing))
    return "\n\n".join(parts)


def _with_reason(topic: dict) -> str:
    """One earlier topic, with its niche, what it covers and the team's note if there is one."""
    line = f"{topic['niche']} / {topic['topic']}: {topic['covers']}"
    return line + (f" Their note: {topic['notes']}" if topic["notes"] else "")
