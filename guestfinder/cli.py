"""
The `guests` command.

    guests connect <link>        use an existing Guest finder Sheet
    guests new-sheet             or create a fresh one
    guests topics "corporate"    suggest topics for a niche, in its own tab
    guests picked                list the topics you ticked

Run it from the folder that holds .env, the same folder as `outreach`. It uses
the same Claude key and the same Google sign-in (`outreach login`).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import anthropic
import yaml
from googleapiclient.errors import HttpError

from outreach.config import load_settings
from outreach.google_auth import LoginNeeded, get_credentials

from .sheet import SheetError, TopicSheet, sheet_id_from
from .topics import TopicError, suggest_topics

CONFIG_FILE = "guestfinder.yaml"  # holds only the Sheet ID; not committed


def main(argv: list[str] | None = None) -> int:
    """Read the command typed in the terminal and run it. Returns the exit code."""
    parser = argparse.ArgumentParser(prog="guests", description="Find podcast guests, topic first")
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("connect", help="use an existing Guest finder Sheet")
    c.add_argument("link", help="the Sheet's link, in quotes")
    sub.add_parser("new-sheet", help="create a new Guest finder Sheet")
    t = sub.add_parser("topics", help="suggest topics for a niche")
    t.add_argument("niche", help='the broad niche, e.g. "corporate"; it becomes the tab name')
    t.add_argument("--notes", default="", help="anything specific you want from this niche")
    t.add_argument("--count", type=int, default=12, help="how many topics (default 12)")
    sub.add_parser("picked", help="list the topics you ticked")
    args = parser.parse_args(argv)
    if args.command == "topics" and not 1 <= args.count <= 30:
        parser.error("--count must be between 1 and 30")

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
    except (SheetError, TopicError) as exc:
        print(f"\nError: {exc}", file=sys.stderr)
        return 1
    return 0


def _run(args) -> None:
    """Carry out one command."""
    settings = load_settings(".")
    config = settings.path(CONFIG_FILE)

    if args.command == "connect":
        sheet = TopicSheet(get_credentials(settings), sheet_id_from(args.link))
        niches = sheet.niches()  # also proves the Sheet opens
        _save(config, sheet.sheet_id)
        print(f"Connected. Niches in the Sheet: {', '.join(niches) or 'none yet'}")
        return
    if args.command == "new-sheet":
        sheet = TopicSheet(get_credentials(settings))
        _save(config, sheet.create())
        print(f"Created the Sheet: {_link(sheet)}\nFill in the About the show tab first.")
        return

    sheet_id = (yaml.safe_load(config.read_text()) or {}).get("sheet_id") if config.exists() else ""
    if not sheet_id:
        raise SheetError('No Sheet yet. Run: guests connect "<link>"   or: guests new-sheet')
    sheet = TopicSheet(get_credentials(settings), sheet_id)

    if args.command == "topics":
        if not settings.anthropic_api_key:
            raise TopicError("ANTHROPIC_API_KEY is missing from .env")
        tab = sheet.niche_tab(args.niche)
        client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        topics = suggest_topics(client, settings.claude_model, tab, args.count,
                                sheet.about_show(), sheet.topics(), args.notes)
        if not topics:
            print("No new topics: everything suggested is already in the Sheet.")
            return
        sheet.add_topics(tab, topics)
        for topic in topics:
            print(f"- {topic['topic']}: {topic['covers']}")
        print(f"\nAdded {len(topics)} topic(s) to the {tab} tab. Tick the ones you want: {_link(sheet)}")
    elif args.command == "picked":
        picked = sheet.picked()
        for topic in picked:
            print(f"- {topic['niche']}: {topic['topic']}")
        print(f"\n{len(picked)} topic(s) picked." if picked
              else f"Nothing ticked yet. Tick topics here: {_link(sheet)}")


def _save(config: Path, sheet_id: str) -> None:
    """Remember which Sheet to use."""
    config.write_text(yaml.safe_dump({"sheet_id": sheet_id}))


def _link(sheet: TopicSheet) -> str:
    """The Sheet's web address."""
    return f"https://docs.google.com/spreadsheets/d/{sheet.sheet_id}"


if __name__ == "__main__":
    sys.exit(main())
