# Infrastructure

Shared infrastructure for the Parallax stack. One PostgreSQL server (the TimescaleDB image, PostgreSQL 15) holds a separate database for each service, and this directory contains the script that sets them up. The stack itself is defined in [`docker-compose.yml`](../docker-compose.yml). See the [root README](../README.md) for the project overview.

## Contents

| Path                                                       | Purpose                                               |
| :--------------------------------------------------------- | :---------------------------------------------------- |
| [`postgres/init-databases.sh`](postgres/init-databases.sh) | Creates the service databases and loads their schemas |

## Databases

```mermaid
flowchart TB
    init["init-databases.sh<br/>creates all five"]
    clarium[("parallax_clarium<br/>schema loaded")]
    datasync[("parallax_datasync<br/>schema loaded")]
    bridgex[("parallax_bridgex<br/>schema and seed loaded")]
    cortex[("parallax_cortex<br/>created empty")]
    decisions[("parallax_decisions<br/>created empty")]
    migrate["cortex-migrate job"]
    parallax["Parallax service"]

    init --> clarium & datasync & bridgex & cortex & decisions
    migrate -. runs migrations .-> cortex
    parallax -. creates tables .-> decisions

    classDef script fill:#1f6feb,stroke:#58a6ff,color:#fff
    classDef later fill:#8957e5,stroke:#bc8cff,color:#fff
    class init script
    class migrate,parallax later
```

| Database             | Used by  | Tables come from                                                                                                        |
| :------------------- | :------- | :---------------------------------------------------------------------------------------------------------------------- |
| `parallax_clarium`   | Clarium  | [`init.sql`](../services/clarium/infra/postgres/init.sql)                                                               |
| `parallax_datasync`  | DataSync | [`init.sql`](../services/datasync/infra/timescaledb/init.sql)                                                           |
| `parallax_bridgex`   | BridgeX  | [`init.sql`](../services/bridgex/infra/postgres/init.sql) and [`seed.sql`](../services/bridgex/infra/postgres/seed.sql) |
| `parallax_cortex`    | Cortex   | The `cortex-migrate` job                                                                                                |
| `parallax_decisions` | Parallax | The decision service itself                                                                                             |

## How Initialisation Works

Compose mounts the script into `/docker-entrypoint-initdb.d/`, and mounts the schema files under `/schemas/`. The PostgreSQL image runs the script **only when its data volume is empty**, so later changes to the script or to a schema file are not applied to an existing volume.

The script stops at the first SQL error. The health check connects over TCP, so dependent services do not start against the temporary server used during initialisation.

## Common Tasks

Run these from the repository root. `make up` creates `.env` with random secrets before starting the stack.

```bash
make up      # start the stack and initialise an empty volume
make down    # stop the stack and keep the data
make reset   # stop the stack and delete all data

# List the databases
docker compose exec postgres psql -U parallax -d parallax -c '\l'

# Open a database
docker compose exec postgres psql -U parallax -d parallax_decisions
```

PostgreSQL publishes no port to the host, so use `docker compose exec` to reach it.

## Adding a Database

1. Add its name to the loop in `postgres/init-databases.sh`, without the `parallax_` prefix.
2. If it needs a schema, mount the file under `/schemas/` in `docker-compose.yml` and load it in the script.
3. Run `make reset`, then `make up`. This deletes all existing data.

## Redis

The stack also runs one Redis server, with a database number for each service.

| Number | Service  |
| :----- | :------- |
| 0      | DataSync |
| 1      | Clarium  |
| 2      | Cortex   |
| 3      | BridgeX  |

## Running Without Docker

[`scripts/local_stack.py`](../scripts/local_stack.py) does not use this script. It **drops and recreates** the five `parallax_*` databases on every start, so never point it at a server whose data you need.

## Troubleshooting

| Symptom                                       | Cause and fix                                                                                              |
| :-------------------------------------------- | :--------------------------------------------------------------------------------------------------------- |
| A schema change does not appear               | The volume already exists. Run `make reset`, then `make up`                                                |
| Tables are missing after a failed first start | Initialisation stopped part way. Read `docker compose logs postgres`, fix the cause, then run `make reset` |
