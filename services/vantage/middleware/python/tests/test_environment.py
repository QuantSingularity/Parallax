"""The constructor reads VANTAGE_* for whatever it is not given."""

import pytest
from vantage_py import Vantage


def test_constructor_reads_the_environment(monkeypatch):
    monkeypatch.setenv("VANTAGE_SERVICE_NAME", "from-env")
    monkeypatch.setenv("VANTAGE_ENVIRONMENT", "staging")
    monkeypatch.setenv("VANTAGE_USE_GRPC", "false")
    monkeypatch.setenv("VANTAGE_TRACE_SAMPLE_RATE", "0.25")
    config = Vantage().config
    assert (config.service_name, config.environment) == ("from-env", "staging")
    assert (config.use_grpc, config.sample_rate) == (False, 0.25)
    assert Vantage.from_env().config == config


def test_arguments_win_over_the_environment(monkeypatch):
    monkeypatch.setenv("VANTAGE_ENVIRONMENT", "staging")
    monkeypatch.setenv("VANTAGE_USE_GRPC", "true")
    monkeypatch.setenv("VANTAGE_TRACE_SAMPLE_RATE", "not a number")
    config = Vantage(
        "explicit", environment="prod", use_grpc=False, sample_rate=0.0
    ).config
    assert (config.service_name, config.environment) == ("explicit", "prod")
    assert (config.use_grpc, config.sample_rate) == (False, 0.0)


def test_a_service_name_is_required(monkeypatch):
    monkeypatch.delenv("VANTAGE_SERVICE_NAME", raising=False)
    with pytest.raises(ValueError, match="VANTAGE_SERVICE_NAME"):
        Vantage()
