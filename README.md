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
- [Patterns](#patterns)
- [Bank feed](#bank-feed)
- [Receipts](#receipts)
- [Dashboard](#dashboard)
- [Drift guard](#drift-guard)
- [Settings](#settings)
- [Behaviour when something fails](#behaviour-when-something-fails)
- [Tests](#tests)
- [Repository layout](#repository-layout)
- [Limitations](#limitations)
- [Roadmap](#roadmap)

## What it does

| Question                                    | How Parallax answers it                                        |
| ------------------------------------------- | -------------------------------------------------------------- |
| Should this payment go through?             | Compliance rules, sanctions screening, patterns and a model    |
| Why was it blocked?                         | The reasons are part of the record                             |
| Can you prove that is what happened?        | The record is hashed, signed and sealed in an audit chain      |
| Would the same inputs give the same answer? | Replay computes every decision again and reports differences   |
| What would a new rule have changed?         | What if lists each decision that would differ, with no effects |
| Can a customer be forgotten?                | Destroying their key makes their records unreadable            |
| Can someone else check a decision?          | A signed receipt verifies with the public key alone            |
| What if the model stops fitting the data?   | It loses its say and rules decide until a person restores it   |

## Architecture

Parallax is one new service in front of five existing ones.

| Part                                    | Role in Parallax                                         | Connected |
| --------------------------------------- | -------------------------------------------------------- | --------- |
| [`decision`](decision)                  | Decides, records, replays, simulates and shows           | Yes       |
| [Clarium](services/clarium/README.md)   | Rules, sanctions screening and the audit chain           | Yes       |
| [Cortex](services/cortex/README.md)     | Model registry, scoring and drift statistics             | Yes       |
| [DataSync](services/datasync/README.md) | Market prices at the time of the payment                 | Yes       |
| [BridgeX](services/bridgex/README.md)   | Bank transactions, by signed webhook (sandbox mode here) | Yes       |
| [Vantage](services/vantage/README.md)   | Traces and metrics, switched on by a setting             | Optional  |

```mermaid
flowchart LR
    client[Your application] -->|payment| parallax[Parallax decision service]
    bridgex[BridgeX: bank connections] -->|signed webhook| parallax
    analyst[Investigator] -->|dashboard| parallax
    parallax -->|check and seal| clarium[Clarium: rules, sanctions, audit chain]
    parallax -->|score and drift| cortex[Cortex: registry, serving, drift]
    parallax -->|hourly prices| datasync[DataSync: market data]
    parallax --> store[(Encrypted, signed records)]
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
    P->>P: look for patterns, combine, encrypt, hash, sign and store
    P->>C: seal the record hash
    P-->>A: outcome, reasons and record hash
```

### How the outcome is chosen

| Outcome   | When                                                                                            |
| --------- | ----------------------------------------------------------------------------------------------- |
| `block`   | The rules block it, or the score is at or above the block score (0.95)                          |
| `review`  | The rules flag it, a pattern is found, the score is at or above 0.60, or a live model is silent |
| `approve` | Everything else                                                                                 |

In shadow mode the model is still scored and recorded, and has no say. A bank
feed transaction has already happened, so it is never blocked: what would be
blocked goes to review.

### What a record holds

| Field        | Content                                                           |
| ------------ | ----------------------------------------------------------------- |
| `source`     | `api` or `bank`                                                   |
| `payment`    | The request as received                                           |
| `rules`      | Engine version, rule sets, facts and policy used, and the verdict |
| `market`     | Symbol and hourly closes                                          |
| `patterns`   | Version, settings, bank context and the patterns found            |
| `model`      | Name, version, artifact hash, mode, features and score            |
| `thresholds` | Review and block scores in force                                  |
| `outcome`    | Outcome and reasons                                               |
| `trace`      | Trace id when tracing is on, and the time each step took          |

Records are encrypted with a key for each customer. The tables hold a keyed
alias in place of the customer id, and no names.

## Quick start

Requires Docker with Compose, and `make`.

```bash
make up      # creates .env with random keys, then builds and starts everything
make demo    # the whole story on made up data, ending with injected drift
make replay  # recompute every stored decision and compare
make down    # stop and keep the data; "make reset" deletes it
```

Only Parallax publishes a port, on `127.0.0.1:8100`, so nothing clashes with
other services on your machine. The dashboard is at
`http://127.0.0.1:8100/ui`.

If you started an earlier version of this stack, run `make reset` once: the bank
feed database is only created on an empty volume.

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
PostgreSQL with TimescaleDB, Redis, `psql`, a Python environment for each
service and a built BridgeX server. The command is at the top of the script.

## API

Send the key in the `X-API-Key` header. The caller key can only ask for
decisions; everything that reads records needs the admin key.

| Method and path                  | Key    | Purpose                                       |
| -------------------------------- | ------ | --------------------------------------------- |
| `POST /v1/decisions`             | Caller | Decide a payment                              |
| `GET /v1/decisions`              | Admin  | List decisions, by outcome, customer or time  |
| `GET /v1/decisions/{id}`         | Admin  | One full record, with its signature           |
| `GET /v1/decisions/{id}/receipt` | Admin  | A signed receipt, optionally with the record  |
| `GET /v1/public-key`             | None   | The key that checks receipts                  |
| `POST /v1/replay`                | Admin  | Compute stored decisions again                |
| `POST /v1/whatif`                | Admin  | Run stored decisions with changes             |
| `POST /v1/bank/connect`          | Admin  | Link a bank institution and register for news |
| `POST /v1/bank/webhook`          | Signed | BridgeX announces new transactions            |
| `GET /v1/drift`                  | Admin  | Whether the model is live or in shadow        |
| `POST /v1/drift/baseline`        | Admin  | Take recent decisions as normal               |
| `POST /v1/drift/check`           | Admin  | Compare decisions since then with the normal  |
| `POST /v1/drift/resume`          | Admin  | Give the model its say back                   |
| `POST /v1/seals/retry`           | Admin  | Seal records that could not be sealed         |
| `DELETE /v1/customers/{id}/key`  | Admin  | Destroy a customer's key                      |
| `GET /ui`                        | None   | The dashboard page, which holds no data       |
| `GET /health`                    | None   | Liveness                                      |

Sending the same payment again returns the first decision. Reusing a
`transaction_id` for different data is refused with `409`. Ids starting with
`bank:` are reserved for the bank feed.

## Replay

Replay reads nothing from the outside world. It takes what each record holds and
computes the decision again.

| Checked   | A difference means                                             |
| --------- | -------------------------------------------------------------- |
| Integrity | The stored record was altered, or does not match its signature |
| Seal      | The record is not the one sealed in the audit chain            |
| Rules     | The rule engine no longer gives the same verdict               |
| Features  | The code that builds model inputs has changed                  |
| Patterns  | The same inputs no longer give the same patterns               |
| Model     | The model file is not the one used, or it scores differently   |
| Outcome   | The outcome does not follow from what the record holds         |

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
| `patterns`      | `minimum_usd`, `volatile_market`, `pass_through_share`, `repeat_count`               |
| `model_mode`    | `live` or `shadow`: with or without the model's say                                  |
| `use_market`    | `false` to run without market data                                                   |

A misspelt setting is an error, so a typo cannot look like "nothing changes".

```bash
docker compose exec -T parallax parallax whatif - < changes.json
```

## Patterns

Patterns join a payment with what else is known. They only look at payments to
exchanges of at least 1,000 US dollars, and a hit sends the payment to review.

| Pattern                       | Found when                                                | Needs       |
| ----------------------------- | --------------------------------------------------------- | ----------- |
| `exchange_in_volatile_market` | The hourly spread of the day before is 1% or more         | Market data |
| `pass_through_to_exchange`    | Money in over two days is at least 80% of what now leaves | Bank feed   |
| `repeated_exchange_payments`  | Three or more payments to exchanges within two days       | Bank feed   |

Whether market context improves detection is not proven. It can be measured: ask
what if with `{"model_mode": "shadow"}` for rules and patterns alone, or
`{"use_market": false}` for no market data, and compare the decisions that move.
That shows how much changes. Showing that the changes are better needs real
decisions with known outcomes.

## Bank feed

`POST /v1/bank/connect` with `{"institution_id": "chase"}` registers a webhook
with BridgeX and links the institution. Each new outgoing transaction is then
decided like any payment, with the source `bank`.

- The webhook body must carry a valid BridgeX signature.
- A repeated event changes nothing, so BridgeX can retry safely.
- The customer is `bank:<account id>` and the transaction `bank:<id>`.
- Money coming in is not decided. It is used as context for what leaves.

The compose stack runs BridgeX in sandbox mode. `POST /v1/sandbox/transactions`
on BridgeX adds a made up transaction, and `make demo` uses it.

## Receipts

A receipt states what was decided, why, by which rule engine and model, and the
hash of the full record, signed with Ed25519. Anyone holding the public key can
check it without access to Parallax:

```bash
parallax verify receipt.json --public-key <key from GET /v1/public-key>
```

The key must reach the checker by another road than the receipt, because a forger
would write their own key into a forged one. A receipt shows that Parallax issued
those words and that they have not changed. It does not show that the decision
was right. Add `?include_record=true` to attach the full record, which holds
personal data.

## Dashboard

Open `/ui` and enter the admin key. It lists decisions, shows each one as a
timeline from arrival to seal, replays, runs what if and downloads receipts. The
key stays in the page's memory and is not stored.

## Drift guard

1. `POST /v1/drift/baseline` takes the latest scored decisions (200 by default,
   50 at least) as normal.
2. `POST /v1/drift/check` compares the decisions made since with that baseline.
   The stack also checks every five minutes.
3. When the population stability index of the amount, country risk, exchange
   share or payment rate reaches 0.25, the model goes into shadow mode. Rules and
   patterns keep deciding.
4. A person looks, then calls `POST /v1/drift/resume`. It never returns to live
   by itself, and later checks only compare decisions made after the resume.

No baseline is set for you: set one once real traffic looks normal.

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
| `BRIDGEX_ENCRYPTION_KEY`  | Generated             | Protects BridgeX's secrets    |
| `SANCTIONS_DIR`           | Clarium's sample list | Folder with real watch lists  |
| `SANCTIONS_MAX_AGE_HOURS` | `876000`              | Set to `72` with real lists   |

| Service setting                | Default                                | Purpose                                     |
| ------------------------------ | -------------------------------------- | ------------------------------------------- |
| `PARALLAX_REVIEW_SCORE`        | `0.60`                                 | Score that sends a payment to review        |
| `PARALLAX_BLOCK_SCORE`         | `0.95`                                 | Score that blocks a payment                 |
| `PARALLAX_MODEL_NAME`          | `parallax-risk`                        | Model in Cortex                             |
| `PARALLAX_MARKET_SYMBOL`       | `BTC/USD`                              | Market looked up in DataSync                |
| `BRIDGEX_URL`                  | Empty: bank feed off                   | Where BridgeX is                            |
| `BRIDGEX_CLIENT_ID`, `_SECRET` | Empty                                  | BridgeX app credentials                     |
| `BRIDGEX_CALLBACK_URL`         | `http://parallax:8100/v1/bank/webhook` | Where BridgeX sends events                  |
| `CORTEX_DRIFT_URL`             | Empty: drift guard off                 | Cortex's drift service                      |
| `CORTEX_DRIFT_KEY`             | Empty                                  | Cortex admin key, needed to store baselines |
| `PARALLAX_DRIFT_WINDOW`        | `200`                                  | Decisions in a baseline or a check          |
| `PARALLAX_DRIFT_PSI`           | `0.25`                                 | Index at which a feature counts as drifted  |
| `PARALLAX_DRIFT_CHECK_SECONDS` | `0` (compose: `300`)                   | Timer for checks, `0` for only when asked   |

Keep `.env` safe. Without `PARALLAX_MASTER_KEY` no record can be read again, and
a new `PARALLAX_SIGNING_KEY` makes old signatures fail.

Tracing starts when `VANTAGE_SERVICE_NAME` is set and
[`vantage_py`](services/vantage/middleware/python) is installed.

The compose file runs Clarium in development mode and does not require KYC, so
that payments can be tried for customers that were never onboarded. It uses the
public sandbox app from BridgeX's seed data and allows webhooks over http inside
its own network. Review all of this before any real use.

## Behaviour when something fails

| Failure                               | What happens                                                         |
| ------------------------------------- | -------------------------------------------------------------------- |
| Clarium cannot check                  | `503`, and nothing is decided or stored                              |
| Cortex cannot score                   | The payment goes to `review`, never to `approve`                     |
| DataSync has no prices                | The decision is made and the record says there were none             |
| The seal cannot be written            | The decision stands, is listed as unsealed and is retried on request |
| BridgeX webhook fails                 | BridgeX retries, and transactions already recorded are skipped       |
| A drift check fails                   | The mode stays as it was, and the next check tries again             |
| Clarium or Cortex is an older version | It is named: `503` for Clarium, `review` for Cortex                  |

## Tests

```bash
pip install -e "./decision[test]"
make test
```

The root workflow [`.github/workflows/ci.yml`](.github/workflows/ci.yml) runs:

| Jobs         | What they cover                                                   |
| ------------ | ----------------------------------------------------------------- |
| Lint         | Formatting, unused code, shell scripts, workflow, compose file    |
| Decision     | Parallax tests, including tampering, forgery and failure cases    |
| Services     | The test suites of DataSync, BridgeX, Clarium, Cortex and Vantage |
| End to end   | The demo: decide, replay, re-run, bank feed, receipt and drift    |
| Docker stack | `make up`, `make demo` and `make replay`                          |

GitHub only runs workflows in the root `.github` folder. The workflow files under
`services/` are inactive.

## Repository layout

```text
decision/     the Parallax decision service and dashboard (package parallax-ledger)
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
  made by another version of the rule engine or the patterns are refused.
- The bank feed has only run against BridgeX's sandbox. Banks give a date and no
  time, and a transaction is flagged after the money has moved.
- Patterns and their limits are starting points, not tuned on real cases.
- The drift guard watches the model's inputs, not whether its answers are right,
  and not the rules.
- Parallax holds Cortex's admin key to store drift baselines. Run without
  `CORTEX_DRIFT_URL` if that is not acceptable.
- The stack runs without Kafka, so Cortex's drift service logs a warning about it
  every few seconds. Parallax only uses its statistics, which do not need it.
- One request handles at most 5000 decisions. It says when it left some out, and
  `make replay` then fails. Narrow the selection with `--since` and `--until`.

## Roadmap

| Phase | Content                                        | State |
| ----- | ---------------------------------------------- | ----- |
| 0     | One repository, one start command              | Done  |
| 1     | Decision, pre-payment check and record         | Done  |
| 2     | Exact replay                                   | Done  |
| 3     | What if runs and comparison                    | Done  |
| 4     | BridgeX bank feed and market crime patterns    | Done  |
| 5     | Signed receipts, a verify tool and a dashboard | Done  |
| 6     | A guard against model drift                    | Done  |

## License

Each service keeps its own license file in its folder.
