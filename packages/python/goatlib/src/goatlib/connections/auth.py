"""The sign-in a saved connection adds to its upstream requests.

Standard library and goatlib.connections' standard library modules only, so
core can import it on the slim image. The gateway (geoapi) and the tools
workers apply it to every request they send, every redirect hop included:
the sign-in goes only to the connection's own host, and never over plain
http unless the administrator lists the host in ``CONNECTION_PRIVATE_HOSTS``.
"""

import base64
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from typing import Literal
from urllib.parse import quote, urlsplit

from goatlib.connections.address import host_of, strip_query_param
from goatlib.connections.guard import parse_private_hosts


@dataclass(frozen=True)
class UpstreamAuth:
    """A connection's sign-in, decrypted, and the host it belongs to.

    ``host`` is ``inspect.service_host(connection.url)``. The password and
    the key stay out of the ``repr``, so a log line or a traceback that shows
    the object does not show them. ``https_only`` (the job's grant seals it
    for a sign-in saved with an https address) refuses signing plain http,
    also to a host in ``CONNECTION_PRIVATE_HOSTS``.
    """

    kind: Literal["none", "basic", "api_key"]
    host: str
    username: str | None = None
    password: str | None = field(default=None, repr=False)
    key: str | None = field(default=None, repr=False)
    key_in: Literal["query", "header"] = "query"
    key_name: str = "apikey"
    https_only: bool = False

    def secrets(self) -> list[str]:
        """The password and the key, the empty ones left out, and for a basic
        sign-in with a password the credentials as its ``Authorization``
        header carries them, which a service that echoes request headers puts
        into its answer: what every text about the connection is redacted
        with (``redact_secrets``)."""
        found = [secret for secret in (self.password, self.key) if secret]
        if self.kind == "basic" and self.password:
            found.append(_basic_credentials(self.username, self.password))
        return found


def _basic_credentials(username: str | None, password: str | None) -> str:
    """``username:password`` in UTF-8 and base64, as ``Authorization: Basic``
    sends it."""
    pair = f"{username or ''}:{password or ''}".encode()
    return base64.b64encode(pair).decode("ascii")


def append_query_segment(url: str, segment: str) -> str:
    """The URL with a raw query segment (``name=value`` as it is to be sent)
    appended to its query, before any fragment. Nothing is decoded or
    encoded again, so the rest stays as written, placeholders included;
    a caller that replaces a parameter strips it first
    (``address.strip_query_param``)."""
    rest, hash_sign, fragment = url.partition("#")
    separator = "&" if "?" in rest else "?"
    return f"{rest}{separator}{segment}{hash_sign}{fragment}"


def _may_sign(
    url: str, host: str, private_hosts: Collection[str], *, https_only: bool = False
) -> bool:
    """Whether a sign-in for ``host`` may go with this URL: the URL names that
    host, and is https, or http to a host the administrator lists (both sides
    compared in the canonical form ``guard.parse_private_hosts`` gives) unless
    ``https_only``."""
    if not host or host_of(url) != host:
        return False
    # host_of split the URL already, so this does not raise.
    scheme = urlsplit(url).scheme
    if scheme == "https":
        return True
    # parse_private_hosts reads a host with a comma as two hosts.
    if https_only or scheme != "http" or "," in host:
        return False
    # One host, never none: "." is empty once canonical, and an empty set
    # would be part of any list.
    canonical = parse_private_hosts(host)
    allowed = parse_private_hosts(",".join(private_hosts))
    return len(canonical) == 1 and canonical <= allowed


def apply_auth(
    url: str,
    headers: Mapping[str, str],
    auth: UpstreamAuth,
    *,
    private_hosts: Collection[str] = (),
) -> tuple[str, dict[str, str]]:
    """The URL and headers to send, with the sign-in when it may go along.

    Nothing is added (the URL comes back as it is, a stale key included, and
    the headers as a copy) when the URL's host is not ``auth.host``, when
    the URL is plain http to a host outside ``private_hosts`` or the sign-in
    is ``https_only``, or when there is no sign-in. Otherwise: basic ->
    ``Authorization: Basic`` of ``username:password`` in UTF-8; a header key
    -> ``{key_name: key}``; a
    query key -> every spelling of ``key_name`` removed from the query
    (``strip_query_param``), then ``key_name=key`` appended, percent-encoded,
    placeholders in the rest kept as they are. A header the sign-in sets
    replaces one of the same name in any case.

    ``private_hosts`` is a collection of host names
    (``guard.private_hosts_from_env()``); a string raises ``TypeError``.
    """
    if isinstance(private_hosts, str):
        # `host in "a.example.org"` would be a substring test allowing "a".
        raise TypeError("private_hosts must be a collection of host names")
    sent = dict(headers)
    added: dict[str, str] = {}
    if auth.kind == "basic":
        added["Authorization"] = (
            f"Basic {_basic_credentials(auth.username, auth.password)}"
        )
    elif auth.kind == "api_key" and auth.key and auth.key_in == "header":
        added[auth.key_name] = auth.key
    elif not (auth.kind == "api_key" and auth.key):
        return url, sent
    if not _may_sign(url, auth.host, private_hosts, https_only=auth.https_only):
        return url, sent
    if auth.kind == "api_key" and auth.key and auth.key_in == "query":
        segment = f"{quote(auth.key_name, safe='')}={quote(auth.key, safe='')}"
        url = append_query_segment(strip_query_param(url, auth.key_name), segment)
    names = {name.lower() for name in added}
    sent = {name: value for name, value in sent.items() if name.lower() not in names}
    sent.update(added)
    return url, sent
