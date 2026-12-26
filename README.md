# Outreacher (pilot)

Outreacher finds podcast guests and invites them by email. You describe the kind of guest you want, and it does the rest:

1. It finds candidates through Google.
2. It vets each one using their public pages.
3. It lists everyone it found in a Google Sheet, and the host picks who they like.
4. It emails the people you approve, from your own Gmail, and sends polite follow-ups.
5. It reads every reply and answers the routine ones itself.

It alerts you only when someone says **yes** or when a reply needs a person to deal with it.

This version is built for the first pilot: 5 niches, 10 guests each, 50 emails in total.

---

## How it works

```
Briefs (Sheet) -> Planner (Claude) -> Finder (Gemini + Google)
   -> Profile lookup (Gemini + Google) -> Vetter (Claude reads pages)
   -> All found tab -> the host picks -> Candidates tab -> you tick Approve
   -> Writer adds one personal line -> Sender (Gmail, 15/day, 20-40 min apart)
   -> Follow-ups on day 4 and day 9 -> Reply handler -> alerts to you
```

| Part | Tool | What it does |
| --- | --- | --- |
| Planner | Claude Haiku 5.5 | Turns each niche brief and the Taste tab into a guest profile and 30 varied Google searches |
| Finder | Gemini 3.5 Flash-Lite with Google Search | Runs the searches and lists named people, with the pages they appear on. If a company turns up without a name, it searches for who founded or leads it (up to 20 companies) |
| Profile lookup | Gemini with Google Search | For everyone found, searches their name and company for the company website, their LinkedIn link (from search results only; LinkedIn is never opened), interviews and articles, and a published email |
| Company-site check | Plain code, plus a small Claude call only when the name is found | For everyone not yet confirmed, downloads the company's homepage and its About, Team, Leadership and News pages, and looks for the person's name. If the page shows their role, they become Confirmed, with the page as evidence. An email written there is kept if it's clearly theirs |
| Vetter | Claude Haiku 5.5 with web fetch | Opens the best of those pages, writes a short description and an episode idea, and gives a score from 0 to 100 for how well they match the host's taste. The score is only a guide. Separately says how much it could confirm, and lists anything you should check. Only a clear mismatch with the brief, or a mixed-up identity, leads to a rejection. Past podcasts are shown as information, not required |
| Email check | Plain code | Downloads the page and confirms the email is really written on it. Unconfirmed emails are never used |
| Writer | Claude Haiku 5.5 | Writes a respectful greeting ("Dr. Sharma") and one sentence about something real the person did. Everything else is your template |
| Sender | Gmail API | Sends one email at a time, 10 AM to 6 PM India time, at most 15 a day |
| Reply handler | Claude Haiku 5.5 plus fixed rules | Sorts each reply and acts on it (see below) |
| Alerts | Gmail (Telegram optional) | Emails you "CLEAN YES: ..." or "NEEDS YOU: ..." |

### What happens to replies

| Reply | What the program does | Alerts you? |
| --- | --- | --- |
| Clean yes, or a request for a call | Sends your short holding reply, stops follow-ups | **Yes, at once** |
| Looks like a yes but the AI is unsure | Sends nothing | Yes |
| Question | Answers only from your Fact sheet. A second AI check reviews the answer before it's sent | Only if the Fact sheet doesn't cover the question |
| Busy, try later | Thanks them and sends one nudge on the date they gave | No |
| No | Sends your thank-you template and closes the conversation | No |
| Please don't email me | Closes quietly and never emails them again | No |
| Referral ("write to my colleague...") | Thanks them and adds the colleague to Candidates. Once you approve, the colleague gets an invitation that mentions who referred them | Only if no email was given |
| Out of office | Moves the next follow-up to after they return | No |
| Bounce | Marks the address as bad | No |
| Anything unclear (confidence below 0.85) | Sends nothing | Yes |

There are a few more safety rules:

- Any reply stops the automatic follow-ups to that person.
- If you reply in a thread yourself from Gmail, the program steps back and never writes to that person again on its own.
- After 3 automatic replies to the same person, everything from them goes to you.

---

## What it costs

| Item | Cost |
| --- | --- |
| Claude API (planning, vetting, writing, replies) | Most of the cost. The first Corporate run (56 people) was estimated at $0.50 to $1. A run now finds perhaps two to three times as many people, so expect roughly $1 to $3 per niche |
| Gemini API | Searches are free up to 5,000 a month, so you pay only for tokens: about $1 to $2 |
| Gmail, Google Sheets, Google Cloud | Free |
| **Upfront** | Load $5 of Claude credit and the minimum Gemini prepayment (₹500). Most of it will be left over |

`outreach status` shows the estimated spend so far.

---

## Setup on Ubuntu (about 1 to 2 hours, once)

### 1. Install Python and get the code

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git
python3 --version            # needs 3.10 or newer (Ubuntu 22.04+ is fine)

git clone https://github.com/FoxSinOfGreed1729/Outreacher.git
cd Outreacher
python3 -m venv .venv
source .venv/bin/activate    # run this line every time you open a new terminal
pip install -e .
outreach --help              # should list the commands
```

_-----JUST FOR MY SETUP----_

```bash
cd Projects
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git
python3 --version            # needs 3.10 or newer (Ubuntu 22.04+ is fine)

git clone git@github.com:FoxSinOfGreed1729/Outreacher.git
cd Outreacher
python3 -m venv .OutreacherVenv
source .OutreacherVenv/bin/activate    # run this line every time you open a new terminal
pip install -e .
outreach --help              # should list the commands
```

### 2. Get a Claude API key

1. Sign in at <https://platform.claude.com>.
2. Open **Billing**, click **Buy credits**, and add $5. Leave auto-reload off so spending can't go past what you've loaded. $5 covers the whole pilot.
3. Open **API keys** and click **Create key**.
4. When asked where you'll use the key, choose **Somewhere else**, even though the program runs on your laptop. The other option signs you in without a key, but this program needs one.
5. Name the key `outreacher-pilot` and copy it straight away. Claude shows the full key only once.

### 3. Get a Gemini API key

1. Sign in at <https://aistudio.google.com> with your Google account.
2. Click **Get API key**. You can use the default key AI Studio creates (for example `OutreacherPilot`), or click **Create API key**. Copy it.
3. Next to the key's project, click **Set up billing**, choose India, add a payment method, and prepay the minimum, which was ₹500 in December 2026. The paid tier keeps your prompts out of Google's product training and gives higher rate limits.
4. Check that the key's project shows **Paid tier** in AI Studio. The Google searches this program runs don't work on the free tier.

### 4. Add your keys and settings

```bash
cp .env.example .env
cp config.example.yaml config.yaml
nano .env                    # paste both keys after the = signs, then Ctrl+O, Enter, Ctrl+X
```

In `config.yaml`, set `alert_email` if you want alerts sent somewhere other than the sending Gmail. The other defaults match the pilot plan.

### 5. Let the program use your Gmail and Google Sheets

Sign in to each Google site below with **the Gmail account that will send the emails**.

1. Go to <https://console.cloud.google.com> and create a project named `outreacher`.
2. Open **APIs & Services > Library**. Search for **Gmail API** and click **Enable**. Do the same for **Google Sheets API**.
3. Open **Google Auth Platform** (it may be called **OAuth consent screen**) and click **Get started**:
   - App name: `Outreacher pilot`. Support email: your email.
   - Audience: **External**.
   - Contact email: your email. Accept the policy and click **Create**.
4. Under **Audience**, leave the status as **Testing**. Under **Test users**, click **Add users** and add your sending Gmail address.
5. Under **Data access**, click **Add or remove scopes** and add:
   - `https://www.googleapis.com/auth/gmail.modify`
   - `https://www.googleapis.com/auth/spreadsheets`
6. Under **Clients**, click **Create client** and choose **Desktop app** as the type. Name it `outreacher-cli` and click **Create**, then **Download JSON**.
7. Move the downloaded file into the `Outreacher` folder and rename it `credentials.json`:
   ```bash
   mv ~/Downloads/client_secret_*.json ./credentials.json
   ```

### 6. Sign in and create the Sheet

```bash
outreach login               # a browser opens: pick your Gmail and click Allow
outreach init-sheet          # creates "Guest outreach pilot" in your Google Drive
```

Google will warn that the app isn't verified. That's expected for your own app in Testing mode. Click **Continue**.

The sign-in lasts **7 days**. When it expires, the program tells you to run `outreach login` again.

### 7. Fill in the Sheet

Open the link `init-sheet` printed. Then fill in each tab:

- **Fact sheet:** replace every `FILL IN` line. The program won't send anything until they're all filled. These are the only facts the AI may use when it answers questions.
- **Templates:** edit the emails to sound like you. Keep the `{placeholders}`. `{personal_line}` is the one sentence the AI writes for each person.
- **Briefs:** starter briefs for the 5 pilot niches are already there. Make them sharper if you like, especially the **Exclude** column.

### 8. Send yourself a test

```bash
outreach test --to your.other.address@gmail.com
```

Then:

1. Reply to the test email from that other address. Try "Yes, happy to join, call me Tuesday".
2. Run `outreach check`.
3. You should get a holding reply in the thread, and a **CLEAN YES** alert.

---

## Running the pilot

The pilot runs in four stages. After stage 2, the host picks people and you check the emails. Nothing is sent before that. Stage 4 runs on its own.

### Stages 1 and 2: find and vet (no emails)

```bash
source .venv/bin/activate    # or your own venv name
outreach niches                     # list niches and their short codes
outreach find --niche CORP          # one niche, by the Code column in the Briefs tab
outreach find --niche CORP,DEF      # several niches
outreach find --all                 # or every niche in the Briefs tab (several hours)
```

`outreach find` never sends email. It searches Google, vets each person by reading their public pages, and ends with a summary per niche. It never chooses anyone: that is the host's job.

- **Taste tab:** what the host looks for, in plain sentences. The searches and the score follow it. Edit it whenever you learn something new. Put a niche code in the first column to apply a row to one niche only, or leave it empty for all.
- **All found tab:** everyone found, in the order they were found, with a description, an episode idea, links, and what to check.
- **Candidates tab:** only the people the host picked.

### The host picks

In **All found**, the host fills in two columns:

| Column | What it's for |
| --- | --- |
| His pick | **Yes** moves the person to Candidates, whatever their score. **No** means not interested. Empty means not decided yet, and is never treated as a no |
| Why (his words) | Optional, but a few words here teach the program the most |

Run `outreach sync` to apply the picks. Changing a Yes, or clearing it, takes the person out of Candidates again unless they were already emailed.

The last column, **Score (guide only)**, is the AI's guess at how much the host would like someone. It decides nothing. The picks and reasons guide every later search. To also update the scores of people still undecided, run `outreach rescore --niche CORP`. It costs very little, because it opens no pages and runs no searches.

The score and the verification are separate on purpose. The **Verified** column says how much we could confirm, and **To check** lists what to look up (for example "Confirm she is still CEO"). If our search found no LinkedIn, the cell says "Not found by search: please check". That is a gap in our search, not a mark against the person.

To confirm already-vetted people on their company websites without vetting them again, run `outreach confirm --niche CORP` (almost free). `outreach find` does this step by itself.

To vet the same niche again after a change, add `--revet`. People the host picked are left as they are. To also redo the searches, add `--replan`.

### Your review: approve, and check the email

In the **Candidates** tab, each row has:

| Column | What it's for |
| --- | --- |
| Fit score, Verified | The AI's guess at how much the host would like them, and how much could be confirmed from pages the vetter opened |
| Background | Role, the vetter's reasoning, key facts, media exposure, and who else at the company could speak if they can't |
| To check | Things the vetter couldn't confirm, and sharp questions worth checking before you approve |
| Approve | Tick to allow this person to be emailed. Leave it unticked to skip them |
| Your reason (approve or not) | Optional note on why. It's saved so later versions can learn your taste |
| Email preview | The exact email they'll get, subject line first. **Edit it here to change what is sent** |
| Email, LinkedIn, Website, Evidence | The confirmed address, links and sources. People without an email get a LinkedIn draft to send by hand |

Then run:

```bash
outreach sync                # saves the picks, your ticks, reasons and edited emails; refreshes the Sheet
outreach refresh             # same, but never uses AI: only fills your latest Fact sheet and template into the previews
```

Edit an email **before** you tick Approve, then run `outreach sync`. That way the edited version is the one that goes out. Nobody gets a first email without your Approve tick, including people suggested through a referral.

### Stages 3 and 4: send, and handle replies

```bash
outreach run                 # sends approved emails, follows up, answers replies; leave it open
```

`outreach run` keeps going until you press **Ctrl+C**. Your laptop needs to be on for it to send emails and catch replies, so start it each morning.

- All 50 first emails go out over about 4 days, and follow-ups continue for about 9 days after that.
- Replies are handled automatically, as described above, and you're alerted for every yes.
- It re-reads the Sheet every 10 minutes, so new approvals are picked up while it runs.

Useful commands while it runs, in a second terminal:

```bash
outreach status              # how many emailed, replied, said yes; spend so far
outreach find --niche HIST --replan   # redo one niche with fresh searches
```

The **Activity** tab of the Sheet lists every reply and what the program did about it.

---

## Troubleshooting

| Message | What to do |
| --- | --- |
| `Run: outreach login` | The weekly Google sign-in expired. Run `outreach login` |
| `Fill in these rows of the Fact sheet tab first` | Replace the remaining `FILL IN` text in the Sheet |
| `Claude rejected the API key` | Check `ANTHROPIC_API_KEY` in `.env` and your credit balance |
| `Gemini search failed` | Check `GEMINI_API_KEY` in `.env` and that billing is set up in AI Studio |
| `Unknown setting(s) in config.yaml` | A setting name is misspelled; compare it with `config.example.yaml` |
| Anything else | Run the same command with `-v` for full details |

Keep `.env`, `credentials.json` and `token.json` private. They're listed in `.gitignore`, so they'll never be uploaded to GitHub.

---

## Code map

| File | What's in it |
| --- | --- |
| `outreach/cli.py` | The `outreach` command and its subcommands |
| `outreach/pipeline.py` | Runs each step. A future GUI would call this same class |
| `outreach/finding.py` | Planner, Finder and duplicate merging |
| `outreach/taste.py` | What the host looks for, learned from the Taste tab and their picks |
| `outreach/vetting.py` | Vetter, contact finder and the email check |
| `outreach/emailing.py` | Templates, Writer and Sender (pacing and follow-ups) |
| `outreach/replies.py` | Reply sorting, the safety rules (`decide`) and the actions |
| `outreach/alerts.py` | Alert emails and optional Telegram |
| `outreach/sheet.py`, `sync.py` | Google Sheet tabs, starter content and syncing |
| `outreach/gmail.py`, `google_auth.py` | Gmail sending and reading, Google sign-in |
| `outreach/llm.py` | Claude and Gemini wrappers with spend tracking |
| `outreach/db.py` | The local SQLite database (`outreach.db`) |
| `outreach/config.py` | Loads `config.yaml` and `.env` |
| `tests/` | Offline tests with fake Gmail and AI (`pip install pytest`, then `pytest`) |

## Upgrades after the pilot

1. Use Sonnet for borderline vetting scores.
2. Add Claude web search as a second search engine to cross-check results.
3. Have Gemini watch a video of each guest to judge how they speak.
4. Send from your own domain.
5. Run on an always-on server.
6. Build a web GUI on top of `pipeline.py`, with sign-in for other users.
