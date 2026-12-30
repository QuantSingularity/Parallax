#!/usr/bin/env bash
# Run by the PostgreSQL image on an empty volume: one database for each service.
set -e

run() { psql -v ON_ERROR_STOP=1 -q -U "$POSTGRES_USER" "$@"; }

for name in clarium cortex datasync bridgex decisions; do
  run -d "$POSTGRES_DB" -c "CREATE DATABASE parallax_$name"
done

run -d parallax_clarium -f /schemas/clarium.sql
run -d parallax_datasync -f /schemas/datasync.sql
run -d parallax_bridgex -f /schemas/bridgex.sql
run -d parallax_bridgex -f /schemas/bridgex-seed.sql
