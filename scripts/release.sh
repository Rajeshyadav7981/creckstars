#!/usr/bin/env bash
# Blue-green release, run on the VM:  release.sh deploy [git-ref] | rollback | status
set -euo pipefail

REPO="${REPO:-$HOME/creckstars}"
SLOTS="${SLOTS:-$HOME/slots}"
BRANCH="${DEPLOY_BRANCH:-develop}"
UPSTREAM_FILE="${UPSTREAM_FILE:-/etc/nginx/crixone-upstream.conf}"
LEGACY_UNIT="${LEGACY_UNIT:-creckstars}"
GATE_PATHS="${GATE_PATHS:-/health /readiness /api/matches?limit=1 /api/tournaments?limit=1}"
BOOT_WAIT="${BOOT_WAIT:-40}"
export GIT_LFS_SKIP_SMUDGE=1

log() { echo "== [release $(date +%H:%M:%S)] $*"; }
die() { echo "!! [release] $*" >&2; exit 1; }
port_of() { case "$1" in blue|legacy) echo 7981 ;; green) echo 7982 ;; *) die "unknown slot $1" ;; esac; }
unit_of() { [ "$1" = legacy ] && echo "$LEGACY_UNIT" || echo "creckstars@$1"; }
other_of() { [ "$1" = blue ] && echo green || echo blue; }
active_slot() { cat "$SLOTS/active" 2>/dev/null || echo legacy; }

gate() {
  local port="$1" path code
  for path in $GATE_PATHS; do
    code="$(curl -s -o /dev/null -m 10 -w '%{http_code}' "http://127.0.0.1:${port}${path}" || true)"
    [ "$code" = 200 ] || { echo "gate failed: ${path} -> ${code}"; return 1; }
  done
}

wait_up() {
  local port="$1" i
  for i in $(seq 1 "$BOOT_WAIT"); do
    curl -fsS -m 3 "http://127.0.0.1:${port}/health" >/dev/null 2>&1 && return 0
    sleep 1
  done
  return 1
}

point_proxy() {
  echo "server 127.0.0.1:$(port_of "$1");" | sudo tee "$UPSTREAM_FILE" >/dev/null
  sudo nginx -t >/dev/null 2>&1 && sudo nginx -s reload
}

start_and_gate() {
  local slot="$1" port unit
  port="$(port_of "$slot")"; unit="$(unit_of "$slot")"
  sudo systemctl restart "$unit"
  if wait_up "$port" && gate "$port"; then return 0; fi
  log "new version on :${port} is not healthy; last log lines:"
  sudo journalctl -u "$unit" -n 30 --no-pager 2>/dev/null || true
  sudo systemctl stop "$unit" || true
  return 1
}

switch_to() {
  local new="$1" old="$2"
  if ! point_proxy "$new"; then
    point_proxy "$old" || true
    sudo systemctl stop "$(unit_of "$new")" || true
    die "proxy switch failed; still serving ${old}"
  fi
  echo "$new" > "$SLOTS/active"
  sudo systemctl enable "$(unit_of "$new")" >/dev/null 2>&1 || true
  sudo systemctl disable "$(unit_of "$old")" >/dev/null 2>&1 || true
  sudo systemctl stop "$(unit_of "$old")" || true
}

deploy() {
  local old new dir commit py
  old="$(active_slot)"
  new="$([ "$old" = legacy ] && echo green || other_of "$old")"
  dir="$SLOTS/$new"
  mkdir -p "$SLOTS"

  git -C "$REPO" fetch --quiet origin "$BRANCH"
  commit="$(git -C "$REPO" rev-parse "${1:-origin/$BRANCH}^{commit}")"
  log "releasing ${commit:0:7} to ${new} (serving: ${old})"

  if [ -d "$dir" ]; then
    git -C "$dir" checkout --quiet --force --detach "$commit"
  else
    git -C "$REPO" worktree add --quiet --force --detach "$dir" "$commit"
  fi
  ln -sfn "$REPO/.env" "$dir/.env"
  [ -e "$dir/uploads" ] || ln -s "$REPO/uploads" "$dir/uploads"
  echo "PORT=$(port_of "$new")" > "$SLOTS/$new.port"

  if [ ! -x "$dir/venv/bin/pip" ]; then
    rm -rf "$dir/venv"
    py="$REPO/venv/bin/python"; [ -x "$py" ] || py=python3
    "$py" -m venv "$dir/venv" || die "could not create the Python environment; still serving ${old}"
  fi
  "$dir/venv/bin/pip" install -q --disable-pip-version-check -r "$dir/requirements.txt" || die "dependency install failed; still serving ${old}"

  ( cd "$dir" && ./venv/bin/python -c "import src.app.api.fastapi_app" ) >/dev/null 2>"$SLOTS/import.err" \
    || { tail -15 "$SLOTS/import.err" >&2; die "new code does not import; still serving ${old}"; }

  PROJECT_ROOT="$dir" "$dir/scripts/migrate.sh" || die "migration failed; still serving ${old}"

  start_and_gate "$new" || die "release blocked; still serving ${old}"
  switch_to "$new" "$old"
  log "live: ${commit:0:7} on ${new} (:$(port_of "$new")); ${old} stopped and kept for rollback"
}

rollback() {
  local cur prev
  cur="$(active_slot)"
  [ "$cur" = legacy ] && die "nothing to roll back to"
  prev="$(other_of "$cur")"
  [ -d "$SLOTS/$prev" ] || die "no previous release in ${prev}"
  log "rolling back from ${cur} to ${prev} ($(git -C "$SLOTS/$prev" rev-parse --short HEAD))"
  start_and_gate "$prev" || die "previous release is not healthy; still serving ${cur}"
  switch_to "$prev" "$cur"
  log "live: ${prev}"
}

status() {
  local s
  echo "active: $(active_slot)"
  for s in blue green; do
    [ -d "$SLOTS/$s" ] && echo "$s: $(git -C "$SLOTS/$s" rev-parse --short HEAD) $(systemctl is-active "$(unit_of "$s")" 2>/dev/null || true) :$(port_of "$s")"
  done
  return 0
}

exec 9>"${TMPDIR:-/tmp}/crixone-release.lock"
flock -n 9 2>/dev/null || { command -v flock >/dev/null && die "another release is running"; }

case "${1:-}" in
  deploy) deploy "${2:-}" ;;
  rollback) rollback ;;
  status) status ;;
  *) die "usage: release.sh deploy [git-ref] | rollback | status" ;;
esac
