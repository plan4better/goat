"""The guard in front of every server-side fetch of a user-supplied URL."""

import socket
from collections.abc import Callable
from typing import Any

import pytest
from goatlib.connections.guard import (
    UnresolvableUrlError,
    UnsafeUrlError,
    assert_public_http_url,
    parse_private_hosts,
    private_hosts_from_env,
    resolve_checked,
)


def _fake(*addresses: str) -> Callable[..., list[Any]]:
    """A `getaddrinfo` that resolves every host to `addresses`."""

    def fake_getaddrinfo(host: str, *args: Any, **kwargs: Any) -> list[Any]:
        return [
            (socket.AF_INET6 if ":" in a else socket.AF_INET, 0, 0, "", (a, 0))
            for a in addresses
        ]

    return fake_getaddrinfo


def _resolves_to(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> None:
    monkeypatch.setattr(socket, "getaddrinfo", _fake(*addresses))


def test_public_https_url_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolves_to(monkeypatch, "93.184.216.34")
    assert_public_http_url("https://geo.example/wfs?SERVICE=WFS")


@pytest.mark.parametrize(
    "url",
    [
        "file:///etc/passwd",
        "ftp://geo.example/wfs",
        "/vsicurl/http://geo.example/wfs",
        "https:///no-host",
        # A tile template's subdomain list reads as a port: refused, not a crash.
        "https://{switch:a,b}.example.org/x.tif",
    ],
)
def test_non_http_or_hostless_urls_are_refused(url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url(url)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.5",
        "172.16.3.4",
        "192.168.1.10",
        "169.254.169.254",  # cloud metadata
        "100.64.0.1",  # carrier-grade NAT
        "0.0.0.0",
        "::1",
        "fd00::1",
        "fe80::1",
        "::ffff:10.0.0.5",  # IPv4-mapped
        "::ffff:169.254.169.254",
    ],
)
def test_internal_addresses_are_refused(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    _resolves_to(monkeypatch, address)
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url("http://looks-public.example/wfs")


def test_one_internal_address_among_public_ones_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolves_to(monkeypatch, "93.184.216.34", "10.0.0.5")
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url("https://geo.example/wfs")


def test_unresolvable_host_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: Any, **kwargs: Any) -> list[Any]:
        raise socket.gaierror("no such host")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url("https://nowhere.invalid/wfs")


def test_an_allowlisted_private_host_resolves_to_its_address() -> None:
    assert resolve_checked(
        "http://wms.internal.example/",
        private_hosts={"wms.internal.example"},
        getaddrinfo=_fake("10.0.0.5"),
    ) == ["10.0.0.5"]


def test_a_private_address_is_refused() -> None:
    with pytest.raises(UnsafeUrlError):
        resolve_checked("http://x.example.org/", getaddrinfo=_fake("10.0.0.5"))


def test_the_checked_addresses_come_back_once_each_in_order() -> None:
    assert resolve_checked(
        "https://geo.example.org:8443/wms",
        getaddrinfo=_fake(
            "93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946", "93.184.216.34"
        ),
    ) == ["93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]


def test_the_host_and_port_are_resolved() -> None:
    calls: list[tuple[Any, ...]] = []

    def recording(host: str, port: int | None, **kwargs: Any) -> list[Any]:
        calls.append((host, port))
        return _fake("93.184.216.34")(host)

    resolve_checked("https://geo.example.org:8443/wms", getaddrinfo=recording)

    assert calls == [("geo.example.org", 8443)]


def test_an_ipv6_zone_id_is_stripped() -> None:
    assert resolve_checked(
        "http://wms.internal.example/",
        private_hosts={"wms.internal.example"},
        getaddrinfo=_fake("fe80::1%eth0"),
    ) == ["fe80::1"]


@pytest.mark.parametrize(
    ("url", "private_hosts", "address"),
    [
        ("http://WMS.Internal.Example:8080/wms", {"wms.internal.example"}, "10.0.0.5"),
        ("http://127.0.0.1:8080/", {"127.0.0.1"}, "127.0.0.1"),
        ("http://[fd00::1]/wms", {"fd00::1"}, "fd00::1"),
    ],
)
def test_an_allowlisted_host_matches_by_its_lower_cased_name_or_ip_literal(
    url: str, private_hosts: set[str], address: str
) -> None:
    assert resolve_checked(
        url, private_hosts=private_hosts, getaddrinfo=_fake(address)
    ) == [address]


@pytest.mark.parametrize(
    "url",
    [
        # The allowlist names hosts exactly, not their subdomains or neighbours.
        "http://sub.wms.internal.example/",
        "http://other.internal.example/",
        # A public name that resolves to an allowlisted IP is not that IP.
        "http://rebind.example.org/",
    ],
)
def test_the_allowlist_covers_only_the_hosts_it_names(url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        resolve_checked(
            url,
            private_hosts={"wms.internal.example", "10.0.0.5"},
            getaddrinfo=_fake("10.0.0.5"),
        )


def test_an_allowlist_given_as_one_string_is_refused() -> None:
    # As a string, "wms" in "wms.internal.example" would allow the host "wms".
    with pytest.raises(TypeError):
        resolve_checked(
            "http://wms/",
            private_hosts="wms.internal.example",
            getaddrinfo=_fake("10.0.0.5"),
        )


def test_an_allowlisted_host_is_still_resolved() -> None:
    def fail(*args: Any, **kwargs: Any) -> list[Any]:
        raise socket.gaierror("no such host")

    with pytest.raises(UnsafeUrlError):
        resolve_checked(
            "http://wms.internal.example/",
            private_hosts={"wms.internal.example"},
            getaddrinfo=fail,
        )


def test_the_allowlist_does_not_lift_the_scheme_check() -> None:
    with pytest.raises(UnsafeUrlError):
        resolve_checked(
            "ftp://wms.internal.example/",
            private_hosts={"wms.internal.example"},
            getaddrinfo=_fake("10.0.0.5"),
        )


@pytest.mark.parametrize(
    "url",
    [
        "http://geo.example.org:port/wms",
        "http://[fd00::1/wms",
        "http://geo.example.org:99999/",
    ],
)
def test_an_unparsable_address_is_refused(url: str) -> None:
    with pytest.raises(UnsafeUrlError):
        resolve_checked(url, getaddrinfo=_fake("93.184.216.34"))


def test_a_host_that_resolves_to_nothing_is_refused() -> None:
    with pytest.raises(UnsafeUrlError):
        resolve_checked("https://geo.example.org/", getaddrinfo=_fake())


@pytest.mark.parametrize(
    "failure", [socket.gaierror("no such host"), UnicodeError("label too long")]
)
def test_a_lookup_that_fails_is_a_resolution_failure(failure: Exception) -> None:
    # A network failure, not a refused address; still an UnsafeUrlError for
    # callers that catch that.
    def fail(*args: Any, **kwargs: Any) -> list[Any]:
        raise failure

    with pytest.raises(UnresolvableUrlError) as caught:
        resolve_checked("https://nowhere.example.org/wms", getaddrinfo=fail)
    assert isinstance(caught.value, UnsafeUrlError)


def test_an_empty_answer_is_a_resolution_failure() -> None:
    with pytest.raises(UnresolvableUrlError):
        resolve_checked("https://geo.example.org/", getaddrinfo=_fake())


@pytest.mark.parametrize(
    ("url", "addresses"),
    [
        ("https://geo.example.org/", ("10.0.0.5",)),
        ("ftp://geo.example.org/", ("93.184.216.34",)),
        ("http://geo.example.org:port/", ("93.184.216.34",)),
        ("https:///no-host", ("93.184.216.34",)),
    ],
)
def test_a_refused_address_is_not_a_resolution_failure(
    url: str, addresses: tuple[str, ...]
) -> None:
    with pytest.raises(UnsafeUrlError) as caught:
        resolve_checked(url, getaddrinfo=_fake(*addresses))
    assert not isinstance(caught.value, UnresolvableUrlError)


def test_the_guard_accepts_an_allowlisted_host(monkeypatch: pytest.MonkeyPatch) -> None:
    _resolves_to(monkeypatch, "10.0.0.5")

    assert_public_http_url("http://wms.internal.example/", {"wms.internal.example"})
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url("http://wms.internal.example/")


def test_a_listed_host_may_resolve_to_a_private_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolves_to(monkeypatch, "10.0.0.7")
    assert_public_http_url(
        "http://minio.internal:9000/b/x.tif", private_hosts=("MinIO.internal",)
    )
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url(
            "http://other.internal/x.tif", private_hosts=("minio.internal",)
        )


def test_the_allowlist_is_read_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONNECTION_PRIVATE_HOSTS", "A.example, 127.0.0.1")

    assert private_hosts_from_env() == {"a.example", "127.0.0.1"}


@pytest.mark.parametrize("value", [None, "", " , ,"])
def test_an_empty_allowlist_allows_no_private_host(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("CONNECTION_PRIVATE_HOSTS", raising=False)
    else:
        monkeypatch.setenv("CONNECTION_PRIVATE_HOSTS", value)

    assert private_hosts_from_env() == frozenset()


@pytest.mark.parametrize(
    "address",
    [
        "::a00:5",  # IPv4-compatible
        "::ffff:0:a00:5",  # IPv4-translated
        "64:ff9b::a00:5",  # NAT64, well-known prefix
        "::ffff:a00:5",  # IPv4-mapped
        # NAT64's local-use prefix: where the IPv4 sits depends on the
        # network's prefix length, so even a public one is refused.
        "64:ff9b:1::a00:5",
        "64:ff9b:1::5db8:d822",
    ],
)
def test_an_ipv6_answer_carrying_an_internal_ipv4_is_refused(address: str) -> None:
    with pytest.raises(UnsafeUrlError):
        resolve_checked("http://x.example.org/", getaddrinfo=_fake(address))


@pytest.mark.parametrize(
    "address",
    ["::5db8:d822", "::ffff:0:5db8:d822", "64:ff9b::5db8:d822", "::ffff:5db8:d822"],
)
def test_an_ipv6_answer_carrying_a_public_ipv4_passes(address: str) -> None:
    # 5db8:d822 is 93.184.216.34.
    assert resolve_checked("http://x.example.org/", getaddrinfo=_fake(address)) == [
        address
    ]


def test_the_resolver_is_looked_up_on_each_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolves_to(monkeypatch, "93.184.216.34")
    assert resolve_checked("https://x.example.org/") == ["93.184.216.34"]

    _resolves_to(monkeypatch, "10.0.0.5")
    with pytest.raises(UnsafeUrlError):
        resolve_checked("https://x.example.org/")


@pytest.mark.parametrize(
    ("value", "hosts"),
    [
        ("[FD00::1]", {"fd00::1"}),
        ("host.example.", {"host.example"}),
        (" , ,", set()),
        ("", set()),
        (None, set()),
        (
            "FD00:0:0::1, 127.0.0.1,Wms.Internal.Example",
            {"fd00::1", "127.0.0.1", "wms.internal.example"},
        ),
    ],
)
def test_private_hosts_are_parsed_to_their_canonical_form(
    value: str | None, hosts: set[str]
) -> None:
    assert parse_private_hosts(value) == hosts


def test_the_environment_is_parsed_the_same_way(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CONNECTION_PRIVATE_HOSTS", "[FD00::1], Host.Example.")

    assert private_hosts_from_env() == {"fd00::1", "host.example"}


@pytest.mark.parametrize(
    ("url", "private_hosts"),
    [
        ("http://[FD00:0::1]/wms", {"fd00::1"}),
        ("http://wms.internal.example./wms", {"wms.internal.example"}),
        ("http://wms.internal.example/wms", {"WMS.internal.example."}),
        ("http://[fd00::1]/wms", {"[FD00::1]"}),
    ],
)
def test_the_url_host_and_the_allowlist_compare_in_canonical_form(
    url: str, private_hosts: set[str]
) -> None:
    assert resolve_checked(
        url, private_hosts=private_hosts, getaddrinfo=_fake("10.0.0.5")
    ) == ["10.0.0.5"]


@pytest.mark.parametrize(
    "url",
    [
        "https://geo.example/wfs?SERVICE=WFS",
        "http://user:password@geo.example:8080/x.tif",
        "http://user@geo.example/x.tif",
        "http://[2001:db8::1]:8080/x.tif",
        "https://tile.example/{z}/{x}/{y}.png",
        "HTTP://Geo.EXAMPLE/x.tif",
        "https://müller.example/x.tif",
        "http://geo.example:/x.tif",
        "http://geo.example/x.tif#part",
        "https://geo.example/x.tif?next=@other.example",
        "  https://geo.example/x.tif\n",
    ],
)
def test_ordinary_addresses_still_pass(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    _resolves_to(monkeypatch, "93.184.216.34")
    assert_public_http_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://10.0.0.5:8080\\@geo.example/x.tif",
        "http://geo.example\\x.tif",
        "http://geo.example/x y.tif",
        "http://geo.example/x\ty.tif",
        "http://geo.example\r\n/x.tif",
        "http://geo.example/x\x00.tif",
        "http://geo.example/x\x7f.tif",
        "http://geo.example/x\u00a0y.tif",
    ],
)
def test_an_address_with_a_backslash_whitespace_or_control_character_is_refused(
    monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    _resolves_to(monkeypatch, "93.184.216.34")
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url(url)
    # Also when its host is one the deployment lists.
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url(url, private_hosts=("geo.example",))


def test_an_address_the_http_client_reads_with_another_host_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The host checked is the host the HTTP client connects to: scheme, host
    and port as `urllib.parse` reads them must be what urllib3 reads."""
    from goatlib.connections import guard

    _resolves_to(monkeypatch, "93.184.216.34")
    real = guard.parse_url

    def reads_another_host(url: str) -> Any:
        parsed = real(url)
        if url.endswith("/x.tif"):
            return parsed._replace(host="10.0.0.5")
        return parsed

    monkeypatch.setattr(guard, "parse_url", reads_another_host)
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url("https://geo.example/x.tif")
    with pytest.raises(UnsafeUrlError):
        assert_public_http_url(
            "https://geo.example/x.tif", private_hosts=("geo.example",)
        )


def test_the_address_check_alone_resolves_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from goatlib.connections.guard import assert_unambiguous_url

    def must_not_resolve(*args: Any, **kwargs: Any) -> list[Any]:
        raise AssertionError("resolved a host")

    monkeypatch.setattr(socket, "getaddrinfo", must_not_resolve)
    assert_unambiguous_url("http://user:password@[2001:db8::1]:8080/{z}/{x}/{y}.png")
    with pytest.raises(UnsafeUrlError):
        assert_unambiguous_url("http://10.0.0.5:8080\\@geo.example/x.tif")
