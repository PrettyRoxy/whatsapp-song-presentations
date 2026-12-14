# Running 24/7 in the cloud

The whole app (presentation worker + WhatsApp listener) runs in one Docker
container. All private state lives on a persistent volume mounted at `/data`,
so the laptop can be off.

**Host requirements:** any Linux VM with Docker, ≥1 GB RAM (2 GB recommended —
Chromium runs inside for WhatsApp), and a persistent disk. Good cheap options:
Hetzner CX22, DigitalOcean/Linode 2 GB droplet, Oracle Cloud Always-Free ARM VM,
or Fly.io with a volume. Serverless/"scale to zero" hosts will **not** work:
the WhatsApp listener must stay connected.

## 1. Prepare state on this PC (one time)

Do the Google sign-in once locally (it needs a browser), then:

```powershell
.\background_processing\windows_runner.ps1 -Action Stop
.\background_processing\windows_runner.ps1 -Component WhatsApp -Action Stop
.\deploy\export-state.ps1
```

This fills `data\` with `credentials.json`, `token.json`, `google_settings.json`,
history, library cache, the queue and the selected group.

## 2. Server setup (Docker Compose on a VM)

```bash
git clone <your-repo-url> songs && cd songs
cp .env.example .env && nano .env          # set GEMINI_API_KEY
# upload the data folder from your PC, e.g.  scp -r data user@server:~/songs/
sudo chown -R 1000:1000 data
docker compose build
docker compose run --rm songs pair         # scan the QR in the terminal: WhatsApp > Linked devices > Link a device
docker compose run --rm songs status       # confirm the group is still selected
#   (if not:  docker compose run --rm songs groups  then  ... select <GROUP_ID>)
docker compose up -d                       # runs forever, restarts on crash/reboot
docker compose logs -f
```

Then **turn off the Windows scheduled tasks** so two listeners don't share one
WhatsApp account:

```powershell
.\background_processing\windows_runner.ps1 -Action Uninstall
.\background_processing\windows_runner.ps1 -Component WhatsApp -Action Uninstall
```

## Everyday commands (on the server)

```bash
docker compose exec songs /app/deploy/entrypoint.sh queue status
docker compose exec songs /app/deploy/entrypoint.sh queue retry <id> --acknowledge-duplicate-risk
docker compose exec songs /app/deploy/entrypoint.sh status
git pull && docker compose up -d --build   # update
```

Back up `data/` regularly — it holds the Google token and WhatsApp session.

## Hosts without file uploads

Set `GOOGLE_CREDENTIALS_JSON_B64`, `GOOGLE_TOKEN_JSON_B64` and
`GOOGLE_SETTINGS_JSON_B64` as secrets (see `.env.example`); they are written to
the volume on first start. You still need a persistent volume at `/data` and a
shell (`fly ssh console`, etc.) to run `pair` once.
