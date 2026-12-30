"""Replay finds any change. What if changes nothing."""

import sqlite3
from contextlib import closing

import pytest

from conftest import ADMIN


def replay(client):
    response = client.post("/v1/replay", json={}, headers=ADMIN)
    assert response.status_code == 200, response.text
    return response.json()


def what_if(client, changes, expect=200):
    response = client.post("/v1/whatif", json={"changes": changes}, headers=ADMIN)
    assert response.status_code == expect, response.text
    return response.json()


def month(pay):
    pay("small")
    pay("medium", amount=7000)
    pay("large", amount=20_000)
    pay("exchange", counterparty_name="Kraken Exchange")


def test_everything_replays(client, pay, world):
    month(pay)
    world.threshold = 1  # today's rules do not matter to old decisions
    result = replay(client)
    assert (result["checked"], result["matched"], result["mismatches"]) == (4, 4, [])


def test_a_limit_that_leaves_decisions_out_is_reported(client, pay):
    month(pay)
    for limit, expected in ((3, (3, True)), (4, (4, False))):
        result = client.post("/v1/replay", json={"limit": limit}, headers=ADMIN).json()
        assert (result["checked"], result["truncated"]) == expected
    body = {"limit": 1, "changes": {"thresholds": {"review_score": 0.8}}}
    result = client.post("/v1/whatif", json=body, headers=ADMIN).json()
    assert (result["evaluated"], result["truncated"]) == (1, True)


@pytest.mark.parametrize(
    "tamper, problem",
    [
        ("UPDATE decisions SET outcome = 'approve'", "outcome"),
        ("UPDATE decisions SET signature = 'AAAA'", "signature"),
        ("UPDATE decisions SET record_hash = 'ff'", "hash"),
    ],
)
def test_a_changed_database_row_is_found(client, pay, settings, tamper, problem):
    pay("large", amount=20_000)
    path = settings.database_url.split("///")[1]
    with closing(sqlite3.connect(path)) as database, database:
        database.execute(tamper)
    [found] = replay(client)["mismatches"]
    assert problem in " ".join(found["problems"])


def test_a_record_that_differs_from_its_seal_is_found(client, pay, world):
    reply = pay("a")
    world.seals[reply["decision_id"]] = "0" * 64
    [found] = replay(client)["mismatches"]
    assert "audit chain" in found["problems"][0]
    del world.seals[reply["decision_id"]]
    [found] = replay(client)["mismatches"]
    assert "seal is missing" in found["problems"][0]


def test_a_swapped_model_file_is_found(client, pay, world):
    pay("a")
    world.artifacts["1"] = "9" * 64
    [found] = replay(client)["mismatches"]
    assert found["problems"] == ["model: the artifact is not the one that was used"]


def test_changed_scoring_code_is_found(client, pay, world):
    pay("a")
    world.model_weight["1"] = 0.1
    [found] = replay(client)["mismatches"]
    assert found["problems"][0].startswith("model: score was")


def test_a_lower_threshold_lists_exactly_what_changes(client, pay, world):
    month(pay)
    world.calls.clear()
    change = {"rules": {"*": {"aml_rules": {"ctr_threshold": 5000}}}}
    result = what_if(client, change)
    assert [c["transaction_id"] for c in result["changed"]] == ["medium"]
    assert result["moves"] == {"approve -> review": 1}
    assert result["evaluated"] == 4 and result["unchanged"] == 3
    # Nothing that creates a case, a log or a seal was called.
    assert world.calls == [("clarium", "/evidence/evaluate")]


def test_another_model_or_threshold_can_be_tried(client, pay):
    month(pay)
    result = what_if(client, {"model_version": "2"})
    assert result["moves"] == {"approve -> review": 2, "review -> block": 1}
    result = what_if(client, {"thresholds": {"review_score": 0.8}})
    assert [c["transaction_id"] for c in result["changed"]] == ["exchange"]


@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"rules": {"*": {"aml_rules": {"ctr_treshold": 1}}}},
        {"rules": {"GB": {"aml_rules": {"ctr_threshold": 1}}}},
        {"policy": {"velocity_window_minutes": 5}},
        {"thresholds": {"review_score": 2}},
        {"model_version": "404"},
        {"surprise": True},
    ],
)
def test_changes_that_would_mislead_are_refused(client, pay, changes):
    pay("a")
    what_if(client, changes, expect=422)


def test_erased_records_are_counted_not_replayed(client, pay):
    pay("a")
    pay("b", customer_id="cust-2")
    client.delete("/v1/customers/cust-1/key", headers=ADMIN)
    result = replay(client)
    assert (result["checked"], result["matched"], result["erased"]) == (1, 1, 1)
