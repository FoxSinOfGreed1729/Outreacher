"""
The Google Sheet: where you give the program its instructions and where it
shows you what it found.

Tabs
----
Briefs       one row per niche: who you want and who to exclude (you edit)
Templates    the emails, with {placeholders} (you edit)
Fact sheet   facts about the show the AI may use in answers (you edit)
Taste        what the host looks for in a guest, in plain sentences (you edit)
All found    everyone the search found, for the host to choose from. They set
             "His pick" to Yes or No and can say why in the next column. Those
             two columns are theirs; the program writes the rest. An empty pick
             means "not decided yet". The score is only a guide.
Candidates   the people the host picked, with a short background on each. You
             tick Approve, can note your reason, and can edit the email
             preview: your edited text is what is sent.
Activity     every reply received and what the AI did about it (program writes)

``outreach init-sheet`` creates all tabs with starter content.
"""

from __future__ import annotations

from googleapiclient.discovery import build

from .config import Settings
from .google_auth import get_credentials

# "Code" is a short name for the niche, used as: outreach find --niche CODE
BRIEF_HEADERS = ["Niche", "Ideal guest", "Must have", "Exclude", "Guests wanted", "Notes", "Code"]
TEMPLATE_HEADERS = ["Key", "Subject", "Body"]
FACT_HEADERS = ["Field", "Value"]
REASON_HEADER = "Your reason (approve or not)"
PREVIEW_HEADER = "Email preview (edit to change what is sent)"
CANDIDATE_HEADERS = [
    "ID", "Niche", "Name", "Fit score", "Verified", "Background", "To check", "Approve",
    REASON_HEADER, PREVIEW_HEADER, "Email", "Email found on", "LinkedIn", "Website", "Evidence",
    "Media exposure", "Stage", "LinkedIn draft",
]
APPROVE_COL = CANDIDATE_HEADERS.index("Approve")
PICK_HEADER = "His pick"
PICK_REASON_HEADER = "Why (his words)"
SCORE_HEADER = "Score (guide only)"
ALL_FOUND_HEADERS = ["ID", "Niche", "Name", PICK_HEADER, PICK_REASON_HEADER, "Role", "Organisation",
                     "City", "Episode idea", "About them", "Verified", "To check", "LinkedIn",
                     "Website", "Source pages", "Email", "Found because", "Notes", "Stage",
                     SCORE_HEADER]
PICK_COL = ALL_FOUND_HEADERS.index(PICK_HEADER)
TASTE_HEADERS = ["Niche code (empty = all)", "What he looks for"]
ACTIVITY_HEADERS = ["When (UTC)", "Name", "Niche", "Reply type", "Confidence", "Summary",
                    "Action taken", "Alerted you"]

# What the host looks for, drafted from the first Corporate picks and the reasons
# given for them. Edit it in the Taste tab, not here.
STARTER_TASTE = [
    ["CORP", "Private space and defence companies, and how they complement ISRO and the armed forces"],
    ["CORP", "Deep tech and future-big fields, such as biotech, robotics and new materials"],
    ["CORP", "Sustainability and waste-to-wealth businesses"],
    ["CORP", "A very innovative idea, such as a helicopter taxi, even from a small company"],
    ["", "Someone with an interesting story to tell, in any sector"],
    ["", "Based in Bengaluru is a plus, but strong guests from elsewhere in India are welcome"],
]

# --- Starter content written by `outreach init-sheet` -----------------------
STARTER_BRIEFS = [
    ["Politics", "Indian politicians, party spokespeople and political analysts who explain "
     "policy clearly to a general audience", "Active public presence in the last 2 years",
     "No one under active investigation; no anonymous accounts", "10", "", "POL"],
    ["Geopolitics", "Retired Indian diplomats, think-tank fellows and strategic affairs writers",
     "Writes or speaks publicly on India's foreign policy", "No foreign nationals", "10", "", "GEO"],
    ["Indian history", "Historians, archaeologists, authors and history educators focused on "
     "India", "Published book, papers, or a history channel or podcast",
     "No pseudo-history or conspiracy content", "10", "", "HIST"],
    ["DRDO and Indian defence", "Retired DRDO scientists, retired armed forces officers and "
     "defence analysts", "Has spoken or written publicly about Indian defence or technology",
     "No serving officers or serving scientists on active duty", "10", "", "DEF"],
    ["Public servants", "Retired IAS, IPS and IFS officers, and public servants known for "
     "public speaking or books", "Public talks, books or interviews about their service",
     "Serving ministers only through official channels", "10", "", "GOV"],
]

# The first invitation. {personal_line} and {conversation_topic} are written
# for each guest by the AI; everything else comes from the Fact sheet.
FIRST_EMAIL_BODY = (
    "Dear {greeting_name},\n\n"
    "I hope this note finds you well. {personal_line}\n\n"
    "My name is {sender_name}, and I look after guests for {host_name}'s podcast, {show_name}, "
    "where we talk about {show_topics}. We would be truly honoured if you would consider "
    "joining {host_name} for a conversation {conversation_topic}.\n\n"
    "The conversation would run about {episode_length}. We can record it {recording_mode}, "
    "whichever is easier for you, at a time that suits your schedule.\n\n"
    "If you might be open to it, I would be very happy to share more details. And if the "
    "timing isn't right, I completely understand.\n\n"
    "With warm regards,\n{signature}\n\n"
    "P.S. If you'd rather not hear from us again, just reply and let me know, and I won't "
    "write again.")

REFERRAL_EMAIL_BODY = (
    "Dear {greeting_name},\n\n"
    "I hope this note finds you well. {referrer_name} kindly suggested I get in touch with you.\n\n"
    "My name is {sender_name}, and I look after guests for {host_name}'s podcast, {show_name}, "
    "where we talk about {show_topics}. We would be truly honoured if you would consider "
    "joining {host_name} for a conversation about your work.\n\n"
    "The conversation would run about {episode_length}. We can record it {recording_mode}, "
    "whichever is easier for you, at a time that suits your schedule.\n\n"
    "If you might be open to it, I would be very happy to share more details. And if the "
    "timing isn't right, I completely understand.\n\n"
    "With warm regards,\n{signature}\n\n"
    "P.S. If you'd rather not hear from us again, just reply and let me know, and I won't "
    "write again.")

STARTER_TEMPLATES = [
    ["first_email", "Would you join {host_name} on {show_name}?",
     FIRST_EMAIL_BODY],
    ["followup_1", "", "Dear {greeting_name},\n\nI wanted to gently follow up on my note below "
     "about joining {host_name} on {show_name}. We would really value your perspective.\n\n"
     "Warm regards,\n{signature}"],
    ["followup_2", "", "Dear {greeting_name},\n\nOne last note from me in case my earlier "
     "emails got buried. If the timing isn't right, I completely understand, and thank you for "
     "your time.\n\nWarm regards,\n{signature}"],
    ["holding_reply_yes", "", "Dear {greeting_name},\n\nThank you so much, that's wonderful "
     "news. {host_name}'s team will be in touch within a day to set up a time.\n\n"
     "Warm regards,\n{signature}"],
    ["thank_you_no", "", "Dear {greeting_name},\n\nThank you for letting me know, and for "
     "taking the time to reply. I hope we can cross paths another time.\n\nWarm regards,\n"
     "{signature}"],
    ["later_ack", "", "Dear {greeting_name},\n\nThank you, that's very kind. I'll reach out "
     "again around {later_date}.\n\nWarm regards,\n{signature}"],
    ["referral_ack", "", "Dear {greeting_name},\n\nThank you for pointing me in the right "
     "direction. I'll reach out to them directly.\n\nWarm regards,\n{signature}"],
    ["referral_first_email", "Would you join {host_name} on {show_name}?",
     REFERRAL_EMAIL_BODY],
]

STARTER_FACTS = [
    ["show_name", "FILL IN: the podcast's name"],
    ["host_name", "FILL IN: the influencer's name"],
    ["show_topics", "FILL IN: e.g. India's politics, history and defence"],
    ["channel_link", "FILL IN: YouTube or podcast link"],
    ["audience_size", "FILL IN: e.g. 250,000 YouTube subscribers"],
    ["episode_length", "60 to 90 minutes"],
    ["recording_mode", "over a video call or in person in FILL IN city"],
    ["fee_policy", "FILL IN: e.g. We don't pay guests, but we cover travel for in-person "
                   "recordings"],
    ["sender_name", "FILL IN: your name"],
    ["signature", "FILL IN: your name\n<show name> | <phone>"],
    ["other_faq", "FILL IN: anything else guests often ask, e.g. episodes are published within "
                  "3 weeks and guests can review the topic list in advance"],
]


class Sheet:
    """Connection to the Google Sheet that holds your instructions and the shortlist."""
    def __init__(self, settings: Settings):
        """Connect to Google Sheets using the saved Google sign-in."""
        creds = get_credentials(settings)
        self.api = build("sheets", "v4", credentials=creds, cache_discovery=False).spreadsheets()
        self.sheet_id = settings.sheet_id

    # --- setup -----------------------------------------------------------
    def create(self, title: str = "Guest outreach pilot") -> str:
        """Create a new spreadsheet with all tabs and starter content; return its ID."""
        body = {"properties": {"title": title},
                "sheets": [{"properties": {"title": t}} for t in
                           ["Briefs", "Taste", "Templates", "Fact sheet", "Candidates", "Activity",
                            "All found"]]}
        created = self.api.create(body=body).execute()
        self.sheet_id = created["spreadsheetId"]
        self._write("Briefs", [BRIEF_HEADERS] + STARTER_BRIEFS)
        self._write("Taste", [TASTE_HEADERS] + STARTER_TASTE)
        self._write("Templates", [TEMPLATE_HEADERS] + STARTER_TEMPLATES)
        self._write("Fact sheet", [FACT_HEADERS] + STARTER_FACTS)
        self._write("Candidates", [CANDIDATE_HEADERS])
        self._write("Activity", [ACTIVITY_HEADERS])
        self._write("All found", [ALL_FOUND_HEADERS])
        return self.sheet_id

    # --- reading your instructions ---------------------------------------
    def niche_briefs(self, keys: str) -> list[dict]:
        """
        The Briefs rows for one or more niches, given by their Code (e.g. "CORP")
        or full Niche name, case ignored. Several can be given with commas:
        "CORP,DEF".
        """
        return pick_briefs(self.briefs(), keys)

    def briefs(self) -> list[dict]:
        """Read the Briefs tab: one dict per niche."""
        rows = self._read("Briefs")
        return [r for r in _as_dicts(rows) if r.get("Niche")]

    def templates(self) -> dict[str, dict]:
        """Read the Templates tab, keyed by template name (first_email, followup_1, ...)."""
        return {r["Key"]: r for r in _as_dicts(self._read("Templates")) if r.get("Key")}

    def facts(self) -> dict[str, str]:
        """Read the Fact sheet tab as {field: value}."""
        return {r["Field"]: r.get("Value", "") for r in _as_dicts(self._read("Fact sheet"))
                if r.get("Field")}

    def approvals(self) -> dict[int, bool]:
        """Map candidate ID -> whether you ticked Approve in the Candidates tab."""
        return self._ticks("Candidates", "Approve")

    def candidate_rows(self) -> list[dict]:
        """Every row of the Candidates tab as a dict, to read your reasons and edits."""
        try:
            return [r for r in _as_dicts(self._read("Candidates")) if str(r.get("ID", "")).isdigit()]
        except Exception:
            return []

    def taste(self) -> list[dict]:
        """The Taste tab, one dict per row. Older Sheets get the tab, with a first draft."""
        if self._ensure_tab("Taste"):
            self._write("Taste", [TASTE_HEADERS] + STARTER_TASTE)
        return _as_dicts(self._read("Taste"))

    def picks(self) -> dict[int, tuple[str, str]]:
        """
        Map person ID -> (pick, reason) from the All found tab, where pick is
        "yes", "no" or "" for undecided. Empty if the tab has no pick column yet.
        """
        return read_picks(self._read_or_empty("'All found'"))

    def shortlist_ticks(self) -> dict[int, bool]:
        """The "Add to shortlist" ticks of older Sheets, read once when upgrading."""
        return self._ticks("All found", "Add to shortlist")

    def _read_or_empty(self, tab: str) -> list[list[str]]:
        """Read a tab, or nothing if an older Sheet does not have it."""
        meta = self.api.get(spreadsheetId=self.sheet_id).execute()
        if not any(s["properties"]["title"] == tab.strip("'") for s in meta["sheets"]):
            return []
        return self._read(tab)

    def _ticks(self, tab: str, column: str) -> dict[int, bool]:
        """Read a tick-box column, keyed by the ID column. A missing tab reads as no ticks."""
        rows = self._read_or_empty(f"'{tab}'")
        result = {}
        for r in _as_dicts(rows):
            if str(r.get("ID", "")).isdigit():
                result[int(r["ID"])] = str(r.get(column, "")).strip().upper() in ("TRUE", "YES", "Y", "1")
        return result

    # --- writing results ---------------------------------------------------
    def write_candidates(self, rows: list[list]) -> None:
        """Replace the Candidates tab and add tick boxes to the Approve column."""
        self.api.values().clear(spreadsheetId=self.sheet_id, range="Candidates").execute()
        self._write("Candidates", [CANDIDATE_HEADERS] + rows)
        if rows:
            self._checkboxes("Candidates", APPROVE_COL, 1, len(rows) + 1)

    def write_all_found(self, rows: list[list]) -> None:
        """Replace the All found tab (created first if this Sheet is older and lacks it)."""
        self._ensure_tab("All found")
        self.api.values().clear(spreadsheetId=self.sheet_id, range="'All found'").execute()
        self._write("'All found'", [ALL_FOUND_HEADERS] + rows)
        if rows:
            self._dropdown("All found", PICK_COL, ["Yes", "No"], len(rows) + 1)

    def write_activity(self, rows: list[list]) -> None:
        """Replace the Activity tab with the latest list of reply decisions."""
        self.api.values().clear(spreadsheetId=self.sheet_id, range="Activity").execute()
        self._write("Activity", [ACTIVITY_HEADERS] + rows)

    # --- low-level helpers ---------------------------------------------------
    def _read(self, tab: str) -> list[list[str]]:
        """Read every filled cell of a tab."""
        res = self.api.values().get(spreadsheetId=self.sheet_id, range=tab).execute()
        return res.get("values", [])

    def _write(self, tab: str, rows: list[list]) -> None:
        """Write rows into a tab starting at cell A1."""
        self.api.values().update(
            spreadsheetId=self.sheet_id, range=f"{tab}!A1",
            valueInputOption="USER_ENTERED", body={"values": rows}).execute()

    def _ensure_tab(self, tab: str) -> bool:
        """Add a tab to the spreadsheet if it is not there yet. True if it was added."""
        meta = self.api.get(spreadsheetId=self.sheet_id).execute()
        if any(sh["properties"]["title"] == tab for sh in meta["sheets"]):
            return False
        self.api.batchUpdate(spreadsheetId=self.sheet_id, body={
            "requests": [{"addSheet": {"properties": {"title": tab}}}]}).execute()
        return True

    def _checkboxes(self, tab: str, col: int, start_row: int, end_row: int) -> None:
        """
        Turn a column of the given rows into tick boxes. Old tick boxes elsewhere
        on the tab are removed first, so a column layout change in a newer
        version of the program leaves no stray boxes behind.
        """
        self._validate(tab, col, start_row, end_row, {"type": "BOOLEAN"})

    def _dropdown(self, tab: str, col: int, choices: list[str], end_row: int) -> None:
        """Give a column a dropdown with the given choices; empty stays allowed."""
        self._validate(tab, col, 1, end_row, {
            "type": "ONE_OF_LIST", "values": [{"userEnteredValue": c} for c in choices]})

    def _validate(self, tab: str, col: int, start_row: int, end_row: int, condition: dict) -> None:
        """Clear the tab's old tick boxes and dropdowns, then set one on the given column."""
        meta = self.api.get(spreadsheetId=self.sheet_id).execute()
        tab_id = next(s["properties"]["sheetId"] for s in meta["sheets"]
                      if s["properties"]["title"] == tab)
        clear = {"setDataValidation": {"range": {"sheetId": tab_id, "startRowIndex": 1}}}
        rule = {"setDataValidation": {
            "range": {"sheetId": tab_id, "startRowIndex": start_row, "endRowIndex": end_row,
                      "startColumnIndex": col, "endColumnIndex": col + 1},
            "rule": {"condition": condition, "showCustomUi": True}}}
        self.api.batchUpdate(spreadsheetId=self.sheet_id, body={"requests": [clear, rule]}).execute()


def read_picks(rows: list[list[str]]) -> dict[int, tuple[str, str]]:
    """Read the pick and reason columns from All found rows. Anything but yes or no is undecided."""
    if not rows or PICK_HEADER not in rows[0]:
        return {}
    result = {}
    for r in _as_dicts(rows):
        if str(r.get("ID", "")).isdigit():
            word = str(r[PICK_HEADER]).strip().lower()
            pick = "yes" if word in ("yes", "y", "true") else "no" if word in ("no", "n", "false") else ""
            result[int(r["ID"])] = (pick, str(r.get(PICK_REASON_HEADER, "")).strip())
    return result


def pick_briefs(briefs: list[dict], keys: str) -> list[dict]:
    """Choose Briefs rows by Code or full Niche name (case ignored, comma-separated)."""
    norm = lambda t: " ".join(str(t or "").split()).lower()
    chosen = []
    for key in (k for k in keys.split(",") if k.strip()):
        match = [b for b in briefs if norm(key) in (norm(b.get("Code")), norm(b.get("Niche")))]
        if not match:
            known = ", ".join(f"{b.get('Code') or '-'} ({b['Niche'].strip()})" for b in briefs)
            raise RuntimeError(f"No niche with the code or name '{key.strip()}' in the Briefs tab. "
                               f"Known niches: {known}")
        chosen += [b for b in match if b not in chosen]
    return chosen


def _as_dicts(rows: list[list[str]]) -> list[dict]:
    """Turn sheet rows into dicts keyed by the header row."""
    if not rows:
        return []
    header = rows[0]
    out = []
    for row in rows[1:]:
        padded = row + [""] * (len(header) - len(row))
        out.append(dict(zip(header, padded)))
    return out
