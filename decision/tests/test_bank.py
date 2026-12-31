"""The bank feed flags what already happened. It never blocks."""

import hashlib
import hmac
import json
import time
from datetime import datetime, timedelta, timezone

import pytest
from conftest import ADMIN
from parallax_decision import bank
from parallax_decision.database import BankEvent, utcnow
from sqlalchemy import func, select, update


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

    def send(ids, secret=None, expect=202, event="transactions.new", body=None):
        body = event_body(ids, event) if body is None else body
        key = (secret or world.webhook_secret).encode()
        signature = "sha256=" + hmac.new(key, body, hashlib.sha256).hexdigest()
        response = client.post(
            "/v1/bank/webhook",
            content=body,
            headers={"X-BridgeX-Signature": signature},
        )
        assert response.status_code == expect, response.text
        if expect == 202 and response.json()["queued"]:
            settle(client)
        return response.json()

    return send


def events(client):
    return client.get("/v1/bank/events", headers=ADMIN).json()


def settle(client):
    """Wait until the worker has tried every event once."""
    query = select(func.count(BankEvent.id)).where(
        BankEvent.done_at.is_(None), BankEvent.attempts == 0
    )

    async def untried():
        async with client.app.state.parallax.sessions() as db:
            return await db.scalar(query)

    for _ in range(200):
        if not client.portal.call(untried):
            return
        time.sleep(0.02)
    raise AssertionError("The bank event was not worked through")


def event_body(ids, event="transactions.new"):
    return json.dumps(
        {
            "eventType": event,
            "data": {"transaction_ids": ids},
            "institutionId": "chase",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }
    ).encode()


def make_due(client):
    """Skip the wait before the next attempt."""

    async def now():
        async with client.app.state.parallax.sessions() as db:
            await db.execute(update(BankEvent).values(due_at=utcnow()))
            await db.commit()

    client.portal.call(now)
    for _ in range(200):
        if not events(client)["waiting"]:
            return
        time.sleep(0.02)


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
    assert announce(["out", "tea", "in"])["queued"]
    assert events(client) == {"waiting": 0, "done": 1, "failed": []}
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
    body = event_body(["a", "b"])
    assert announce([], body=body)["queued"]
    assert not announce([], body=body)["queued"]  # the same delivery again
    assert announce(["b", "a"])["queued"]  # the same news in another event
    assert len(listed(client)) == 2


def test_a_failed_event_is_kept_and_tried_again(client, world, announce):
    world.transactions = [transaction("a", 10)]
    world.down.add("clarium")
    assert announce(["a"])["queued"]  # accepted even so
    assert events(client)["waiting"] == 1 and listed(client) == []
    world.down.clear()
    make_due(client)
    assert events(client)["done"] == 1
    assert [row["transaction_id"] for row in listed(client)] == ["bank:a"]


def test_an_event_is_given_up_on_and_can_be_retried(
    client, world, announce, monkeypatch
):
    monkeypatch.setattr(bank, "MAX_ATTEMPTS", 1)
    announce(["gone"])  # BridgeX does not list it
    [failed] = events(client)["failed"]
    assert "0 of the 1" in failed["error"]
    world.transactions = [transaction("gone", 10)]
    retried = client.post("/v1/bank/events/retry", headers=ADMIN).json()
    assert retried == {"retried": 1}
    settle(client)
    assert events(client) == {"waiting": 0, "done": 1, "failed": []}


def test_the_time_the_bank_gave_is_used(client, world, announce):
    moment = (datetime.now(timezone.utc) - timedelta(hours=30)).replace(microsecond=0)
    timed = {**transaction("t", 10), "datetime": moment.isoformat()}
    world.transactions = [timed]
    announce(["t"])
    [row] = listed(client)
    assert record(client, row["decision_id"])["decided_at"] == moment.isoformat()


def test_only_a_signed_event_is_read(client, announce, pay):
    announce(["a"], secret="someone else", expect=401)
    announce([], body=b"not json", expect=422)
    announce([], body=b"[1]", expect=422)
    announce([], body=b'{"eventType": "transactions.new"}', expect=422)
    assert not announce([], event="balance.update")["queued"]
    announce([], body=b"x" * 70_000, expect=413)


def test_api_callers_cannot_take_bank_ids(pay):
    pay("bank:123", expect=422)
