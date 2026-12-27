"""
Opens web pages from your computer and checks that a quote really is on the page.

A site that says no (in robots.txt, or by refusing the request) is left alone, and the
program looks for the same fact on another site. LinkedIn, YouTube and social sites are
never opened: their links are only shown to you as search results. Job sites are skipped.
"""

from __future__ import annotations

import html
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass
from datetime import date
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests

from .runlog import RunLog

AGENT = "GuestFinder"
HEADERS = {"User-Agent": f"Mozilla/5.0 (X11; Linux x86_64) {AGENT}/1.0"}
NEVER_OPEN = ("linkedin.com", "youtube.com", "youtu.be", "facebook.com", "instagram.com", "x.com",
              "twitter.com", "threads.net", "reddit.com", "quora.com", "pinterest.com",
              "glassdoor.com", "glassdoor.co.in", "scribd.com",
              # Job adverts, which a job title in a search brings up.
              "naukri.com", "indeed.com", "foundit.in", "shine.com", "timesjobs.com", "ambitionbox.com",
              "internshala.com", "jooble.org", "apna.co", "freejobalert.com", "sarkariresult.com")
MAX_BYTES = 4_000_000
MAX_TEXT = 40_000  # characters of a page the AI is shown, about 10,000 tokens

_PUBLISHED = [
    r'(?:article:published_time|datePublished|publish-date|pubdate)["\'][^>]{0,40}?content=["\'](\d{4}-\d\d-\d\d)',
    r'content=["\'](\d{4}-\d\d-\d\d)[^"\']*["\'][^>]{0,40}?article:published_time',
    r'"datePublished"\s*:\s*"(\d{4}-\d\d-\d\d)',
    r'<time[^>]+datetime=["\'](\d{4}-\d\d-\d\d)',
]
_DEATH = (r"\b(died|dies|dead|death|passe[sd] away|passing|demise|obituary|last rites|funeral|cremat\w+|"
          r"killed|murdered|assassinated|condol\w+|mourn\w*|late)\b")
# Words in a name that don't help to find the person on a page.
_TITLES = {"dr", "mr", "ms", "mrs", "prof", "shri", "smt", "lt", "gen", "col", "maj", "capt",
           "brig", "cdr", "retd", "general", "colonel", "major", "captain", "brigadier",
           "commander", "admiral", "marshal", "air", "vice", "wing", "subedar", "lieutenant",
           "professor"}


@dataclass(frozen=True)
class Page:
    """A page that was opened and read."""
    url: str
    title: str
    text: str
    published: date | None

    def has(self, quote: str) -> bool:
        """True if these exact words are on the page. Punctuation and spacing are ignored."""
        wanted = _letters(quote)
        return len(wanted) >= 20 and wanted in _letters(self.text)

    def names(self, name: str) -> bool:
        """True if the page gives this person's full name, not only a word of it."""
        words = name_words(name)
        ends = _spots([words[0], words[-1]], self.text) if len(words) > 1 else _spots(words, self.text)
        return bool(words) and bool(ends or "".join(words).lower() in _letters(self.text))

    def mentions(self, words: str) -> bool:
        """True if these words are on the page, whatever the punctuation."""
        wanted = _letters(words)
        return len(wanted) >= 4 and wanted in _letters(self.text)

    def hints_at_death(self, name: str) -> bool:
        """True if a word about dying is close to this person's full name, whoever it is about."""
        return self.names(name) and any(
            re.search(_DEATH, self.text[max(0, spot - 200):spot + 200], flags=re.I)
            for spot in _name_spots(name, self.text))

    def about(self, name: str, width: int = 1000, limit: int = 12_000) -> str:
        """The parts of the page around this person's name. Empty if the name isn't there."""
        spots = _name_spots(name, self.text)
        if spots and len(self.text) <= limit:
            return self.text  # short enough to read whole, where "he" and "she" matter too
        pieces: list[list[int]] = []
        for spot in spots:
            start, end = max(0, spot - width), spot + width
            if pieces and start <= pieces[-1][1]:
                pieces[-1][1] = end
            else:
                pieces.append([start, end])
        return " [...] ".join(self.text[a:b] for a, b in pieces)[:limit]


class Reader:
    """Opens pages, remembers them for the run, and counts what could not be opened."""

    def __init__(self, get=requests.get, pause=time.sleep, log: RunLog | None = None):
        """Tests pass stand-ins for ``get`` and ``pause``."""
        self.log = log or RunLog()
        self._get, self._pause = get, pause
        self._pages: dict[str, Page | None] = {}
        self._robots: dict[str, RobotFileParser | None] = {}
        self._lock = threading.Lock()
        self.opened = 0
        self.failed: Counter = Counter()  # reason -> how many pages

    def open(self, url: str) -> Page | None:
        """Read one page. None if it can't or shouldn't be opened."""
        with self._lock:
            if url in self._pages:
                return self._pages[url]
        page, problem = self._load(url)
        with self._lock:
            if url not in self._pages:
                self._pages[url] = page
                self.opened += page is not None
                if problem:
                    self.failed[problem] += 1
                self.log.add("page", url, f"NOT OPENED: {problem}" if problem else "opened",
                             f"{page.title} | {len(page.text)} characters, {page.published or 'no date'}"
                             if page else "")
        return page

    def _load(self, url: str) -> tuple[Page | None, str]:
        """Download and read a page. Returns (page, "") or (None, what went wrong)."""
        if not may_open(url):
            return None, "social or job site"
        if not self._allowed(url):
            return None, "site asks programs to stay out"
        try:
            body = self._download(url)
        except requests.RequestException:
            return None, "no answer"
        if isinstance(body, str):
            return None, body
        named = re.search(rb'charset=["\']?([\w-]+)', body[:4000])
        page = read_html(url, _decode(body, named.group(1).decode() if named else "utf-8"))
        return (page, "") if len(page.text) >= 300 else (None, "page was empty")

    def _download(self, url: str) -> bytes | str:
        """The page's bytes, or what went wrong. Waits and asks once more if the site is busy."""
        for attempt in range(2):
            with self._get(url, headers=HEADERS, timeout=20, stream=True) as reply:
                if reply.status_code in (429, 503) and attempt == 0:
                    wait = reply.headers.get("Retry-After", "")
                    self._pause(min(int(wait), 20) if wait.isdigit() else 5)
                    continue
                if reply.status_code != 200:
                    return f"site refused or page missing ({reply.status_code})"
                if "html" not in reply.headers.get("Content-Type", "html").lower():
                    return "not a web page"
                body = b""
                for chunk in reply.iter_content(65536):
                    body += chunk
                    if len(body) > MAX_BYTES:
                        break
                return body

    def _allowed(self, url: str) -> bool:
        """Does the site's robots.txt let programs open this page?"""
        parts = urlsplit(url)
        site = f"{parts.scheme}://{parts.netloc}"
        with self._lock:
            known, rules = site in self._robots, self._robots.get(site)
        if not known:
            rules = RobotFileParser()
            try:
                reply = self._get(f"{site}/robots.txt", headers=HEADERS, timeout=10)
                if reply.status_code == 200:
                    rules.parse(reply.text.splitlines())
                elif reply.status_code < 500:
                    rules.allow_all = True  # no rules
                else:
                    rules.disallow_all = True
            except requests.RequestException:
                rules.disallow_all = True
            with self._lock:
                self._robots[site] = rules
        return rules.can_fetch(AGENT, url)


def may_open(url: str) -> bool:
    """False for LinkedIn, YouTube, social and job sites, and anything that isn't a web address."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme in ("http", "https") and not any(
        host == site or host.endswith("." + site) for site in NEVER_OPEN)


def site_of(url: str) -> str:
    """The site a page belongs to. The mobile and AMP versions count as the same site."""
    host = (urlsplit(url).hostname or "").lower()
    return re.sub(r"^(www|m|amp|en)\.", "", host)


def same_article(a: str, b: str) -> bool:
    """True if two texts are mostly the same words, as when a site reprints an article."""
    def runs(text: str) -> set[tuple[str, ...]]:
        words = re.findall(r"\w+", text.lower())
        return {tuple(words[i:i + 6]) for i in range(len(words) - 5)}
    first, second = runs(a), runs(b)
    return bool(first and second) and len(first & second) / min(len(first), len(second)) > 0.5


def read_html(url: str, source: str) -> Page:
    """Turn a page's HTML into plain text, with its title and the date it was published."""
    title = re.search(r"<title[^>]*>(.*?)</title>", source, flags=re.S | re.I)
    published = None
    # Wikipedia gives the date an article was first created, which says nothing about its facts.
    for pattern in () if site_of(url) == "wikipedia.org" else _PUBLISHED:
        match = re.search(pattern, source, flags=re.I)
        if match:
            try:
                published = date.fromisoformat(match.group(1))
                break
            except ValueError:
                continue
    body = re.sub(r"<(script|style|noscript|svg|nav|footer|form)\b[^>]*>.*?</\1>", " ", source,
                  flags=re.S | re.I)
    text = _plain(re.sub(r"<!--.*?-->", " ", body, flags=re.S))
    # Some sites build the page with a script but keep the article in a data block.
    article = re.search(r'"articleBody"\s*:\s*"((?:[^"\\]|\\.)*)"', source)
    if article and len(article.group(1)) > len(text):
        text = _plain(re.sub(r"\\[nrt]", " ", article.group(1)).replace('\\"', '"').replace("\\/", "/"))
    return Page(url, _plain(title.group(1)) if title else "", text, published)


def _plain(source: str) -> str:
    """Remove tags, and turn codes like &amp; back into characters."""
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", source)).split())


def _decode(body: bytes, encoding: str) -> str:
    """Bytes to text, falling back to UTF-8 if the page names an unknown encoding."""
    try:
        return body.decode(encoding, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


def _letters(text: str) -> str:
    """Only the letters and digits, so quotes match whatever the punctuation or spacing."""
    return re.sub(r"[\W_]+", "", text.casefold())


def name_words(name: str) -> list[str]:
    """The words of a name that identify the person, without titles, ranks and initials."""
    return [w for w in re.findall(r"[^\W\d_]+", name) if len(w) > 1 and w.lower() not in _TITLES]


def _name_spots(name: str, text: str) -> list[int]:
    """Where the person is mentioned: the full name, else first and last, else the longest word."""
    words = name_words(name)
    if not words:
        return []
    tries = [words, [words[0], words[-1]]]
    longest = max(words, key=len)
    if len(longest) >= 5:  # copes with "Rama Rao" against "Ramarao"
        tries.append([longest])
    for attempt in tries:
        spots = _spots(attempt, text)
        if spots:
            # Once the full name is found, later mentions usually use one word of it.
            if len(longest) >= 5:
                spots += _spots([longest], text)
            return sorted(set(spots))
    return []


def _spots(words: list[str], text: str) -> list[int]:
    """Where these words follow each other, with at most one initial between them."""
    pattern = r"\b" + r"\W+(?:\w\W+)?".join(map(re.escape, words)) + r"\b"
    return [m.start() for m in re.finditer(pattern, text, flags=re.I)] if words else []
