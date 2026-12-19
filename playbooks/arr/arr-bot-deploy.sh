#!/bin/bash
set -euo pipefail
export PATH=/usr/bin:/bin
umask 077

version=${SSH_ORIGINAL_COMMAND:-}
if [[ ! $version =~ ^[0-9a-f]{40}$ ]]; then
    echo 'Expected a full ARR bot commit SHA.' >&2
    exit 2
fi

cd /srv/deploy/arr
exec 9>.arr-bot-deploy.lock
flock -w 300 9
unset ARR_BOT_VERSION
compose=(docker compose --profile bot --profile prepare)
running=$("${compose[@]}" ps --services --status running)
if ! grep -Fxq bot <<< "$running"; then
    echo 'The ARR bot is not running; refusing to start it automatically.' >&2
    exit 1
fi
services=(bot)
if grep -Fxq prepare <<< "$running"; then
    services+=(prepare)
fi

repo=ghcr.io/akorzunin/arr-telegram-bot
images=$(ARR_BOT_VERSION="$version" "${compose[@]}" config --images bot prepare)
if ! grep -Fxq "$repo:$version" <<< "$images" || ! grep -Fxq "$repo:worker-$version" <<< "$images"; then
    echo 'Compose does not select the requested ARR images; check for overrides.' >&2
    exit 1
fi

# Pull first so a registry failure cannot interrupt either running service.
ARR_BOT_VERSION="$version" "${compose[@]}" pull "${services[@]}"
next=$(mktemp .env.arr-bot.XXXXXX)
trap 'rm -f -- "$next"' EXIT
awk '!/^[[:space:]]*(export[[:space:]]+)?ARR_BOT_VERSION[[:space:]]*=/' .env > "$next"
printf 'ARR_BOT_VERSION=%s\n' "$version" >> "$next"

up=(up -d --no-deps --no-build --pull never --wait --wait-timeout 60)
if ARR_BOT_VERSION="$version" "${compose[@]}" "${up[@]}" "${services[@]}" && mv -f -- "$next" .env; then
    echo "Deployed ARR bot release $version."
else
    # Use cached images; pulling during rollback could move the master fallback tags.
    echo 'ARR rollout failed; restoring the previous Compose release.' >&2
    "${compose[@]}" "${up[@]}" "${services[@]}"
    exit 1
fi
