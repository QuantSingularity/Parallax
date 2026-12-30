"""Deciding, recording, retrying and failing."""

import json
import sqlite3
from contextlib import closing

import httpx
from parallax_decision.crypto import digest, verify
from parallax_decision.outcome import decide

from conftest import ADMIN, CALLER


def test_each_outcome(pay):
    assert pay("a")["outcome"] == "approve"
    assert pay("b", amount=20_000)["outcome"] == "review"
    assert pay("c", destination_country="KP")["outcome"] == "block"
    held = pay("d", counterparty_name="Kraken Exchange")
    assert held["outcome"] == "review"
    assert held["reasons"] == ["Model score 0.70 is at or above 0.60"]


def test_the_record_is_complete_signed_and_sealed(client, pay, world):
    reply = pay("a", counterparty_name="Corner Market")
    found = client.get(f"/v1/decisions/{reply['decision_id']}", headers=ADMIN).json()
    record = found["record"]
    assert record["payment"]["currency"] == "USD"
    assert record["model"]["version"] == "1"
    assert record["model"]["artifact_sha256"] == "1" * 64
    assert len(record["market"]["closes"]) == 24
    assert record["rules"]["evaluation"]["rulesets"]["US"]
    assert verify(found["public_key"], found["record_hash"], found["signature"])
    assert found["sealed"]
    assert world.seals[reply["decision_id"]] == found["record_hash"]


def test_nothing_personal_is_stored_in_the_clear(client, pay, settings):
    pay("a", counterparty_name="Jane Counterparty")
    path = settings.database_url.split("///")[1]
    with closing(sqlite3.connect(path)) as database:
        dump = "\n".join(database.iterdump())
    assert "Jane Counterparty" not in dump and "cust-1" not in dump


def test_a_retry_returns_the_first_decision(pay, world):
    first = pay("a")
    world.threshold = 1  # rules changed in between
    assert pay("a") == first
    pay("a", expect=409, amount=999)


def test_no_rules_means_no_decision(client, pay, world):
    world.down.add("clarium")
    reply = pay("a", expect=503)
    assert "nothing was decided" in reply["detail"]
    assert client.get("/v1/decisions", headers=ADMIN).json() == []


def test_a_refused_payment_says_why(pay):
    assert pay("a", expect=422, currency="XXX")["detail"] == "Unknown currency"


def test_without_the_model_nothing_is_approved(pay, world):
    world.down.add("cortex")
    reply = pay("a")
    assert reply["outcome"] == "review" and reply["score"] is None


def test_without_market_data_a_decision_is_still_made(client, pay, world):
    world.down.add("datasync")
    reply = pay("a")
    found = client.get(f"/v1/decisions/{reply['decision_id']}", headers=ADMIN).json()
    assert found["record"]["market"] is None


def test_seals_are_retried(client, pay, world):
    original = world.clarium

    def no_seals(request):
        if request.url.path == "/evidence/seals":
            raise httpx.ConnectError("down", request=request)
        return original(request)

    world.clarium = no_seals
    reply = pay("a")
    assert reply["outcome"] == "approve" and not world.seals
    world.clarium = original
    world.down.clear()
    response = client.post("/v1/seals/retry", headers=ADMIN)
    assert response.json() == {"sealed": 1}
    assert reply["decision_id"] in world.seals


def test_erasing_a_customer_makes_their_records_unreadable(client, pay):
    reply = pay("a")
    other = pay("b", customer_id="cust-2")
    erased = client.delete("/v1/customers/cust-1/key", headers=ADMIN)
    assert erased.json() == {"keys_destroyed": 1}
    path = f"/v1/decisions/{reply['decision_id']}"
    assert client.get(path, headers=ADMIN).status_code == 410
    assert client.get(f"/v1/decisions/{other['decision_id']}", headers=ADMIN).is_success
    pay("a", expect=410)
    # The customer can come back; old records stay unreadable.
    pay("c")
    assert client.get(path, headers=ADMIN).status_code == 410


def test_only_the_admin_key_reads_records(client, pay):
    pay("a")
    assert client.get("/v1/decisions", headers=CALLER).status_code == 401
    assert client.get("/v1/decisions").status_code == 401
    assert client.post("/v1/replay", json={}, headers=CALLER).status_code == 401
    assert client.get("/health").status_code == 200


def test_bad_payments_are_refused(client):
    for change in ({"amount": -1}, {"surprise": 1}, {"counterparty_name": "a\x00"}):
        body = {"transaction_id": "t", "customer_id": "c", "amount": 1, **change}
        response = client.post("/v1/decisions", json=body, headers=CALLER)
        assert response.status_code == 422


def test_a_blocked_verdict_wins_over_a_low_score():
    verdict = {"status": "blocked", "flagged": True, "flag_reasons": ["x"]}
    thresholds = {"review_score": 0.6, "block_score": 0.95}
    assert decide(verdict, 0.0, thresholds) == ("block", ["x"])
    clear = {"status": "clear", "flagged": False, "flag_reasons": []}
    assert decide(clear, 0.99, thresholds)[0] == "block"
    assert digest(b"") != digest(b" ")


def test_an_unchanged_clarium_is_named_and_not_a_500(client, pay, world):
    original = world.clarium

    def without(request):
        reply = original(request)
        body = json.loads(reply.content)
        body.pop("evaluation", None)
        return httpx.Response(reply.status_code, json=body)

    world.clarium = without
    reply = pay("a", expect=503)
    assert "not the version" in reply["detail"]


def test_an_unchanged_cortex_sends_the_payment_to_review(client, pay, world):
    original = world.cortex

    def without(request):
        body = json.loads(original(request).content)
        del body["artifact_sha256"]
        return httpx.Response(200, json=body)

    world.cortex = without
    reply = pay("a")
    assert reply["outcome"] == "review" and reply["score"] is None
