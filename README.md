# WhatsApp Song List → Google Slides

A choir posts a song list in WhatsApp; a few minutes later a one-slide-per-song
Google Slides deck and a plain-language verification report are waiting in a
dated Drive folder.

[![tests](https://github.com/PrettyRoxy/whatsapp-song-presentations/actions/workflows/tests.yml/badge.svg)](https://github.com/PrettyRoxy/whatsapp-song-presentations/actions/workflows/tests.yml)

| Generated deck | Evaluation report | Offline demo |
|---|---|---|
| ![Google Slides deck generated from a song list, one song per slide with the lyrics fitted to the template text box](docs/images/deck.png) | ![First page of the PDF evaluation report listing what worked, what needs attention, and next actions](docs/images/report.png) | ![Offline demo preview in a browser showing each slide's lyrics, font size and whether it came from the library or was kept as posted](docs/images/demo-preview.png) |

## Try it in 30 seconds

No Google, WhatsApp or Gemini account needed. The demo runs the real pipeline on
public-domain hymns, with a recorded Gemini reply standing in for the API call.
It requires Python 3.13 and an internet connection to install dependencies.

macOS / Linux:

```bash
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m demo
```

Windows PowerShell:

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m demo
```

Open `demo_output/slides.html` in a browser to see the preview. To use Gemini
instead of the recorded reply, set `GEMINI_API_KEY` and add `--live` to the
demo command.

It writes to `demo_output/`:

- `slides.html` – a preview of the deck (one card per slide, with the fitted font size)
- `evaluation.pdf` – the same report that is uploaded next to real decks
- `content.json` – the validated slide content

Everything after the Gemini call is the production code path: source-text
validation, split-song merging, library expansion, font fitting, the dated
folder name and the PDF report. Only WhatsApp intake and the Drive upload are
left out. A plain-language walkthrough for non-technical users is in
[docs/how-it-works.html](docs/how-it-works.html).

## The problem

Every week someone in the choir posts the songs for Sunday in a WhatsApp group,
and someone else retypes them into a slide deck. Messages are informal: some
songs have full lyrics, some only a first line, numbering is inconsistent, and
the same list is often re-posted with changes. Projected lyrics must be exactly
right – a language model "helpfully" completing a hymn from memory is not
acceptable – and the person running the system is not a developer, so it has to
run unattended and explain itself in plain language.

## How it works

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/how-it-works-dark.svg">
  <img src="docs/images/how-it-works-light.svg" width="882" alt="Five steps from WhatsApp to Google Drive. Listen: watch one group for song lists; messages without a trigger word are ignored. Split: Gemini finds each song and every line is checked; if lines do not match, split on numbers and headings. Complete: missing lyrics come from the library or LRCLIB; without a sure match, keep the posted words and flag them. Build: verse and chorus on each slide with text sized to fit; overlong slides are flagged. Deliver: slides and a PDF report in a dated Drive folder.">
</picture>

1. **Intake.** A receive-only `whatsapp-web.js` listener (Node 22, headless
   Chromium) watches one selected group and queues messages containing
   "song list", "praise and worship" or "service".
2. **Segmentation.** Gemini marks where each song starts and ends (if it is
   busy, the program tries again for several minutes). Python then
   checks the result against the message; if anything was dropped, moved or
   changed, the model's output is discarded and the message is split
   deterministically on numbers and headings.
3. **Merging.** Songs the model split into pieces (same numbered title, or
   neighbouring pieces matching the same library song) are rejoined. Pieces
   under generic headings like "Praise" are left apart.
4. **Library expansion.** A partial song is filled in from song memory first,
   then the Drive library, when a distinctive line or exact title identifies
   a single song. When a song is in the library as both ProPresenter and
   PowerPoint, the ProPresenter copy is used, unless someone corrected the
   lyrics in a deck. Other conflicts and ambiguous versions stay flagged for
   review. A short title ("Majesty") or a misspelled one is used when only one
   library song fits, and the report asks you to check it. The same goes for
   posted lyrics that differ a little from the library (at least 80% the same
   words): the slides show the library wording. A song kept only as one slide
   of a medley or service file is filled in from that slide alone, and flagged.
5. **Songs not in the library.** Gemini names the song (title and artist) from
   the posted lines, and the full lyrics are fetched from the free
   [LRCLIB](https://lrclib.net) database. They are used only when the posted
   lines appear in them with at least 80% the same words (or the posted title names the track),
   and the report flags them as "Found online". If nothing verifies, the posted
   words are kept and flagged. Whenever someone types the full lyrics into a
   flagged slide in Drive, the next run reads that slide back and saves it as a
   learned song, so the song is filled in automatically from then on.
6. **Rendering.** Each verse goes on its own slide, followed by the chorus. A
   chorus stored once (labelled Chorus/Refrain, or repeated in online lyrics) is
   added to every verse slide; a song stored as one block is split after each
   repeat of its chorus. The Slides API cannot autofit text, so each slide's
   font size is computed to fill the template box: lines are wrapped to the box
   width and stacked against its height, so a two-line chorus is large (up to
   72 pt) and a long verse smaller (minimum 12 pt; slides over 24 lines are
   flagged). The constants were fitted to the choir's own reference decks.
   Each hymn is also compared with a free outside hymnal (Open Hymnal, then Timeless
   Truths). Verses it has that the slides do not are listed in the report; slides never change.
7. **Publishing.** The deck and report go into a dated folder, using the date in
   the message heading or, failing that, the coming Sunday.
   A song list makes one deck, named like `12-27-2026 Songs`. A list of only hymns makes
   one deck per hymn, white on black, named like `Hymn 95` (or `Hymn - <title>` when neither
   the library nor the message gives a number). Reports go in a
   `Reports` subfolder. The day after a service, the worker moves its folder to
   `Past Services/<year>`; other folders are never touched.

### Song memory in Google Drive

With `library_folder_id` configured, the worker maintains **Song Memory.json**
directly in the output folder. Anyone with access to that folder may be able
to read the lyrics. Use one publishing worker per folder. The local
`learned_songs.json` mirrors the data and retains pending writes during outages.
The worker skips a Drive write if the memory file is unreadable, ambiguous,
or changed since it was loaded.

After a successful publish, songs that pass the source checks enter memory.
Online matches keep their review flag. Repeated imports, alternate titles and
similar lyrics share one record. If a title points to conflicting lyrics,
the worker keeps the existing record and flags the conflict. Existing
presentations and library files stay in place.

Before publishing, the worker checks the latest revisions of the 50 most
recent song sets for edits. Keep each song on its original slide. Spelling
corrections to a matched song and substantial additions that keep an
unmatched excerpt intact can be learned automatically. For a complete song
that only has the posted text, put **[song complete]** on its own line in
the slide's speaker notes. The next run can then learn it without adding
anything to the projected lyrics. Leave this marker off incomplete excerpts.

## Engineering decisions and trade-offs

**Correctness guarantees over convenience**

- *No invented lyrics.* The model only organises supplied text and, for songs
  missing from the library, names the song; it never writes lyrics. Any line not
  found in the source message, a matched library file, or an online lyric
  record that contains the posted lines is rejected. This costs some recall – a
  short or common first line is never expanded – but a wrong lyric on screen is
  worse than a short one.
- *The library grows from human corrections.* Online lyrics can differ from
  how a church sings a song, so they are flagged, not trusted. A slide a person
  corrected becomes a library song only if it still contains the posted lines,
  so a slide replaced with a different song is not learned.
- *Read-back verification.* After publishing, the saved slides are read back
  from the Slides API and compared with what was intended, so the report
  reflects what is actually in Drive, not what the code tried to write.
- *Idempotent queue, no blind retries.* Messages are deduplicated by WhatsApp
  message ID with a crash-safe handoff from the listener to the worker. A job
  interrupted mid-publish may already have created a deck, so it is held in
  `review` rather than retried automatically; a retry needs
  `--acknowledge-duplicate-risk`.
- *Revisions never overwrite.* Another list for the same service date makes a new
  deck in the same folder and leaves the old one's contents alone. The old deck then moves to the Drive
  trash, unless someone edited it: then it stays, so no hand-made change is lost.
- *Honest reporting.* Every deck gets a PDF covering what worked, what needs
  attention (with song and slide numbers) and next actions, grouped by cause.

**Low-memory cloud deployment.** The listener and worker run in one Docker
container on a 1 GB Azure for Students VM with swap. Chromium is launched with
low-memory flags, Python processes jobs sequentially, and all state lives on a
mounted `/data` volume so the container can be rebuilt freely. Scale-to-zero
hosts are not an option because the WhatsApp session must stay connected.

**Why receive-only.** The WhatsApp client is unofficial and carries
account-restriction risk. Never sending anything keeps that risk and the blast
radius of a bug minimal: the worst case is a missing or wrong deck in Drive,
never a message to the group. Results are delivered through Drive instead.

## Tech stack

- **Python 3.13** – pipeline, queue worker, library import, report rendering
  (`google-api-python-client`, `reportlab`, standard-library `sqlite3`/`urllib`)
- **Google Gemini API** – song segmentation only
- **Google Slides and Drive APIs** – template copy, publishing, library reads
- **Node.js 22** – `whatsapp-web.js` listener with headless Chromium
- **SQLite** – durable job queue and revision history
- **Docker** on an Azure for Students Linux VM; GitHub Actions for CI

## Project layout

| Path | Responsibility |
|---|---|
| `app/whatsapp_group/` | Linked-device pairing, group selection, receive-only intake |
| `app/background_processing/` | Durable SQLite queue, worker, Windows scheduled tasks |
| `app/song_processing/` | Song segmentation checks, split-song merging, `.pptx`/`.pro` library import, matching and expansion, online lyrics lookup, learning from corrected decks |
| `app/presentation_creation/` | Main pipeline, Google Slides publishing and font fitting, service date, revision history |
| `app/evaluation_reports/` | Plain-language findings and PDF rendering |
| `config/` | Files you edit: `slide_rules.toml` (rules for every deck), `hymn_rules.toml` (hymn layout rules) and `google_settings.example.json` (settings template) |
| `tests/` | All Python and Node tests |
| `demo/` | Offline demo with sample message, sample library and recorded Gemini reply |
| `deploy/` | Container entrypoint, Azure provisioning and redeploy scripts, cloud guide |
| `docs/` | Non-technical walkthrough and screenshots |

## Testing and CI

```bash
python -m unittest discover     # 184 Python tests
npm test                        # 13 Node tests for the listener
ruff check .
```

Tests use fakes for Gemini, Google APIs and WhatsApp, so they run offline.
[GitHub Actions](.github/workflows/tests.yml) runs four jobs on every push and
pull request: **lint** (ruff), **test** (Python under `coverage`, with the total
written to the job summary, plus the Node tests), **demo** (runs
`python -m demo` and uploads `demo_output/` as a downloadable artifact), and
**docker** (builds the production image).

## Deployment

The app runs 24/7 as a single container. [deploy/CLOUD.md](deploy/CLOUD.md)
covers provisioning the VM (`deploy/azure-provision.sh`), moving state from a
local install, pairing WhatsApp once, and redeploying with one command
(`deploy/deploy.sh`). The image includes a Docker `HEALTHCHECK`
(`deploy/healthcheck.py`).

## Local setup (Windows)

Requirements: Python 3.13, Node.js 22.12+, a Google Cloud project with the Drive
and Slides APIs enabled and a Desktop app OAuth client, and a Gemini API key.
The computer must stay awake and online while processing.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm ci
[Environment]::SetEnvironmentVariable('GEMINI_API_KEY', '<key>', 'User')   # then open a new terminal
```

1. Save the Desktop OAuth client as `credentials.json`.
2. Convert your slide design to Google Slides. In a copy, put `{{LYRICS}}` in
   the lyric text box of exactly one slide (optional: `{{SECTION}}`, `{{TITLE}}`).
3. Copy `config/google_settings.example.json` to `google_settings.json` in the
   project root and fill in the template, output folder and library folder IDs. `"online_lyrics": false`
   turns off the online lyrics lookup.
4. First publish (opens Google sign-in once and creates `token.json`):
   `.\.venv\Scripts\python.exe -m app.presentation_creation.pipeline --message-file .\message.txt --publish`
5. WhatsApp intake (optional): run `app.whatsapp_group.whatsapp_runner` with `pair`,
   then `groups`, then `select <GROUP_ID>`.
6. Background tasks: `.\app\background_processing\windows_runner.ps1 -Action Install`
   and the same with `-Component WhatsApp`.

**Everyday use.** Post a list containing "song list", "praise and worship" or "service"
with the service date in the first line, such as `Sunday 13 December Song List` (without a
date it is for the coming Sunday). Another list for the same date updates that service's deck; a list of only hymns has
its own decks, one per hymn. Check progress with
`python -m app.background_processing.unattended status` and
`python -m app.whatsapp_group.whatsapp_runner status`. A job in `review` may already
have produced output; check Drive before running
`retry <id> --acknowledge-duplicate-risk`.

**Slide rules.** [config/slide_rules.toml](config/slide_rules.toml) holds the written
rules for every deck: text sizes, when the report calls a slide crowded, skipping messages
that have a trigger word but no songs, and moving a service's older decks to the Drive
trash when a changed list makes a new one. A deck someone has edited is never trashed.

**Hymn rules.** [config/hymn_rules.toml](config/hymn_rules.toml) holds the written rules for hymn
slides: the "Chorus" heading (verses have none, but can), when a long chorus moves to its own
slide, and the closing "Amen". They apply to numbered hymn files and to songs the message calls
a hymn. Edit a value there to change every hymn; the lyrics themselves never change.

**Trigger words.** `python -m app.whatsapp_group.whatsapp_runner keywords` lists them;
`keywords add WORD` adds one and asks the running listener to look back through
the selected group (up to 1000 recent messages, only those posted since the
group was selected). Matches are queued and anything already queued is skipped,
so a list posted before its word was added still gets a deck. `keywords remove
WORD` and `backfill` (look back again) are also available; on the server, run
them as `docker compose exec songs /app/deploy/entrypoint.sh keywords add WORD`.

## Limitations

- The library importer reads PowerPoint (`.pptx`/`.pptm`) and ProPresenter
  (`.pro`) files with **typed** lyric text. Slides stored as pictures, legacy
  `.ppt`, and Word documents are skipped (no OCR).
- Service or medley decks that hold several songs are recognised when a
  standalone copy of the song also exists. A medley that is the *only* copy of a
  song and is named after it can still be expanded whole; keep each song in its
  own file, or move service decks out of the library folder.
- Two unnumbered pieces under a generic heading that are not in the library
  cannot be known to belong together and become two slides. Numbering songs
  avoids this.
- WhatsApp access uses the unofficial `whatsapp-web.js` linked-device client,
  which can break with WhatsApp changes and carries account-restriction risk.
- Follow-up messages are only picked up if they contain a trigger phrase.
- Checks confirm source coverage and saved text, not lyric correctness or visual
  fit. Review every presentation before use.
- Online lyrics come from LRCLIB, a community database that is strongest on
  recorded songs; hymns, choruses and local songs may be missing, and found
  lyrics may differ from your church's version. Learning only happens for decks
  whose slide order is unchanged and only after someone edits the flagged slide.
- With `SONG_HEARTBEAT_URL` set, the server's health status is sent to Healthchecks.io every minute.
- With `SONG_ALERT_URL` set, a failed job's number and a general reason are sent to Healthchecks.io.
- Message text is sent to Gemini; for unmatched songs, the first posted line and
  the song name Gemini suggests are sent to lrclib.net; presentations and
  reports are stored in your Google Drive.

## Private files – never commit or share

`credentials.json`, `token.json`, `google_settings.json`, `.env`,
`presentation_history.sqlite3`, `song_library_cache.json`, `learned_songs.json`, `runtime/` (queue,
logs and the WhatsApp linked session) and `data/` (the cloud state volume). All
are excluded by `.gitignore`.

## License

[MIT](LICENSE)
