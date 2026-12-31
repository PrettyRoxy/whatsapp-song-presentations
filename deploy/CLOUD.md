# Running 24/7 on Azure

The whole app (presentation worker + WhatsApp listener) runs in one Docker
container on a small Azure for Students VM (Ubuntu 24.04, 1 GB RAM + 2 GB swap).
All private state lives on the host folder `~/songs/data`, mounted at `/data`,
so the PC can be off. The container has a health check: it is `healthy` only
when both processes run and WhatsApp reports `ready`.

Scripts (run from Git Bash or Linux/macOS in the repo root):

| Script | What it does |
| --- | --- |
| `deploy/azure-provision.sh` | Creates the resource group + VM (cloud-init: swap, Docker), SSH-only firewall, prints the IP |
| `deploy/deploy.sh` | Ships the repo files, rebuilds, restarts, waits for `healthy`, prints logs |
| `deploy/export-state.ps1` | Copies this PC's Google sign-in, settings, history and queue into `data\` |

## 1. Provision the VM (one time)

```bash
az login
ssh-keygen -t ed25519 -f ~/.ssh/songs_key        # if you don't have a key yet
AZ_SSH_PUBKEY=~/.ssh/songs_key.pub deploy/azure-provision.sh
```

It always runs `az account set --subscription "Azure for Students"` (override
with `AZ_SUBSCRIPTION`), then tries `Standard_B2ats_v2`, then `Standard_B1s`,
across several regions until one has capacity (`AZ_REGIONS`, `AZ_SIZES`).
Wait for first boot to finish:

```bash
ssh -i ~/.ssh/songs_key azureuser@<IP> 'cloud-init status --wait && test -f /var/lib/cloud/instance/songs-ready && echo ready'
```

## 2. Copy state from the PC (one time)

Do the Google sign-in locally first (it needs a browser). Then, in PowerShell:

```powershell
.\app\background_processing\windows_runner.ps1 -Action Stop
.\app\background_processing\windows_runner.ps1 -Component WhatsApp -Action Stop
# Fold SQLite WAL files into the main DBs, or the copies miss recent rows:
foreach ($db in 'runtime\inbox.sqlite3', 'presentation_history.sqlite3') {
  if (Test-Path $db) { .\.venv\Scripts\python.exe -c "import sqlite3,sys; sqlite3.connect(sys.argv[1]).execute('PRAGMA wal_checkpoint(TRUNCATE)')" $db }
}
.\deploy\export-state.ps1
```

### Move the WhatsApp session (recommended)

WhatsApp usually refuses to link a datacenter VM as a **new** device, so copy
the already-linked session from the PC instead of pairing on the server. Only
these two folders are needed (the rest of the Chromium profile is cache):

```powershell
$src = 'runtime\whatsapp\auth\session-church-songs\Default'
$dst = 'data\runtime\whatsapp\auth\session-church-songs\Default'
New-Item -ItemType Directory -Force $dst | Out-Null
Copy-Item -Recurse -Force "$src\IndexedDB", "$src\Local Storage" $dst
```

Do this while the PC listener is stopped, and never run both listeners again
afterwards (step 4).

### Upload

```bash
scp -i ~/.ssh/songs_key -r data azureuser@<IP>:~/songs/
scp -i ~/.ssh/songs_key .env azureuser@<IP>:~/songs/.env     # needs GEMINI_API_KEY (see .env.example)
ssh -i ~/.ssh/songs_key azureuser@<IP> 'sudo chown -R 1000:1000 ~/songs/data && chmod 600 ~/songs/.env'
```

## 3. Deploy

```bash
SONGS_HOST=azureuser@<IP> SONGS_SSH_KEY=~/.ssh/songs_key deploy/deploy.sh
```

This tars the repo files (tracked plus new, non-ignored ones; never `data/` or
`.env`), extracts them into `~/songs`, runs `sudo docker compose up -d --build`,
and waits up to 5 minutes (`SONGS_WAIT`) for health `healthy`. It exits
non-zero if the container ends `unhealthy`. Rerun it for every update.

If you did not copy a session, pair instead (may be refused, see below):

```bash
ssh -t ... 'cd ~/songs && sudo docker compose run --rm songs pair'   # scan QR: WhatsApp > Linked devices
ssh ... 'cd ~/songs && sudo docker compose run --rm songs status'    # group still selected?
```

## 4. Verify, then switch off the PC

```bash
ssh -i ~/.ssh/songs_key azureuser@<IP>
cd ~/songs
sudo docker inspect -f '{{.State.Health.Status}}' $(sudo docker compose ps -q songs)
sudo docker compose exec songs python /app/deploy/healthcheck.py   # one-line reason
cat data/runtime/whatsapp/health.json                              # expect "state": "ready"
```

Then remove the Windows tasks so two listeners never share one account:

```powershell
.\app\background_processing\windows_runner.ps1 -Action Uninstall
.\app\background_processing\windows_runner.ps1 -Component WhatsApp -Action Uninstall
```

## Everyday commands (on the server, in `~/songs`)

```bash
sudo docker compose ps                                  # state + (healthy)
sudo docker compose logs -f --tail 100                  # live logs
tail -n 50 data/runtime/worker.log                      # worker log
sudo docker compose exec songs /app/deploy/entrypoint.sh queue status
sudo docker compose exec songs /app/deploy/entrypoint.sh queue retry <id> --acknowledge-duplicate-risk
sudo docker compose exec songs /app/deploy/entrypoint.sh status   # WhatsApp
sudo docker compose restart
free -h                                                 # RAM + swap
```

Back up `~/songs/data` regularly (stop the container or checkpoint the SQLite
DBs first): it holds the Google token and the WhatsApp session.

## Email alerts for failed song lists (optional)

1. Create a free account at <https://healthchecks.io> and add a check named "Song lists".
   Keep its email notification on. Its schedule does not matter.
2. Put the check's ping URL in `~/songs/.env` as `SONG_ALERT_URL=https://hc-ping.com/...`
   (keep it private), then run `sudo docker compose up -d`.
3. Send a test: `sudo docker compose exec songs /app/deploy/entrypoint.sh queue test-alert`.

You get an email when a list ends in `review` or `failed`. It holds the job number and a
general reason, never the message. Messages skipped on purpose ("No deck made") send
nothing. The check stays "down" after an alert; that is normal. The next alert first
marks it "up", which may send an extra email.

## Email alerts for outages (optional)

Add a second check named "Server" with **Period 5 minutes** and **Grace 10 minutes**, put its
ping URL in `~/songs/.env` as `SONG_HEARTBEAT_URL=https://hc-ping.com/...`, and run
`sudo docker compose up -d`. The container pings it every minute while the worker is running
and WhatsApp is connected, so about 15 minutes of WhatsApp or server trouble sends an email,
and another says when it is back. The check's event log shows the reason, unless the whole
server is down. A normal deploy is too short to set it off.

## Troubleshooting

- **Wrong subscription / "not allowed" errors:** the az default subscription may
  not be Azure for Students. Always `az account set --subscription "Azure for Students"`
  (the provision script does). Do not use the university (OIT) subscription.
- **`SkuNotAvailable` / capacity / quota errors:** normal on Students; the
  provision script moves on to the next region and size. Extend `AZ_REGIONS`.
- **WhatsApp won't link the VM ("couldn't link device"):** copy the linked
  session from the PC (step 2) instead of pairing on the server.
- **Health `unhealthy`, state `awaiting_scan` / `attention_required`:** the
  session is gone or was logged out. Recopy it from a linked machine, or pair.
- **"Profile in use on another computer":** a stale Chromium lock; the
  entrypoint clears `Singleton*` locks on start, so just restart the container.
- **Google errors after ~7 days (`invalid_grant`):** the OAuth app was in
  "Testing", where refresh tokens expire after 7 days. Set the OAuth consent
  screen to **In production**, sign in again locally and re-upload `token.json`.
- **Missing jobs/history after a copy:** the SQLite WAL was not checkpointed
  before copying. Checkpoint on the source (step 2) and copy again.
- **Permission denied under `/data`:** `sudo chown -R 1000:1000 ~/songs/data`.
- **Out of memory / Chromium crashes:** check `free -h` shows 2 GB swap
  (`/swapfile` from cloud-init) and that no second container is running.

## Hosts without file uploads

Set `GOOGLE_CREDENTIALS_JSON_B64`, `GOOGLE_TOKEN_JSON_B64` and
`GOOGLE_SETTINGS_JSON_B64` as secrets (see `.env.example`); they are written to
the volume on first start. You still need a persistent volume at `/data`.
