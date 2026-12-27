# Guest finder

A program for finding podcast guests, built one phase at a time. It is separate from `outreach`: it
has its own folder, its own command (`guests`) and its own Google Sheets. It only finds people.
Contacting them is done by hand.

This project is paused. The [developer guide](../docs/developer-guide.md) has the known problems and ideas to try,
and [our story](../docs/our-story.md) explains how it got here.

| Step | Command | What you get |
| --- | --- | --- |
| 1. Map | `guests map "defence"` | The kinds of people in a niche, for you to tick |
| 2. Topics | `guests topics "defence"` | 4 topics, each with one winner: a proven guest with a story |
| 3. Deeper search | `guests deeper` | For each topic you tick: a full profile of the winner, and 2 more people |

## Set up (once)

It shares the Claude key in `.env` and the Google sign-in with `outreach`, so there is nothing new
to sign up for. In the project folder, with your virtual environment active:

```bash
git pull
pip install -e .
guests connect "<link to the Guest finder Sheet>"
```

No Sheet yet? Run `guests new-sheet` instead, then fill in its **About the show** tab, which the AI
reads before every search, and the **Search brief** tab. If Google says the sign-in has expired, run `outreach login`.

### Brave Search (optional, half the price)

Without anything extra, the program uses Claude's own web search. To use Brave Search instead, make a
key at [api-dashboard.search.brave.com](https://api-dashboard.search.brave.com) and add this line to `.env`:

```
BRAVE_API_KEY=your-key
```

`guests check` then says "Brave Search: working". Brave's terms don't allow storing its results, so the
Run log keeps each search and every page opened, but not the full list of results. Links to videos and
LinkedIn in the deeper search still come from Claude's search. Remove the line to switch back.

## Use it

1. **Test it first.** `guests check` tries the Sheet, Claude, the web search and opening pages, for a
   rupee or two.
2. **Map the niche.** `guests map "defence"` adds kinds of people to the **Niche map**
   tab, such as test pilots or army doctors, with a few names as examples. The names aren't checked
   yet. Tick up to 4 kinds, and add your own on the next empty row. If you already have some in
   mind, type them in first with the niche's name, and the program finds the ones you didn't think of.
3. **Read the rules.** The **Search brief** tab has one row for each niche. A new niche starts with a few
   general rules. Change them if you like, with one item per line in each cell:
   - **Must be true of everyone:** for example "Has spoken in public before".
   - **Never include:** for example "Politicians".
   - **Groups to find:** leave this empty if you use the map. Anything here is searched as well.

   Being alive and having a specific story are always required, so they don't need a line. People
   still in government service are allowed unless a rule says otherwise.
4. **Get the topics.**
   ```bash
   guests topics "defence"
   ```
   The niche gets its own tab. Each row is a topic with its winner, the winner's story, the proof and
   a second winner if more than one person was proven. The end of the run says who was found for each
   group, and which had no strong winner.
5. **Tick** Pick on the rows you like. A few words in **Your notes** on why help too. You can also
   type a topic of your own on the next empty row and tick it.
6. **Go deeper.** `guests deeper` creates a second Sheet, **Guest shortlist**, the first time. It has
   one tab per topic, with the winner first. It starts from the winner and the second winner without
   finding or proving them again, and searches only for who is still missing. To leave out a second
   winner, delete their name from the cell. Everyone there has other angles, past interviews and
   videos, and official ways to reach them.

`guests picked` lists your ticks. The program never changes a row that is already there.

- **More topics:** run `guests topics` again. It adds up to 4 new ones to the same tab.
- **Start a niche again:** rename its tab, for example to "Defence old", and run it again. Topics in
  other tabs don't count as repeats, and everyone can be considered again.
- **Improve the search:** the **Search record** tab lists everyone each topics run checked, with the
  result, the reason, the pages read and the search that found them. New runs go below older ones.
- **See everything a run did:** the **Run log** tab has each search and its results, pages opened or
  blocked, names found and dropped, how topics were formed, errors and costs. It is kept even if the
  run stops halfway, with a copy in `guestfinder-logs/` on your computer. Keys are blanked out. Delete
  old rows whenever you like.

| Option | For | Meaning |
| --- | --- | --- |
| `--count 5` | topics | How many topics to add (4). Every kind you ticked needs one, so with more ticks than this the run stops before spending anything |
| `--check 5` | topics | How many people to check per topic before choosing (3). More gives a better choice, and costs more |
| `--people 3` | deeper | How many more people per topic, besides the winner (2) |
| `--limit 300` | map, topics, deeper | Stop when this run has cost about this many rupees (500) |
| `--again` | deeper | Search topics that were already done, for more people |

## How it finds topics

Topics come from the web, not from the AI's memory. The program searches the niche about 12 ways,
with at least two searches for each of your groups. It opens up to 20 pages, lists the real people they tell
about, and groups those people into topics. Then it searches again for topics that are still thin, and for the
best leads those pages mentioned.
Plain code confirms that each person is really on the page. A topic needs at least two real people,
unless it is the only one for a group in your brief.

Each topic then gets its own 5 searches and up to 12 more pages. From there it follows the trail: the AI
notes the award lists, projects and colleagues those pages mention, searches the best 3 leads, opens up to
6 more pages, and does that once more if they bring up new leads. The three most promising people, out of
everyone found so far, are checked, and the winner is picked from those who are proven. If nobody is
proven, it searches once more. A topic that still has no winner is left out.

## How someone gets on the list

The program searches a topic several ways, opens the pages, notes who they name, and then searches
each promising person again. The AI must copy the sentence that proves each claim, and plain code
confirms that sentence is really on the page. To be proven, a person needs:

- two separate sites that say who they are (a reprint of the same article doesn't count),
- a specific story, with every number and statement backed by those sentences (a wrong side detail is
  cut out; a wrong main fact fails the person),
- to be the kind of person the topic covers,
- to be alive: a separate search looks for news of their death,
- to fit the show.

They must also break none of the rules in your brief. A rule counts as broken only if a sentence on a
page shows it. A "must" rule that no page confirms is listed under **Check first**, and counts against
the person when the winner is chosen.

Everyone else is kept with the reason, in **Search record** or, for the deeper search, **Not proven
yet**. Smaller gaps are shown under **Check
first**, such as an allegation, a story that rests on one site, no recent page, or unknown years of
service. The **Proof** column has the sentences and links, so you can check any row yourself.

The checks prove that a page says something, not that the page is right.

## Sites that block it

Pages are opened from your computer. If a site's robots.txt or the site itself says no, the program
leaves it alone and looks for the same person elsewhere. It never opens job sites, LinkedIn, YouTube or
social sites; it only shows links to them from the search results. The end of each run says how many pages
opened.

## Cost

Each run prints its cost and the steps that cost most. Web searches are the main cost, at about ₹1
each with Claude's search, or half that with Brave. Reading is cheap: a page costs a few paise. These
runs are not counted in `outreach status`. Prices are in `outreach/config.py`.
