"""Unit tests for goatobs.setup — the public entrypoint."""

import os
from typing import Any
from unittest.mock import patch

import pytest
from goatobs import setup as goatobs_setup
from goatobs.setup import setup_observability


def test_setup_observability_no_op_when_disabled():
    """OTEL_ENABLED unset/false → no SDKs initialized, no env mutations."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env["OTEL_ENABLED"] = "false"
    with patch.dict(os.environ, env, clear=True):
        # Doesn't raise. Doesn't import optional providers.
        setup_observability(service_name="testsvc")


def test_setup_observability_requires_environment_when_enabled():
    """When OTEL_ENABLED=true but ENVIRONMENT is unset, raises clearly."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env["OTEL_ENABLED"] = "true"
    env.pop("ENVIRONMENT", None)
    with patch.dict(os.environ, env, clear=True):
        try:
            setup_observability(service_name="testsvc")
        except RuntimeError as e:
            assert "ENVIRONMENT" in str(e)
        else:
            raise AssertionError("expected RuntimeError when ENVIRONMENT is unset")


def test_setup_observability_initializes_when_enabled(monkeypatch):
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "test")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4317")

    # Just check it doesn't raise — full smoke is in the deployed env.
    setup_observability(service_name="testsvc")


@pytest.fixture
def logging_calls(monkeypatch) -> list[dict[str, Any]]:
    """`setup_observability` enabled, with the three setups it runs stubbed:
    the keyword arguments of each `setup_logging` call."""
    monkeypatch.setenv("OTEL_ENABLED", "true")
    monkeypatch.setenv("ENVIRONMENT", "test")
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(
        goatobs_setup, "setup_logging", lambda **kwargs: calls.append(kwargs)
    )
    monkeypatch.setattr(goatobs_setup, "setup_metrics", lambda **kwargs: None)
    monkeypatch.setattr(goatobs_setup, "setup_tracing", lambda **kwargs: None)
    return calls


def test_setup_observability_forwards_extra_log_processors(logging_calls):
    def processor(_logger, _method, event_dict):
        return event_dict

    setup_observability(service_name="testsvc", extra_log_processors=[processor])

    [call] = logging_calls
    assert list(call["extra_processors"]) == [processor]


def test_setup_observability_adds_no_log_processors_by_default(logging_calls):
    setup_observability(service_name="testsvc")

    [call] = logging_calls
    assert list(call["extra_processors"]) == []
