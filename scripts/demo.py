"""
A month of made up payments, decided, replayed and re-run under a changed rule.

Exits non zero if any decision fails to replay, or if the what-if result is not
exactly the set of decisions the changed rule should affect.
"""

import argparse
import os
import random
import sys
import uuid
from datetime import datetime, timedelta, timezone

import httpx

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
            "customer_id": f"customer-{rng.randrange(20):02d}",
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


if __name__ == "__main__":
    main()
