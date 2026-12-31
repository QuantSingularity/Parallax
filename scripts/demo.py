"""
A month of made up payments, decided, replayed and re-run under a changed rule.
Then a test bank transfer, a signed receipt, and inputs drifting away.

Exits non zero if any step does not turn out as it should.
"""

import argparse
import os
import random
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "decision" / "src"))
from parallax_decision.receipts import check as check_receipt  # noqa: E402

NEW_THRESHOLD = 5000


def payments(count: int, seed: int) -> list:
    rng = random.Random(seed)
    run = uuid.uuid4().hex[:8]
    now = datetime.now(timezone.utc)
    moments = sorted(
        now - timedelta(minutes=rng.randrange(60, 29 * 24 * 60)) for _ in range(count)
    )
    result = []
    for number, moment in enumerate(moments):
        kind = rng.choices(
            ["shop", "large", "exchange", "abroad", "listed"], [62, 16, 14, 6, 2]
        )[0]
        payment = {
            "transaction_id": f"demo-{run}-{number:04d}",
            # New customers each run, so earlier runs do not add to their totals.
            "customer_id": f"customer-{run}-{rng.randrange(20):02d}",
            "amount": round(rng.uniform(5, 900), 2),
            "currency": "USD",
            "source_country": "US",
            "destination_country": "US",
            "counterparty_name": rng.choice(["Corner Market", "City Utilities"]),
            "occurred_at": moment.isoformat(),
        }
        if kind == "large":
            payment["amount"] = round(rng.uniform(3000, 14000), 2)
        elif kind == "exchange":
            payment["amount"] = round(rng.uniform(500, 9000), 2)
            payment["counterparty_name"] = "Kraken Exchange"
        elif kind == "abroad":
            payment["destination_country"] = rng.choice(["RU", "NG", "KP"])
        elif kind == "listed":
            # A made up person from Clarium's sample watch list.
            payment["counterparty_name"] = "Dmitar Vostrikov"
        result.append(payment)
    return result


def ask(client: httpx.Client, method: str, path: str, key: str, **kwargs):
    response = client.request(method, path, headers={"X-API-Key": key}, **kwargs)
    if response.status_code >= 400:
        sys.exit(f"{method} {path} -> {response.status_code}: {response.text[:300]}")
    return response.json()


def bank_transfer(client: httpx.Client, admin: str) -> dict:
    """Money comes into a sandbox account and leaves for an exchange."""
    ask(client, "POST", "/v1/bank/connect", admin, json={"institution_id": "chase"})
    feed = httpx.Client(
        base_url=os.environ["BRIDGEX_URL"],
        headers={
            "X-Client-Id": os.environ["BRIDGEX_CLIENT_ID"],
            "X-Client-Secret": os.environ["BRIDGEX_CLIENT_SECRET"],
        },
        timeout=30,
    )
    with feed:
        for amount, merchant in ((-5000, "Acme Payroll"), (4000, "Coinbase")):
            body = {
                "institution_id": "chase",
                "amount": amount,
                "merchant_name": merchant,
            }
            for _ in range(60):
                response = feed.post("/v1/sandbox/transactions", json=body)
                if response.status_code != 409:  # waiting for the first sync
                    break
                time.sleep(1)
            if response.status_code != 201:
                sys.exit(f"BridgeX: {response.status_code} {response.text[:200]}")
    wanted = "bank:" + response.json()["transaction"]["id"]
    for _ in range(90):
        rows = ask(client, "GET", "/v1/decisions?newest_first=true&limit=200", admin)
        for row in rows:
            if row["transaction_id"] == wanted:
                return row
        time.sleep(1)
    sys.exit("The bank transfer never arrived")


def proof(client: httpx.Client, admin: str, decision_id: str) -> None:
    path = f"/v1/decisions/{decision_id}/receipt?include_record=true"
    document = ask(client, "GET", path, admin)
    public_key = client.get("/v1/public-key").json()["public_key"]
    if check_receipt(document, public_key):
        sys.exit("A genuine receipt did not verify")
    document["receipt"]["outcome"] = "approve"
    if not check_receipt(document, public_key):
        sys.exit("An edited receipt verified")
    print("The signed receipt verifies, and an edited copy of it does not")


def drift(client: httpx.Client, key: str, admin: str) -> None:
    def send(batch: list) -> None:
        for payment in batch:
            ask(client, "POST", "/v1/decisions", key, json=payment)

    ask(client, "POST", "/v1/drift/baseline", admin)
    send(payments(200, 11))
    result = ask(client, "POST", "/v1/drift/check", admin)
    if result["mode"] != "live":
        sys.exit(f"Ordinary traffic was taken for drift: {result}")
    unusual = payments(100, 13)
    for payment in unusual:
        payment["amount"] = round(payment["amount"] * 20, 2)
    send(unusual)
    result = ask(client, "POST", "/v1/drift/check", admin)
    if result["mode"] != "shadow":
        sys.exit(f"Injected drift went unnoticed: {result}")
    print(
        f"Payments 20 times larger moved the model to shadow mode "
        f"(PSI {result['psi']['amount_usd']:.2f} on amount)"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=200)
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--model-version", help="also try this registered model")
    args = parser.parse_args()
    key = os.environ["PARALLAX_API_KEY"]
    admin = os.environ["PARALLAX_ADMIN_KEY"]
    url = os.getenv("PARALLAX_URL", "http://127.0.0.1:8100")

    with httpx.Client(base_url=url, timeout=600) as client:
        # An earlier run that was interrupted may have left the model in shadow.
        ask(client, "POST", "/v1/drift/resume", admin)
        started = datetime.now(timezone.utc).isoformat()
        sent = payments(args.count, args.seed)
        replies = [
            ask(client, "POST", "/v1/decisions", key, json=payment) for payment in sent
        ]
        counts = {
            outcome: sum(r["outcome"] == outcome for r in replies)
            for outcome in ("approve", "review", "block")
        }
        print(f"Decided {len(replies)} payments: {counts}")
        again = ask(client, "POST", "/v1/decisions", key, json=sent[0])
        if again != replies[0]:
            sys.exit("A retried payment got a different answer")

        selection = {"since": started}
        result = ask(client, "POST", "/v1/replay", admin, json=selection)
        print(
            f"Replayed {result['checked']}: {result['matched']} match, "
            f"{len(result['mismatches'])} differ"
        )
        if result["mismatches"] or result["matched"] != len(replies):
            sys.exit(f"Replay failed: {result['mismatches'][:3]}")
        # A decision made without the model, the market or a seal would still
        # replay, so check that each of them was really there.
        path = f"/v1/decisions/{replies[-1]['decision_id']}"
        kept = ask(client, "GET", path, admin)
        record = kept["record"]
        if result["unsealed"] or not kept["sealed"]:
            sys.exit(f"{result['unsealed']} decisions were not sealed")
        if record["model"]["score"] is None or not record["market"]:
            sys.exit("A decision was made without the model or market data")
        print(
            f"Each record is signed and sealed; the last one used model "
            f"version {record['model']['version']} and "
            f"{len(record['market']['closes'])} hourly prices"
        )

        change = {"rules": {"*": {"aml_rules": {"ctr_threshold": NEW_THRESHOLD}}}}
        result = ask(
            client,
            "POST",
            "/v1/whatif",
            admin,
            json={**selection, "changes": change},
        )
        expected = {
            payment["transaction_id"]
            for payment, reply in zip(sent, replies)
            if reply["outcome"] == "approve" and payment["amount"] >= NEW_THRESHOLD
        }
        changed = {item["transaction_id"] for item in result["changed"]}
        print(
            f"Lowering the reporting threshold to {NEW_THRESHOLD} would change "
            f"{len(changed)} decisions: {result['moves']}"
        )
        if changed != expected:
            sys.exit(f"What-if differs from what the rule says: {changed ^ expected}")

        if args.model_version:
            change = {"model_version": args.model_version}
            result = ask(
                client,
                "POST",
                "/v1/whatif",
                admin,
                json={**selection, "changes": change},
            )
            print(
                f"Model version {args.model_version} would change "
                f"{len(result['changed'])} decisions: {result['moves']}"
            )

        for label, change in (
            ("Rules and patterns alone", {"model_mode": "shadow"}),
            ("Without market data", {"use_market": False}),
        ):
            body = {**selection, "changes": change}
            result = ask(client, "POST", "/v1/whatif", admin, json=body)
            print(f"{label}: {len(result['changed'])} of {result['evaluated']} differ")

        row = bank_transfer(client, admin)
        record = ask(client, "GET", f"/v1/decisions/{row['decision_id']}", admin)[
            "record"
        ]
        codes = [hit["code"] for hit in record["patterns"]["hits"]]
        if row["outcome"] != "review" or "pass_through_to_exchange" not in codes:
            sys.exit(f"The transfer was not flagged: {row['outcome']} {codes}")
        if not record["market"] or not record["market"]["closes"]:
            sys.exit("The transfer was flagged without market context")
        print("A bank transfer to an exchange was flagged, with market context:")
        for reason in record["outcome"]["reasons"]:
            print(f"  - {reason}")
        proof(client, admin, row["decision_id"])

        drift(client, key, admin)
        result = ask(client, "POST", "/v1/replay", admin, json=selection)
        if result["mismatches"] or result["truncated"]:
            sys.exit(f"Replay failed: {result['mismatches'][:3]}")
        print(f"All {result['checked']} decisions of this run still replay")
        audit = ask(client, "POST", "/v1/audit", admin)
        if audit["missing"] or audit["sealed"] < len(replies):
            sys.exit(f"Sealed decisions are missing: {audit}")
        print(f"None of the {audit['sealed']} sealed decisions is missing")
        verdict = {"label": "legitimate"}
        path = f"/v1/decisions/{row['decision_id']}/feedback"
        ask(client, "POST", path, admin, json=verdict)
        if ask(client, "GET", "/v1/feedback", admin)["labelled"] < 1:
            sys.exit("The label was not counted")
        ask(client, "POST", "/v1/drift/resume", admin)


if __name__ == "__main__":
    main()
