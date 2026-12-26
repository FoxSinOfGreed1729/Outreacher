"""
The two Google Sheets, both separate from the "Guest outreach pilot" one.

Guest finder (``TopicSheet``)
    About the show   what the show covers and what the host likes. The AI reads this
                     before it suggests anything, so better notes give better results.
    One per niche    for example Defence. Lists that niche's topics.
    "Defence people" the proven people found for each of those topics.
    Not proven yet   people who failed a check, with the reason.

Guest shortlist (``ShortlistSheet``)
    One per topic    the deeper search: a fuller profile of each person.
    Not proven yet   as above.

You tick Pick on the topics and people you want, and can add your own topic on the next
empty row. Tabs you add yourself are ignored.

The program only ever adds rows below the last one. It never changes or removes a row
that is already there, so your ticks and edits are safe.
"""

from __future__ import annotations

import re

from googleapiclient.discovery import build

SHOW_TAB = "About the show"

# Column header in the Sheet -> field name in the program.
TOPIC_FIELDS = {
    "Pick": "picked",
    "Topic": "topic",
    "What it covers": "covers",
    "Why it suits the show": "why",
    "Examples to check": "examples",
    "Where to find lists": "where_to_look",
    "Your notes": "notes",
}
TOPIC_HEADERS = list(TOPIC_FIELDS)
PEOPLE_FIELDS = {
    "Pick": "picked",
    "Person": "person",
    "Topic": "topic",
    "Who they are": "who",
    "The episode": "episode",
    "Check first": "check_first",
    "Proof": "proof",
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
TOPIC_WIDTHS = [50, 210, 280, 280, 220, 280, 200]  # column widths in pixels
PEOPLE_WIDTHS = [50, 170, 170, 280, 360, 280, 420, 200]
SHORTLIST_WIDTHS = [50, 170, 280, 360, 340, 340, 300, 280, 420, 200]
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

    def add_unproven(self, people: list[dict]) -> None:
        """Add people who failed a check, with the reason."""
        self._add_rows(UNPROVEN_TAB, UNPROVEN_FIELDS, UNPROVEN_WIDTHS, people)

    def unproven(self) -> list[dict]:
        """Everyone in the Not proven yet tab."""
        return self._table(UNPROVEN_TAB, UNPROVEN_FIELDS) if UNPROVEN_TAB in self._tab_names() else []

    def _new_sheet(self, title: str, tab: str, columns: int) -> int:
        """Create a Sheet with one empty tab. Returns that tab's ID."""
        made = _run(self.api.create(body={"properties": {"title": title}, "sheets": [
            {"properties": _tab_properties(tab, columns)}]}))
        self.sheet_id = made["spreadsheetId"]
        return made["sheets"][0]["properties"]["sheetId"]

    def _tabs_starting(self, *headers: str) -> list[str]:
        """The tabs whose first columns have these headers, in the order they appear."""
        return [name for name in self._tab_names()
                if (self._read(name, "A1:B1") or [[]])[0] == list(headers)]

    def _tab_names(self) -> list[str]:
        """Every tab in the Sheet, in order."""
        found = _run(self.api.get(spreadsheetId=self.sheet_id, fields="sheets.properties.title"))
        return [s["properties"]["title"] for s in found["sheets"]]

    def _add_rows(self, tab: str, fields: dict[str, str], widths: list[int], items: list[dict]) -> None:
        """Add rows below the last filled one, unticked, creating the tab if it is new."""
        if not items:
            return
        if tab not in self._tab_names():
            reply = _run(self.api.batchUpdate(spreadsheetId=self.sheet_id, body={"requests": [
                {"addSheet": {"properties": _tab_properties(tab, len(fields))}}]}))
            self._start_tab(reply["replies"][0]["addSheet"]["properties"]["sheetId"], tab, fields, widths)
        filled = [number for number, _ in self._rows(tab, fields)]
        self._write(tab, max(filled, default=1) + 1, [
            [False if field == "picked" else item.get(field, "") for field in fields.values()]
            for item in items])

    def _start_tab(self, tab_id: int, tab: str, fields: dict[str, str], widths: list[int]) -> None:
        """Write the headers of an empty tab and format it."""
        self._write(tab, 1, [list(fields)])
        self._format(tab_id, widths, tick_boxes="picked" in fields.values())

    def _table(self, tab: str, fields: dict[str, str]) -> list[dict]:
        """The filled rows of a tab."""
        return [row for _, row in self._rows(tab, fields)]

    def _rows(self, tab: str, fields: dict[str, str]) -> list[tuple[int, dict]]:
        """(row number in the tab, row) for each row that names a topic or person."""
        headers = list(fields)
        rows = self._read(tab)
        if not rows or rows[0][:len(headers)] != headers:
            raise SheetError(f"The column headers in the {tab} tab are not the ones the program "
                             f"expects. They should be, in this order: {', '.join(headers)}")
        main = "person" if "Person" in fields else "topic"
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
    """The Guest finder Sheet: topics, and the first proven people in each."""

    def create(self, title: str = "Guest finder") -> str:
        """Create a new Sheet with the About the show tab. Returns its ID."""
        tab_id = self._new_sheet(title, SHOW_TAB, len(SHOW_WIDTHS))
        self._write(SHOW_TAB, 1, SHOW_ROWS)
        self._format(tab_id, SHOW_WIDTHS)
        return self.sheet_id

    def niches(self) -> list[str]:
        """The names of the niche tabs, in the order they appear."""
        return self._tabs_starting("Pick", "Topic")

    def topics(self) -> list[dict]:
        """Every topic in every niche tab, including ones you typed yourself."""
        return [{"niche": niche, **topic} for niche in self.niches()
                for topic in self._table(niche, TOPIC_FIELDS)]

    def picked(self) -> list[dict]:
        """The topics you ticked, in every niche."""
        return [t for t in self.topics() if t["picked"]]

    def people(self) -> list[dict]:
        """Everyone in the people tabs, with your ticks and notes."""
        return [person for tab in self._tabs_starting("Pick", "Person")
                for person in self._table(tab, PEOPLE_FIELDS)]

    def about_show(self) -> dict[str, str]:
        """The filled-in lines of the About the show tab."""
        return {row[0]: row[1] for row in self._read(SHOW_TAB)[1:]
                if len(row) > 1 and row[0].strip() and row[1].strip()}

    def niche_tab(self, niche: str) -> str:
        """The name of this niche's tab. Capitals don't matter, so "defence" finds "Defence"."""
        wanted = " ".join(niche.split())
        for name in self._tab_names():
            if name.lower() == wanted.lower():
                if name in (SHOW_TAB, UNPROVEN_TAB):
                    raise SheetError(f"{name} is not a niche.")
                return name
        if not wanted or len(wanted) > 50 or re.search(r"[\[\]*?/\\:]", wanted):
            raise SheetError("The niche becomes the name of a tab, so keep it under 50 characters, "
                             "without any of [ ] * ? / \\ : and put the details in --notes.")
        return wanted[0].upper() + wanted[1:]

    def add_topics(self, tab: str, topics: list[dict]) -> None:
        """Add suggested topics to a niche tab, unticked."""
        self._add_rows(tab, TOPIC_FIELDS, TOPIC_WIDTHS, topics)

    def add_people(self, niche: str, people: list[dict]) -> None:
        """Add proven people to the niche's people tab, unticked."""
        self._add_rows(f"{niche} people", PEOPLE_FIELDS, PEOPLE_WIDTHS, people)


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
