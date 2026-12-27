# Outreacher

**Name a subject, and get podcast guests worth inviting, with the proof beside each name.**

You type something like `guests topics "infrastructure"`. The program searches the web, opens the pages it finds, looks for
people with a real story to tell, and checks what those pages say about them. The results land in a Google Sheet, with
the sentence and link behind each claim.

You don't need to know how to code. You need to be able to copy a command, paste it into a terminal and press Enter.

> **Good to know first:** this project is paused and shared for anyone who wants to use it or experiment. It works, but
> it isn't perfect: when we compared them, asking Claude to search directly found better guests. Check every name yourself
> before you invite anyone. It was also built for a show in India, so it searches for people in India and shows costs in rupees.

- [Our story](docs/our-story.md): why we built it, what we tried and what we learned.
- [Developer guide](docs/developer-guide.md): how it works, known problems and experiments to try.

## What you need

| | Why | Cost |
| --- | --- | --- |
| A computer with Python 3.10 or newer | Runs the program | Free |
| A Claude API key | The AI that reads pages and judges people | Prepaid. $5 is plenty to start |
| A Google account | Your results appear in a Google Sheet | Free |
| A Brave Search key (optional) | Makes each search about half the price | $5 of free credit a month, as of December 2026 |

Our last run found 3 topics and cost about ₹69 (under $1). Every run shows its cost and stops at a limit you choose.

Setup takes about an hour, and you do it once. We use the program on Ubuntu Linux. The Mac and Windows commands below should
work too, but we haven't tested them.

## Set it up

### 1. Install the program

Open a terminal. On Windows, open **Command Prompt**, not PowerShell. On a Mac, open **Terminal**.

**Ubuntu**

```bash
sudo apt update
sudo apt install -y python3 python3-venv python3-pip git
git clone https://github.com/FoxSinOfGreed1729/Outreacher.git
cd Outreacher
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

**Mac.** First install [Python](https://www.python.org/downloads/). If your Mac offers to install developer tools when you
run `git`, accept, then run the command again.

```bash
git clone https://github.com/FoxSinOfGreed1729/Outreacher.git
cd Outreacher
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
```

**Windows.** First install [Python](https://www.python.org/downloads/) and [Git](https://git-scm.com/downloads).

```bat
git clone https://github.com/FoxSinOfGreed1729/Outreacher.git
cd Outreacher
py -m venv .venv
.venv\Scripts\activate
pip install -e .
```

Now run `guests --help`. If you see a list of commands, it worked.

> **Each time you open a new terminal**, go back to the folder with `cd Outreacher` and run the `activate` line again.
> You'll see `(.venv)` at the start of the line when it's on.

### 2. Get a Claude API key

An API key is a password that lets the program use Claude and charges your account. A normal Claude subscription doesn't include one.

1. Sign in at <https://platform.claude.com>.
2. Open **Billing**, click **Buy credits** and add $5. Leave auto-reload off, so you can't spend more than you've loaded.
3. Open **API keys** and click **Create key**. If it asks where you'll use the key, choose **Somewhere else**.
4. Copy the key straight away. You only see it once.

### 3. Put the key in a file called `.env`

Make the file by copying the example:

```bash
cp .env.example .env         # on Windows: copy .env.example .env
```

Open it with `nano .env` on Ubuntu, `open -e .env` on a Mac, or `notepad .env` on Windows. Paste your key right after
`ANTHROPIC_API_KEY=`, with no spaces. Leave `GEMINI_API_KEY` empty. Save and close. In nano, that's Ctrl+O, Enter, Ctrl+X.

If you have a [Brave Search key](https://api-dashboard.search.brave.com), paste it after `BRAVE_API_KEY=`. Otherwise leave that
empty, and the program uses Claude's own web search.

### 4. Let the program use Google Sheets

This is the longest step. You're making your own small Google app, which only you use, so nobody else gets access
to your account.

1. Go to <https://console.cloud.google.com>, sign in and create a project named `outreacher`.
2. Open **APIs & Services > Library**. Search for **Google Sheets API** and click **Enable**. Do the same for **Gmail API**.
3. Open **Google Auth Platform** (it may be called **OAuth consent screen**) and click **Get started**:
   - App name: `Outreacher`. Support email: your email.
   - Audience: **External**.
   - Contact email: your email. Accept the policy and click **Create**.
4. Under **Audience**, leave the status as **Testing**. Under **Test users**, click **Add users** and add your own Gmail address.
5. Under **Data access**, click **Add or remove scopes** and add these two:
   - `https://www.googleapis.com/auth/spreadsheets`
   - `https://www.googleapis.com/auth/gmail.modify`
6. Under **Clients**, click **Create client** and choose **Desktop app**. Name it `outreacher`, click **Create**, then
   **Download JSON**. Do this straight away, because Google shows the secret only once.
7. Move the downloaded file into the `Outreacher` folder and rename it to exactly `credentials.json`.

> **Why does it ask for Gmail?** This repository also holds an older program, `outreach`, that sends emails, and the two share
> one sign-in. `guests` never reads or sends email. If you'd rather not allow it, skip Gmail in steps 2 and 5, and delete the
> line containing `gmail.modify` inside `SCOPES = [` in `outreach/google_auth.py` before you sign in.

### 5. Sign in and create your Sheet

```bash
outreach login               # a browser opens: pick your account and click Allow
guests new-sheet             # creates your Sheet and prints its link
guests check                 # tests every connection, for a rupee or two
```

Google warns that the app isn't verified. That's expected, because it's your own app. Click **Continue**.

When `guests check` ends with **Everything works**, you're ready. The Google sign-in lasts 7 days. After that, run `outreach login` again.

## Find your first guests

1. **Describe your show.** Open the Sheet and fill in the **About the show** tab: what the show covers, who listens, what the host
   likes and what to avoid. The AI reads this before every search, so clear notes give better guests.
2. **Say who you're looking for.** In the **Niche map** tab, type a niche and a kind of person on an empty row, for example
   `Infrastructure` and `Engineers who built bridges in remote places`. Tick **Pick** beside it. Up to 4 kinds works best.
3. **Search.** This takes several minutes. `--limit` stops the run at about that many rupees.
   ```bash
   guests topics "infrastructure" --limit 150
   ```
4. **Read the results.** The niche gets its own tab. Each row has a topic, the best person found for it, their story, the proof and
   what to check first. Tick **Pick** on the ones you like.

Two more commands exist, but we've only tested them offline, so expect surprises:

- `guests map "infrastructure"` suggests kinds of people for step 2.
- `guests deeper` takes your ticked topics and finds fuller profiles and more people.

The [`guests` guide](guestfinder/README.md) covers every command and option, and how people are checked.

## If something goes wrong

| You see | What to do |
| --- | --- |
| `guests: command not found`, or `not recognized` | Go to the `Outreacher` folder and run the `activate` line from step 1 |
| `credentials.json not found` | Check the file's name and that it's in the `Outreacher` folder. Windows can hide a second ending, such as `credentials.json.json` |
| `Not signed in to Google yet`, or `sign-in has expired` | Run `outreach login` |
| `Access blocked` in the browser | Add your Gmail address under **Test users**, in step 4 |
| `No Sheet yet` | Run `guests new-sheet` |
| A Claude error about the key or credit | Check the key in `.env` and your balance at <https://platform.claude.com> |
| `Nothing is ticked` | Tick **Pick** in the **Niche map** tab |

Still stuck? Copy the error into Claude or another AI and ask what it means. **Remove any keys first.**

## Keep these private

`.env`, `credentials.json` and `token.json` work like passwords. Never share them or paste them into a chat. Git is already set to
ignore them. If a Claude key ever leaks, delete it at <https://platform.claude.com> and make a new one.

The program collects public information about real people. Use it fairly, and follow the privacy rules where you live.

## What's in this repository

| Folder | What it is |
| --- | --- |
| `guestfinder/` | The `guests` program described here ([guide](guestfinder/README.md)) |
| `outreach/` | The older program, which finds guests and also emails them ([guide](outreach/README.md)). `guests` uses parts of it, so keep it |
| `docs/` | [Our story](docs/our-story.md) and the [developer guide](docs/developer-guide.md) |
| `tests/` | Tests that run offline, without keys or cost |

## License

[MIT](LICENSE): use it, change it and share it, as long as you keep the license notice.
