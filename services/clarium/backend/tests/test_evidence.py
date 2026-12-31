"""Stored evaluations repeat exactly, and decision hashes can be sealed."""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from src.config import settings
from src.models import AMLCheck, WebhookDelivery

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


async def test_every_seal_can_be_listed_a_page_at_a_time(client):
    for n in range(5):
        body = {"decision_id": f"dec-{n}", "record_hash": str(n) * 64}
        await client.post("/evidence/seals", json=body, headers=SERVICE)
    after, listed = 0, []
    while after is not None:
        response = await client.get(
            f"/evidence/seals?after={after}&limit=2", headers=SERVICE
        )
        page = response.json()
        listed += [seal["decision_id"] for seal in page["seals"]]
        after = page["next"]
    assert listed == [f"dec-{n}" for n in range(5)]


async def facts(client, ids, **changes):
    response = await client.post(
        "/evidence/facts",
        json={"transaction_ids": ids, **changes},
        headers=SERVICE,
    )
    assert response.status_code == 200, response.text
    return response.json()["facts"]


async def test_the_velocity_window_can_be_changed_after_the_fact(client):
    start = datetime.now(timezone.utc) - timedelta(days=1)
    for hour in (0, 2, 4):
        moment = (start + timedelta(hours=hour)).isoformat()
        await check(client, payment(f"v-{hour}", amount=5, occurred_at=moment))
    ids = ["v-0", "v-2", "v-4", "unknown"]
    narrow = await facts(client, ids, velocity_window_minutes=60)
    wide = await facts(client, ids, velocity_window_minutes=600)
    assert [narrow[i]["recent_count"] for i in ids[:3]] == [0, 0, 0]
    # Only what came before each check counts, as it did at the time.
    assert [wide[i]["recent_count"] for i in ids[:3]] == [0, 1, 2]
    assert "unknown" not in wide


async def test_names_can_be_screened_against_the_list_as_it_is_now(client):
    await check(client, payment("s-1", counterparty_name="Ivan Listed"))
    before = await facts(client, ["s-1"], screen_again=True)
    assert before["s-1"]["pep_match"] is False
    entry = {"full_name": "Ivan Listed", "country": "RU", "position": "Minister"}
    added = await client.post("/admin/pep", json=entry)
    assert added.status_code in (200, 201), added.text
    after = await facts(client, ["s-1"], screen_again=True)
    assert after["s-1"]["pep_match"] is True


async def test_personal_data_can_be_erased(client, sessions, monkeypatch):
    body = payment("e-1", counterparty_name="Jane Roe", sender_name="John Doe")
    first = await check(client, body)
    ids = {"transaction_ids": ["e-1", "unknown"]}
    refused = await client.post("/evidence/erase", json=ids, headers=SERVICE)
    assert refused.status_code == 403  # not named in ERASURE_SERVICES

    monkeypatch.setattr(settings, "erasure_services", "payments")
    done = await client.post("/evidence/erase", json=ids, headers=SERVICE)
    assert done.json() == {"erased": 1}

    async with sessions() as db:
        stored = await db.scalar(
            select(AMLCheck).where(AMLCheck.transaction_id == "e-1")
        )
        sent = list(await db.scalars(select(WebhookDelivery)))
    assert stored.counterparty_name is None and stored.sender_name is None
    assert stored.user_id.startswith("erased:")
    assert all("user_id" not in delivery.payload for delivery in sent)
    # What was decided stays, and so does a sound audit chain.
    assert float(stored.risk_score) == first["risk_score"]
    assert (await client.get("/audit/verify")).json()["valid"] is True
    assert await facts(client, ["e-1"], screen_again=True) == {}
