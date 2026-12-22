"""
Sending and reading email through the Gmail API.

The program only ever reads threads it started itself (it stores each
thread's ID when it sends the first email), so the rest of your inbox is
never looked at.
"""

from __future__ import annotations

import base64
import html
import re
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import parseaddr

from googleapiclient.discovery import build

from .config import Settings
from .google_auth import get_credentials


@dataclass
class GmailMessage:
    """One email from a thread, reduced to the parts the program needs."""
    id: str  # Gmail's own ID for the message
    thread_id: str
    from_address: str  # just the address, lower case
    from_name: str
    subject: str
    message_id_header: str  # the email's "Message-ID", used to reply in-thread
    body: str  # plain text, with quoted earlier messages removed
    internal_ms: int  # when Gmail received it (milliseconds since 1970)


class Gmail:
    """Connection to the signed-in Gmail account."""
    def __init__(self, settings: Settings):
        """Connect to Gmail using the saved Google sign-in."""
        creds = get_credentials(settings)
        self.service = build("gmail", "v1", credentials=creds, cache_discovery=False)
        self._me: str | None = None

    def my_address(self) -> str:
        """The address of the signed-in Gmail account."""
        if self._me is None:
            profile = self.service.users().getProfile(userId="me").execute()
            self._me = profile["emailAddress"].lower()
        return self._me

    def send(self, *, to: str, subject: str, body: str, from_name: str = "",
             thread_id: str | None = None, in_reply_to: str | None = None) -> tuple[str, str]:
        """
        Send a plain-text email. Pass ``thread_id`` and ``in_reply_to`` to make
        it a reply inside an existing conversation (follow-ups and answers).
        Returns (gmail message id, gmail thread id).
        """
        msg = EmailMessage()
        msg["To"] = to
        msg["From"] = f"{from_name} <{self.my_address()}>" if from_name else self.my_address()
        msg["Subject"] = subject
        if in_reply_to:
            # These two headers make the recipient's mail app show it in the same thread.
            msg["In-Reply-To"] = in_reply_to
            msg["References"] = in_reply_to
        msg.set_content(body)

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        payload: dict = {"raw": raw}
        if thread_id:
            payload["threadId"] = thread_id
        sent = self.service.users().messages().send(userId="me", body=payload).execute()
        return sent["id"], sent["threadId"]

    def thread(self, thread_id: str) -> list[GmailMessage]:
        """All messages in a thread, oldest first."""
        data = self.service.users().threads().get(userId="me", id=thread_id, format="full").execute()
        return [_parse_message(m) for m in data.get("messages", [])]


# ---------------------------------------------------------------------------
# Helpers for turning Gmail's raw format into plain text
# ---------------------------------------------------------------------------
def _parse_message(m: dict) -> GmailMessage:
    """Turn Gmail's raw message data into a GmailMessage."""
    headers = {h["name"].lower(): h["value"] for h in m["payload"].get("headers", [])}
    name, address = parseaddr(headers.get("from", ""))
    return GmailMessage(
        id=m["id"],
        thread_id=m["threadId"],
        from_address=address.lower(),
        from_name=name,
        subject=headers.get("subject", ""),
        message_id_header=headers.get("message-id", ""),
        body=strip_quoted(_body_text(m["payload"])),
        internal_ms=int(m.get("internalDate", 0)),
    )


def _body_text(payload: dict) -> str:
    """Find the plain-text body, falling back to HTML with tags removed."""
    plain, html_part = _find_parts(payload)
    if plain:
        return plain
    if html_part:
        text = re.sub(r"<(br|p|div)[^>]*>", "\n", html_part, flags=re.I)
        text = re.sub(r"<[^>]+>", "", text)
        return html.unescape(text)
    return ""


def _find_parts(part: dict) -> tuple[str, str]:
    """Search a message's parts for its plain-text and HTML versions."""
    mime = part.get("mimeType", "")
    data = part.get("body", {}).get("data")
    if data and mime == "text/plain":
        return _decode(data), ""
    if data and mime == "text/html":
        return "", _decode(data)
    plain = html_part = ""
    for sub in part.get("parts", []) or []:
        p, h = _find_parts(sub)
        plain = plain or p
        html_part = html_part or h
    return plain, html_part


def _decode(data: str) -> str:
    """Decode Gmail's base64 text encoding."""
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", errors="replace")


# Lines like "On Mon, 5 Jan 2027 at 10:00, Fox <x@y.com> wrote:" start the
# quoted copy of our own email. Everything from there down is dropped.
_QUOTE_START = re.compile(r"^\s*(On .+wrote:|-----Original Message-----|From: .+)\s*$", re.I)


def strip_quoted(text: str) -> str:
    """Remove the quoted earlier emails from a reply, keeping only the new text."""
    kept = []
    for line in text.splitlines():
        if _QUOTE_START.match(line):
            break
        if line.lstrip().startswith(">"):
            continue
        kept.append(line)
    return "\n".join(kept).strip()
