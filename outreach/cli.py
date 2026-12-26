"""
The `outreach` command.

    outreach login                  sign in to Google (once a week)
    outreach init-sheet             create the Google Sheet with starter content
    outreach find --all             find and vet people for every niche
    outreach niches                 list the niches and their short codes
    outreach refresh                rebuild email previews from the Fact sheet, no AI used
    outreach confirm --niche CORP   confirm vetted people on their company websites
    outreach find --niche CORP      one niche, by its code from the Briefs tab
    outreach find --niche CORP,DEF  several niches
    outreach find --niche CORP --revet   vet the same people again
    outreach sync                   read the picks and approvals, refresh the Sheet
    outreach rescore --niche CORP   update scores to match the host's picks so far
    outreach test --to you@x.com    send one test invitation to yourself
    outreach check                  check replies and send one due email, once
    outreach run                    keep running: send, follow up, handle replies
    outreach status                 counts by stage and AI spend so far

Run every command from the folder that holds config.yaml and .env.
"""

from __future__ import annotations

import argparse
import logging
import re
import sys
from pathlib import Path

from .config import load_settings
from .google_auth import LoginNeeded, login
from .pipeline import Pipeline
from .sheet import Sheet


def main(argv: list[str] | None = None) -> int:
    """Read the command typed in the terminal and run the matching step. Returns the exit code."""
    parser = argparse.ArgumentParser(prog="outreach", description="Podcast guest outreach pilot")
    parser.add_argument("-v", "--verbose", action="store_true", help="show more detail")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("login", help="sign in to Google")
    sub.add_parser("init-sheet", help="create the Google Sheet with starter content")
    f = sub.add_parser("find", help="find and vet people")
    group = f.add_mutually_exclusive_group(required=True)
    group.add_argument("--niche", help="a niche's Code from the Briefs tab (or its full name); "
                                          "several with commas, e.g. CORP,DEF")
    group.add_argument("--all", action="store_true", help="every niche in the Briefs tab")
    f.add_argument("--replan", action="store_true", help="redo the searches for the niche")
    f.add_argument("--revet", action="store_true",
                   help="vet again everyone already vetted, except people the host picked")
    c = sub.add_parser("confirm", help="confirm already-vetted people on their company websites")
    cg = c.add_mutually_exclusive_group(required=True)
    cg.add_argument("--niche", help="a niche's Code (or several, e.g. CORP,DEF)")
    cg.add_argument("--all", action="store_true", help="every niche")
    r = sub.add_parser("rescore", help="update the scores of undecided people to match the host's picks")
    rg = r.add_mutually_exclusive_group(required=True)
    rg.add_argument("--niche", help="a niche's Code (or several, e.g. CORP,DEF)")
    rg.add_argument("--all", action="store_true", help="every niche")
    sub.add_parser("niches", help="list the niches in the Briefs tab and their codes")
    sub.add_parser("sync", help="read picks and approvals, and refresh the Sheet")
    sub.add_parser("refresh", help="like sync, but never uses AI: only rebuilds the email "
                                   "previews from the Fact sheet and templates")
    t = sub.add_parser("test", help="send one test invitation to yourself")
    t.add_argument("--to", required=True, help="an address of yours to receive the test")
    sub.add_parser("check", help="check replies and send one due email, once")
    sub.add_parser("run", help="keep running until stopped with Ctrl+C")
    sub.add_parser("status", help="show progress and spend")

    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s  %(message)s", datefmt="%H:%M:%S")
    # Keep library chatter out of the normal output.
    for noisy in ("googleapiclient", "httpx", "httpcore", "anthropic", "google_genai", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    if not args.verbose:
        # Some libraries log every web request; hide those lines unless -v is used.
        for handler in logging.getLogger().handlers:
            handler.addFilter(lambda record: not record.getMessage().startswith("HTTP Request:"))

    settings = load_settings(".")
    try:
        if args.command == "login":
            login(settings)
            print("Signed in to Google. The sign-in lasts about 7 days.")
        elif args.command == "init-sheet":
            sheet_id = Sheet(settings).create()
            _save_sheet_id(sheet_id)
            print(f"Created the Sheet: https://docs.google.com/spreadsheets/d/{sheet_id}")
            print("Its ID was saved in config.yaml. Fill in the Fact sheet tab next.")
        elif args.command == "find":
            Pipeline(settings).find(niche=args.niche, replan=args.replan, revet=args.revet)
        elif args.command == "confirm":
            Pipeline(settings).confirm(niche=args.niche)
        elif args.command == "rescore":
            Pipeline(settings).rescore(niche=args.niche)
        elif args.command == "niches":
            print(Pipeline(settings).niches())
        elif args.command == "sync":
            Pipeline(settings).sync()
        elif args.command == "refresh":
            Pipeline(settings).sync(use_ai=False)
        elif args.command == "test":
            Pipeline(settings).send_test(args.to)
            print(f"Test invitation sent to {args.to}. Reply to it, then run: outreach check")
        elif args.command == "check":
            Pipeline(settings).tick(check_replies=True)
        elif args.command == "run":
            Pipeline(settings).run_forever()
        elif args.command == "status":
            print(Pipeline(settings).status())
    except LoginNeeded as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\nStopped.")
    except Exception as exc:
        if args.verbose:
            raise
        print(f"\nError: {exc}\n(Run again with -v for full details.)", file=sys.stderr)
        return 1
    return 0


def _save_sheet_id(sheet_id: str) -> None:
    """Write the new Sheet's ID into config.yaml, keeping your comments and other settings."""
    path = Path("config.yaml")
    text = path.read_text() if path.exists() else ""
    line = f'sheet_id: "{sheet_id}"'
    if re.search(r"^sheet_id:.*$", text, flags=re.M):
        text = re.sub(r"^sheet_id:.*$", line, text, count=1, flags=re.M)
    else:
        text = f"{line}\n{text}"
    path.write_text(text)


if __name__ == "__main__":
    sys.exit(main())
