# CI Pipeline

Parallax uses a single GitHub Actions workflow, [`ci.yml`](../workflows/ci.yml), to check everything it needs before a merge: the test suites of the five services it is built from, its own tests, and the whole stack run end to end. It defines 15 jobs and a final gate, which matrix builds expand to 38 job runs. See the [root README](../../README.md) for the project overview.

GitHub only runs workflows in the root `.github` folder. The workflow files under `services/` are kept for reference and never run here.

## Triggers

| Trigger             | Scope                    | Purpose                                  |
| :------------------ | :----------------------- | :--------------------------------------- |
| `push`              | `main`                   | Validate every commit on the main branch |
| `pull_request`      | Any target branch        | Check changes before they are merged     |
| `workflow_dispatch` | Any branch, run manually | On-demand execution                      |

A newer run on the same pull request cancels the one in progress. Runs on `main` are not cancelled while in progress. The workflow token is read-only, third-party actions are pinned to full commit SHAs, and checkout does not keep credentials. The default Python version is 3.11.

## Pipeline Overview

```mermaid
%%{init: {"flowchart": {"rankSpacing": 30, "nodeSpacing": 30, "wrappingWidth": 320}}}%%
flowchart TB
    t(["Push · Pull request · Manual run"])

    subgraph core["Parallax and lint"]
        direction TB
        j1["1 · Lint and config<br/>Python 3.11"]
        j2["2 · Decision service<br/>Python 3.11, 3.13"]
        j14["14 · End to end<br/>without Docker"]
        j15["15 · Docker stack<br/>Compose"]
        j1 ~~~ j2 ~~~ j14 ~~~ j15
    end

    subgraph data["Data and banking"]
        direction TB
        j3["3 · DataSync<br/>PostgreSQL 15, 16"]
        j4["4 · BridgeX server<br/>Node 22"]
        j5["5 · Frontends<br/>BridgeX, Clarium"]
        j6["6 · BridgeX JS SDK<br/>Node 18, 22, 24"]
        j7["7 · BridgeX Python SDK<br/>Python 3.9, 3.12, 3.14"]
        j3 ~~~ j4 ~~~ j5 ~~~ j6 ~~~ j7
    end

    subgraph ml["Compliance and ML"]
        direction TB
        j8["8 · Clarium<br/>SQLite, PostgreSQL"]
        j9["9 · Cortex unit<br/>6 components"]
        j10["10 · Cortex SDK<br/>Python 3.9 to 3.13"]
        j11["11 · Cortex integration<br/>PostgreSQL, Redis, Kafka"]
        j8 ~~~ j9 ~~~ j10 ~~~ j11
    end

    subgraph obs["Observability"]
        direction TB
        j12["12 · Vantage Python<br/>Python 3.10 to 3.14"]
        j13["13 · Vantage Node<br/>Node 22.15.0, 22, 24"]
        j12 ~~~ j13
    end

    ok(["16 · CI passed"])

    t ==> core & data & ml & obs
    core & data & ml & obs ==> ok

    classDef gate fill:#238636,stroke:#3fb950,color:#fff
    classDef a fill:#1f6feb,stroke:#58a6ff,color:#fff
    classDef b fill:#8957e5,stroke:#bc8cff,color:#fff
    classDef c fill:#9e6a03,stroke:#d29922,color:#fff
    classDef d fill:#bf4b8a,stroke:#f778ba,color:#fff
    class t,ok gate
    class j1,j2,j14,j15 a
    class j3,j4,j5,j6,j7 b
    class j8,j9,j10,j11 c
    class j12,j13 d
```

Jobs 1 to 15 run in parallel. Job 16 waits for all of them.

| #   | Job ID                   | Display name              | Timeout        | Runtime or matrix                    |
| :-- | :----------------------- | :------------------------ | :------------- | :----------------------------------- |
| 1   | `lint`                   | Lint and configuration    | 10 min         | Python 3.11                          |
| 2   | `decision`               | Decision service          | 10 min         | Python 3.11, 3.13                    |
| 3   | `datasync`               | DataSync tests            | 15 min         | PostgreSQL 15, 16                    |
| 4   | `bridgex-server`         | BridgeX server tests      | 15 min         | Node 22                              |
| 5   | `frontends`              | Frontend tests            | 15 min         | BridgeX (Node 22), Clarium (Node 24) |
| 6   | `bridgex-sdk-javascript` | BridgeX JavaScript SDK    | 10 min         | Node 18, 22, 24                      |
| 7   | `bridgex-sdk-python`     | BridgeX Python SDK        | 10 min         | Python 3.9, 3.12, 3.14               |
| 8   | `clarium`                | Clarium tests             | 20 min         | Python 3.11                          |
| 9   | `cortex-unit`            | Cortex unit tests         | 15 min         | Six components                       |
| 10  | `cortex-sdk`             | Cortex SDK                | 10 min         | Python 3.9 to 3.13                   |
| 11  | `cortex-integration`     | Cortex integration tests  | 20 min         | PostgreSQL, Redis, Kafka             |
| 12  | `vantage-python`         | Vantage Python            | 10 min         | Python 3.10 to 3.14                  |
| 13  | `vantage-node`           | Vantage Node              | 10 min         | Node 22.15.0, 22, 24                 |
| 14  | `end-to-end`             | End to end without Docker | 20 min         | TimescaleDB, Redis                   |
| 15  | `stack`                  | Docker stack              | 30 min         | Docker Compose                       |
| 16  | `ci-passed`              | CI passed                 | GitHub default | Result gate                          |

All jobs run on `ubuntu-24.04`. Matrix jobs use `fail-fast: false`, so one failing combination does not cancel the others.

## Coverage Gates

| Component                | Minimum coverage                                      |
| :----------------------- | :---------------------------------------------------- |
| Decision service         | 85%                                                   |
| DataSync                 | 80%                                                   |
| BridgeX server           | 85% statements and lines, 80% functions, 60% branches |
| Clarium (PostgreSQL run) | 85%                                                   |
| Vantage Python           | 85%                                                   |
| Vantage Node             | 90% statements, lines and functions, 75% branches     |

## Job 1: Lint and Configuration

| Stage    | Control area                   | Detail                                             |
| :------- | :----------------------------- | :------------------------------------------------- |
| Python   | Black 25.11.0, autoflake 2.3.1 | Checks `decision`, `scripts`, Clarium and Cortex   |
| DataSync | `make lint`                    | Black, autoflake and pyflakes                      |
| Shell    | ShellCheck                     | `scripts/*.sh` and `infra/postgres/*.sh`           |
| Workflow | actionlint 1.7.12              | Verified against a SHA-256 checksum before it runs |
| Compose  | `make config`                  | Generates `.env` and validates the Compose file    |

## Job 2: Decision Service

| Stage   | Control area | Detail                                    |
| :------ | :----------- | :---------------------------------------- |
| Install | Package      | `decision` with its `test` extra          |
| Test    | pytest       | Runs the suite with the 85% coverage gate |

## Job 3: DataSync Tests

| Stage    | Control area | Detail                                                     |
| :------- | :----------- | :--------------------------------------------------------- |
| Services | Data stores  | TimescaleDB and Redis                                      |
| Schema   | Re-runnable  | Loads `init.sql` twice and stops on any error              |
| Test     | pytest       | Integration tests are required, with the 80% coverage gate |

## Job 4: BridgeX Server Tests

| Stage      | Control area   | Detail                                                         |
| :--------- | :------------- | :------------------------------------------------------------- |
| Services   | Data stores    | PostgreSQL and Redis                                           |
| Static     | Lint and build | `npm run lint` and `npm run build`                             |
| Test       | Jest           | Loads the schema and seed data, then runs with coverage        |
| Migrations | Schema parity  | Upgrades the 0.1.0 schema and compares it with a fresh install |

## Job 5: Frontend Tests

| Stage | Control area        | Detail                   |
| :---- | :------------------ | :----------------------- |
| Test  | BridgeX and Clarium | `npm ci` then `npm test` |
| Build | Production bundle   | `npm run build`          |

## Jobs 6 and 7: BridgeX SDKs

| Job           | Control area  | Detail                                                            |
| :------------ | :------------ | :---------------------------------------------------------------- |
| 6. JavaScript | Compatibility | `npm test` on three Node versions                                 |
| 7. Python     | Compatibility | Installs the package and runs `unittest` on three Python versions |

## Job 8: Clarium Tests

| Stage       | Control area | Detail                                           |
| :---------- | :----------- | :----------------------------------------------- |
| Environment | System tools | Tesseract OCR, Poppler and the PostgreSQL client |
| Test        | SQLite       | Runs the backend suite                           |
| Test        | PostgreSQL   | Runs it again with the 85% coverage gate         |
| Migrations  | Upgrade path | `scripts/test_migration.sh`                      |

## Job 9: Cortex Unit Tests

| Stage  | Control area | Detail                                                                                 |
| :----- | :----------- | :------------------------------------------------------------------------------------- |
| Matrix | Components   | `common`, `feature-store`, `model-registry`, `serving`, `drift-detection`, `scheduler` |
| Import | Smoke check  | Each service must import `src.main`                                                    |
| Test   | pytest       | Runs for every component except `model-registry`, which only has the import check      |

## Job 10: Cortex SDK

| Stage   | Control area | Detail                                                     |
| :------ | :----------- | :--------------------------------------------------------- |
| Package | Wheel        | Builds the SDK and installs the wheel                      |
| Test    | pytest       | Runs against the installed package on five Python versions |

## Job 11: Cortex Integration Tests

| Stage    | Control area   | Detail                                    |
| :------- | :------------- | :---------------------------------------- |
| Services | Infrastructure | PostgreSQL, Redis and Apache Kafka 3.9.1  |
| Test     | pytest         | Runs `tests/integration`                  |
| Gate     | No skips       | Fails if any integration test was skipped |

## Jobs 12 and 13: Vantage Middleware

| Job        | Control area  | Detail                                                      |
| :--------- | :------------ | :---------------------------------------------------------- |
| 12. Python | pytest        | Five Python versions, with the 85% coverage gate            |
| 13. Node   | Lint and Jest | Three Node versions, then the tests again against Express 4 |

## Job 14: End to End Without Docker

| Stage       | Control area | Detail                                                                              |
| :---------- | :----------- | :---------------------------------------------------------------------------------- |
| Environment | Isolation    | A separate virtual environment for Clarium, Cortex, DataSync and Parallax           |
| Build       | BridgeX      | `npm ci` and `npm run build`                                                        |
| Run         | Full story   | `scripts/local_stack.py demo`: decide, replay, re-run, read the bank feed and drift |

## Job 15: Docker Stack

| Stage    | Control area | Detail                                                                        |
| :------- | :----------- | :---------------------------------------------------------------------------- |
| Start    | Compose      | `make up` builds the stack and waits for it                                   |
| Verify   | Behaviour    | `make demo`, then `make replay` recomputes stored decisions and compares them |
| Diagnose | On failure   | Prints container status and the last 100 log lines                            |
| Clean up | Always       | `make reset` removes the containers and data                                  |

## Job 16: CI Passed

| Stage       | Control area | Detail                                                                                |
| :---------- | :----------- | :------------------------------------------------------------------------------------ |
| Aggregation | Always runs  | Succeeds only if every other job succeeded; failed, cancelled and skipped all fail it |

Use `CI passed` as the single required check in branch protection.

## Artifacts

The workflow uploads no artifacts. Test and coverage results appear in the job logs.

## Reproducing the Checks Locally

Run these from the repository root, ideally in a virtual environment.

```bash
# Job 1: lint (needs shellcheck and actionlint installed)
pip install autoflake==2.3.1 black==25.11.0
black --check decision scripts services/clarium services/cortex
autoflake --check --recursive --remove-all-unused-imports \
  --remove-unused-variables decision scripts services/clarium services/cortex
(cd services/datasync && pip install -r requirements-dev.txt && make lint)
shellcheck scripts/*.sh infra/postgres/*.sh
actionlint
make config

# Job 2: decision service
pip install -e "./decision[test]"
(cd decision && python -m pytest --cov=parallax_decision --cov-fail-under=85)

# Job 15: the whole stack (make reset deletes its data)
make up
make demo
make replay
make reset
```

The other service tests need the databases, Redis or Kafka listed for their jobs. Use the environment variables and commands in [`ci.yml`](../workflows/ci.yml).
