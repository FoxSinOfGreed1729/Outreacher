"""
The two Google Sheets, both separate from the "Guest outreach pilot" one.

Guest finder (``TopicSheet``)
    About the show   what the show covers and what the host likes. The AI reads this
                     before it suggests anything, so better notes give better results.
    Niche map        the kinds of people in each niche. The ones you tick are searched.
    Search brief     for each niche: the rules every person has to meet, and any extra groups
                     to look for. A new niche starts with a few general rules.
    One per niche    for example Defence. Each row is a topic with its winner, the best
                     proven person found for it, and a second winner if there was one.
    Search record    everyone the topic runs checked, proven or not, run by run, to help improve
                     the search.
    Run log          every search, page, name and decision, for the same purpose.

Guest shortlist (``ShortlistSheet``)
    One per topic    the deeper search: a fuller profile of each person.
    Not proven yet   people who failed a check, with the reason.

You tick Pick on the rows you want, and can add your own topic on the next empty row.
Tabs you add yourself are ignored.

The program only ever adds rows below the last one. It never changes or removes a row
that is already there, so your ticks and edits are safe.
"""

from __future__ import annotations

import re

from googleapiclient.discovery import build

SHOW_TAB = "About the show"
MAP_TAB = "Niche map"
BRIEF_TAB = "Search brief"
RECORD_TAB = "Search record"
LOG_TAB = "Run log"

# Column header in the Sheet -> field name in the program.
TOPIC_FIELDS = {
    "Pick": "picked",
    "Topic": "topic",
    "What it covers": "covers",
    "Winner": "person",
    "Who they are": "who",
    "The episode": "episode",
    "Check first": "check_first",
    "Proof": "proof",
    "Second winner": "examples",
    "Your notes": "notes",
}
# Tabs made before topics had a winner. They are still read, for your ticks and notes.
OLD_TOPIC_FIELDS = {
    "Pick": "picked",
    "Topic": "topic",
    "What it covers": "covers",
    "Why it suits the show": "why",
    "Examples to check": "examples",
    "Where to find lists": "where_to_look",
    "Your notes": "notes",
}
SHORTLIST_FIELDS = {
    "Pick": "picked",
    "Person": "person",
    "Who they are": "who",
    "The episode": "episode",
    "Other angles": "angles",
    "Interviews and videos": "interviews",
    "How to reach them": "contact",
    "Check first": "check_first",
    "Proof": "proof",
    "Your notes": "notes",
}
MAP_FIELDS = {
    "Pick": "picked",
    "Niche": "niche",
    "Kind of person": "kind",
    "Who they are": "covers",
    "Stories they could tell": "why",
    "Examples, not checked yet": "examples",
    "Your notes": "notes",
}
FIRST_RULES = {  # what a new niche starts with, for you to change
    "must": "Did the thing themselves, not just managed or commented on it\n"
            "Has spoken in public before, such as in an interview or talk",
    "never": "Serving officers of the forces, police or intelligence agencies\n"
             "Anyone facing fraud or corruption allegations\n"
             "Anyone whose story is mainly party politics\nPeople known only for a title or award",
}
BRIEF_FIELDS = {  # one row for each niche; in the other cells, one item per line
    "Niche": "niche",
    "Groups to find": "groups",
    "Must be true of everyone": "must",
    "Never include": "never",
}
RECORD_FIELDS = {
    "Run": "run",
    "Niche": "niche",
    "Topic": "topic",
    "Person": "person",
    "Result": "result",
    "Why, or what to check": "why",
    "The story": "episode",
    "Pages read": "urls",
    "Found through this search": "found_by",
    "Your notes": "notes",
}
LOG_FIELDS = {
    "Run": "run",
    "Time": "time",
    "Step": "step",
    "What": "subject",
    "Result": "result",
    "Details": "detail",
    "Cost so far (₹)": "cost",
}
NOT_PROVEN = "Not proven"  # the result of someone who failed a check
UNPROVEN_FIELDS = {
    "Person": "person",
    "Topic": "topic",
    "Why they looked good": "episode",
    "What failed": "failed",
    "Pages seen": "urls",
    "Your notes": "notes",
}
UNPROVEN_TAB = "Not proven yet"
SHOW_ROWS = [
    ["Field", "Value"],
    ["What the show covers", ""],
    ["Audience", ""],
    ["What the host looks for", ""],
    ["What to avoid", ""],
    ["Location", ""],
]
TOPIC_WIDTHS = [50, 190, 240, 150, 260, 360, 260, 420, 280, 200]  # column widths in pixels
SHORTLIST_WIDTHS = [50, 170, 280, 360, 340, 340, 300, 280, 420, 200]
MAP_WIDTHS = [50, 100, 190, 300, 300, 420, 220]
BRIEF_WIDTHS = [120, 360, 360, 360]
RECORD_WIDTHS = [130, 100, 180, 150, 120, 300, 340, 360, 260, 200]
LOG_WIDTHS = [130, 70, 150, 340, 260, 560, 90]
UNPROVEN_WIDTHS = [170, 170, 340, 300, 380, 200]
SHOW_WIDTHS = [190, 640]
ROWS = 1000  # rows in a new tab


class SheetError(RuntimeError):
    """The Sheet can't be used as it is. The message says what to fix."""


def sheet_id_from(link: str) -> str:
    """Take the ID out of a Google Sheets link. A bare ID is returned unchanged."""
    match = re.search(r"/spreadsheets/d/([\w-]+)", link)
    if match:
        return match.group(1)
    if re.fullmatch(r"[\w-]{20,}", link.strip()):
        return link.strip()
    raise SheetError("That doesn't look like a Google Sheets link.")


class _Book:
    """What both Sheets have in common: tabs with a header row, and adding rows to them."""

    def __init__(self, credentials, sheet_id: str = "", api=None):
        """Connect with the saved Google sign-in. Tests pass a stand-in as ``api``."""
        self.api = api or build("sheets", "v4", credentials=credentials,
                                cache_discovery=False).spreadsheets()
        self.sheet_id = sheet_id

    @property
    def link(self) -> str:
        """The Sheet's web address."""
        return f"https://docs.google.com/spreadsheets/d/{self.sheet_id}"

    def _new_sheet(self, title: str, tab: str, columns: int) -> int:
        """Create a Sheet with one empty tab. Returns that tab's ID."""
        made = _run(self.api.create(body={"properties": {"title": title}, "sheets": [
            {"properties": _tab_properties(tab, columns)}]}))
        self.sheet_id = made["spreadsheetId"]
        return made["sheets"][0]["properties"]["sheetId"]

    def _tabs_starting(self, *headers: str) -> list[str]:
        """The tabs whose first columns have these headers, in the order they appear."""
        names = self._tab_names()
        # One request for all tabs, because Google limits how many can be sent in a minute.
        found = _run(self.api.values().batchGet(
            spreadsheetId=self.sheet_id, ranges=[f"{_quoted(name)}!A1:B1" for name in names]))
        return [name for name, cells in zip(names, found["valueRanges"])
                if (cells.get("values") or [[]])[0] == list(headers)]

    def _tab_names(self) -> list[str]:
        """Every tab in the Sheet, in order."""
        found = _run(self.api.get(spreadsheetId=self.sheet_id, fields="sheets.properties.title"))
        return [s["properties"]["title"] for s in found["sheets"]]

    def _add_rows(self, tab: str, fields: dict[str, str], widths: list[int], items: list[dict]) -> None:
        """Add rows below the last filled one, unticked, creating the tab if it is new."""
        if not items:
            return
        if tab not in self._tab_names():
            self._add_tab(tab, fields, widths)
        filled = [number for number, _ in self._rows(tab, fields)]
        self._write(tab, max(filled, default=1) + 1, [
            [False if field == "picked" else item.get(field, "") for field in fields.values()]
            for item in items])

    def _add_tab(self, tab: str, fields: dict[str, str], widths: list[int]) -> None:
        """Create a tab with its headers."""
        reply = _run(self.api.batchUpdate(spreadsheetId=self.sheet_id, body={"requests": [
            {"addSheet": {"properties": _tab_properties(tab, len(fields))}}]}))
        self._start_tab(reply["replies"][0]["addSheet"]["properties"]["sheetId"], tab, fields, widths)

    def _start_tab(self, tab_id: int, tab: str, fields: dict[str, str], widths: list[int]) -> None:
        """Write the headers of an empty tab and format it."""
        self._write(tab, 1, [list(fields)])
        self._format(tab_id, widths, tick_boxes="picked" in fields.values())

    def _table(self, tab: str, fields: dict[str, str]) -> list[dict]:
        """The filled rows of a tab."""
        return [row for _, row in self._rows(tab, fields)]

    def _rows(self, tab: str, fields: dict[str, str]) -> list[tuple[int, dict]]:
        """(row number in the tab, row) for each row that names a topic, person, niche or kind."""
        headers = list(fields)
        rows = self._read(tab)
        if not rows or rows[0][:len(headers)] != headers:
            raise SheetError(f"The column headers in the {tab} tab are not the ones the program "
                             f"expects. They should be, in this order: {', '.join(headers)}")
        main = ("topic" if fields in (TOPIC_FIELDS, OLD_TOPIC_FIELDS)
                else "niche" if fields is BRIEF_FIELDS else "kind" if fields is MAP_FIELDS else "person")
        result = []
        for number, row in enumerate(rows[1:], start=2):
            cells = row + [""] * (len(headers) - len(row))
            item = {field: str(cell).strip() for field, cell in zip(fields.values(), cells)}
            if "picked" in item:
                item["picked"] = item["picked"].upper() == "TRUE"
            if item[main]:
                result.append((number, item))
        return result

    def _read(self, tab: str, cells: str = "") -> list[list[str]]:
        """Read a tab's filled cells, or only the given cells."""
        where = _quoted(tab) + (f"!{cells}" if cells else "")
        return _run(self.api.values().get(spreadsheetId=self.sheet_id, range=where)).get("values", [])

    def _write(self, tab: str, first_row: int, rows: list[list]) -> None:
        """Write rows into a tab. RAW keeps AI text as text, never as a formula."""
        _run(self.api.values().update(spreadsheetId=self.sheet_id, range=f"{_quoted(tab)}!A{first_row}",
                                      valueInputOption="RAW", body={"values": rows}))

    def _format(self, tab_id: int, widths: list[int], tick_boxes: bool = False) -> None:
        """Wrap text, bold the header, set column widths and add tick boxes to a new tab."""
        requests: list[dict] = [
            {"repeatCell": {
                "range": {"sheetId": tab_id},
                "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
                "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment"}},
            {"repeatCell": {
                "range": {"sheetId": tab_id, "startRowIndex": 0, "endRowIndex": 1},
                "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
                "fields": "userEnteredFormat.textFormat.bold"}}]
        for column, width in enumerate(widths):
            requests.append({"updateDimensionProperties": {
                "range": {"sheetId": tab_id, "dimension": "COLUMNS",
                          "startIndex": column, "endIndex": column + 1},
                "properties": {"pixelSize": width}, "fields": "pixelSize"}})
        if tick_boxes:
            requests.append({"setDataValidation": {
                "range": {"sheetId": tab_id, "startRowIndex": 1, "endRowIndex": ROWS,
                          "startColumnIndex": 0, "endColumnIndex": 1},
                "rule": {"condition": {"type": "BOOLEAN"}, "showCustomUi": True}}})
        _run(self.api.batchUpdate(spreadsheetId=self.sheet_id, body={"requests": requests}))


class TopicSheet(_Book):
    """The Guest finder Sheet: topics, each with its winner."""

    def create(self, title: str = "Guest finder") -> str:
        """Create a new Sheet with the tabs you fill in. Returns its ID."""
        tab_id = self._new_sheet(title, SHOW_TAB, len(SHOW_WIDTHS))
        self._write(SHOW_TAB, 1, SHOW_ROWS)
        self._format(tab_id, SHOW_WIDTHS)
        self._add_tab(MAP_TAB, MAP_FIELDS, MAP_WIDTHS)
        self._add_tab(BRIEF_TAB, BRIEF_FIELDS, BRIEF_WIDTHS)
        return self.sheet_id

    def niches(self) -> list[str]:
        """The names of the niche tabs, in the order they appear."""
        return self._tabs_starting("Pick", "Topic")

    def topics(self) -> list[dict]:
        """Every topic in every niche tab, including ones you typed yourself."""
        return [{"niche": niche, "person": "", **topic} for niche in self.niches()
                for topic in self._table(niche, OLD_TOPIC_FIELDS if self.is_old(niche) else TOPIC_FIELDS)]

    def is_old(self, tab: str) -> bool:
        """Was this niche tab made before topics had a winner?"""
        return (self._read(tab, "A1:G1") or [[]])[0] == list(OLD_TOPIC_FIELDS)

    def picked(self) -> list[dict]:
        """The topics you ticked, in every niche."""
        return [t for t in self.topics() if t["picked"]]

    def about_show(self) -> dict[str, str]:
        """The filled-in lines of the About the show tab."""
        return {row[0]: row[1] for row in self._read(SHOW_TAB)[1:]
                if len(row) > 1 and row[0].strip() and row[1].strip()}

    def briefs(self) -> list[str]:
        """The niches that have a row in the Search brief."""
        return [r["niche"] for r in self._brief_rows()]

    def _brief_rows(self) -> list[dict]:
        return self._table(BRIEF_TAB, BRIEF_FIELDS) if BRIEF_TAB in self._tab_names() else []

    def brief(self, niche: str) -> dict:
        """
        What to look for in a niche: "groups", and the rules under "must" and "never".

        The groups are the kinds you ticked in the Niche map, then any written in the Search brief.
        "details" says more about a ticked kind: who it covers, and your note.
        """
        row = next((r for r in self._brief_rows() if r["niche"].lower() == niche.lower()), {})
        lines = {name: [line.strip(" -•\t") for line in row.get(name, "").splitlines()]
                 for name in ("groups", "must", "never")}
        brief = {name: [line for line in found if line] for name, found in lines.items()}
        ticked = [k for k in self.kinds(niche) if k["picked"]]
        brief["groups"] = list(dict.fromkeys([k["kind"] for k in ticked] + brief["groups"]))
        brief["details"] = {k["kind"]: " ".join(filter(None, [
            k["covers"], k["notes"] and f"The team's note: {k['notes']}"])) for k in ticked}
        return brief

    def kinds(self, niche: str) -> list[dict]:
        """The kinds of people on a niche's map, including rows you added."""
        rows = self._table(MAP_TAB, MAP_FIELDS) if MAP_TAB in self._tab_names() else []
        above = ""
        for row in rows:  # a row you add without a niche belongs to the one above it
            above = row["niche"] = row["niche"] or above
        return [r for r in rows if r["niche"].lower() == niche.lower()]

    def add_kinds(self, niche: str, kinds: list[dict]) -> None:
        """Add kinds to the map, unticked."""
        self._add_rows(MAP_TAB, MAP_FIELDS, MAP_WIDTHS, [{**k, "niche": niche} for k in kinds])

    def add_rules(self, niche: str) -> bool:
        """Give a new niche its row in the Search brief, with general rules. True if added."""
        if any(name.lower() == niche.lower() for name in self.briefs()):
            return False
        self._add_rows(BRIEF_TAB, BRIEF_FIELDS, BRIEF_WIDTHS, [{"niche": niche, **FIRST_RULES}])
        return True

    def failed(self, niche: str) -> list[str]:
        """The people in this niche who were checked and not proven."""
        rows = self._table(RECORD_TAB, RECORD_FIELDS) if RECORD_TAB in self._tab_names() else []
        return [r["person"] for r in rows if r["niche"] == niche and r["result"] == NOT_PROVEN]

    def niche_tab(self, niche: str) -> str:
        """The name of this niche's tab. Capitals don't matter, so "defence" finds "Defence"."""
        wanted = " ".join(niche.split())
        for name in self._tab_names():
            if name.lower() == wanted.lower():
                if name in (SHOW_TAB, MAP_TAB, BRIEF_TAB, RECORD_TAB, LOG_TAB):
                    raise SheetError(f"{name} is not a niche.")
                return name
        if not wanted or len(wanted) > 50 or re.search(r"[\[\]*?/\\:]", wanted):
            raise SheetError("The niche becomes the name of a tab, so keep it under 50 characters, "
                             "without any of [ ] * ? / \\ : and put the details in --notes.")
        return wanted[0].upper() + wanted[1:]

    def add_topics(self, tab: str, topics: list[dict]) -> None:
        """Add topics, each with its winner, to a niche tab, unticked."""
        self._add_rows(tab, TOPIC_FIELDS, TOPIC_WIDTHS, topics)

    def add_record(self, people: list[dict]) -> None:
        """Add everyone who was checked to the record. Earlier runs stay above them."""
        self._add_rows(RECORD_TAB, RECORD_FIELDS, RECORD_WIDTHS, people)

    def add_log(self, lines: list[dict]) -> None:
        """Add lines to the run log. It grows long, so Google is asked to add the rows it needs."""
        if not lines:
            return
        if LOG_TAB not in self._tab_names():
            self._add_tab(LOG_TAB, LOG_FIELDS, LOG_WIDTHS)
        _run(self.api.values().append(
            spreadsheetId=self.sheet_id, range=f"{_quoted(LOG_TAB)}!A1", valueInputOption="RAW",
            insertDataOption="OVERWRITE",
            body={"values": [[line.get(field, "") for field in LOG_FIELDS.values()] for line in lines]}))


class ShortlistSheet(_Book):
    """The Guest shortlist Sheet: one tab per topic, with a fuller profile of each person."""

    def create(self, title: str = "Guest shortlist") -> str:
        """Create a new Sheet. It starts with only the Not proven yet tab. Returns its ID."""
        tab_id = self._new_sheet(title, UNPROVEN_TAB, len(UNPROVEN_FIELDS))
        self._start_tab(tab_id, UNPROVEN_TAB, UNPROVEN_FIELDS, UNPROVEN_WIDTHS)
        return self.sheet_id

    def people(self) -> list[dict]:
        """Everyone in the topic tabs."""
        return [person for tab in self._tabs_starting("Pick", "Person")
                for person in self._table(tab, SHORTLIST_FIELDS)]

    def add_people(self, topic: str, people: list[dict]) -> None:
        """Add profiles to the topic's tab, unticked."""
        self._add_rows(topic_tab(topic), SHORTLIST_FIELDS, SHORTLIST_WIDTHS, people)

    def add_unproven(self, people: list[dict]) -> None:
        """Add people who failed a check, with the reason."""
        self._add_rows(UNPROVEN_TAB, UNPROVEN_FIELDS, UNPROVEN_WIDTHS, people)

    def unproven(self) -> list[dict]:
        """Everyone in the Not proven yet tab."""
        return self._table(UNPROVEN_TAB, UNPROVEN_FIELDS) if UNPROVEN_TAB in self._tab_names() else []


def topic_tab(topic: str) -> str:
    """A topic as a tab name: without the characters Google doesn't allow, and not too long."""
    return " ".join(re.sub(r"[\[\]*?/\\:]", " ", topic).split())[:80].strip("' ")


def _run(request):
    """Send a request to Google, trying again if the connection drops."""
    return request.execute(num_retries=3)


def _tab_properties(title: str, columns: int) -> dict:
    """Size and frozen header row for a new tab."""
    return {"title": title, "gridProperties": {
        "rowCount": ROWS, "columnCount": columns, "frozenRowCount": 1}}


def _quoted(tab: str) -> str:
    """A tab name as Google Sheets expects it in a range."""
    return "'" + tab.replace("'", "''") + "'"
