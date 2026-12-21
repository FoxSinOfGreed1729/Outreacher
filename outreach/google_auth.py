"""
Google sign-in for Gmail and Google Sheets.

`outreach login` opens a browser where you pick your Gmail account and click
Allow. Google then hands back a token that is saved in ``token.json`` and
reused on every run.

While the Google Cloud app is in "Testing" status, Google expires this
sign-in after 7 days. When that happens the program tells you to run
`outreach login` again.

Permissions requested
---------------------
gmail.modify   send email, and read the replies in threads the program started
spreadsheets   read your briefs and approvals, and write the candidate list
"""

from __future__ import annotations

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from .config import Settings

SCOPES = [
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/spreadsheets",
]


class LoginNeeded(RuntimeError):
    """The saved Google sign-in is missing or expired."""


def login(settings: Settings) -> Credentials:
    """Run the browser sign-in and save the token. Used by `outreach login`."""
    client_file = settings.path(settings.credentials_file)
    if not client_file.exists():
        raise FileNotFoundError(
            f"{client_file.name} not found. Download the OAuth client (Desktop app) "
            "from Google Cloud and save it in this folder.")
    flow = InstalledAppFlow.from_client_secrets_file(str(client_file), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent")
    settings.path(settings.token_file).write_text(creds.to_json())
    return creds


def get_credentials(settings: Settings) -> Credentials:
    """Load the saved sign-in, refreshing it if needed."""
    token_file = settings.path(settings.token_file)
    if not token_file.exists():
        raise LoginNeeded("Not signed in to Google yet. Run: outreach login")
    creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)
    if creds.valid:
        return creds
    if creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError as exc:
            raise LoginNeeded(
                "Your Google sign-in has expired (this happens every 7 days while "
                "the app is in Testing). Run: outreach login") from exc
        token_file.write_text(creds.to_json())
        return creds
    raise LoginNeeded("Google sign-in is not valid. Run: outreach login")
