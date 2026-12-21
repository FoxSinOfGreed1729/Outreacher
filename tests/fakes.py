"""
Stand-ins for Gmail and Claude so tests run offline, send nothing and cost nothing.
"""

from __future__ import annotations

import itertools

from outreach.gmail import GmailMessage

ME = "pilot@example.com"
_ids = itertools.count(1)


class FakeGmail:
    def __init__(self):
        self.threads: dict[str, list[GmailMessage]] = {}
        self.sent: list[dict] = []

    def my_address(self) -> str:
        return ME

    def send(self, *, to, subject, body, from_name="", thread_id=None, in_reply_to=None):
        msg_id = f"m{next(_ids)}"
        thread_id = thread_id or f"t{next(_ids)}"
        self.sent.append(dict(to=to, subject=subject, body=body, thread_id=thread_id,
                              in_reply_to=in_reply_to, id=msg_id))
        self.threads.setdefault(thread_id, []).append(GmailMessage(
            id=msg_id, thread_id=thread_id, from_address=ME, from_name="Us", subject=subject,
            message_id_header=f"<{msg_id}@mail>", body=body, internal_ms=0))
        return msg_id, thread_id

    def receive(self, thread_id: str, from_address: str, body: str, subject: str = "Re: hi") -> str:
        """Simulate someone replying in a thread."""
        msg_id = f"m{next(_ids)}"
        self.threads[thread_id].append(GmailMessage(
            id=msg_id, thread_id=thread_id, from_address=from_address, from_name="", subject=subject,
            message_id_header=f"<{msg_id}@mail>", body=body, internal_ms=0))
        return msg_id

    def thread(self, thread_id: str):
        return list(self.threads[thread_id])

    def sent_to(self, address: str) -> list[dict]:
        return [m for m in self.sent if m["to"] == address]


class FakeClaude:
    """Returns pre-set answers keyed by the ``purpose`` of each call."""

    def __init__(self, answers: dict[str, list[dict]] | None = None):
        self.answers = {k: list(v) for k, v in (answers or {}).items()}
        self.calls: list[str] = []

    def json(self, *, purpose, **_kwargs):
        self.calls.append(purpose)
        return self.answers[purpose].pop(0)


def classification(category: str, confidence: float = 0.95, **extra) -> dict:
    base = dict(category=category, confidence=confidence, summary=f"{category} reply",
                proposed_times=[], questions=[], referral_name="", referral_email="",
                later_date="", return_date="")
    base.update(extra)
    return base


FACTS = {
    "show_name": "The India Hour", "host_name": "Asha", "show_topics": "history and defence",
    "channel_link": "https://youtube.com/x", "audience_size": "200,000 subscribers",
    "episode_length": "60 minutes", "recording_mode": "online", "fee_policy": "Guests are not paid",
    "sender_name": "Fox", "signature": "Fox\nGuest relations", "other_faq": "",
}

TEMPLATES = {
    "first_email": {"Key": "first_email", "Subject": "Invitation to speak on {show_name}",
                    "Body": "Dear {greeting_name},\n\n{personal_line}\n\nJoin {host_name}?\n\n{signature}"},
    "followup_1": {"Key": "followup_1", "Subject": "", "Body": "Dear {greeting_name}, following up."},
    "followup_2": {"Key": "followup_2", "Subject": "", "Body": "Dear {greeting_name}, last note."},
    "holding_reply_yes": {"Key": "holding_reply_yes", "Subject": "",
                          "Body": "Dear {greeting_name}, wonderful. {host_name}'s team will be in touch."},
    "thank_you_no": {"Key": "thank_you_no", "Subject": "", "Body": "Dear {greeting_name}, thank you."},
    "later_ack": {"Key": "later_ack", "Subject": "", "Body": "Dear {greeting_name}, I'll write around {later_date}."},
    "referral_ack": {"Key": "referral_ack", "Subject": "", "Body": "Dear {greeting_name}, thanks for the pointer."},
    "referral_first_email": {"Key": "referral_first_email", "Subject": "Invitation to speak on {show_name}",
                             "Body": "Dear {greeting_name},\n\n{referrer_name} suggested you."},
}
