"""
Everything the program pays for goes through here.

``AI.ask``     a question for Claude with a fixed answer format (JSON that matches a schema)
``AI.search``  one web search, returning the pages it found. It uses Brave Search if there is a
               BRAVE_API_KEY in .env, and Claude's own web search if there isn't.

It also adds up what the run costs and stops at the limit you set.
"""

from __future__ import annotations

import html
import json
import threading
import time
from collections import Counter
from dataclasses import dataclass

import anthropic
import requests

SEARCH_TOOL = {"type": "web_search_20250305", "name": "web_search", "max_uses": 1}
SEARCH_PRICE = 0.01  # dollars per search
BRAVE = "https://api.search.brave.com/res/v1/web/search"
BRAVE_PRICE = 0.005  # dollars per search, December 2026
RUPEES_PER_DOLLAR = 93  # only for showing the cost; December 2026


class AIError(RuntimeError):
    """One request failed. The run can skip it and go on."""


class StopRun(AIError):
    """Nothing more will work until someone fixes it, or the spending limit was reached."""


@dataclass(frozen=True)
class Result:
    """One page found by a search."""
    url: str
    title: str
    about: str = ""  # a short description; only Brave gives one


class AI:
    """Claude, with a running total of the cost. Safe to use from several threads."""

    def __init__(self, api_key: str, model: str, input_price: float, output_price: float,
                 limit_rupees: float, brave_key: str = "", client=None, get=requests.get,
                 pause=time.sleep):
        """Prices are dollars per million tokens. Tests pass stand-ins for the last three."""
        if not api_key:
            raise StopRun("ANTHROPIC_API_KEY is missing from .env")
        self.client = client or anthropic.Anthropic(api_key=api_key, max_retries=5)
        self.model = model
        self.prices = (input_price / 1_000_000, output_price / 1_000_000)
        self.limit = limit_rupees
        self.spent: Counter[str] = Counter()  # dollars for each step
        self.searches = 0
        self._brave_key, self._get, self._pause = brave_key, get, pause
        self._lock = threading.Lock()

    @property
    def engine(self) -> str:
        """Where the searches go."""
        return "Brave Search" if self._brave_key else "Claude's web search"

    @property
    def keeps_results(self) -> bool:
        """May lists of results go in the log? Brave's terms don't allow storing them."""
        return not self._brave_key

    @property
    def rupees(self) -> float:
        """What this run has cost so far, estimated from the price list."""
        return self.spent.total() * RUPEES_PER_DOLLAR

    def ask(self, task: str, system: str, prompt: str, schema: dict, effort: str = "medium") -> dict:
        """Ask a question and return the answer as a dict that matches ``schema``."""
        response = self._send(
            task, system=system, max_tokens=16000, messages=[{"role": "user", "content": prompt}],
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}})
        # Anything but a normal finish means the answer is missing or cut short.
        if response.stop_reason != "end_turn":
            raise AIError(f"Claude did not finish the {task} step (reason: {response.stop_reason}).")
        text = "".join(block.text for block in response.content if block.type == "text")
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise AIError(f"Claude's answer to the {task} step could not be read.") from exc

    def search(self, query: str, links: bool = False) -> list[Result]:
        """
        Search the web once and return the pages found, best first.

        links   True if links will be copied from the results to the Sheet. Brave's terms don't
                allow that, so these few searches always use Claude's.
        """
        return self._brave(query) if self._brave_key and not links else self._claude(query)

    def _brave(self, query: str) -> list[Result]:
        """One search with Brave, as seen from India."""
        self._stop_at_limit()
        for wait in (2, 5, 0):  # a busy or slow moment gets two more tries
            try:
                # Without spellcheck, because it "corrects" Indian names.
                reply = self._get(BRAVE, timeout=20, headers={"X-Subscription-Token": self._brave_key}, params={
                    "q": " ".join(query.split()[:50])[:400], "country": "IN", "search_lang": "en",
                    "count": 20, "result_filter": "web", "spellcheck": "false", "text_decorations": "false"})
                answer = reply.json()
            except (requests.RequestException, ValueError):
                problem = "no answer"
            else:
                if reply.status_code == 200:
                    with self._lock:
                        self.searches += 1
                        self.spent["web searches"] += BRAVE_PRICE
                    return [Result(r["url"], html.unescape(r.get("title") or ""),
                                   html.unescape(r.get("description") or "")[:200])
                            for r in (answer.get("web") or {}).get("results", [])]
                code = (answer.get("error") or {}).get("code", "")
                problem = f"error {reply.status_code} {code}".strip()
                if reply.status_code in (401, 403) or code == "SUBSCRIPTION_TOKEN_INVALID":
                    raise StopRun("Brave rejected the search key. Check BRAVE_API_KEY in .env")
                if reply.status_code == 402 or code == "QUOTA_LIMITED":
                    raise StopRun("The Brave Search credit has run out. Add credit in the Brave dashboard, or "
                                  "remove BRAVE_API_KEY from .env to use Claude's search. Then run this again.")
                if reply.status_code < 500 and reply.status_code != 429:
                    break
            if wait:
                self._pause(wait)
        raise AIError(f"The Brave search for \"{query}\" failed ({problem}).")

    def _claude(self, query: str) -> list[Result]:
        """One search with Claude's own web search."""
        messages = [{"role": "user", "content": "Run one web search for exactly this, then reply "
                                                f"with only the word done:\n{query}"}]
        for _ in range(3):  # a slow search can pause part-way and needs a nudge to go on
            response = self._send("web searches", max_tokens=2000, messages=messages, tools=[SEARCH_TOOL],
                                  output_config={"effort": "low"})
            if response.stop_reason != "pause_turn":
                break
            messages = messages[:1] + [{"role": "assistant", "content": response.content}]
        found, errors = [], []
        for block in response.content:
            if block.type != "web_search_tool_result":
                continue
            if isinstance(block.content, list):
                found += [Result(r.url, r.title or "") for r in block.content]
            else:  # an error comes back as a single object instead of a list
                errors.append(block.content.error_code)
        if errors and not found:
            raise AIError(f"The search for \"{query}\" failed ({errors[0]}).")
        return found

    def _stop_at_limit(self) -> None:
        if self.rupees >= self.limit:
            raise StopRun(f"Reached the spending limit of ₹{self.limit:.0f} for this run. "
                          "Every finished topic is saved. Raise the limit with --limit.")

    def _send(self, task: str, **request):
        """Send one request, turn failures into plain messages, and add up the cost."""
        self._stop_at_limit()
        try:
            response = self.client.messages.create(model=self.model, **request)
        except (anthropic.AuthenticationError, anthropic.PermissionDeniedError) as exc:
            raise StopRun("Claude rejected the API key. Check ANTHROPIC_API_KEY in .env") from exc
        except anthropic.RateLimitError as exc:
            raise StopRun("Claude is rate limiting this key. Wait a few minutes, then run the "
                          "same command again to go on.") from exc
        except anthropic.APIStatusError as exc:
            blocked = "credit balance" in exc.message or "not enabled" in exc.message
            raise (StopRun if blocked else AIError)(
                f"Claude API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise StopRun("Could not reach Claude. Check the internet connection.") from exc
        usage = response.usage
        searches = getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0) or 0
        with self._lock:
            self.searches += searches
            self.spent[task] += (usage.input_tokens * self.prices[0]
                                 + usage.output_tokens * self.prices[1] + searches * SEARCH_PRICE)
        return response


def record(**fields) -> dict:
    """A JSON schema for an object where every field is required."""
    return {"type": "object", "properties": fields, "required": list(fields),
            "additionalProperties": False}


def many(item: dict) -> dict:
    """A JSON schema for a list."""
    return {"type": "array", "items": item}


TEXT = {"type": "string"}
NUMBER = {"type": "integer"}
YES_NO = {"type": "boolean"}
