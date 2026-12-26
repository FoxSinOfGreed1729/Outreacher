"""
Local database (a single SQLite file, ``outreach.db``).

Every module reads and writes here, so any step can be rerun on its own and
nothing is lost if the program stops. The Google Sheet is only a view of this
data plus your approvals.

Tables
------
campaigns  one row per niche brief
people     one row per candidate; ``stage`` tracks where they are:
           found -> vetted -> shortlisted -> approved -> emailed -> replied
           -> yes / no / closed (plus "later", "needs_you", "rejected").
           Only the host's pick moves someone from vetted to shortlisted.
messages   every email we sent or received, linked to a person
decisions  every AI decision on a reply, and whether you were alerted
usage      AI calls and their estimated cost, for the spend report
kv         small key/value store (for example the next allowed send time)
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS campaigns (
    id              INTEGER PRIMARY KEY,
    niche           TEXT NOT NULL UNIQUE,
    brief_json      TEXT NOT NULL,         -- the row from the Briefs tab
    profile_json    TEXT,                  -- guest profile written by the Planner
    queries_json    TEXT,                  -- search queries written by the Planner
    sender_account  TEXT,                  -- Gmail address that sends for this niche
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS people (
    id                 INTEGER PRIMARY KEY,
    campaign_id        INTEGER NOT NULL REFERENCES campaigns(id),
    name               TEXT NOT NULL,
    name_key           TEXT NOT NULL,      -- normalised name used to find duplicates
    role               TEXT,
    organisation       TEXT,
    found_reason       TEXT,               -- why the Finder picked them
    source_urls_json   TEXT DEFAULT '[]',  -- pages where the Finder saw them
    fit_score          INTEGER,
    reason             TEXT,               -- the Vetter's explanation
    evidence_json      TEXT DEFAULT '[]',  -- [{claim, source_url}]
    appearances_json   TEXT DEFAULT '[]',  -- podcasts, TV, talks [{title, url, kind}]
    appearance_count   INTEGER DEFAULT 0,
    email              TEXT,
    email_source_url   TEXT,
    email_verified     INTEGER DEFAULT 0,  -- 1 = the email was seen on that page
    linkedin_url       TEXT,
    linkedin_draft     TEXT,
    greeting_name      TEXT,               -- e.g. "Dr. Sharma"
    personal_line      TEXT,               -- the custom sentence in the first email
    stage              TEXT NOT NULL DEFAULT 'found',
    referred_by        INTEGER REFERENCES people(id),
    gmail_thread_id    TEXT,
    first_sent_at      TEXT,
    followups_sent     INTEGER DEFAULT 0,
    next_followup_at   TEXT,               -- when the next follow-up is due
    auto_replies_sent  INTEGER DEFAULT 0,
    notes              TEXT,
    decision_reason    TEXT,               -- your reason for approving or not (kept for later)
    custom_subject     TEXT,               -- your edited subject, if you changed the preview
    custom_body        TEXT,               -- your edited email text, if you changed the preview
    updated_at         TEXT NOT NULL,
    UNIQUE (campaign_id, name_key)
);

CREATE TABLE IF NOT EXISTS messages (
    id               INTEGER PRIMARY KEY,
    person_id        INTEGER NOT NULL REFERENCES people(id),
    direction        TEXT NOT NULL,        -- 'out' or 'in'
    kind             TEXT NOT NULL,        -- first, followup, reply, holding, alert...
    gmail_message_id TEXT UNIQUE,
    gmail_thread_id  TEXT,
    subject          TEXT,
    body             TEXT,
    at               TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS decisions (
    id            INTEGER PRIMARY KEY,
    message_id    INTEGER NOT NULL REFERENCES messages(id),
    person_id     INTEGER NOT NULL REFERENCES people(id),
    category      TEXT NOT NULL,
    confidence    REAL NOT NULL,
    summary       TEXT,
    action_taken  TEXT NOT NULL,
    alerted_you   INTEGER NOT NULL DEFAULT 0,
    details_json  TEXT,
    at            TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage (
    id             INTEGER PRIMARY KEY,
    provider       TEXT NOT NULL,          -- 'claude' or 'gemini'
    purpose        TEXT NOT NULL,          -- planner, finder, vetter...
    input_tokens   INTEGER DEFAULT 0,
    output_tokens  INTEGER DEFAULT 0,
    searches       INTEGER DEFAULT 0,
    est_cost_usd   REAL DEFAULT 0,
    at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
    key    TEXT PRIMARY KEY,
    value  TEXT
);
"""


def now_iso() -> str:
    """Current time in UTC as text, the format stored everywhere in the database."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    """Thin wrapper around sqlite3 with the few helpers the program needs."""

    def __init__(self, path: str | Path):
        """Open (or create) the database file and make sure all tables exist."""
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row  # rows behave like dicts
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self._add_missing_columns()
        self.conn.commit()

    def _add_missing_columns(self) -> None:
        """
        Upgrade a database made by an older version of the program: add any
        column it lacks, keeping all existing data.
        """
        have = {r["name"] for r in self.conn.execute("PRAGMA table_info(people)")}
        for col in ("decision_reason", "custom_subject", "custom_body", "verification",
                    "to_check_json", "media_exposure", "alternative_speaker", "website_url", "conversation_topic",
                    # the host's pick in All found (yes / no / empty) and why, plus their city
                    # and a possible episode, which help the host choose
                    "pick", "pick_reason", "city", "episode_idea"):
            if col not in have:
                self.conn.execute(f"ALTER TABLE people ADD COLUMN {col} TEXT")

    # --- generic helpers -------------------------------------------------
    def execute(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        """Run one SQL statement and save the change straight away."""
        cur = self.conn.execute(sql, tuple(params))
        self.conn.commit()
        return cur

    def one(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Row | None:
        """Run a query and return the first row, or None."""
        return self.conn.execute(sql, tuple(params)).fetchone()

    def all(self, sql: str, params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        """Run a query and return every row."""
        return self.conn.execute(sql, tuple(params)).fetchall()

    # --- key/value store -------------------------------------------------
    def get_kv(self, key: str, default: str | None = None) -> str | None:
        """Read a small saved value, such as the next allowed send time."""
        row = self.one("SELECT value FROM kv WHERE key = ?", (key,))
        return row["value"] if row else default

    def set_kv(self, key: str, value: str) -> None:
        """Save a small value, replacing any earlier one."""
        self.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    # --- campaigns -------------------------------------------------------
    def upsert_campaign(self, niche: str, brief: dict) -> int:
        """Create the campaign for a niche, or refresh its brief if it exists."""
        row = self.one("SELECT id FROM campaigns WHERE niche = ?", (niche,))
        if row:
            self.execute(
                "UPDATE campaigns SET brief_json = ? WHERE id = ?",
                (json.dumps(brief), row["id"]),
            )
            return row["id"]
        cur = self.execute(
            "INSERT INTO campaigns (niche, brief_json, created_at) VALUES (?, ?, ?)",
            (niche, json.dumps(brief), now_iso()),
        )
        return cur.lastrowid

    def campaign(self, campaign_id: int) -> sqlite3.Row:
        """Return one campaign (niche) by its ID."""
        return self.one("SELECT * FROM campaigns WHERE id = ?", (campaign_id,))

    # --- people ----------------------------------------------------------
    def update_person(self, person_id: int, **fields: Any) -> None:
        """Update any columns of a person. Lists and dicts are stored as JSON."""
        if not fields:
            return
        fields["updated_at"] = now_iso()
        cols, vals = [], []
        for key, value in fields.items():
            if isinstance(value, (list, dict)):
                value = json.dumps(value, ensure_ascii=False)
            cols.append(f"{key} = ?")
            vals.append(value)
        vals.append(person_id)
        self.execute(f"UPDATE people SET {', '.join(cols)} WHERE id = ?", vals)

    def person(self, person_id: int) -> sqlite3.Row:
        """Return one person by their ID."""
        return self.one("SELECT * FROM people WHERE id = ?", (person_id,))

    def people(self, where: str = "1=1", params: Iterable[Any] = ()) -> list[sqlite3.Row]:
        """Return everyone matching a condition, e.g. people("stage = 'approved'")."""
        return self.all(f"SELECT * FROM people WHERE {where} ORDER BY id", params)

    # --- messages and decisions -----------------------------------------
    def add_message(self, person_id: int, direction: str, kind: str, *, gmail_message_id: str | None,
                    gmail_thread_id: str | None, subject: str, body: str) -> int:
        """Record an email we sent ('out') or received ('in'). Returns its row ID."""
        cur = self.execute(
            "INSERT INTO messages (person_id, direction, kind, gmail_message_id, gmail_thread_id, "
            "subject, body, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (person_id, direction, kind, gmail_message_id, gmail_thread_id, subject, body, now_iso()),
        )
        return cur.lastrowid

    def message_seen(self, gmail_message_id: str) -> bool:
        """True if this Gmail message is already recorded, so replies are handled only once."""
        return self.one("SELECT 1 FROM messages WHERE gmail_message_id = ?", (gmail_message_id,)) is not None

    def add_decision(self, message_id: int, person_id: int, category: str, confidence: float,
                     summary: str, action_taken: str, alerted_you: bool, details: dict) -> None:
        """Record what the AI decided about a reply and what the program did."""
        self.execute(
            "INSERT INTO decisions (message_id, person_id, category, confidence, summary, "
            "action_taken, alerted_you, details_json, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (message_id, person_id, category, confidence, summary, action_taken,
             int(alerted_you), json.dumps(details, ensure_ascii=False), now_iso()),
        )

    # --- usage -----------------------------------------------------------
    def log_usage(self, provider: str, purpose: str, input_tokens: int, output_tokens: int,
                  searches: int, est_cost_usd: float) -> None:
        """Record one AI call and its estimated cost, for the spend report."""
        self.execute(
            "INSERT INTO usage (provider, purpose, input_tokens, output_tokens, searches, "
            "est_cost_usd, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (provider, purpose, input_tokens, output_tokens, searches, est_cost_usd, now_iso()),
        )


def loads(value: str | None, default: Any = None) -> Any:
    """Read a JSON column, returning ``default`` when it is empty."""
    if not value:
        return [] if default is None else default
    return json.loads(value)
