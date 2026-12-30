"""Receipts fail when edited, and drift takes the model's say away."""

import copy
import json

import pytest
from parallax_decision import cli
from parallax_decision.receipts import check

from conftest import ADMIN


def receipt(client, pay, include_record=True):
    reply = pay("a", amount=20_000)
    path = f"/v1/decisions/{reply['decision_id']}/receipt"
    params = {"include_record": include_record}
    document = client.get(path, params=params, headers=ADMIN).json()
    key = client.get("/v1/public-key").json()["public_key"]
    return document, key


def test_an_edited_receipt_fails_verification(client, pay):
    document, key = receipt(client, pay)
    assert check(document, key) == []
    for part, field, value in (
        ("receipt", "outcome", "approve"),
        ("receipt", "reasons", []),
        ("record", "thresholds", {}),
    ):
        edited = copy.deepcopy(document)
        edited[part][field] = value
        assert check(edited, key), (part, field)
    assert check(document, "AAAA") and check({}, key) and check([], key)


def test_the_verify_command(client, pay, tmp_path, capsys):
    document, key = receipt(client, pay, include_record=False)
    path = tmp_path / "receipt.json"
    path.write_text(json.dumps(document, indent=2))
    cli.main(["verify", str(path), "--public-key", key])
    assert "VERIFIED: a was decided review" in capsys.readouterr().out
    document["receipt"]["outcome"] = "approve"
    path.write_text(json.dumps(document))
    for extra in (["--public-key", key], []):
        with pytest.raises(SystemExit) as stopped:
            cli.main(["verify", str(path), *extra])
        assert stopped.value.code not in (0, None)


def send(pay, prefix, amount):
    return [pay(f"{prefix}-{n}", amount=amount) for n in range(50)]


def drift(client, action, expect=200):
    response = client.post(f"/v1/drift/{action}", headers=ADMIN)
    assert response.status_code == expect, response.text
    return response.json()


def test_injected_drift_switches_the_model_to_shadow(client, pay, world):
    world.model_weight["1"] = 0.7  # the model alone asks for review
    drift(client, "check", expect=409)
    drift(client, "baseline", expect=409)
    send(pay, "base", 50)
    assert drift(client, "baseline")["samples"] == 50
    drift(client, "check", expect=409)  # nothing new to compare yet

    send(pay, "same", 50)
    assert drift(client, "check")["mode"] == "live"
    assert pay("before")["outcome"] == "review"

    send(pay, "odd", 9000)
    result = drift(client, "check")
    assert (result["mode"], result["drifted"]) == ("shadow", ["amount_usd"])
    after = pay("after")
    assert after["outcome"] == "approve" and after["score"] == 0.7
    assert "shadow mode" in after["reasons"][-1]
    replayed = client.post("/v1/replay", json={}, headers=ADMIN).json()
    assert replayed["mismatches"] == []

    assert drift(client, "resume")["mode"] == "live"
    assert pay("resumed")["outcome"] == "review"
    # The drift that was looked at does not switch the model off again.
    drift(client, "check", expect=409)
    send(pay, "still", 9000)
    assert drift(client, "check")["mode"] == "shadow"


def test_what_if_rules_alone_or_without_the_market(client, pay, world):
    world.model_weight["1"] = 0.7
    pay("a")
    body = {"changes": {"model_mode": "shadow"}}
    result = client.post("/v1/whatif", json=body, headers=ADMIN).json()
    assert result["moves"] == {"review -> approve": 1}
    body = {"changes": {"use_market": False}}
    result = client.post("/v1/whatif", json=body, headers=ADMIN).json()
    assert result["evaluated"] == 1 and result["moves"] == {}


def test_the_dashboard_is_served_with_a_strict_policy(client):
    for path in ("/ui", "/ui/app.js", "/ui/app.css"):
        response = client.get(path)
        assert response.status_code == 200
        assert "default-src 'none'" in response.headers["content-security-policy"]
    assert client.get("/ui/../config.py").status_code == 404
    assert client.get("/ui/nothing").status_code == 404
