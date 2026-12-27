"""
Everything the program asks of Claude goes through here.

``AI.ask``     a question with a fixed answer format (JSON that matches a schema)
``AI.search``  one web search, returning the pages it found

It also adds up what the run costs and stops at the limit you set.
"""

from __future__ import annotations

import json
import threading
from collections import Counter
from dataclasses import dataclass

import anthropic

SEARCH_TOOL = {"type": "web_search_20250305", "name": "web_search", "max_uses": 1}
SEARCH_PRICE = 0.01  # dollars per search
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


class AI:
    """Claude, with a running total of the cost. Safe to use from several threads."""

    def __init__(self, api_key: str, model: str, input_price: float, output_price: float,
                 limit_rupees: float, client=None):
        """Prices are dollars per million tokens. Tests pass a stand-in as ``client``."""
        if not api_key:
            raise StopRun("ANTHROPIC_API_KEY is missing from .env")
        self.client = client or anthropic.Anthropic(api_key=api_key, max_retries=5)
        self.model = model
        self.prices = (input_price / 1_000_000, output_price / 1_000_000)
        self.limit = limit_rupees
        self.spent: Counter[str] = Counter()  # dollars for each step
        self.searches = 0
        self._lock = threading.Lock()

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

    def search(self, query: str) -> list[Result]:
        """Search the web once and return the pages found, best first."""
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

    def _send(self, task: str, **request):
        """Send one request, turn failures into plain messages, and add up the cost."""
        if self.rupees >= self.limit:
            raise StopRun(f"Reached the spending limit of ₹{self.limit:.0f} for this run. "
                          "Every finished topic is saved. Raise the limit with --limit.")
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
