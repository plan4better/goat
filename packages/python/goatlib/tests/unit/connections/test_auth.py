"""The sign-in a connection adds to the upstream requests of its own host."""

import pytest
from goatlib.connections.auth import UpstreamAuth, apply_auth
from goatlib.connections.guard import parse_private_hosts

pytestmark = pytest.mark.unit

BASIC = UpstreamAuth("basic", "geo.example.org", "u", "p")


def test_apply_basic() -> None:
    url, headers = apply_auth("https://geo.example.org/wms?x=1", {}, BASIC)
    assert headers["Authorization"] == "Basic dTpw"
    assert url == "https://geo.example.org/wms?x=1"


def test_basic_is_encoded_from_utf8() -> None:
    auth = UpstreamAuth("basic", "geo.example.org", "jürgen", "pässwort")
    _, headers = apply_auth("https://geo.example.org/wms", {}, auth)
    assert headers == {"Authorization": "Basic asO8cmdlbjpww6Rzc3dvcnQ="}


def test_no_auth_over_plain_http() -> None:
    assert apply_auth(
        "http://geo.example.org/wms?apikey=old",
        {},
        UpstreamAuth("api_key", "geo.example.org", key="K1"),
    ) == ("http://geo.example.org/wms?apikey=old", {})
    assert apply_auth("http://geo.example.org/wms", {}, BASIC) == (
        "http://geo.example.org/wms",
        {},
    )


def test_private_host_may_use_http() -> None:
    # The admin's exception for intranet services.
    auth = UpstreamAuth("basic", "wms.internal.example", "u", "p")
    url, headers = apply_auth(
        "http://wms.internal.example/wms",
        {},
        auth,
        private_hosts={"wms.internal.example"},
    )
    assert headers["Authorization"] == "Basic dTpw"
    assert url == "http://wms.internal.example/wms"
    # Matched as the guard matches the setting: both sides in canonical form.
    hosts = parse_private_hosts("WMS.internal.example, [FD00::1]")
    dotted = UpstreamAuth("basic", "wms.internal.example.", "u", "p")
    assert apply_auth(
        "http://wms.internal.example./wms", {}, dotted, private_hosts=hosts
    )[1] == {"Authorization": "Basic dTpw"}
    ipv6 = UpstreamAuth("basic", "fd00:0::1", "u", "p")
    assert apply_auth("http://[fd00:0::1]/wms", {}, ipv6, private_hosts=hosts)[1] == {
        "Authorization": "Basic dTpw"
    }
    assert (
        apply_auth(
            "http://wms.internal.example/wms", {}, auth, private_hosts={"other.example"}
        )[1]
        == {}
    )
    # A host that is nothing once canonical ("." loses its dot) is no listed
    # host, however the list reads.
    dot = UpstreamAuth("basic", ".", "u", "p")
    assert apply_auth(
        "http://./wms", {}, dot, private_hosts={"wms.internal.example"}
    ) == ("http://./wms", {})
    # Only http is excepted, no other scheme.
    assert apply_auth(
        "ftp://wms.internal.example/wms",
        {},
        auth,
        private_hosts={"wms.internal.example"},
    ) == ("ftp://wms.internal.example/wms", {})


def test_https_only_never_signs_http() -> None:
    """The grant's seal for a sign-in saved with an https address: plain
    http is refused even to a host the administrator lists."""
    auth = UpstreamAuth("basic", "wms.internal.example", "u", "p", https_only=True)
    hosts = {"wms.internal.example"}
    assert apply_auth(
        "http://wms.internal.example/wms", {}, auth, private_hosts=hosts
    ) == ("http://wms.internal.example/wms", {})
    assert apply_auth(
        "https://wms.internal.example/wms", {}, auth, private_hosts=hosts
    )[1] == {"Authorization": "Basic dTpw"}


def test_private_hosts_must_be_a_collection_of_hosts() -> None:
    # "host in 'wms.internal.example'" would be a substring test.
    with pytest.raises(TypeError):
        apply_auth(
            "http://wms.internal.example/wms",
            {},
            UpstreamAuth("basic", "wms.internal.example", "u", "p"),
            private_hosts="wms.internal.example",
        )


def test_apply_query_key_keeps_placeholders() -> None:
    assert apply_auth(
        "https://t.example.org/{z}/{x}/{y}.png?apikey=old",
        {},
        UpstreamAuth("api_key", "t.example.org", key="K1"),
    ) == ("https://t.example.org/{z}/{x}/{y}.png?apikey=K1", {})


def test_query_key_replaces_every_spelling_and_is_encoded() -> None:
    auth = UpstreamAuth("api_key", "t.example.org", key="a&b c/+", key_name="api_key")
    url, headers = apply_auth(
        "https://t.example.org/{z}/{x}/{y}.png?API-KEY=old&v=1&apikey=older#map",
        {},
        auth,
    )
    assert (
        url == "https://t.example.org/{z}/{x}/{y}.png?v=1&api_key=a%26b%20c%2F%2B#map"
    )
    assert headers == {}
    url, _ = apply_auth("https://t.example.org/tiles", {}, auth)
    assert url == "https://t.example.org/tiles?api_key=a%26b%20c%2F%2B"


def test_header_key() -> None:
    auth = UpstreamAuth(
        "api_key", "geo.example.org", key="K1", key_in="header", key_name="X-Api-Key"
    )
    url, headers = apply_auth(
        "https://geo.example.org/wms?apikey=old", {"Accept": "image/png"}, auth
    )
    assert url == "https://geo.example.org/wms?apikey=old"
    assert headers == {"Accept": "image/png", "X-Api-Key": "K1"}


def test_sign_in_replaces_a_header_of_the_same_name() -> None:
    sent = {"authorization": "Bearer stale", "Accept": "image/png"}
    _, headers = apply_auth("https://geo.example.org/wms", sent, BASIC)
    assert headers == {"Accept": "image/png", "Authorization": "Basic dTpw"}
    assert sent == {"authorization": "Bearer stale", "Accept": "image/png"}


def test_no_auth_for_other_host() -> None:
    sent = {"Accept": "image/png"}
    assert apply_auth("https://other.example.com/", sent, BASIC) == (
        "https://other.example.com/",
        {"Accept": "image/png"},
    )
    key = UpstreamAuth("api_key", "geo.example.org", key="K1")
    assert apply_auth("https://other.example.com/?apikey=old", {}, key) == (
        "https://other.example.com/?apikey=old",
        {},
    )
    # The host as the URL will be sent: user info or a port changes nothing,
    # a look-alike host is another host.
    assert apply_auth("https://u@geo.example.org:8443/wms", {}, BASIC)[1] == {
        "Authorization": "Basic dTpw"
    }
    assert apply_auth("https://geo.example.org.example.com/wms", {}, BASIC)[1] == {}
    assert apply_auth("https://geo.example.org@other.example.com/", {}, BASIC)[1] == {}


def test_nothing_without_a_sign_in() -> None:
    none = UpstreamAuth("none", "geo.example.org")
    assert apply_auth("https://geo.example.org/wms?apikey=old", {}, none) == (
        "https://geo.example.org/wms?apikey=old",
        {},
    )
    no_key = UpstreamAuth("api_key", "geo.example.org")
    assert apply_auth("https://geo.example.org/wms", {}, no_key) == (
        "https://geo.example.org/wms",
        {},
    )
    assert apply_auth("not an address", {}, BASIC) == ("not an address", {})
    assert apply_auth(
        "file:///etc/passwd", {}, UpstreamAuth("basic", "", "u", "p")
    ) == (
        "file:///etc/passwd",
        {},
    )


def test_secrets() -> None:
    # A basic sign-in also travels as the header value, which a service that
    # echoes request headers would put into its answer.
    assert BASIC.secrets() == ["p", "dTpw"]
    assert UpstreamAuth("api_key", "geo.example.org", key="K1").secrets() == ["K1"]
    assert UpstreamAuth("basic", "geo.example.org", "u", "").secrets() == []
    assert UpstreamAuth("none", "geo.example.org").secrets() == []


def test_secrets_hold_the_header_value_as_sent() -> None:
    auth = UpstreamAuth("basic", "geo.example.org", "jürgen", "pässwort")
    _, headers = apply_auth("https://geo.example.org/wms", {}, auth)
    sent = headers["Authorization"].removeprefix("Basic ")
    assert auth.secrets() == ["pässwort", sent]


def test_repr_hides_the_secrets() -> None:
    text = repr(UpstreamAuth("basic", "geo.example.org", "u", "pw-s3cr3t"))
    # Counted rather than "in": the host is no URL check here.
    assert "pw-s3cr3t" not in text and text.count("geo.example.org") >= 1
    assert "K1" not in repr(UpstreamAuth("api_key", "geo.example.org", key="K1"))
