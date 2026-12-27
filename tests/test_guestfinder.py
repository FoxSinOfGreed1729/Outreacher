"""Offline tests for the guest finder Sheet and topics: with a stand-in Sheet."""

from __future__ import annotations

import re
from types import SimpleNamespace as NS

import pytest

from guestfinder.sheet import BRIEF_TAB, MAP_TAB, SHOW_TAB, TOPIC_FIELDS, SheetError, TopicSheet, sheet_id_from, topic_tab
from guestfinder.topics import build_prompt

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
        return NS(get=self._get, update=self._update, append=self._append,
                  batchGet=self._batch_get)

    def _get(self, spreadsheetId, range):
        tab, cell = re.fullmatch(r"'(.+)'(?:!A1:([A-Z])1)?", range).groups()
        rows = [[str(c).upper() if isinstance(c, bool) else c for c in row]
                for row in self.tabs[tab.replace("''", "'")]]
        rows = [rows[0][:ord(cell) - 64]] if cell and rows else rows
        return NS(execute=lambda **_: {"values": rows} if rows else {})

    def _batch_get(self, spreadsheetId, ranges):
        return NS(execute=lambda **_: {"valueRanges": [
            self._get(spreadsheetId, r).execute() for r in ranges]})

    def _append(self, spreadsheetId, range, valueInputOption, insertDataOption, body):
        assert valueInputOption == "RAW"
        self.tabs[re.fullmatch(r"'(.+)'!A1", range)[1]] += body["values"]
        return NS(execute=lambda **_: {})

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
    return dict(topic=name, covers="c", person="p", who="w", episode="e", proof="q")


def test_new_topics_go_below_existing_rows_and_leave_them_alone():
    # The third row has only an empty tick box, as unused rows do. The fourth was typed by hand.
    mine = [["TRUE", "Private space"], ["FALSE", "Robotics"], ["FALSE"], ["TRUE", "My own topic"],
            ["FALSE"]]
    fake = FakeSheets(Corporate=mine)
    sheet = TopicSheet(None, SHEET_ID, api=fake)
    sheet.add_topics(sheet.niche_tab("corporate"), [topic("Biotech"), topic("Chips")])
    assert fake.tabs["Corporate"][1:5] == mine[:4]
    assert fake.tabs["Corporate"][5] == [False, "Biotech", "c", "p", "w", "e", "", "q", "", ""]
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


def test_prompt_carries_the_show_notes_ticks_and_reasons():
    prompt = build_prompt("Defence", {"Audience": "600k"}, [
        listed("Space", picked=True, notes="close to ISRO videos"), listed("Batteries", niche="Defence"),
        listed("Fintech", notes="too dry")],
        {"groups": ["veterans too"], "must": ["Retired"], "never": ["Politicians"]})
    before, chosen = prompt.split("Topics the team chose")
    chosen, commented = chosen.split("Topics they have not chosen")
    commented, everything = commented.split("Already on the list")
    assert "Defence" in before and "600k" in before and "looking for:\n1. veterans too" in before
    # Rules are numbered on their own, so they are not mistaken for groups.
    assert "1. Must be true: Retired\n2. Never include: Politicians" in before
    assert "Corporate / Space" in chosen and "close to ISRO videos" in chosen
    assert "Fintech" not in chosen and "too dry" in commented and "Batteries" not in commented
    # Topics in other tabs are not repeats, so a renamed tab does not hold back a new one.
    assert "Batteries" in everything and "Space" not in everything and "Fintech" not in everything


def test_topic_names_become_safe_tab_names():
    assert topic_tab("Space: rockets/satellites [India]") == "Space rockets satellites India"


def test_sheet_links():
    assert sheet_id_from(f"https://docs.google.com/spreadsheets/d/{SHEET_ID}/edit?gid=0") == SHEET_ID
    assert sheet_id_from(SHEET_ID) == SHEET_ID
    with pytest.raises(SheetError):
        sheet_id_from("https://example.com")


def test_the_search_brief_is_read_line_by_line():
    fake = FakeSheets()
    sheet = TopicSheet(None, api=fake)
    assert sheet.brief("Defence") == {"groups": [], "must": [], "never": [], "details": {}}  # no such tab yet
    sheet.create()
    assert BRIEF_TAB in fake.tabs and sheet.briefs() == []
    fake.tabs[BRIEF_TAB].append(["defence", "- ISRO founders\n\n• DRDO", "Retired"])
    assert sheet.brief("Defence") == {
        "groups": ["ISRO founders", "DRDO"], "must": ["Retired"], "never": [], "details": {}}
    with pytest.raises(SheetError):
        sheet.niche_tab("search brief")


def test_ticked_kinds_become_the_groups():
    fake = FakeSheets()
    sheet = TopicSheet(None, api=fake)
    sheet.add_kinds("Corporate", [dict(kind="Founders", covers="People who started."), dict(kind="Lawyers")])
    rows = fake.tabs[MAP_TAB]
    assert [row[:3] for row in rows[1:]] == [[False, "Corporate", "Founders"], [False, "Corporate", "Lawyers"]]
    assert sheet.brief("corporate")["groups"] == []
    rows[1][0], rows[1][6] = "TRUE", "not tech"
    rows.append(["TRUE", "", "Whistleblowers"])  # typed by hand, without the niche
    brief = sheet.brief("corporate")
    assert brief["groups"] == ["Founders", "Whistleblowers"]
    assert brief["details"]["Founders"] == "People who started. The team's note: not tech"
    prompt = build_prompt("Corporate", {}, [], brief)
    assert "1. Founders: People who started. The team's note: not tech\n2. Whistleblowers" in prompt


def test_a_new_niche_starts_with_general_rules():
    fake = FakeSheets()
    sheet = TopicSheet(None, api=fake)
    assert sheet.add_rules("Defence")
    fake.tabs[BRIEF_TAB][1][2] = "Only for defence"
    assert sheet.add_rules("Heritage") and not sheet.add_rules("heritage")
    rules = sheet.brief("Heritage")
    assert "Only for defence" not in rules["must"] and rules["must"] and rules["never"]
