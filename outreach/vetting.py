"""
Looking people up, vetting them, and finding their contact details.

For each person the Finder found:

1. Profile lookup (Gemini + Google Search, free within the monthly allowance)
   searches their name and company and collects real pages: the company
   website, their LinkedIn profile link (taken from search results; LinkedIn
   itself is never opened or scraped), interviews, talks and articles, and a
   published email if there is one. Every person gets this, so nobody reaches
   vetting with nothing to read.
2. Vetter (Claude Haiku with web fetch) opens the most useful of those pages
   and judges two things separately:
     - fit: how likely the host is to pick them, assuming what we found is
       true. This is only a guide: the host chooses from everyone found.
     - verification: how much of that we could actually confirm
   Anything it could not confirm goes into a "to check" list for you, instead
   of lowering the score. Only a clear mismatch with the brief, or pages that
   are plainly about a different person, lead to a rejection.
   Past podcasts and talks are shown as information, not a requirement.
3. Email check: the program downloads the page an email was found on and
   confirms the address is really written there. Unconfirmed emails are
   never used for sending.
"""

from __future__ import annotations

import json
import logging
import re

import requests

from .db import Database, loads
from .llm import AIError, Claude, Gemini, extract_json

log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 1. Profile lookup
# ---------------------------------------------------------------------------
PROFILE_PROMPT = """Search Google for this person and their work:
{name}, {role} at {organisation} (India).

Find real pages about THIS person:
- the official website of their company or organisation
- their LinkedIn profile URL (linkedin.com/in/...), as shown in search results
- their personal website or blog, if any
- interviews, podcasts, talks, news articles or profiles about them (up to 5)
- a professional email address published on an official or personal site

Answer with only JSON, no other text:
{{"company_website": "", "personal_website": "", "linkedin_url": "",
  "email": "", "email_page": "",
  "pages": [{{"title": "", "url": ""}}]}}
Leave a field empty if you did not find it. Never guess a URL or an email."""


def look_up_profile(db: Database, gemini: Gemini, person_id: int) -> None:
    """Collect real pages, a LinkedIn link, a website and maybe an email for one person."""
    p = db.person(person_id)
    try:
        result = gemini.search(purpose="profile", prompt=PROFILE_PROMPT.format(
            name=p["name"], role=p["role"] or "", organisation=p["organisation"] or ""))
        found = extract_json(result.text)
    except AIError as exc:
        log.warning("    profile lookup failed for %s: %s", p["name"], exc)
        return
    if not isinstance(found, dict):
        found = {}

    website = _clean_url(found.get("company_website")) or _clean_url(found.get("personal_website"))
    pages = [_clean_url(x.get("url")) for x in found.get("pages", []) if isinstance(x, dict)]
    # Pages Google actually returned come first; then the ones Gemini listed.
    urls = loads(p["source_urls_json"])
    for url in [s.url for s in result.sources] + [website] + pages + [_clean_url(found.get("personal_website"))]:
        if url and url not in urls and "linkedin.com" not in url:
            urls.append(url)

    updates = {"source_urls_json": urls[:10]}
    if website and not p["website_url"]:
        updates["website_url"] = website
    linkedin = _clean_linkedin(found.get("linkedin_url", ""))
    if not linkedin:  # sometimes the profile link only appears among the sources
        linkedin = next((s.url for s in result.sources if "linkedin.com/in/" in s.url), "")
    if linkedin and not p["linkedin_url"]:
        updates["linkedin_url"] = linkedin
    db.update_person(person_id, **updates)
    if found.get("email") and found.get("email_page"):
        _store_email(db, person_id, found["email"], found["email_page"])
    log.info("    looked up: %d page(s), LinkedIn %s, website %s", len(urls[:10]),
             "found" if updates.get("linkedin_url") or p["linkedin_url"] else "not found",
             "found" if website or p["website_url"] else "not found")


# ---------------------------------------------------------------------------
# 2. Vetter
# ---------------------------------------------------------------------------
VETTER_SYSTEM = """You vet potential guests for an Indian podcast and brief the person
who makes the final decision. You are given the brief, the person, and pages
about them. Open the most useful pages with the web_fetch tool before you
judge: prefer the company website, news articles and interview write-ups
(YouTube and LinkedIn pages usually cannot be opened). You may follow links
on pages you open, such as an About, Team or Contact page.

Judge two things SEPARATELY:

1. fit_score (0-100): how likely the host is to pick this person for this
   brief, ASSUMING the information you have is accurate. If you are told what
   the host looks for and whom they picked, that matters most. Otherwise weigh
   relevance to the brief, what they have built or done, how interesting their
   story is likely to be for the audience, and credibility. The score is only a
   guide; the host sees everyone and decides. Lack of past podcasts or media is
   NOT a reason for a low score: many great guests have never been on a
   podcast. Missing or unopenable pages are NOT a reason for a low score.

2. identity and verification:
   identity = "confirmed" if pages you opened clearly describe this person in
   this role; "likely" if the information is consistent but you could not
   open a page that confirms it; "ambiguous" if it could be several people;
   "different_person" only if the pages clearly show the search mixed up
   someone else.

Put everything you could not confirm, and every sharp question worth asking
before inviting them, into "to_check": short, specific items the decision
maker can verify in a minute (e.g. "Confirm he is still CEO in 2026", "Check
whether the product is original technology or a wrapper around third-party
AI models", "Confirm the company is Indian-founded").

Also:
- city: the city they or their organisation are based in, or "" if unknown.
- episode_idea: one plain sentence on the story an episode with them could
  tell. Base it only on what you were given or read. "" if there is too little.
- media_exposure: one line on past podcasts, TV, talks or press, or
  "None found" (this is information, not a requirement).
- alternative_speaker: if the person is very senior or busy, or seems
  media-shy, note who else at the company might speak (e.g. "Co-founder and
  CTO, or head of communications"); otherwise empty.
- disqualified: true only if something in the brief's exclusions clearly
  applies, with the reason.
- Every claim in "evidence" must name the exact page it came from.
- Only report an email that is written on a page you opened, with that page.
  Never guess an email from a name pattern.
- Ignore irrelevant personal details."""

VETTER_SCHEMA = {
    "type": "object",
    "properties": {
        "identity": {"type": "string", "enum": ["confirmed", "likely", "ambiguous", "different_person"]},
        "disqualified": {"type": "boolean"},
        "disqualify_reason": {"type": "string"},
        "fit_score": {"type": "integer"},
        "reason": {"type": "string", "description": "two or three sentences on why they fit or not"},
        "to_check": {"type": "array", "items": {"type": "string"}},
        "media_exposure": {"type": "string"},
        "alternative_speaker": {"type": "string"},
        "city": {"type": "string"},
        "episode_idea": {"type": "string"},
        "role": {"type": "string"},
        "organisation": {"type": "string"},
        "evidence": {"type": "array", "items": {
            "type": "object",
            "properties": {"claim": {"type": "string"}, "source_url": {"type": "string"}},
            "required": ["claim", "source_url"], "additionalProperties": False}},
        "appearances": {"type": "array", "items": {
            "type": "object",
            "properties": {"title": {"type": "string"}, "url": {"type": "string"},
                           "kind": {"type": "string", "enum": ["podcast", "tv", "talk", "youtube", "press", "other"]}},
            "required": ["title", "url", "kind"], "additionalProperties": False}},
        "email": {"type": "string", "description": "empty if none was written on an opened page"},
        "email_source_url": {"type": "string"},
        "linkedin_url": {"type": "string"},
        "website_url": {"type": "string"},
    },
    "required": ["identity", "disqualified", "disqualify_reason", "fit_score", "reason", "to_check",
                 "media_exposure", "alternative_speaker", "city", "episode_idea", "role", "organisation", "evidence",
                 "appearances", "email", "email_source_url", "linkedin_url", "website_url"],
    "additionalProperties": False,
}


def verification_level(identity: str, pages_opened: int, evidence_count: int) -> str:
    """
    How much of the vetting rests on pages we actually read:
    confirmed  identity confirmed from at least one opened page with evidence
    partly     consistent information, but not fully confirmed
    unconfirmed  nothing could be opened, or the identity is ambiguous
    """
    if identity == "confirmed" and pages_opened and evidence_count:
        return "confirmed"
    if identity == "ambiguous" or not pages_opened:
        return "unconfirmed"
    return "partly"


def vet_person(db: Database, claude: Claude, person_id: int, max_pages: int, taste: str = "") -> None:
    """Vet one person and store the result. ``taste`` is what the host looks for. Stage becomes 'vetted' or 'rejected'."""
    p = db.person(person_id)
    camp = db.campaign(p["campaign_id"])
    brief = json.loads(camp["brief_json"])
    pages = loads(p["source_urls_json"])
    known = [f"Website: {p['website_url']}" if p["website_url"] else "",
             f"LinkedIn (from search results, cannot be opened): {p['linkedin_url']}" if p["linkedin_url"] else ""]
    prompt = (
        f"Niche: {camp['niche']}\n"
        f"Brief: {json.dumps(brief, ensure_ascii=False)}\n"
        f"Guest profile: {camp['profile_json']}\n\n"
        + (f"{taste}\n\n" if taste else "") +
        f"Person: {p['name']}\n"
        f"Search said: {p['role']} at {p['organisation']}. {p['found_reason']}\n"
        + "\n".join(x for x in known if x) + "\n"
        + ("Pages about them:\n" + "\n".join(pages) if pages else "No pages were found for them."))
    try:
        v = claude.json(purpose="vetter", system=VETTER_SYSTEM, prompt=prompt, schema=VETTER_SCHEMA,
                        fetch_pages=max_pages, effort="medium", max_tokens=12000)
    except AIError as exc:
        log.warning("    could not vet %s: %s", p["name"], exc)
        return

    fetch = claude.last_fetch
    verified = verification_level(v["identity"], fetch["opened"], len(v["evidence"]))
    # Only a real mismatch rejects someone. Missing information never does.
    rejected = v["disqualified"] or v["identity"] == "different_person"
    notes = []
    if v["disqualified"]:
        notes.append(f"Excluded: {v['disqualify_reason']}")
    if v["identity"] == "different_person":
        notes.append("Search mixed up a different person")
    notes.append(f"Pages opened: {fetch['opened']}"
                 + (f", failed: {fetch['failed']} ({', '.join(sorted(set(fetch['errors'])))})"
                    if fetch["failed"] else ""))
    to_check = list(v["to_check"])
    if not (p["linkedin_url"] or _clean_linkedin(v["linkedin_url"])):
        to_check.append("LinkedIn not found by our search; please look it up (this says nothing about them)")

    updates = dict(
        stage="rejected" if rejected else "vetted",
        fit_score=max(0, min(100, int(v["fit_score"]))),
        reason=v["reason"], notes=". ".join(notes),
        verification=verified, to_check_json=to_check,
        media_exposure=v["media_exposure"], alternative_speaker=v["alternative_speaker"],
        city=v.get("city", ""), episode_idea=v.get("episode_idea", ""),
        role=v["role"] or p["role"], organisation=v["organisation"] or p["organisation"],
        evidence_json=v["evidence"], appearances_json=v["appearances"],
        appearance_count=len(v["appearances"]),
    )
    # Never replace links we already have with empty ones.
    if _clean_linkedin(v["linkedin_url"]) and not p["linkedin_url"]:
        updates["linkedin_url"] = _clean_linkedin(v["linkedin_url"])
    if _clean_url(v["website_url"]) and not p["website_url"]:
        updates["website_url"] = _clean_url(v["website_url"])
    db.update_person(person_id, **updates)
    if v["email"] and v["email_source_url"]:
        _store_email(db, person_id, v["email"], v["email_source_url"])
    log.info("    fit %s, %s, %s. %s", v["fit_score"], verified,
             "rejected" if rejected else "kept", ". ".join(notes))


# ---------------------------------------------------------------------------
# Contact lookup for people you add by hand (the profile lookup covers the rest)
# ---------------------------------------------------------------------------
CONTACT_PROMPT = """Search Google for how to contact this person professionally:
{name}, {role}, {organisation} (India).

Look for an email address published on an official, institutional, personal
or publisher website, and for their LinkedIn profile.

Answer with only JSON, no other text:
{{"email": "address, or empty if none is published",
  "email_page": "the page where that email is written",
  "linkedin_url": "their LinkedIn profile URL, or empty"}}
Never guess an email from a name pattern."""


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


def _clean_url(url) -> str:
    """Keep only real http(s) links."""
    url = (url or "").strip() if isinstance(url, str) else ""
    return url if url.startswith(("http://", "https://")) else ""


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
