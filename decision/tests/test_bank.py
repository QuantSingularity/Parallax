"""The bank feed flags what already happened. It never blocks."""

import hashlib
import hmac
import json
from datetime import datetime, timezone

import pytest

from conftest import ADMIN


def transaction(txn_id, amount, merchant="Corner Market", account="acc-1"):
    return {
        "id": txn_id,
        "accountId": account,
        "amount": amount,
        "currency": "USD",
        "description": f"{merchant} Purchase",
        "merchantName": merchant,
        "date": datetime.now(timezone.utc).date().isoformat(),
    }


@pytest.fixture
def announce(client, world):
    assert client.post("/v1/bank/connect", json={}, headers=ADMIN).status_code == 200

    def send(ids, secret=None, expect=200, event="transactions.new", body=None):
        if body is None:
            body = json.dumps(
                {
                    "eventType": event,
                    "data": {"transaction_ids": ids},
                    "institutionId": "chase",
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                }
            ).encode()
        key = (secret or world.webhook_secret).encode()
        signature = "sha256=" + hmac.new(key, body, hashlib.sha256).hexdigest()
        response = client.post(
            "/v1/bank/webhook",
            content=body,
            headers={"X-BridgeX-Signature": signature},
        )
        assert response.status_code == expect, response.text
        return response.json()

    return send


def listed(client):
    return client.get("/v1/decisions", headers=ADMIN).json()


def record(client, decision_id):
    return client.get(f"/v1/decisions/{decision_id}", headers=ADMIN).json()["record"]


def test_a_transfer_to_an_exchange_is_flagged_with_context(client, world, announce):
    world.transactions = [
        transaction("in", -5000, "Acme Payroll"),
        transaction("out", 4000, "Coinbase"),
        transaction("tea", 4),
    ]
    counts = announce(["out", "tea", "in"])
    assert (counts["assessed"], counts["incoming"]) == (2, 1)
    assert world.links == ["chase"]

    rows = {row["transaction_id"]: row for row in listed(client)}
    assert rows["bank:tea"]["outcome"] == "approve"
    assert rows["bank:out"]["outcome"] == "review"
    found = record(client, rows["bank:out"]["decision_id"])
    assert found["source"] == "bank" and found["market"]["closes"]
    codes = [hit["code"] for hit in found["patterns"]["hits"]]
    assert codes == ["exchange_in_volatile_market", "pass_through_to_exchange"]
    result = client.post("/v1/replay", json={}, headers=ADMIN).json()
    assert result["mismatches"] == [] and result["matched"] == 2


def test_a_bank_payment_is_never_blocked(client, world, announce):
    world.model_weight["1"] = 1.0
    world.transactions = [transaction("out", 40, "Kraken")]
    announce(["out"])
    [row] = listed(client)
    assert row["outcome"] == "review"
    reasons = record(client, row["decision_id"])["outcome"]["reasons"]
    assert any("cannot" in r or "not stopped" in r for r in reasons)


def test_a_delivery_can_be_repeated(client, world, announce):
    world.transactions = [transaction("a", 10), transaction("b", 20)]
    assert announce(["a", "b"])["assessed"] == 2
    again = announce(["a", "b", "gone"])
    assert (again["assessed"], again["known"], again["missing"]) == (0, 2, 1)
    assert len(listed(client)) == 2


def test_a_failure_is_reported_so_that_bridgex_retries(client, world, announce):
    world.transactions = [transaction("a", 10)]
    world.down.add("clarium")
    announce(["a"], expect=503)
    world.down.clear()
    assert announce(["a"])["assessed"] == 1


def test_only_a_signed_event_is_read(client, announce, pay):
    announce(["a"], secret="someone else", expect=401)
    announce([], body=b"not json", expect=422)
    announce([], body=b"[1]", expect=422)
    assert announce([], event="balance.update")["assessed"] == 0
    announce([], body=b"x" * 70_000, expect=413)


def test_api_callers_cannot_take_bank_ids(pay):
    pay("bank:123", expect=422)
