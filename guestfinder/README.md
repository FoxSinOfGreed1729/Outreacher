# Guest finder

A program for finding podcast guests, built one phase at a time. It is separate from `outreach`: it
has its own folder, its own command (`guests`) and its own Google Sheets. It only finds people.
Contacting them is done by hand.

| Phase | Command | What you get |
| --- | --- | --- |
| 1. Report | `guests report "defence"` | Topics in a niche, with a few proven people in each |
| 2. Deeper search | `guests deeper` | On what you ticked: more people, and a fuller profile of each |

## Set up (once)

It shares the Claude key in `.env` and the Google sign-in with `outreach`, so there is nothing new
to sign up for. In the project folder, with your virtual environment active:

```bash
git pull
pip install -e .
guests connect "<link to the Guest finder Sheet>"
```

No Sheet yet? Run `guests new-sheet` instead, then fill in its **About the show** tab, which the AI
reads before every search. If Google says the sign-in has expired, run `outreach login`.

## Use it

1. **Test it first.** `guests check` tries the Sheet, Claude, the web search and opening pages, for a
   rupee or two.
2. **Get the report.**
   ```bash
   guests report "defence"
   guests report "sports" --notes "people behind the athletes, not the stars"
   guests report "defence" --only "bomb disposal"
   ```
   A new niche gets its own tab of topics. An existing one keeps its topics, and `--notes` adds more.
   Each person goes in the **Defence people** tab as soon as they are proven. Topics already searched
   are skipped, so if a run stops, the same command goes on from there.
3. **Tick** Pick on the topics and people you like, in the niche tab and its people tab. A few words
   in **Your notes** on why help too.
4. **Go deeper.** `guests deeper` creates a second Sheet, **Guest shortlist**, the first time. It has
   one tab per topic. A ticked topic gets up to 8 more people like the ones you ticked. A ticked
   person gets a fuller profile. Everyone there has other angles, past interviews and videos, and
   official ways to reach them.

`guests topics "defence"` finds topics only, with example people who are not proven yet. Add `--fresh`
to start the niche again in a new tab, such as **Defence 2**, without looking at its old topics.
Then use that tab's name: `guests report "defence 2"`. `guests picked` lists your ticks. The program
never changes a row that is already there.

| Option | For | Meaning |
| --- | --- | --- |
| `--people 6` | report, deeper | Proven people wanted per topic (4 for report, 8 for deeper) |
| `--limit 300` | topics, report, deeper | Stop when this run has cost about this many rupees (500) |
| `--again` | report, deeper | Search topics that were already done, for more people |

## How it finds topics

Topics come from the web, not from the AI's memory. The program searches the niche about 12 ways,
with a search for each thing in `--notes`. It opens up to 20 pages, lists the real people they tell
about, and groups those people into topics. Then it searches again for topics that are still thin.
Plain code confirms that each person is really on the page. A topic needs at least two real people,
unless you asked for it in `--notes`. The tab shows the people and the pages behind each topic.

## How someone gets on the list

The program searches a topic several ways, opens the pages, notes who they name, and then searches
each promising person again. The AI must copy the sentence that proves each claim, and plain code
confirms that sentence is really on the page. To be proven, a person needs:

- two separate sites that say who they are (a reprint of the same article doesn't count),
- a specific story, with every number and statement backed by those sentences,
- to be alive, out of uniform or full-time government service, and a fit for the topic and the show.

Everyone else goes to **Not proven yet** with the reason. Smaller gaps are shown under **Check
first**, such as an allegation, a story that rests on one site, no recent page, or unknown years of
service. The **Proof** column has the sentences and links, so you can check any row yourself.

The checks prove that a page says something, not that the page is right.

## Sites that block it

Pages are opened from your computer. If a site's robots.txt or the site itself says no, the program
leaves it alone and looks for the same person elsewhere. It never opens LinkedIn, YouTube or social
sites; it only shows links to them from the search results. The end of each run says how many pages
opened.

## Cost

Each run prints its cost as it goes. A search costs about ₹1 and reading a page a few paise. These
runs are not counted in `outreach status`. Prices are in `outreach/config.py`.
