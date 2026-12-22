"""
The two AI services the program talks to, wrapped in small helpers.

* ``Claude.json``  - ask Claude Haiku a question and get back JSON that is
  guaranteed to match a schema. It can optionally open web pages itself
  (Anthropic's web fetch tool, which has no fee beyond tokens).
* ``Gemini.search`` - ask Gemini to answer using live Google Search results,
  and get back the answer text plus the web pages it used.

Every call is logged to the ``usage`` table with an estimated cost, so
``outreach status`` can tell you what the pilot has spent so far.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

import anthropic
import requests
from google import genai
from google.genai import types

from .config import Settings
from .db import Database

log = logging.getLogger(__name__)

# Server-side web fetch tool. Claude opens pages on Anthropic's side; it can
# only open URLs that already appear in the conversation (the ones we give it
# and links on pages it has opened), which keeps it on-topic.
WEB_FETCH_TOOL_TYPE = "web_fetch_20260318"


class AIError(RuntimeError):
    """Raised when an AI call fails in a way the caller should know about."""


# ---------------------------------------------------------------------------
# Claude
# ---------------------------------------------------------------------------
class Claude:
    """Calls Claude Haiku and returns answers as checked JSON."""
    def __init__(self, settings: Settings, db: Database):
        """Check the API key is present and create the client."""
        if not settings.anthropic_api_key:
            raise AIError("ANTHROPIC_API_KEY is missing from .env")
        self.settings = settings
        self.db = db
        # The SDK retries rate limits and network errors twice on its own.
        self.client = anthropic.Anthropic(api_key=settings.anthropic_api_key, max_retries=3)
        # How the most recent call's page opening went: pages opened, pages that
        # failed, and the error codes. The Vetter reports this so you can see
        # whether a score was based on real pages or only on the search snippet.
        self.last_fetch: dict = {"opened": 0, "failed": 0, "errors": []}

    def json(self, *, purpose: str, system: str, prompt: str, schema: dict,
             fetch_pages: int = 0, effort: str = "low", max_tokens: int = 8000) -> dict:
        """
        Ask Claude and return its answer as a dict matching ``schema``.

        purpose     short label stored in the spend report ("vetter", ...)
        system      standing instructions for this kind of task
        prompt      the specific request, including any URLs it may open
        schema      JSON schema the answer must follow
        fetch_pages how many web pages Claude may open (0 = none)
        effort      "low" for simple sorting/writing, "medium" for judgement
        """
        tools = []
        if fetch_pages:
            tools.append({
                "type": WEB_FETCH_TOOL_TYPE,
                "name": "web_fetch",
                "max_uses": fetch_pages,
                # Cap each page so one huge page cannot blow up the cost.
                "max_content_tokens": 8000,
            })

        messages: list[dict] = [{"role": "user", "content": prompt}]
        total_in = total_out = 0
        response = None
        self.last_fetch = {"opened": 0, "failed": 0, "errors": []}

        # A turn that uses server tools can pause part-way ("pause_turn").
        # We hand the partial turn back and let it continue, a few times at most.
        for _ in range(4):
            kwargs: dict[str, Any] = dict(
                model=self.settings.claude_model,
                max_tokens=max_tokens,
                system=system,
                messages=messages,
                output_config={"effort": effort,
                               "format": {"type": "json_schema", "schema": schema}},
            )
            if tools:
                kwargs["tools"] = tools
            try:
                response = self.client.messages.create(**kwargs)
            except anthropic.AuthenticationError as exc:
                raise AIError("Claude rejected the API key. Check ANTHROPIC_API_KEY in .env") from exc
            except anthropic.APIStatusError as exc:
                raise AIError(f"Claude API error {exc.status_code}: {exc.message}") from exc
            except anthropic.APIConnectionError as exc:
                raise AIError("Could not reach Claude. Check the internet connection.") from exc

            total_in += response.usage.input_tokens
            total_out += response.usage.output_tokens
            self._count_fetches(response.content)
            if response.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": response.content})
                continue
            break

        cost = (total_in * self.settings.claude_input_price
                + total_out * self.settings.claude_output_price) / 1_000_000
        self.db.log_usage("claude", purpose, total_in, total_out, 0, cost)

        if response is None or response.stop_reason in ("refusal", "pause_turn"):
            raise AIError(f"Claude did not finish the {purpose} task (stop: "
                          f"{getattr(response, 'stop_reason', None)})")
        if response.stop_reason == "max_tokens":
            raise AIError(f"Claude ran out of room on the {purpose} task; raise max_tokens")

        # With structured output the final text block is the JSON answer.
        texts = [b.text for b in response.content if b.type == "text"]
        if not texts:
            raise AIError(f"Claude returned no answer for {purpose}")
        try:
            return json.loads(texts[-1])
        except json.JSONDecodeError as exc:
            raise AIError(f"Claude's {purpose} answer was not valid JSON") from exc


    def _count_fetches(self, content) -> None:
        """Count the pages Claude opened, and the ones it could not open, in one response."""
        for block in content:
            if block.type != "web_fetch_tool_result":
                continue
            if getattr(block.content, "type", "") == "web_fetch_tool_result_error":
                self.last_fetch["failed"] += 1
                self.last_fetch["errors"].append(getattr(block.content, "error_code", "unknown"))
            else:
                self.last_fetch["opened"] += 1


# ---------------------------------------------------------------------------
# Gemini with Google Search
# ---------------------------------------------------------------------------
@dataclass
class SearchSource:
    """One web page Google returned for a search."""
    url: str
    title: str = ""


@dataclass
class SearchResult:
    """Gemini's answer to a search, with the pages it was based on."""
    text: str  # Gemini's written answer
    sources: list[SearchSource] = field(default_factory=list)  # pages Google returned
    # For each source index, the pieces of the answer it supports. Used to
    # link each person Gemini names to the pages that mention them.
    supports: list[tuple[str, list[int]]] = field(default_factory=list)


class Gemini:
    """Calls Gemini with live Google Search results."""
    def __init__(self, settings: Settings, db: Database):
        """Check the API key is present and create the client."""
        if not settings.gemini_api_key:
            raise AIError("GEMINI_API_KEY is missing from .env")
        self.settings = settings
        self.db = db
        self.client = genai.Client(api_key=settings.gemini_api_key)

    def search(self, *, purpose: str, prompt: str) -> SearchResult:
        """Ask Gemini to answer ``prompt`` using live Google Search results."""
        config = types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())],
        )
        try:
            response = self.client.models.generate_content(
                model=self.settings.gemini_model, contents=prompt, config=config)
        except Exception as exc:  # the Gemini SDK raises several error types
            raise AIError(f"Gemini search failed: {exc}") from exc

        usage = response.usage_metadata
        in_tok = (usage.prompt_token_count or 0) if usage else 0
        out_tok = (usage.candidates_token_count or 0) if usage else 0

        sources: list[SearchSource] = []
        supports: list[tuple[str, list[int]]] = []
        searches = 0
        candidate = response.candidates[0] if response.candidates else None
        meta = candidate.grounding_metadata if candidate else None
        if meta:
            searches = len(meta.web_search_queries or [])
            for chunk in meta.grounding_chunks or []:
                if chunk.web and chunk.web.uri:
                    sources.append(SearchSource(url=resolve_redirect(chunk.web.uri),
                                                title=chunk.web.title or ""))
            for sup in meta.grounding_supports or []:
                text = sup.segment.text if sup.segment else ""
                supports.append((text or "", list(sup.grounding_chunk_indices or [])))

        # Cost estimate. The first 5,000 searches each month are free, which
        # covers the whole pilot, so searches are logged but priced at zero here.
        cost = (in_tok * self.settings.gemini_input_price
                + out_tok * self.settings.gemini_output_price) / 1_000_000
        self.db.log_usage("gemini", purpose, in_tok, out_tok, searches, cost)

        return SearchResult(text=response.text or "", sources=sources, supports=supports)


def resolve_redirect(url: str) -> str:
    """
    Google returns its sources as short-lived redirect links. Follow the
    redirect to get the real page address, which Claude can open and which
    still works later. Tries a quick HEAD request first, then a normal GET.
    """
    if "grounding-api-redirect" not in url:
        return url
    headers = {"User-Agent": "Mozilla/5.0 (outreach-pilot)"}
    try:
        resp = requests.head(url, allow_redirects=False, timeout=10, headers=headers)
        if resp.headers.get("Location"):
            return resp.headers["Location"]
        resp = requests.get(url, allow_redirects=True, timeout=15, headers=headers, stream=True)
        resp.close()
        if "grounding-api-redirect" not in resp.url:
            return resp.url
    except requests.RequestException:
        pass
    log.debug("Could not resolve Google redirect link: %s", url)
    return url


def extract_json(text: str) -> Any:
    """
    Pull the first JSON object or array out of free text. Gemini answers with
    search grounding are plain text, so we ask for JSON and parse it here.
    """
    cleaned = re.sub(r"```(?:json)?", "", text)
    decoder = json.JSONDecoder()
    for i, ch in enumerate(cleaned):
        if ch in "[{":
            try:
                value, _ = decoder.raw_decode(cleaned[i:])
                return value
            except json.JSONDecodeError:
                continue
    raise AIError("No JSON found in the AI answer")
