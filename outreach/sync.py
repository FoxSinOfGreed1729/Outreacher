"""
Keeping the Google Sheet and the database in step.

push_candidates  writes the shortlist (top people per niche) to the
                 Candidates tab, keeping your existing ticks.
pull_approvals   reads your ticks and applies them:
                 - "Add to shortlist" in All found moves anyone (even a low
                   score or a rejection) into the Candidates tab. The AI's
                   score is advice; your tick decides.
                 - "Approve" in Candidates moves a shortlisted person to
                   "approved" (or back, if you untick before they are emailed).
                 Only "approved" people are ever sent a first email, so nobody
                 is emailed without your tick in Candidates.
push_activity    writes every reply decision to the Activity tab.
push_all_found   writes everyone found, with scores and reasons, to the All
                 found tab, so you can see who did not make the shortlist and why.
"""

from __future__ import annotations

from .config import Settings
from .db import Database, loads
from .emailing import preview
from .sheet import Sheet

# People in these stages are always shown, whatever their score.
CONTACTED_STAGES = ("approved", "emailed", "replied", "later", "yes", "no", "needs_you",
                    "you_took_over", "opted_out", "bounced", "closed")


def pull_approvals(db: Database, sheet: Sheet) -> int:
    """Apply your ticks from the Sheet. Returns how many people changed."""
    changed = 0
    # 1. People you pulled into the shortlist yourself from the All found tab.
    for person_id, ticked in sheet.shortlist_ticks().items():
        p = db.person(person_id)
        if p and ticked and p["stage"] in ("found", "vetted", "rejected"):
            db.update_person(person_id, stage="shortlisted")
            changed += 1
    # 2. Approvals in the Candidates tab.
    for person_id, approved in sheet.approvals().items():
        p = db.person(person_id)
        if not p:
            continue
        if approved and p["stage"] == "shortlisted":
            db.update_person(person_id, stage="approved")
            changed += 1
        elif not approved and p["stage"] == "approved" and not p["gmail_thread_id"]:
            db.update_person(person_id, stage="shortlisted")
            changed += 1
    return changed


def shortlist(db: Database, settings: Settings) -> None:
    """Mark the top vetted people of each niche as shortlisted."""
    for camp in db.all("SELECT id FROM campaigns"):
        already = db.one("SELECT COUNT(*) AS n FROM people WHERE campaign_id = ? AND stage != 'found' "
                         "AND stage != 'vetted' AND stage != 'rejected'", (camp["id"],))["n"]
        room = max(0, settings.shortlist_size - already)
        if room == 0:
            continue
        top = db.all("SELECT id FROM people WHERE campaign_id = ? AND stage = 'vetted' AND fit_score >= ? "
                     "ORDER BY fit_score DESC, appearance_count DESC LIMIT ?",
                     (camp["id"], settings.min_fit_score, room))
        for row in top:
            db.update_person(row["id"], stage="shortlisted")


def push_candidates(db: Database, sheet: Sheet, facts: dict, templates: dict) -> None:
    """Write the shortlist and everyone already contacted to the Candidates tab."""
    marks = ",".join("?" * len(CONTACTED_STAGES))
    people = db.all(
        f"SELECT p.*, c.niche FROM people p JOIN campaigns c ON c.id = p.campaign_id "
        f"WHERE p.stage = 'shortlisted' OR p.stage IN ({marks}) "
        f"ORDER BY c.niche, p.fit_score DESC", CONTACTED_STAGES)
    rows = []
    for p in people:
        evidence = loads(p["evidence_json"])
        rows.append([
            p["id"], p["niche"], p["name"], p["role"] or "", p["organisation"] or "",
            p["fit_score"] or "", p["appearance_count"] or 0, p["reason"] or "",
            p["email"] if p["email_verified"] else (f"(unconfirmed) {p['email']}" if p["email"] else ""),
            p["email_source_url"] or "", p["linkedin_url"] or "",
            "\n".join(e["source_url"] for e in evidence[:4]),
            p["stage"] != "shortlisted",  # Approve tick
            p["stage"], preview(p, facts, templates),
            "" if p["email_verified"] else (p["linkedin_draft"] or ""),
        ])
    sheet.write_candidates(rows)


def push_activity(db: Database, sheet: Sheet) -> None:
    """Write every reply decision to the Activity tab, newest first."""
    rows = db.all("SELECT d.*, p.name, c.niche FROM decisions d JOIN people p ON p.id = d.person_id "
                  "JOIN campaigns c ON c.id = p.campaign_id ORDER BY d.at DESC")
    sheet.write_activity([[r["at"], r["name"], r["niche"], r["category"], round(r["confidence"], 2),
                           r["summary"] or "", r["action_taken"], "yes" if r["alerted_you"] else "no"]
                          for r in rows])


def push_all_found(db: Database, sheet: Sheet) -> None:
    """Write every person found, best scores first, to the All found tab."""
    people = db.all("SELECT p.*, c.niche FROM people p JOIN campaigns c ON c.id = p.campaign_id "
                    "ORDER BY c.niche, COALESCE(p.fit_score, -1) DESC")
    sheet.write_all_found([[
        p["id"], p["niche"], p["name"], p["role"] or "", p["organisation"] or "", p["stage"],
        "" if p["fit_score"] is None else p["fit_score"],
        p["stage"] not in ("found", "vetted", "rejected"),  # "Add to shortlist" tick
        p["reason"] or "", p["notes"] or "",
        p["found_reason"] or "", p["email"] or "", p["linkedin_url"] or "",
        "\n".join(loads(p["source_urls_json"])[:4]),
    ] for p in people])
