"""
Reading and answering replies.

Every few minutes the Inbox watcher opens each email thread the program
started and looks for new messages. For each new reply:

1. Any reply stops all automatic follow-ups to that person.
2. Bounces (delivery failures) are recognised without AI and marked.
3. If you have replied in the thread yourself, the program steps back and
   never writes to that person again on its own.
4. Otherwise Claude Haiku sorts the reply into a category with a confidence
   score, and ``decide()`` (plain code, not AI) picks the action, so the
   safety rules below always hold:

   - Clean yes / call request: always alert you. If confident, also send the
     short holding reply from your template. Never accepts a time itself.
   - Low confidence, or anything unusual: send nothing and alert you.
   - Question: answer only from your Fact sheet; if any question is not
     covered, send nothing and alert you. A second AI check reviews the
     answer before it is sent.
   - Later: thank them and schedule one nudge for the date they named.
   - No: send your thank-you template and close.
   - Unsubscribe: close quietly, never email again.
   - Referral: thank them and add the person they suggested to Candidates,
     to be invited once you approve.
   - Out of office: push the next follow-up to after they return.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from .alerts import Alerter
from .config import Settings
from .db import Database, loads, now_iso
from .emailing import Sender, render, template_values
from .finding import name_key
from .gmail import Gmail, GmailMessage
from .llm import AIError, Claude
from .vetting import EMAIL_RE

log = logging.getLogger(__name__)

CATEGORIES = ["yes", "call_request", "question", "later", "no", "opt_out", "referral",
              "out_of_office", "other"]

CLASSIFIER_SYSTEM = """You sort replies to podcast guest invitations sent from India.
Read the conversation and the newest reply, then classify the newest reply:

yes            they agree to be a guest, or say they are happy to do it
call_request   they ask for a call or meeting, share a number or calendar link,
               or ask someone to contact their office to arrange it
question       they ask questions before deciding (topic, date, fee, audience...)
later          interested but busy; ask to be contacted at a later time
no             they decline
opt_out        they ask not to be emailed again
referral       they point to someone else (an assistant, office, or colleague)
out_of_office  an automatic away message
other          anything else, or a mix you are unsure about

Set confidence between 0 and 1. Use below 0.85 whenever the reply is
ambiguous, mixes several intents, is sarcastic, or could be read two ways.
Extract details exactly as written; leave fields empty when not present.
Dates must be in YYYY-MM-DD format."""

CLASSIFIER_SCHEMA = {
    "type": "object",
    "properties": {
        "category": {"type": "string", "enum": CATEGORIES},
        "confidence": {"type": "number"},
        "summary": {"type": "string", "description": "one line in plain English"},
        "proposed_times": {"type": "array", "items": {"type": "string"}},
        "questions": {"type": "array", "items": {"type": "string"}},
        "referral_name": {"type": "string"},
        "referral_email": {"type": "string"},
        "later_date": {"type": "string"},
        "return_date": {"type": "string"},
    },
    "required": ["category", "confidence", "summary", "proposed_times", "questions",
                 "referral_name", "referral_email", "later_date", "return_date"],
    "additionalProperties": False,
}

ANSWER_SYSTEM = """You reply, on behalf of a podcast team in India, to a potential guest
who asked questions. Use ONLY the facts provided. If any question cannot be
fully answered from those facts, set can_answer_all to false and leave the
reply empty. Never invent dates, fees, numbers or promises, and never agree
to a recording time. Keep it short, warm and respectful, end by asking if
they would like to go ahead, and sign with the signature provided."""

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {"can_answer_all": {"type": "boolean"}, "reply": {"type": "string"}},
    "required": ["can_answer_all", "reply"],
    "additionalProperties": False,
}

CHECKER_SYSTEM = """You check an email before it is sent to a senior professional.
Approve it only if every factual statement is supported by the facts given,
it makes no commitment to dates, payment or travel beyond those facts, it
answers what was asked, and its tone is polite and respectful. Otherwise
reject it and list the problems."""

CHECKER_SCHEMA = {
    "type": "object",
    "properties": {"approved": {"type": "boolean"},
                   "problems": {"type": "array", "items": {"type": "string"}}},
    "required": ["approved", "problems"],
    "additionalProperties": False,
}


# ---------------------------------------------------------------------------
# The rules: plain code, easy to read and to test
# ---------------------------------------------------------------------------
@dataclass
class Action:
    """What to do about a reply, as chosen by decide()."""
    kind: str  # what to do: holding_yes, alert_yes, needs_you, answer, later, no,
    #            opt_out, referral, out_of_office
    alert: bool  # whether you get an alert
    reason: str  # shown in the alert and the Activity tab


def decide(category: str, confidence: float, *, threshold: float, auto_replies_sent: int,
           max_auto_replies: int, had_later_before: bool) -> Action:
    """Pick the action for a classified reply. No AI here."""
    if category in ("yes", "call_request"):
        if confidence >= threshold and auto_replies_sent < max_auto_replies:
            return Action("holding_yes", True, "Clean yes")
        return Action("alert_yes", True, "Looks like a yes; no reply sent, please confirm")
    if confidence < threshold or category == "other":
        return Action("needs_you", True, "Unclear reply")
    if category == "opt_out":
        return Action("opt_out", False, "Asked not to be contacted")
    if category == "out_of_office":
        return Action("out_of_office", False, "Away message")
    if auto_replies_sent >= max_auto_replies:
        return Action("needs_you", True, "Long conversation; handing over to you")
    if category == "question":
        return Action("answer", False, "Questions")
    if category == "later":
        if had_later_before:
            return Action("needs_you", True, "Asked to be contacted later a second time")
        return Action("later", False, "Later")
    if category == "no":
        return Action("no", False, "Declined")
    if category == "referral":
        return Action("referral", False, "Referral")
    return Action("needs_you", True, "Unrecognised reply")


# ---------------------------------------------------------------------------
# The watcher
# ---------------------------------------------------------------------------
class ReplyHandler:
    """Finds new replies in the program's threads and deals with each one."""
    def __init__(self, settings: Settings, db: Database, gmail: Gmail, claude: Claude,
                 sender: Sender, alerter: Alerter):
        """Keep everything needed to read, sort and answer replies."""
        self.s = settings
        self.db = db
        self.gmail = gmail
        self.claude = claude
        self.sender = sender
        self.alerter = alerter

    def check_all(self, facts: dict, templates: dict) -> int:
        """Look for new messages in every thread the program started. Returns count handled."""
        handled = 0
        me = self.gmail.my_address()
        people = self.db.people("gmail_thread_id IS NOT NULL AND stage NOT IN ('opted_out', 'bounced')")
        for person in people:
            try:
                thread = self.gmail.thread(person["gmail_thread_id"])
            except Exception as exc:  # one broken thread must not stop the others
                log.warning("Could not read thread for %s: %s", person["name"], exc)
                continue
            for msg in thread:
                if self.db.message_seen(msg.id):
                    continue
                if msg.from_address == me:
                    self._your_own_reply(person, msg)
                else:
                    self._handle_incoming(self.db.person(person["id"]), msg, thread, facts, templates)
                    handled += 1
        return handled

    # --- cases that need no AI -------------------------------------------
    def _your_own_reply(self, person, msg: GmailMessage) -> None:
        """You wrote in the thread from Gmail yourself: step back from this person."""
        self.db.add_message(person["id"], "out", "manual", gmail_message_id=msg.id,
                            gmail_thread_id=msg.thread_id, subject=msg.subject, body=msg.body)
        self.db.update_person(person["id"], stage="you_took_over", next_followup_at=None)
        log.info("You replied to %s yourself; the program will stay out of it.", person["name"])

    def _handle_incoming(self, person, msg: GmailMessage, thread: list[GmailMessage],
                         facts: dict, templates: dict) -> None:
        """Deal with one new reply: stop follow-ups, sort it, act on it and record the decision."""
        msg_row = self.db.add_message(person["id"], "in", "reply", gmail_message_id=msg.id,
                                      gmail_thread_id=msg.thread_id, subject=msg.subject,
                                      body=msg.body)
        # Rule 1: any reply stops automatic follow-ups.
        self.db.update_person(person["id"], next_followup_at=None)

        if _is_bounce(msg):
            self.db.update_person(person["id"], stage="bounced", email_verified=0)
            self.db.add_decision(msg_row, person["id"], "bounce", 1.0, "Email bounced",
                                 "Marked as bounced", False, {})
            log.info("Email to %s bounced.", person["name"])
            return

        if person["stage"] in ("yes", "you_took_over", "needs_you"):
            # You are already handling this person: just pass the message on.
            self.alerter.send("NEW MESSAGE", person, f"{person['name']} wrote again.",
                              msg.body, msg.thread_id)
            self.db.add_decision(msg_row, person["id"], "follow_on", 1.0, "Another message",
                                 "Forwarded to you", True, {})
            return

        try:
            c = self._classify(person, msg, thread)
        except AIError as exc:
            log.warning("Could not classify reply from %s: %s", person["name"], exc)
            self.db.update_person(person["id"], stage="needs_you")
            self.alerter.send("NEEDS YOU", person, "The AI could not read this reply.",
                              msg.body, msg.thread_id)
            return

        had_later = self.db.one("SELECT 1 FROM decisions WHERE person_id = ? AND category = 'later'",
                                (person["id"],)) is not None
        action = decide(c["category"], float(c["confidence"]), threshold=self.s.confidence_threshold,
                        auto_replies_sent=person["auto_replies_sent"],
                        max_auto_replies=self.s.max_auto_replies_per_person,
                        had_later_before=had_later)
        taken, alerted = self._act(action, person, c, msg, facts, templates)
        self.db.add_decision(msg_row, person["id"], c["category"], float(c["confidence"]),
                             c["summary"], taken, alerted, c)
        log.info("Reply from %s: %s (%.2f) -> %s", person["name"], c["category"],
                 c["confidence"], taken)

    def _classify(self, person, msg: GmailMessage, thread: list[GmailMessage]) -> dict:
        """Ask Claude to sort the reply, giving it the whole conversation for context."""
        me = self.gmail.my_address()
        history = "\n\n---\n\n".join(
            f"From: {'us' if m.from_address == me else (m.from_name or m.from_address)}\n{m.body}"
            for m in thread if m.id != msg.id)
        prompt = (f"Conversation so far:\n{history}\n\n=== Newest reply from {person['name']} ===\n"
                  f"{msg.body}\n\nToday's date: {date.today().isoformat()}")
        return self.claude.json(purpose="classifier", system=CLASSIFIER_SYSTEM, prompt=prompt,
                                schema=CLASSIFIER_SCHEMA, effort="low", max_tokens=3000)

    # --- carrying out the decision ---------------------------------------
    def _act(self, action: Action, person, c: dict, msg: GmailMessage, facts: dict,
             templates: dict) -> tuple[str, bool]:
        """Do what ``decide`` chose. Returns (description, whether you were alerted)."""
        pid = person["id"]
        kind = action.kind

        if kind in ("holding_yes", "alert_yes"):
            self.db.update_person(pid, stage="yes")
            if kind == "holding_yes":
                self._template_reply(person, "holding_reply_yes", facts, templates)
            times = ", ".join(c["proposed_times"]) or "none mentioned"
            self.alerter.send("CLEAN YES" if kind == "holding_yes" else "POSSIBLE YES", person,
                              f"{c['summary']}\nTimes they offered: {times}\n"
                              + ("A short holding reply was sent." if kind == "holding_yes"
                                 else "No reply was sent; please answer them yourself."),
                              msg.body, msg.thread_id)
            return ("Holding reply sent, you alerted" if kind == "holding_yes"
                    else "You alerted, nothing sent"), True

        if kind == "needs_you":
            self.db.update_person(pid, stage="needs_you")
            self.alerter.send("NEEDS YOU", person, f"{action.reason}: {c['summary']}",
                              msg.body, msg.thread_id)
            return "Nothing sent, you alerted", True

        if kind == "opt_out":
            self.db.update_person(pid, stage="opted_out")
            return "Closed quietly, never emailed again", False

        if kind == "out_of_office":
            back = _parse_date(c["return_date"])
            if back and person["followups_sent"] < len(self.s.followup_days) and person["stage"] == "emailed":
                when = datetime.combine(back + timedelta(days=2), datetime.min.time(), timezone.utc)
                self.db.update_person(pid, next_followup_at=when.isoformat(timespec="seconds"))
                return f"Next follow-up moved to {when.date()}", False
            return "Noted away message", False

        if kind == "no":
            self._template_reply(person, "thank_you_no", facts, templates)
            self.db.update_person(pid, stage="no")
            return "Thank-you sent, closed", False

        if kind == "later":
            when = _parse_date(c["later_date"]) or (date.today() + timedelta(days=self.s.later_default_days))
            self._template_reply(person, "later_ack", facts, templates,
                                 later_date=when.strftime("%-d %B %Y"))
            due = datetime.combine(when, datetime.min.time(), timezone.utc).replace(hour=5)  # ~10:30 IST
            self.db.update_person(pid, stage="later", next_followup_at=due.isoformat(timespec="seconds"))
            return f"Thanked them, one nudge scheduled for {when}", False

        if kind == "referral":
            return self._referral(person, c, msg, facts, templates)

        if kind == "answer":
            return self._answer(person, c, msg, facts)

        return "No action", False

    def _template_reply(self, person, key: str, facts: dict, templates: dict, **extra) -> None:
        """Reply in the thread using one of your templates from the Sheet."""
        body = render(templates[key]["Body"], template_values(person, facts, **extra))
        self.sender.reply_in_thread(self.db.person(person["id"]), body, key, facts)
        self.db.update_person(person["id"], auto_replies_sent=person["auto_replies_sent"] + 1)

    def _answer(self, person, c: dict, msg: GmailMessage, facts: dict) -> tuple[str, bool]:
        """Answer questions from the Fact sheet, with a second check before sending."""
        facts_text = json.dumps(facts, ensure_ascii=False, indent=2)
        try:
            draft = self.claude.json(
                purpose="answer", system=ANSWER_SYSTEM, schema=ANSWER_SCHEMA, effort="low",
                prompt=(f"Facts you may use:\n{facts_text}\n\nAddress them as: "
                        f"{person['greeting_name'] or person['name']}\n\nTheir email:\n{msg.body}"))
            ok = draft["can_answer_all"] and draft["reply"].strip()
            if ok:
                check = self.claude.json(
                    purpose="checker", system=CHECKER_SYSTEM, schema=CHECKER_SCHEMA, effort="low",
                    prompt=(f"Facts:\n{facts_text}\n\nTheir email:\n{msg.body}\n\n"
                            f"Proposed reply:\n{draft['reply']}"))
                ok = check["approved"]
                why = "; ".join(check["problems"])
            else:
                why = "Question not covered by the Fact sheet"
        except AIError as exc:
            ok, why = False, f"AI error: {exc}"

        if not ok:
            self.db.update_person(person["id"], stage="needs_you")
            self.alerter.send("NEEDS YOU", person,
                              f"They asked: {'; '.join(c['questions']) or c['summary']}\n"
                              f"Not answered automatically: {why}", msg.body, msg.thread_id)
            return "Nothing sent, you alerted", True

        self.sender.reply_in_thread(self.db.person(person["id"]), draft["reply"].strip(), "answer", facts)
        self.db.update_person(person["id"], stage="replied",
                              auto_replies_sent=person["auto_replies_sent"] + 1)
        return "Answered from the Fact sheet", False

    def _referral(self, person, c: dict, msg: GmailMessage, facts: dict,
                  templates: dict) -> tuple[str, bool]:
        """Thank them and invite the person they suggested (if an email was given)."""
        ref_email = (c["referral_email"] or "").strip().lower()
        ref_name = (c["referral_name"] or "").strip() or ref_email
        if not EMAIL_RE.match(ref_email):
            self.db.update_person(person["id"], stage="needs_you")
            self.alerter.send("NEEDS YOU", person,
                              f"They referred you to {ref_name or 'someone'} but gave no email.",
                              msg.body, msg.thread_id)
            return "Nothing sent, you alerted", True

        self._template_reply(person, "referral_ack", facts, templates)
        self.db.update_person(person["id"], stage="closed")
        # Add the referred person to the Candidates tab. Like everyone else, they
        # are emailed only after you tick Approve; the invitation then mentions
        # who referred them. Their email came from a real person, so it counts
        # as verified.
        key = name_key(ref_name) or ref_email
        self.db.execute(
            "INSERT OR IGNORE INTO people (campaign_id, name, name_key, role, organisation, "
            "found_reason, stage, email, email_source_url, email_verified, referred_by, "
            "greeting_name, personal_line, fit_score, updated_at) "
            "VALUES (?, ?, ?, '', '', ?, 'shortlisted', ?, 'referral', 1, ?, ?, ?, ?, ?)",
            # personal_line is a placeholder "-": the referral template does not use it,
            # but the Sender only picks people whose personal_line is filled in.
            (person["campaign_id"], ref_name, key, f"Referred by {person['name']}", ref_email,
             person["id"], ref_name, "-", person["fit_score"] or 0, now_iso()))
        return f"Thanked them; {ref_name} added to Candidates for your approval", False


def _is_bounce(msg: GmailMessage) -> bool:
    """True if the message is a delivery failure notice rather than a real reply."""
    sender = msg.from_address
    return (sender.startswith("mailer-daemon@") or sender.startswith("postmaster@")
            or "delivery status notification" in msg.subject.lower())


def _parse_date(text: str) -> date | None:
    """Read a YYYY-MM-DD date, or return None if it is missing or malformed."""
    try:
        return date.fromisoformat((text or "").strip())
    except ValueError:
        return None
