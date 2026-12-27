"""
Offline tests for finding and proving people. The web, Claude and the Sheets are stand-ins, but
the page reading, the checks and the commands are the real ones.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date
from types import SimpleNamespace as NS

import pytest
import requests

from guestfinder import cli
from guestfinder.ai import AI, AIError, Result, StopRun
from guestfinder.pages import Page, Reader, may_open, read_html, same_article
from guestfinder.research import Candidate, Person, Researcher, unique
from guestfinder.runlog import LOG_FOLDER, RunLog, send_leftovers
from guestfinder.sheet import BRIEF_FIELDS, BRIEF_TAB, LOG_TAB, MAP_TAB, OLD_TOPIC_FIELDS, RECORD_TAB, ShortlistSheet, TopicSheet
from guestfinder.topics import find_topics
from tests.test_guestfinder import SHEET_ID, FakeSheets, listed

TODAY = date(2026, 12, 27)
TOPIC = {"topic": "Bomb disposal experts", "covers": "People who defused bombs", "niche": "Defence"}
FILLER = "The town has a market and a river that people walk along in the evening after work. " * 5

WHO_1 = "Major Arun Desai is a retired Army bomb disposal officer from Pune."
STORY_1 = "Desai spent nine hours in 1993 digging 12 kg of explosive out of a scooter bomb."
WHO_2 = "Arun Desai, who led a bomb disposal unit for 21 years, now trains police squads."


def article(*sentences, published="2026-05-04", filler=FILLER):
    return (f'<html><head><title>News</title><meta property="article:published_time" '
            f'content="{published}T10:00"></head><body><script>var x = 1;</script>'
            f'<p>{filler}</p><p>{" ".join(sentences)}</p></body></html>')


WEB = {
    "https://paper-one.example/desai": article(WHO_1, STORY_1),
    "https://www.paper-two.example/a": article(
        WHO_2, filler="Rain fell on the parade ground while the band waited for the guests. " * 6),
}


class FakeWeb:
    """Answers like requests.get, from a dict of pages. A number stands for an error code."""

    def __init__(self, pages, robots=()):
        self.pages, self.robots, self.asked = pages, dict(robots), []

    def __call__(self, url, **_):
        self.asked.append(url)
        body = self.robots.get(url, 404) if url.endswith("/robots.txt") else self.pages.get(url, 404)
        if isinstance(body, Exception):
            raise body
        code, body = (body, "") if isinstance(body, int) else (200, body)
        return Reply(code, body)


class Reply:
    def __init__(self, status_code, text):
        self.status_code, self.text = status_code, text
        self.headers = {"Content-Type": "text/html; charset=utf-8"}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def iter_content(self, _size):
        yield self.text.encode()


class FakeAI:
    """Gives the prepared answer for each step, and remembers what it was asked."""

    def __init__(self, found=(), **answers):
        self.found, self.rupees, self.searches = [Result(u, "News") for u in found], 1.0, 0
        self.asked, self.queries, self.spent = [], [], Counter({"web searches": 0.5})
        self.engine, self.keeps_results = "Claude's web search", True
        self.answers = {"plan": {"searches": ["bomb disposal officers"]},
                        "read page": lambda prompt: {"people": [
                            dict(name="Arun Desai", role="bomb disposal officer", story="scooter bomb",
                                 quote=STORY_1),
                            dict(name="Made Up", role="hero", story="x", quote="Not on the page at all.")],
                            "leads": []},
                        "check": {"yes": True},
                        "choose people": {"numbers": [1, 2, 9]},
                        "rank people": {"numbers": [2, 1]},
                        "write row": dict(who=["A retired Army bomb disposal officer."],
                                          episode=["He spent nine hours on a scooter bomb in 1993."],
                                          real_story=True, in_topic=True, fits=True, reason=""),
                        "verify row": {"statements": [dict(sentence=1, statement="Fine.", supported=True, main=True)]},
                        "profile": dict(angles=[], interviews=[], contact=[], problems=[]),
                        **{k.replace("_", " "): v for k, v in answers.items()}}

    def ask(self, step, system, prompt, schema, effort="medium"):
        self.asked.append((step, prompt))
        answer = self.answers[step]
        return answer(prompt) if callable(answer) else answer

    def search(self, query, links=False):
        self.queries.append(query)
        return self.found


def evidence(prompt, **changes):
    """What an honest check would answer, whatever order the pages came in."""
    def on(text):
        for number, page in re.findall(r"Page (\d+) (.*?)(?=\n\nPage \d+ |\Z)", prompt, flags=re.S):
            if text in page:
                return [dict(page=int(number), quote=text)]
        return []
    return {"same_person": [1, 2, 3, 4], "who": on(WHO_1) + on(WHO_2), "story": on(STORY_1),
            "now": on(WHO_2), "service": on(WHO_2), "problems": [], "rules": [], **changes}


def researcher(ai, web=WEB):
    return Researcher(ai, Reader(get=FakeWeb(web)), {"Audience": "600k"}, say=lambda _: None, today=TODAY)


def check(ai, web=WEB):
    first = next(iter(web))
    return researcher(ai, web).check(Candidate("Arun Desai", "officer", "bomb", [first]), TOPIC)


# --- the checks -----------------------------------------------------------------------------
def test_a_person_with_two_sources_and_a_story_is_proven():
    person = check(FakeAI(found=WEB, check_person=evidence))
    assert person.failed == ""
    assert [url for _, url in person.proof] == list(WEB) + ["https://paper-one.example/desai"]
    assert person.check_first == ["The story rests on one site (paper-one.example)."]


@pytest.mark.parametrize("changes, reason", [
    (dict(who=[dict(page=1, quote="Desai is the most decorated officer in India.")]), "no page clearly"),
    (dict(story=[dict(page=1, quote="He defused 5,000 bombs with his bare hands.")]), "no specific story"),
    (dict(same_person=[1]), "no second"),
    (dict(problems=[dict(kind="died", text="He died in 2024.", page=1, quote=WHO_1)]), "died"),
])
def test_claims_that_are_not_on_the_page_do_not_count(changes, reason):
    person = check(FakeAI(found=WEB, check_person=lambda p: evidence(p, **changes)))
    assert reason in person.failed and person.proof == []


def test_a_reprint_is_not_a_second_source():
    page = article(WHO_1, STORY_1)
    web = {"https://one.example/a": page, "https://two.example/b": page}
    both = [dict(page=n, quote=WHO_1) for n in (1, 2)]
    assert "no second" in check(FakeAI(found=web, check_person=lambda p: evidence(p, who=both)), web).failed


def test_one_page_is_never_enough():
    web = {"https://one.example/a": WEB["https://paper-one.example/desai"], "https://two.example/b": 403}
    ai = FakeAI(found=web)
    assert "only one page" in check(ai, web).failed
    assert not ai.asked


def test_old_pages_and_problems_are_shown_under_check_first():
    problem = dict(kind="allegation", text="He says he was denied a medal.", page=1, quote=STORY_1)
    guess = dict(kind="allegation", text="He was sued.", page=1, quote="He was sued by his former unit.")
    web = {"https://one.example/a": article(WHO_1, STORY_1, published="2019-01-01"),
           "https://two.example/b": article(WHO_2, published="2019-03-01", filler="Quiet day. " * 40)}
    person = check(FakeAI(found=web, check_person=lambda p: evidence(p, problems=[problem, guess])), web)
    assert person.failed == ""
    assert person.check_first == [
        "He says he was denied a medal.", "Possible, not confirmed: He was sued.",
        "The story rests on one site (one.example).",
        "Confirm what they do now: the newest page about it is from March 2019."]


def test_a_row_with_a_wrong_number_is_corrected_or_dropped():
    good = dict(who=["An officer."], episode=["Nine hours on a bomb."], real_story=True,
                in_topic=True, fits=True, reason="")
    bad = dict(good, episode=["He removed 15 kg of explosive."])
    rows = [bad, good]
    ai = FakeAI(found=WEB, check_person=evidence, write_row=lambda _: rows.pop(0))
    assert check(ai).episode == good["episode"][0]
    assert "The number 15 is not in the quotes" in [p for step, p in ai.asked if step == "write row"][1]
    assert "15" in check(FakeAI(found=WEB, check_person=evidence, write_row=bad)).failed


def test_a_plain_career_is_not_a_story():
    row = dict(who=["An officer."], episode=[""], real_story=False, in_topic=True,
               fits=True, reason="Only a job title.")
    assert check(FakeAI(found=WEB, check_person=evidence, write_row=row)).failed == "Only a job title."


def test_rules_decide_and_need_proof():
    def judge(*rules):
        ai = FakeAI(found=WEB, check_person=lambda p: evidence(p, rules=[
            dict(rule=n, verdict=v, page=1, quote=q) for n, v, q in rules]))
        topic = TOPIC | {"must": ["Retired", "Has given talks"], "never": ["Politicians"]}
        person = researcher(ai).check(Candidate("Arun Desai", urls=[next(iter(WEB))]), topic)
        assert "2. Must be true: Has given talks\n3. Never include: Politicians" in ai.asked[0][1]
        return person
    assert judge((1, "broken", STORY_1)).failed == "breaks a rule: Retired"
    assert judge((3, "broken", STORY_1)).failed == "breaks a rule: never include: Politicians"
    # A verdict without a real quote counts for nothing, for or against.
    person = judge((1, "ok", "He retired long ago, they say."), (2, "not_relevant", ""),
                   (3, "broken", "He stood for parliament in 2019."))
    assert person.failed == "" and "Not confirmed: Retired" in person.check_first
    assert not any("talks" in c or "Politicians" in c for c in person.check_first)


@pytest.mark.parametrize("sentence, main, failed", [(3, False, False), (3, True, True), (1, False, True)])
def test_only_a_wrong_side_detail_can_be_cut(sentence, main, failed):
    detail = "He is on the Drone Task Force."
    row = dict(who=["A retired officer."], episode=["He defused a scooter bomb.", detail], real_story=True,
               in_topic=True, fits=True, reason="")

    def verify(prompt):
        wrong = [dict(sentence=sentence, statement=detail, supported=False, main=main)]
        return {"statements": wrong if detail in prompt else []}
    person = check(FakeAI(found=WEB, check_person=evidence, verify_row=verify,
                          write_row=lambda _: json.loads(json.dumps(row))))
    assert bool(person.failed) == failed
    if not failed:
        assert person.episode == "He defused a scooter bomb."


def test_a_founder_is_not_an_investor():
    row = dict(who=["A founder."], episode=[""], real_story=True, in_topic=False,
               fits=True, reason="Only a founder.")
    ai = FakeAI(found=WEB, check_person=evidence, write_row=row)
    assert check(ai).failed == "not the kind of person in this topic: Only a founder."
    assert "What it covers: People who defused bombs" in [p for step, p in ai.asked if step == "write row"][0]


def test_problems_name_the_site_instead_of_a_page_number():
    problem = dict(kind="conflict", text="Page 1 says 1993, page 9 says 1994.", page=1, quote=STORY_1)
    person = check(FakeAI(found=WEB, check_person=lambda p: evidence(p, problems=[problem])))
    assert "paper-one.example says 1993, page 9 says 1994." in person.check_first


def test_pages_with_only_the_surname_do_not_crowd_out_the_right_ones():
    others = {f"https://other{n}.example/a": article(f"Priya Desai opened shop {n} in the town.")
              for n in range(6)}
    web = {"https://paper-one.example/desai": WEB["https://paper-one.example/desai"], **others,
           "https://www.paper-two.example/a": WEB["https://www.paper-two.example/a"]}
    assert check(FakeAI(found=web, check_person=evidence), web).failed == ""


# --- finding people ---------------------------------------------------------------------------
def test_people_invented_by_the_ai_never_get_checked():
    ai = FakeAI(found=WEB, check_person=evidence)
    proven, failed = researcher(ai).find_best(TOPIC, want=3, rounds=2, check=3, skip=set())
    assert [p.name for p in proven] == ["Arun Desai"] and failed == []
    assert "Made Up" not in str([p for step, p in ai.asked if step == "choose people"])


def test_people_already_in_the_sheet_are_skipped():
    ai = FakeAI(found=WEB, check_person=evidence)
    assert researcher(ai).find_best(TOPIC, want=3, rounds=1, check=3, skip={"arundesai"}) == ([], [])


def test_profile_keeps_only_what_is_printed_on_a_page():
    site = "https://desai.example/contact"
    line = "Arun Desai can be reached for talks at office@desai.example during the week."
    web = {**WEB, site: article(line)}
    ai = FakeAI(check_person=evidence, profile=lambda p: dict(
        angles=[dict(text="Trains police squads.", page=2, quote=WHO_2),
                dict(text="Climbed Everest.", page=2, quote="He climbed Everest twice in winter.")],
        interviews=[dict(page=1, what="Newspaper interview"), dict(page=99, what="Nothing")],
        contact=[dict(how="office@desai.example", page=3, quote=line),
                 dict(how="arun@desai.example", page=3, quote=line),
                 dict(how="Phone 98765 43210", page=3, quote=line)], problems=[]))
    ai.found = [Result(u, "News") for u in web] + [
        Result("https://www.youtube.com/watch?v=1", "Arun Desai on defusing bombs"),
        Result("https://www.youtube.com/watch?v=2", "Someone else"),
        Result("https://in.linkedin.com/in/desai", "Arun Desai - Pune")]
    work = researcher(ai, web)
    person = work.profile(work.check(Candidate("Arun Desai", "officer", "bomb", [next(iter(web))]), TOPIC))
    assert person.angles == ["Trains police squads."]
    assert person.interviews == ["Newspaper interview: https://paper-one.example/desai",
                                 "Video, not watched: Arun Desai on defusing bombs: "
                                 "https://www.youtube.com/watch?v=1"]
    assert person.contact[0] == f"office@desai.example: {site}" and len(person.contact) == 2
    assert not any("youtube" in u or "linkedin" in u for u in work.reader._get.asked)


# --- finding topics ---------------------------------------------------------------------------
ANITA = "Anita Rao left ISRO after 14 years to build rocket engines in a Bengaluru garage."


def group(name, people=(1, 2), groups=()):
    return dict(topic=name, covers="c", people=list(people), groups=list(groups))


def topic_ai(*groups, more=()):
    """Claude, for topic finding. Reads one real person from each page, and invents another."""
    def read(prompt):
        real = [("Arun Desai", STORY_1), ("Anita Rao", ANITA)]
        return {"people": [dict(name=n, kind="k", story="s", quote=q) for n, q in real if q in prompt]
                + [dict(name="Made Up", kind="k", story="s", quote="Nobody wrote this sentence.")], "leads": []}
    asks = [list(more), []]
    return FakeAI(plan_topics={"searches": [
        dict(group=1, search="ISRO founders"), dict(group=1, search="bomb disposal officers")]},
                  read_topic_page=read, group_topics=lambda _: {
                      "topics": list(groups), "more_searches": asks.pop(0) if asks else []})


TOPIC_WEB = {**WEB, "https://space.example/rao": article(ANITA)}


def topics_from(ai, existing=(), web=TOPIC_WEB, groups=()):
    ai.found = ai.found or [Result(u, "News") for u in web]
    return find_topics(researcher(ai, web), "Defence", 12, list(existing),
                       {"groups": list(groups), "must": ["Retired"], "never": []})


def test_topics_come_from_people_on_real_pages():
    ai = topic_ai(group("Scientists turned founders", [2, 1, 99]), group("One person only", [1]),
                  group("Empty", []), group("waste to wealth"), group("Scientists Turned Founders"))
    got = topics_from(ai, [listed("Waste-to-Wealth", niche="Defence")])
    assert [t["topic"] for t in got] == ["Scientists turned founders"]
    assert [(c.name, c.urls) for c in got[0]["known"]] == [
        ("Anita Rao", ["https://space.example/rao"]), ("Arun Desai", ["https://paper-one.example/desai"])]
    assert "Made Up" not in [p for step, p in ai.asked if step == "group topics"][0]


def test_topics_stay_inside_the_groups_and_every_group_comes_first():
    ai = topic_ai(group("A1", groups=[1]), group("A2", groups=[1]), group("Outside", groups=[7]),
                  group("Thin repeat", [1], [1]), group("B, nobody yet", [], [2]))
    got = topics_from(ai, groups=["ISRO founders", "Retired officers"])
    assert [t["topic"] for t in got] == ["A1", "B, nobody yet", "A2"]
    for step in ("plan topics", "read topic page", "group topics"):
        prompt = next(p for s, p in ai.asked if s == step)
        assert "1. ISRO founders\n2. Retired officers" in prompt and "1. Must be true: Retired" in prompt


def test_thin_topics_are_searched_once_more():
    ai = topic_ai(group("A topic"), more=["PhD scholars defence research"])
    late = [Result("https://late.example/x", "News")]
    first = [Result(u, "News") for u in WEB]
    ai.search = lambda q, links=False: ai.queries.append(q) or (late if "PhD" in q else first)
    topics_from(ai, web={**WEB, "https://late.example/x": article(ANITA)})
    assert ai.queries == ["ISRO founders", "bomb disposal officers", "PhD scholars defence research"]
    prompts = [p for step, p in ai.asked if step == "group topics"]
    assert "Anita Rao" not in prompts[0] and "Anita Rao" in prompts[1]


def test_no_topics_are_made_up_when_the_web_gives_nothing():
    with pytest.raises(AIError, match="found no people"):
        topics_from(topic_ai(group("From memory")), web={"https://x.example/a": 403})


# --- opening pages ----------------------------------------------------------------------------
def test_sites_that_say_no_are_left_alone():
    web = FakeWeb({"https://a.example/x": article("Hello"), "https://b.example/x": 403,
                   "https://c.example/x": requests.ConnectionError(), "https://d.example/x": article("Hi"),
                   "https://e.example/x": "<html></html>"},
                  robots={"https://a.example/robots.txt": "User-agent: *\nDisallow: /",
                          "https://d.example/robots.txt": "User-agent: *\nDisallow: /private"})
    reader = Reader(get=web)
    opened = [bool(reader.open(f"https://{s}.example/x")) for s in "abcde"]
    assert opened == [False, False, False, True, False]
    assert "https://a.example/x" not in web.asked
    assert reader.opened == 1 and sum(reader.failed.values()) == 4
    assert not may_open("https://in.linkedin.com/in/x") and may_open("https://netflix.com/")


def test_a_busy_site_is_asked_once_more():
    waits, web = [], FakeWeb({"https://a.example/x": 429})
    assert Reader(get=web, pause=waits.append).open("https://a.example/x") is None
    assert waits == [5] and web.asked.count("https://a.example/x") == 2


def test_a_long_page_is_cut_to_the_parts_about_the_person():
    far = "Unrelated words about the weather. " * 1000
    page = Page("u", "", f"{far}{WHO_1} {STORY_1} {far}", None)
    assert WHO_1 in page.about("Arun Desai") and len(page.about("Arun Desai")) < 3000


def test_reading_a_page():
    page = read_html("https://x.example", '<title>A &amp; B</title><nav>Menu</nav><p>He said: <b>“Go”</b>, '
                     'and 2,000 people left the town.</p><script>{"datePublished": "2024-02-03T01:00"}</script>')
    assert page.title == "A & B" and "Menu" not in page.text and page.published == date(2024, 2, 3)
    assert page.has('He said: "Go", and 2,000 people left')
    assert not page.has("He said: Go, and 3,000 people left") and not page.has("town")
    script_only = read_html("https://x.example", '<p>Loading</p><script>{"articleBody": '
                            '"The \\"real\\" article text is here."}</script>')
    assert script_only.text == 'The "real" article text is here.'


@pytest.mark.parametrize("name, text, found", [
    ("Dr. Prahlada Rama Rao", "Prahlada Ramarao led the missile project.", True),
    ("Lt Col Rama", "The Ramayana is an epic.", False),
    ("Arun K. Desai", "We met Arun Desai.", True),
    ("Arun Desai", "Arundesai is a village.", False),
])
def test_names_are_found_despite_spelling(name, text, found):
    assert bool(Page("u", "", text, None).about(name)) == found


def test_same_article():
    a = "The officer spent nine hours in the rain taking the bomb apart piece by piece."
    assert same_article(a, "PTI: " + a) and not same_article(a, WHO_2 + STORY_1)


# --- Claude -----------------------------------------------------------------------------------
def claude(*replies, limit=100):
    replies, calls = list(replies), []

    def create(**kwargs):
        calls.append(kwargs)
        return replies.pop(0)
    return AI("key", "m", 0.1, 0.5, limit, client=NS(messages=NS(create=create))), calls


def reply(content, stop="end_turn", searches=1):
    return NS(stop_reason=stop, content=content, usage=NS(
        input_tokens=10_000, output_tokens=100, server_tool_use=NS(web_search_requests=searches)))


def test_search_reads_results_resumes_a_pause_and_adds_up_the_cost():
    hits = NS(type="web_search_tool_result", content=[NS(url="https://a.example", title="A")])
    ai, calls = claude(reply([NS(type="server_tool_use")], "pause_turn", 0), reply([hits, NS(type="text")]))
    assert ai.search("q") == [Result("https://a.example", "A")]
    assert calls[1]["messages"][1]["role"] == "assistant"
    assert ai.searches == 1 and ai.spent["web searches"] == pytest.approx(0.01 + 2 * (0.001 + 0.00005))


@pytest.mark.parametrize("reason", ["refusal", "max_tokens", "schema_enforcement_failed"])
def test_unfinished_answers_are_not_used(reason):
    ai, _ = claude(reply([NS(type="text", text="{}")], reason, 0))
    with pytest.raises(AIError):
        ai.ask("plan", "s", "p", {})


def test_failed_searches_and_the_spending_limit():
    failed = NS(type="web_search_tool_result", content=NS(error_code="unavailable"))
    ai, _ = claude(reply([failed]), limit=0.5)
    with pytest.raises(AIError):
        ai.search("q")
    with pytest.raises(StopRun, match="limit"):  # the first search already cost about a rupee
        ai.search("q")


# --- the commands -------------------------------------------------------------------------------
@pytest.fixture
def program(tmp_path, monkeypatch):
    """The real commands, with stand-ins for the web, Claude and both Sheets."""
    finder = FakeSheets(show=[["Audience", "600k"]],
                        Defence=[["FALSE", "Bomb disposal experts", "People who defused bombs"]])
    shortlist = FakeSheets()
    ai = FakeAI(found=TOPIC_WEB, check_person=evidence)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(cli, "get_credentials", lambda settings: None)
    monkeypatch.setattr(cli, "TopicSheet", lambda creds, sid="": TopicSheet(creds, sid, api=finder))
    monkeypatch.setattr(cli, "ShortlistSheet", lambda creds, sid="": ShortlistSheet(creds, sid, api=shortlist))
    monkeypatch.setattr(cli, "AI", lambda *a: ai)
    monkeypatch.setattr(cli, "Reader", lambda log=None: Reader(get=FakeWeb(TOPIC_WEB), log=log))
    assert cli.main(["connect", SHEET_ID]) == 0
    return NS(finder=finder.tabs, shortlist=shortlist, ai=ai)


@pytest.fixture
def finds(program):
    """Set what the topic search answers. Returns a function that runs `guests topics`."""
    program.finder["OLD_Defence"] = [list(OLD_TOPIC_FIELDS), ["FALSE", "Bomb disposal experts"]]
    del program.finder["Defence"]

    def run(*groups, brief=(), options=()):
        if brief:
            program.finder[BRIEF_TAB] = [list(BRIEF_FIELDS), ["Defence", *brief]]
        ai = topic_ai(*groups)
        program.ai.answers.update({k: ai.answers[k] for k in ("plan topics", "read topic page",
                                                              "group topics")})
        return cli.main(["topics", "defence", *options])
    return run


def tab(rows, *columns):
    """Some columns of a topic tab, without the header."""
    return [tuple((row + [""] * 10)[rows[0].index(c)] for c in columns) for row in rows[1:]]


def test_topics_with_a_winner_then_ticks_then_deeper(program, finds, capsys):
    assert cli.main(["check"]) == 0
    assert cli.main(["deeper"]) == 0 and "Nothing ticked yet" in capsys.readouterr().out
    old = json.dumps(program.finder["OLD_Defence"])
    assert finds(group("Bomb disposal experts", [1, 2]), group("Nobody left", [1, 2])) == 0
    rows = program.finder["Defence"]
    # A topic in the renamed tab is not a repeat. One without a winner is left out.
    assert tab(rows, "Topic", "Winner") == [("Bomb disposal experts", "Arun Desai")]
    assert rows[1][0] is False and STORY_1 in rows[1][7]
    assert json.dumps(program.finder["OLD_Defence"]) == old

    rows[1][0] = True
    before = json.dumps({k: v for k, v in program.finder.items() if k != LOG_TAB})
    assert cli.main(["picked"]) == 0 and "(Arun Desai)" in capsys.readouterr().out
    assert cli.main(["deeper"]) == 0
    # Apart from the log, the deeper search only writes to its own Sheet.
    assert json.dumps({k: v for k, v in program.finder.items() if k != LOG_TAB}) == before
    assert [row[1] for row in program.shortlist.tabs["Bomb disposal experts"]] == ["Person", "Arun Desai"]
    plan = [p for step, p in program.ai.asked if step == "plan"][-1]
    assert "Find more like them:\n- Arun Desai" in plan
    asked = len(program.ai.asked)
    assert cli.main(["deeper"]) == 0 and len(program.ai.asked) == asked  # done, so nothing is spent


def test_every_group_is_accounted_for(program, finds, capsys):
    program.ai.answers["match groups"] = {"matches": [dict(group=1, winner=1), dict(group=9, winner=5)]}
    assert finds(group("Army experts", groups=[1]), group("Aircraft", groups=[2]),
                 brief=["Bomb disposal\nHAL", "Retired"]) == 0
    assert tab(program.finder["Defence"], "Topic", "Winner", "Check first") == [
        ("Army experts", "Arun Desai", "Not confirmed: Retired\nThe story rests on one site (paper-one.example).")]
    said = capsys.readouterr().out
    assert "2 group(s) to find, 1 thing(s) that must be true, 0 to leave out" in said
    assert "- Bomb disposal: Arun Desai" in said and "- HAL: NO STRONG WINNER" in said


def test_everyone_checked_is_recorded_run_after_run(program, finds):
    assert finds(group("Bomb disposal experts")) == 0
    rows = program.finder[RECORD_TAB]
    winner, failed = (dict(zip(rows[0], row)) for row in rows[1:])
    assert (winner["Person"], winner["Result"], winner["Topic"]) == (
        "Arun Desai", "Winner", "Bomb disposal experts")
    assert winner["Found through this search"] == "ISRO founders" and "paper-one" in winner["Pages read"]
    assert (failed["Person"], failed["Result"]) == ("Anita Rao", "Not proven")
    assert "only one page" in failed["Why, or what to check"] and failed["The story"].startswith("Unproven")

    # Going on with the same tab skips both. After a rename, everyone is considered again.
    assert finds(group("More")) == 0
    assert len(rows) == 3
    program.finder["Old"] = program.finder.pop("Defence")
    assert finds(group("Bomb disposal experts")) == 0
    assert [row[3] for row in rows[1:]] == ["Arun Desai", "Anita Rao"] * 2


def test_the_winner_is_the_best_proven_story_and_others_are_runners_up():
    people = [Person(n, "t", who="w", episode="e") for n in ("First", "Second", "Third")]
    ai = FakeAI(rank_people={"numbers": [3, 1, 8]})
    assert [p.name for p in researcher(ai)._rank(TOPIC, people, ())] == ["Third", "First", "Second"]


def test_people_seen_while_finding_topics_are_considered_for_the_winner():
    ai = FakeAI(found=WEB, check_person=evidence, read_page={"people": [], "leads": []}, choose_people={"numbers": [1]})
    known = [Candidate("Arun Desai", "officer", "bomb", ["https://paper-one.example/desai"])]
    proven, failed = researcher(ai).find_best(TOPIC, 1, 2, 1, set(), known=known)
    assert [p.name for p in proven] == ["Arun Desai"] and failed == []
    # The topic still gets its own searches, which are told who was already found.
    assert "Names already found" in next(p for step, p in ai.asked if step == "plan")


def test_more_kinds_than_topics_stops_before_anything_is_spent(program, finds, capsys):
    kinds = "One\nTwo\nThree\nFour\nFive"
    assert finds(group("Any", groups=[1]), brief=[kinds, ""]) == 1
    said = capsys.readouterr().err
    assert "5 kinds" in said and "- Five" in said and 'guests topics "defence" --count 5' in said
    assert not program.ai.asked and "Defence" not in program.finder
    program.ai.answers["match groups"] = {"matches": []}
    assert finds(group("Any", groups=[1]), brief=[kinds, ""], options=["--count", "5"]) == 0


def test_the_deeper_search_starts_from_everyone_already_proven(program, capsys):
    state = cli.State(cli.Path(cli.CONFIG_FILE))
    people = [Person(n, "t", who="w", episode="e", proof=[("q", "https://a.example")])
              for n in ("Win Ner", "Sec Ond", "Remo Ved")]
    state.save_people("Defence", "Bomb disposal experts", people)
    program.finder["Defence"][1] = ["TRUE", "Bomb disposal experts", "c", "Win Ner", "w", "e", "", "q",
                                    "Sec Ond: e"]
    assert cli.main(["deeper"]) == 0
    assert "already proven" in capsys.readouterr().out
    rows = program.shortlist.tabs["Bomb disposal experts"]
    assert [row[1] for row in rows[1:]] == ["Win Ner", "Sec Ond", "Arun Desai"]
    # Only the one missing person was checked.
    assert not [p for step, p in program.ai.asked if step == "check person" and ("Win" in p or "Sec" in p)]
    asked = len(program.ai.asked)
    assert cli.main(["deeper"]) == 0 and len(program.ai.asked) == asked


def test_nobody_is_searched_for_when_enough_are_proven(program):
    state = cli.State(cli.Path(cli.CONFIG_FILE))
    state.save_people("Defence", "Bomb disposal experts", [Person("Win Ner", "t"), Person("Sec Ond", "t")])
    program.finder["Defence"][1] = ["TRUE", "Bomb disposal experts", "c", "Win Ner", "", "", "", "", "Sec Ond"]
    assert cli.main(["deeper", "--people", "1"]) == 0
    assert {step for step, _ in program.ai.asked} <= {"profile"}


def test_people_proven_long_ago_are_checked_again(program):
    state = cli.State(cli.Path(cli.CONFIG_FILE))
    state.save_people("Defence", "t", [Person("Win Ner", "t")])
    assert list(state.people("Defence", "t")) == ["winner"]
    next(iter(state.values["proven"].values()))["date"] = "2026-01-01"
    assert state.people("Defence", "t") == {}


def test_an_old_tab_must_be_renamed_before_anything_is_spent(program, capsys):
    program.finder["Defence"] = [list(OLD_TOPIC_FIELDS), ["FALSE", "Radar"]]
    assert cli.main(["topics", "defence"]) == 1
    assert "Rename it" in capsys.readouterr().err and program.ai.asked == []


def test_a_stopped_run_keeps_finished_topics(program, finds, capsys):
    def plan(prompt):
        if "Topic: Second" in prompt:
            raise StopRun("Reached the spending limit")
        return {"searches": ["x"]}
    program.ai.answers["plan"] = plan
    assert finds(group("First", groups=[1]), group("Second", groups=[2]), brief=["HAL\nBEL"]) == 1
    captured = capsys.readouterr()
    assert "spending limit" in captured.err and "1 topic(s) added" in captured.out
    assert "- BEL: NO STRONG WINNER" in captured.out
    assert tab(program.finder["Defence"], "Topic") == [("First",)]


def test_people_who_fail_go_to_their_own_tab(program, finds):
    program.ai.answers["check person"] = lambda p: evidence(p, story=[])
    assert finds(group("Bomb disposal experts", [1, 2])) == 0
    assert "Defence" not in program.finder
    row = program.finder[RECORD_TAB][1]
    assert row[3] == "Arun Desai" and "no specific story" in row[5] and "paper-one" in row[7]


def test_a_ticked_topic_of_your_own_gets_people_too(program, capsys):
    program.finder["Defence"][1][0] = "TRUE"  # typed by hand, so it has no winner
    program.ai.found = []
    assert cli.main(["deeper"]) == 0 and "Left this topic for the next run" in capsys.readouterr().out
    program.ai.found = [Result(u, "News") for u in WEB]
    assert cli.main(["deeper"]) == 0
    assert program.shortlist.tabs["Bomb disposal experts"][1][1] == "Arun Desai"


# --- the niche map ------------------------------------------------------------------------------
def test_map_then_tick_then_topics(program, finds, capsys):
    program.ai.answers["draft kinds"] = {"kinds": [
        dict(kind="Bomb disposal officers", covers="c", search="bomb disposal officers"),
        dict(kind="Army doctors", covers="d", search="army doctors")]}
    program.ai.answers["settle kinds"] = {"kinds": [
        dict(kind="Bomb disposal officers", covers="c", why="w", people=[1, 9]),
        dict(kind="Army doctors", covers="d", why="w", people=[]),
        dict(kind="army doctors", covers="d", why="w", people=[])]}
    ai = topic_ai(group("Bomb disposal", groups=[1]))
    program.ai.answers["read topic page"] = ai.answers["read topic page"]
    program.ai.answers["match groups"] = {"matches": []}
    assert cli.main(["map", "defence"]) == 0
    rows = program.finder[MAP_TAB]
    assert [row[2] for row in rows[1:]] == ["Bomb disposal officers", "Army doctors"]
    assert "paper-one.example" in rows[1][5] and "Nobody found" in rows[2][5]
    assert program.finder[BRIEF_TAB][1][0] == "Defence"
    assert cli.main(["map", "defence"]) == 0  # kinds already there are given to the AI, not repeated
    assert len(rows) == 3
    draft = [p for step, p in program.ai.asked if step == "draft kinds"][-1]
    assert "don't repeat these:\n- Bomb disposal officers\n- Army doctors" in draft and "List 12 kinds" in draft

    asked = len(program.ai.asked)
    assert finds(group("Bomb disposal", groups=[1])) == 1  # nothing ticked, so nothing is spent
    assert "Nothing is ticked" in capsys.readouterr().err and len(program.ai.asked) == asked
    rows[1][0] = True
    assert finds(group("Bomb disposal", groups=[1])) == 0
    assert "1. Bomb disposal officers: c" in [p for s, p in program.ai.asked if s == "plan topics"][0]
    assert tab(program.finder["Defence"], "Winner") == [("Arun Desai",)]


# --- the log ------------------------------------------------------------------------------------
def logged(program):
    """The Run log as (step, what, result, details)."""
    return [tuple(row[2:6]) for row in program.finder[LOG_TAB][1:]]


def test_the_log_shows_what_a_run_did_and_did_not_do(program, finds):
    TOPIC_WEB["https://blocked.example/x"] = 403
    program.ai.found = [Result(u, "News") for u in TOPIC_WEB]
    program.ai.answers["match groups"] = {"matches": [dict(group=1, winner=1)]}
    try:
        assert finds(group("Bomb disposal", groups=[1]), group("Elsewhere"), brief=["Officers\nPhD scholars"]) == 0
    finally:
        del TOPIC_WEB["https://blocked.example/x"]
    lines = logged(program)
    steps = {}
    for step, what, result, details in lines:
        steps.setdefault(step, []).append(f"{what} | {result} | {details}")
    assert lines[0][0] == "START" and "version" in lines[0][2] and lines[-1][0] == "END"
    assert "groups: PhD scholars" in steps["brief"][0]
    assert any("PhD scholars India life story |" in s for s in steps["search"])  # the AI planned none for this group
    assert any("blocked.example/x | NOT OPENED" in s for s in steps["page"])
    assert any("DROPPED Made Up: name not on the page" in s for s in steps["names on a page"])
    assert any("Elsewhere | DROPPED: outside the groups" in s for s in steps["topic"])
    assert any("Anita Rao | NOT PROVEN: only one page" in s for s in steps["person"])
    assert "PhD scholars | NO STRONG WINNER | " in steps["group"]
    assert "web searches" in steps["summary"][0]
    assert program.finder[LOG_TAB][1][0] == program.finder[RECORD_TAB][1][0]  # the same run name


def test_a_crash_leaves_its_log_without_keys(program, finds, tmp_path):
    def crash(_):
        raise ValueError("bad key sk-ant-api03-abc_DEF-123")
    program.ai.answers["check person"] = crash
    with pytest.raises(ValueError):
        finds(group("Bomb disposal"))
    step, what, result, _ = logged(program)[-1]
    assert (step, what, result) == ("STOPPED", "ValueError", "bad key [hidden]")
    files = list((tmp_path / LOG_FOLDER).glob("*.jsonl"))
    assert len(files) == 1 and "abc_DEF" not in files[0].read_text()


def test_lines_that_could_not_be_sent_go_with_the_next_run(tmp_path, capsys):
    sent = []

    def fail(_lines):
        raise OSError("no internet")
    log = RunLog("run 1", tmp_path)
    log.add("page", "a")
    log.send(NS(add_log=fail))
    assert "It is kept in" in capsys.readouterr().out and len(log.lines) == 1
    log.path.open("a").write('{"run": "cut o')
    for _ in range(2):  # the second time there is nothing left to send
        send_leftovers(tmp_path, NS(add_log=sent.extend))
    assert [line["subject"] for line in sent] == ["a"]


# --- Brave Search, the trail and the alive check --------------------------------------------------
class BraveReply:
    def __init__(self, status_code, body):
        self.status_code, self.body = status_code, body

    def json(self):
        return self.body


def brave(*replies):
    replies, asked = list(replies), []

    def get(url, **request):
        asked.append(request)
        return replies.pop(0)
    claude = NS(messages=NS(create=lambda **_: pytest.fail("Claude was asked to search")))
    return AI("key", "m", 0.1, 0.5, 500, "BSA-test", client=claude, get=get, pause=lambda _: None), asked


def test_brave_searches_when_there_is_a_key():
    busy = BraveReply(429, {"error": {"code": "RATE_LIMITED"}})
    good = BraveReply(200, {"web": {"results": [
        {"url": "https://a.example/x", "title": "Metro &amp; more", "description": "He recalls"},
        {"url": "https://b.example/x", "title": "B", "description": None}]}})
    ai, asked = brave(busy, good, BraveReply(200, {}))
    assert ai.search("former metro chief recalls") == [
        Result("https://a.example/x", "Metro & more", "He recalls"), Result("https://b.example/x", "B")]
    assert asked[0]["params"]["country"] == "IN" and "BSA-test" not in str(asked[0]["params"])
    assert ai.search("nothing at all") == []
    assert ai.searches == 2 and ai.spent["web searches"] == pytest.approx(0.01)


@pytest.mark.parametrize("status, code, words, stops", [
    (422, "SUBSCRIPTION_TOKEN_INVALID", "BRAVE_API_KEY", True), (429, "QUOTA_LIMITED", "run out", True),
    (422, "VALIDATION", "error 422", False)])
def test_brave_problems_are_said_plainly(status, code, words, stops):
    ai, asked = brave(BraveReply(status, {"error": {"code": code}}))
    with pytest.raises(AIError, match=words) as problem:
        ai.search("x")
    assert isinstance(problem.value, StopRun) == stops and len(asked) == 1


def test_brave_result_lists_are_not_stored():
    log = RunLog()
    ai = FakeAI(found=WEB)
    ai.keeps_results = False
    work = Researcher(ai, Reader(get=FakeWeb(WEB), log=log), {}, say=lambda _: None, log=log)
    work.search("one")
    work.picked("two", ai.found, ai.found[:1])
    assert "example" not in str(log.lines) and "2 results" in str(log.lines)


def test_the_trail_is_followed_until_it_goes_cold():
    listing = "The Shaurya Bravery List named its winners in Pune on a rainy Monday evening."
    web = {"https://news.example/list": article(listing), **WEB}
    leads = [dict(lead="Shaurya Bravery List", why="names winners"), dict(lead="Imaginary Award", why="x")]

    def read(prompt):
        people = [dict(name="Arun Desai", role="officer", story="bomb", quote=STORY_1)] if STORY_1 in prompt else []
        return {"people": people, "leads": leads if listing in prompt else []}
    ai = FakeAI(check_person=evidence, read_page=read, follow_trail={"searches": ["Shaurya Bravery List winners"]})
    ai.search = lambda q, links=False: ai.queries.append(q) or [
        Result(u, "News") for u in (web if "Shaurya" in q or "Desai" in q else ["https://news.example/list"])]
    proven, _ = researcher(ai, web).find_best(TOPIC, 1, 1, 3, set())
    assert [p.name for p in proven] == ["Arun Desai"]
    asked = [p for step, p in ai.asked if step == "follow trail"]
    # The pages from the second step had no leads, so the trail ends there.
    assert len(asked) == 1 and "Shaurya Bravery List: names winners" in asked[0] and "Imaginary" not in asked[0]


@pytest.mark.parametrize("died, quote, failed, warned", [
    (True, "Major Arun Desai passed away in Pune in July.", True, False),
    (True, "He is no longer with us, said the family.", False, True),
    (False, "", False, False)])
def test_someone_who_has_died_is_left_out(died, quote, failed, warned):
    news = "https://news.example/tribute"
    web = {**WEB, news: article("Major Arun Desai passed away in Pune in July.")}
    ai = FakeAI(check_person=evidence, alive=dict(died=died, page=1, quote=quote))
    ai.search = lambda q, links=False: [Result(u, "News") for u in ([news] if "passed away" in q else WEB)]
    person = check(ai, web)
    assert ("they have died" in person.failed) == failed
    assert any("Confirm they are alive" in c for c in person.check_first) == warned


def test_reprints_of_one_story_count_as_one_result():
    same = "Mumbai engineer wins national highway award for bridge work"
    results = [Result("https://a.example/1", same), Result("https://b.example/2", same + " | Times"),
               Result("https://c.example/3", "Retired engineer looks back on the Konkan railway tunnels")]
    assert [r.url for r in unique(results)] == ["https://a.example/1", "https://c.example/3"]
    assert not may_open("https://www.naukri.com/chief-engineer-jobs")
