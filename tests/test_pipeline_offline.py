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

GUEST = "guest@iit.ac.in"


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
    page = "Contact: rao [at] iitm [dot] ac [dot] in or a.rao(at)gmail.com"
    text = normalise_page_text(page)
    assert "rao@iitm.ac.in" in text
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
    gmail.receive(db.person(pid)["gmail_thread_id"], GUEST, "Please write to my colleague Dr. Sen, sen@iisc.ac.in")
    claude = FakeClaude({"classifier": [classification("referral", referral_name="Dr. Sen",
                                                       referral_email="sen@iisc.ac.in")]})
    handler(settings, db, gmail, claude).check_all(FACTS, TEMPLATES)
    new = db.one("SELECT * FROM people WHERE email = 'sen@iisc.ac.in'")
    assert new["stage"] == "shortlisted" and new["referred_by"] == pid

    sender = Sender(settings, db, gmail)
    assert sender.next_due() is None  # not emailed until you approve
    db.update_person(new["id"], stage="approved")
    person, kind = sender.next_due()
    assert kind == "referral_first"
    sender.send_first(person, kind, FACTS, TEMPLATES)
    assert "Dr. A. Rao suggested you" in gmail.sent_to("sen@iisc.ac.in")[0]["body"]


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
             alternative_speaker="", role="CEO", organisation="Skyroot", evidence=[], appearances=[],
             email="", email_source_url="", linkedin_url="", website_url="")
    v.update(over)
    return v


class _AllFoundSheet:
    rows = None

    def write_all_found(self, rows):
        _AllFoundSheet.rows = rows


def _one_person(db, name="Pawan Kumar"):
    cid = db.upsert_campaign("Corporate", {"Niche": "Corporate"})
    _save_found(db, cid, {"name": name, "role": "CEO", "organisation": "Skyroot"},
                ["https://skyroot.in/about"])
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
    assert row["Name"] == "Pawan Kumar" and row["Score (guide only)"] == 45 and row["His pick"] == ""
    assert "Pages opened: 0" in row["Notes"] and "Confirm he is still CEO" in row["To check"]
    assert row["Verified"].startswith("Not confirmed") and row["LinkedIn"].startswith("Not found")


def test_unconfirmed_details_never_reject_only_a_different_person_does(settings, db):
    from outreach.vetting import vet_person

    keep = _one_person(db, "Awais Ahmed")
    drop = _one_person(db, "Uttaran Nayak")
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
    db.update_person(pid, linkedin_url="https://www.linkedin.com/in/pawan")
    claude = FakeClaude({"vetter": [_verdict(identity="confirmed", fit_score=80, linkedin_url="",
                                             media_exposure="Two podcasts",
                                             alternative_speaker="Co-founder and CTO",
                                             evidence=[{"claim": "CEO", "source_url": "https://skyroot.in/about"}])]})
    claude.last_fetch = {"opened": 1, "failed": 0, "errors": []}
    vet_person(db, claude, pid, 3)
    p = db.person(pid)
    assert p["verification"] == "confirmed"
    assert p["linkedin_url"] == "https://www.linkedin.com/in/pawan"  # not wiped by an empty answer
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

    pid = _one_person(db, "Awais Ahmed")
    answer = json.dumps({
        "company_website": "https://www.pixxel.space", "personal_website": "",
        "linkedin_url": "https://in.linkedin.com/in/awais-ahmed", "email": "", "email_page": "",
        "pages": [{"title": "Interview", "url": "https://example.com/interview"},
                  {"title": "bad", "url": "not a url"}]})
    gemini = _FakeGemini(answer, [SearchSource("https://news.example/pixxel"),
                                  SearchSource("https://in.linkedin.com/in/awais-ahmed")])
    look_up_profile(db, gemini, pid)
    p = db.person(pid)
    urls = json.loads(p["source_urls_json"])
    assert urls[0] == "https://skyroot.in/about"  # pages already known stay first
    assert "https://news.example/pixxel" in urls and "https://www.pixxel.space" in urls
    assert "https://example.com/interview" in urls and "not a url" not in urls
    assert not any("linkedin.com" in u for u in urls)  # LinkedIn is linked, never opened
    assert p["linkedin_url"] == "https://in.linkedin.com/in/awais-ahmed"
    assert p["website_url"] == "https://www.pixxel.space"


def test_profile_lookup_survives_a_bad_answer(db):
    from outreach.vetting import look_up_profile

    pid = _one_person(db)
    look_up_profile(db, _FakeGemini("no json here", []), pid)
    assert db.person(pid)["stage"] == "found"


class _TickSheet:
    """Fake Sheet returning fixed ticks."""

    def __init__(self, picks=None, approve=None, old_ticks=None):
        self._p, self._a, self._old = picks or {}, approve or {}, old_ticks or {}

    def shortlist_ticks(self):
        return self._old

    def picks(self):
        return self._p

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

    # Picked in All found: moved to Candidates whatever the score, still not emailable.
    pull_approvals(db, _TickSheet(picks={low: ("yes", "great story"), rejected: ("", "")}))
    assert db.person(low)["pick_reason"] == "great story"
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

    # Clearing the pick takes them out again, even if approved.
    pull_approvals(db, _TickSheet(approve={low: True}))
    pull_approvals(db, _TickSheet(picks={low: ("", "")}, approve={low: True}))
    assert db.person(low)["stage"] == "vetted" and sender.next_due() is None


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
    pid = _one_person(db, "Bharath Daka")
    claude = FakeClaude({"writer": [dict(
        greeting_name="Mr. Daka",
        personal_line="I recently came across your NDTV conversation around Skyroot's launch.",
        conversation_topic="about that journey and what it means for India's space sector",
        linkedin_message="Hello")]})
    write_personal_parts(db, claude, pid, facts)
    subject, body = first_email(db.person(pid), facts, templates)
    assert subject == "Would you join Asha on The India Hour?"
    assert "{" not in body and "Dear Mr. Daka," in body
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
    pid = _one_person(db, "Bharath Daka")
    db.update_person(pid, stage="approved", greeting_name="Mr. Daka", personal_line="Old line.")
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
        def picks(self): return {}
        def approvals(self): return {}
        def facts(self): return dict(FACTS, sender_name="Fox", signature="Fox")
        def templates(self): return {k: {"Key": k, "Subject": a, "Body": b} for k, a, b in STARTER_TEMPLATES}
        def candidate_rows(self): return []
        def write_candidates(self, rows): Sheet.written = rows
        def write_activity(self, rows): pass
        def write_all_found(self, rows): pass

    pid = _one_person(db, "Bharath Daka")
    db.update_person(pid, stage="approved", greeting_name="Mr. Daka", personal_line="A line.")
    pipe = Pipeline.__new__(Pipeline)
    pipe.s, pipe.db = settings, db
    pipe._claude = pipe._gemini = pipe._gmail = None
    pipe._sheet = Sheet()
    db.set_kv("old_ticks_imported", "1")  # not an upgrade from an older version

    class Boom:
        def __getattr__(self, name):
            raise AssertionError("AI was called")
    pipe._claude = pipe._gemini = Boom()  # any use of AI or search fails the test

    pipe.sync(use_ai=False)
    preview = Sheet.written[0][9]
    assert "My name is Fox" in preview and "A line." in preview


def _vetted(db, name, org, fit, **fields):
    cid = db.upsert_campaign("Corporate", {"Niche": "Corporate", "Code": "CORP"})
    _save_found(db, cid, {"name": name, "role": "CEO", "organisation": org}, [])
    pid = db.one("SELECT id FROM people WHERE name = ?", (name,))["id"]
    db.update_person(pid, **{"stage": "vetted", "fit_score": fit, "reason": f"Runs {org}.", **fields})
    return pid


def test_old_ticks_become_picks_only_when_made_by_hand(db):
    """The old program ticked its own top 15; only the other ticks show the host's taste."""
    from outreach.sync import pull_approvals

    auto = [_vetted(db, f"Auto {chr(97 + i)}", f"Org {i}", 90 - i, stage="shortlisted") for i in range(15)]
    db.update_person(auto[0], stage="approved")                              # an accidental Approve
    db.update_person(auto[1], stage="emailed", gmail_thread_id="t1")         # already contacted
    synced = _vetted(db, "By Hand", "HeliTaxii", 55, stage="shortlisted")    # ticked and synced
    waiting = _vetted(db, "Just Ticked", "Niqo", 72)                         # ticked, not synced yet
    skipped = _vetted(db, "Not Ticked", "Chumbak", 72)

    ticks = {i: True for i in auto + [synced, waiting]} | {skipped: False}
    sheet = _TickSheet(old_ticks=ticks, approve={auto[0]: True})
    pull_approvals(db, sheet)
    pull_approvals(db, sheet)  # a second sync changes nothing

    assert [db.person(i)["pick"] for i in (synced, waiting)] == ["yes", "yes"]
    assert db.person(waiting)["stage"] == "shortlisted"
    assert db.person(auto[0])["stage"] == "vetted" and not db.person(auto[0])["pick"]
    assert db.person(auto[1])["stage"] == "emailed"
    assert db.person(skipped)["stage"] == "vetted" and not db.person(skipped)["pick"]


def test_picks_are_read_from_the_sheet_and_blank_is_undecided():
    from outreach.sheet import ALL_FOUND_HEADERS, read_picks

    def row(pid, pick, why=""):
        return [str(pid), "Corporate", "Name", pick, why]
    assert read_picks([ALL_FOUND_HEADERS, row(1, "Yes", "robotics"), row(2, "No"), row(3, ""), ["4"]]) == {
        1: ("yes", "robotics"), 2: ("no", ""), 3: ("", ""), 4: ("", "")}
    assert read_picks([["ID", "Name", "Add to shortlist"], ["1", "Name", "TRUE"]]) == {}  # old layout


def test_taste_uses_picks_and_never_treats_blank_as_no(db):
    from outreach.taste import taste_text

    yes = _vetted(db, "Govind Nair", "HeliTaxii", 55, stage="shortlisted", pick="yes", pick_reason="very innovative")
    _vetted(db, "Undecided Person", "Chumbak", 72)
    rows = [{"Niche code (empty = all)": "corp", "What he looks for": "Deep tech"},
            {"Niche code (empty = all)": "", "What he looks for": "A good story"},
            {"Niche code (empty = all)": "GEO", "What he looks for": "Diplomats"}]
    text = taste_text(db, rows, {"Niche": "Corporate", "Code": "CORP"}, db.person(yes)["campaign_id"])
    assert "Deep tech" in text and "A good story" in text and "Diplomats" not in text
    assert "Govind Nair" in text and "very innovative" in text
    assert "Undecided Person" not in text and "turned down" not in text


def test_rescore_touches_only_undecided_people(db):
    from outreach.taste import rescore

    picked = _vetted(db, "Picked", "HeliTaxii", 55, stage="shortlisted", pick="yes")
    refused = _vetted(db, "Refused", "Paywint", 35, pick="no")
    waiting = _vetted(db, "Waiting", "Pixxel", 60)
    claude = FakeClaude({"rescore": [{"scores": [{"id": waiting, "score": 91}, {"id": picked, "score": 1},
                                                 {"id": 999, "score": 50}]}]})
    assert rescore(db, claude, db.person(waiting)["campaign_id"], "taste") == 1
    assert [db.person(i)["fit_score"] for i in (picked, refused, waiting)] == [55, 35, 91]


def test_companies_without_a_name_get_a_founder_search(db):
    from outreach.finding import find_people

    cid = db.upsert_campaign("Corporate", {"Niche": "Corporate"})
    db.execute("UPDATE campaigns SET profile_json = '{}', queries_json = ? WHERE id = ?",
               (json.dumps(["Bengaluru robotics startups"]), cid))

    class Gemini:
        prompts = []

        def search(self, *, purpose, prompt):
            self.prompts.append(prompt)
            people = ([{"name": "", "organisation": "Niqo Robotics Pvt Ltd"}, {"name": "", "organisation": "Skyroot"},
                       {"name": "Naga Bharath Daka", "organisation": "Skyroot"}] if len(self.prompts) == 1
                      else [{"name": "Jaisimha Rao", "organisation": "Niqo Robotics"}])
            return SearchResult(text=json.dumps(people))

    gemini = Gemini()
    assert find_people(db, gemini, cid, company_lookups=20) == 2
    assert len(gemini.prompts) == 2 and "Niqo Robotics" in gemini.prompts[1]  # Skyroot's founder was known


def test_find_lists_everyone_and_shortlists_nobody(settings, db):
    """A whole `find` run: the taste reaches the planner and vetter, and only the host shortlists."""
    from outreach.pipeline import Pipeline
    from outreach.sheet import ALL_FOUND_HEADERS

    class Sheet(_TickSheet):
        found = candidates = None
        def niche_briefs(self, keys): return [{"Niche": "Corporate", "Code": "CORP"}]
        def taste(self): return [{"Niche code (empty = all)": "", "What he looks for": "Robotics"}]
        def facts(self): return FACTS
        def templates(self): return TEMPLATES
        def candidate_rows(self): return []
        def write_candidates(self, rows): self.candidates = rows
        def write_activity(self, rows): pass
        def write_all_found(self, rows): self.found = rows

    class Claude(FakeClaude):
        prompts, last_fetch = {}, {"opened": 0, "failed": 0, "errors": []}
        def json(self, *, purpose, prompt, **kw):
            self.prompts[purpose] = prompt
            return super().json(purpose=purpose)

    class Gemini:
        def search(self, *, purpose, prompt):
            people = [{"name": "Jaisimha Rao", "role": "CEO", "organisation": "Niqo Robotics"}]
            return SearchResult(text=json.dumps(people if purpose == "finder" else {}))

    pipe = Pipeline.__new__(Pipeline)
    pipe.s, pipe.db, pipe._gmail, pipe._sheet, pipe._gemini = settings, db, None, Sheet(), Gemini()
    pipe._claude = Claude({"planner": [{"profile": {}, "queries": ["robotics founders"]}],
                           "vetter": [_verdict(fit_score=99, city="Bengaluru", episode_idea="Robots that weed farms.")]})
    pipe.find(niche="CORP")

    assert "Robotics" in Claude.prompts["planner"] and "Robotics" in Claude.prompts["vetter"]
    row = dict(zip(ALL_FOUND_HEADERS, pipe._sheet.found[0]))
    assert row["Name"] == "Jaisimha Rao" and row["His pick"] == "" and row["City"] == "Bengaluru"
    assert row["Episode idea"] == "Robots that weed farms." and len(pipe._sheet.found[0]) == len(ALL_FOUND_HEADERS)
    assert pipe._sheet.candidates == []  # even a score of 99 is not shortlisted by the program


def test_old_config_settings_are_ignored(tmp_path):
    from outreach.config import load_settings

    (tmp_path / "config.yaml").write_text("shortlist_size: 5\nmin_fit_score: 75\nqueries_per_niche: 15\n")
    assert load_settings(tmp_path).searches_per_niche == 30


def test_company_site_confirms_a_person(db, monkeypatch):
    from outreach import confirming, vetting

    site = {
        "https://www.pixxel.space/": '<html><a href="/about-us">About us</a> <a href="/careers">Jobs</a>'
                                     '<a href="https://twitter.com/x">Team on X</a></html>',
        "https://www.pixxel.space/about-us": "<html><script>var x=1;</script><h2>Leadership</h2>"
                                             "<p>Awais Ahmed</p><p>Founder &amp; CEO</p>"
                                             "<p>Write to awais@pixxel.space</p></html>",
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

    pid = _one_person(db, "Awais Ahmed")
    db.update_person(pid, stage="vetted", fit_score=78, verification="partly",
                     website_url="https://www.pixxel.space/",
                     to_check_json=["Confirm he is Founder and CEO", "Check the podcast episode"])
    claude = FakeClaude({"confirm": [dict(confirmed=True, role="Founder & CEO",
                                          claim="Listed as Founder & CEO under Leadership",
                                          source_url="https://www.pixxel.space/about-us",
                                          email="awais@pixxel.space", resolved=[0])]})
    assert confirming.confirm_on_company_site(db, claude, pid)
    p = db.person(pid)
    assert p["verification"] == "confirmed" and p["role"] == "Founder & CEO"
    assert json.loads(p["to_check_json"]) == ["Check the podcast episode"]
    assert json.loads(p["evidence_json"])[0]["source_url"].endswith("/about-us")
    assert p["email"] == "awais@pixxel.space" and p["email_verified"] == 1
    assert "https://twitter.com/x" not in fetched  # other sites are never followed


def test_company_site_without_the_name_uses_no_ai(db, monkeypatch):
    from outreach import confirming

    class Resp:
        text, status_code, headers = "<html><a href='/team'>Team</a> Someone Else</html>", 200, {}

    monkeypatch.setattr(confirming.requests, "get", lambda url, **kw: Resp())
    pid = _one_person(db, "Rahul Rawat")
    db.update_person(pid, website_url="https://digantara.co.in/", verification="unconfirmed")
    assert not confirming.confirm_on_company_site(db, FakeClaude({}), pid)  # FakeClaude({}) fails if called
    p = db.person(pid)
    assert p["verification"] == "unconfirmed" and "Name not found" in p["notes"]
