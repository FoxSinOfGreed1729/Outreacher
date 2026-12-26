"""
What the host looks for in a guest, and learning it from their picks.

The host chooses guests in the All found tab. The AI never chooses for them;
it uses what they like to search in better places and to give a score, which
is only a guide.

It knows their taste from two things:
1. The Taste tab of the Sheet: plain sentences you can edit at any time. A
   row with a niche Code applies to that niche; a row without one applies to all.
2. Their picks: everyone marked Yes or No in All found, with the reason if
   they gave one. An empty pick means "not decided", never "no".

``rescore`` updates the scores of undecided people after new picks. It reuses
the notes already saved, so it opens no pages and runs no searches.
"""

from __future__ import annotations

import json
import logging

from .db import Database
from .llm import AIError, Claude

log = logging.getLogger(__name__)

MAX_YES, MAX_NO = 25, 15  # most recent examples given to the AI
BATCH = 20  # people scored per AI call

RESCORE_SYSTEM = """You help a podcast host by estimating how likely they are to pick
each person as a guest. You are given what the host looks for, people they
picked or turned down, and people they have not decided on yet. Give each
undecided person a score from 0 to 100 for how well they match the host's
taste. Learn the pattern behind the picks, not just the sectors. Use the full
range, so the scores separate people. Do not lower a score because details are
unconfirmed or because little was found about them. Return every ID once."""

RESCORE_SCHEMA = {
    "type": "object",
    "properties": {"scores": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "integer"}, "score": {"type": "integer"}},
        "required": ["id", "score"], "additionalProperties": False}}},
    "required": ["scores"], "additionalProperties": False,
}


def taste_text(db: Database, rows: list[dict], brief: dict, campaign_id: int) -> str:
    """Everything known about the host's taste for one niche, as text for the AI."""
    code = str(brief.get("Code") or "").strip().lower()
    niche = str(brief.get("Niche") or "").strip().lower()
    wanted = [r["What he looks for"].strip() for r in rows
              if str(r.get("What he looks for") or "").strip()
              and str(r.get("Niche code (empty = all)") or "").strip().lower() in ("", code, niche)]
    parts = []
    if wanted:
        parts.append("What the host looks for:\n" + "\n".join(f"- {w}" for w in wanted))
    for pick, title, limit in (("yes", "People the host picked", MAX_YES),
                               ("no", "People the host turned down", MAX_NO)):
        # Picks from this niche come first, then the newest from other niches.
        people = db.all("SELECT * FROM people WHERE pick = ? ORDER BY (campaign_id = ?) DESC, "
                        "updated_at DESC, id LIMIT ?", (pick, campaign_id, limit))
        if people:
            parts.append(f"{title}:\n" + "\n".join(f"- {_example(p)}" for p in people))
    return "\n\n".join(parts)


def _example(p) -> str:
    """One picked or turned-down person in a line."""
    line = f"{p['name']}, {p['organisation'] or 'no organisation'}: {(p['reason'] or p['found_reason'] or '')[:200]}"
    return line + (f" Host's reason: {p['pick_reason']}" if p["pick_reason"] else "")


def rescore(db: Database, claude: Claude, campaign_id: int, taste: str) -> int:
    """Score the undecided people of one niche again, using the host's taste. Returns how many."""
    people = db.people("campaign_id = ? AND stage = 'vetted' AND COALESCE(pick, '') = ''", (campaign_id,))
    updated = 0
    for start in range(0, len(people), BATCH):
        batch = {p["id"]: p for p in people[start:start + BATCH]}
        listing = [{"id": p["id"], "name": p["name"], "role": p["role"], "organisation": p["organisation"],
                    "city": p["city"], "about": (p["reason"] or p["found_reason"] or "")[:500]}
                   for p in batch.values()]
        try:
            answer = claude.json(purpose="rescore", system=RESCORE_SYSTEM, schema=RESCORE_SCHEMA,
                                 prompt=f"{taste}\n\nUndecided people:\n{json.dumps(listing, ensure_ascii=False)}",
                                 effort="medium", max_tokens=8000)
        except AIError as exc:
            log.warning("  could not rescore %d people: %s", len(batch), exc)
            continue
        for row in answer["scores"]:
            if row["id"] in batch:
                db.update_person(row["id"], fit_score=max(0, min(100, int(row["score"]))))
                updated += 1
    return updated
