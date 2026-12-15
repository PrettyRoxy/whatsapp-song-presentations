#!/usr/bin/env bash
# One-command redeploy from a dev machine to the cloud VM.
#
#   SONGS_HOST=user@1.2.3.4 SONGS_SSH_KEY=~/.ssh/songs_key deploy/deploy.sh
#
# Ships the repo's files (tracked + new non-ignored; never data/ or .env) as a
# tarball, extracts it into ~/songs on the server, rebuilds and restarts the
# container, then waits for the Docker health check to report "healthy".
# Optional: SONGS_DIR (remote folder, default songs), SONGS_WAIT (seconds, default 300).
set -euo pipefail

: "${SONGS_HOST:?Set SONGS_HOST=user@host}"
REMOTE_DIR="${SONGS_DIR:-songs}"
WAIT="${SONGS_WAIT:-300}"
SSH_OPTS=(-o ServerAliveInterval=30)
if [[ -n "${SONGS_SSH_KEY:-}" ]]; then
  SSH_OPTS+=(-i "${SONGS_SSH_KEY/#\~/$HOME}")
fi

cd "$(git rev-parse --show-toplevel)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
tarball="$work/songs.tar.gz"

# Tracked files plus new files not yet committed, minus anything git-ignored
# (secrets, data/, runtime/) and tracked files deleted from the working tree.
git ls-files -z --cached --others --exclude-standard \
  | while IFS= read -r -d '' f; do [[ -f "$f" ]] && printf '%s\0' "$f"; done \
  | sort -zu > "$work/files"
tar -czf "$tarball" --null -T "$work/files"
echo "Packaged $(tr -cd '\0' < "$work/files" | wc -c | tr -d ' ') files ($(du -h "$tarball" | cut -f1))"

scp "${SSH_OPTS[@]}" "$tarball" "$SONGS_HOST:/tmp/songs.tar.gz"

# shellcheck disable=SC2087  # expand REMOTE_DIR/WAIT locally on purpose
ssh "${SSH_OPTS[@]}" "$SONGS_HOST" bash -s <<EOF
set -euo pipefail
mkdir -p ~/$REMOTE_DIR
tar -xzf /tmp/songs.tar.gz -C ~/$REMOTE_DIR
rm -f /tmp/songs.tar.gz
cd ~/$REMOTE_DIR
[[ -f .env ]] || echo "WARNING: ~/$REMOTE_DIR/.env is missing (copy .env.example and set GEMINI_API_KEY)"
sudo docker compose up -d --build
cid=\$(sudo docker compose ps -q songs)
echo "Waiting up to ${WAIT}s for container health..."
status=unknown
for _ in \$(seq 1 $((WAIT / 10))); do
  status=\$(sudo docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "\$cid")
  [[ "\$status" == healthy || "\$status" == unhealthy || "\$status" == none ]] && break
  sleep 10
done
echo "Health: \$status"
sudo docker inspect -f '{{range .State.Health.Log}}{{.Output}}{{end}}' "\$cid" 2>/dev/null | tail -n 3 || true
echo "--- last log lines ---"
sudo docker compose logs --tail 30 songs
[[ "\$status" == healthy ]]
EOF
echo "Deploy finished: container healthy."
