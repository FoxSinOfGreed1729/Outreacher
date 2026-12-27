# Developer guide

For anyone who wants to run, fix or experiment with this project. For why it looks the way it does, read
[our story](our-story.md).

**Status, 27 December 2026: paused.** In our one comparison, Claude searching directly found better guests than
the program did. The code works, its known problems are listed below, and nobody is actively developing it.

## What is here

| | `outreach` | `guests` |
| --- | --- | --- |
| Folder | `outreach/` | `guestfinder/` |
| Does | Finds, vets, emails and handles replies | Finds people only, with proof |
| Search | Gemini with Google Search | Brave Search, or Claude's web search without a Brave key |
| Reads and judges | Claude Haiku 5.5, set by `claude_model` | The same |
| Guide | [outreach/README](../outreach/README.md) | [guestfinder/README](../guestfinder/README.md) |
| State | First version. Its search is superseded by `guests` | The current approach to finding |

They share settings, the Claude key and the Google sign-in. `guests` imports `outreach.config`,
`outreach.google_auth` and `outreach.finding.name_key`, so don't delete `outreach/` even if you only want `guests`.

**Run live, or only tested offline?**

| Part | Live runs |
| --- | --- |
| `outreach find` | Yes, on one niche |
| `outreach` sending and reply handling | No record of use with real guests. Offline tests only |
| `guests check`, `guests topics` | Yes, on defence and infrastructure |
| `guests map`, `guests deeper` | **Never.** Offline tests only, so expect surprises |

## Run `guests` from scratch

You need Python 3.10 or newer, a paid Claude API key and a Google account. You don't need a Gemini key.

1. **Install:**
   ```bash
   git clone https://github.com/FoxSinOfGreed1729/Outreacher.git
   cd Outreacher
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e '.[dev]'
   pytest                       # offline: no keys, no cost
   ```
2. **Add keys:** run `cp .env.example .env` and fill in `ANTHROPIC_API_KEY`. `BRAVE_API_KEY` is optional and
   halves the price of a search. You don't need a `config.yaml`.
3. **Set up Google:** follow [step 4 of the README](../README.md#4-let-the-program-use-google-sheets).
   The two programs share one sign-in, so it asks for Gmail access even though `guests` never touches Gmail.
   If you only want `guests`, remove the Gmail line from `SCOPES` in `outreach/google_auth.py` first.
4. **Sign in and create your Sheet:**
   ```bash
   outreach login
   guests new-sheet
   guests check                 # tests every connection for about a rupee
   ```
5. **Fill in the About the show tab.** The AI reads it before every search, and vague notes give vague guests.
6. **Search:**
   ```bash
   guests map "infrastructure"                  # then tick up to 4 kinds in the Niche map tab
   guests topics "infrastructure" --limit 150   # stops at about ₹150
   guests deeper                                # only for the topics you ticked
   ```

Instead of paying for `guests map`, you can type your own kinds into the **Niche map** tab and tick them. That is
how our infrastructure run was set up.

## How `guests topics` works

```
ticked kinds + rules
   -> 12 searches, at least 2 for each kind
   -> open up to 20 pages, note the real people and the leads on them
   -> group those people into topics, search again where thin, group again
   -> for each topic, until there are enough with a winner:
        5 searches, up to 12 pages, then follow the trail twice (3 searches, 6 pages each time)
        choose the 3 most promising people
        check each one: 2 more searches, up to 5 pages
        rank those who pass: winner, second winner
   -> Sheet: the niche's tab, Search record, Run log
```

| File | What's in it |
| --- | --- |
| `cli.py` | The commands, the run summary, and what is remembered between runs |
| `nichemap.py` | Maps a niche into kinds of people |
| `topics.py` | Turns web pages into people, and people into topics |
| `research.py` | Finds, checks, ranks and profiles people. The heart of the program |
| `pages.py` | Opens pages, respects robots.txt, and finds names and quotes in the text |
| `ai.py` | Every paid call, with the price list and the spending limit |
| `sheet.py`, `runlog.py` | The Google Sheets tabs and the log |

The prompts are constants at the top of `topics.py`, `research.py` and `nichemap.py`.

### Settings worth changing

| Setting | Where | Now |
| --- | --- | --- |
| Model | `claude_model` in `config.yaml` | `claude-haiku-5-5` |
| Topics in a run, people checked for each | `--count`, `--check` | 4, 3 |
| First searches, pages opened, spare topics | `SEARCHES`, `PAGES`, `SPARE` in `topics.py` | 12, 20, 3 |
| Pages for each topic, trail steps | `PAGES_PER_ROUND`, `FOLLOW`, `LEADS`, `PAGES_PER_STEP` in `research.py` | 12, 2, 3, 6 |
| Prices | `outreach/config.py`, `guestfinder/ai.py` | December 2026 |

If you change the model, update `claude_input_price` and `claude_output_price` too, or the cost shown and the
spending limit will be wrong.

### Rules worth keeping

- **Quotes are checked by code.** The AI copies the sentence that proves a claim, and `Page.has` confirms it is on
  the page. Claims without a matching quote are thrown away.
- **Two separate sites must say who someone is.** Reprints of one article count once.
- **Numbers are strict.** A number that isn't in the quotes fails the person.
- **A blocked page is left alone.** The program doesn't work around robots.txt or a refusal, and never opens
  LinkedIn, social or job sites.
- **Page text is untrusted.** Prompts tell the AI to ignore instructions inside it.
- **Rows are only added.** The program never changes a row that is already in the Sheet.
- **Logs use no AI.** With Brave, full result lists aren't logged, because its terms don't allow storing them.

## What our runs showed

| Run | Program | Result | Pages that failed | Cost |
| --- | --- | --- | --- | --- |
| Corporate, first | `outreach` | 12 people, nobody above the cut-off of 60 | Most had no page to open | Not recorded |
| Corporate, second | `outreach` | 56 people, 12 fully confirmed | 61 of 145 (42%) | ₹45 to ₹90, estimated |
| Defence | `guests`, before the brief and the trail | 6 topics with winners, all about startups or their investors | 29 of 209 (14%) | ₹77 for 62 searches |
| Infrastructure | `guests`, version `eb98273` | 3 topics with winners, 13 people checked, 5 proven | 36 of 260 (14%) | ₹69 for 103 searches |

Costs are the program's own estimate at list prices. The infrastructure run used Brave and took 12 minutes:

| Step | Cost |
| --- | --- |
| Web searches | ₹47.9 |
| Reading pages for a topic | ₹9.5 |
| Checking people | ₹4.6 |
| Reading the first pages | ₹2.2 |
| Everything else | About ₹4.6 |

**Searches cost the most, and judging costs almost nothing.** Choosing who to check cost ₹0.2 in the whole run, so
there is room to use a much stronger model for that one decision.

## Known problems

All of these come from the infrastructure run, and none is fixed. They are in the order we'd tackle them.

1. **Topics are chosen before stories are compared.** `_topics` in `cli.py` works down the topic list and stops when
   it has enough. Whoever sits in a spare topic is never checked, however good their story. The run lost an official
   who crowdfunded a 100 km road this way: the log says "not needed, there are enough topics".
   *Try:* rank everyone found by story, across topics, before choosing who to check.
2. **Job duties can pass as a story.** `WRITE` in `research.py` says a job title is not a story, but one winner's
   "story" was a posting, a review meeting and an order.
   *Try:* make the AI name what was at stake, what went wrong and how it ended, and reject the person if it can't.
3. **Finding out that someone has died comes too late.** It happens during or after the full check. One topic took
   about ₹21 of the ₹69 and produced no winner. Two of the four people checked there had died.
   *Try:* run the cheap search in `_check_alive` on the chosen people before `_pages_about`, or have the AI flag
   likely deaths when choosing. The second is free, but unproven until a page confirms it.
4. **The last line oversells the result.** It says "3 topic(s) added, each with a winner", while the group list
   printed above it says "NO STRONG WINNER" for two of the three groups. A topic can be filed under a group whose
   winner doesn't belong to it. `_say_groups` also looks only at first winners, so a suitable second winner isn't counted.
   *Try:* put the unfilled groups in the last line, and pass second winners to `match_groups`.
5. **Money goes on people with the same name.** For 3 of the 13 people checked, at most 2 of the 5 pages were about
   them. One search is only the name plus "interview story", which finds the more famous namesake.
   *Try:* add the person's role or project to that search in `check`.
6. **Good people who weren't checked are hard to find.** They appear only in the Run log, under "Not chosen".
   *Try:* list them in the Sheet with one line and a link each, so a person can pull someone up.

## Experiments to try

- **A stronger model for judgement only.** Keep the small model for reading, and use a large one for `CHOOSE`, `RANK`
  and grouping topics. This is the cheapest test of whether the gap is judgement or searching. `AI` holds one model
  for the whole run, so it needs a small change to accept a model for each step.
- **A strong model as the searcher, this program as the checker.** Let the strong model find people, then run each one
  through `Researcher.check` for quotes and sources. It joins the best half of each approach.
- **Head-to-head choices.** Ask "would you rather watch A or B?" instead of giving a score out of 100. In the
  56-person run, nine people tied on 72.
- **Can they talk?** Find past talks on YouTube and judge how someone speaks. We never built this.
- **Learning from choices.** Ticks and notes are already passed to the next run. Nobody has measured if that helps.
- **A hidden answer sheet.** Write down 20 guests you already know are great, keep them from the program, and count
  how many it finds.

### Comparing with a strong model

This is how we ran our test, and how to make it fairer:

1. Give both sides the same brief: the show, the kinds of people, the rules and the number of places.
2. Lock the strong model's list before it sees the program's results.
3. Apply the same checks to both: alive, a real story, more than one source.
4. Have someone else choose from the combined list, without saying who found whom. **We didn't do this step**, so
   treat our result as a good sign and not proof.
5. Record the cost of both, and repeat it on at least three niches.

A starting prompt for the strong model:

> Find podcast guests in India for this show: *[what it covers, who watches, what to avoid]*. I need a winner and a
> second choice for each of these kinds of people: *[kinds]*. Everyone must: *[rules]*. Search the way a reporter
> would: start from lists, awards and projects, open the pages, and follow the names on them. Prefer a specific,
> surprising story over a grand title. For each person, confirm that they are alive, use at least two separate sites, give
> links, and tell me what is still unproven. Also list who you left out, and why.

## Working on the code

- `pytest` runs every test offline, with stand-ins for Claude, Google and web pages. The stand-ins prove that the code
  handles answers correctly. They can't tell you if the AI's choices are any good, so judge that with a small live run.
- Start live runs with `--count 1 --limit 40`, and with one kind ticked.
- After a run, read the **Run log** tab from the bottom up: groups, winners, then "Not chosen". A copy is saved in
  `guestfinder-logs/`.
- Never commit `.env`, `credentials.json`, `token.json`, `guestfinder.yaml` or the logs. They are already in
  `.gitignore`. Keep real guests' contact details and links to private Sheets out of the code, tests and docs too.
