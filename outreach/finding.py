"""
Finding people: the Planner, the Finder and the de-duplicator.

1. Planner (Claude Haiku) reads one niche brief and writes a guest profile plus
   a list of varied Google search queries.
2. Finder (Gemini + Google Search) runs each query and lists the real people
   the results mention, with the pages they appear on.
3. De-duplicator merges the same person found by several queries, using a
   normalised name (titles like "Dr." or "Lt Gen" removed).

The output is rows in the ``people`` table with stage "found".
"""

from __future__ import annotations

import json
import logging
import re

from .db import Database, loads, now_iso
from .llm import AIError, Claude, Gemini, extract_json

log = logging.getLogger(__name__)

PLANNER_SYSTEM = """You plan searches to find podcast guests in India.
Given a brief, describe the ideal guest and write Google search queries that
will surface real, named individuals who fit. Vary the queries: different
job titles, institutions, cities, events (TEDx, conferences, book launches),
media (podcasts, TV debates, YouTube interviews) and phrasings. Prefer
queries that return pages naming specific people, such as institute faculty
pages, speaker lists, author pages, news articles and interview listings.
Keep each query short and natural (about 4 to 8 words), like something a
person would type. Do not use site:, OR, or quoted phrases, which make
Google return too few results. Do not target LinkedIn login pages or
paywalled sources.

Cover the full breadth of the brief. Spread the queries across different
sectors, company sizes and stages (young startups, fast-growing companies,
established firms), and cities, instead of concentrating on one sub-theme.
For example, a brief about Indian companies should not turn into only deep
tech or only AI."""

PLANNER_SCHEMA = {
    "type": "object",
    "properties": {
        "profile": {
            "type": "object",
            "properties": {
                "summary": {"type": "string"},
                "likely_titles": {"type": "array", "items": {"type": "string"}},
                "where_they_appear": {"type": "array", "items": {"type": "string"}},
                "disqualifiers": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["summary", "likely_titles", "where_they_appear", "disqualifiers"],
            "additionalProperties": False,
        },
        "queries": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["profile", "queries"],
    "additionalProperties": False,
}

FINDER_PROMPT = """Search Google for: {query}

From the search results, list up to 10 real, named individuals who fit this
guest profile for an Indian podcast:
{profile}

Only include people the results actually name. Do not invent anyone. Skip
organisations, and skip anyone the profile disqualifies.

Answer with only a JSON array, no other text. Each item:
{{"name": "...", "role": "current or last known role", "organisation": "...",
  "why_relevant": "one sentence from the results"}}
If nobody fits, answer []."""

# Honorifics and ranks removed before comparing names, so "Dr. A. Sharma"
# and "A Sharma" are recognised as the same person.
_TITLES = re.compile(
    r"\b(dr|prof|professor|shri|smt|sri|mr|mrs|ms|lt|gen|general|col|colonel|maj|major|"
    r"capt|captain|brig|brigadier|adm|admiral|air|marshal|vice|retd|retired|ias|ips|ifs|"
    r"padma|bhushan|ji)\b\.?", re.I)


def name_key(name: str) -> str:
    """Normalise a name for duplicate detection."""
    key = _TITLES.sub(" ", name.lower())
    key = re.sub(r"[^a-z ]", " ", key)
    return " ".join(key.split())


def plan_niche(db: Database, claude: Claude, campaign_id: int, queries_wanted: int) -> list[str]:
    """Write the guest profile and search queries for one niche."""
    camp = db.campaign(campaign_id)
    brief = json.loads(camp["brief_json"])
    prompt = (f"Brief for the niche '{camp['niche']}':\n"
              f"{json.dumps(brief, ensure_ascii=False, indent=2)}\n\n"
              f"Write exactly {queries_wanted} search queries.")
    plan = claude.json(purpose="planner", system=PLANNER_SYSTEM, prompt=prompt,
                       schema=PLANNER_SCHEMA, effort="low", max_tokens=4000)
    queries = plan["queries"][:queries_wanted]
    db.execute("UPDATE campaigns SET profile_json = ?, queries_json = ? WHERE id = ?",
               (json.dumps(plan["profile"], ensure_ascii=False), json.dumps(queries), campaign_id))
    return queries


def find_people(db: Database, gemini: Gemini, campaign_id: int) -> int:
    """Run every planned query through Gemini and store the people found. Returns new count."""
    camp = db.campaign(campaign_id)
    profile = loads(camp["profile_json"], {})
    queries = loads(camp["queries_json"], [])
    new_count = 0
    for i, query in enumerate(queries, 1):
        log.info("  search %d/%d: %s", i, len(queries), query)
        try:
            result = gemini.search(purpose="finder", prompt=FINDER_PROMPT.format(
                query=query, profile=json.dumps(profile, ensure_ascii=False)))
            people = extract_json(result.text)
        except AIError as exc:
            log.warning("  search failed, skipping: %s", exc)
            continue
        if not isinstance(people, list):
            continue
        log.info("    %d name(s), %d source page(s)", len(people), len(result.sources))
        for person in people:
            if not isinstance(person, dict) or not person.get("name"):
                continue
            urls = _sources_for(person["name"], result)
            if _save_found(db, campaign_id, person, urls):
                new_count += 1
    return new_count


def _sources_for(name: str, result) -> list[str]:
    """
    Pick the Google results that mention this person. Gemini marks which
    sources support each part of its answer; we keep those whose supported
    text contains the person's surname. If none match, keep all sources from
    the search (the Vetter checks them anyway).
    """
    surname = name.split()[-1].lower() if name.split() else ""
    picked: list[str] = []
    for text, indices in result.supports:
        if surname and surname in text.lower():
            for idx in indices:
                if idx < len(result.sources) and result.sources[idx].url not in picked:
                    picked.append(result.sources[idx].url)
    if not picked:
        picked = [s.url for s in result.sources]
    return picked[:5]


def _save_found(db: Database, campaign_id: int, person: dict, urls: list[str]) -> bool:
    """Insert a new person, or merge sources into an existing one. True if new."""
    key = name_key(person["name"])
    if not key:
        return False
    existing = db.one("SELECT id, source_urls_json FROM people WHERE campaign_id = ? AND name_key = ?",
                      (campaign_id, key))
    if existing:
        merged = loads(existing["source_urls_json"])
        merged += [u for u in urls if u not in merged]
        db.update_person(existing["id"], source_urls_json=merged[:8])
        return False
    db.execute(
        "INSERT INTO people (campaign_id, name, name_key, role, organisation, found_reason, "
        "source_urls_json, stage, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'found', ?)",
        (campaign_id, person["name"].strip(), key, person.get("role", ""),
         person.get("organisation", ""), person.get("why_relevant", ""), json.dumps(urls),
         now_iso()))
    return True
