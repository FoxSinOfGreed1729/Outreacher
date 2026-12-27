"""
The `guests` command.

    guests check                 test the key, the search, page opening and the Sheet
    guests connect <link>        use an existing Guest finder Sheet
    guests new-sheet             or create a fresh one
    guests map "defence"         list the kinds of people in a niche, for you to tick
    guests topics "defence"      find topics on the web, each with one winner: a proven guest
    guests picked                list what you ticked
    guests deeper                profile the winners you ticked and find 2 more people for each topic

Run it from the folder that holds .env, the same folder as `outreach`. It uses
the same Claude key and the same Google sign-in (`outreach login`).
"""

from __future__ import annotations

import argparse
import sys
import traceback
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

import yaml
from googleapiclient.errors import HttpError

from outreach.config import Settings, load_settings
from outreach.google_auth import LoginNeeded, get_credentials

from .ai import RUPEES_PER_DOLLAR, YES_NO, AI, AIError, StopRun, record
from .nichemap import map_niche
from .pages import Reader
from .research import Candidate, Person, Researcher, person_key
from .runlog import LOG_FOLDER, RunLog, send_leftovers, version
from .sheet import BRIEF_TAB, MAP_TAB, NOT_PROVEN, SheetError, ShortlistSheet, TopicSheet, sheet_id_from
from .topics import find_topics, match_groups, topic_key

CONFIG_FILE = "guestfinder.yaml"  # the Sheet IDs, which topics are done and who was proven; not committed
TOPICS = 4  # topics a run adds. Few, so that each one is searched well
KEEP_DAYS = 30  # after this, a person is checked again before their profile is written


def main(argv: list[str] | None = None) -> int:
    """Read the command typed in the terminal and run it. Returns the exit code."""
    parser = argparse.ArgumentParser(prog="guests", description="Find podcast guests, topic first")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="test that everything works, for under a rupee or two")
    c = sub.add_parser("connect", help="use an existing Guest finder Sheet")
    c.add_argument("link", help="the Sheet's link, in quotes")
    sub.add_parser("new-sheet", help="create a new Guest finder Sheet")
    m = sub.add_parser("map", help="list the kinds of people in a niche, for you to tick")
    m.add_argument("niche", help='the broad niche, e.g. "corporate"')
    t = sub.add_parser("topics", help="find topics on the web, each with one proven winner")
    t.add_argument("niche", help='the broad niche, e.g. "corporate"; it becomes the tab name')
    t.add_argument("--count", type=int, default=TOPICS,
                   help=f"how many topics to add (default {TOPICS}); at least one for each kind you ticked")
    t.add_argument("--check", type=int, default=3, metavar="PEOPLE",
                   help="how many people to check for each topic before choosing (default 3)")
    sub.add_parser("picked", help="list what you ticked")
    d = sub.add_parser("deeper", help="profile the winners you ticked and find more people like them")
    d.add_argument("--people", type=int, default=2,
                   help="people wanted per topic besides the winner (default 2)")
    d.add_argument("--again", action="store_true",
                   help="search topics again that were already done, for more people")
    for command in (m, t, d):
        command.add_argument("--limit", type=float, default=500, metavar="RUPEES",
                             help="stop when the run has cost this much (default 500)")
    args = parser.parse_args(argv)
    if not 1 <= getattr(args, "count", 1) <= 30:
        parser.error("--count must be between 1 and 30")
    if not 1 <= getattr(args, "check", 1) <= 10:
        parser.error("--check must be between 1 and 10")
    if getattr(args, "people", 0) < 0:
        parser.error("--people can't be negative")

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
        print("\nStopped. Every finished topic is saved in the Sheet.", file=sys.stderr)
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
        print(f"Created the Sheet: {sheet.link}\nFill in the About the show and Search brief tabs first.")
        return
    if not state["sheet_id"]:
        raise SheetError('No Sheet yet. Run: guests connect "<link>"   or: guests new-sheet')
    sheet = TopicSheet(get_credentials(settings), state["sheet_id"])

    if args.command == "check":
        _check(settings, sheet)
    elif args.command == "map":
        with _logged(settings, sheet, args) as log:
            _map(settings, sheet, args, log)
    elif args.command == "topics":
        with _logged(settings, sheet, args) as log:
            _topics(settings, state, sheet, args, log)
    elif args.command == "picked":
        topics = sheet.picked()
        for topic in topics:
            print(f"- {topic['niche']}: {topic['topic']} ({topic['person'] or 'no winner yet'})")
        print(f"\n{len(topics)} ticked: {sheet.link}")
    elif args.command == "deeper":
        with _logged(settings, sheet, args) as log:
            _deeper(settings, state, sheet, args, log)


@contextmanager
def _logged(settings: Settings, sheet: TopicSheet, args) -> Iterator[RunLog]:
    """Keep a log of a run, and send it to the Sheet however the run ends."""
    folder = settings.path(LOG_FOLDER)
    send_leftovers(folder, sheet)
    log = RunLog(f"{datetime.now():%d %b %Y, %H:%M}", folder)
    options = [f"{name}: {value}" for name, value in vars(args).items() if name != "command"]
    log.add("START", f"guests {args.command}", f"version {version()}",
            [*options, f"model: {settings.claude_model}"])
    try:
        yield log
        log.add("END", f"guests {args.command}", "finished")
    except BaseException as exc:  # including Ctrl+C; it is only noted here and goes on up
        where = traceback.extract_tb(exc.__traceback__)[-3:]
        log.add("STOPPED", type(exc).__name__, exc,
                [f"{Path(f.filename).name}:{f.lineno} {f.name}" for f in where])
        raise
    finally:
        log.send(sheet)


def _start(settings: Settings, sheet: TopicSheet, args, log: RunLog) -> Researcher:
    """Connect to Claude and get ready to research."""
    ai = _ai(settings, args.limit)
    log.cost = lambda: ai.rupees
    log.add("searching with", ai.engine)
    print(f"Searching with {ai.engine}")
    return Researcher(ai, Reader(log=log), sheet.about_show(), log=log)


def _map(settings: Settings, sheet: TopicSheet, args, log: RunLog) -> None:
    """List the kinds of people in a niche in the Niche map tab."""
    niche = sheet.niche_tab(args.niche)
    work = _start(settings, sheet, args, log)
    kinds: list[dict] = []
    try:
        kinds = map_niche(work, niche, [k["kind"] for k in sheet.kinds(niche)])
        sheet.add_kinds(niche, kinds)
        for kind in kinds:
            print(f"- {kind['kind']}: {kind['covers']}")
        if sheet.add_rules(niche):
            print(f"\nAdded a {niche} row to the {BRIEF_TAB} tab, with general rules to edit.")
    finally:
        _summary(work.ai, work.reader, f"{len(kinds)} kind(s) of people added to the {MAP_TAB} tab",
                 sheet.link)
    print(f"Next: tick the kinds you want in the {MAP_TAB} tab, and add your own on the next empty row. "
          f"A run finds {TOPICS} topics, so tick up to {TOPICS}.\n"
          f"Read the rules for {niche} in the {BRIEF_TAB} tab. Then run: guests topics \"{args.niche}\"")
    if niche in sheet.niches() and sheet.is_old(niche):
        print(f"Before that, rename the old {niche} tab, for example to {niche} old.")


def _topics(settings: Settings, state: State, sheet: TopicSheet, args, log: RunLog) -> None:
    """Find topics on the web, then the winner of each, and add them to the niche's tab."""
    tab = sheet.niche_tab(args.niche)
    existing = sheet.topics()
    started = tab in sheet.niches()
    if started and sheet.is_old(tab):
        raise SheetError(f"The {tab} tab is from the earlier version, without winners. Rename it in the "
                         f"Sheet, for example to {tab} old, and run this again. A new {tab} tab is made.")
    brief = sheet.brief(tab)
    if not brief["groups"] and sheet.kinds(tab):
        raise SheetError(f"Nothing is ticked for {tab} in the {MAP_TAB} tab. Tick the kinds of people you "
                         "want, then run this again.")
    count, groups = args.count, brief["groups"]
    if len(groups) > count:
        raise SheetError(
            f"{len(groups)} kinds of people are chosen for {tab}, but this run is for {count} topic(s), "
            "and every kind needs one. Nothing was spent.\n- " + "\n- ".join(groups)
            + f"\nEither untick some in the {MAP_TAB} tab, or shorten Groups to find in the {BRIEF_TAB} "
            f"tab, until {count} or fewer are left. Or search them all, which costs more: "
            f"guests topics \"{args.niche}\" --count {len(groups)}")
    print(_describe(tab, brief))
    log.add("brief", tab, _describe(tab, brief),
            [f"{name}: {line}" for name in ("groups", "must", "never") for line in brief[name]])
    work = _start(settings, sheet, args, log)
    # Going on with a tab skips who is already in it or failed. A niche started again skips nobody.
    skip = {person_key(t["person"]) for t in existing if t["niche"] == tab and t["person"]}
    if started:
        skip |= {person_key(name) for name in sheet.failed(tab)}
    saved: list[dict] = []
    try:
        topics = find_topics(work, tab, count, existing, brief)
        log.send(sheet)
        if not topics:
            print("No new topics were found that fit the brief and aren't in the Sheet already.")
        for topic in topics:
            if len(saved) == count:
                log.add("spare topic", topic["topic"], "not needed, there are enough topics")
                continue
            print(f"\n[{len(saved) + 1} of {count}] {topic['topic']}: {topic['covers']}", flush=True)
            try:
                proven, failed = work.find_best({**brief, **topic}, 1, rounds=2, check=args.check,
                                                skip=skip, known=topic["known"])
            except StopRun:
                raise
            except AIError as exc:
                print(f"  Skipped this topic: {exc}")
                log.add("ERROR", topic["topic"], "topic skipped", exc)
                continue
            sheet.add_record([_record(p, place, log.run, tab) for place, p in enumerate(proven)]
                             + [_record(p, -1, log.run, tab) for p in failed])
            skip |= {person_key(p.name) for p in failed + proven[:1]}
            log.add("winner", topic["topic"], proven[0].name if proven else "NOBODY PROVEN, topic left out")
            log.send(sheet)
            if not proven:
                print("  Nobody could be proven, so this topic is left out.")
                continue
            row = _row(proven[0]) | {
                "topic": topic["topic"], "covers": topic["covers"], "groups": topic["groups"],
                "examples": "\n\n".join(f"{p.name}: {p.episode}\n{p.proof[0][1]}" for p in proven[1:])}
            state.save_people(tab, topic["topic"], proven)  # so the deeper search can start from them
            sheet.add_topics(tab, [row])
            saved.append(row)
            print(f"  Winner: {proven[0].name}. {proven[0].episode}")
            if proven[1:]:
                print(f"  Also proven: {', '.join(p.name for p in proven[1:])}")
            print(f"  Run cost so far: about ₹{work.ai.rupees:.0f}", flush=True)
        _say_groups(work, brief["groups"], saved, log)
    except StopRun:
        _say_groups(None, brief["groups"], saved, log)
        raise
    finally:
        _summary(work.ai, work.reader, f"{len(saved)} topic(s) added to the {tab} tab, each with a winner",
                 sheet.link)
    if saved:
        print("Next: tick the topics you like, then run: guests deeper")


def _describe(niche: str, brief: dict) -> str:
    """The Search brief in use, so a typing mistake in the Sheet shows before the money is spent."""
    if not any(brief.values()):
        return (f"{niche} has no map or brief yet, so the whole niche is searched. For better results, "
                f"run this first: guests map \"{niche}\"")
    return (f"{BRIEF_TAB} for {niche}: {len(brief['groups'])} group(s) to find, {len(brief['must'])} "
            f"thing(s) that must be true, {len(brief['never'])} to leave out")


def _say_groups(work: Researcher | None, groups: list[str], saved: list[dict], log: RunLog) -> None:
    """Say who was found for each group in the brief, so none is dropped silently.

    Without ``work``, because the run has reached its limit, it goes by the topics' own groups.
    """
    if not groups:
        return
    matches = [[i for i, row in enumerate(saved) if group in row["groups"]] for group in groups]
    if work:
        try:
            matches = match_groups(work, groups, [f"{w['person']}. {w['who']} {w['episode']}" for w in saved])
        except StopRun:
            raise
        except AIError:
            pass
    print("\nWinners for each group:")
    for group, found in zip(groups, matches):
        names = [saved[i]["person"] for i in dict.fromkeys(found)]
        winners = ", ".join(names) or "NO STRONG WINNER"
        print(f"- {group}: {winners}")
        log.add("group", group, winners)


def _deeper(settings: Settings, state: State, sheet: TopicSheet, args, log: RunLog) -> None:
    """For each ticked topic, profile its winner and find more people."""
    ticked = sheet.picked()
    if not ticked:
        print(f"Nothing ticked yet. Tick some topics first: {sheet.link}")
        return
    shortlist = ShortlistSheet(get_credentials(settings), state["shortlist_id"])
    if not state["shortlist_id"]:
        state.save(shortlist_id=shortlist.create())
        print(f"Created the Guest shortlist Sheet: {shortlist.link}")
    work = _start(settings, sheet, args, log)
    done = {person_key(p["person"]) for p in shortlist.people()}
    skip = done | {person_key(p["person"]) for p in ticked + shortlist.unproven()}
    skip |= {person_key(name) for niche in {t["niche"] for t in ticked} for name in sheet.failed(niche)}
    briefs = {niche: sheet.brief(niche) for niche in {t["niche"] for t in ticked}}
    ticked = [t | briefs[t["niche"]] for t in ticked]
    liked = [f"{t['person']}: {t['episode']}" + (f" Their note: {t['notes']}" if t["notes"] else "")
             for t in ticked if t["person"]]
    total = 0
    try:
        for number, topic in enumerate(ticked, 1):
            print(f"\n[{number} of {len(ticked)}] {topic['topic']}", flush=True)
            log.send(sheet)
            log.add("topic", topic["topic"], f"winner: {topic['person'] or 'none yet'}")
            again = state.is_done("deepened", topic["niche"], topic["topic"])
            # Start with the people already proven for this topic: the winner, then the others.
            ready = _proven_before(work, state, topic, 0 if again else args.people)
            for person in ready:
                if person_key(person.name) not in done:
                    print(f"  Profile: {person.name}, already proven", flush=True)
                    shortlist.add_people(topic["topic"], [_row(work.profile(person))])
                    done.add(person_key(person.name))
                    total += 1
            removed = {key for key, p in state.people(topic["niche"], topic["topic"]).items()
                       if p.name not in topic["examples"]}
            skip |= done | removed
            if again and not args.again:
                print("  Already searched. Add --again to look for more people.")
                continue
            want = args.people + 1 - max(len(ready), 1 if topic["person"] else 0)
            if again:
                want = args.people
            if want < 1:
                state.mark_done("deepened", topic["niche"], topic["topic"])
                print(f"  Nobody new needed. Run cost so far: about ₹{work.ai.rupees:.0f}", flush=True)
                continue
            try:
                proven, failed = work.find_best(topic, want, rounds=3, check=max(3, 2 * want), skip=skip,
                                                liked=liked)
            except StopRun:
                raise
            except AIError as exc:
                print(f"  Left this topic for the next run: {exc}")
                log.add("ERROR", topic["topic"], "left for the next run", exc)
                continue
            shortlist.add_unproven([_row(p) for p in failed])
            for person in proven[:want]:
                shortlist.add_people(topic["topic"], [_row(work.profile(person))])
                total += 1
            skip |= {person_key(p.name) for p in failed + proven[:want]}
            if proven[want:]:
                print(f"  Also proven, but not as strong: {', '.join(p.name for p in proven[want:])}")
            state.mark_done("deepened", topic["niche"], topic["topic"])
            print(f"  Saved. Run cost so far: about ₹{work.ai.rupees:.0f}", flush=True)
    finally:
        _summary(work.ai, work.reader, f"{total} profile(s) added", shortlist.link)


def _proven_before(work: Researcher, state: State, topic: dict, others: int) -> list[Person]:
    """
    The topic's winner and up to ``others`` more people the topics run proved. They are not
    searched for or proved again, unless that was over a month ago. Names you remove from the
    Sheet are left out.
    """
    saved = state.people(topic["niche"], topic["topic"])
    people = []
    if topic["person"]:
        winner = saved.get(person_key(topic["person"]))
        people.append(winner or _check_again(work, topic))
    more = [p for key, p in saved.items()
            if key != person_key(topic["person"]) and p.name in topic["examples"]]
    return people + more[:others]


def _check_again(work: Researcher, row: dict) -> Person:
    """Check a winner from the start, for when what was read about them is missing or old."""
    links = [line for line in row["proof"].splitlines() if line.startswith("http")]
    person = work.check(Candidate(row["person"], row["who"], row["episode"],
                                  list(dict.fromkeys(links))), row)
    if person.failed:
        person.who, person.episode, person.proof = row["who"], row["episode"], []
        person.check_first = [f"Could not be proven again this time: {person.failed}.",
                              *row["check_first"].splitlines()]
    return person


def _check(settings: Settings, sheet: TopicSheet) -> None:
    """Try each part once, so a problem shows up before a long run."""
    print(f"Version: {version()}")
    print(f"Google Sheet: working. Niches: {', '.join(sheet.niches()) or 'none yet'}")
    for niche in sheet.briefs():
        print(_describe(niche, sheet.brief(niche)))
    ai, reader = _ai(settings, 20), Reader()
    results = ai.search("ISRO scientists who left to start space companies")
    if not results:
        raise AIError(f"{ai.engine} returned nothing. Try again.")
    print(f"{ai.engine}: working. {len(results)} pages found")
    ai.ask("check", "Answer the question.", "Is the sky blue?", record(yes=YES_NO), effort="low")
    print("Claude: working")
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
        self.values: dict = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}

    def __getitem__(self, name: str) -> str:
        return self.values.get(name, "")

    def save(self, **values) -> None:
        """Change some values and write the file."""
        self.values.update(values)
        self.path.write_text(yaml.safe_dump(self.values, allow_unicode=True), encoding="utf-8")

    def is_done(self, step: str, niche: str, topic: str) -> bool:
        """Has this step finished for this topic, in the Sheet in use now?"""
        return self._key(niche, topic) in self.values.get(step, [])

    def mark_done(self, step: str, niche: str, topic: str) -> None:
        """Remember that this step finished for this topic."""
        if not self.is_done(step, niche, topic):
            self.save(**{step: [*self.values.get(step, []), self._key(niche, topic)]})

    def save_people(self, niche: str, topic: str, people: list[Person]) -> None:
        """Keep what was proven about a topic's people, best first."""
        kept = [{"name": p.name, "who": p.who, "episode": p.episode, "check_first": p.check_first,
                 "proof": [list(pair) for pair in p.proof], "urls": p.urls} for p in people]
        self.save(proven={**self.values.get("proven", {}), self._key(niche, topic): {
            "date": date.today().isoformat(), "people": kept}})

    def people(self, niche: str, topic: str) -> dict[str, Person]:
        """The people proven for a topic in the last month, best first, by normalised name."""
        saved = self.values.get("proven", {}).get(self._key(niche, topic))
        if not saved or (date.today() - date.fromisoformat(saved["date"])).days > KEEP_DAYS:
            return {}
        return {person_key(p["name"]): Person(
            topic=topic, **{**p, "proof": [tuple(pair) for pair in p["proof"]]}) for p in saved["people"]}

    def _key(self, niche: str, topic: str) -> str:
        return f"{self['sheet_id']} / {topic_key(niche)} / {topic_key(topic)}"


def _ai(settings: Settings, limit: float) -> AI:
    """Claude, with the prices and model from the settings."""
    return AI(settings.anthropic_api_key, settings.claude_model, settings.claude_input_price,
              settings.claude_output_price, limit, settings.brave_api_key)


def _row(person: Person) -> dict:
    """A person as a row for either Sheet. Lists become one item per line."""
    return {
        "person": person.name, "topic": person.topic, "who": person.who, "episode": person.episode,
        "check_first": "\n".join(person.check_first), "failed": person.failed,
        "proof": "\n".join(f'"{quote}"\n{url}' for quote, url in person.proof),
        "urls": "\n".join(person.urls), "angles": "\n".join(f"- {a}" for a in person.angles),
        "interviews": "\n".join(person.interviews), "contact": "\n".join(person.contact),
    }


def _record(person: Person, place: int, run: str, niche: str) -> dict:
    """Someone who was checked, as a row of the Search record. ``place`` 0 is the winner, -1 failed."""
    result = NOT_PROVEN if place < 0 else ["Winner", "Second winner"][place] if place < 2 else "Also proven"
    row = _row(person)
    return row | {"run": run, "niche": niche, "result": result, "found_by": "\n".join(person.found_by),
                  "why": row["failed"] or row["check_first"],
                  "episode": ("Unproven: " if place < 0 else "") + row["episode"]}


def _summary(ai: AI, reader: Reader, result: str, link: str) -> None:
    """The last lines of a run: what was added, what it cost, and how many pages opened."""
    reader.log.add("summary", result, f"{ai.searches} searches, {reader.opened} pages opened"
                   + _failures(reader), [f"{step}: ₹{cost * RUPEES_PER_DOLLAR:.1f}"
                                         for step, cost in ai.spent.most_common()])
    steps = ", ".join(f"{step} ₹{cost * RUPEES_PER_DOLLAR:.0f}" for step, cost in ai.spent.most_common(4))
    print(f"\n{result}. Cost: about ₹{ai.rupees:.0f} for {ai.searches} searches and the reading.\n"
          f"Biggest costs: {steps or 'none'}\nPages: {reader.opened} opened{_failures(reader)}\n{link}")


def _failures(reader: Reader) -> str:
    """Why some pages could not be opened."""
    if not reader.failed:
        return ""
    reasons = ", ".join(f"{reason}: {count}" for reason, count in reader.failed.most_common())
    return f", {sum(reader.failed.values())} not ({reasons})"


if __name__ == "__main__":
    sys.exit(main())
