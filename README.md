# CreatorOS

**One video. A month of content.**

Give creatorOS one podcast, interview or long talk. It finds the best moments, edits them into vertical videos with captions, writes the posts for each platform and plans a month of content.

## What it does

1. **Takes** a YouTube or podcast URL, or a video upload
2. **Finds** the moments worth posting and says why it picked each one
3. **Edits** them into 9:16 clips: removes pauses, follows or splits the speakers, adds zooms, number cards, a hand-drawn board and sounds
4. **Captions** them word by word, with Hindi in English letters. Key words get a font and colour that fit the topic
5. **Writes** separate copy for Shorts, Reels, LinkedIn and X
6. **Plans** a calendar where you can pause or skip any post

Nothing is published until you approve it. YouTube upload works. Instagram, LinkedIn and X can be connected for later publishing.

## Stack

| Layer | Tech |
| --- | --- |
| App | React + Vite (`frontend/`), served at `/app/` |
| API | FastAPI (`api/main.py`) |
| Models | Gemini for strategy / copy/edit direction |
| Media | FFmpeg, OpenCV, Whisper / faster-whisper |
| Auth | Local accounts by default; optional Supabase + Google |

## How to run the app

Do these steps in order the first time. After that, jump to [Start it again](#start-it-again).

### 0. What you need installed

- Python 3.12 recommended. 3.15 is too new: some packages do not install on it  
- Node.js 18 or newer, only if you change the interface  
- [FFmpeg](https://ffmpeg.org/) on your PATH (`ffmpeg -version` should work)

- A Gemini API key of your own, free from [Google AI Studio](https://aistudio.google.com/apikey)

On Windows, these install everything. Close PowerShell and open it again afterwards:

```powershell
winget install Python.Python.3.12
winget install Git.Git
winget install Gyan.FFmpeg
```

On a Mac, with [Homebrew](https://brew.sh/):

```bash
brew install python@3.12 git ffmpeg
```

Homebrew's FFmpeg cannot draw captions. That is fine: `pip install -r requirements.txt` brings one that can, and the app picks it by itself.

About 8 GB of memory, 4 processor cores and 10 GB of free disk space are enough. No graphics card is needed. The first campaign also downloads the speech model, so it takes longer.

### 1. Open the project

```powershell
git clone https://github.com/2022CS11103/podcast-to-campaign.git
cd podcast-to-campaign
```

### 2. Create a virtualenv and install Python packages

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

macOS/Linux:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 3. Add a `.env` file

In the **repo root** (same folder as `api/`), create `.env`. Do not commit this file.

```
GEMINI_API_KEY=your_key
FRONTEND_URL=http://127.0.0.1:8000/app
```

Optional extras for the clip effects:

```
PEXELS_API_KEY=your_key     # stock video cutaways, free key from pexels.com/api
```

Finished videos and post text are collected in `output/ready_to_post`. With the server closed:

```
python ready.py          # remake the current clips with captions and refresh that folder
python ready.py empty    # empty the output folder (asks first)
```

For background music, put tracks you have the rights to in `assets/music` (see the README there).

You can rotate keys with `GEMINI_API_KEY_1`, `GEMINI_API_KEY_2`, and so on.

Optional - clip quality and speed:

| Setting | Default | What it does |
| --- | --- | --- |
| `WHISPER_MODEL` | `base` | `small` is better for Hinglish or noisy audio, but slower. `tiny.en` is fastest, English only |
| `GEMINI_CAPTION_MODEL` | highlight model | Gemini model that listens to the finished clips and corrects the caption words |
| `WHISPER_LANGUAGE` | auto | Force a language, for example `hi` or `en` |
| `GEMINI_HIGHLIGHT_MODEL` | same as `GEMINI_MODEL` | Use a stronger model only for choosing moments |
| `WHISPER_COARSE_MODEL` | `tiny.en` | Quick first transcript for English uploads over 40 minutes |
| `WHISPER_DEVICE` | `cpu` | `cuda` uses an NVIDIA card, if CUDA libraries are installed |
| `WHISPER_BATCH` | `8` | Audio pieces transcribed together. Lower it if memory runs out |
| `MAX_SCAN_MINUTES` | `180` | How much of a long source to listen to |

For optional Stripe paywall env vars, see **Stripe subscriptions** below.

Optional - YouTube publish:

```
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=
GOOGLE_REDIRECT_URI=http://127.0.0.1:8000/youtube/callback
```

Optional - Instagram / LinkedIn / X connect, plus `OAUTH_TOKEN_ENCRYPTION_KEY`.

Studio login works with email/password with no extra setup. Google sign-in needs `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` in the frontend env, then a frontend rebuild.

### 4. Build the interface (optional)

The built interface is already in `frontend/dist`, so you can skip this step. Build it again after changing anything in `frontend/src`:

```powershell
cd frontend
npm install
npm run build
cd ..
```

### 5. Start the server

From the **repo root**, with the venv still active:

```powershell
$env:PYTHONIOENCODING = "utf-8"
python -m uvicorn api.main:app --port 8000
```

macOS/Linux:

```bash
export PYTHONIOENCODING=utf-8
python -m uvicorn api.main:app --port 8000
```

Leave this terminal running. Do **not** use `--reload` for this pipeline; restart the process after Python changes.

### 6. Open the app

In a browser:

**http://127.0.0.1:8000/app/**

1. Create an account (or sign in).  
2. You land on **Accounts** - connect channels or skip.  
3. Go to **Content**, paste a YouTube/podcast URL or upload a video.  
4. Set how many posts per platform, then generate.  
5. Stay on the processing page until the campaign is ready, then review the Library and Calendar.

Health check: [http://127.0.0.1:8000/health](http://127.0.0.1:8000/health) should return `{"status":"ok"}`.

### Start it again

After the first setup, each session is only:

```powershell
cd podcast-to-campaign
.\.venv\Scripts\activate
$env:PYTHONIOENCODING = "utf-8"
python -m uvicorn api.main:app --port 8000
```

Then open **http://127.0.0.1:8000/app/** again.

### Stripe subscriptions (optional paywall)

CreatorOS gates generation by **campaign length** - the same 14 / 30 / 45 / 60-day options as the campaign picker.

1. Create four recurring Prices in the [Stripe Dashboard](https://dashboard.stripe.com/) (or one yearly that unlocks all).
2. Add to the project `.env`:

```env
BILLING_ENABLED=true
BILLING_ENFORCE=true
STRIPE_SECRET_KEY=sk_test_...
STRIPE_WEBHOOK_SECRET=whsec_...
STRIPE_PRICE_CAMPAIGN_14=price_...
STRIPE_PRICE_CAMPAIGN_30=price_...
STRIPE_PRICE_CAMPAIGN_45=price_...
STRIPE_PRICE_CAMPAIGN_60=price_...
STRIPE_PRICE_CAMPAIGN_14_LABEL=$19/mo
STRIPE_PRICE_CAMPAIGN_30_LABEL=$29/mo
STRIPE_PRICE_CAMPAIGN_45_LABEL=$39/mo
STRIPE_PRICE_CAMPAIGN_60_LABEL=$49/mo
# Optional annual unlock (covers all durations):
STRIPE_PRICE_PRO_YEARLY=price_...
STRIPE_PRICE_PRO_YEARLY_LABEL=$290/yr
# Legacy alias: STRIPE_PRICE_PRO_MONTHLY maps to the 30-day pack
FRONTEND_URL=http://127.0.0.1:8000
BILLING_BYPASS_EMAILS=you@example.com
```

3. Install the SDK: `pip install stripe`
4. Point a Stripe webhook to `POST /webhooks/stripe` for:
   - `checkout.session.completed`
   - `customer.subscription.updated`
   - `customer.subscription.deleted`
   - `invoice.paid`
   - `invoice.payment_failed`
5. Restart Uvicorn. Users pick a pack on **Billing**; Strategy highlights the pack that matches their campaign duration. Generating a longer calendar than the pack allows returns **402**.

Leave `BILLING_ENFORCE` unset while testing (recommended). There is no campaign limit then. With it on, each email gets one free campaign first; `BILLING_FREE_DEMO=false` removes that. Generation stays open; packs can still show as a preview if `BILLING_ENABLED=true`. Checkout and the Strategy paywall only run when **both** `BILLING_ENABLED` and `BILLING_ENFORCE` are on with a real `sk_test_…` / `sk_live_…` key.

### If you change the code

| What you changed | What to do |
| --- | --- |
| `frontend/src/...` | `cd frontend` → `npm run build` → hard-refresh `/app/` |
| Python (`api/`, `scripts/`, `utils/`) | Stop Uvicorn (Ctrl+C) and start it again |

Optional local UI hot-reload (API must already be on port 8000):

```powershell
cd frontend
npm run dev
```

Then open the Vite URL (usually `http://127.0.0.1:5173/app/`). For a single URL that matches production, prefer `npm run build` + Uvicorn.

## Using the studio

1. Sign in - you land on **Accounts** with a 3-step guide  
2. Connect channels (optional) or skip  
3. **Content** - paste a URL or upload a file  
4. Shape counts per platform, then generate  
5. Follow the progress on the Processing page. It stays reachable from **Content** until the campaign is done  
6. Open **Insights** for the summary, chapters and every moment the AI found, or to make a clip from any part of the video  
7. Open **Clip editor** to cut words, move the start and end, change framing, or fix a caption, then render that one clip again  
8. Review the library and **Calendar** - pause a channel or skip a day anytime  

## Trying every feature

Use a 10-15 minute video of people talking. An uploaded HD file works best. Keep the terminal open until the campaign is done.

- [ ] Sign up, then skip Accounts
- [ ] **Content:** add a video, set 2 Reels and 2 Shorts, press Generate
- [ ] **Processing:** open other pages, refresh, and come back to Content. The live progress should still be there
- [ ] **Library:** play every video. Is the moment interesting? Does it start and end at a sensible place?
- [ ] **Captions:** are the words right? Do they match the voice? Do they cover a face?
- [ ] **Clip editor:** cut a few words, fix one caption word, change the key word look, press Render changes
- [ ] **Insights:** is the summary right? Make your own clip from any part
- [ ] **Review:** approve one post, reject one
- [ ] **Calendar:** pause a platform, then resume it
- [ ] **Library:** download a video and copy its caption

For each problem, open a GitHub issue with the page, what you clicked, what you expected, what happened, a screenshot, and the last 10 lines of the terminal. Never include your `.env` file or API key.

Also useful: the length of the video, how long the campaign took, and how many of the clips you would really post.

## Repo map

```
api/                 FastAPI, jobs, clip editor, schedule hold/resume/skip
frontend/            React studio (source + dist)
scripts/ai/          Moment finder, ranker, edit director
assets/              Face model (YuNet, MIT), fonts (Poppins, Caveat Brush, Anton, Archivo Black, Bangers, DM Serif Display, Instrument Serif, OFL)
scripts/video/       Cuts, framing, captions, rendering, quality check
tests/               `python -m pytest tests -q` (needs `pip install pytest`)
scripts/pipeline/    Download, transcribe, highlight scan
config/              Editing rules and platform specs
utils/               Calendar, Gemini client, OAuth
output/              Generated campaigns (gitignored)
```

## Reviewing the code

Start here, in this order:

1. `api/pipeline_runner.py` runs a campaign from start to finish
2. `scripts/pipeline/scan_highlights.py` and `scripts/ai/moment_finder.py` find the moments
3. `scripts/ai/edit_director.py` asks Gemini for an edit plan and checks every value it returns
4. `scripts/video/edit_executor.py` renders the clip. `captions.py`, `effects.py` and `reframe.py` beside it do the parts
5. `api/clip_editor.py` and `frontend/src/editor.jsx` are the manual editor

The tests need no API key and take a few seconds:

```
pip install pytest
python -m pytest tests -q
```

## Honest limits

- Quick speed on an upload over 25 minutes hears at most ten 5-minute slices. A great moment told quietly can be missed. Thorough hears everything  
- Moments are chosen from words and sound. The picture is only used for framing  
- Split screen shows both speakers. It does not detect who is talking  
- You may get fewer videos than planned when a recording has few strong moments  
- Calendar dates are scheduled **plans**, not a daily auto-poster  
- Natural-language “make the intro faster” chat is not in this build
- Caption words can still be wrong. Correct them in the Clip editor
- YouTube sometimes gives only a 360p file, and the clips look soft then. Upload the original file for the best quality

**Before putting this on the internet:** it is built for one person on their own computer. All campaigns share one `output/` folder, one campaign runs at a time, and the server does not verify who is signed in. Anyone who can reach the address can use it and spend your Gemini quota.

**What leaves your computer:** transcript text, and the audio of the chosen clips, go to Gemini. If the local speech model fails, more of the audio is sent to Gemini instead. Search words go to Pexels only when a key is set.

## License

Private project. Ask before reusing.
