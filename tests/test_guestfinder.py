"""Offline tests for the guest finder: a stand-in Sheet and a stand-in Claude."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace as NS

import pytest

from guestfinder import cli
from guestfinder.sheet import (SHOW_TAB, TOPIC_HEADERS, TOPICS_TAB, SheetError, TopicSheet,
                               sheet_id_from)
from guestfinder.topics import TopicError, build_prompt, suggest_topics

SHEET_ID = "abcdefghijklmnopqrstuvwxyz"


class FakeSheets:
    """Behaves like the parts of Google Sheets the program uses, tick boxes included."""

    def __init__(self, topics=(), show=()):
        self.tabs = {TOPICS_TAB: [TOPIC_HEADERS, *map(list, topics)],
                     SHOW_TAB: [["Field", "Value"], *map(list, show)]}

    def values(self):
        return self

    def create(self, body):
        self.tabs = {s["properties"]["title"]: [] for s in body["sheets"]}
        return NS(execute=lambda: {"spreadsheetId": SHEET_ID})

    def batchUpdate(self, spreadsheetId, body):
        return NS(execute=dict)

    def get(self, spreadsheetId, range):
        rows = [[{True: "TRUE", False: "FALSE"}.get(c, c) if isinstance(c, bool) else c
                 for c in row] for row in self.tabs[range.strip("'")]]
        return NS(execute=lambda: {"values": rows} if rows else {})

    def update(self, spreadsheetId, range, valueInputOption, body):
        assert valueInputOption == "RAW"
        tab, start = re.fullmatch(r"'(.+)'!A(\d+)", range).groups()
        rows, first = self.tabs[tab], int(start) - 1
        rows.extend([] for _ in builtin_range(first + len(body["values"]) - len(rows)))
        rows[first:first + len(body["values"])] = body["values"]
        return NS(execute=dict)


builtin_range = range


def topic(name):
    return dict(topic=name, covers="c", why="w", examples="e", where_to_look="l")


def fake_claude(names, stop_reason="end_turn", calls=None):
    def create(**kwargs):
        if calls is not None:
            calls.append(kwargs)
        text = json.dumps({"topics": [topic(n) for n in names]})
        return NS(stop_reason=stop_reason, content=[NS(type="thinking"), NS(type="text", text=text)])
    return NS(messages=NS(create=create))


def test_new_topics_go_below_existing_rows_and_leave_them_alone():
    # Row 4 has only an empty tick box, as every unused row does. Row 5 was typed by hand.
    mine = [["TRUE", "corporate", "Private space"], ["FALSE", "corporate", "Robotics"],
            ["FALSE"], ["TRUE", "", "My own topic"], ["FALSE"]]
    fake = FakeSheets(mine)
    sheet = TopicSheet(None, SHEET_ID, api=fake)
    sheet.add_topics("sports", [topic("Para athletes"), topic("Coaches")])
    assert fake.tabs[TOPICS_TAB][1:5] == mine[:4]
    assert fake.tabs[TOPICS_TAB][5] == [False, "sports", "Para athletes", "c", "w", "e", "l", ""]
    assert [t["topic"] for t in sheet.picked()] == ["Private space", "My own topic"]


def test_created_sheet_can_be_used_straight_away():
    sheet = TopicSheet(None, api=FakeSheets())
    sheet.create()
    assert sheet.topics() == [] and sheet.about_show() == {}
    sheet.add_topics("corporate", [topic("Robotics")])
    assert sheet.topics()[0]["topic"] == "Robotics"


def test_changed_headers_stop_the_program_before_it_writes():
    fake = FakeSheets()
    fake.tabs[TOPICS_TAB][0] = ["Topic", "Pick"]
    with pytest.raises(SheetError):
        TopicSheet(None, SHEET_ID, api=fake).add_topics("x", [topic("y")])


def test_repeats_are_dropped():
    existing = [{"topic": "Waste-to-Wealth", "picked": True}]
    client = fake_claude(["waste to wealth", "Robotics", "robotics", "Biotech"])
    got = suggest_topics(client, "m", "corporate", 12, {}, existing)
    assert [t["topic"] for t in got] == ["Robotics", "Biotech"]


def test_prompt_carries_the_show_notes_and_picks():
    prompt = build_prompt("corporate", 5, {"Audience": "600k"},
                          [{"topic": "Space", "picked": True}, {"topic": "Fintech", "picked": False}],
                          "founders only")
    chosen, listed = prompt.split("Already on the list")
    assert "600k" in chosen and "founders only" in chosen
    assert "Space" in chosen and "Fintech" not in chosen
    assert "Fintech" in listed and "Suggest 5 topics" in listed


@pytest.mark.parametrize("reason", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_unfinished_answers_are_not_used(reason):
    with pytest.raises(TopicError):
        suggest_topics(fake_claude(["A"], reason), "m", "n", 5, {}, [])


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
    monkeypatch.setattr(cli.anthropic, "Anthropic",
                        lambda **kw: fake_claude(["Robotics", "Biotech"], calls=calls))

    assert cli.main(["topics", "corporate"]) == 1  # no Sheet connected yet
    assert cli.main(["connect", SHEET_ID]) == 0
    assert cli.main(["topics", "corporate"]) == 0
    assert calls[0]["model"] == "claude-haiku-5-5"
    fake.tabs[TOPICS_TAB][2][0] = True  # you tick Biotech
    capsys.readouterr()
    assert cli.main(["picked"]) == 0
    out = capsys.readouterr().out
    assert "Biotech (corporate)" in out and "Robotics" not in out
