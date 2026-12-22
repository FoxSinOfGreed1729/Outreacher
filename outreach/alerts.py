"""
Alerts to you.

Each alert is an email with a subject you can filter on:

  CLEAN YES: Dr A. Sharma (DRDO and Indian defence)
  POSSIBLE YES: ...
  NEEDS YOU: ...
  NEW MESSAGE: ...   (someone you are already handling wrote again)

By default it goes to the sending Gmail itself; set ``alert_email`` in
config.yaml to use another address. If ``telegram_bot_token`` and
``telegram_chat_id`` are set, the same alert is also sent to Telegram.
"""

from __future__ import annotations

import logging

import requests

from .config import Settings
from .db import Database, loads
from .gmail import Gmail

log = logging.getLogger(__name__)


class Alerter:
    """Sends alert emails (and optional Telegram messages) to you."""
    def __init__(self, settings: Settings, db: Database, gmail: Gmail):
        """Keep the settings, database and Gmail connection used to send alerts."""
        self.s = settings
        self.db = db
        self.gmail = gmail

    def send(self, label: str, person, headline: str, their_message: str, thread_id: str) -> None:
        """Email you an alert about one person: what happened, their message and a link to the thread."""
        camp = self.db.campaign(person["campaign_id"])
        subject = f"{label}: {person['name']} ({camp['niche']})"
        evidence = loads(person["evidence_json"])
        body = "\n".join([
            headline,
            "",
            f"Who: {person['name']}, {person['role'] or ''} {person['organisation'] or ''}".strip(),
            f"Email: {person['email']}",
            f"Fit score: {person['fit_score']}  |  Appearances found: {person['appearance_count']}",
            f"Why they fit: {person['reason'] or ''}",
            "",
            "Their message:",
            their_message.strip()[:3000],
            "",
            f"Open the thread: https://mail.google.com/mail/u/0/#all/{thread_id}",
            "",
            "Evidence:",
            *[f"- {e['claim']} ({e['source_url']})" for e in evidence[:5]],
        ])
        to = self.s.alert_email or self.gmail.my_address()
        try:
            self.gmail.send(to=to, subject=subject, body=body, from_name="Outreach pilot")
        except Exception as exc:
            log.error("Could not send alert email: %s", exc)
        if self.s.telegram_bot_token and self.s.telegram_chat_id:
            self._telegram(f"{subject}\n{headline}\nhttps://mail.google.com/mail/u/0/#all/{thread_id}")
        log.info("Alert sent: %s", subject)

    def _telegram(self, text: str) -> None:
        """Send a short copy of the alert to Telegram, if a bot is configured."""
        url = f"https://api.telegram.org/bot{self.s.telegram_bot_token}/sendMessage"
        try:
            requests.post(url, data={"chat_id": self.s.telegram_chat_id, "text": text}, timeout=15)
        except requests.RequestException as exc:
            log.warning("Telegram alert failed: %s", exc)
