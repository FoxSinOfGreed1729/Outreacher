"""
The pipeline: one object that runs each step of the pilot.

The command line (cli.py) only calls methods on ``Pipeline``. A future GUI or
web API can call exactly the same methods, which is what keeps the logic and
the interface separate.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

from .alerts import Alerter
from .config import Settings
from .db import Database
from .emailing import Sender, check_setup, write_personal_parts
from .finding import find_people, plan_niche
from .gmail import Gmail
from .llm import Claude, Gemini
from .replies import ReplyHandler
from .sheet import Sheet
from .sync import (pull_approvals, pull_reviews, push_activity, push_all_found,
                   push_candidates)
from .taste import rescore, taste_text
from .confirming import confirm_on_company_site
from .vetting import find_contact, look_up_profile, vet_person

log = logging.getLogger(__name__)


class Pipeline:
    """Runs each step of the pilot. The CLI, and later a GUI, call only this class."""
    def __init__(self, settings: Settings):
        """Open the database. AI and Google connections are made later, when first needed."""
        self.s = settings
        self.db = Database(settings.path(settings.database_file))
        # Services are created only when first needed, so `outreach status`
        # works without API keys and `outreach login` works without a token.
        self._claude = self._gemini = self._gmail = self._sheet = None

    # --- lazily created services -------------------------------------------
    @property
    def claude(self) -> Claude:
        """The Claude connection, created on first use."""
        self._claude = self._claude or Claude(self.s, self.db)
        return self._claude

    @property
    def gemini(self) -> Gemini:
        """The Gemini connection, created on first use."""
        self._gemini = self._gemini or Gemini(self.s, self.db)
        return self._gemini

    @property
    def gmail(self) -> Gmail:
        """The Gmail connection, created on first use."""
        self._gmail = self._gmail or Gmail(self.s)
        return self._gmail

    @property
    def sheet(self) -> Sheet:
        """The Google Sheet connection, created on first use."""
        if self._sheet is None:
            if not self.s.sheet_id:
                raise RuntimeError("sheet_id is empty in config.yaml. Run: outreach init-sheet")
            self._sheet = Sheet(self.s)
        return self._sheet

    # --- step 1: finding and vetting --------------------------------------
    def find(self, niche: str | None = None, replan: bool = False, revet: bool = False) -> None:
        """
        Plan, search and vet one niche (or all niches in the Briefs tab), then list
        everyone in All found for the host to choose from. Nobody is shortlisted here.
        Never sends email. ``replan`` redoes the searches; ``revet`` vets again
        everyone already vetted in the niche, except people the host picked.
        """
        briefs = self.sheet.niche_briefs(niche) if niche else self.sheet.briefs()
        pull_approvals(self.db, self.sheet)  # so the newest picks guide this search
        taste_rows = self.sheet.taste()

        for brief in briefs:
            name = brief["Niche"].strip()
            log.info("=== %s ===", name)
            cid = self.db.upsert_campaign(name, brief)
            camp = self.db.campaign(cid)
            taste = taste_text(self.db, taste_rows, brief, cid)

            if replan or not camp["queries_json"]:
                queries = plan_niche(self.db, self.claude, cid, self.s.searches_per_niche, taste)
                log.info("Planner wrote %d searches", len(queries))
                new = find_people(self.db, self.gemini, cid, self.s.company_lookups)
                log.info("Finder found %d new people", new)
            else:
                log.info("Searches already done for this niche (use --replan to redo)")

            if revet:
                # Send already-vetted (but not picked) people back to vetting.
                self.db.execute("UPDATE people SET stage = 'found' WHERE campaign_id = ? "
                                "AND stage IN ('vetted', 'rejected')", (cid,))
            todo = self.db.people("campaign_id = ? AND stage = 'found'", (cid,))
            # Look everyone up first (website, LinkedIn link, interviews), so the
            # vetter has real pages to read. Each person is looked up once.
            for i, p in enumerate(todo, 1):
                flag = f"profile_looked_up:{p['id']}"
                if self.db.get_kv(flag):
                    continue
                log.info("Looking up %d/%d: %s", i, len(todo), p["name"])
                look_up_profile(self.db, self.gemini, p["id"])
                self.db.set_kv(flag, "1")
                self.db.set_kv(f"contact_searched:{p['id']}", "1")  # the lookup covers contact details
            for i, p in enumerate(todo, 1):
                log.info("Vetting %d/%d: %s", i, len(todo), p["name"])
                vet_person(self.db, self.claude, p["id"], self.s.max_pages_per_person, taste)
                self.db.execute("DELETE FROM kv WHERE key = ?", (f"site_checked:{p['id']}",))
            self._confirm_niche(cid)

        self.sync()
        self._log_find_summary([b["Niche"].strip() for b in briefs])

    def _confirm_niche(self, cid: int) -> int:
        """
        For everyone not yet confirmed, read their company's own About, Team
        and News pages to confirm them (plain download; a small AI call only
        when their name is found). Each person is checked once per vetting.
        """
        people = self.db.people(
            "campaign_id = ? AND stage IN ('vetted', 'shortlisted', 'approved') "
            "AND COALESCE(verification, '') != 'confirmed' AND gmail_thread_id IS NULL",
            (cid,))
        confirmed = 0
        for i, p in enumerate(people, 1):
            flag = f"site_checked:{p['id']}"
            if self.db.get_kv(flag):
                continue
            log.info("Checking company site %d/%d: %s", i, len(people), p["name"])
            confirmed += confirm_on_company_site(self.db, self.claude, p["id"])
            self.db.set_kv(flag, "1")
        if people:
            log.info("Confirmed %d more on their company sites", confirmed)
        return confirmed

    def confirm(self, niche: str | None = None) -> None:
        """
        `outreach confirm`: run the company-site check on people already vetted,
        without vetting them again, then refresh the Sheet.
        """
        briefs = self.sheet.niche_briefs(niche) if niche else self.sheet.briefs()
        for brief in briefs:
            camp = self.db.one("SELECT id FROM campaigns WHERE niche = ?", (brief["Niche"].strip(),))
            if not camp:
                log.info("=== %s === not searched yet; run outreach find first", brief["Niche"].strip())
                continue
            log.info("=== %s ===", brief["Niche"].strip())
            self._confirm_niche(camp["id"])
        self.sync()

    def rescore(self, niche: str | None = None) -> None:
        """
        `outreach rescore`: after the host has made picks, update the scores of
        everyone still undecided. No searches and no page reading.
        """
        briefs = self.sheet.niche_briefs(niche) if niche else self.sheet.briefs()
        pull_approvals(self.db, self.sheet)
        rows = self.sheet.taste()
        for brief in briefs:
            camp = self.db.one("SELECT id FROM campaigns WHERE niche = ?", (brief["Niche"].strip(),))
            if not camp:
                continue
            n = rescore(self.db, self.claude, camp["id"], taste_text(self.db, rows, brief, camp["id"]))
            log.info("%s: %d undecided people scored again", brief["Niche"].strip(), n)
        self.sync()

    def _log_find_summary(self, niches: list[str]) -> None:
        """Say plainly what the run produced, per niche, and where to look."""
        for name in niches:
            camp = self.db.one("SELECT id FROM campaigns WHERE niche = ?", (name,))
            if not camp:
                continue
            counts = {r["stage"]: r["n"] for r in self.db.all(
                "SELECT stage, COUNT(*) AS n FROM people WHERE campaign_id = ? GROUP BY stage",
                (camp["id"],))}
            picked = self.db.one("SELECT COUNT(*) AS n FROM people WHERE campaign_id = ? AND pick = 'yes'",
                                 (camp["id"],))["n"]
            log.info("Summary for %s: %d found, %d picked by the host so far, %d set aside "
                     "(a different person, or excluded by the brief).", name, sum(counts.values()),
                     picked, counts.get("rejected", 0))
        log.info("Everyone is in the All found tab. Mark Yes or No under His pick, then run "
                 "`outreach sync` to move the Yes people to Candidates. No emails were sent.")

    def niches(self) -> str:
        """List the niches in the Briefs tab with their codes."""
        lines = [f"{(b.get('Code') or '-'):<8} {b['Niche'].strip()}" for b in self.sheet.briefs()]
        return "Code     Niche\n" + "\n".join(lines)

    # --- step 2: your approvals and the email previews --------------------
    def sync(self, use_ai: bool = True) -> None:
        """
        Read your ticks, write the custom email lines, and refresh the Sheet.
        With ``use_ai=False`` (`outreach refresh`) no AI or search is called at
        all: it only saves your ticks, reasons and edits, and rebuilds the email
        previews from the current Fact sheet and Templates tab, reusing the
        lines the AI already wrote.
        """
        changed = pull_approvals(self.db, self.sheet)
        if changed:
            log.info("%d pick or approval change(s) read from the Sheet", changed)
        if not use_ai:
            facts = self.sheet.facts()
            templates = self.sheet.templates()
            edits = pull_reviews(self.db, self.sheet, facts, templates)
            if edits:
                log.info("%d edited email(s) read from the Sheet; your versions will be sent", edits)
            waiting = self.db.people("stage IN ('shortlisted', 'approved') AND "
                                     "(personal_line IS NULL OR personal_line = '')")
            if waiting:
                log.info("%d person(s) have no custom line yet, so no preview; run `outreach sync` "
                         "to have the AI write them", len(waiting))
            self._push_all(facts, templates)
            log.info("Sheet refreshed without using AI.")
            return
        # Contact lookup for anyone shortlisted without a confirmed email, such as
        # people you added from the All found tab. Each person is searched once.
        for p in self.db.people("stage = 'shortlisted' AND email_verified = 0"):
            flag = f"contact_searched:{p['id']}"
            if self.db.get_kv(flag):
                continue
            log.info("Looking for contact details: %s", p["name"])
            find_contact(self.db, self.gemini, p["id"])
            self.db.set_kv(flag, "1")
        facts = self.sheet.facts()
        templates = self.sheet.templates()
        edits = pull_reviews(self.db, self.sheet, facts, templates)
        if edits:
            log.info("%d edited email(s) read from the Sheet; your versions will be sent", edits)
        # Also rewrites lines made in the older, more template-like style (no
        # conversation topic yet) for people you have ticked Approve, as long as
        # the email is unsent and you have not edited it. Unticked people keep
        # theirs until you tick them.
        for p in self.db.people("stage IN ('shortlisted', 'approved') AND "
                                "((personal_line IS NULL OR personal_line = '') OR "
                                "(stage = 'approved' AND conversation_topic IS NULL AND gmail_thread_id IS NULL "
                                "AND (custom_body IS NULL OR custom_body = '') AND referred_by IS NULL))"):
            log.info("Writing the custom line for %s", p["name"])
            write_personal_parts(self.db, self.claude, p["id"], facts)
        self._push_all(facts, templates)

    def _push_all(self, facts: dict, templates: dict) -> None:
        """Rewrite the Candidates, Activity and All found tabs from the database."""
        push_candidates(self.db, self.sheet, facts, templates)
        push_activity(self.db, self.sheet)
        push_all_found(self.db, self.sheet)

    # --- step 3: sending and replies --------------------------------------
    def tick(self, check_replies: bool) -> None:
        """One pass of the main loop: maybe check replies, maybe send one email."""
        facts = self.sheet.facts()
        templates = self.sheet.templates()
        check_setup(facts, templates)
        sender = Sender(self.s, self.db, self.gmail)
        if check_replies:
            handler = ReplyHandler(self.s, self.db, self.gmail, self.claude, sender,
                                   Alerter(self.s, self.db, self.gmail))
            n = handler.check_all(facts, templates)
            if n:
                log.info("Handled %d new repl%s", n, "y" if n == 1 else "ies")
        sent = sender.send_next(facts, templates)
        if sent:
            log.info("Sent: %s", sent)

    def run_forever(self) -> None:
        """
        The main loop for `outreach run`. Every minute it may send one email
        (pacing rules permitting); every ``reply_check_minutes`` it checks for
        replies and refreshes the Sheet. Stop it with Ctrl+C.
        """
        last_check = 0.0
        log.info("Running. Leave this window open; press Ctrl+C to stop.")
        while True:
            due = time.time() - last_check >= self.s.reply_check_minutes * 60
            try:
                if due:
                    self.sync()
                self.tick(check_replies=due)
            except KeyboardInterrupt:
                raise
            except Exception as exc:  # keep running through one-off errors
                log.error("Problem in this pass (will retry): %s", exc)
                if "outreach login" in str(exc) or "Fill in" in str(exc) or "Missing templates" in str(exc):
                    raise
            if due:
                last_check = time.time()
            time.sleep(60)

    # --- testing ------------------------------------------------------------
    def send_test(self, to: str) -> None:
        """Send the full first email to your own address, ignoring hours and limits."""
        facts = self.sheet.facts()
        templates = self.sheet.templates()
        check_setup(facts, templates)
        cid = self.db.upsert_campaign("TEST", {"Niche": "TEST"})
        self.db.execute(
            "INSERT OR IGNORE INTO people (campaign_id, name, name_key, stage, email, email_verified, "
            "greeting_name, personal_line, fit_score, updated_at) VALUES "
            "(?, 'Test Guest', 'test guest', 'approved', ?, 1, 'Dr. Test', "
            "'I recently read your work on the history of Indian space research and found it "
            "fascinating.', 100, ?)", (cid, to.lower(), datetime.now(timezone.utc).isoformat()))
        person = self.db.one("SELECT * FROM people WHERE campaign_id = ? AND name_key = 'test guest'", (cid,))
        if person["gmail_thread_id"]:
            raise RuntimeError("A test email was already sent. Reply to it, then run "
                               "`outreach check` to see how the reply is handled.")
        Sender(self.s, self.db, self.gmail).send_first(person, "first", facts, templates)
        # No automatic follow-ups for the test address.
        self.db.update_person(person["id"], next_followup_at=None)

    # --- reporting ----------------------------------------------------------
    def status(self) -> str:
        """A short text report: people per niche and stage, and AI spend so far."""
        lines = ["People by stage:"]
        for r in self.db.all("SELECT c.niche, p.stage, COUNT(*) AS n FROM people p JOIN campaigns c "
                             "ON c.id = p.campaign_id GROUP BY c.niche, p.stage ORDER BY c.niche, p.stage"):
            lines.append(f"  {r['niche']:<28} {r['stage']:<14} {r['n']}")
        no_email = self.db.one("SELECT COUNT(*) AS n FROM people WHERE stage = 'approved' "
                               "AND email_verified = 0")["n"]
        if no_email:
            lines.append(f"\n{no_email} approved people have no confirmed email: message them on "
                         "LinkedIn using the draft in the Sheet.")
        u = self.db.one("SELECT COALESCE(SUM(est_cost_usd), 0) AS usd, COALESCE(SUM(searches), 0) AS s "
                        "FROM usage")
        lines.append(f"\nEstimated AI spend so far: ${u['usd']:.2f} (about Rs {u['usd'] * 92:.0f}); "
                     f"Google searches used: {u['s']}")
        return "\n".join(lines)
