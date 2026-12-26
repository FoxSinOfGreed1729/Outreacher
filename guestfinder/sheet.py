"""
The "Guest finder" Google Sheet, separate from the "Guest outreach pilot" one.
It holds topics only, not people.

Tabs
----
About the show   what the show covers and what the host likes. The AI reads this
                 before it suggests anything, so better notes give better topics.
One per niche    for example Corporate, Defence. Each lists that niche's topics. You
                 tick Pick on the ones you want, and can add your own: type a topic
                 on the next empty row and tick it.

A tab whose first cell says Pick is a niche tab. Any other tab you add is ignored.

The program only ever adds rows below the last one. It never changes or removes
a row that is already there, so your ticks and edits are safe.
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
SHOW_ROWS = [
    ["Field", "Value"],
    ["What the show covers", ""],
    ["Audience", ""],
    ["What the host looks for", ""],
    ["What to avoid", ""],
    ["Location", ""],
]
TOPIC_WIDTHS = [50, 210, 280, 280, 220, 280, 200]  # column widths in pixels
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


class TopicSheet:
    """Reads and writes the Guest finder Sheet."""

    def __init__(self, credentials, sheet_id: str = "", api=None):
        """Connect with the saved Google sign-in. Tests pass a stand-in as ``api``."""
        self.api = api or build("sheets", "v4", credentials=credentials,
                                cache_discovery=False).spreadsheets()
        self.sheet_id = sheet_id

    def create(self, title: str = "Guest finder") -> str:
        """Create a new Sheet with the About the show tab. Returns its ID."""
        made = self.api.create(body={"properties": {"title": title}, "sheets": [
            {"properties": _tab_properties(SHOW_TAB, len(SHOW_WIDTHS))}]}).execute()
        self.sheet_id = made["spreadsheetId"]
        self._write(SHOW_TAB, 1, SHOW_ROWS)
        self._format(made["sheets"][0]["properties"]["sheetId"], SHOW_WIDTHS)
        return self.sheet_id

    def niches(self) -> list[str]:
        """The names of the niche tabs, in the order they appear."""
        names = [name for name in self._tab_names() if name != SHOW_TAB]
        return [name for name in names if (self._read(name, "A1") or [[""]])[0][0] == "Pick"]

    def topics(self) -> list[dict]:
        """Every topic in every niche tab, including ones you typed yourself."""
        return [{"niche": niche, **topic} for niche in self.niches()
                for _, topic in self._topic_rows(niche)]

    def picked(self) -> list[dict]:
        """The topics you ticked, in every niche. Phase 2 will start from this."""
        return [t for t in self.topics() if t["picked"]]

    def about_show(self) -> dict[str, str]:
        """The filled-in lines of the About the show tab."""
        return {row[0]: row[1] for row in self._read(SHOW_TAB)[1:]
                if len(row) > 1 and row[0].strip() and row[1].strip()}

    def niche_tab(self, niche: str) -> str:
        """The name of this niche's tab. Capitals don't matter, so "defence" finds "Defence"."""
        wanted = " ".join(niche.split())
        for name in self._tab_names():
            if name.lower() == wanted.lower():
                if name == SHOW_TAB:
                    raise SheetError(f"{SHOW_TAB} is not a niche.")
                return name
        if not wanted or len(wanted) > 50 or re.search(r"[\[\]*?/\\:]", wanted):
            raise SheetError("The niche becomes the name of a tab, so keep it under 50 characters, "
                             "without any of [ ] * ? / \\ : and put the details in --notes.")
        return wanted[0].upper() + wanted[1:]

    def add_topics(self, tab: str, topics: list[dict]) -> None:
        """Add suggested topics below the last filled row of a niche tab, unticked."""
        if not topics:
            return
        if tab not in self._tab_names():
            self._add_niche_tab(tab)
        filled = [number for number, _ in self._topic_rows(tab)]
        rows = [[{"picked": False, "notes": ""}.get(field, topic.get(field, ""))
                 for field in TOPIC_FIELDS.values()] for topic in topics]
        self._write(tab, max(filled, default=1) + 1, rows)

    # --- low-level helpers -------------------------------------------------
    def _add_niche_tab(self, tab: str) -> None:
        """Create an empty niche tab at the end, with headers and tick boxes."""
        reply = self.api.batchUpdate(spreadsheetId=self.sheet_id, body={"requests": [
            {"addSheet": {"properties": _tab_properties(tab, len(TOPIC_HEADERS))}}]}).execute()
        self._write(tab, 1, [TOPIC_HEADERS])
        self._format(reply["replies"][0]["addSheet"]["properties"]["sheetId"], TOPIC_WIDTHS,
                     tick_boxes=True)

    def _tab_names(self) -> list[str]:
        """Every tab in the Sheet, in order."""
        found = self.api.get(spreadsheetId=self.sheet_id, fields="sheets.properties.title").execute()
        return [s["properties"]["title"] for s in found["sheets"]]

    def _topic_rows(self, tab: str) -> list[tuple[int, dict]]:
        """(row number in the tab, topic) for each row that names a topic."""
        rows = self._read(tab)
        if not rows or rows[0][:len(TOPIC_HEADERS)] != TOPIC_HEADERS:
            raise SheetError(f"The column headers in the {tab} tab are not the ones the program "
                             f"expects. They should be, in this order: {', '.join(TOPIC_HEADERS)}")
        result = []
        for number, row in enumerate(rows[1:], start=2):
            cells = row + [""] * (len(TOPIC_HEADERS) - len(row))
            topic = {field: str(cell).strip() for field, cell in zip(TOPIC_FIELDS.values(), cells)}
            topic["picked"] = topic["picked"].upper() == "TRUE"
            if topic["topic"]:
                result.append((number, topic))
        return result

    def _read(self, tab: str, cells: str = "") -> list[list[str]]:
        """Read a tab's filled cells, or only the given cells."""
        where = _quoted(tab) + (f"!{cells}" if cells else "")
        return self.api.values().get(spreadsheetId=self.sheet_id,
                                     range=where).execute().get("values", [])

    def _write(self, tab: str, first_row: int, rows: list[list]) -> None:
        """Write rows into a tab. RAW keeps AI text as text, never as a formula."""
        self.api.values().update(spreadsheetId=self.sheet_id, range=f"{_quoted(tab)}!A{first_row}",
                                 valueInputOption="RAW", body={"values": rows}).execute()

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
        self.api.batchUpdate(spreadsheetId=self.sheet_id, body={"requests": requests}).execute()


def _tab_properties(title: str, columns: int) -> dict:
    """Size and frozen header row for a new tab."""
    return {"title": title, "gridProperties": {
        "rowCount": ROWS, "columnCount": columns, "frozenRowCount": 1}}


def _quoted(tab: str) -> str:
    """A tab name as Google Sheets expects it in a range."""
    return "'" + tab.replace("'", "''") + "'"
