"""
The "Guest finder" Google Sheet, separate from the "Guest outreach pilot" one.

Tabs
----
Topics           the topics the AI suggested. You tick Pick on the ones you want,
                 and can add your own: type a topic on the next empty row and tick it.
About the show   what the show covers and what the host likes. The AI reads this
                 before it suggests anything, so better notes give better topics.

The program only ever adds rows below the last one. It never changes or removes
a row that is already there, so your ticks and edits are safe.
"""

from __future__ import annotations

import re

from googleapiclient.discovery import build

TOPICS_TAB = "Topics"
SHOW_TAB = "About the show"

# Column header in the Sheet -> field name in the program.
TOPIC_FIELDS = {
    "Pick": "picked",
    "Niche": "niche",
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
WIDTHS = {TOPICS_TAB: [50, 110, 210, 280, 280, 220, 280, 200], SHOW_TAB: [190, 640]}
ROWS = 1000  # rows in a new tab, all with a tick box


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
        """Create a new Sheet with both tabs, ready to use. Returns its ID."""
        sheets = [{"properties": {"title": tab, "sheetId": i, "gridProperties": {
                    "rowCount": ROWS, "columnCount": len(WIDTHS[tab]), "frozenRowCount": 1}}}
                  for i, tab in enumerate([TOPICS_TAB, SHOW_TAB])]
        made = self.api.create(body={"properties": {"title": title}, "sheets": sheets}).execute()
        self.sheet_id = made["spreadsheetId"]
        self._write(f"'{TOPICS_TAB}'!A1", [TOPIC_HEADERS])
        self._write(f"'{SHOW_TAB}'!A1", SHOW_ROWS)
        self.api.batchUpdate(spreadsheetId=self.sheet_id,
                             body={"requests": _format_requests()}).execute()
        return self.sheet_id

    def topics(self) -> list[dict]:
        """Every topic in the Sheet, in order, including ones you typed yourself."""
        return [row for _, row in self._topic_rows()]

    def picked(self) -> list[dict]:
        """The topics you ticked. Phase 2 will start from this."""
        return [t for t in self.topics() if t["picked"]]

    def about_show(self) -> dict[str, str]:
        """The filled-in lines of the About the show tab."""
        return {row[0]: row[1] for row in self._read(SHOW_TAB)[1:]
                if len(row) > 1 and row[0].strip() and row[1].strip()}

    def add_topics(self, niche: str, topics: list[dict]) -> None:
        """Add suggested topics below the last filled row, unticked."""
        if not topics:
            return
        filled = [number for number, _ in self._topic_rows()]
        start = max(filled, default=1) + 1
        rows = [[{"picked": False, "niche": niche, "notes": ""}.get(field, topic.get(field, ""))
                 for field in TOPIC_FIELDS.values()] for topic in topics]
        self._write(f"'{TOPICS_TAB}'!A{start}", rows)

    # --- low-level helpers -------------------------------------------------
    def _topic_rows(self) -> list[tuple[int, dict]]:
        """(row number in the Sheet, topic) for each row that names a topic."""
        rows = self._read(TOPICS_TAB)
        if not rows or rows[0][:len(TOPIC_HEADERS)] != TOPIC_HEADERS:
            raise SheetError(f"The column headers in the {TOPICS_TAB} tab have changed. They should "
                             f"be, in this order: {', '.join(TOPIC_HEADERS)}")
        result = []
        for number, row in enumerate(rows[1:], start=2):
            cells = row + [""] * (len(TOPIC_HEADERS) - len(row))
            topic = {field: str(cell).strip() for field, cell in zip(TOPIC_FIELDS.values(), cells)}
            topic["picked"] = topic["picked"].upper() == "TRUE"
            if topic["topic"]:
                result.append((number, topic))
        return result

    def _read(self, tab: str) -> list[list[str]]:
        """Read every filled cell of a tab."""
        return self.api.values().get(spreadsheetId=self.sheet_id,
                                     range=f"'{tab}'").execute().get("values", [])

    def _write(self, where: str, rows: list[list]) -> None:
        """Write rows starting at a cell. RAW keeps AI text as text, never as a formula."""
        self.api.values().update(spreadsheetId=self.sheet_id, range=where,
                                 valueInputOption="RAW", body={"values": rows}).execute()


def _format_requests() -> list[dict]:
    """Tick boxes, bold headers, wrapped text and column widths for a new Sheet."""
    requests: list[dict] = [{"setDataValidation": {
        "range": {"sheetId": 0, "startRowIndex": 1, "endRowIndex": ROWS,
                  "startColumnIndex": 0, "endColumnIndex": 1},
        "rule": {"condition": {"type": "BOOLEAN"}, "showCustomUi": True}}}]
    for tab_id, tab in enumerate([TOPICS_TAB, SHOW_TAB]):
        requests.append({"repeatCell": {
            "range": {"sheetId": tab_id},
            "cell": {"userEnteredFormat": {"wrapStrategy": "WRAP", "verticalAlignment": "TOP"}},
            "fields": "userEnteredFormat.wrapStrategy,userEnteredFormat.verticalAlignment"}})
        requests.append({"repeatCell": {
            "range": {"sheetId": tab_id, "startRowIndex": 0, "endRowIndex": 1},
            "cell": {"userEnteredFormat": {"textFormat": {"bold": True}}},
            "fields": "userEnteredFormat.textFormat.bold"}})
        for column, width in enumerate(WIDTHS[tab]):
            requests.append({"updateDimensionProperties": {
                "range": {"sheetId": tab_id, "dimension": "COLUMNS",
                          "startIndex": column, "endIndex": column + 1},
                "properties": {"pixelSize": width}, "fields": "pixelSize"}})
    return requests
