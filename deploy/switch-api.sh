#!/usr/bin/env bash
# Operator only. Both images must have the same verified Alembic head. See docs/docker.md.
set -euo pipefail

die() { echo "$*" >&2; exit 1; }
[[ $# == 4 && ($1 == switch-same-head || $1 == recover-same-head) && $4 == /* && $4 != / ]] ||
    die 'Usage: bash deploy/switch-api.sh switch-same-head|recover-same-head blue|green WEB_NET /absolute/caddy-dir'
case $2 in
    green) old=5; new=6 ;;
    blue)  old=6; new=5 ;;
    *) die 'Expected blue or green' ;;
esac
[[ $3 =~ ^[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}$ ]] || die 'Expected WEB_NET prefix'
source_addr=$3.$old:8001
target_addr=$3.$new:8001

cd -- "$4"
exec 9<.
flock -n 9 || die 'Switch in progress'
active=api-upstream.caddy
[[ -f Caddyfile && ! -L Caddyfile && -f $active && ! -L $active ]] &&
    grep -Eq '^[[:space:]]*import api-upstream[.]caddy[[:space:]]*$' Caddyfile &&
    printf 'to %s\n' "$source_addr" | cmp -s - "$active" || die 'Unexpected config or active slot'

ready() {
    local code
    code=$(curl -q --noproxy '*' --connect-timeout 2 --max-time 9 -sS -o /dev/null -w '%{http_code}' "http://$1/health/ready")
    [[ $code == 200 ]] || die "Not ready: $1"
}
ready "$target_addr"
# Keep the previous fragment on the same filesystem until Caddy accepts the reload.
stage=$(mktemp -d .api-switch.XXXXXXXX)
cleanup() {
    if [[ -f $stage/old && ! $stage/old -ef $active ]]; then
        mv -fT "$stage/old" "$active"
        echo 'Restored disk config. Verify live routing before stopping either API.' >&2
    fi
    rm -f "$stage/new" "$stage/old"
    rmdir "$stage"
}
trap cleanup EXIT
trap 'exit 1' INT TERM HUP
printf 'to %s\n' "$target_addr" > "$stage/new"
chmod 0644 "$stage/new"
ln "$active" "$stage/old"
mv -fT "$stage/new" "$active"
timeout 30 caddy validate --config Caddyfile --adapter caddyfile
if [[ $1 == switch-same-head ]]; then ready "$source_addr"; fi
ready "$target_addr"
timeout 30 caddy reload --config Caddyfile --adapter caddyfile
rm "$stage/old"
echo "Reload accepted: $2. Verify through the site before draining."
