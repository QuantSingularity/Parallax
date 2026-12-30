"""Stored evaluations repeat exactly, and decision hashes can be sealed."""

from datetime import datetime, timedelta, timezone

from src.config import settings

from .conftest import SERVICE_KEY

SERVICE = {"X-API-Key": SERVICE_KEY}


def payment(transaction_id, **changes):
    return {
        "transaction_id": transaction_id,
        "user_id": "cust-1",
        "amount": 12_000,
        "currency": "USD",
        **changes,
    }


async def check(client, body):
    response = await client.post("/aml/check", json=body, headers=SERVICE)
    assert response.status_code == 201, response.text
    return response.json()


async def evaluate(client, *cases):
    response = await client.post(
        "/evidence/evaluate", json={"cases": list(cases)}, headers=SERVICE
    )
    assert response.status_code == 200, response.text
    return response.json()["verdicts"]


async def test_a_stored_evaluation_gives_the_same_verdict(client, monkeypatch):
    first = await check(client, payment("t-1", destination_country="RU"))
    # Settings changed later must not change what the stored evaluation says.
    monkeypatch.setattr(settings, "aml_high_risk_score", 0.01)
    monkeypatch.setattr(settings, "aml_velocity_max_transactions", 0)
    [verdict] = await evaluate(client, first["evaluation"])
    for field in ("risk_score", "flagged", "status", "flag_reasons"):
        assert verdict[field] == first[field]


async def test_changed_rules_change_the_verdict_without_side_effects(client):
    first = await check(client, payment("t-2", amount=900))
    case = first["evaluation"]
    for rules in case["rulesets"].values():
        rules["aml_rules"]["ctr_threshold"] = 500
    [verdict] = await evaluate(client, case)
    assert not first["flagged"] and verdict["flagged"]
    again = await check(client, payment("t-3", amount=1))
    assert again["evaluation"]["facts"]["recent_count"] == 1  # evaluate added nothing


async def test_velocity_is_measured_from_the_time_of_the_payment(client):
    start = datetime.now(timezone.utc) - timedelta(days=5)
    for hour in (0, 2, 4):
        moment = (start + timedelta(hours=hour)).isoformat()
        result = await check(client, payment(f"old-{hour}", occurred_at=moment))
    assert result["evaluation"]["facts"]["recent_count"] == 0
    assert len(result["evaluation"]["facts"]["history_usd"]) == 2
    now = await check(client, payment("new"))
    assert now["evaluation"]["facts"]["history_usd"] == []


async def test_a_retry_with_the_same_time_is_the_same_check(client):
    body = payment("t-4", occurred_at=datetime.now(timezone.utc).isoformat())
    first = await check(client, body)
    assert (await check(client, body))["id"] == first["id"]
    changed = payment("t-4")
    response = await client.post("/aml/check", json=changed, headers=SERVICE)
    assert response.status_code == 409


async def test_payment_times_outside_the_window_are_refused(client):
    now = datetime.now(timezone.utc)
    for moment in (now + timedelta(hours=1), now - timedelta(days=365)):
        response = await client.post(
            "/aml/check",
            json=payment("t-5", occurred_at=moment.isoformat()),
            headers=SERVICE,
        )
        assert response.status_code == 422


async def test_listed_counterparties_are_held_without_saying_why(
    client, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "sanctions_screening_enabled", True)
    monkeypatch.setattr(settings, "sanctions_list_dir", str(tmp_path / "missing"))
    held = await check(
        client, payment("t-6", amount=5, counterparty_name="Any Counterparty")
    )
    assert held["flagged"]
    assert held["flag_reasons"] == ["Held for manual compliance review"]
    assert held["evaluation"]["facts"]["manual_hold"] is True
    assert "screening_details" not in held


async def test_evaluate_refuses_unknown_engines_and_broken_rules(client):
    case = (await check(client, payment("t-7")))["evaluation"]
    wrong_engine = {**case, "engine": "0"}
    response = await client.post(
        "/evidence/evaluate", json={"cases": [wrong_engine]}, headers=SERVICE
    )
    assert response.status_code == 409
    broken = {**case, "rulesets": {"US": {"transaction_limits": 5}}}
    response = await client.post(
        "/evidence/evaluate", json={"cases": [broken]}, headers=SERVICE
    )
    assert response.status_code == 422
    stranger = {"X-API-Key": "x" * 40}
    response = await client.post("/evidence/evaluate", json={}, headers=stranger)
    assert response.status_code == 401


async def test_a_decision_is_sealed_once(client):
    body = {"decision_id": "dec-1", "record_hash": "a" * 64}
    created = await client.post("/evidence/seals", json=body, headers=SERVICE)
    repeated = await client.post("/evidence/seals", json=body, headers=SERVICE)
    assert (created.status_code, repeated.status_code) == (201, 200)
    assert repeated.json()["event_hash"] == created.json()["event_hash"]
    other = {**body, "record_hash": "b" * 64}
    conflict = await client.post("/evidence/seals", json=other, headers=SERVICE)
    assert conflict.status_code == 409
    found = await client.get("/evidence/seals/dec-1", headers=SERVICE)
    assert found.json()["record_hash"] == "a" * 64
    looked_up = await client.post(
        "/evidence/seals/lookup",
        json={"decision_ids": ["dec-1", "nope"]},
        headers=SERVICE,
    )
    assert looked_up.json() == {"seals": {"dec-1": "a" * 64}}
    missing = await client.get("/evidence/seals/nope", headers=SERVICE)
    assert missing.status_code == 404
    verify = await client.get("/audit/verify")
    assert verify.json()["valid"] is True
