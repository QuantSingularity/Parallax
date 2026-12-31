#!/usr/bin/env bash
# Replace the signing key of a running stack. Records and receipts signed with
# the old key stay verifiable: its public half moves to
# PARALLAX_RETIRED_PUBLIC_KEYS. The old private key is not kept.
set -euo pipefail
cd "$(dirname "$0")/.."

names='^(PARALLAX_SIGNING_KEY|PARALLAX_RETIRED_PUBLIC_KEYS)='
[ -f .env ] || { echo "There is no .env: run make up first" >&2; exit 1; }

settings="$(docker compose exec -T parallax parallax rotate-signing-key | tr -d '\r')"
if [ "$(printf '%s\n' "$settings" | grep -cE "${names}.")" != 2 ]; then
  echo "Unexpected answer, .env is unchanged" >&2
  exit 1
fi

tmp="$(mktemp)"
grep -vE "$names" .env >"$tmp" || true
printf '%s\n' "$settings" | grep -E "$names" >>"$tmp"
cat "$tmp" >.env
rm -f "$tmp"

docker compose up -d --wait parallax
echo "The signing key is replaced. Back up .env again."
