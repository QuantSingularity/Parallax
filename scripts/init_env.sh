#!/usr/bin/env bash
# Create .env if needed and give every empty setting a random value.
# Values that are already set are never changed.
set -euo pipefail
cd "$(dirname "$0")/.."

[ -f .env ] || cp .env.example .env
chmod 600 .env 2>/dev/null || true # not possible on some Windows drives

random_hex() { od -An -N32 -tx1 /dev/urandom | tr -d ' \n'; }
random_base64() { head -c 32 /dev/urandom | base64 | tr -d '\n'; }
# A Fernet key is the same thing in the URL safe alphabet.
random_fernet() { random_base64 | tr '+/' '-_'; }

fill() {
  local name="$1" value="$2" tmp
  if grep -q "^${name}=." .env; then
    return
  fi
  tmp="$(mktemp)"
  grep -v "^${name}=" .env >"$tmp" || true
  printf '%s=%s\n' "$name" "$value" >>"$tmp"
  cat "$tmp" >.env
  rm -f "$tmp"
}

for name in POSTGRES_PASSWORD CLARIUM_SECRET_KEY CLARIUM_METRICS_TOKEN \
  CLARIUM_ADMIN_KEY CLARIUM_SERVICE_KEY CORTEX_ADMIN_KEY CORTEX_WRITE_KEY \
  CORTEX_GUARD_KEY DATASYNC_API_KEY BRIDGEX_ENCRYPTION_KEY PARALLAX_API_KEY PARALLAX_ADMIN_KEY; do
  fill "$name" "$(random_hex)"
done
fill CLARIUM_DATA_ENCRYPTION_KEYS "$(random_fernet)"
fill PARALLAX_MASTER_KEY "$(random_fernet)"
fill PARALLAX_SIGNING_KEY "$(random_base64)"
