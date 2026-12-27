"""
Offline tests: fake Gmail and fake Claude, a real (temporary) database.
Run with:  pytest
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from outreach.alerts import Alerter
from outreach.config import Settings
from outreach.db import Database, now_iso
from outreach.emailing import Sender, SetupIncomplete, check_setup, render
from outreach.finding import _save_found, _sources_for, name_key
from outreach.gmail import _body_text, strip_quoted
from outreach.llm import SearchResult, SearchSource, extract_json
from outreach.replies import ReplyHandler, decide
from outreach.vetting import normalise_page_text

from .fakes import FACTS, ME, TEMPLATES, FakeClaude, FakeGmail, classification

GUEST = "guest@college.example"


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------
@pytest.fixture
def settings(tmp_path):
    return Settings(base_dir=tmp_path)


@pytest.fixture
def db(tmp_path):
    return Database(tmp_path / "test.db")


def add_person(db, email=GUEST, stage="approved", **fields):
    cid = db.upsert_campaign("Indian history", {"Niche": "Indian history"})
    db.execute(
        "INSERT INTO people (campaign_id, name, name_key, stage, email, email_verified, greeting_name, "
        "personal_line, fit_score, updated_at) VALUES (?, ?, ?, ?, ?, 1, 'Dr. Rao', "
        "'Your book on the Cholas was superb.', 80, ?)",
        (cid, fields.pop("name", "Dr. A. Rao"), fields.pop("key", "a rao"), stage, email, now_iso()))
    pid = db.one("SELECT MAX(id) AS id FROM people")["id"]
    if fields:
        db.update_person(pid, **fields)
    return pid


def emailed_person(db, settings, gmail):
    """A person who has received the first email."""
    pid = add_person(db)
    Sender(settings, db, gmail).send_first(db.person(pid), "first", FACTS, TEMPLATES)
    return pid


def handler(settings, db, gmail, claude):
    sender = Sender(settings, db, gmail)
    return ReplyHandler(settings, db, gmail, claude, sender, Alerter(settings, db, gmail))


def alerts(gmail):
    return gmail.sent_to(ME)


# ---------------------------------------------------------------------------
# Reply rules (pure code)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("category,conf,expected,alert", [
    ("yes", 0.95, "holding_yes", True),
    ("call_request", 0.9, "holding_yes", True),
    ("yes", 0.6, "alert_yes", True),  # unsure yes: alert, send nothing
    ("question", 0.95, "answer", False),
    ("question", 0.5, "needs_you", True),
    ("no", 0.9, "no", False),
    ("opt_out", 0.9, "opt_out", False),
    ("later", 0.9, "later", False),
    ("referral", 0.9, "referral", False),
    ("out_of_office", 0.99, "out_of_office", False),
    ("other", 0.99, "needs_you", True),
])
def test_decide(category, conf, expected, alert):
    action = decide(category, conf, threshold=0.85, auto_replies_sent=0, max_auto_replies=3,
                    had_later_before=False)
    assert action.kind == expected
    assert action.alert == alert


def test_decide_limits():
    assert decide("question", 0.95, threshold=0.85, auto_replies_sent=3, max_auto_replies=3,
                  had_later_before=False).kind == "needs_you"
    assert decide("later", 0.95, threshold=0.85, auto_replies_sent=0, max_auto_replies=3,
                  had_later_before=True).kind == "needs_you"
    # A yes is always flagged, even after many replies, but no holding reply is sent.
    assert decide("yes", 0.99, threshold=0.85, auto_replies_sent=3, max_auto_replies=3,
                  had_later_before=False).kind == "alert_yes"


# ---------------------------------------------------------------------------
# Finding and vetting helpers
# ---------------------------------------------------------------------------
def test_name_key_merges_titles():
    assert name_key("Dr. A. Sharma") == name_key("A Sharma")
    assert name_key("Lt Gen (Retd) Vinod Kumar") == "vinod kumar"


def test_duplicates_are_merged(db):
    cid = db.upsert_campaign("Politics", {})
    assert _save_found(db, cid, {"name": "Dr. Meera Iyer"}, ["https://a"])
    assert not _save_found(db, cid, {"name": "Meera Iyer"}, ["https://b"])
    row = db.one("SELECT * FROM people")
    assert json.loads(row["source_urls_json"]) == ["https://a", "https://b"]


def test_sources_linked_by_surname():
    result = SearchResult(text="", sources=[SearchSource("https://x"), SearchSource("https://y")],
                          supports=[("Meera Iyer teaches at JNU", [1]), ("Other person", [0])])
    assert _sources_for("Meera Iyer", result) == ["https://y"]
    assert _sources_for("Nobody Here", result) == ["https://x", "https://y"]


def test_hidden_emails_are_recognised():
    page = "Contact: rao [at] college [dot] example or a.rao(at)gmail.com"
    text = normalise_page_text(page)
    assert "rao@college.example" in text
    assert "a.rao@gmail.com" in text


def test_extract_json_from_chatty_text():
    assert extract_json('Here you go:\n```json\n[{"name": "X"}]\n```') == [{"name": "X"}]


# ---------------------------------------------------------------------------
# Email text helpers
# ---------------------------------------------------------------------------
def test_strip_quoted():
    reply = "Yes, happy to join!\n\nOn Mon, 4 Jan 2027 at 10:00, Fox <f@x.com> wrote:\n> Dear Dr. Rao"
    assert strip_quoted(reply) == "Yes, happy to join!"


def test_body_text_prefers_plain():
    import base64
    enc = lambda s: base64.urlsafe_b64encode(s.encode()).decode()
    payload = {"mimeType": "multipart/alternative", "parts": [
        {"mimeType": "text/html", "body": {"data": enc("<p>hi <b>there</b></p>")}},
        {"mimeType": "text/plain", "body": {"data": enc("hi there")}}]}
    assert _body_text(payload) == "hi there"


def test_render_keeps_unknown_placeholders():
    assert render("Hi {greeting_name} {oops}", {"greeting_name": "Dr. Rao"}) == "Hi Dr. Rao {oops}"


def test_setup_check_blocks_fill_in():
    with pytest.raises(SetupIncomplete):
        check_setup({**FACTS, "show_name": "FILL IN: name"}, TEMPLATES)
    check_setup(FACTS, TEMPLATES)  # complete setup passes


# ---------------------------------------------------------------------------
# Sending pace and follow-ups
# ---------------------------------------------------------------------------
def ist(hour, day=5):
    """A UTC datetime for the given hour in India (UTC+5:30)."""
    return datetime(2027, 1, day, hour, 0, tzinfo=timezone.utc) - timedelta(hours=5, minutes=30)


def test_send_window_and_daily_limit(settings, db):
    gmail = FakeGmail()
    sender = Sender(settings, db, gmail)
    assert sender.can_send_now(ist(9))[0] is False
    assert sender.can_send_now(ist(18))[0] is False
    assert sender.can_send_now(ist(11))[0] is True

    settings.daily_send_limit = 2
    pid = add_person(db)
    for _ in range(2):
        db.add_message(pid, "out", "first", gmail_message_id=None, gmail_thread_id=None,
                       subject="", body="")
    assert sender.can_send_now()[1] in ("daily limit reached", "outside sending hours")


def test_gap_between_sends(settings, db):
    sender = Sender(settings, db, FakeGmail())
    now = ist(11)
    sender._set_next_gap(now)
    assert sender.can_send_now(now + timedelta(minutes=10)) == (False, "waiting for the gap between emails")
    assert sender.can_send_now(now + timedelta(minutes=41))[0] is True


def test_first_email_and_followups(settings, db):
    gmail = FakeGmail()
    pid = emailed_person(db, settings, gmail)
    first = gmail.sent[0]
    assert first["to"] == GUEST
    assert "Dear Dr. Rao" in first["body"] and "Cholas" in first["body"]

    sender = Sender(settings, db, gmail)
    p = db.person(pid)
    assert p["stage"] == "emailed"
    due1 = datetime.fromisoformat(p["next_followup_at"])
    assert sender.next_due(due1 - timedelta(minutes=1)) is None
    person, kind = sender.next_due(due1)
    assert kind == "followup"

    sender.send_followup(person, kind, FACTS, TEMPLATES)
    follow = gmail.sent[-1]
    assert follow["thread_id"] == first["thread_id"] and follow["subject"].startswith("Re: ")
    assert "following up" in follow["body"]
    p = db.person(pid)
    assert p["followups_sent"] == 1 and p["next_followup_at"] is not None

    sender.send_followup(p, "followup", FACTS, TEMPLATES)
    assert db.person(pid)["next_followup_at"] is None  # two follow-ups, then stop


# ---------------------------------------------------------------------------
# Reply handling end to end (fake Gmail and fake Claude)
# ---------------------------------------------------------------------------
def test_clean_yes_sends_holding_reply_and_alerts(settings, db):
    gmail = FakeGmail()
    pid = emailed_person(db, settings, gmail)
    thread = db.person(pid)["gmail_thread_id"]
    gmail.receive(thread, GUEST, "Yes, happy to! Call me Tuesday afternoon.")
    claude = FakeClaude({"classifier": [classification("yes", proposed_times=["Tuesday afternoon"])]})

    handler(settings, db, gmail, claude).check_all(FACTS, TEMPLATES)

    p = db.person(pid)
    assert p["stage"] == "yes" and p["next_followup_at"] is None
    assert "will be in touch" in gmail.sent_to(GUEST)[-1]["body"]
    assert alerts(gmail)[0]["subject"].startswith("CLEAN YES: Dr. A. Rao")
    assert "Tuesday afternoon" in alerts(gmail)[0]["body"]


def test_unsure_reply_is_flagged_not_answered(settings, db):
    gmail = FakeGmail()
    pid = emailed_person(db, settings, gmail)
    gmail.receive(db.person(pid)["gmail_thread_id"], GUEST, "Hmm, maybe. Who else is coming?")
    claude = FakeClaude({"classifier": [classification("question", confidence=0.6)]})
    handler(settings, db, gmail, claude).check_all(FACTS, TEMPLATES)
    assert db.person(pid)["stage"] == "needs_you"
    assert len(gmail.sent_to(GUEST)) == 1  # only the original invitation
    assert alerts(gmail)[0]["subject"].startswith("NEEDS YOU")


def test_question_answered_after_check(settings, db):
    gmail = FakeGmail()
    pid = emailed_person(db, settings, gmail)
    gmail.receive(db.person(pid)["gmail_thread_id"], GUEST, "Is it online? How long?")
    claude = FakeClaude({
        "classifier": [classification("question", questions=["Online?", "How long?"])],
        "answer": [{"can_answer_all": True, "reply": "Yes, online, about 60 minutes. Shall we?"}],
        "checker": [{"approved": True, "problems": []}],
    })
    handler(settings, db, gmail, claude).check_all(FACTS, TEMPLATES)
    assert "60 minutes" in gmail.sent_to(GUEST)[-1]["body"]
    assert db.person(pid)["stage"] == "replied"
    assert alerts(gmail) == []


def test_question_rejected_by_checker_goes_to_you(settings, db):
    gmail = FakeGmail()
    pid = emailed_person(db, settings, gmail)
    gmail.receive(db.person(pid)["gmail_thread_id"], GUEST, "What's the fee?")
    claude = FakeClaude({
        "classifier": [classification("question")],
        "answer": [{"can_answer_all": True, "reply": "We pay Rs 50,000."}],
        "checker": [{"approved": False, "problems": ["Fee not in facts"]}],
    })
    handler(settings, db, gmail, claude).check_all(FACTS, TEMPLATES)
    assert len(gmail.sent_to(GUEST)) == 1
    assert "Fee not in facts" in alerts(gmail)[0]["body"]


def test_no_and_opt_out(settings, db):
    gmail = FakeGmail()
    pid = emailed_person(db, settings, gmail)
    gmail.receive(db.person(pid)["gmail_thread_id"], GUEST, "Not for me, thanks.")
    handler(settings, db, gmail, FakeClaude({"classifier": [classification("no")]})).check_all(FACTS, TEMPLATES)
    assert db.person(pid)["stage"] == "no"
    assert "thank you" in gmail.sent_to(GUEST)[-1]["body"]

    gmail2 = FakeGmail()
    pid2 = add_person(db, email="b@x.in", name="B", key="b")
    Sender(settings, db, gmail2).send_first(db.person(pid2), "first", FACTS, TEMPLATES)
    gmail2.receive(db.person(pid2)["gmail_thread_id"], "b@x.in", "Please remove me.")
    handler(settings, db, gmail2, FakeClaude({"classifier": [classification("opt_out")]})).check_all(FACTS, TEMPLATES)
    assert db.person(pid2)["stage"] == "opted_out"
    assert len(gmail2.sent_to("b@x.in")) == 1  # nothing sent after the opt-out


def test_later_schedules_one_nudge(settings, db):
    gmail = FakeGmail()
    pid = emailed_person(db, settings, gmail)
    gmail.receive(db.person(pid)["gmail_thread_id"], GUEST, "Busy now, try in March.")
    claude = FakeClaude({"classifier": [classification("later", later_date="2027-03-01")]})
    handler(settings, db, gmail, claude).check_all(FACTS, TEMPLATES)
    p = db.person(pid)
    assert p["stage"] == "later" and p["next_followup_at"].startswith("2027-03-01")
    assert "1 March 2027" in gmail.sent_to(GUEST)[-1]["body"]


def test_referral_creates_new_invite(settings, db):
    gmail = FakeGmail()
    pid = emailed_person(db, settings, gmail)
    gmail.receive(db.person(pid)["gmail_thread_id"], GUEST, "Please write to my colleague Dr. Sen, sen@institute.example")
    claude = FakeClaude({"classifier": [classification("referral", referral_name="Dr. Sen",
                                                       referral_email="sen@institute.example")]})
    handler(settings, db, gmail, claude).check_all(FACTS, TEMPLATES)
    new = db.one("SELECT * FROM people WHERE email = 'sen@institute.example'")
    assert new["stage"] == "shortlisted" and new["referred_by"] == pid

    sender = Sender(settings, db, gmail)
    assert sender.next_due() is None  # not emailed until you approve
    db.update_person(new["id"], stage="approved")
    person, kind = sender.next_due()
    assert kind == "referral_first"
    sender.send_first(person, kind, FACTS, TEMPLATES)
    assert "Dr. A. Rao suggested you" in gmail.sent_to("sen@institute.example")[0]["body"]


def test_bounce_needs_no_ai(settings, db):
    gmail = FakeGmail()
    pid = emailed_person(db, settings, gmail)
    gmail.receive(db.person(pid)["gmail_thread_id"], "mailer-daemon@googlemail.com",
                  "Address not found", subject="Delivery Status Notification (Failure)")
    claude = FakeClaude()
    handler(settings, db, gmail, claude).check_all(FACTS, TEMPLATES)
    assert db.person(pid)["stage"] == "bounced" and claude.calls == []


def test_your_own_reply_takes_over(settings, db):
    gmail = FakeGmail()
    pid = emailed_person(db, settings, gmail)
    thread = db.person(pid)["gmail_thread_id"]
    # You write in the thread from Gmail (a message the program did not send).
    gmail.threads[thread].append(gmail.threads[thread][0].__class__(
        id="manual1", thread_id=thread, from_address=ME, from_name="Fox", subject="Re: x",
        message_id_header="<manual1@mail>", body="I'll call you tomorrow.", internal_ms=0))
    gmail.receive(thread, GUEST, "Great, talk then.")
    claude = FakeClaude()
    handler(settings, db, gmail, claude).check_all(FACTS, TEMPLATES)
    assert db.person(pid)["stage"] == "you_took_over"
    assert claude.calls == []  # the AI does not touch your conversation
    assert alerts(gmail)[0]["subject"].startswith("NEW MESSAGE")


def test_replies_are_handled_once(settings, db):
    gmail = FakeGmail()
    pid = emailed_person(db, settings, gmail)
    gmail.receive(db.person(pid)["gmail_thread_id"], GUEST, "No thanks.")
    claude = FakeClaude({"classifier": [classification("no")]})
    h = handler(settings, db, gmail, claude)
    h.check_all(FACTS, TEMPLATES)
    h.check_all(FACTS, TEMPLATES)  # second pass must not re-handle
    assert claude.calls == ["classifier"]


# ---------------------------------------------------------------------------
# Vetting visibility (added after the first live run)
# ---------------------------------------------------------------------------
class _Block:
    def __init__(self, type_, content=None):
        self.type = type_
        self.content = content


class _Err:
    type = "web_fetch_tool_result_error"
    error_code = "url_not_accessible"


class _Ok:
    type = "web_fetch_result"


def test_fetch_counting():
    from outreach.llm import Claude
    c = Claude.__new__(Claude)  # skip the API-key check; only the counter is tested
    c.last_fetch = {"opened": 0, "failed": 0, "errors": []}
    c._count_fetches([_Block("text"), _Block("web_fetch_tool_result", _Ok()),
                      _Block("web_fetch_tool_result", _Err())])
    assert c.last_fetch == {"opened": 1, "failed": 1, "errors": ["url_not_accessible"]}


def _verdict(**over):
    """A vetter answer in the current format, with sensible defaults."""
    v = dict(identity="likely", disqualified=False, disqualify_reason="", fit_score=45,
             reason="Relevant but little public speaking.", to_check=[], media_exposure="None found",
             alternative_speaker="", role="CEO", organisation="Kite", evidence=[], appearances=[],
             email="", email_source_url="", linkedin_url="", website_url="")
    v.update(over)
    return v


class _AllFoundSheet:
    rows = None

    def write_all_found(self, rows):
        _AllFoundSheet.rows = rows


def _one_person(db, name="Tara Example"):
    cid = db.upsert_campaign("Corporate", {"Niche": "Corporate"})
    _save_found(db, cid, {"name": name, "role": "CEO", "organisation": "Kite"},
                ["https://kite.example/about"])
    return db.one("SELECT id FROM people WHERE name = ?", (name,))["id"]


def test_vetter_records_pages_and_low_scores_stay_visible(settings, db):
    from outreach.sheet import ALL_FOUND_HEADERS
    from outreach.sync import push_all_found
    from outreach.vetting import vet_person

    pid = _one_person(db)
    claude = FakeClaude({"vetter": [_verdict(to_check=["Confirm he is still CEO"])]})
    claude.last_fetch = {"opened": 0, "failed": 2, "errors": ["url_not_accessible", "url_not_accessible"]}
    vet_person(db, claude, pid, 3)

    p = db.person(pid)
    assert p["stage"] == "vetted" and p["fit_score"] == 45
    assert p["verification"] == "unconfirmed"  # nothing could be opened
    assert "Pages opened: 0, failed: 2 (url_not_accessible)" in p["notes"]
    checks = json.loads(p["to_check_json"])
    assert checks[0] == "Confirm he is still CEO" and "LinkedIn not found" in checks[1]

    push_all_found(db, _AllFoundSheet())
    row = dict(zip(ALL_FOUND_HEADERS, _AllFoundSheet.rows[0]))
    assert row["Name"] == "Tara Example" and row["Fit score"] == 45 and row["Add to shortlist"] is False
    assert "Pages opened: 0" in row["Notes"] and "Confirm he is still CEO" in row["To check"]
    assert row["Verified"].startswith("Not confirmed") and row["LinkedIn"].startswith("Not found")


def test_unconfirmed_details_never_reject_only_a_different_person_does(settings, db):
    from outreach.vetting import vet_person

    keep = _one_person(db, "Nikhil Sample")
    drop = _one_person(db, "Omkar Sample")
    claude = FakeClaude({"vetter": [_verdict(identity="ambiguous", fit_score=85),
                                    _verdict(identity="different_person", fit_score=70)]})
    claude.last_fetch = {"opened": 0, "failed": 0, "errors": []}
    vet_person(db, claude, keep, 3)
    vet_person(db, claude, drop, 3)
    assert db.person(keep)["stage"] == "vetted" and db.person(keep)["fit_score"] == 85
    assert db.person(drop)["stage"] == "rejected"


def test_confirmed_needs_an_opened_page_and_evidence(settings, db):
    from outreach.vetting import verification_level, vet_person

    assert verification_level("confirmed", 2, 3) == "confirmed"
    assert verification_level("confirmed", 0, 0) == "unconfirmed"
    assert verification_level("likely", 1, 1) == "partly"

    pid = _one_person(db)
    db.update_person(pid, linkedin_url="https://www.linkedin.com/in/example-tara")
    claude = FakeClaude({"vetter": [_verdict(identity="confirmed", fit_score=80, linkedin_url="",
                                             media_exposure="Two podcasts",
                                             alternative_speaker="Co-founder and CTO",
                                             evidence=[{"claim": "CEO", "source_url": "https://kite.example/about"}])]})
    claude.last_fetch = {"opened": 1, "failed": 0, "errors": []}
    vet_person(db, claude, pid, 3)
    p = db.person(pid)
    assert p["verification"] == "confirmed"
    assert p["linkedin_url"] == "https://www.linkedin.com/in/example-tara"  # not wiped by an empty answer
    assert not any("LinkedIn" in x for x in json.loads(p["to_check_json"]))
    from outreach.sync import background
    assert "Could also send: Co-founder and CTO" in background(p) and "Media: Two podcasts" in background(p)


class _FakeGemini:
    def __init__(self, text, sources):
        self.result = SearchResult(text=text, sources=sources, supports=[])

    def search(self, *, purpose, prompt):
        return self.result


def test_profile_lookup_adds_pages_linkedin_and_website(db):
    from outreach.vetting import look_up_profile

    pid = _one_person(db, "Nikhil Sample")
    answer = json.dumps({
        "company_website": "https://www.prism.example", "personal_website": "",
        "linkedin_url": "https://in.linkedin.com/in/example-nikhil", "email": "", "email_page": "",
        "pages": [{"title": "Interview", "url": "https://example.com/interview"},
                  {"title": "bad", "url": "not a url"}]})
    gemini = _FakeGemini(answer, [SearchSource("https://news.example/prism"),
                                  SearchSource("https://in.linkedin.com/in/example-nikhil")])
    look_up_profile(db, gemini, pid)
    p = db.person(pid)
    urls = json.loads(p["source_urls_json"])
    assert urls[0] == "https://kite.example/about"  # pages already known stay first
    assert "https://news.example/prism" in urls and "https://www.prism.example" in urls
    assert "https://example.com/interview" in urls and "not a url" not in urls
    assert not any("linkedin.com" in u for u in urls)  # LinkedIn is linked, never opened
    assert p["linkedin_url"] == "https://in.linkedin.com/in/example-nikhil"
    assert p["website_url"] == "https://www.prism.example"


def test_profile_lookup_survives_a_bad_answer(db):
    from outreach.vetting import look_up_profile

    pid = _one_person(db)
    look_up_profile(db, _FakeGemini("no json here", []), pid)
    assert db.person(pid)["stage"] == "found"


class _TickSheet:
    """Fake Sheet returning fixed ticks."""

    def __init__(self, shortlist=None, approve=None):
        self._s, self._a = shortlist or {}, approve or {}

    def shortlist_ticks(self):
        return self._s

    def approvals(self):
        return self._a


def test_human_decides_who_is_emailed(settings, db):
    from outreach.sync import pull_approvals

    gmail = FakeGmail()
    low = add_person(db, stage="vetted", email="low@x.in", name="Low Score", key="low score")
    db.update_person(low, fit_score=30)
    rejected = add_person(db, stage="rejected", email="rej@x.in", name="Rejected", key="rejected")
    sender = Sender(settings, db, gmail)
    assert sender.next_due() is None  # nobody approved, nobody emailed

    # Tick "Add to shortlist" in All found: moved to Candidates, still not emailable.
    pull_approvals(db, _TickSheet(shortlist={low: True, rejected: False}))
    assert db.person(low)["stage"] == "shortlisted"
    assert db.person(rejected)["stage"] == "rejected"
    assert sender.next_due() is None

    # Tick Approve in Candidates: now it can be sent.
    pull_approvals(db, _TickSheet(approve={low: True}))
    person, kind = sender.next_due()
    assert person["id"] == low and kind == "first"

    # Untick before sending: back to shortlisted, not sent.
    pull_approvals(db, _TickSheet(approve={low: False}))
    assert sender.next_due() is None


# ---------------------------------------------------------------------------
# Review step: reasons and edited emails
# ---------------------------------------------------------------------------
class _RowsSheet:
    def __init__(self, rows):
        self.rows = rows

    def candidate_rows(self):
        return self.rows


def test_edited_preview_is_what_gets_sent(settings, db):
    from outreach.emailing import preview
    from outreach.sheet import PREVIEW_HEADER, REASON_HEADER
    from outreach.sync import pull_reviews

    gmail = FakeGmail()
    pid = add_person(db, stage="approved")
    original = preview(db.person(pid), FACTS, TEMPLATES)
    assert original.startswith("Subject: Invitation to speak on The India Hour")

    # Unchanged preview: nothing stored.
    assert pull_reviews(db, _RowsSheet([{"ID": str(pid), PREVIEW_HEADER: original,
                                        REASON_HEADER: "Great fit, writes on the Cholas"}]),
                        FACTS, TEMPLATES) == 0
    assert db.person(pid)["decision_reason"] == "Great fit, writes on the Cholas"
    assert db.person(pid)["custom_body"] is None

    edited = "Subject: A personal invitation\n\nDear Dr. Rao,\n\nI loved your talk.\n\nFox"
    assert pull_reviews(db, _RowsSheet([{"ID": str(pid), PREVIEW_HEADER: edited}]),
                        FACTS, TEMPLATES) == 1
    Sender(settings, db, gmail).send_first(db.person(pid), "first", FACTS, TEMPLATES)
    sent = gmail.sent_to(GUEST)[0]
    assert sent["subject"] == "A personal invitation"
    assert sent["body"] == "Dear Dr. Rao,\n\nI loved your talk.\n\nFox"


def test_old_database_is_upgraded(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE people (id INTEGER PRIMARY KEY, campaign_id INTEGER, name TEXT, "
                 "name_key TEXT, stage TEXT, updated_at TEXT)")
    conn.commit()
    conn.close()
    db = Database(path)
    cols = {r["name"] for r in db.all("PRAGMA table_info(people)")}
    assert {"decision_reason", "custom_subject", "custom_body", "verification", "to_check_json",
            "media_exposure", "alternative_speaker", "website_url"} <= cols


def test_warm_template_fills_every_field(db):
    from outreach.emailing import first_email, write_personal_parts
    from outreach.sheet import STARTER_TEMPLATES

    templates = {k: {"Key": k, "Subject": sub, "Body": body} for k, sub, body in STARTER_TEMPLATES}
    facts = dict(FACTS, sender_name="Fox", episode_length="60 to 90 minutes",
                 recording_mode="over a video call or in person in Delhi", signature="Fox")
    pid = _one_person(db, "Vikram Example")
    claude = FakeClaude({"writer": [dict(
        greeting_name="Mr. Example",
        personal_line="I recently came across your TV conversation around Kite's launch.",
        conversation_topic="about that journey and what it means for India's space sector",
        linkedin_message="Hello")]})
    write_personal_parts(db, claude, pid, facts)
    subject, body = first_email(db.person(pid), facts, templates)
    assert subject == "Would you join Asha on The India Hour?"
    assert "{" not in body and "Dear Mr. Example," in body
    assert "a conversation about that journey and what it means for India's space sector." in body
    assert body.rstrip().endswith("I won't write again.")


def test_niches_are_picked_by_code_or_name():
    from outreach.sheet import pick_briefs

    briefs = [{"Niche": "Corporate", "Code": "CORP"},
              {"Niche": "Defense, Space, Strategic tech and National Security", "Code": "DEF"},
              {"Niche": "Sports", "Code": ""}]
    assert [b["Code"] for b in pick_briefs(briefs, "corp")] == ["CORP"]
    assert [b["Code"] for b in pick_briefs(briefs, "CORP, def")] == ["CORP", "DEF"]
    assert pick_briefs(briefs, "sports")[0]["Niche"] == "Sports"  # full name still works
    with pytest.raises(RuntimeError, match="Known niches: CORP"):
        pick_briefs(briefs, "XYZ")


class _ReviewSheet:
    def __init__(self, rows):
        self.rows = rows

    def candidate_rows(self):
        return self.rows


def test_template_change_is_not_mistaken_for_your_edit(db):
    """An unedited old-style preview must not be saved as your edit, and old mistakes are undone."""
    from outreach.sheet import PREVIEW_HEADER, STARTER_TEMPLATES
    from outreach.sync import LEGACY_FIRST_BODY, LEGACY_FIRST_SUBJECT, _remember_preview, pull_reviews
    from outreach.emailing import preview, render, template_values

    new_templates = {k: {"Key": k, "Subject": a, "Body": b} for k, a, b in STARTER_TEMPLATES}
    pid = _one_person(db, "Vikram Example")
    db.update_person(pid, stage="approved", greeting_name="Mr. Example", personal_line="Old line.")
    p = db.person(pid)
    values = template_values(p, FACTS)
    old_cell = (f"Subject: {render(LEGACY_FIRST_SUBJECT, values)}\n\n"
                f"{render(LEGACY_FIRST_BODY, values)}")
    # What the earlier version did: stored the old preview as if you had edited it.
    db.update_person(pid, custom_subject=render(LEGACY_FIRST_SUBJECT, values),
                     custom_body=render(LEGACY_FIRST_BODY, values))

    edits = pull_reviews(db, _ReviewSheet([{"ID": str(pid), PREVIEW_HEADER: old_cell}]), FACTS, new_templates)
    p = db.person(pid)
    assert edits == 0 and not p["custom_body"]  # repaired, so the new style can be written

    # From now on, edits are judged against what was last shown.
    shown = _remember_preview(db, p, preview(p, FACTS, new_templates))
    assert pull_reviews(db, _ReviewSheet([{"ID": str(pid), PREVIEW_HEADER: shown}]),
                        FACTS, new_templates) == 0
    edited = shown.replace("Old line.", "A line I wrote myself.")
    assert pull_reviews(db, _ReviewSheet([{"ID": str(pid), PREVIEW_HEADER: edited}]),
                        FACTS, new_templates) == 1
    assert "A line I wrote myself." in db.person(pid)["custom_body"]


def test_refresh_never_uses_ai(settings, db):
    """`outreach refresh` rebuilds previews from the Fact sheet without any AI or search call."""
    from outreach.pipeline import Pipeline
    from outreach.sheet import PREVIEW_HEADER, STARTER_TEMPLATES

    class Sheet:
        written = None

        def shortlist_ticks(self): return {}
        def approvals(self): return {}
        def facts(self): return dict(FACTS, sender_name="Fox", signature="Fox")
        def templates(self): return {k: {"Key": k, "Subject": a, "Body": b} for k, a, b in STARTER_TEMPLATES}
        def candidate_rows(self): return []
        def write_candidates(self, rows): Sheet.written = rows
        def write_activity(self, rows): pass
        def write_all_found(self, rows): pass

    pid = _one_person(db, "Vikram Example")
    db.update_person(pid, stage="approved", greeting_name="Mr. Example", personal_line="A line.")
    pipe = Pipeline.__new__(Pipeline)
    pipe.s, pipe.db = settings, db
    pipe._claude = pipe._gemini = pipe._gmail = None
    pipe._sheet = Sheet()

    class Boom:
        def __getattr__(self, name):
            raise AssertionError("AI was called")
    pipe._claude = pipe._gemini = Boom()  # any use of AI or search fails the test

    pipe.sync(use_ai=False)
    preview = Sheet.written[0][9]
    assert "My name is Fox" in preview and "A line." in preview


def test_shortlist_keeps_five_strongest_one_per_company(settings, db):
    from outreach.sync import shortlist

    cid = db.upsert_campaign("Corporate", {"Niche": "Corporate"})
    people = [  # name, organisation, fit, verification
        ("Vikram Example", "Kite Aerospace", 88, "confirmed"),
        ("Tara Example", "Kite Aerospace Pvt. Ltd.", 85, "unconfirmed"),
        ("Dev Placeholder", "Lantern Imaging", 80, "confirmed"),
        ("Leela Placeholder", "Ember Rockets", 80, "partly"),
        ("Kabir Sample", "Compass Orbit", 80, "unconfirmed"),
        ("Nikhil Sample", "Prism Satellites", 78, "partly"),
        ("Mohan Testwala", "Loom House", 78, "confirmed"),
        ("Ira Testwala", "Parcel Post Co", 77, "partly"),
        ("Low Score", "Somewhere", 70, "confirmed"),
    ]
    for name, org, fit, ver in people:
        _save_found(db, cid, {"name": name, "role": "CEO", "organisation": org}, [])
        pid = db.one("SELECT id FROM people WHERE name = ?", (name,))["id"]
        db.update_person(pid, stage="vetted", fit_score=fit, verification=ver)
    settings.shortlist_size, settings.min_fit_score = 5, 75
    shortlist(db, settings)
    chosen = [r["name"] for r in db.all("SELECT name FROM people WHERE stage = 'shortlisted' ORDER BY id")]
    assert chosen == ["Vikram Example", "Dev Placeholder", "Leela Placeholder", "Nikhil Sample",
                      "Mohan Testwala"]
    # A second run adds nobody: the niche is full, and nobody is removed.
    shortlist(db, settings)
    assert db.one("SELECT COUNT(*) AS n FROM people WHERE stage = 'shortlisted'")["n"] == 5


def test_company_site_confirms_a_person(db, monkeypatch):
    from outreach import confirming, vetting

    site = {
        "https://www.prism.example/": '<html><a href="/about-us">About us</a> <a href="/careers">Jobs</a>'
                                     '<a href="https://twitter.com/x">Team on X</a></html>',
        "https://www.prism.example/about-us": "<html><script>var x=1;</script><h2>Leadership</h2>"
                                             "<p>Nikhil Sample</p><p>Founder &amp; CEO</p>"
                                             "<p>Write to nikhil@prism.example</p></html>",
    }

    class Resp:
        def __init__(self, text):
            self.text, self.status_code, self.headers = text, 200, {"Content-Type": "text/html"}

    fetched = []

    def fake_get(url, **_kw):
        fetched.append(url)
        if url in site:
            return Resp(site[url])
        raise confirming.requests.RequestException("not found")

    monkeypatch.setattr(confirming.requests, "get", fake_get)
    monkeypatch.setattr(vetting.requests, "get", fake_get)

    pid = _one_person(db, "Nikhil Sample")
    db.update_person(pid, stage="vetted", fit_score=78, verification="partly",
                     website_url="https://www.prism.example/",
                     to_check_json=["Confirm he is Founder and CEO", "Check the podcast episode"])
    claude = FakeClaude({"confirm": [dict(confirmed=True, role="Founder & CEO",
                                          claim="Listed as Founder & CEO under Leadership",
                                          source_url="https://www.prism.example/about-us",
                                          email="nikhil@prism.example", resolved=[0])]})
    assert confirming.confirm_on_company_site(db, claude, pid)
    p = db.person(pid)
    assert p["verification"] == "confirmed" and p["role"] == "Founder & CEO"
    assert json.loads(p["to_check_json"]) == ["Check the podcast episode"]
    assert json.loads(p["evidence_json"])[0]["source_url"].endswith("/about-us")
    assert p["email"] == "nikhil@prism.example" and p["email_verified"] == 1
    assert "https://twitter.com/x" not in fetched  # other sites are never followed


def test_company_site_without_the_name_uses_no_ai(db, monkeypatch):
    from outreach import confirming

    class Resp:
        text, status_code, headers = "<html><a href='/team'>Team</a> Someone Else</html>", 200, {}

    monkeypatch.setattr(confirming.requests, "get", lambda url, **kw: Resp())
    pid = _one_person(db, "Kabir Sample")
    db.update_person(pid, website_url="https://compass.example/", verification="unconfirmed")
    assert not confirming.confirm_on_company_site(db, FakeClaude({}), pid)  # FakeClaude({}) fails if called
    p = db.person(pid)
    assert p["verification"] == "unconfirmed" and "Name not found" in p["notes"]
