"""
Turns a broad niche into specific topics, from what the web shows rather than from memory.

1. Plan searches for the niche. If the Search brief names groups, search only for those.
2. Open the most useful pages and note the real people they name, and what kind of
   people they are. Plain code confirms each name and sentence is on the page.
3. Group those people into a few topics. A topic needs at least two of them, so an empty
   topic can't get in. Only a group the team named is kept with fewer.
4. Search once more where a requested topic is still thin, and follow the best leads the pages
   mentioned, such as an award list or a colleague. Then group again.

The people found here are not proven yet. research.py checks them and picks each topic's winner.
"""

from __future__ import annotations

import json
import re

from .ai import NUMBER, TEXT, YES_NO, AIError, many, record
from .pages import MAX_TEXT, may_open
from .research import (LEAD_RULES, LEADS_SCHEMA, UNTRUSTED, WORDING, Candidate, Researcher,
                       listed_results, numbered, person_key, rules_text, unique)
from .runlog import RunLog

SEARCHES = 12
PAGES = 20  # opened per round
ENOUGH = 2  # real people a topic needs
SPARE = 3  # extra topics, in case some have no winner

PLAN = """You plan web searches to discover what kinds of remarkable people exist in a niche in India, for
a podcast team choosing topics. Write short, natural searches of 4 to 9 words that lead to
articles about named people and their stories.

- If the team names groups, search only for people in those groups. Share the searches evenly between
  the groups, and approach each from different sides: projects, institutions, events, cities.
- If there are no groups, cover the niche widely: different jobs, institutions, events and eras,
  including people who left, retired or started something of their own.
- The team's rules say who fits. Let them shape the searches, for example towards interviews with
  retired people, but never search for a rule itself.
Never search for annual reports, tenders, job openings, stocks or definitions. Don't use quotation
marks, OR or site:.

For each search give the number of the group it is for, or 0 if there are no groups.

""" + WORDING

PICK_PAGES = """You choose which search results to open. The aim is to discover kinds of people in a niche in
India, through articles that name real people and tell their stories. Prefer round-ups, profiles,
interviews and features. Avoid shops, job adverts, courses, tenders, PDFs, stock news and company
home pages. If the team names groups, open only pages likely to name people in them, shared evenly
between the groups. Otherwise cover every direction before opening a second page on the same one.
When several results report the same event or award, choose only one of them.
Answer with the result numbers, best first."""

READ_PAGE = """You list the real people a web page tells about who fit a niche, for a podcast team in India. Leave
out anyone only quoted or mentioned in passing, and anyone the page says has died. Leave out
anyone outside the team's groups if there are any, and anyone the page shows breaks one of
the team's rules. At most 10 people. An empty list is a good answer.

For each person:
- name: as written on the page, without rank or title.
- kind: the kind of person they are, in 2 to 6 words, such as "ISRO scientist turned founder".
- story: the most striking specific thing they did or lived through, in one short sentence.
- quote: one full sentence copied exactly from the page that shows this. Do not change a word.""" \
    + LEAD_RULES + UNTRUSTED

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

The team wants a few strong topics, each with one outstanding guest. If they name groups, every topic
must sit inside a group: split a group into sharper topics, such as one project, event or kind of
work, and never add a topic outside the groups. Cover every group once before giving any group a
second topic. Then order by how well the stories suit the show. The topics the team chose before, and
their notes, show what they like: carry over the reason, not the subject. A topic they have not
chosen is undecided, not rejected, unless their note says so. The team's rules are about people, so never make a topic of one.

For each topic, in plain and short English:
- topic: a name of 2 to 6 words.
- covers: one sentence on who is included.
- people: the numbers of the people who belong in it, strongest story first. If one person is
  listed twice under different spellings, give only one of the numbers.
- groups: the numbers of the team's groups it belongs to, usually one. Empty if there are none.

more_searches: up to 5 further searches, first for groups with fewer than 3 people. Then follow the
leads most likely to bring up more people with strong stories, such as an award list or a colleague
the pages mentioned. Then promising topics that are still thin. Empty if nothing is missing.

""" + WORDING

MATCH = """A podcast team is looking for certain groups of people. You get the numbered groups and the
numbered winners that were found. For each winner, list every group they really belong to. Being in a
related field is not enough. Leave out a winner who belongs to none."""

SCHEMAS = {
    "plan topics": record(searches=many(record(group=NUMBER, search=TEXT))),
    "pick topic pages": record(numbers=many(NUMBER)),
    "read topic page": record(people=many(record(name=TEXT, kind=TEXT, story=TEXT, quote=TEXT)),
                              leads=LEADS_SCHEMA),
    "group topics": record(topics=many(record(topic=TEXT, covers=TEXT, people=many(NUMBER),
                                              groups=many(NUMBER))),
                           more_searches=many(TEXT)),
    "match groups": record(matches=many(record(group=NUMBER, winner=NUMBER))),
}


def topic_key(name: str) -> str:
    """Normalise a topic name, so "Waste-to-Wealth" and "waste to wealth" count as the same."""
    return " ".join(re.sub(r"[\W_]+", " ", str(name).lower()).split())


def find_topics(work: Researcher, niche: str, count: int, existing: list[dict],
                brief: dict) -> list[dict]:
    """
    Search the web for a niche, following its Search brief.

    Returns a few more topics than ``count``, best first, in case some turn out to have no winner.
    Each has "known", the people found for it, and "groups", the groups in the brief it belongs to.
    """
    prompt = build_prompt(niche, work.show, existing, brief)
    today = f"Today: {work.today}\n\n"
    work.say(f"Searching the web for topics in {niche}")
    plan = _ask(work, "plan topics", PLAN, f"{today}{prompt}\n\nWrite {SEARCHES} searches.")
    searches = _shared(plan["searches"][:SEARCHES], brief["groups"])
    work.log.add("plan", niche, f"{len(searches)} searches",
                 [f"Group {p['group']}: {p['search']}" for p in plan["searches"]]
                 + [f"Added by the program: {s}" for s in searches[len(plan["searches"][:SEARCHES]):]])
    people: dict[str, dict] = {}
    opened: set[str] = set()
    grouped: dict = {"topics": []}
    for _ in range(2):
        found = [r for r in unique(work.search_all(searches)) if may_open(r.url) and r.url not in opened]
        urls = _pick(work, prompt, found)
        opened.update(urls)
        before = len(people)
        new, leads = read_people(work, niche, brief, urls)
        for person in new:
            people.setdefault(person_key(person["name"]), person)
        work.say(f"  {len(searches)} searches, looked at {len(urls)} page(s), "
                 f"found {len(people) - before} new people")
        if len(people) == before:
            break  # nothing new, so any first grouping stands
        listed = "\n".join(f"{i}. {p['name']}, {p['kind']}. {p['story']}"
                           for i, p in enumerate(people.values(), 1))
        try:
            grouped = _ask(work, "group topics", GROUP, f"{today}{prompt}\n\nPeople found:\n{listed}"
                           "\n\nLeads the pages mentioned:\n" + ("\n".join(leads) or "none") +
                           f"\n\nSuggest up to {count + SPARE} topics. The first {count} matter most.")
        except AIError:
            if not grouped["topics"]:
                raise
            break  # keep the first grouping rather than lose the run
        # A group that has no topic yet is searched again, whatever the AI suggests.
        used = {n for t in grouped["topics"] for n in t["groups"]}
        empty = [f"stories of famous {g} in India" for n, g in enumerate(brief["groups"], 1) if n not in used]
        searches = [s for s in empty + grouped["more_searches"] if s.strip()][:max(5, len(empty))]
        work.log.add("people to topics", f"{len(people)} people",
                     f"{len(grouped['topics'])} topics suggested",
                     [f"Searched again, no topic yet: {', '.join(empty) or 'none'}",
                      f"More searches: {'; '.join(searches) or 'none'}"])
        if not searches:
            break
    if not people:
        raise AIError("The web search found no people in this niche. Try again, or make the "
                      "groups in the Search brief wider.")
    return _topics(grouped["topics"], list(people.values()), brief["groups"],
                   [t for t in existing if t["niche"] == niche], work.log)


def _shared(planned: list[dict], groups: list[str]) -> list[str]:
    """The planned searches, with more added for any group that got fewer than two."""
    searches = [p["search"] for p in planned if p["search"].strip()]
    for number, group in enumerate(groups, 1):
        have = sum(p["group"] == number for p in planned)
        searches += [f"{group} India life story", f"{group} look back on their work"][:max(0, 2 - have)]
    return searches


def match_groups(work: Researcher, groups: list[str], winners: list[str]) -> list[list[int]]:
    """For each group, the positions of the winners who belong to it."""
    result: list[list[int]] = [[] for _ in groups]
    if winners:
        numbers = "\n".join(f"{i}. {g}" for i, g in enumerate(groups, 1))
        listed = "\n".join(f"{i}. {w}" for i, w in enumerate(winners, 1))
        answer = _ask(work, "match groups", MATCH, f"Groups:\n{numbers}\n\nWinners:\n{listed}")
        for match in answer["matches"]:
            if 1 <= match["group"] <= len(groups) and 1 <= match["winner"] <= len(winners):
                result[match["group"] - 1].append(match["winner"] - 1)
    return result


def _pick(work: Researcher, prompt: str, results: list) -> list[str]:
    """Choose which results to open."""
    results = results[:100]
    if len(results) <= PAGES:
        return [r.url for r in results]
    answer = _ask(work, "pick topic pages", PICK_PAGES, f"{prompt}\n\nSearch results:\n"
                  f"{listed_results(results)}\n\nChoose up to {PAGES}.", effort="low")
    return work.picked("for topics", results, numbered(answer["numbers"], results)[:PAGES])


def read_people(work: Researcher, niche: str, brief: dict, urls: list[str]) -> tuple[list[dict], list[str]]:
    """Open pages and list the people in them, and the leads they mention. Anything that isn't on
    the page is dropped."""
    def read(url: str) -> tuple[list[dict], list[str]] | None:
        page = work.reader.open(url)
        if not page:
            return None
        answer = _ask(work, "read topic page", READ_PAGE,
                      f"Niche: {niche}\n{_brief_text(brief)}\n\nPage: {page.title}\n\n"
                      f"{page.text[:MAX_TEXT]}", effort="low")
        return ([{**p, "url": url} for p in work.on_page(page, answer["people"])],
                work.leads_on(page, answer["leads"]))
    pages = work.each(read, urls)
    return ([person for people, _ in pages for person in people],
            list(dict.fromkeys(lead for _, leads in pages for lead in leads)))


def _topics(grouped: list[dict], people: list[dict], groups: list[str],
            existing: list[dict], log: RunLog) -> list[dict]:
    """Turn the AI's groups into topics. Drops repeats, and topics without enough real people.

    With groups, topics outside them are dropped, and every group comes up once before any repeats.
    """
    seen = {topic_key(t["topic"]) for t in existing}
    topics = []
    for item in grouped:
        key, members = topic_key(item["topic"]), numbered(item["people"], people)
        inside = numbered(item["groups"], groups)
        have_topic = all(any(g in t["groups"] for t in topics) for g in inside)
        problem = ("already in the tab, or suggested twice" if not key or key in seen
                   else "outside the groups in the brief" if groups and not inside
                   else "too few people" if len(members) < ENOUGH and have_topic else "")
        log.add("topic", item["topic"], f"DROPPED: {problem}" if problem else "kept",
                [item["covers"], f"Groups: {', '.join(inside) or 'none'}",
                 f"People: {', '.join(p['name'] for p in members) or 'none'}"])
        if problem:
            continue
        seen.add(key)
        topics.append({"topic": item["topic"], "covers": item["covers"], "groups": inside,
                       "known": [Candidate(p["name"], p["kind"], p["story"], [p["url"]]) for p in members]})
    covered: set[str] = set()
    first = []
    for topic in topics:
        if not covered.issuperset(topic["groups"]):
            covered.update(topic["groups"])
            first.append(topic)
    return first + [t for t in topics if t not in first]


def _ask(work: Researcher, step: str, system: str, prompt: str, effort: str = "medium") -> dict:
    return work.ai.ask(step, system, prompt, SCHEMAS[step], effort)


def _brief_text(brief: dict) -> str:
    """The groups to look for, numbered, and the rules, kept apart so neither is mistaken for the other."""
    details = brief.get("details", {})
    groups = "\n".join(f"{n}. {g}" + (f": {details[g]}" if details.get(g) else "")
                       for n, g in enumerate(brief.get("groups", []), 1))
    return "\n\n".join(filter(None, [f"Groups the team is looking for:\n{groups}" if groups else "",
                                     rules_text(brief)]))


def build_prompt(niche: str, show: dict[str, str], existing: list[dict],
                 brief: dict) -> str:
    """Describe the niche, its Search brief, the show, and the topics already in the Sheet."""
    parts = [f"Niche: {niche}"] + ([_brief_text(brief)] if any(brief.values()) else [])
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
