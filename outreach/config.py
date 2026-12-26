"""
Settings loader.

Two files hold every setting the program needs:

* ``.env``        - secrets (API keys). Never share or commit this file.
* ``config.yaml`` - everything else (Sheet ID, sending limits, model names...).

Both live in the folder you run the program from. ``Settings`` below is the
single object the rest of the code reads, so a future GUI can build the same
object from a web form instead of from files.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from dotenv import load_dotenv


# Settings from older versions. They may still be in your config.yaml, and are
# ignored: the host now picks from everyone found, so there is no cut-off or cap.
RETIRED = {"shortlist_size", "min_fit_score", "queries_per_niche"}


@dataclass
class Settings:
    """Every setting the program uses, with the pilot's defaults. config.yaml overrides these."""

    # --- Files -----------------------------------------------------------
    base_dir: Path = Path(".")
    database_file: str = "outreach.db"
    credentials_file: str = "credentials.json"  # OAuth client from Google Cloud
    token_file: str = "token.json"  # created by `outreach login`

    # --- Google Sheet ----------------------------------------------------
    sheet_id: str = ""

    # --- AI models ---------------------------------------------------------
    claude_model: str = "claude-haiku-5-5"
    gemini_model: str = "gemini-3.5-flash-lite"

    # --- Finding people ----------------------------------------------------
    searches_per_niche: int = 30  # Google searches the Finder runs per niche
    company_lookups: int = 20  # companies found without a name, whose leaders are looked up
    max_pages_per_person: int = 3  # pages Claude may open per person

    # --- Sending -------------------------------------------------------------
    timezone: str = "Asia/Kolkata"
    send_window_start: int = 10  # 10 AM local time
    send_window_end: int = 18  # 6 PM local time
    daily_send_limit: int = 15  # first emails + follow-ups per day
    min_gap_minutes: int = 20  # random gap between two sends...
    max_gap_minutes: int = 40  # ...somewhere in this range
    followup_days: list[int] = field(default_factory=lambda: [4, 9])

    # --- Replies -------------------------------------------------------------
    reply_check_minutes: int = 10
    confidence_threshold: float = 0.85  # below this the AI never replies
    max_auto_replies_per_person: int = 3  # after this, everything goes to you
    later_default_days: int = 30  # "try me later" with no date given

    # --- Alerts --------------------------------------------------------------
    alert_email: str = ""  # empty = send alerts to the sending Gmail itself
    telegram_bot_token: str = ""  # optional, leave empty for the pilot
    telegram_chat_id: str = ""

    # --- Price list used for the spend report (USD per 1M tokens) ----------
    claude_input_price: float = 0.10
    claude_output_price: float = 0.50
    gemini_input_price: float = 0.30
    gemini_output_price: float = 2.50
    gemini_search_price_per_1000: float = 14.0  # after 5,000 free per month

    # --- Secrets (from .env) -------------------------------------------------
    anthropic_api_key: str = ""
    gemini_api_key: str = ""

    def path(self, name: str) -> Path:
        """Turn a file name from the settings into a full path."""
        return (self.base_dir / name).resolve()


def load_settings(base_dir: str | Path = ".") -> Settings:
    """Read ``config.yaml`` and ``.env`` from ``base_dir`` and return Settings."""
    base = Path(base_dir).resolve()
    load_dotenv(base / ".env")

    values: dict = {}
    config_file = base / "config.yaml"
    if config_file.exists():
        values = yaml.safe_load(config_file.read_text()) or {}

    retired = RETIRED & set(values)
    for key in retired:
        values.pop(key)
    if retired:
        logging.getLogger(__name__).info("Ignoring old setting(s) in config.yaml, safe to delete: %s",
                                         ", ".join(sorted(retired)))

    # Only accept keys we know about, so a typo in config.yaml is reported
    # instead of being silently ignored.
    known = set(Settings.__dataclass_fields__)
    unknown = set(values) - known
    if unknown:
        raise ValueError(f"Unknown setting(s) in config.yaml: {', '.join(sorted(unknown))}")

    settings = Settings(base_dir=base, **values)
    settings.anthropic_api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    settings.gemini_api_key = os.environ.get("GEMINI_API_KEY", "")
    return settings
