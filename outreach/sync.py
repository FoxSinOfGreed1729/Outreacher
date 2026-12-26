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
pull_reviews     reads your reason notes and any edits you made to the email
                 preview, and stores them; an edited preview is what gets sent.
push_all_found   writes everyone found, with scores and reasons, to the All
                 found tab, so you can see who did not make the shortlist and why.
"""

from __future__ import annotations

from .config import Settings
from .db import Database, loads
from .emailing import first_email, parse_preview, preview, render, template_values
from .sheet import PREVIEW_HEADER, REASON_HEADER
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


# The first-email template used before the warmer version (December 2026).
# Used only to repair previews that an earlier version mistook for your edits.
LEGACY_FIRST_SUBJECT = "Invitation to speak on {show_name}"
LEGACY_FIRST_BODY = (
    "Dear {greeting_name},\n\n{personal_line}\n\nI'm writing on behalf of {host_name}, host of "
    "{show_name}, a podcast about {show_topics}. We would be honoured to have you as a guest "
    "for a conversation of about {episode_length}, recorded {recording_mode}.\n\nWould you be "
    "open to it? If so, I'd be glad to share more details and find a time that suits you.\n\n"
    "Warm regards,\n{signature}\n\nIf you'd prefer not to hear from us again, just reply and "
    "let me know.")


def _shown_key(person_id: int) -> str:
    """Where the preview last written to the Sheet for this person is kept."""
    return f"shown_preview:{person_id}"


def pull_reviews(db: Database, sheet: Sheet, facts: dict, templates: dict) -> int:
    """
    Store your notes from the Candidates tab:
    - the reason you wrote for approving or not (kept for refining the AI later)
    - your edits to the email preview, which then replace the generated email.
    A preview counts as edited only if it differs from what the program last
    wrote there, so a template or Fact sheet change is never mistaken for your edit.
    Returns how many edited emails were picked up.
    """
    edits = 0
    for row in sheet.candidate_rows():
        p = db.person(int(row["ID"]))
        if not p:
            continue
        reason = (row.get(REASON_HEADER) or "").strip()
        if reason != (p["decision_reason"] or ""):
            db.update_person(p["id"], decision_reason=reason)

        if p["gmail_thread_id"]:
            continue  # already sent; nothing to edit
        shown = db.get_kv(_shown_key(p["id"]))
        if shown is None and p["custom_body"] and _is_legacy(p, facts):
            # An earlier version stored an unedited old-style preview as your edit; undo that.
            db.update_person(p["id"], custom_subject=None, custom_body=None)
            p = db.person(p["id"])
        # Only emails not yet sent can be edited; older Sheets used "Email preview".
        cell = row.get(PREVIEW_HEADER, row.get("Email preview", ""))
        if not p["personal_line"] or not cell.strip() or not templates:
            continue
        if shown is not None and _same(cell, shown):
            continue  # unchanged since the program wrote it
        subject, body = parse_preview(cell)
        referrer = db.person(p["referred_by"])["name"] if p["referred_by"] else ""
        current_subject, current_body = first_email(p, facts, templates, referrer)
        if _same(body, current_body) and (not subject or subject == current_subject):
            continue
        if shown is None and _is_legacy_text(p, facts, subject, body):
            continue  # an old-style preview nobody edited
        db.update_person(p["id"], custom_subject=subject or current_subject, custom_body=body)
        edits += 1
    return edits


def _is_legacy(p, facts: dict) -> bool:
    """True if this person's stored email is just the old template, unedited."""
    return _is_legacy_text(p, facts, p["custom_subject"] or "", p["custom_body"] or "")


def _is_legacy_text(p, facts: dict, subject: str, body: str) -> bool:
    values = template_values(p, facts)
    return _same(body, render(LEGACY_FIRST_BODY, values)) and (
        not subject or subject == render(LEGACY_FIRST_SUBJECT, values))


def _same(a: str, b: str) -> bool:
    """Compare two email texts, ignoring line-ending and trailing-space differences."""
    norm = lambda t: "\n".join(line.rstrip() for line in t.replace("\r\n", "\n").strip().split("\n"))
    return norm(a) == norm(b)


def background(p) -> str:
    """A short background on the person for your approve/deny decision, from the vetting."""
    parts = [", ".join(x for x in (p["role"], p["organisation"]) if x)]
    if p["reason"]:
        parts.append(p["reason"])
    facts = [e["claim"] for e in loads(p["evidence_json"])[:3]]
    if facts:
        parts.append("Key facts: " + "; ".join(facts))
    shows = [a["title"] for a in loads(p["appearances_json"])[:3]]
    if shows:
        parts.append("Appearances: " + "; ".join(shows))
    if p["media_exposure"]:
        parts.append(f"Media: {p['media_exposure']}")
    if p["alternative_speaker"]:
        parts.append(f"Could also send: {p['alternative_speaker']}")
    if p["referred_by"]:
        parts.append(p["found_reason"] or "Referred by a contact")
    if p["notes"]:
        parts.append(f"Notes: {p['notes']}")
    return "\n".join(x for x in parts if x)


NO_LINKEDIN = "Not found by search: please check"
VERIFIED_LABELS = {"confirmed": "Confirmed", "partly": "Partly",
                   "unconfirmed": "Not confirmed: see To check"}


def verified_label(p) -> str:
    """How much of the vetting rests on pages that were actually read."""
    return VERIFIED_LABELS.get(p["verification"] or "", "")


def to_check(p) -> str:
    """The items you may want to confirm yourself, one per line."""
    return "\n".join(f"- {x}" for x in loads(p["to_check_json"]))


# How much the verification adds to or takes from the fit score when ranking
# the shortlist. A strong fit we could confirm beats an equal fit we could not.
VERIFICATION_BONUS = {"confirmed": 5, "partly": 0, "unconfirmed": -10}


def strength(p) -> int:
    """Rank used for the shortlist: fit score adjusted for how well it was verified."""
    return (p["fit_score"] or 0) + VERIFICATION_BONUS.get(p["verification"] or "", 0)


def shortlist(db: Database, settings: Settings) -> None:
    """
    Put the strongest vetted people of each niche into the Candidates tab, up
    to ``shortlist_size`` per niche (people already shortlisted, approved or
    contacted count towards it, and are never removed). Only people with a fit
    score of at least ``min_fit_score`` qualify, so a niche can end up with
    fewer: a short strong list is better than a padded one. At most one person
    per organisation is chosen; the others stay in the All found tab.
    """
    for camp in db.all("SELECT id FROM campaigns"):
        taken = db.all("SELECT organisation FROM people WHERE campaign_id = ? AND stage NOT IN "
                       "('found', 'vetted', 'rejected')", (camp["id"],))
        room = max(0, settings.shortlist_size - len(taken))
        if room == 0:
            continue
        orgs = {_org_key(r["organisation"]) for r in taken} - {""}
        pool = db.all("SELECT * FROM people WHERE campaign_id = ? AND stage = 'vetted' AND fit_score >= ?",
                      (camp["id"], settings.min_fit_score))
        pool.sort(key=lambda p: (strength(p), p["appearance_count"] or 0), reverse=True)
        for p in pool:
            if room == 0:
                break
            org = _org_key(p["organisation"])
            if org and org in orgs:
                continue  # someone from this organisation is already on the list
            db.update_person(p["id"], stage="shortlisted")
            orgs.add(org)
            room -= 1


def _org_key(name) -> str:
    """Organisation name reduced for comparison ("Skyroot Aerospace Pvt. Ltd." -> "skyroot aerospace")."""
    import re
    text = re.sub(r"\(.*?\)", " ", (name or "").lower())
    text = re.sub(r"\b(pvt|private|ltd|limited|inc|llp|technologies|technology|tech)\b\.?", " ", text)
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", text).split())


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
        referrer = db.person(p["referred_by"])["name"] if p["referred_by"] else ""
        rows.append([
            p["id"], p["niche"], p["name"], p["fit_score"] or "", verified_label(p),
            background(p), to_check(p),
            p["stage"] != "shortlisted",  # Approve tick
            p["decision_reason"] or "",
            _remember_preview(db, p, preview(p, facts, templates, referrer) if templates else ""),
            p["email"] if p["email_verified"] else (f"(unconfirmed) {p['email']}" if p["email"] else ""),
            p["email_source_url"] or "", p["linkedin_url"] or NO_LINKEDIN, p["website_url"] or "",
            "\n".join(e["source_url"] for e in evidence[:4]),
            p["media_exposure"] or "", p["stage"],
            "" if p["email_verified"] else (p["linkedin_draft"] or ""),
        ])
    sheet.write_candidates(rows)


def _remember_preview(db: Database, p, text: str) -> str:
    """Note the preview written to the Sheet, so a later sync can tell your edits apart."""
    if text and not p["gmail_thread_id"]:
        db.set_kv(_shown_key(p["id"]), text)
    return text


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
        verified_label(p), p["reason"] or "", to_check(p), p["notes"] or "",
        p["found_reason"] or "", p["email"] or "",
        p["linkedin_url"] or (NO_LINKEDIN if p["stage"] != "found" else ""), p["website_url"] or "",
        "\n".join(loads(p["source_urls_json"])[:6]),
    ] for p in people])
