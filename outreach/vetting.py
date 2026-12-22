"""
Vetting people and finding their contact details.

For each person the Finder found:

1. Vetter (Claude Haiku with web fetch) opens up to a few of the pages where
   the person appeared, confirms who they are, and scores how well they fit
   the brief. Every fact it keeps must come with the page it came from.
   It also counts their podcast, TV and talk appearances, as a sign of how
   comfortable they are speaking.
2. Contact finder (Gemini + Google Search, free within the monthly allowance)
   looks for a published email address for well-scoring people who still have
   none, plus a LinkedIn profile link.
3. Email check: the program downloads the page the email was found on and
   confirms the address really appears there. Unconfirmed emails are never
   used for sending.
"""

from __future__ import annotations

import json
import logging
import re

import requests

from .db import Database, loads
from .llm import AIError, Claude, Gemini, extract_json

log = logging.getLogger(__name__)

VETTER_SYSTEM = """You vet potential guests for an Indian podcast.
You are given a person's name, what a search said about them, and the pages
where they appeared. Always open at least one of those pages with the
web_fetch tool before you score, and more if the first does not settle it
(you may follow links on them, such as an About or Contact page). Then decide:

- Is this clearly one specific, real person? If pages could be about
  different people with the same name, say you are not confident.
- How well do they fit the brief, from 0 (not at all) to 100 (ideal)?
  Weigh relevance to the niche, seniority and credibility, and how
  comfortable they seem speaking in public (podcasts, TV, talks, YouTube).
- Does anything in the brief's exclusions apply?

Rules:
- Every claim in "evidence" must name the exact page it came from.
- Only report an email address that is written on a page you opened, and give
  that page. Never guess an email from a name pattern.
- Ignore irrelevant personal details. Keep only what helps judge fit.
- If you cannot open any page, judge only from what you were given and keep
  the score below 50."""

VETTER_SCHEMA = {
    "type": "object",
    "properties": {
        "confident_same_person": {"type": "boolean"},
        "disqualified": {"type": "boolean"},
        "disqualify_reason": {"type": "string"},
        "fit_score": {"type": "integer"},
        "reason": {"type": "string", "description": "two sentences on why they fit or not"},
        "role": {"type": "string"},
        "organisation": {"type": "string"},
        "evidence": {"type": "array", "items": {
            "type": "object",
            "properties": {"claim": {"type": "string"}, "source_url": {"type": "string"}},
            "required": ["claim", "source_url"], "additionalProperties": False}},
        "appearances": {"type": "array", "items": {
            "type": "object",
            "properties": {"title": {"type": "string"}, "url": {"type": "string"},
                           "kind": {"type": "string", "enum": ["podcast", "tv", "talk", "youtube", "other"]}},
            "required": ["title", "url", "kind"], "additionalProperties": False}},
        "email": {"type": "string", "description": "empty if none was written on an opened page"},
        "email_source_url": {"type": "string"},
        "linkedin_url": {"type": "string"},
    },
    "required": ["confident_same_person", "disqualified", "disqualify_reason", "fit_score",
                 "reason", "role", "organisation", "evidence", "appearances", "email",
                 "email_source_url", "linkedin_url"],
    "additionalProperties": False,
}

CONTACT_PROMPT = """Search Google for how to contact this person professionally:
{name}, {role}, {organisation} (India).

Look for an email address published on an official, institutional, personal
or publisher website, and for their LinkedIn profile.

Answer with only JSON, no other text:
{{"email": "address, or empty if none is published",
  "email_page": "the page where that email is written",
  "linkedin_url": "their LinkedIn profile URL, or empty"}}
Never guess an email from a name pattern."""


def vet_person(db: Database, claude: Claude, person_id: int, max_pages: int) -> None:
    """Vet one person and store the result. Stage becomes 'vetted' or 'rejected'."""
    p = db.person(person_id)
    camp = db.campaign(p["campaign_id"])
    brief = json.loads(camp["brief_json"])
    prompt = (
        f"Niche: {camp['niche']}\n"
        f"Brief: {json.dumps(brief, ensure_ascii=False)}\n"
        f"Guest profile: {camp['profile_json']}\n\n"
        f"Person: {p['name']}\n"
        f"Search said: {p['role']} at {p['organisation']}. {p['found_reason']}\n"
        f"Pages where they appeared:\n" + "\n".join(loads(p["source_urls_json"])))
    try:
        v = claude.json(purpose="vetter", system=VETTER_SYSTEM, prompt=prompt, schema=VETTER_SCHEMA,
                        fetch_pages=max_pages, effort="medium", max_tokens=12000)
    except AIError as exc:
        log.warning("  could not vet %s: %s", p["name"], exc)
        return

    rejected = (not v["confident_same_person"]) or v["disqualified"]
    note = v["disqualify_reason"] if v["disqualified"] else (
        "" if v["confident_same_person"] else "Identity unclear")
    # Record whether the score rests on real pages or only on the search snippet.
    fetch = claude.last_fetch
    pages_note = f"Pages opened: {fetch['opened']}"
    if fetch["failed"]:
        pages_note += f", failed: {fetch['failed']} ({', '.join(sorted(set(fetch['errors'])))})"
    note = f"{note}. {pages_note}" if note else pages_note
    db.update_person(
        person_id,
        stage="rejected" if rejected else "vetted",
        fit_score=max(0, min(100, int(v["fit_score"]))),
        reason=v["reason"], notes=note,
        role=v["role"] or p["role"], organisation=v["organisation"] or p["organisation"],
        evidence_json=v["evidence"], appearances_json=v["appearances"],
        appearance_count=len(v["appearances"]),
        linkedin_url=_clean_linkedin(v["linkedin_url"]),
    )
    if v["email"] and v["email_source_url"]:
        _store_email(db, person_id, v["email"], v["email_source_url"])
    log.info("    score %s, %s. %s", v["fit_score"], "rejected" if rejected else "kept", note)


def find_contact(db: Database, gemini: Gemini, person_id: int) -> None:
    """Search Google for a published email and LinkedIn link for one person."""
    p = db.person(person_id)
    try:
        result = gemini.search(purpose="contact", prompt=CONTACT_PROMPT.format(
            name=p["name"], role=p["role"] or "", organisation=p["organisation"] or ""))
        found = extract_json(result.text)
    except AIError as exc:
        log.warning("  contact search failed for %s: %s", p["name"], exc)
        return
    if not isinstance(found, dict):
        return
    if found.get("linkedin_url") and not p["linkedin_url"]:
        db.update_person(person_id, linkedin_url=_clean_linkedin(found["linkedin_url"]))
    if found.get("email") and found.get("email_page"):
        _store_email(db, person_id, found["email"], found["email_page"])


# ---------------------------------------------------------------------------
# Email checks
# ---------------------------------------------------------------------------
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+'-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")


def _store_email(db: Database, person_id: int, email: str, page: str) -> None:
    """Keep an email only if it looks valid and really appears on the page."""
    email = email.strip().strip(".").lower()
    if not EMAIL_RE.match(email):
        return
    verified = email_on_page(email, page)
    current = db.person(person_id)
    # Never replace an already-verified email with an unverified one.
    if current["email_verified"] and not verified:
        return
    db.update_person(person_id, email=email, email_source_url=page, email_verified=int(verified))


def email_on_page(email: str, url: str) -> bool:
    """Download ``url`` and check the email address is written on it."""
    try:
        resp = requests.get(url, timeout=15, headers={"User-Agent": "Mozilla/5.0 (outreach-pilot)"})
    except requests.RequestException:
        return False
    if resp.status_code != 200:
        return False
    return email in normalise_page_text(resp.text)


def normalise_page_text(text: str) -> str:
    """Undo common ways sites hide emails: "name [at] site [dot] in", "name(at)site.in"."""
    t = text.lower()
    t = re.sub(r"\s*[\[\(\{]\s*at\s*[\]\)\}]\s*", "@", t)
    t = re.sub(r"\s*[\[\(\{]\s*dot\s*[\]\)\}]\s*", ".", t)
    t = re.sub(r"\s+at\s+(?=[a-z0-9.-]+\s*(\.|dot))", "@", t)
    t = re.sub(r"\s+dot\s+", ".", t)
    t = t.replace("&#64;", "@").replace("&#46;", ".")
    return t


def _clean_linkedin(url: str) -> str:
    """Keep a LinkedIn link only if it points to a personal profile."""
    url = (url or "").strip()
    return url if "linkedin.com/in/" in url else ""
