"""geoapi's logs never carry the key in an exception's text.

An upstream error (an `httpx.HTTPStatusError`) names the request URL with its
query, so its traceback holds any `apikey=`. `geoapi.main` sets logging up at
import, differently with and without OTEL_ENABLED, and uvicorn then applies
its own logging config: each case runs in a fresh interpreter that imports
the app, applies uvicorn's config as `fastapi run` does after that import,
and logs such an error on a geoapi logger and on uvicorn's error logger
(where an unhandled route error lands).
"""

import os
import subprocess
import sys

_SCRIPT = """
import logging
import logging.config

import geoapi.main  # noqa: F401
import structlog
import uvicorn.config

logging.config.dictConfig(uvicorn.config.LOGGING_CONFIG)

URL = "https://geo.example.org/wms?apikey=K1"


def fail():
    raise RuntimeError(f"Client error '401 Unauthorized' for url '{URL}'")


for name in ("geoapi.gateway", "uvicorn.error"):
    try:
        fail()
    except RuntimeError:
        logging.getLogger(name).exception("upstream failed")
if STRUCTLOG:
    try:
        fail()
    except RuntimeError:
        structlog.get_logger("geoapi.gateway").exception("upstream failed")
logging.getLogger("uvicorn.error").info("Started server process [%d]", 42)
"""


def _output(*, otel: bool) -> str:
    environ = {k: v for k, v in os.environ.items() if not k.startswith("OTEL_")}
    env = {**environ, "AUTH": "false", "OTEL_ENABLED": "true" if otel else "false"}
    if otel:
        # An empty endpoint exports nowhere (console spans only, no metrics).
        env.update({"ENVIRONMENT": "dev", "OTEL_EXPORTER_OTLP_ENDPOINT": ""})
    script = f"STRUCTLOG = {otel}\n{_SCRIPT}"
    done = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    return done.stdout + done.stderr


def _assert_redacted(output: str, *, tracebacks: int) -> None:
    assert "K1" not in output
    assert output.count("apikey=***") >= tracebacks
    assert "Traceback" in output
    assert "--- Logging error ---" not in output
    # uvicorn's formatters still get the arguments they format.
    assert "Started server process [42]" in output


def test_exception_text_is_redacted_without_otel() -> None:
    _assert_redacted(_output(otel=False), tracebacks=2)


def test_exception_text_is_redacted_with_otel() -> None:
    _assert_redacted(_output(otel=True), tracebacks=3)
