"""Upgrades, key rotation, seal retry, the audit of rows, erasure and labels."""

import base64
import json
import os
import time
from dataclasses import replace

import httpx
import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from conftest import ADMIN
from fastapi.testclient import TestClient
from parallax_decision import cli
from parallax_decision.api import build
from parallax_decision.crypto import key_id, public_of
from parallax_decision.database import Base, Decision, open_database
from parallax_decision.migrations import migrate
from parallax_decision.receipts import check
from sqlalchemy import delete, inspect, text

SERVICES = ("clarium", "cortex", "datasync", "bridgex", "drift", "registry")


def run(client, statement):
    async def execute():
        async with client.app.state.parallax.sessions() as db:
            await db.execute(statement)
            await db.commit()

    client.portal.call(execute)


def start(world, settings):
    transports = {s: world.transport(s) for s in SERVICES}
    return TestClient(build(settings, **transports))


def waiting_for(condition):
    for _ in range(200):
        if condition():
            return True
        time.sleep(0.02)
    return False


# ------------------------------------------------------------- migrations


async def test_migrations_give_the_schema_the_code_expects(tmp_path):
    engine, _ = open_database(f"sqlite+aiosqlite:///{tmp_path}/new.db")
    await migrate(engine)
    await migrate(engine)  # a second start changes nothing

    def differences(connection):
        return compare_metadata(MigrationContext.configure(connection), Base.metadata)

    async with engine.connect() as connection:
        assert await connection.run_sync(differences) == []
    await engine.dispose()


async def test_a_database_from_before_migrations_keeps_its_data(tmp_path):
    engine, _ = open_database(f"sqlite+aiosqlite:///{tmp_path}/old.db")
    await migrate(engine, "0001")
    async with engine.begin() as connection:
        # The first releases had these tables and no record of migrations.
        await connection.execute(text("DROP TABLE alembic_version"))
        await connection.execute(
            text(
                "INSERT INTO customer_keys (customer_ref, created_at) "
                "VALUES ('kept', '2026-01-01')"
            )
        )
    await migrate(engine)
    async with engine.connect() as connection:
        kept = await connection.scalar(text("SELECT customer_ref FROM customer_keys"))
        columns = await connection.run_sync(
            lambda c: {col["name"] for col in inspect(c).get_columns("decisions")}
        )
    assert kept == "kept" and "signing_key_id" in columns
    await engine.dispose()


# ------------------------------------------------------------- key rotation


def test_old_records_and_receipts_survive_a_key_rotation(world, settings):
    body = {"transaction_id": "a", "customer_id": "c", "amount": 5}
    with start(world, settings) as client:
        first = client.post("/v1/decisions", json=body, headers=ADMIN).json()
        path = f"/v1/decisions/{first['decision_id']}"
        receipt = client.get(path + "/receipt", headers=ADMIN).json()
    old = public_of(settings.signing_key)

    changes = dict(
        line.split("=", 1)
        for line in cli.rotated(settings.signing_key, "").splitlines()
    )
    assert changes["PARALLAX_RETIRED_PUBLIC_KEYS"] == old
    rotated = replace(
        settings,
        signing_key=changes["PARALLAX_SIGNING_KEY"],
        retired_public_keys=(old,),
    )
    with start(world, rotated) as client:
        assert client.get(path, headers=ADMIN).status_code == 200
        keys = client.get("/v1/public-key").json()
        assert keys["retired"] == [old] and keys["public_key"] != old
        client.post(
            "/v1/decisions", json={**body, "transaction_id": "b"}, headers=ADMIN
        )
        replayed = client.post("/v1/replay", json={}, headers=ADMIN).json()
        assert replayed["mismatches"] == [] and replayed["matched"] == 2
    assert check(receipt, [keys["public_key"], old]) == []
    assert check(receipt, keys["public_key"]) != []
    assert receipt["receipt"]["key_id"] == key_id(old)

    # Without the old key listed, what it signed is no longer trusted.
    with start(world, replace(rotated, retired_public_keys=())) as client:
        assert client.get(path, headers=ADMIN).status_code == 500


def test_a_second_rotation_keeps_every_earlier_key(settings):
    first = cli.rotated(settings.signing_key, "")
    signing, retired = (line.split("=", 1)[1] for line in first.splitlines())
    second = cli.rotated(signing, retired)
    # newest first
    assert second.splitlines()[1].split("=", 1)[1] == f"{public_of(signing)},{retired}"


def test_a_retired_key_must_be_a_public_key(settings):
    with pytest.raises(ValueError):
        replace(settings, retired_public_keys=(base64.b64encode(b"x").decode(),))


def test_the_verify_command_takes_several_keys(client, pay, tmp_path, capsys, settings):
    decision = pay("a")
    path = f"/v1/decisions/{decision['decision_id']}/receipt"
    file = tmp_path / "r.json"
    file.write_text(json.dumps(client.get(path, headers=ADMIN).json()))
    other = public_of(base64.b64encode(os.urandom(32)).decode())
    key = client.get("/v1/public-key").json()["public_key"]
    cli.main(["verify", str(file), "--public-key", other, "--public-key", key])
    assert "VERIFIED" in capsys.readouterr().out


# ------------------------------------------------------------- seals and rows


def test_unsealed_decisions_are_sealed_without_being_asked(world, settings):
    body = {"transaction_id": "a", "customer_id": "c", "amount": 5}
    with start(world, replace(settings, seal_retry_seconds=1)) as client:
        working = world.clarium

        def busy(request):
            if request.url.path == "/evidence/seals":
                return httpx.Response(503, json={"detail": "busy"})
            return working(request)

        world.clarium = busy
        client.post("/v1/decisions", json=body, headers=ADMIN)
        assert world.seals == {}
        world.clarium = working
        assert waiting_for(lambda: world.seals)


def test_a_deleted_row_is_noticed(client, pay):
    decisions = [pay(f"t-{n}") for n in range(5)]
    assert client.post("/v1/audit", headers=ADMIN).json() == {
        "sealed": 5,
        "missing": [],
    }
    run(client, delete(Decision).where(Decision.transaction_id == "t-3"))
    assert client.post("/v1/replay", json={}, headers=ADMIN).json()["matched"] == 4
    found = client.post("/v1/audit", headers=ADMIN).json()
    assert found["missing"] == [decisions[3]["decision_id"]]


def test_a_long_history_is_read_a_page_at_a_time(client, pay):
    for n in range(5):
        pay(f"t-{n}")
    after, checked = None, []
    while True:
        body = {"limit": 2, **({"after": after} if after else {})}
        page = client.post("/v1/replay", json=body, headers=ADMIN).json()
        checked.append(page["checked"])
        after = page["next_after"]
        if after is None:
            break
    assert checked == [2, 2, 1] and not page["truncated"]


def test_the_model_in_use_is_protected(client, world):
    assert waiting_for(lambda: world.retained)
    assert world.retained == ["parallax-risk"]


# ------------------------------------------------------------- erasure


def test_erasure_can_reach_clarium(client, world, pay):
    pay("a", customer_id="gone")
    pay("b", customer_id="gone")
    pay("c", customer_id="stays")
    path = "/v1/customers/gone/key"
    assert client.delete(path, headers=ADMIN).json() == {"keys_destroyed": 1}
    assert world.erased == []  # only when asked
    result = client.delete(path + "?clarium=true", headers=ADMIN).json()
    assert result == {"clarium_erased": 2, "keys_destroyed": 0}
    assert sorted(world.erased) == ["a", "b"]


# ------------------------------------------------------------- what if


def test_facts_can_be_gathered_again(client, world, pay):
    pay("a", amount=100)
    world.regathered["a"] = {"amount": 20_000}
    body = {"changes": {"velocity_window_minutes": 5}}
    result = client.post("/v1/whatif", json=body, headers=ADMIN).json()
    assert result["moves"] == {"approve -> review": 1}


# ------------------------------------------------------------- labels


def give(client, decision, label, expect=200):
    path = f"/v1/decisions/{decision['decision_id']}/feedback"
    response = client.post(path, json={"label": label}, headers=ADMIN)
    assert response.status_code == expect, response.text


def test_labels_are_reported_by_signal(client, pay):
    large, small = pay("large", amount=20_000), pay("small")
    give(client, large, "fraud")
    give(client, large, "legitimate")  # corrected: the newest one counts
    give(client, small, "fraud")
    give(client, small, "nonsense", expect=422)
    give(client, {"decision_id": "dec_none"}, "fraud", expect=404)
    report = client.get("/v1/feedback", headers=ADMIN).json()
    assert report["labelled"] == 2 and report["fraud_approved"] == 1
    assert report["signals"] == {
        "rules": {"fraud": 0, "legitimate": 1, "precision": 0.0}
    }
    path = f"/v1/decisions/{large['decision_id']}"
    assert client.get(path, headers=ADMIN).json()["label"] == "legitimate"

    # A change shows what it would do to the cases whose truth is known.
    body = {"changes": {"rules": {"*": {"aml_rules": {"ctr_threshold": 30_000}}}}}
    result = client.post("/v1/whatif", json=body, headers=ADMIN).json()
    assert result["labelled"] == {"legitimate now approved": 1}


def test_a_model_that_is_often_wrong_loses_its_say(client, world, pay):
    world.model_weight["1"] = 0.7  # asks for review on everything
    decisions = [pay(f"t-{n}") for n in range(20)]
    for decision in decisions:
        give(client, decision, "legitimate")
    result = client.post("/v1/drift/check", headers=ADMIN).json()
    assert result["answers"] == {"labelled": 20, "error": 1.0}
    assert result["mode"] == "shadow"
    client.post("/v1/drift/resume", headers=ADMIN)
    assert client.post("/v1/drift/check", headers=ADMIN).status_code == 409


def test_a_change_in_how_often_rules_flag_is_reported(client, pay):
    for n in range(50):
        pay(f"base-{n}")
    client.post("/v1/drift/baseline", headers=ADMIN)
    for n in range(50):
        pay(f"later-{n}", amount=20_000 if n % 2 else 50)
    result = client.post("/v1/drift/check", headers=ADMIN).json()
    assert result["rules"] == {"flagged_share": 0.5, "baseline": 0.0, "drifted": True}


# ------------------------------------------------------------- command line


def test_the_replay_command_reads_every_page_and_audits(
    client, pay, monkeypatch, capsys
):
    for n in range(3):
        pay(f"t-{n}")

    def call(path, body):
        if path == "/v1/replay":
            body = {**body, "limit": 2}
        return client.post(path, json=body, headers=ADMIN).json()

    monkeypatch.setattr(cli, "call", call)
    cli.main(["replay"])
    out = capsys.readouterr().out
    assert "Replayed 3: 3 match" in out and "database: 0" in out

    run(client, delete(Decision).where(Decision.transaction_id == "t-1"))
    with pytest.raises(SystemExit) as stopped:
        cli.main(["replay"])
    assert stopped.value.code == 1
    assert "database: 1" in capsys.readouterr().out
