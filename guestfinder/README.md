# Guest finder

A new program for finding podcast guests, built one phase at a time. It is separate from
`outreach`: it has its own folder, its own command (`guests`) and its own Google Sheet, which holds
topics only.

| Phase | What it does | Status |
| --- | --- | --- |
| 1. Topics | You give a broad niche, the AI suggests specific topics, you choose | Ready |
| 2. Search | Finds people in the topics you chose, reading pages as it goes | Not built yet |

## Set up (once)

It shares the Claude key in `.env` and the Google sign-in with `outreach`, so there is nothing new
to sign up for. In the project folder, with your virtual environment active:

```bash
git pull
pip install -e .
guests connect "<link to the Guest finder Sheet>"
```

No Sheet yet? Run `guests new-sheet` instead. If Google says the sign-in has expired, run
`outreach login`.

## Use it

1. Check the **About the show** tab. The AI reads it before suggesting anything, so this is where
   better input gives better topics.
2. Ask for topics:
   ```bash
   guests topics "corporate"
   guests topics "sports" --notes "people behind the athletes, not the stars" --count 8
   ```
   Each niche gets its own tab, named after it. Asking for the same niche again adds to its tab.
3. In the niche's tab, tick **Pick** on the ones you want. To add your own, type it in the Topic
   column on the next empty row and tick it.
   A few words in **Your notes** on why you like or dislike a topic help too: ticks and notes
   from every niche shape the suggestions for the next one.
4. `guests picked` lists what you chose. Phase 2 will start from that list.

The aim is only to find people. Contacting them is done by hand.

Run `guests topics` again for more ideas. It skips topics already in any tab, uses the ones you
ticked as a guide, and never changes existing rows.

The **Examples to check** column comes from the AI's memory, not from a search. Use it to understand
the topic, not as a list of guests.

Each run is one Claude Haiku request. These runs are not counted in `outreach status`.
