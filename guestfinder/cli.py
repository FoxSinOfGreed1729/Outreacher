"""
The `guests` command.

    guests check                 test the key, the search, page opening and the Sheet
    guests connect <link>        use an existing Guest finder Sheet
    guests new-sheet             or create a fresh one
    guests topics "defence"      find topics for a niche on the web, with example people
    guests report "defence"      find topics, then proven people for each one
    guests picked                list the topics and people you ticked
    guests deeper                search deeper on what you ticked, in the Guest shortlist Sheet

Run it from the folder that holds .env, the same folder as `outreach`. It uses
the same Claude key and the same Google sign-in (`outreach login`).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml
from googleapiclient.errors import HttpError

from outreach.config import Settings, load_settings
from outreach.google_auth import LoginNeeded, get_credentials

from .ai import AI, AIError, StopRun
from .pages import Reader
from .research import Candidate, Person, Researcher, person_key
from .sheet import SheetError, ShortlistSheet, TopicSheet, sheet_id_from
from .topics import find_topics, topic_key

CONFIG_FILE = "guestfinder.yaml"  # the two Sheet IDs and which topics are done; not committed


def main(argv: list[str] | None = None) -> int:
    """Read the command typed in the terminal and run it. Returns the exit code."""
    parser = argparse.ArgumentParser(prog="guests", description="Find podcast guests, topic first")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="test that everything works, for under a rupee or two")
    c = sub.add_parser("connect", help="use an existing Guest finder Sheet")
    c.add_argument("link", help="the Sheet's link, in quotes")
    sub.add_parser("new-sheet", help="create a new Guest finder Sheet")
    t = sub.add_parser("topics", help="find topics for a niche on the web, with example people")
    r = sub.add_parser("report", help="find topics, then proven people for each one")
    for command in (t, r):
        command.add_argument("niche", help='the broad niche, e.g. "corporate"; it becomes the tab name')
        command.add_argument("--notes", default="", help="anything specific you want from this niche")
        command.add_argument("--count", type=int, help="how many topics (default 12)")
    r.add_argument("--only", action="append", default=[], metavar="TOPIC",
                   help="research just this topic; repeat it for more than one")
    t.add_argument("--fresh", action="store_true",
                   help="start the niche again in a new tab, without looking at its old topics")
    sub.add_parser("picked", help="list the topics and people you ticked")
    d = sub.add_parser("deeper", help="search deeper on the topics and people you ticked")
    for command, people in ((r, 4), (d, 8)):
        command.add_argument("--people", type=int, default=people,
                             help=f"proven people wanted per topic (default {people})")
        command.add_argument("--again", action="store_true",
                             help="search topics again that were already done, for more people")
    for command in (t, r, d):
        command.add_argument("--limit", type=float, default=500, metavar="RUPEES",
                             help="stop when the run has cost this much (default 500)")
    args = parser.parse_args(argv)
    if getattr(args, "count", None) is not None and not 1 <= args.count <= 30:
        parser.error("--count must be between 1 and 30")
    if getattr(args, "people", 1) < 1:
        parser.error("--people must be at least 1")

    try:
        _run(args)
    except LoginNeeded as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 2
    except HttpError as exc:
        hint = (" Check that the Google account you signed in with can edit the Sheet."
                if exc.status_code in (403, 404) else "")
        print(f"\nGoogle Sheets error {exc.status_code}: {exc.reason}{hint}", file=sys.stderr)
        return 1
    except (SheetError, AIError) as exc:
        print(f"\nStopped: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. Everyone found so far is saved. Run the same command to go on.", file=sys.stderr)
        return 1
    return 0


def _run(args) -> None:
    """Carry out one command."""
    settings = load_settings(".")
    state = State(settings.path(CONFIG_FILE))

    if args.command == "connect":
        sheet = TopicSheet(get_credentials(settings), sheet_id_from(args.link))
        niches = sheet.niches()  # also proves the Sheet opens
        state.save(sheet_id=sheet.sheet_id)
        print(f"Connected. Niches in the Sheet: {', '.join(niches) or 'none yet'}")
        return
    if args.command == "new-sheet":
        sheet = TopicSheet(get_credentials(settings))
        state.save(sheet_id=sheet.create())
        print(f"Created the Sheet: {sheet.link}\nFill in the About the show tab first.")
        return
    if not state["sheet_id"]:
        raise SheetError('No Sheet yet. Run: guests connect "<link>"   or: guests new-sheet')
    sheet = TopicSheet(get_credentials(settings), state["sheet_id"])

    if args.command == "check":
        _check(settings, sheet)
    elif args.command == "topics":
        work = Researcher(_ai(settings, args.limit), Reader(), sheet.about_show())
        try:
            _add_topics(work, sheet, args, args.fresh)
        finally:
            _summary(work.ai, work.reader, "Topic search finished", sheet.link)
    elif args.command == "report":
        _report(settings, state, sheet, args)
    elif args.command == "picked":
        topics, people = sheet.picked(), [p for p in sheet.people() if p["picked"]]
        for topic in topics:
            print(f"- Topic: {topic['niche']}: {topic['topic']}")
        for person in people:
            print(f"- Person: {person['person']} ({person['topic']})")
        print(f"\n{len(topics)} topic(s) and {len(people)} person(s) ticked: {sheet.link}")
    elif args.command == "deeper":
        _deeper(settings, state, sheet, args)


def _add_topics(work: Researcher, sheet: TopicSheet, args, fresh: bool = False) -> None:
    """Find topics on the web and add them to the niche's tab, or to a new tab if ``fresh``."""
    tab, existing = sheet.niche_tab(args.niche), sheet.topics()
    niche = tab
    if fresh:
        # Start again without the old suggestions, which would otherwise count as repeats.
        taken = {t["niche"] for t in existing}
        earlier = {name for name in taken if re.fullmatch(rf"{re.escape(niche)}( \d+)?", name)}
        existing = [t for t in existing if t["niche"] not in earlier]
        number = 2
        while tab in taken:
            tab, number = sheet.niche_tab(f"{niche} {number}"), number + 1
    topics = find_topics(work, niche, args.count or 12, existing, args.notes)
    if not topics:
        print("No new topics: everything found is already in the Sheet.")
        return
    sheet.add_topics(tab, topics)
    for topic in topics:
        people = topic["examples"].replace("\n", "; ")
        print(f"- {topic['topic']}: {topic['covers']}\n    {people}")
    print(f"Added {len(topics)} topic(s) to the {tab} tab.", flush=True)


def _report(settings: Settings, state: State, sheet: TopicSheet, args) -> None:
    """Find a few proven people for each topic in a niche."""
    ai = _ai(settings, args.limit)
    researcher = Researcher(ai, Reader(), sheet.about_show())
    tab = sheet.niche_tab(args.niche)
    listed = [t for t in sheet.topics() if t["niche"] == tab]
    if args.only:
        # A topic you name that isn't in the tab yet is added, as if you had typed it in.
        new = [name for name in args.only if not _matching(listed, name)]
        sheet.add_topics(tab, [{"topic": name} for name in new])
    else:
        # Running the same command again goes on with the search, without new suggestions.
        request = f"{args.notes} {args.count or ''}"
        if not listed or (request.strip() and not state.is_done("suggested", tab, request)):
            _add_topics(researcher, sheet, args)
            state.mark_done("suggested", tab, request)
    listed = [t for t in sheet.topics() if t["niche"] == tab]
    chosen = [t for t in listed if not args.only or any(t in _matching(listed, n) for n in args.only)]
    waiting = [t for t in chosen if args.again or not state.is_done("reported", tab, t["topic"])]
    waiting.sort(key=lambda t: not t["picked"])  # ticked topics first
    if not waiting:
        print(f"Every topic here has been searched already: {sheet.link}\n"
              "Add --again to look for more people in them.")
        return

    skip = {person_key(p["person"]) for p in sheet.people() + sheet.unproven()}
    total = 0
    try:
        for number, topic in enumerate(waiting, 1):
            print(f"\n[{number} of {len(waiting)}] {topic['topic']}", flush=True)
            try:
                for person in researcher.find_people(topic, args.people, rounds=2, skip=skip):
                    if person.failed:
                        sheet.add_unproven([_row(person)])
                    else:
                        sheet.add_people(tab, [_row(person)])
                        total += 1
                    skip.add(person_key(person.name))
                state.mark_done("reported", tab, topic["topic"])
            except StopRun:
                raise
            except AIError as exc:
                print(f"  Left this topic for the next run: {exc}")
            print(f"  Run cost so far: about ₹{ai.rupees:.0f}", flush=True)
    finally:
        _summary(ai, researcher.reader, f"{total} proven people added", sheet.link)
    print("Next: tick the topics and people you like, then run: guests deeper")


def _deeper(settings: Settings, state: State, sheet: TopicSheet, args) -> None:
    """Profile the ticked people and find more people in the ticked topics."""
    listed, people = sheet.topics(), sheet.people()
    topics = [t for t in listed if t["picked"]]
    ticked = [p for p in people if p["picked"]]
    if not topics and not ticked:
        print(f"Nothing ticked yet. Tick topics or people first: {sheet.link}")
        return
    credentials = get_credentials(settings)
    shortlist = ShortlistSheet(credentials, state["shortlist_id"])
    if not state["shortlist_id"]:
        state.save(shortlist_id=shortlist.create())
        print(f"Created the Guest shortlist Sheet: {shortlist.link}")
    ai = _ai(settings, args.limit)
    researcher = Researcher(ai, Reader(), sheet.about_show())
    done = {person_key(p["person"]) for p in shortlist.people()}
    liked = [f"{p['person']}: {p['episode']}" + (f" Their note: {p['notes']}" if p["notes"] else "")
             for p in ticked]
    total = 0
    try:
        for row in ticked:
            if person_key(row["person"]) in done:
                continue
            print(f"\nProfile: {row['person']}", flush=True)
            # Checked again from the start, because the facts may be weeks old by now.
            links = [line for line in row["proof"].splitlines() if line.startswith("http")]
            topic = next((t for t in listed if t["topic"] == row["topic"]),
                         {"topic": row["topic"], "covers": ""})
            person = researcher.check(Candidate(row["person"], row["who"], row["episode"],
                                                list(dict.fromkeys(links))), topic)
            if person.failed:
                person.who, person.episode = row["who"], row["episode"]
                person.check_first = [f"Could not be proven again this time: {person.failed}.",
                                      *row["check_first"].splitlines()]
                person.proof = []
            shortlist.add_people(row["topic"], [_row(researcher.profile(person))])
            done.add(person_key(row["person"]))
            total += 1
            print(f"  Saved. Run cost so far: about ₹{ai.rupees:.0f}", flush=True)

        skip = done | {person_key(p["person"]) for p in people + sheet.unproven() + shortlist.unproven()}
        waiting = [t for t in topics if args.again
                   or not state.is_done("deepened", t["niche"], t["topic"])]
        for number, topic in enumerate(waiting, 1):
            print(f"\n[{number} of {len(waiting)}] {topic['topic']}", flush=True)
            try:
                for person in researcher.find_people(topic, args.people, rounds=4, skip=skip, liked=liked):
                    if person.failed:
                        shortlist.add_unproven([_row(person)])
                    else:
                        shortlist.add_people(topic["topic"], [_row(researcher.profile(person))])
                        total += 1
                    skip.add(person_key(person.name))
                state.mark_done("deepened", topic["niche"], topic["topic"])
            except StopRun:
                raise
            except AIError as exc:
                print(f"  Left this topic for the next run: {exc}")
            print(f"  Run cost so far: about ₹{ai.rupees:.0f}", flush=True)
    finally:
        _summary(ai, researcher.reader, f"{total} profile(s) added", shortlist.link)


def _check(settings: Settings, sheet: TopicSheet) -> None:
    """Try each part once, so a problem shows up before a long run."""
    print(f"Google Sheet: working. Niches: {', '.join(sheet.niches()) or 'none yet'}")
    ai, reader = _ai(settings, 20), Reader()
    results = ai.search("ISRO scientists who left to start space companies")
    if not results:
        raise AIError("Claude answered, but the web search returned nothing. Try again.")
    print(f"Claude and web search: working. {len(results)} pages found")
    pages = [p for p in (reader.open(r.url) for r in results) if p]
    print(f"Opening pages: {len(pages)} of {len(results)} opened{_failures(reader)}")
    print(f"Cost of this check: about ₹{ai.rupees:.1f}")
    if not pages:
        raise AIError("No page could be opened, so nobody could be proven. Check the internet "
                      "connection, or a VPN or firewall, before a long run.")
    print("Everything works.")


class State:
    """What the program remembers between runs, in guestfinder.yaml."""

    def __init__(self, path: Path):
        """Read the file, if there is one."""
        self.path = path
        self.values: dict = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}

    def __getitem__(self, name: str) -> str:
        return self.values.get(name, "")

    def save(self, **values) -> None:
        """Change some values and write the file."""
        self.values.update(values)
        self.path.write_text(yaml.safe_dump(self.values, allow_unicode=True))

    def is_done(self, step: str, niche: str, topic: str) -> bool:
        """Has this step finished for this topic, in the Sheet in use now?"""
        return self._key(niche, topic) in self.values.get(step, [])

    def mark_done(self, step: str, niche: str, topic: str) -> None:
        """Remember that this step finished for this topic."""
        if not self.is_done(step, niche, topic):
            self.save(**{step: [*self.values.get(step, []), self._key(niche, topic)]})

    def _key(self, niche: str, topic: str) -> str:
        return f"{self['sheet_id']} / {topic_key(niche)} / {topic_key(topic)}"


def _ai(settings: Settings, limit: float) -> AI:
    """Claude, with the prices and model from the settings."""
    return AI(settings.anthropic_api_key, settings.claude_model, settings.claude_input_price,
              settings.claude_output_price, limit)


def _matching(topics: list[dict], name: str) -> list[dict]:
    """The topics whose name contains these words."""
    return [t for t in topics if topic_key(name) in topic_key(t["topic"])]


def _row(person: Person) -> dict:
    """A person as a row for either Sheet. Lists become one item per line."""
    return {
        "person": person.name, "topic": person.topic, "who": person.who, "episode": person.episode,
        "check_first": "\n".join(person.check_first), "failed": person.failed,
        "proof": "\n".join(f'"{quote}"\n{url}' for quote, url in person.proof),
        "urls": "\n".join(person.urls), "angles": "\n".join(f"- {a}" for a in person.angles),
        "interviews": "\n".join(person.interviews), "contact": "\n".join(person.contact),
    }


def _summary(ai: AI, reader: Reader, result: str, link: str) -> None:
    """The last lines of a run: what was added, what it cost, and how many pages opened."""
    print(f"\n{result}. Cost: about ₹{ai.rupees:.0f} for {ai.searches} searches and the reading.\n"
          f"Pages: {reader.opened} opened{_failures(reader)}\n{link}")


def _failures(reader: Reader) -> str:
    """Why some pages could not be opened."""
    if not reader.failed:
        return ""
    reasons = ", ".join(f"{reason}: {count}" for reason, count in reader.failed.most_common())
    return f", {sum(reader.failed.values())} not ({reasons})"


if __name__ == "__main__":
    sys.exit(main())
