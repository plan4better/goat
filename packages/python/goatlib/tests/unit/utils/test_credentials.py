"""`postgres_attach_target` keeps the password out of the connection string
DuckDB gets; `redact_credentials`, `redact_secrets`, the two log filters and
`redact_exception_text` remove credentials from text, log lines and the
exceptions they carry."""

import io
import json
import logging
import random
import re
import time
from collections.abc import Iterator
from urllib.parse import quote, quote_plus

import duckdb
import pytest
from goatlib.utils import credentials
from goatlib.utils.credentials import (
    RedactingExceptionFilter,
    RedactingLogFilter,
    postgres_attach_target,
    postgres_uri,
    redact_credentials,
    redact_exception_text,
    redact_secrets,
    redact_url,
    replace_secrets,
    without_password,
)


@pytest.mark.parametrize(
    ("dsn", "target", "password"),
    [
        # DuckDB merges its Postgres secret into a libpq string only, so a
        # URI that loses its password becomes one.
        (
            "postgresql://goat:pw@db:5432/goat",
            "host=db port=5432 user=goat dbname=goat",
            "pw",
        ),
        (
            "postgres://goat:p%40ss%3A@db/goat?sslmode=disable&application_name=a b",
            "host=db user=goat dbname=goat sslmode=disable application_name='a b'",
            "p@ss:",
        ),
        (
            "host=db port=5432 user=goat password=pw dbname=goat",
            "host=db port=5432 user=goat dbname=goat",
            "pw",
        ),
        ("host=db password='a b\\'c' dbname=goat", "host=db dbname=goat", "a b'c"),
        ("host=db user=goat dbname=goat", "host=db user=goat dbname=goat", None),
        ("postgresql://goat@db/goat", "postgresql://goat@db/goat", None),
    ],
)
def test_the_password_comes_out_of_a_connection_string(
    dsn: str, target: str, password: str | None
) -> None:
    assert without_password(dsn) == (target, password)


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    connection = duckdb.connect()
    try:
        connection.execute("INSTALL postgres")
        connection.execute("LOAD postgres")
    except duckdb.Error:
        pytest.skip("DuckDB's postgres extension is not available")
    return connection


@pytest.mark.parametrize(
    "dsn",
    [
        "host=127.0.0.1 port=1 user=goat password='S3cr3t\\'pw' dbname=goat",
        "postgresql://goat:S3cr3t%27pw@127.0.0.1:1/goat?application_name=goat-tools",
        # A value libpq needs quoted stays inside the ATTACH's string literal.
        "postgresql://goat:S3cr3t%27pw@127.0.0.1:1/goat?application_name=a%20b",
    ],
)
def test_the_attach_string_carries_no_password(
    con: duckdb.DuckDBPyConnection, dsn: str
) -> None:
    target = postgres_attach_target(con, dsn)

    with pytest.raises(duckdb.Error) as failed:
        con.execute(f"ATTACH '{target}' AS pg (TYPE postgres)")

    # libpq read the string and tried the port: the password was not needed
    # to parse it, and DuckDB merged its secret in.
    assert 'connection to server at "127.0.0.1", port 1 failed' in str(failed.value)
    assert "S3cr3t" not in str(failed.value)


def test_the_password_waits_in_the_connections_postgres_secret(
    con: duckdb.DuckDBPyConnection,
) -> None:
    postgres_attach_target(con, "postgresql://goat:pw@db/goat")
    postgres_attach_target(con, "postgresql://goat:pw@db/goat")

    secrets = con.execute(
        "SELECT count(*) FROM duckdb_secrets() WHERE type = 'postgres'"
    ).fetchone()
    assert secrets == (1,)


def test_any_password_goes_into_the_secret(con: duckdb.DuckDBPyConnection) -> None:
    postgres_attach_target(con, "postgresql://goat:a%00b%27c%5Cd@db/goat")

    secrets = con.execute(
        "SELECT count(*) FROM duckdb_secrets() WHERE type = 'postgres'"
    ).fetchone()
    assert secrets == (1,)


def test_a_connection_string_without_a_password_creates_no_secret(
    con: duckdb.DuckDBPyConnection,
) -> None:
    assert postgres_attach_target(con, "host=db dbname=goat") == "host=db dbname=goat"

    secrets = con.execute(
        "SELECT count(*) FROM duckdb_secrets() WHERE type = 'postgres'"
    ).fetchone()
    assert secrets == (0,)


def test_credentials_are_removed_from_a_connection_error() -> None:
    message = (
        "IO Error: Failed to get table information from DuckLake: Unable to "
        'connect to Postgres at "postgresql://goat:hunter2@db:5432/goat": '
        "connection to server failed: Connection refused"
    )

    redacted = redact_credentials(message)

    assert "hunter2" not in redacted
    assert '"postgresql://goat:***@db:5432/goat"' in redacted
    assert "Connection refused" in redacted


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            'at "host=db user=goat password=hunter2 dbname=goat": refused',
            'at "host=db user=goat password=*** dbname=goat": refused',
        ),
        ("password='a b' dbname=goat", "password=*** dbname=goat"),
        ("PASSWORD = hunter2", "PASSWORD = ***"),
        (
            "POSTGRES_PASSWORD=hunter2 PGPASSWORD=hunter2",
            "POSTGRES_PASSWORD=*** PGPASSWORD=***",
        ),
        ("{'password': 'hunter2'}", "{'password': ***}"),
        ('{"password": "hunter2"}', '{"password": ***}'),
        (
            "SECRET (TYPE postgres, PASSWORD 'hunter2')",
            "SECRET (TYPE postgres, PASSWORD ***)",
        ),
        ("postgresql://:hunter2@db/goat", "postgresql://:***@db/goat"),
        (
            "postgres://u:p@h/db and postgres://v:q@h/db",
            "postgres://u:***@h/db and postgres://v:***@h/db",
        ),
        (
            "Buffer: the distance must be positive.",
            "Buffer: the distance must be positive.",
        ),
    ],
)
def test_every_form_of_a_password_in_text_is_redacted(text: str, expected: str) -> None:
    assert redact_credentials(text) == expected


SPECIAL = '$t3st!PW""x Y09?a@b#c%d/e:f$$2026$$\''


def test_a_built_uri_keeps_any_password_intact() -> None:
    uri = postgres_uri("goat", SPECIAL, "db", 5432, "goat")

    assert without_password(uri) == ("host=db port=5432 user=goat dbname=goat", SPECIAL)


# libpq ends a URI's user info at its first `@` or `/`: a password written
# into it as it is may hold `?` and `#`, not `@` or `/`.
@pytest.mark.parametrize(
    ("dsn", "password"),
    [
        ("postgresql://goat:a?b@db:5432/goat", "a?b"),
        ("postgresql://goat:x#y:z@db/goat?application_name=x", "x#y:z"),
        ("postgresql://goat:pw@db/goat?options=a@b", "pw"),
    ],
)
def test_a_password_written_into_a_uri_as_it_is_still_comes_out(
    dsn: str, password: str
) -> None:
    target, found = without_password(dsn)

    assert found == password
    assert "host=db" in target
    assert password not in target


def test_a_libpq_string_from_the_catalog_keeps_any_password_intact() -> None:
    from goatlib.storage.ducklake import catalog_libpq

    libpq = catalog_libpq({"host": "db", "user": "goat", "password": SPECIAL}, None)

    target, found = without_password(libpq)
    assert found == SPECIAL
    assert target.startswith("host=db user=goat ")


def test_a_password_with_slashes_is_redacted_in_a_uri() -> None:
    assert redact_credentials("at postgresql://goat:p/q?r@db/goat") == (
        "at postgresql://goat:***@db/goat"
    )


def test_the_value_of_a_key_parameter_in_a_url_is_redacted() -> None:
    text = "GET https://a.example.org/w?apikey=s3cr3t&x=1 failed"
    expected = "GET https://a.example.org/w?apikey=***&x=1 failed"

    assert redact_credentials(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # Any spelling of a registry name: case, "-" and "_", percent-encoding.
        (
            "https://b.example.org/o?X-Amz-Signature=abc&X-Amz-Credential=def",
            "https://b.example.org/o?X-Amz-Signature=***&X-Amz-Credential=***",
        ),
        (
            "https://a.example.org/w?api%5Fkey=abc",
            "https://a.example.org/w?api%5Fkey=***",
        ),
        ("https://a.example.org/w?ApiKey=abc", "https://a.example.org/w?ApiKey=***"),
        # Azure SAS: every signed-link parameter is in the registry.
        (
            "https://c.example.org/b?sv=2024&sp=r&sig=abc%2Bdef%3D",
            "https://c.example.org/b?sv=***&sp=***&sig=***",
        ),
        # The other segments stay byte for byte, encoded or not.
        (
            "https://a.example.org/w?a=x%20y&token=abc&b=x+y&c&d=",
            "https://a.example.org/w?a=x%20y&token=***&b=x+y&c&d=",
        ),
        # httpx's request log line, and a URL inside quotes.
        (
            'HTTP Request: GET https://a.example.org/?token=abc "HTTP/1.1 200 OK"',
            'HTTP Request: GET https://a.example.org/?token=*** "HTTP/1.1 200 OK"',
        ),
        (
            "Client error '401' for url 'https://a.example.org/w?key=abc'",
            "Client error '401' for url 'https://a.example.org/w?key=***'",
        ),
        # A path without a scheme, as an access log writes it.
        (
            '"GET /w?access_token=abc HTTP/1.1" 200',
            '"GET /w?access_token=*** HTTP/1.1" 200',
        ),
        # An address inside XML, where "&" is written "&amp;".
        (
            "<a>https://a.example.org/w?x=1&amp;apikey=abc&amp;y=2</a>",
            "<a>https://a.example.org/w?x=1&amp;apikey=***&amp;y=2</a>",
        ),
        # The fragment is not part of the query.
        (
            "https://a.example.org/w?token=abc#token=x",
            "https://a.example.org/w?token=***#token=x",
        ),
        # A key parameter without a value carries nothing to hide.
        ("https://a.example.org/w?token&x=1", "https://a.example.org/w?token&x=1"),
        # Text that is no query stays as it is.
        ("Is the service up? token=abc", "Is the service up? token=abc"),
        (
            "https://a.example.org/w?SERVICE=WMS&LAYERS=a,b",
            "https://a.example.org/w?SERVICE=WMS&LAYERS=a,b",
        ),
    ],
)
def test_every_spelling_of_a_key_parameter_is_redacted(
    text: str, expected: str
) -> None:
    assert redact_credentials(text) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A proxy that takes the whole service address as its query.
        (
            "https://gis.example.org/proxy.ashx?https://s.example.org/arcgis/"
            "services/x/MapServer/WMSServer?token=SECRET&SERVICE=WMS",
            "https://gis.example.org/proxy.ashx?https://s.example.org/arcgis/"
            "services/x/MapServer/WMSServer?token=***&SERVICE=WMS",
        ),
        # An address as the value of another one's parameter.
        (
            "https://a.example.org/p?url=https://b.example.org/w?token=SECRET",
            "https://a.example.org/p?url=https://b.example.org/w?token=***",
        ),
        # Two addresses joined without a space.
        (
            "https://a.example.org/w?x=1,https://b.example.org/?key=SECRET",
            "https://a.example.org/w?x=1,https://b.example.org/?key=***",
        ),
        # Nested twice.
        (
            "https://a.example.org/?a=https://b.example.org/?c=https://c.example.org/?sig=SECRET",
            "https://a.example.org/?a=https://b.example.org/?c=https://c.example.org/?sig=***",
        ),
        # A "?" inside a key's value is part of the value.
        (
            "https://a.example.org/w?token=ab?SECRET&x=1",
            "https://a.example.org/w?token=***&x=1",
        ),
    ],
)
def test_a_key_parameter_behind_a_second_question_mark_is_redacted(
    text: str, expected: str
) -> None:
    assert redact_credentials(text) == expected


@pytest.mark.parametrize(
    "text",
    ["x?" + "?" * 10000, "?a" * 10000, "?a=1" * 10000, "?" + "a?b=c&" * 10000],
    ids=["question-marks", "question-a", "question-a-equals", "many-segments"],
)
def test_many_question_marks_are_redacted_in_linear_time(text: str) -> None:
    started = time.perf_counter()

    assert redact_credentials(text) == text
    assert time.perf_counter() - started < 1


def test_a_long_chain_of_addresses_still_redacts_the_last_key() -> None:
    text = (
        "https://a.example.org/?u=" + "https://a.example.org/?u=" * 5000 + "x?key=abc"
    )

    assert redact_credentials(text) == text.removesuffix("abc") + "***"


MB = 1_000_000


@pytest.mark.parametrize(
    "shape",
    [
        "a.",
        "1.",
        "a-b.",
        "a://a:",
        "1://a:",
        "-a://u:",
        "://u:",
        "x://y:z",
        "postgresql://u:",
    ],
)
def test_url_passwords_are_redacted_in_linear_time(shape: str) -> None:
    # 1 MB of a shape that made the rule rescan the rest of the text from
    # every word (`a.`) or from every user info (`a://a:`).
    text = shape * (MB // len(shape))
    started = time.perf_counter()

    assert redact_credentials(text) == text
    assert time.perf_counter() - started < 1


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("https://user:pass@host.example.org/", "https://user:***@host.example.org/"),
        # A user info whose password ends without "@" does not hide the next.
        ("a://b:c d://e:f@g", "a://b:c d://e:***@g"),
        (
            "a://a:" * 1000 + " https://u:pw@h.example.org/",
            "a://a:" * 1000 + " https://u:***@h.example.org/",
        ),
        ("x.https://u:pw@h.example.org/", "x.https://u:***@h.example.org/"),
    ],
)
def test_url_passwords_are_still_redacted(text: str, expected: str) -> None:
    assert redact_credentials(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "DATABASE_URL=${DATABASE_URL:-postgresql://goat:S3cret@db:5432/goat}",
        "+postgresql://goat:S3cret@db/goat",
        "error ...postgresql://goat:S3cret@db/goat",
        "-postgresql://goat:S3cret@db/goat",
        "1.https://u:S3cret@h/",
        "2026-11-06-https://u:S3cret@h/",
    ],
)
def test_a_scheme_after_a_digit_or_sign_still_loses_its_password(text: str) -> None:
    redacted = redact_credentials(text)

    assert "S3cret" not in redacted
    assert ":***@" in redacted


# The rule as it was before it was made linear, frozen: whatever password it
# redacted, the rule now in use must redact too.
BASE_URL_PASSWORD = re.compile(
    r"(\b[a-z][a-z0-9+.-]*://[^:@/\s'\"]*:)[^@\s'\"]+@", re.I
)
FUZZ_PIECES = [
    "postgresql://",
    "https://",
    "git+https://",
    "://",
    "u:",
    "goat:",
    "S3",
    "p",
    "@",
    "/",
    ".",
    "-",
    "+",
    "1",
    "${",
    ":-",
    ":",
    " ",
    "'",
    '"',
    "_",
    "x",
    "é",
]


def _fuzz_texts(seed: int, count: int) -> Iterator[str]:
    rng = random.Random(seed)
    for _ in range(count):
        yield "".join(rng.choice(FUZZ_PIECES) for _ in range(rng.randint(0, 16)))


def _redacted_positions(rule: re.Pattern[str], text: str) -> set[int]:
    """The positions of the passwords `rule` (user info as group 1, then the
    password and its `@`) replaces."""
    return {
        position
        for found in rule.finditer(text)
        for position in range(found.end(1), found.end() - 1)
    }


def _current_rule() -> re.Pattern[str]:
    userinfo = credentials._URL_USERINFO
    return re.compile(f"({userinfo.pattern})[^@\\s'\"]+@", userinfo.flags)


def test_the_url_password_rule_redacts_whatever_the_old_rule_redacted() -> None:
    current = _current_rule()
    redacting = 0
    for text in _fuzz_texts(seed=7, count=20000):
        base = _redacted_positions(BASE_URL_PASSWORD, text)
        redacting += bool(base)
        assert base <= _redacted_positions(current, text), text
    assert redacting > 500  # the pieces do build passwords to redact


def test_the_url_password_walk_matches_its_regular_expression() -> None:
    # The linear walk redacts exactly what the rule's regex redacts.
    current = _current_rule()
    for text in _fuzz_texts(seed=3, count=20000):
        assert credentials._without_url_passwords(text) == current.sub(
            r"\1***@", text
        ), text


def test_a_password_and_a_key_in_one_url_are_both_redacted() -> None:
    assert redact_credentials("https://u:pw@a.example.org/w?token=abc") == (
        "https://u:***@a.example.org/w?token=***"
    )


def test_every_form_of_a_secret_is_redacted() -> None:
    secret = "p&ss/w rd"
    text = f"{secret} {quote(secret, safe='')} {quote_plus(secret)} p&amp;ss/w rd"

    redacted = redact_secrets(text, [secret])

    assert secret not in redacted
    assert "p%26ss" not in redacted
    assert "p&amp;ss" not in redacted
    assert redacted == "*** *** *** ***"


def test_a_secret_in_an_xml_attribute_is_redacted() -> None:
    assert redact_secrets('href="?a=&quot;q&apos;"', ["\"q'"]) == 'href="?a=***"'


def test_empty_secrets_are_ignored() -> None:
    assert redact_secrets("nothing to hide", ["", ""]) == "nothing to hide"


def test_secrets_given_as_one_string_are_refused() -> None:
    # As a string, every character of "s3cr3t" would be a secret of its own.
    with pytest.raises(TypeError):
        redact_secrets("text", "s3cr3t")  # type: ignore[arg-type]


def test_the_longest_secret_wins() -> None:
    assert redact_secrets("a pw-long b pw c", ["pw", "pw-long"]) == "a *** b *** c"


def test_secrets_and_key_parameters_are_both_redacted() -> None:
    text = "user s3cr3t at https://a.example.org/w?token=abc"

    assert redact_secrets(text, ["s3cr3t"]) == (
        "user *** at https://a.example.org/w?token=***"
    )


def test_replace_secrets_replaces_only_the_secrets() -> None:
    # Every written form of each secret, and nothing that only looks like a
    # credential: a port with an "@" later in the path, a password parameter.
    secret = "p&ss/w rd"
    text = f"{secret} {quote(secret, safe='')} {quote_plus(secret)} p&amp;ss/w rd"
    assert replace_secrets(text, [secret]) == "*** *** *** ***"
    for url in (
        "https://t.example.org:8443/{z}/{x}/{y}@2x.png",
        "https://geo.example.org/wms?password=x&a=1",
        "https://u:pw@geo.example.org/wms?token=abc",
    ):
        assert replace_secrets(url, ["K1"]) == url
    assert replace_secrets("https://geo.example.org/K1/wms?a=K1", ["K1"]) == (
        "https://geo.example.org/***/wms?a=***"
    )
    assert replace_secrets("a pw-long b pw c", ["pw", "pw-long", ""]) == (
        "a *** b *** c"
    )
    assert replace_secrets("nothing to hide", []) == "nothing to hide"
    with pytest.raises(TypeError):
        replace_secrets("text", "s3cr3t")


def test_a_url_loses_its_secrets_and_key_parameters() -> None:
    assert redact_url("https://a.example.org/s3cr3t/w?apikey=k1&x=1", ["s3cr3t"]) == (
        "https://a.example.org/***/w?apikey=***&x=1"
    )
    assert redact_url("https://a.example.org/w?token=abc") == (
        "https://a.example.org/w?token=***"
    )


@pytest.fixture
def redacted_logger() -> Iterator[logging.Logger]:
    logger = logging.getLogger("goatlib.tests.redacted")
    log_filter = RedactingLogFilter()
    logger.addFilter(log_filter)
    yield logger
    logger.removeFilter(log_filter)


def test_a_log_line_loses_its_key_parameters(
    redacted_logger: logging.Logger, caplog: pytest.LogCaptureFixture
) -> None:
    redacted_logger.warning("HTTP Request: GET %s", "https://a.example.org/?token=abc")

    assert "abc" not in caplog.text
    assert "HTTP Request: GET https://a.example.org/?token=***" in caplog.text
    [record] = caplog.records
    assert record.args is None


def test_a_malformed_log_call_keeps_its_arguments_redacted(
    redacted_logger: logging.Logger, caplog: pytest.LogCaptureFixture
) -> None:
    redacted_logger.warning("%s %s", "https://a.example.org/?token=abc")

    assert "abc" not in caplog.text
    assert "%s %s" in caplog.text
    assert "https://a.example.org/?token=***" in caplog.text


def test_a_message_that_is_not_text_is_redacted_only_when_it_holds_a_key(
    redacted_logger: logging.Logger, caplog: pytest.LogCaptureFixture
) -> None:
    redacted_logger.warning(RuntimeError("failed: https://a.example.org/?token=abc"))
    redacted_logger.warning(42)

    first, second = caplog.records
    assert first.getMessage() == "failed: https://a.example.org/?token=***"
    assert second.msg == 42


def test_a_log_call_with_many_question_marks_does_not_raise(
    redacted_logger: logging.Logger, caplog: pytest.LogCaptureFixture
) -> None:
    redacted_logger.warning("bad text %s", "?" * 10000)

    assert caplog.records[0].getMessage() == "bad text " + "?" * 10000


def test_a_message_that_cannot_be_redacted_is_withheld(
    redacted_logger: logging.Logger,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def broken(text: str) -> str:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(credentials, "redact_credentials", broken)

    redacted_logger.warning("GET %s", "https://a.example.org/?token=abc")

    assert "abc" not in caplog.text
    assert caplog.records[0].getMessage() == "[log message withheld: redaction failed]"


class _Address:
    """An object that renders as an address, like `httpx.URL`."""

    def __str__(self) -> str:
        return "https://a.example.org/?token=abc"


@pytest.fixture
def structlog_lines() -> Iterator[tuple[object, io.StringIO]]:
    """A structlog logger bridged to stdlib as goatobs.logging sets it up:
    `wrap_for_formatter` hands the event dict to a `ProcessorFormatter`, with
    the filter on the stdlib logger in between."""
    structlog = pytest.importorskip("structlog")
    lines = io.StringIO()
    handler = logging.StreamHandler(lines)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.format_exc_info,
                structlog.processors.JSONRenderer(),
            ],
        )
    )
    stdlib_logger = logging.getLogger("goatlib.tests.structlog")
    stdlib_logger.addHandler(handler)
    stdlib_logger.setLevel(logging.INFO)
    stdlib_logger.propagate = False
    log_filter = RedactingLogFilter()
    stdlib_logger.addFilter(log_filter)
    log = structlog.wrap_logger(
        stdlib_logger,
        processors=[structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        wrapper_class=structlog.stdlib.BoundLogger,
    )
    yield log, lines
    stdlib_logger.removeFilter(log_filter)
    stdlib_logger.removeHandler(handler)
    stdlib_logger.propagate = True


def test_a_structlog_event_renders_with_its_keys_redacted(
    structlog_lines: tuple[object, io.StringIO],
) -> None:
    log, lines = structlog_lines
    params = {"urls": ["https://a.example.org/?key=abc", "plain"]}

    log.info(  # type: ignore[attr-defined]
        "fetch https://a.example.org/?sig=abc",
        url="https://a.example.org/w?token=abc&x=1",
        params=params,
        address=_Address(),
        count=3,
    )

    line = lines.getvalue()
    assert "abc" not in line
    event = json.loads(line)
    assert event["event"] == "fetch https://a.example.org/?sig=***"
    assert event["url"] == "https://a.example.org/w?token=***&x=1"
    assert event["params"] == {"urls": ["https://a.example.org/?key=***", "plain"]}
    assert event["address"] == "https://a.example.org/?token=***"
    assert event["count"] == 3
    # The caller's own objects are not changed.
    assert params == {"urls": ["https://a.example.org/?key=abc", "plain"]}


def test_the_filter_keeps_every_record() -> None:
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "plain", None, None)

    assert RedactingLogFilter().filter(record) is True
    assert record.getMessage() == "plain"


def test_a_structlog_exception_still_renders_its_traceback(
    structlog_lines: tuple[object, io.StringIO],
) -> None:
    log, lines = structlog_lines

    try:
        raise RuntimeError("boom at https://a.example.org/?token=abc")
    except RuntimeError as exc:
        error = exc
    # Outside the except block, where no current exception stands in for it.
    log.error("failed at https://a.example.org/?token=abc", exc_info=error)  # type: ignore[attr-defined]

    event = json.loads(lines.getvalue())
    assert event["event"] == "failed at https://a.example.org/?token=***"
    # The traceback is structlog's to render: the filter leaves it alone.
    assert "Traceback" in event["exception"]
    assert "RuntimeError" in event["exception"]


def test_a_structlog_event_that_cannot_be_redacted_is_withheld(
    structlog_lines: tuple[object, io.StringIO], monkeypatch: pytest.MonkeyPatch
) -> None:
    log, lines = structlog_lines

    def broken(text: str) -> str:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(credentials, "redact_credentials", broken)

    log.info("fetch", url="https://a.example.org/?token=abc")  # type: ignore[attr-defined]

    line = lines.getvalue()
    assert "abc" not in line
    assert json.loads(line) == {"event": "[log message withheld: redaction failed]"}


# What an httpx status error says: the request URL, with the service's key.
_KEY_URL = "https://geo.example.org/wms?apikey=K1"


@pytest.fixture
def exception_lines() -> Iterator[tuple[object, logging.Logger, io.StringIO]]:
    """A structlog logger and a stdlib logger rendering through the formatter
    chain goatobs.logging builds, with `redact_exception_text` given as its
    extra processor: after `format_exc_info`, before the renderer."""
    structlog = pytest.importorskip("structlog")
    lines = io.StringIO()
    handler = logging.StreamHandler(lines)
    handler.setFormatter(
        structlog.stdlib.ProcessorFormatter(
            processors=[
                structlog.stdlib.ProcessorFormatter.remove_processors_meta,
                structlog.processors.format_exc_info,
                redact_exception_text,
                structlog.processors.JSONRenderer(),
            ],
        )
    )
    stdlib_logger = logging.getLogger("goatlib.tests.exceptions")
    stdlib_logger.addHandler(handler)
    stdlib_logger.setLevel(logging.INFO)
    stdlib_logger.propagate = False
    log = structlog.wrap_logger(
        stdlib_logger,
        processors=[structlog.stdlib.ProcessorFormatter.wrap_for_formatter],
        wrapper_class=structlog.stdlib.BoundLogger,
    )
    yield log, stdlib_logger, lines
    stdlib_logger.removeHandler(handler)
    stdlib_logger.propagate = True


def _http_status_error() -> Exception:
    httpx = pytest.importorskip("httpx")
    response = httpx.Response(401, request=httpx.Request("GET", _KEY_URL))
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        return exc
    raise AssertionError("raise_for_status did not raise")


def test_the_exception_text_of_a_structlog_event_is_redacted(
    exception_lines: tuple[object, logging.Logger, io.StringIO],
) -> None:
    log, _stdlib_logger, lines = exception_lines
    error = _http_status_error()
    assert "K1" in str(error)

    log.error("fetch failed", exc_info=error)  # type: ignore[attr-defined]

    line = lines.getvalue()
    assert "K1" not in line
    event = json.loads(line)
    assert "Traceback" in event["exception"]
    assert "HTTPStatusError" in event["exception"]
    assert "https://geo.example.org/wms?apikey=***" in event["exception"]


def test_the_exception_text_of_a_stdlib_record_is_redacted(
    exception_lines: tuple[object, logging.Logger, io.StringIO],
) -> None:
    _log, stdlib_logger, lines = exception_lines

    try:
        raise RuntimeError(f"Client error '401 Unauthorized' for url '{_KEY_URL}'")
    except RuntimeError:
        stdlib_logger.exception("fetch failed")

    line = lines.getvalue()
    assert "K1" not in line
    event = json.loads(line)
    assert event["event"] == "fetch failed"
    assert "RuntimeError: Client error" in event["exception"]


def test_every_exception_of_a_chain_is_redacted(
    exception_lines: tuple[object, logging.Logger, io.StringIO],
) -> None:
    log, _stdlib_logger, lines = exception_lines

    try:
        try:
            raise ValueError(_KEY_URL)
        except ValueError as cause:
            raise RuntimeError("the service did not answer") from cause
    except RuntimeError:
        log.exception("fetch failed")  # type: ignore[attr-defined]

    line = lines.getvalue()
    assert "K1" not in line
    assert "the service did not answer" in json.loads(line)["exception"]


def test_an_exception_rendered_as_structure_is_redacted() -> None:
    """structlog's `dict_tracebacks` renders an exception as a list of dicts."""
    event = {
        "event": "fetch failed",
        "exception": [{"exc_type": "HTTPStatusError", "exc_value": _KEY_URL}],
    }

    redacted = redact_exception_text(None, "error", event)

    assert redacted["exception"] == [
        {
            "exc_type": "HTTPStatusError",
            "exc_value": "https://geo.example.org/wms?apikey=***",
        }
    ]
    assert redacted["event"] == "fetch failed"


def test_an_event_without_an_exception_is_left_alone() -> None:
    event = {"event": "fetch", "url": "kept as it is"}

    assert redact_exception_text(None, "info", event) == {
        "event": "fetch",
        "url": "kept as it is",
    }


def test_an_exception_that_cannot_be_redacted_is_withheld(
    exception_lines: tuple[object, logging.Logger, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    log, _stdlib_logger, lines = exception_lines

    def broken(text: str) -> str:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(credentials, "redact_credentials", broken)

    log.error("fetch failed", exc_info=_http_status_error())  # type: ignore[attr-defined]

    line = lines.getvalue()
    assert "K1" not in line
    event = json.loads(line)
    assert event["event"] == "fetch failed"
    assert event["exception"] == "[exception withheld: redaction failed]"


def _stream_logger(
    name: str, log_filter: logging.Filter, *, on_handler: bool
) -> tuple[logging.Logger, io.StringIO, logging.Handler]:
    """A logger writing through a standard `Formatter`, as `basicConfig` sets
    one up, with `log_filter` on its handler or on the logger itself."""
    lines = io.StringIO()
    handler = logging.StreamHandler(lines)
    handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
    logger = logging.getLogger(name)
    logger.addHandler(handler)
    logger.propagate = False
    (handler if on_handler else logger).addFilter(log_filter)
    return logger, lines, handler


@pytest.fixture
def plain_lines() -> Iterator[tuple[logging.Logger, io.StringIO]]:
    logger, lines, handler = _stream_logger(
        "goatlib.tests.plain", RedactingLogFilter(), on_handler=True
    )
    yield logger, lines
    logger.removeHandler(handler)
    logger.propagate = True


def _log_key_error(logger: logging.Logger, message: str, *args: object) -> None:
    try:
        raise RuntimeError(f"Client error '401 Unauthorized' for url '{_KEY_URL}'")
    except RuntimeError:
        logger.exception(message, *args)


def test_the_filter_redacts_the_traceback_a_standard_formatter_prints(
    plain_lines: tuple[logging.Logger, io.StringIO],
) -> None:
    logger, lines = plain_lines

    _log_key_error(logger, "fetch %s failed", "https://a.example.org/?token=abc")

    text = lines.getvalue()
    assert "K1" not in text
    assert "abc" not in text
    assert "ERROR fetch https://a.example.org/?token=*** failed" in text
    assert "Traceback" in text
    assert "https://geo.example.org/wms?apikey=***" in text


def test_the_filter_on_a_logger_redacts_the_traceback_too(
    redacted_logger: logging.Logger, caplog: pytest.LogCaptureFixture
) -> None:
    _log_key_error(redacted_logger, "fetch failed")

    assert "K1" not in caplog.text
    assert "apikey=***" in caplog.text


def test_a_traceback_that_cannot_be_redacted_is_withheld(
    plain_lines: tuple[logging.Logger, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger, lines = plain_lines

    def broken(text: str) -> str:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(credentials, "redact_credentials", broken)

    _log_key_error(logger, "fetch failed")

    text = lines.getvalue()
    assert "K1" not in text
    assert "Traceback" not in text
    assert "[log message withheld: redaction failed]" in text
    assert "[exception withheld: redaction failed]" in text


@pytest.fixture
def exception_only_lines() -> Iterator[tuple[logging.Logger, io.StringIO]]:
    logger, lines, handler = _stream_logger(
        "goatlib.tests.exception_only", RedactingExceptionFilter(), on_handler=False
    )
    yield logger, lines
    logger.removeHandler(handler)
    logger.propagate = True


def test_the_exception_filter_redacts_only_the_traceback(
    exception_only_lines: tuple[logging.Logger, io.StringIO],
) -> None:
    """For a logger whose formatter reads the arguments again (uvicorn's):
    the message and its arguments stay as they are."""
    logger, lines = exception_only_lines
    records: list[logging.LogRecord] = []
    logger.handlers[0].addFilter(lambda record: records.append(record) or True)

    _log_key_error(logger, "Exception in %s", "ASGI application")

    text = lines.getvalue()
    assert "K1" not in text
    assert "ERROR Exception in ASGI application" in text
    assert "https://geo.example.org/wms?apikey=***" in text
    [record] = records
    assert record.msg == "Exception in %s"
    assert record.args == ("ASGI application",)


def test_the_exception_filter_keeps_records_without_an_exception(
    exception_only_lines: tuple[logging.Logger, io.StringIO],
) -> None:
    logger, lines = exception_only_lines

    logger.warning("Started server process [%d]", 7)

    assert lines.getvalue() == "WARNING Started server process [7]\n"


def test_the_exception_filter_withholds_what_it_cannot_redact(
    exception_only_lines: tuple[logging.Logger, io.StringIO],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger, lines = exception_only_lines

    def broken(text: str) -> str:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(credentials, "redact_credentials", broken)

    _log_key_error(logger, "Exception in ASGI application")

    text = lines.getvalue()
    assert "K1" not in text
    assert "ERROR Exception in ASGI application" in text
    assert "[exception withheld: redaction failed]" in text
