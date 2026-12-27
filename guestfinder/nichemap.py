"""
Maps a niche into the kinds of people in it, before anyone searches for guests.

Searching a niche straight away finds whoever the news writes about most, such as startup
founders. So this starts from breadth instead:

1. The AI drafts kinds of people from every corner of the niche, with one search for each.
2. Each search is run and its first pages are read, so every kind gets the same attention.
   Plain code confirms that the people noted are really on those pages.
3. The AI settles the list, adding kinds the pages showed and joining ones that overlap.

You then tick the kinds you want in the Niche map tab. A kind where nobody was found is kept
and says so, because one quick search missing it doesn't mean it isn't there.
"""

from __future__ import annotations

from .ai import NUMBER, TEXT, AIError, many, record
from .pages import may_open
from .research import WORDING, Researcher, numbered, person_key, unique
from .topics import build_prompt, read_people, topic_key

KINDS = 14  # on a niche's map, counting the ones you typed in yourself
FEWEST = 6  # new ones to look for, however many you typed in
PAGES_EACH = 2  # opened for each kind
TRIES = 4  # results tried to get them, because some sites say no

DRAFT = """You help a podcast team in India understand a niche before they look for guests. List the kinds
of people who make up the niche, from every corner of it. A kind is a group of people by what they did
or lived through, such as "Test pilots" or "Factory floor veterans", not a subject or a company.

Think through all of these, and don't let one crowd out the others:
- people who do the work on the ground, and people who lead it
- people who invent, design or build
- people who started something, and people who failed or walked away
- people who keep it running unseen: doctors, inspectors, trainers, suppliers
- people who investigate, record or teach it
- people it changed or harmed, and families
- people from earlier decades, now retired

At most two kinds may be founders or business owners, unless the niche itself is about business.
Each kind must be wide enough for at least 20 living people in India, and different from the others.

For each kind:
- kind: 2 to 6 plain words.
- covers: one sentence on who is included.
- search: a natural web search of 4 to 9 words that leads to articles about named people of this kind
  in India and their stories. No quotation marks, OR or site:.

""" + WORDING

SETTLE = """You settle a map of the kinds of people in a niche, for a podcast team in India that will tick the
ones it wants. You get a draft list and a numbered list of real people found on web pages.

- Keep the breadth of the draft. Never drop a kind because few or no people were found for it.
- Join kinds that overlap. Add a kind if the people found show one that the draft missed.
- Leave out only what the show clearly avoids.
- Put the kinds that suit the show and its taste best first.

For each kind, in plain and short English:
- kind: 2 to 6 words.
- covers: one sentence on who is included.
- why: one sentence on the stories they could tell on this show.
- people: the numbers of the people found who really are of this kind, best story first. Empty if none."""

SCHEMAS = {
    "draft kinds": record(kinds=many(record(kind=TEXT, covers=TEXT, search=TEXT))),
    "settle kinds": record(kinds=many(record(kind=TEXT, covers=TEXT, why=TEXT, people=many(NUMBER)))),
}


def map_niche(work: Researcher, niche: str, existing: list[str]) -> list[dict]:
    """
    More kinds of people for a niche, as rows for the Niche map.

    ``existing`` are the kinds already there, such as the ones you typed in. The new ones fill
    the gaps around them.
    """
    count = max(FEWEST, KINDS - len(existing))
    prompt = build_prompt(niche, work.show, [], {})
    if existing:
        prompt += ("\n\nThe team already has these kinds, which show what they mean by this niche. "
                   "Find the kinds they didn't think of, and don't repeat these:\n- ") + "\n- ".join(existing)
    work.say(f"Mapping the kinds of people in {niche}")
    draft = work.ai.ask("draft kinds", DRAFT, f"{prompt}\n\nList {count} kinds.",
                        SCHEMAS["draft kinds"])["kinds"][:count]
    work.log.add("draft of the map", niche, f"{len(draft)} kinds",
                 [f"{k['kind']}: {k['covers']} Search: {k['search']}" for k in draft])

    def look(kind: dict) -> list[str]:
        """Search for one kind and open its first pages."""
        opened: list[str] = []
        for result in [r for r in unique(work.search(kind["search"])) if may_open(r.url)][:TRIES]:
            if len(opened) == PAGES_EACH:
                break
            if work.reader.open(result.url):
                opened.append(result.url)
        return opened

    urls = list(dict.fromkeys(url for found in work.each(look, draft) for url in found))
    people: dict[str, dict] = {}
    for person in read_people(work, niche, {}, urls)[0]:
        people.setdefault(person_key(person["name"]), person)
    work.say(f"  {len(draft)} searches, read {len(urls)} page(s), found {len(people)} people")
    found = list(people.values())
    listed = "\n".join(f"{n}. {p['name']}, {p['kind']}. {p['story']}" for n, p in enumerate(found, 1))
    drafted = "\n".join(f"- {k['kind']}: {k['covers']}" for k in draft)
    answer = work.ai.ask("settle kinds", SETTLE, f"{prompt}\n\nDraft:\n{drafted}\n\nPeople found:\n"
                         f"{listed or 'none'}\n\nList up to {count + 2} kinds.", SCHEMAS["settle kinds"])

    seen, rows = {topic_key(name) for name in existing}, []
    for item in answer["kinds"]:
        key, members = topic_key(item["kind"]), numbered(item["people"], found)
        repeat = not key or key in seen
        work.log.add("kind", item["kind"], "DROPPED: already on the map" if repeat else "kept",
                     [item["covers"], f"People: {', '.join(p['name'] for p in members) or 'none'}"])
        if not repeat:
            seen.add(key)
            rows.append({
                "kind": item["kind"], "covers": item["covers"], "why": item["why"],
                "examples": "\n".join(f"{p['name']}: {p['story']}\n{p['url']}" for p in members[:3])
                            or "Nobody found in one quick search. The full search looks harder."})
    if not rows and not existing:
        raise AIError("The niche could not be mapped. Try again, or name the niche differently.")
    return rows[:count + 2]
