# Parallax

Record every money decision so that it can be replayed exactly, and re-run under
new rules or a new model before they go live.

A payment comes in. Parallax answers `approve`, `review` or `block`, and keeps a
signed record of everything that went into the answer. Months later the same
record can be computed again to prove what happened, or computed with a changed
rule to see which answers would have been different.

## Contents

- [What it does](#what-it-does)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [API](#api)
- [Replay](#replay)
- [What if](#what-if)
- [Settings](#settings)
- [Behaviour when something fails](#behaviour-when-something-fails)
- [Tests](#tests)
- [Repository layout](#repository-layout)
- [Limitations](#limitations)
- [Roadmap](#roadmap)

## What it does

| Question                                    | How Parallax answers it                                        |
| ------------------------------------------- | -------------------------------------------------------------- |
| Should this payment go through?             | Compliance rules, sanctions screening and a risk model         |
| Why was it blocked?                         | The reasons are part of the record                             |
| Can you prove that is what happened?        | The record is hashed, signed and sealed in an audit chain      |
| Would the same inputs give the same answer? | Replay computes every decision again and reports differences   |
| What would a new rule have changed?         | What if lists each decision that would differ, with no effects |
| Can a customer be forgotten?                | Destroying their key makes their records unreadable            |

## Architecture

Parallax is one new service in front of five existing ones.

| Part                                    | Role in Parallax                               | Connected |
| --------------------------------------- | ---------------------------------------------- | --------- |
| [`decision`](decision)                  | Decides, records, replays and simulates        | Yes       |
| [Clarium](services/clarium/README.md)   | Rules, sanctions screening and the audit chain | Yes       |
| [Cortex](services/cortex/README.md)     | Model registry and scoring                     | Yes       |
| [DataSync](services/datasync/README.md) | Market prices at the time of the payment       | Yes       |
| [Vantage](services/vantage/README.md)   | Traces and metrics, switched on by a setting   | Optional  |
| [BridgeX](services/bridgex/README.md)   | Bank and exchange connections                  | Not yet   |

```mermaid
flowchart LR
    client[Your application] -->|payment| parallax[Parallax decision service]
    parallax -->|check and seal| clarium[Clarium: rules, sanctions, audit chain]
    parallax -->|score| cortex[Cortex: model registry and serving]
    parallax -->|hourly prices| datasync[DataSync: market data]
    parallax --> store[(Encrypted, signed records)]
    bridgex[BridgeX: bank connections] -.->|planned| parallax
```

One decision, step by step:

```mermaid
sequenceDiagram
    participant A as Application
    participant P as Parallax
    participant C as Clarium
    participant D as DataSync
    participant M as Cortex
    A->>P: POST /v1/decisions
    P->>C: check the payment
    C-->>P: verdict, and the rules and facts it used
    P->>D: the 24 complete hourly closes before the payment
    D-->>P: prices
    P->>M: score the features
    M-->>P: score, model version and artifact hash
    P->>P: combine, encrypt, hash, sign and store
    P->>C: seal the record hash
    P-->>A: outcome, reasons and record hash
```

### How the outcome is chosen

| Outcome   | When                                                                   |
| --------- | ---------------------------------------------------------------------- |
| `block`   | The rules block it, or the score is at or above the block score (0.95) |
| `review`  | The rules flag it, the score is at or above 0.60, or there is no score |
| `approve` | Everything else                                                        |

### What a record holds

| Field        | Content                                                           |
| ------------ | ----------------------------------------------------------------- |
| `payment`    | The request as received                                           |
| `rules`      | Engine version, rule sets, facts and policy used, and the verdict |
| `market`     | Symbol and hourly closes                                          |
| `model`      | Name, version, artifact hash, features and score                  |
| `thresholds` | Review and block scores in force                                  |
| `outcome`    | Outcome and reasons                                               |
| `trace`      | Trace id when tracing is on, and the time each step took          |

Records are encrypted with a key for each customer. The tables hold a keyed
alias in place of the customer id, and no names.

## Quick start

Requires Docker with Compose, and `make`.

```bash
make up      # creates .env with random keys, then builds and starts everything
make demo    # 200 made up payments: decide, replay, then change a rule
make replay  # recompute every stored decision and compare
make down    # stop and keep the data; "make reset" deletes it
```

Only Parallax publishes a port, on `127.0.0.1:8100`, so nothing clashes with
other services on your machine.

Ask for a decision:

```bash
set -a; . ./.env; set +a
curl -s http://127.0.0.1:8100/v1/decisions \
  -H "X-API-Key: $PARALLAX_API_KEY" \
  -H "Content-Type: application/json" \
  -d '{
        "transaction_id": "pay-0001",
        "customer_id": "customer-42",
        "amount": 12500,
        "currency": "USD",
        "source_country": "US",
        "destination_country": "US",
        "counterparty_name": "Kraken Exchange"
      }'
```

The reply holds `decision_id`, `transaction_id`, `outcome`, `reasons`, `score`,
`model_version` and `record_hash`.

The demo model is trained on synthetic data and the watch list is made up. They
show that the pipeline works and say nothing about real financial crime.

### Without Docker

`scripts/local_stack.py` runs the same stack as local processes. It needs
PostgreSQL with TimescaleDB, Redis, `psql` and a Python environment for each
service. The command is at the top of the script.

## API

Send the key in the `X-API-Key` header. The caller key can only ask for
decisions; everything that reads records needs the admin key.

| Method and path                 | Key    | Purpose                               |
| ------------------------------- | ------ | ------------------------------------- |
| `POST /v1/decisions`            | Caller | Decide a payment                      |
| `GET /v1/decisions`             | Admin  | List decisions, by outcome or time    |
| `GET /v1/decisions/{id}`        | Admin  | One full record, with its signature   |
| `POST /v1/replay`               | Admin  | Compute stored decisions again        |
| `POST /v1/whatif`               | Admin  | Run stored decisions with changes     |
| `POST /v1/seals/retry`          | Admin  | Seal records that could not be sealed |
| `DELETE /v1/customers/{id}/key` | Admin  | Destroy a customer's key              |
| `GET /health`                   | None   | Liveness                              |

Sending the same payment again returns the first decision. Reusing a
`transaction_id` for different data is refused with `409`.

## Replay

Replay reads nothing from the outside world. It takes what each record holds and
computes the decision again.

| Checked   | A difference means                                             |
| --------- | -------------------------------------------------------------- |
| Integrity | The stored record was altered, or does not match its signature |
| Seal      | The record is not the one sealed in the audit chain            |
| Rules     | The rule engine no longer gives the same verdict               |
| Features  | The code that builds model inputs has changed                  |
| Model     | The model file is not the one used, or it scores differently   |
| Outcome   | The outcome does not follow from the verdict and the score     |

```bash
make replay
```

The command fails when anything differs, so it can run as a scheduled check.

## What if

Name only what you want to change. Nothing is written, no case is opened, no
webhook is sent and no prediction is logged.

```json
{
  "rules": { "*": { "aml_rules": { "ctr_threshold": 5000 } } },
  "thresholds": { "review_score": 0.5 },
  "model_version": "2"
}
```

| Change          | Settings                                                                             |
| --------------- | ------------------------------------------------------------------------------------ |
| `rules`         | `transaction_limits`, `aml_rules`, `geographic_restrictions`, by country code or `*` |
| `policy`        | `amount_threshold_usd`, `high_risk_score`, `velocity_max_transactions`               |
| `thresholds`    | `review_score`, `block_score`                                                        |
| `model_version` | Any version registered in Cortex                                                     |

A misspelt setting is an error, so a typo cannot look like "nothing changes".

```bash
docker compose exec -T parallax parallax whatif - < changes.json
```

## Settings

`make env` writes `.env` with random values and never changes a value that is
already set.

| Setting                   | Default               | Purpose                       |
| ------------------------- | --------------------- | ----------------------------- |
| `PARALLAX_API_KEY`        | Generated             | Ask for decisions             |
| `PARALLAX_ADMIN_KEY`      | Generated             | Read, replay, simulate, erase |
| `PARALLAX_MASTER_KEY`     | Generated             | Protects every customer key   |
| `PARALLAX_SIGNING_KEY`    | Generated             | Signs records (Ed25519)       |
| `PARALLAX_PORT`           | `8100`                | Port on your machine          |
| `SANCTIONS_DIR`           | Clarium's sample list | Folder with real watch lists  |
| `SANCTIONS_MAX_AGE_HOURS` | `876000`              | Set to `72` with real lists   |

Keep `.env` safe. Without `PARALLAX_MASTER_KEY` no record can be read again, and
a new `PARALLAX_SIGNING_KEY` makes old signatures fail.

The service also reads `PARALLAX_REVIEW_SCORE`, `PARALLAX_BLOCK_SCORE`,
`PARALLAX_MODEL_NAME` and `PARALLAX_MARKET_SYMBOL`. Tracing starts when
`VANTAGE_SERVICE_NAME` is set and
[`vantage_py`](services/vantage/middleware/python) is installed.

The compose file runs Clarium in development mode and does not require KYC, so
that payments can be tried for customers that were never onboarded. Review both
before any real use.

## Behaviour when something fails

| Failure                    | What happens                                                         |
| -------------------------- | -------------------------------------------------------------------- |
| Clarium cannot check       | `503`, and nothing is decided or stored                              |
| Cortex cannot score        | The payment goes to `review`, never to `approve`                     |
| DataSync has no prices     | The decision is made and the record says there were none             |
| The seal cannot be written | The decision stands, is listed as unsealed and is retried on request |

## Tests

```bash
pip install -e "./decision[test]"
make test
```

The root workflow [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs:

| Jobs         | What they cover                                                   |
| ------------ | ----------------------------------------------------------------- |
| Lint         | Formatting, unused code, shell scripts, workflow, compose file    |
| Decision     | Parallax tests, including tampering and failure cases             |
| Services     | The test suites of DataSync, BridgeX, Clarium, Cortex and Vantage |
| End to end   | 200 payments decided, replayed and re-run                         |
| Docker stack | `make up`, `make demo` and `make replay`                          |

GitHub only runs workflows in the root `.github` folder. The workflow files under
`services/` are inactive.

## Repository layout

```text
decision/     the Parallax decision service (package parallax-ledger)
services/     datasync, bridgex, clarium, cortex, vantage
scripts/      settings, seed data, demo and the local stack
infra/        database setup for the compose stack
```

## Limitations

- Replay checks every record it is given. It does not notice that a whole row
  was deleted from the database.
- Erasing a customer makes the Parallax record unreadable. Clarium keeps its own
  copy of the check, under its own retention rules.
- What if cannot change how facts are gathered, such as the velocity window or
  the watch lists, because it uses the facts that were recorded.
- Replay needs the model version it names to stay in the registry, and records
  made by another version of the rule engine are refused.
- One request handles at most 5000 decisions. It says when it left some out, and
  `make replay` then fails. Narrow the selection with `--since` and `--until`.

## Roadmap

| Phase | Content                                        | State   |
| ----- | ---------------------------------------------- | ------- |
| 0     | One repository, one start command              | Done    |
| 1     | Decision, pre-payment check and record         | Done    |
| 2     | Exact replay                                   | Done    |
| 3     | What if runs and comparison                    | Done    |
| 4     | BridgeX bank feed and market crime patterns    | Planned |
| 5     | Signed receipts, a verify tool and a dashboard | Planned |
| 6     | A guard against model and rule drift           | Planned |

## License

Each service keeps its own license file in its folder.
