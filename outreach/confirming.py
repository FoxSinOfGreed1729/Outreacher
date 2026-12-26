"""
Confirming people on their company's own website.

The vetter's web fetch often cannot open news sites (they block it), so many
good candidates end up "Partly" or "Not confirmed". Company websites are
usually open, and their About, Team, Leadership and News pages say who runs
the company. This step reads those pages with plain code (free, no AI):

1. Download the company homepage and collect links on the same site whose
   address or link text looks like About, Team, Leadership, Founders, People,
   Board, Management, Story, Press, News or Media (up to ``max_pages``).
2. Look for the person's name on those pages.
3. Only if the name is found, a small Claude call (no web access, a fraction
   of a rupee) reads the text around the name and says whether it confirms
   their role. Any email written on those pages is offered to it too, and an
   email is kept only if it is clearly theirs (and, as always, really written
   on the page).

If the name is on the site and the role matches, the person becomes
"Confirmed", with the page as evidence. If not, nothing is lowered: the pages
checked are noted, and the "To check" list stays as it was.
"""

from __future__ import annotations

import html
import json
import logging
import re
from urllib.parse import urljoin, urlparse

import requests

from .db import Database, loads
from .llm import AIError, Claude
from .vetting import _store_email

log = logging.getLogger(__name__)

HEADERS = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) outreach-pilot"}
PAGE_WORDS = ("about", "team", "leader", "founder", "people", "board", "management",
              "story", "who-we-are", "who we are", "press", "news", "media", "company")
EMAIL_IN_TEXT = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")

CONFIRM_SYSTEM = """You check whether a company's own web pages confirm a person's
role there. You are given short extracts around each mention of the person's
name, and any email addresses written on those pages. Answer only from the
extracts. "confirmed" is true only if an extract clearly ties this person to
this organisation (any senior role counts, such as founder, co-founder, CEO,
CTO, director, chairman). "role" is the role the extract states. "claim" is one
short sentence of what the page says about them. "email" is an address only if
the extract clearly shows it is this person's own (not info@, press@ or another
person's); otherwise empty. "resolved" lists the numbers of the "to check"
items that these extracts settle."""

CONFIRM_SCHEMA = {
    "type": "object",
    "properties": {
        "confirmed": {"type": "boolean"},
        "role": {"type": "string"},
        "claim": {"type": "string"},
        "source_url": {"type": "string"},
        "email": {"type": "string"},
        "resolved": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["confirmed", "role", "claim", "source_url", "email", "resolved"],
    "additionalProperties": False,
}


def confirm_on_company_site(db: Database, claude: Claude, person_id: int, max_pages: int = 6) -> bool:
    """Try to confirm one person on their company's website. Returns True if confirmed."""
    p = db.person(person_id)
    site = company_site(p)
    if not site:
        log.info("    no company website known; skipped")
        return False
    pages = fetch_site_pages(site, max_pages)
    if not pages:
        _note(db, p, f"Company site could not be read ({site})")
        log.info("    company site could not be read")
        return False

    extracts, emails = [], set()
    for url, text in pages.items():
        for snippet in name_snippets(p["name"], text):
            extracts.append({"url": url, "text": snippet})
        emails.update(e.lower() for e in EMAIL_IN_TEXT.findall(text))
    if not extracts:
        _note(db, p, f"Name not found on {len(pages)} company page(s)")
        log.info("    name not on %d company page(s)", len(pages))
        return False

    to_check = loads(p["to_check_json"])
    prompt = (f"Person: {p['name']}\nOrganisation: {p['organisation']}\nRole we were told: {p['role']}\n\n"
              f"Extracts:\n{json.dumps(extracts[:12], ensure_ascii=False)}\n\n"
              f"Emails on these pages: {', '.join(sorted(emails)[:20]) or 'none'}\n\n"
              "To check:\n" + "\n".join(f"{i}. {x}" for i, x in enumerate(to_check)))
    try:
        v = claude.json(purpose="confirm", system=CONFIRM_SYSTEM, prompt=prompt,
                        schema=CONFIRM_SCHEMA, effort="low", max_tokens=2000)
    except AIError as exc:
        log.warning("    could not check the extracts: %s", exc)
        return False

    if v["email"] and v["source_url"]:
        _store_email(db, person_id, v["email"], v["source_url"])
    if not v["confirmed"]:
        _note(db, p, "Name is on the company site, but the role was not clear")
        log.info("    name found, role not clear")
        return False

    evidence = loads(p["evidence_json"])
    evidence.insert(0, {"claim": v["claim"], "source_url": v["source_url"]})
    resolved = set(v["resolved"])
    remaining = [x for i, x in enumerate(to_check) if i not in resolved]
    db.update_person(person_id, verification="confirmed", evidence_json=evidence,
                     to_check_json=remaining, role=v["role"] or p["role"])
    _note(db, db.person(person_id), f"Confirmed on company site: {v['source_url']}")
    log.info("    confirmed on %s", v["source_url"])
    return True


def company_site(p) -> str:
    """The company's website: the one found by the profile lookup, or a source page on its domain."""
    if p["website_url"]:
        return p["website_url"]
    words = [w for w in re.findall(r"[a-z0-9]+", (p["organisation"] or "").lower()) if len(w) > 2]
    for url in loads(p["source_urls_json"]) + [e["source_url"] for e in loads(p["evidence_json"])]:
        host = urlparse(url).netloc.lower()
        if words and any(w in host for w in words[:2]):
            return f"{urlparse(url).scheme}://{urlparse(url).netloc}/"
    return ""


def fetch_site_pages(site: str, max_pages: int) -> dict[str, str]:
    """Download the homepage and its About/Team/News-type pages. Returns {url: plain text}."""
    home = _get(site)
    if home is None:
        return {}
    pages = {site: html_to_text(home)}
    base = urlparse(site).netloc.lower().removeprefix("www.")
    candidates = []
    for href, label in re.findall(r'<a[^>]+href=["\']([^"\'#]+)["\'][^>]*>(.*?)</a>', home, flags=re.S | re.I):
        url = urljoin(site, html.unescape(href))
        if urlparse(url).netloc.lower().removeprefix("www.") != base:
            continue
        words = (urlparse(url).path + " " + html_to_text(label)).lower()
        if any(w in words for w in PAGE_WORDS) and url not in candidates and url.rstrip("/") != site.rstrip("/"):
            candidates.append(url)
    # Pages about people first, news last.
    candidates.sort(key=lambda u: 0 if re.search(r"team|leader|founder|people|board|management|about", u.lower()) else 1)
    for url in candidates[:max_pages]:
        body = _get(url)
        if body is not None:
            pages[url] = html_to_text(body)
    return pages


def _get(url: str) -> str | None:
    try:
        resp = requests.get(url, timeout=15, headers=HEADERS)
    except requests.RequestException:
        return None
    if resp.status_code != 200 or "html" not in resp.headers.get("Content-Type", "html"):
        return None
    return resp.text


def html_to_text(page: str) -> str:
    """Rough plain text of an HTML page."""
    page = re.sub(r"<(script|style|noscript)[^>]*>.*?</\1>", " ", page, flags=re.S | re.I)
    page = re.sub(r"<[^>]+>", " ", page)
    return " ".join(html.unescape(page).split())


def name_snippets(name: str, text: str, width: int = 250) -> list[str]:
    """Text around each place the person's name appears (full name, or first and last name)."""
    parts = [w for w in re.findall(r"[A-Za-z]+", name) if len(w) > 1 and w.lower() not in
             ("dr", "mr", "ms", "mrs", "prof", "lt", "gen", "col", "retd")]
    if not parts:
        return []
    patterns = [r"\s+".join(map(re.escape, parts))]
    if len(parts) > 2:
        patterns.append(re.escape(parts[0]) + r"\s+" + re.escape(parts[-1]))
    snippets = []
    for pattern in patterns:
        for m in re.finditer(pattern, text, flags=re.I):
            snippets.append(text[max(0, m.start() - width): m.end() + width])
            if len(snippets) >= 4:
                return snippets
    return snippets


def _note(db: Database, p, text: str) -> None:
    """Add a short note, without repeating one already there."""
    notes = p["notes"] or ""
    if text not in notes:
        db.update_person(p["id"], notes=(notes + ". " if notes else "") + text)
