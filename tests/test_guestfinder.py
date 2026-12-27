"""Offline tests for the guest finder Sheet and topics: a stand-in Sheet and a stand-in Claude."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace as NS

import pytest

from guestfinder import cli
from guestfinder.ai import AI, AIError
from guestfinder.sheet import SHOW_TAB, TOPIC_FIELDS, SheetError, TopicSheet, sheet_id_from, topic_tab
from guestfinder.topics import build_prompt, suggest_topics

TOPIC_HEADERS = list(TOPIC_FIELDS)
SHEET_ID = "abcdefghijklmnopqrstuvwxyz"


class FakeSheets:
    """Behaves like the parts of Google Sheets the program uses, tick boxes included."""

    def __init__(self, show=(), **niches):
        self.tabs = {SHOW_TAB: [["Field", "Value"], *map(list, show)]}
        for name, rows in niches.items():
            self.tabs[name] = [TOPIC_HEADERS, *map(list, rows)]

    def create(self, body):
        self.tabs = {s["properties"]["title"]: [] for s in body["sheets"]}
        return NS(execute=lambda **_: {"spreadsheetId": SHEET_ID,
                                   "sheets": [{"properties": {"sheetId": 0}}]})

    def get(self, spreadsheetId, fields):
        return NS(execute=lambda **_: {"sheets": [{"properties": {"title": t}} for t in self.tabs]})

    def batchUpdate(self, spreadsheetId, body):
        replies = []
        for request in body["requests"]:
            if "addSheet" in request:
                assert request["addSheet"]["properties"]["title"] not in self.tabs
                self.tabs[request["addSheet"]["properties"]["title"]] = []
                replies.append({"addSheet": {"properties": {"sheetId": len(self.tabs)}}})
        return NS(execute=lambda **_: {"replies": replies})

    def values(self):
        return NS(get=self._get, update=self._update)

    def _get(self, spreadsheetId, range):
        tab, cell = re.fullmatch(r"'(.+)'(!A1:B1)?", range).groups()
        rows = [[str(c).upper() if isinstance(c, bool) else c for c in row]
                for row in self.tabs[tab.replace("''", "'")]]
        rows = [rows[0][:2]] if cell and rows else rows
        return NS(execute=lambda **_: {"values": rows} if rows else {})

    def _update(self, spreadsheetId, range, valueInputOption, body):
        assert valueInputOption == "RAW"
        tab, start = re.fullmatch(r"'(.+)'!A(\d+)", range).groups()
        rows, first, new = self.tabs[tab.replace("''", "'")], int(start) - 1, body["values"]
        while len(rows) < first + len(new):
            rows.append([])
        rows[first:first + len(new)] = new
        return NS(execute=lambda **_: {})


def listed(name, picked=False, notes="", niche="Corporate"):
    """A topic as it is read back from the Sheet."""
    return dict(topic(name), niche=niche, picked=picked, notes=notes)


def topic(name):
    return dict(topic=name, covers="c", why="w", examples="e", where_to_look="l")


def fake_claude(names, stop_reason="end_turn", calls=None):
    def create(**kwargs):
        if calls is not None:
            calls.append(kwargs)
        text = json.dumps({"topics": [topic(n) for n in names]})
        return NS(stop_reason=stop_reason, content=[NS(type="thinking"), NS(type="text", text=text)],
                  usage=NS(input_tokens=1000, output_tokens=100))
    return AI("key", "claude-haiku-5-5", 0.1, 0.5, 100, client=NS(messages=NS(create=create)))


def test_new_topics_go_below_existing_rows_and_leave_them_alone():
    # The third row has only an empty tick box, as unused rows do. The fourth was typed by hand.
    mine = [["TRUE", "Private space"], ["FALSE", "Robotics"], ["FALSE"], ["TRUE", "My own topic"],
            ["FALSE"]]
    fake = FakeSheets(Corporate=mine)
    sheet = TopicSheet(None, SHEET_ID, api=fake)
    sheet.add_topics(sheet.niche_tab("corporate"), [topic("Biotech"), topic("Chips")])
    assert fake.tabs["Corporate"][1:5] == mine[:4]
    assert fake.tabs["Corporate"][5] == [False, "Biotech", "c", "w", "e", "l", ""]
    assert [t["topic"] for t in sheet.picked()] == ["Private space", "My own topic"]


def test_each_niche_gets_its_own_tab():
    sheet = TopicSheet(None, api=FakeSheets())
    sheet.create()
    assert sheet.niches() == [] and sheet.topics() == [] and sheet.about_show() == {}
    for niche in ["defence", "India's history", "Defence"]:
        sheet.add_topics(sheet.niche_tab(niche), [topic(f"From {niche}")])
    assert sheet.niches() == ["Defence", "India's history"]
    assert [(t["niche"], t["topic"]) for t in sheet.topics()] == [
        ("Defence", "From defence"), ("Defence", "From Defence"),
        ("India's history", "From India's history")]


def test_other_tabs_are_ignored_and_never_written_to():
    fake = FakeSheets(Corporate=[["TRUE", "Space"]])
    fake.tabs["Scratch"] = [["my notes"]]
    fake.tabs["Empty"] = []
    sheet = TopicSheet(None, SHEET_ID, api=fake)
    assert sheet.niches() == ["Corporate"]
    with pytest.raises(SheetError):
        sheet.add_topics(sheet.niche_tab("scratch"), [topic("y")])
    assert fake.tabs["Scratch"] == [["my notes"]]


@pytest.mark.parametrize("niche", ["", "roads/rail", "x" * 51, "about the show"])
def test_niches_that_cannot_be_a_tab(niche):
    with pytest.raises(SheetError):
        TopicSheet(None, SHEET_ID, api=FakeSheets()).niche_tab(niche)


def test_repeats_are_dropped():
    existing = [listed("Waste-to-Wealth", picked=True)]
    client = fake_claude(["waste to wealth", "Robotics", "robotics", "Biotech"])
    got = suggest_topics(client, "corporate", 12, {}, existing)
    assert [t["topic"] for t in got] == ["Robotics", "Biotech"]


def test_prompt_carries_the_show_notes_ticks_and_reasons():
    prompt = build_prompt("Defence", 5, {"Audience": "600k"}, [
        listed("Space", picked=True, notes="close to ISRO videos"), listed("Batteries"),
        listed("Fintech", notes="too dry")], "veterans too")
    before, chosen = prompt.split("Topics the team chose")
    chosen, commented = chosen.split("Topics they have not chosen")
    commented, everything = commented.split("Already on the list")
    assert "Defence" in before and "600k" in before and "veterans too" in before
    assert "Corporate / Space" in chosen and "close to ISRO videos" in chosen
    assert "Fintech" not in chosen and "too dry" in commented and "Batteries" not in commented
    assert "Batteries" in everything and "Suggest 5 topics" in everything


@pytest.mark.parametrize("reason", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_unfinished_answers_are_not_used(reason):
    with pytest.raises(AIError):
        suggest_topics(fake_claude(["A"], reason), "n", 5, {}, [])


def test_topic_names_become_safe_tab_names():
    assert topic_tab("Space: rockets/satellites [India]") == "Space rockets satellites India"


def test_sheet_links():
    assert sheet_id_from(f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit?gid=0") == SHEET_ID
    assert sheet_id_from(SHEET_ID) == SHEET_ID
    with pytest.raises(SheetError):
        sheet_id_from("https://example.com")


def test_whole_flow_from_the_command_line(tmp_path, monkeypatch, capsys):
    fake, calls = FakeSheets(show=[["Audience", "600k"], ["Location", ""]]), []
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(cli, "get_credentials", lambda settings: None)
    monkeypatch.setattr(cli, "TopicSheet", lambda creds, sid="": TopicSheet(creds, sid, api=fake))
    monkeypatch.setattr(cli, "AI", lambda *a: fake_claude(
        ["Submarines"] if calls else ["Robotics", "Biotech"], calls=calls))

    assert cli.main(["topics", "corporate"]) == 1  # no Sheet connected yet
    assert cli.main(["connect", SHEET_ID]) == 0
    assert cli.main(["topics", "corporate"]) == 0
    assert calls[0]["model"] == "claude-haiku-5-5"
    fake.tabs["Corporate"][2][0] = True  # you tick Biotech
    capsys.readouterr()
    assert cli.main(["picked"]) == 0
    out = capsys.readouterr().out
    assert "Corporate: Biotech" in out and "Robotics" not in out

    # The next niche gets its own tab, and is shaped by the tick in the first one.
    assert cli.main(["topics", "defence"]) == 0
    assert "Corporate / Biotech" in calls[1]["messages"][0]["content"]
    assert [r[1] for r in fake.tabs["Defence"][1:]] == ["Submarines"]
