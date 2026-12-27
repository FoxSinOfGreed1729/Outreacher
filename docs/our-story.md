# Our story: teaching a program to find great podcast guests

This is how Fox and Claude thought about the problem, what we tried, and why we stopped where we did.
Fox set the goal, ran everything and kept asking the awkward questions. Claude did the research, wrote
the code and wrote this page. It covers 21 to 27 December 2026.

If you want to run or change the code, read the [developer guide](developer-guide.md) instead.
Quotes from Fox are from our chat, with the spelling tidied.

## The goal

Finding podcast guests by hand is slow. You pick a niche, scroll and search for hours, open page after
page, and work out who has a story and who only has a title. Fox could do it and found good people that
way, but it didn't scale.

What we wanted:

- **A list nobody has to check again.** You name a niche and get people worth inviting, with the proof
  beside each name. That was Fox's aim from the start, even while a person still approves every name.
- **Stories over titles.** The test for a guest is whether their story could hold a general audience for
  an hour.
- **Something other people could use.** Fox saw it as a tool for anyone looking for guests, better than
  the usual lead-finding products because it reads and judges, and doesn't only match keywords.
- **A low price, without lowering the bar.** We used small, cheap models, but as Fox put it, "the mindset
  behind searching has to be perfection. I'd really like to have a proper product that I can stand behind."

## How it went

### 1. One program that does everything

The first idea covered the whole job: find people, vet them, email them, read the replies, and tell us
only when someone says yes. The pilot was to be 5 niches with 10 people each.

Claude's first estimate was about ₹1,600 for the AI and ₹5,000 to ₹6,000 for the first month. Fox asked
for the bare minimum that still worked. Most of the cost turned out to be a sending domain and mailboxes,
not the AI, so a lean version came to an estimated ₹300 to ₹500. That became `outreach`.

### 2. The first run found nobody

The first real run did 15 searches, found 12 people, and put none of them on the shortlist. Everyone had
scored below the cut-off of 60.

The scores were measuring the wrong thing. Ten of the 12 had no page attached for the AI to read, and the
AI had been told to score anyone it couldn't verify below 50. So a founder who was an obvious yes got 40.
Fox's point was that "couldn't find it" shouldn't be a dealbreaker, because it says more about our search
than about the person.

We changed two things:

- How well someone fits, and how much we could confirm, became separate answers.
- The AI advises and a person decides. Nobody gets a first email without a tick.

### 3. The score was wrong about taste

The next run found 56 people. Claude then tightened the shortlist to people scoring 75 or more, partly
because the two approved people had scored 80 and 88. Those two approvals turned out to be accidental clicks.

When real picks came in, all 18 of them had scored between 52 and 72. **Our cut-off would have thrown out
every person a human actually wanted.** Fox's conclusion became a rule for the rest of the project: the list
matters most, the score comes second, and the score should learn from people's choices instead of guessing them.

### 4. "Hold up"

Fox then asked how we would search if money were no object. Claude described an ideal process and, too
quickly, started changing the program. Fox stopped it: "We're not changing the program yet. We're figuring
out the way to do the ideal search." Agree on the search, then how to build it, then build it.

That pause gave us the best idea of the project. Fox's own method was to find companies first, then
their founders, then where they are. The program skipped all that and searched for people directly, reading
search previews and opening pages only later. In the 56-person run, 61 of 145 page visits had failed.

So Claude tried Fox's method by hand: search for lists, open them, and follow the names. Five pages gave 33
companies, and only one was already in our results. The lesson was to **read while searching, because each
page tells you where to look next.**

### 5. Starting again, in phases

We began a second program, `guests`, that only finds people. Fox chose to do the inviting by hand, since
finding was the hard part. It would go one step at a time, with a person choosing between steps.

The first version asked the AI for topics within a niche. They sounded good, but they came from the AI's
memory: three named people across 12 topics, sources like "annual reports", and two groups we had asked for
missing. Fox wanted a real report with no noise, built on web search. We settled on one rule:

> If the program didn't open a page that backs it up, it doesn't go in.

Claude made a sample by hand to show what good looked like and found 16 people. Fox asked for perfection, so
Claude checked them all again, and five failed. That second check became part of the program.

### 6. One winner for each topic

Twelve topics with loose names was too much to choose from. Fox's version was better: a few topics, each with
**one winner**, a second winner if there is one, and a deeper search only on the topics you tick.

Fox also asked why the price had gone from about ₹50 to an estimated ₹150 to ₹300, and whether it was the
reading or the searching. Claude guessed reading and was wrong. Searches were about three quarters of the
estimate, and later 86% of a real run. So we checked three people for each topic instead of four, and
stopped paying to find the runner-up twice.

### 7. The loudest people win

The first full `guests` run, on defence, cost about ₹77 and was a real step up: real people, real stories,
proof beside each one. But all six topics were about startups and their investors. There were no retired
officers and no government scientists.

Part of that was a slip. The version with our written brief hadn't been merged yet. But Fox saw the deeper
problem: shouldn't it understand the topic before looking for people? If you search a niche directly, you get
whoever the web writes about most. So we added a step that **maps the kinds of people in a niche first** and
lets you tick the ones you want. We also added a full log of every run, because Fox wanted Claude to see what
the program did and adjust it. The log uses no AI, so it costs nothing extra.

### 8. Better searching

Fox asked why the program couldn't just search like a person does. We compared Brave and Google side by side
on three searches. Brave won one clearly, one slightly, and tied the third. The comparison taught us more than which engine to use:

- **Wording matters as much as the engine.** Adding "interview" to a job title brings up job adverts. "Former
  metro chief recalls" brings up people.
- **Check that people are alive.** Search engines happily recommend someone who died in July.
- **Follow the trail.** A good page mentions an award list, a project or a colleague, and that is the next search.

Along the way Claude blamed Gemini for weak results, then found that `guests` had never used Gemini. We kept
the changes anyway, because they stood on their own.

### 9. The run that changed the plan

The infrastructure run used everything we had learned. It cost about ₹69, made 103 searches, opened 224 of 260
pages and took 12 minutes. Pages failed about 14% of the time, down from 42%.

**The searching was good. The choosing wasn't.** One winner had a gripping story. Another was a list of job
duties. And a public official who had crowdfunded a 100 km road to remote villages, perhaps the best story
in the run, was found and then never checked, because we already had enough topics.

Then Fox said what we had both been circling: "Aren't we technically reinventing Claude Opus 5.6 web search?"

### 10. The test

Mostly, yes. A strong model that can search already reads, follows leads and changes direction. We had been
teaching a cheaper one to copy that, one rule at a time. So we tested it. Claude did the same search directly,
with the same brief and the same three kinds of people, and fixed its list before opening the program's.

| | Claude directly | The program |
| --- | --- | --- |
| Places filled | 6 of 6 | 5 of 6 |
| Kinds of guest covered | All 3 | Officials well, one planner, no contractor |
| People we'd expect a host to want (Claude's opinion) | 5 of 6 | 2 of 5 |
| Proof | Two or more sites each | Exact quotes with links for every winner |
| Cost | Not measured; it used a Claude plan | About ₹69, unattended |

The program still did some things better. Its quotes are quicker to check, it leaves a complete record, and it
found one strong guest that Claude missed.

This was one niche and one run, and Claude was judging its own work. Fox read the results and agreed that
Claude's were better. Nobody has yet done a blind comparison.

## Where we stopped

Claude now does the finding directly, and the program is paused. We kept it because the cheap, repeatable,
fully documented version is still worth having, and because models and prices change.

## What we'd tell someone starting today

1. **Try a strong model with search first.** Build only what it can't do, or can't do cheaply enough.
2. **Judge the story early.** Finding names is easy. Knowing which one is worth an hour is the hard part.
3. **Don't let a score hide people.** Show the list, let a person choose, and learn from that.
4. **Get a few real yes and no answers before tuning anything.** We tuned to two accidental clicks.
5. **Do it by hand once before automating it.** Our best ideas came from the hand-made trials.
6. **Make the AI prove it.** Asking for an exact quote, then checking it with plain code, was the most reliable
   thing we built.
7. **A missing fact is about your search, not the person.**
8. **Log everything from the first run.** We couldn't see our real problem until we did.

## Whose idea was what

| Idea | From |
| --- | --- |
| Find the company, then the founder, then the place | Fox |
| A person approves; the score only advises | Fox |
| Agree on the search before writing code | Fox |
| Topics first, then one winner and a second winner | Fox |
| Understand the niche before looking for people | Fox, worked out together as the map |
| Logs the AI can learn from, at no extra AI cost | Fox |
| Start from lists and follow the trail | Claude |
| Exact quotes, checked by plain code, and a second separate source | Claude |
| Testing the program against Claude itself | Claude, after Fox asked if we were reinventing it |

## If we pick it up again

The vision hasn't changed: name a niche, and get a short list of people with great stories that nobody has to
check again. The program is closest on proof and furthest on judgement, so that is where to start. The
[developer guide](developer-guide.md#known-problems) lists the known problems and the experiments we'd try first.
