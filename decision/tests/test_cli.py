"""The command line prints keys and readable reports."""

import json

import pytest
from parallax_decision import cli
from parallax_decision.config import load_settings


def test_new_keys_are_accepted_by_the_settings():
    env = dict(line.split("=", 1) for line in cli.new_keys().splitlines())
    env.update(
        {
            name: "x"
            for name in (
                "CLARIUM_URL",
                "CLARIUM_API_KEY",
                "CORTEX_URL",
                "CORTEX_API_KEY",
                "DATASYNC_URL",
                "DATASYNC_API_KEY",
            )
        }
    )
    assert load_settings(env).model_name == "parallax-risk"
    with pytest.raises(ValueError, match="PARALLAX_ADMIN_KEY"):
        load_settings({**env, "PARALLAX_ADMIN_KEY": "short"})


def test_reports(monkeypatch, capsys, tmp_path):
    replies = {
        "/v1/replay": {
            "checked": 2,
            "matched": 1,
            "erased": 0,
            "unsealed": 0,
            "mismatches": [{"decision_id": "dec_1", "problems": ["altered"]}],
        },
        "/v1/whatif": {
            "evaluated": 2,
            "unchanged": 1,
            "unreadable": [],
            "moves": {"approve -> review": 1},
            "changed": [{"transaction_id": "t-9", "reasons": ["threshold"]}],
        },
    }
    monkeypatch.setattr(cli, "call", lambda path, body: replies[path])
    with pytest.raises(SystemExit) as stopped:
        cli.main(["replay"])
    assert stopped.value.code == 1
    changes = tmp_path / "changes.json"
    changes.write_text(json.dumps({"model_version": "2"}))
    cli.main(["whatif", str(changes)])
    output = capsys.readouterr().out
    assert "dec_1: altered" in output and "t-9: threshold" in output


def test_a_partial_replay_does_not_pass(monkeypatch, capsys):
    reply = {
        "checked": 1,
        "matched": 1,
        "erased": 0,
        "unsealed": 0,
        "mismatches": [],
        "truncated": True,
    }
    monkeypatch.setattr(cli, "call", lambda path, body: reply)
    with pytest.raises(SystemExit) as stopped:
        cli.main(["replay"])
    assert stopped.value.code == 1
    assert "--since" in capsys.readouterr().err
