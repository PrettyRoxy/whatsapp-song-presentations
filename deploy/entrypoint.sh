#!/usr/bin/env bash
# Container entrypoint. All mutable state (tokens, queue, WhatsApp session,
# history, library cache) lives on the persistent volume at $SONG_DATA_DIR.
#   all      run worker + WhatsApp listener, restarting each if it exits (default)
#   worker   run only the presentation worker
#   listener run only the WhatsApp listener
#   pair     link WhatsApp (prints a QR in the logs/terminal)
#   groups | select GROUP_ID | status   WhatsApp helpers
#   keywords [add|remove WORD...] | backfill   trigger words; adding one looks back through the group
#   queue ARGS...  pass-through to app.background_processing.unattended (status, retry, enqueue)
#   publish ARGS... pass-through to app.presentation_creation.pipeline
set -euo pipefail
cd /app
DATA="${SONG_DATA_DIR:-/data}"
mkdir -p "$DATA/runtime"
chmod 700 "$DATA" 2>/dev/null || true

export SONG_RUNTIME_DIR="$DATA/runtime"
export GOOGLE_CREDENTIALS_FILE="$DATA/credentials.json"
export GOOGLE_TOKEN_FILE="$DATA/token.json"
export GOOGLE_SETTINGS_FILE="$DATA/google_settings.json"
export SONG_HISTORY_DB="$DATA/presentation_history.sqlite3"
export SONG_LIBRARY_CACHE="$DATA/song_library_cache.json"
export SONG_LEARNED_SONGS="$DATA/learned_songs.json"
export SONG_PYTHON="$(command -v python)"
export WHATSAPP_HEADLESS_PAIR=1

# Optional: seed secret files from base64 env vars (handy on PaaS hosts).
# Only written when the file is missing, so refreshed tokens are never clobbered.
seed() { # seed VAR FILE
  local value="${!1:-}"
  if [[ -n "$value" && ! -s "$2" ]]; then
    umask 077; printf '%s' "$value" | base64 -d > "$2"; echo "Seeded $(basename "$2") from \$$1"
  fi
}
seed GOOGLE_CREDENTIALS_JSON_B64 "$GOOGLE_CREDENTIALS_FILE"
seed GOOGLE_TOKEN_JSON_B64 "$GOOGLE_TOKEN_FILE"
seed GOOGLE_SETTINGS_JSON_B64 "$GOOGLE_SETTINGS_FILE"

supervise() { # supervise NAME CMD...  restart forever with capped backoff
  local name="$1"; shift; local delay=5
  while true; do
    local started=$SECONDS
    echo "[$name] starting"
    "$@" && code=0 || code=$?
    echo "[$name] exited with code $code"
    (( SECONDS - started > 300 )) && delay=5 || delay=$(( delay * 2 > 300 ? 300 : delay * 2 ))
    sleep "$delay"
  done
}

cmd="${1:-all}"; shift || true

# Each container has a new hostname, so a Chromium profile lock left by a
# killed container looks "in use on another computer" forever. Only one
# WhatsApp process runs at a time, so clear stale locks before starting one.
case "$cmd" in
  all|listener|pair|groups)
    find "$SONG_RUNTIME_DIR/whatsapp/auth" -maxdepth 2 -name 'Singleton*' -exec rm -f {} + 2>/dev/null || true ;;
esac

case "$cmd" in
  all)
    trap 'trap - TERM INT; kill 0' TERM INT
    supervise worker python -m app.background_processing.unattended run &
    supervise listener python -m app.whatsapp_group.whatsapp_runner run &
    wait ;;
  worker)   exec python -m app.background_processing.unattended run ;;
  listener) exec python -m app.whatsapp_group.whatsapp_runner run ;;
  pair|groups|status) exec python -m app.whatsapp_group.whatsapp_runner "$cmd" ;;
  select)   exec python -m app.whatsapp_group.whatsapp_runner select "$@" ;;
  keywords|backfill) exec python -m app.whatsapp_group.whatsapp_runner "$cmd" "$@" ;;
  queue)    exec python -m app.background_processing.unattended "$@" ;;
  publish)  exec python -m app.presentation_creation.pipeline "$@" ;;
  *)        exec "$cmd" "$@" ;;
esac
