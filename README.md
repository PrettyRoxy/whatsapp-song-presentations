# WhatsApp Song List → Google Slides

Turns choir song-list messages posted in a WhatsApp group into styled, editable
Google Slides presentations, with a plain-language PDF report explaining what was
verified and what still needs a person to check.

The WhatsApp connection is **receive-only**: it never sends messages, replies, or
links back to the group.

## How it works

```mermaid
flowchart TD
    A[Text posted in the selected WhatsApp group] --> B{Right group, after activation,<br/>contains a trigger phrase?}
    B -- no --> X[Ignored]
    B -- yes --> C[Durable local queue<br/>deduplicated by WhatsApp message ID]
    C --> D[Background worker, one job at a time]
    D --> E[History check: duplicate, update, or new set]
    E --> F[Gemini splits the message into songs and sections]
    F --> G[Python validates: every lyric line must come from the message]
    G --> H[Match songs against the PowerPoint / ProPresenter library]
    H --> I[Copy the Slides template and insert lyrics]
    I --> J[Read back saved slides, upload PDF evaluation report]
    J --> K[Record revision history]
```

- **No invented lyrics.** The model only organises supplied text; output not found
  in the message is rejected. Songs are expanded only from a single reliable
  library match. Unknown, conflicting, or ambiguous songs keep the supplied words
  and are flagged.
- **Honest reporting.** Each presentation gets a PDF covering what worked, what
  needs attention (with song and slide numbers), and next actions. A short
  summary goes into the first slide's speaker notes.
- **Safe operation.** Crash-safe intake handoff, unique message IDs, sequential
  processing, interrupted jobs held for review rather than retried blindly, and
  revisions saved as new decks instead of overwriting old ones.

## Project layout

| Folder | Responsibility |
|---|---|
| `whatsapp_group/` | Linked-device pairing, group selection, receive-only intake |
| `background_processing/` | Durable SQLite queue, worker, Windows scheduled tasks |
| `song_processing/` | Song segmentation, PowerPoint `.pptx` and ProPresenter `.pro` import, matching and expansion |
| `presentation_creation/` | Main pipeline, Google Slides publishing, revision history |
| `evaluation_reports/` | Plain-language findings and PDF rendering |

Settings, credentials, history, cache and `runtime/` stay in the project root and
are excluded from version control.

## Run it in the cloud (laptop can be off)

The app ships as a Docker container that runs the worker and WhatsApp listener
24/7 on any Linux server. See [deploy/CLOUD.md](deploy/CLOUD.md).

## Requirements (local Windows setup)

- Windows, with the computer awake, online and signed in while processing
- Python 3.13 and Node.js 22.12+
- A Google Cloud project with the Drive and Slides APIs enabled and a Desktop app
  OAuth client
- A Gemini API key

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm ci
```

1. **Gemini key** – store it for your Windows user (never in source):
   ```powershell
   [Environment]::SetEnvironmentVariable('GEMINI_API_KEY', '<key>', 'User')
   ```
   Open a new terminal afterwards.
2. **Google OAuth** – save the Desktop OAuth client as `credentials.json`.
3. **Template** – convert your slide design to Google Slides. In a copy, put
   `{{LYRICS}}` in the lyric text box of exactly one slide (optional:
   `{{SECTION}}`, `{{TITLE}}`).
4. **Settings** – copy `google_settings.example.json` to `google_settings.json`
   and fill in the template, output folder, and library folder IDs.
5. **First publish** (opens Google sign-in once and creates `token.json`):
   ```powershell
   .\.venv\Scripts\python.exe -m presentation_creation.pipeline --message-file .\message.txt --publish
   ```
6. **WhatsApp intake** (optional):
   ```powershell
   .\.venv\Scripts\python.exe -m whatsapp_group.whatsapp_runner pair
   .\.venv\Scripts\python.exe -m whatsapp_group.whatsapp_runner groups
   .\.venv\Scripts\python.exe -m whatsapp_group.whatsapp_runner select <GROUP_ID>
   ```
7. **Background tasks**:
   ```powershell
   .\background_processing\windows_runner.ps1 -Action Install
   .\background_processing\windows_runner.ps1 -Component WhatsApp -Action Install
   ```

## Everyday use

Post a song list in the selected group containing `song list` or
`praise and worship`, with a unique first line such as
`Sunday 13 December Song List`. The first line identifies the set; reusing a
heading is treated as an update to that set.

```powershell
.\.venv\Scripts\python.exe -m background_processing.unattended status
.\.venv\Scripts\python.exe -m whatsapp_group.whatsapp_runner status
.\background_processing\windows_runner.ps1 -Action Status
```

A job in `review` may already have produced output; check Drive before running
`retry <id> --acknowledge-duplicate-risk`.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover
npm test
```

## Limitations

- The library importer reads PowerPoint (`.pptx`/`.pptm`) and ProPresenter
  (`.pro`) files with **typed** lyric text. Slides stored as pictures, legacy
  `.ppt`, and Word documents are skipped (no OCR).
- Service or medley decks that hold several songs are recognised when a
  standalone copy of the song also exists. A medley that is the *only* copy of a
  song and is named after it can still be expanded whole; keep each song in its
  own file, or move service decks out of the library folder.
- WhatsApp access uses the unofficial `whatsapp-web.js` linked-device client,
  which can break with WhatsApp changes and carries account-restriction risk.
- Follow-up messages are only picked up if they contain a trigger phrase.
- Checks confirm source coverage and saved text, not lyric correctness or visual
  fit. Review every presentation before use.
- Message text is sent to Gemini; presentations and reports are stored in your
  Google Drive.

## Private files – never commit or share

`credentials.json`, `token.json`, `google_settings.json`,
`presentation_history.sqlite3`, `song_library_cache.json`, and `runtime/`
(queue, logs, and the WhatsApp linked session).
