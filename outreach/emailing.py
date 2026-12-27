"""
Writing and sending emails.

Writer  (Claude Haiku) adds the custom part to your standard template: a
        respectful greeting ("Dr. Sharma") and one or two sentences about
        something real the person has done, taken only from their vetted
        evidence. It also drafts a short LinkedIn message for people with no
        email, for you to send by hand.

Sender  sends one email at a time, only between the configured hours, at
        most ``daily_send_limit`` per day, with a random 20 to 40 minute gap
        between sends. Follow-ups go out on the configured days after the
        first email, inside the same email thread, and stop as soon as the
        person replies.
"""

from __future__ import annotations

import logging
import random
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .config import Settings
from .db import Database, loads, now_iso
from .gmail import Gmail
from .llm import AIError, Claude

log = logging.getLogger(__name__)

# Kinds of outgoing email that count towards the daily limit.
COUNTED_KINDS = ("first", "followup", "referral_first", "later_followup")


class SetupIncomplete(RuntimeError):
    """The Sheet still has FILL IN placeholders or a missing template."""


# ---------------------------------------------------------------------------
# Templates
# ---------------------------------------------------------------------------
class _KeepMissing(dict):
    """Leaves unknown {placeholders} visible instead of crashing."""

    def __missing__(self, key: str) -> str:
        """Called for a placeholder with no value: put the placeholder back unchanged."""
        return "{" + key + "}"


def render(text: str, values: dict) -> str:
    """Fill a template's {placeholders} with values; unknown ones stay visible."""
    return text.format_map(_KeepMissing(values))


def check_setup(facts: dict, templates: dict) -> None:
    """Refuse to send anything while the Sheet still has starter placeholders."""
    unfilled = [k for k, v in facts.items() if "FILL IN" in v]
    if unfilled:
        raise SetupIncomplete("Fill in these rows of the Fact sheet tab first: " + ", ".join(unfilled))
    needed = ["first_email", "followup_1", "followup_2", "holding_reply_yes", "thank_you_no",
              "later_ack", "referral_ack", "referral_first_email"]
    missing = [k for k in needed if k not in templates]
    if missing:
        raise SetupIncomplete("Missing templates in the Templates tab: " + ", ".join(missing))


def template_values(person, facts: dict, **extra) -> dict:
    """Collect every value a template may use: the Fact sheet plus this person's details."""
    values = dict(facts)
    values.update(greeting_name=person["greeting_name"] or person["name"],
                  name=person["name"], personal_line=person["personal_line"] or "",
                  conversation_topic=_get(person, "conversation_topic") or "about your work and the story behind it")
    values.update(extra)
    return values


def _get(person, key: str) -> str:
    """Read an optional column, which older rows or test fixtures may not have."""
    try:
        return person[key] or ""
    except (IndexError, KeyError):
        return ""


# ---------------------------------------------------------------------------
# Writer
# ---------------------------------------------------------------------------
WRITER_SYSTEM = """You help write a warm, polite invitation from an Indian podcast to a
potential guest. You write only a few small parts; the rest is a fixed template.
The email should read like a real person wrote it to this one guest, not like
a template, and should be respectful and gracious rather than matter-of-fact.

1. greeting_name: how to address them respectfully in an Indian professional
   email, e.g. "Dr. Sharma", "Prof. Iyer", "Lt Gen Singh", "Ms. Rao",
   "Mr. Menon". Use a rank or title only if the evidence shows it.
2. personal_line: one or two sentences, in the first person, that pick ONE
   specific, real thing they did (an interview, talk, book, article, company,
   milestone) and respond to it sincerely, e.g. "I recently came across your
   TV conversation around Kite Aerospace's launch, and it was wonderful to hear how
   your team has built India's private orbital launch capability from the
   ground up." Use only the evidence given. Do not list several sources, do
   not say things were "widely reported", do not claim the sender has followed
   them for years, no flattery, no exclamation marks. Never invent or exaggerate.
   It follows "I hope this note finds you well." so do not greet them again.
3. conversation_topic: what the conversation would be about, starting with
   "about", fitting the sentence "We would be truly honoured if you would
   consider joining [host] for a conversation ___." e.g. "about that journey
   and what it means for India's space sector".
4. linkedin_message: a LinkedIn connection note under 280 characters, warm
   and polite, that says who we are and invites them, using the same real detail."""

WRITER_SCHEMA = {
    "type": "object",
    "properties": {
        "greeting_name": {"type": "string"},
        "personal_line": {"type": "string"},
        "conversation_topic": {"type": "string"},
        "linkedin_message": {"type": "string"},
    },
    "required": ["greeting_name", "personal_line", "conversation_topic", "linkedin_message"],
    "additionalProperties": False,
}


def write_personal_parts(db: Database, claude: Claude, person_id: int, facts: dict) -> None:
    """Ask Claude for this person's greeting, personal line and LinkedIn draft, and save them."""
    p = db.person(person_id)
    prompt = (f"Person: {p['name']}, {p['role']} at {p['organisation']}\n"
              f"Why they fit: {p['reason']}\n"
              f"Evidence: {p['evidence_json']}\n"
              f"Appearances: {p['appearances_json']}\n\n"
              f"Podcast: {facts.get('show_name', '')}, hosted by {facts.get('host_name', '')}, "
              f"about {facts.get('show_topics', '')}.")
    try:
        out = claude.json(purpose="writer", system=WRITER_SYSTEM, prompt=prompt,
                          schema=WRITER_SCHEMA, effort="low", max_tokens=3000)
    except AIError as exc:
        log.warning("  could not write email for %s: %s", p["name"], exc)
        return
    db.update_person(person_id, greeting_name=out["greeting_name"].strip(),
                     personal_line=out["personal_line"].strip(),
                     conversation_topic=out["conversation_topic"].strip(),
                     linkedin_draft=out["linkedin_message"].strip())


def first_email(person, facts: dict, templates: dict, referrer: str = "") -> tuple[str, str]:
    """
    The first email for this person as (subject, body), exactly as it will be
    sent. If you edited the preview in the Sheet, your version is used.
    """
    key = "referral_first_email" if person["referred_by"] else "first_email"
    t = templates[key]
    values = template_values(person, facts, referrer_name=referrer)
    subject = person["custom_subject"] or render(t["Subject"], values)
    body = person["custom_body"] or render(t["Body"], values)
    return subject, body


def preview(person, facts: dict, templates: dict, referrer: str = "") -> str:
    """The first email exactly as it will be sent, shown as "Subject: ..." then the body."""
    if not person["personal_line"]:
        return ""
    key = "referral_first_email" if person["referred_by"] else "first_email"
    if key not in templates:
        return ""
    subject, body = first_email(person, facts, templates, referrer)
    return f"Subject: {subject}\n\n{body}"


def parse_preview(text: str) -> tuple[str, str]:
    """Split a preview cell back into (subject, body). Subject is "" if the line is missing."""
    text = (text or "").replace("\r\n", "\n").strip()
    if text.lower().startswith("subject:"):
        first, _, rest = text.partition("\n")
        return first[len("subject:"):].strip(), rest.strip()
    return "", text


# ---------------------------------------------------------------------------
# Sender
# ---------------------------------------------------------------------------
class Sender:
    """Sends first emails and follow-ups, following the pacing rules in config.yaml."""
    def __init__(self, settings: Settings, db: Database, gmail: Gmail):
        """Keep the settings, database and Gmail connection, and the local time zone."""
        self.s = settings
        self.db = db
        self.gmail = gmail
        self.tz = ZoneInfo(settings.timezone)

    # --- pacing rules ------------------------------------------------------
    def can_send_now(self, now: datetime | None = None) -> tuple[bool, str]:
        """Check the time window, the daily limit and the random gap."""
        now = now or datetime.now(timezone.utc)
        local = now.astimezone(self.tz)
        if not (self.s.send_window_start <= local.hour < self.s.send_window_end):
            return False, "outside sending hours"
        if self.sent_today(now) >= self.s.daily_send_limit:
            return False, "daily limit reached"
        next_at = self.db.get_kv("next_send_at")
        if next_at and now < datetime.fromisoformat(next_at):
            return False, "waiting for the gap between emails"
        return True, ""

    def sent_today(self, now: datetime) -> int:
        """How many counted emails (first emails and follow-ups) went out since local midnight."""
        local_midnight = now.astimezone(self.tz).replace(hour=0, minute=0, second=0, microsecond=0)
        since = local_midnight.astimezone(timezone.utc).isoformat(timespec="seconds")
        marks = ",".join("?" * len(COUNTED_KINDS))
        row = self.db.one(f"SELECT COUNT(*) AS n FROM messages WHERE direction = 'out' "
                          f"AND kind IN ({marks}) AND at >= ?", (*COUNTED_KINDS, since))
        return row["n"]

    def _set_next_gap(self, now: datetime) -> None:
        """Pick a random wait of 20 to 40 minutes before the next email may go out."""
        gap = random.uniform(self.s.min_gap_minutes, self.s.max_gap_minutes)
        self.db.set_kv("next_send_at", (now + timedelta(minutes=gap)).isoformat(timespec="seconds"))

    # --- what to send next -------------------------------------------------
    def next_due(self, now: datetime | None = None):
        """
        The next email to send, as (person row, kind), or None.
        Order: follow-ups that are due, then "try me later" nudges, then
        first emails (referrals first, then by fit score).
        """
        now_s = (now or datetime.now(timezone.utc)).isoformat(timespec="seconds")
        row = self.db.one("SELECT * FROM people WHERE stage = 'emailed' AND next_followup_at IS NOT NULL "
                          "AND next_followup_at <= ? ORDER BY next_followup_at LIMIT 1", (now_s,))
        if row:
            return row, "followup"
        row = self.db.one("SELECT * FROM people WHERE stage = 'later' AND next_followup_at IS NOT NULL "
                          "AND next_followup_at <= ? ORDER BY next_followup_at LIMIT 1", (now_s,))
        if row:
            return row, "later_followup"
        row = self.db.one("SELECT * FROM people WHERE stage = 'approved' AND email_verified = 1 "
                          "AND personal_line IS NOT NULL AND personal_line != '' "
                          "ORDER BY (referred_by IS NULL), fit_score DESC LIMIT 1")
        if row:
            return row, "referral_first" if row["referred_by"] else "first"
        return None

    def send_next(self, facts: dict, templates: dict, *, force: bool = False) -> str | None:
        """Send at most one due email. Returns a short description, or None."""
        now = datetime.now(timezone.utc)
        if not force:
            ok, _why = self.can_send_now(now)
            if not ok:
                return None
        due = self.next_due(now)
        if not due:
            return None
        person, kind = due
        if kind in ("first", "referral_first"):
            self.send_first(person, kind, facts, templates)
        else:
            self.send_followup(person, kind, facts, templates)
        self._set_next_gap(now)
        return f"{kind} to {person['name']}"

    # --- the actual sends --------------------------------------------------
    def send_first(self, person, kind: str, facts: dict, templates: dict) -> None:
        """Send the first invitation (or a referral invitation) and schedule the first follow-up."""
        referrer = self.db.person(person["referred_by"])["name"] if person["referred_by"] else ""
        subject, body = first_email(person, facts, templates, referrer)
        msg_id, thread_id = self.gmail.send(to=person["email"], subject=subject, body=body,
                                            from_name=facts.get("sender_name", ""))
        self.db.add_message(person["id"], "out", kind, gmail_message_id=msg_id,
                            gmail_thread_id=thread_id, subject=subject, body=body)
        first_at = datetime.now(timezone.utc)
        self.db.update_person(
            person["id"], stage="emailed", gmail_thread_id=thread_id, first_sent_at=now_iso(),
            next_followup_at=self._followup_time(first_at, 0))
        log.info("Sent first email to %s <%s>", person["name"], person["email"])

    def send_followup(self, person, kind: str, facts: dict, templates: dict) -> None:
        """Send the next follow-up, or the agreed 'later' nudge, inside the existing thread."""
        if kind == "later_followup":
            key = "followup_1"
        else:
            key = f"followup_{person['followups_sent'] + 1}"
        t = templates[key]
        body = render(t["Body"], template_values(person, facts))
        self.reply_in_thread(person, body, kind, facts)

        if kind == "later_followup":
            # The one agreed nudge is done; no further automatic follow-ups.
            self.db.update_person(person["id"], stage="emailed", next_followup_at=None)
        else:
            n = person["followups_sent"] + 1
            first = datetime.fromisoformat(person["first_sent_at"])
            self.db.update_person(person["id"], followups_sent=n,
                                  next_followup_at=self._followup_time(first, n))
        log.info("Sent %s to %s", kind, person["name"])

    def reply_in_thread(self, person, body: str, kind: str, facts: dict) -> None:
        """Send ``body`` as a reply to the latest message in the person's thread."""
        thread = self.gmail.thread(person["gmail_thread_id"])
        last = thread[-1]
        original_subject = thread[0].subject
        subject = original_subject if original_subject.lower().startswith("re:") else f"Re: {original_subject}"
        to = person["email"]
        msg_id, thread_id = self.gmail.send(to=to, subject=subject, body=body,
                                            from_name=facts.get("sender_name", ""),
                                            thread_id=person["gmail_thread_id"],
                                            in_reply_to=last.message_id_header)
        self.db.add_message(person["id"], "out", kind, gmail_message_id=msg_id,
                            gmail_thread_id=thread_id, subject=subject, body=body)

    def _followup_time(self, first: datetime, followups_done: int) -> str | None:
        """When follow-up number ``followups_done + 1`` is due, or None if no more."""
        days = self.s.followup_days
        if followups_done >= len(days):
            return None
        return (first + timedelta(days=days[followups_done])).isoformat(timespec="seconds")


def strip_signature_markers(text: str) -> str:
    """Tidy blank lines left by empty placeholders."""
    return re.sub(r"\n{3,}", "\n\n", text).strip()
