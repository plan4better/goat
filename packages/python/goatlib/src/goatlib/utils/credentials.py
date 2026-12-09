"""Postgres credentials for DuckDB, and credentials in text.

`postgres_attach_target` hands DuckDB a Postgres connection string without
its password and puts the password into the DuckDB database's Postgres
secret, which every Postgres ATTACH on it uses (`ATTACH ... (TYPE postgres)`
and DuckLake's catalog alike), so connection strings carry no secret wherever
they are shown. One DuckDB database, with all its cursors, therefore holds
one Postgres password. `redact_credentials` removes credentials from text a
job or a service hands on, `redact_secrets` also the known secrets of a
saved connection (`replace_secrets` those alone), `RedactingLogFilter` does
it for every record of a logger or a handler (its traceback included),
`RedactingExceptionFilter` for the traceback alone, and
`redact_exception_text` for the traceback structlog renders.

Standard library only, and `goatlib.connections.address`, which is too.
"""

import logging
import re
from collections.abc import MutableMapping, Sequence
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, quote, quote_plus, unquote, urlsplit
from xml.sax.saxutils import escape

from goatlib.connections.address import key_param_of

if TYPE_CHECKING:
    import duckdb

# `password=...` in a libpq connection string, quoted or not.
_LIBPQ_PASSWORD = re.compile(r"(?:^|\s+)password\s*=\s*('(?:[^'\\]|\\.)*'|[^\s']\S*)")
# The `scheme://user:` before the password of `scheme://user:password@host` in
# any text. The "scheme" is the whole run of scheme characters before `://`,
# whatever it starts with (`1.https`, `-postgresql`, or none), so a scheme
# glued to other text still counts; matching only from where a run starts,
# not from every word inside it, keeps the search linear (`a.a.a...`).
_URL_USERINFO = re.compile(r"(?<![a-z0-9+.-])[a-z0-9+.-]*://[^:@/\s'\"]*:", re.I)
# What ends such a password: its `@`, or else a space or a quote.
_URL_PASSWORD_END = re.compile(r"[@\s'\"]")
# A URI's user info, as libpq reads it: up to its first `@`, before any `/`.
_URI_USERINFO = re.compile(r"([^@/]*)@")
# The value after a key ending in `password` (`password=`, `PGPASSWORD=`,
# `'password': `, SQL's `PASSWORD '...'`) in any text.
_KEY_PASSWORD = re.compile(
    r"(\b\w*password['\"]?(?:\s*[=:]\s*|\s+(?=')))"
    r"('(?:[^'\\]|\\.)*'|\"[^\"]*\"|[^\s'\",;)}\]]+)",
    re.I,
)
# A URL's query in any text, with or without a scheme before it (an access log
# writes the path only): from `?` up to a fragment, a space, a quote or an
# angle bracket.
_QUERY = re.compile(r"\?[^#\s'\"<>]+")


def _without_url_passwords(text: str) -> str:
    """`text` with the password of every `scheme://user:password@` replaced by
    `***`.

    What `re.sub` of `_URL_USERINFO` followed by `[^@\\s'"]+@` would do, in
    linear time: the regex would search for the end of a password again for
    every user info before it, this finds it once for all of them.
    """
    parts: list[str] = []
    copied = 0
    end = -1  # the first password end at or after the last user info's end
    userinfo = _URL_USERINFO.search(text)
    while userinfo:
        start = userinfo.end()
        if end < start:
            found = _URL_PASSWORD_END.search(text, start)
            end = found.start() if found else len(text)
        if start < end < len(text) and text[end] == "@":
            parts.append(text[copied:start] + "***@")
            copied = end + 1
            userinfo = _URL_USERINFO.search(text, copied)
        else:
            userinfo = _URL_USERINFO.search(text, userinfo.start() + 1)
    parts.append(text[copied:])
    return "".join(parts)


def postgres_uri(
    user: str, password: str, host: str, port: int | str, dbname: str
) -> str:
    """A Postgres URI with its user, password and database percent-encoded,
    so any character in them survives."""
    return (
        f"postgresql://{quote(user, safe='')}:{quote(password, safe='')}"
        f"@{host}:{port}/{quote(dbname, safe='')}"
    )


def libpq_value(value: str) -> str:
    """A libpq value, quoted when it is empty or holds a space, a quote or a
    backslash."""
    if value and not re.search(r"[\s'\\]", value):
        return value
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def without_password(dsn: str) -> tuple[str, str | None]:
    """A Postgres URI or libpq connection string without its password, and
    the password (None when it has none).

    A URI that loses its password comes back as a libpq string: DuckDB merges
    its Postgres secret into a libpq string only.
    """
    scheme, separator, rest = dsn.partition("://")
    if separator:
        userinfo = _URI_USERINFO.match(rest)
        if userinfo is None or ":" not in userinfo.group(1):
            return dsn, None
        user, _, password = userinfo.group(1).partition(":")
        url = urlsplit(f"{scheme}://{rest[userinfo.end() :]}")
        params = {
            "host": url.hostname,
            "port": str(url.port) if url.port else None,
            "user": unquote(user) or None,
            "dbname": unquote(url.path.lstrip("/")) or None,
            **dict(parse_qsl(url.query)),
        }
        target = " ".join(
            f"{key}={libpq_value(value)}" for key, value in params.items() if value
        )
        return target, unquote(password)
    found = _LIBPQ_PASSWORD.search(dsn)
    if found is None:
        return dsn, None
    value = found.group(1)
    if value.startswith("'"):
        value = re.sub(r"\\(.)", r"\1", value[1:-1])
    target = (dsn[: found.start()] + dsn[found.end() :]).strip()
    return target, value


def postgres_attach_target(con: "duckdb.DuckDBPyConnection", dsn: str) -> str:
    """`dsn` for the string literal of an ATTACH (quotes doubled), without its
    password; the password goes into `con`'s Postgres secret, replacing one
    set before. Call it on a connection you own or under its owner's lock:
    two cursors replacing the secret at once conflict."""
    target, password = without_password(dsn)
    if password is not None:
        con.execute("CREATE OR REPLACE SECRET (TYPE postgres, PASSWORD ?)", [password])
    return target.replace("'", "''")


def _redacted_segment(segment: str) -> str:
    """A query segment, with its value replaced by `***` when its name is a
    key parameter (`KEY_PARAM_NAMES`).

    Any other segment may hold a second address with a query of its own (a
    proxy's `?https://...?token=`, a `url=` parameter, two addresses joined by
    a comma): what follows its first `?` is read as a segment again, and so on
    for every further `?`. One pass from left to right, so the time stays
    linear however many `?` the text holds.
    """
    start = 0
    while True:
        question_mark = segment.find("?", start)
        end = len(segment) if question_mark == -1 else question_mark
        # A name runs up to the first `=`; one that holds a `?` is no key.
        equals = segment.find("=", start, end)
        if equals != -1:
            # Inside XML the separator is written `&amp;`, which leaves `amp;`
            # before the name.
            name = segment[start:equals]
            if key_param_of(name.removeprefix("amp;")) is not None:
                return f"{segment[:equals]}=***"
        if question_mark == -1:
            return segment
        start = question_mark + 1


def _redacted_query(query: str) -> str:
    """A query (without its `?`) with every key parameter's value redacted."""
    return "&".join(_redacted_segment(segment) for segment in query.split("&"))


def redact_credentials(text: str) -> str:
    """`text` with every password it holds, and the value of every key
    parameter in a URL's query (`KEY_PARAM_NAMES`, in any spelling), replaced
    by `***`."""
    text = _without_url_passwords(text)
    text = _KEY_PASSWORD.sub(r"\1***", text)
    return _QUERY.sub(lambda query: "?" + _redacted_query(query.group(0)[1:]), text)


def _written_forms(secret: str) -> set[str]:
    """The ways `secret` appears in a URL or in an XML document."""
    return {
        secret,
        quote(secret, safe=""),
        quote_plus(secret),
        escape(secret),
        escape(secret, {'"': "&quot;", "'": "&apos;"}),
    }


def replace_secrets(text: str, secrets: Sequence[str]) -> str:
    """`text` with every non-empty secret replaced by `***`, as it is,
    percent-encoded or XML-escaped, and nothing else: no rule that guesses
    at credentials, so an address that only looks like it holds one (a port
    and an `@` later in the path) stays as it is. For text that must keep
    working, such as the addresses a stored service description holds."""
    if isinstance(secrets, str):
        # Every character of the string would be a secret of its own.
        raise TypeError("secrets must be a sequence of strings, not a string")
    forms = {form for secret in secrets if secret for form in _written_forms(secret)}
    # Longest first: a secret that begins another one leaves no tail. Replaced
    # one by one, not by a pattern built from them: a code scanner reads such a
    # pattern as the secret itself in the result, and so every redacted log
    # line as one that logs the secret.
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, "***")
    return text


def redact_secrets(text: str, secrets: Sequence[str]) -> str:
    """`text` with every non-empty secret replaced by `***`, as it is,
    percent-encoded or XML-escaped (`replace_secrets`), then passed through
    `redact_credentials`."""
    return redact_credentials(replace_secrets(text, secrets))


def redact_url(url: str, secrets: Sequence[str] = ()) -> str:
    """`url` fit for a log line or an error message: `redact_secrets` on it."""
    return redact_secrets(url, secrets)


# How deep `_redacted_value` follows dicts and lists inside dicts and lists;
# deeper (or self-containing) values are treated as one piece of text.
_MAX_NESTING = 8


def _redacted_value(value: object, depth: int = 0) -> object:
    """`value` with `redact_credentials` applied to its text.

    Strings, and the strings in dicts, lists and tuples, are redacted in new
    containers, so the caller's own objects stay as they are. Any other value
    is kept as it is unless its text holds a credential, then that text,
    redacted, takes its place (an `httpx.URL`, an exception).
    """
    if isinstance(value, str):
        return redact_credentials(value)
    if value is None or isinstance(value, bool | int | float):
        return value
    if depth < _MAX_NESTING:
        if isinstance(value, dict):
            return {
                key: _redacted_value(item, depth + 1) for key, item in value.items()
            }
        if isinstance(value, list | tuple):
            items = [_redacted_value(item, depth + 1) for item in value]
            return items if isinstance(value, list) else tuple(items)
    try:
        text = str(value)
    except Exception:  # a broken __str__; renderers fall back to repr
        return value
    redacted = redact_credentials(text)
    return value if redacted == text else redacted


# What a record says when its redaction failed: never the text itself.
_WITHHELD = "[log message withheld: redaction failed]"
# What it says in place of an exception whose redaction failed.
_EXCEPTION_WITHHELD = "[exception withheld: redaction failed]"
# Renders a traceback the way every standard formatter does.
_TRACEBACK_FORMATTER = logging.Formatter()


def _redact_exception_of(record: logging.LogRecord) -> None:
    """Put the record's traceback, redacted, into `exc_text`: a standard
    formatter prints `exc_text` when it is set and renders `exc_info` (with
    the exception's message, an `httpx.HTTPStatusError`'s URL) only when not."""
    if record.exc_info:
        text = record.exc_text or _TRACEBACK_FORMATTER.formatException(record.exc_info)
    elif record.exc_text:
        text = record.exc_text
    else:
        return
    record.exc_text = redact_credentials(text)


def _withhold_exception_of(record: logging.LogRecord) -> None:
    if record.exc_info or record.exc_text:
        record.exc_text = _EXCEPTION_WITHHELD


class RedactingLogFilter(logging.Filter):
    """Passes every record of the logger or handler it is added to through
    `redact_credentials`, its traceback included.

    A text message is formatted here and the arguments cleared, so a URL passed
    as an argument (httpx's `HTTP Request: %s %s`) is redacted too. structlog's
    bridge to the standard library (goatobs) puts its event dict into
    `record.msg` and its formatter needs it to stay a dict: the dict's values
    are redacted instead, and its exception is left to structlog
    (`redact_exception_text`). Logging runs a logger's filters only for records
    logged on that logger itself, not for those its child loggers pass up.

    The filter never raises and keeps every record: a message or traceback
    whose redaction fails is replaced by a fixed text (fail closed).
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            self._redact(record)
        except Exception:
            # structlog's formatter needs its event to stay a dict.
            dict_msg = isinstance(record.msg, dict)
            record.msg = {"event": _WITHHELD} if dict_msg else _WITHHELD
            record.args = None
            if not dict_msg:
                _withhold_exception_of(record)
        return True

    @staticmethod
    def _redact(record: logging.LogRecord) -> None:
        if isinstance(record.msg, dict):
            # structlog renders `exc_info` itself, from an exception or a tuple.
            record.msg = {
                key: value if key == "exc_info" else _redacted_value(value)
                for key, value in record.msg.items()
            }
            return
        try:
            message = record.getMessage()
        except Exception:
            # A malformed call (`%s %s` with one argument): logging reports it
            # without raising, so the filter must not raise either, and keeps
            # what was passed, redacted.
            message = f"{record.msg} {record.args!r}"
        redacted = redact_credentials(message)
        # A message that is not text keeps its type unless it held a credential.
        if isinstance(record.msg, str) or redacted != message:
            record.msg = redacted
            record.args = None
        _redact_exception_of(record)


class RedactingExceptionFilter(logging.Filter):
    """Passes the traceback of every record of the logger or handler it is
    added to through `redact_credentials`, and nothing else.

    For a logger whose formatter reads the message's arguments again
    (uvicorn's access and colour formatters), which `RedactingLogFilter`
    clears. Never raises and keeps every record: a traceback whose redaction
    fails is replaced by a fixed text.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            _redact_exception_of(record)
        except Exception:
            _withhold_exception_of(record)
        return True


def redact_exception_text(
    logger: object, method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """structlog processor: `redact_credentials` on the exception a record
    carries, as `format_exc_info` rendered it (`exception`).

    `RedactingLogFilter` leaves `exc_info` to structlog, and the traceback
    holds the exception's message: an `httpx.HTTPStatusError` names the
    request URL with any key in its query. Goes after `format_exc_info` and
    before the renderer (goatobs' `setup_logging(extra_processors=...)`).
    Never raises: an exception whose redaction fails is replaced by a fixed
    text, never kept.
    """
    if "exception" in event_dict:
        try:
            event_dict["exception"] = _redacted_value(event_dict["exception"])
        except Exception:
            event_dict["exception"] = _EXCEPTION_WITHHELD
    return event_dict
