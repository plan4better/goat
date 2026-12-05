import subprocess
import sys

import pytest
from goatlib.connections.address import (
    KEY_PARAM_NAMES,
    OGC_REQUEST_PARAMS,
    host_of,
    key_param_of,
    key_params_in,
    normalize_address,
    one_subdomain,
    strip_query_param,
)

pytestmark = pytest.mark.unit

CASES = [
    pytest.param(
        "wms",
        "HTTPS://Geo.Example.org:443/wms?SERVICE=WMS&REQUEST=GetCapabilities",
        "https://geo.example.org/wms",
        id="wms-capabilities-url",
    ),
    pytest.param(
        "wms",
        "https://geo.example.org/cgi?map=/maps/a.map&SERVICE=WMS&VERSION=1.3.0"
        "&LAYERS=a&STYLES=&CRS=EPSG:3857&BBOX={bbox-epsg-3857}&WIDTH=256&HEIGHT=256"
        "&FORMAT=image/png&TRANSPARENT=true&REQUEST=GetMap",
        "https://geo.example.org/cgi?map=/maps/a.map",
        id="wms-getmap-template-keeps-mapfile",
    ),
    pytest.param(
        "wfs",
        "http://geo.example.org:80/wfs?typeName=x&outputFormat=json&vendor=1",
        "http://geo.example.org/wfs?vendor=1",
        id="wfs-default-http-port",
    ),
    pytest.param(
        "wmts",
        "https://geo.example.org/wmts?SERVICE=WMTS&REQUEST=GetTile&TILEMATRIXSET=g"
        "&TILEMATRIX={z}&TILEROW={y}&TILECOL={x}&LAYER=a",
        "https://geo.example.org/wmts",
        id="wmts-gettile-template",
    ),
    pytest.param(
        "xyz",
        "https://Tiles.Example.org/{z}/{x}/{y}.png?apikey=abc",
        "https://tiles.example.org/{z}/{x}/{y}.png?apikey=abc",
        id="xyz-template-and-query-untouched",
    ),
    pytest.param(
        "cog",
        "https://data.example.org:443/a/b.tif",
        "https://data.example.org/a/b.tif",
        id="cog-default-https-port",
    ),
]


@pytest.mark.parametrize(("kind", "url", "expected"), CASES)
def test_normalize_address(kind: str, url: str, expected: str) -> None:
    assert normalize_address(kind, url) == expected


def test_strip_key() -> None:
    assert (
        strip_query_param(
            "https://t.example.org/{z}/{x}/{y}.png?ApiKey=s&x=1", "apikey"
        )
        == "https://t.example.org/{z}/{x}/{y}.png?x=1"
    )


def test_key_params() -> None:
    assert key_params_in("https://a.example.org/?token=1&KEY=2") == ["token", "key"]


def test_key_params_registry() -> None:
    url = (
        "https://a.example.org/x.tif"
        "?AuthKey=1&sig=2&X-Amz-Signature=3&subscriptionKey=4"
    )
    assert key_params_in(url) == [
        "authkey",
        "sig",
        "x_amz_signature",
        "subscription_key",
    ]


def test_resulttype_removed() -> None:
    assert (
        normalize_address("wfs", "https://geo.example.org/wfs?resultType=hits&a=1")
        == "https://geo.example.org/wfs?a=1"
    )


def test_registries_are_complete() -> None:
    assert len(KEY_PARAM_NAMES) == 21
    assert len(set(KEY_PARAM_NAMES)) == 21
    assert all(name == name.lower() for name in OGC_REQUEST_PARAMS)
    assert len(OGC_REQUEST_PARAMS) == 49
    assert {
        "srsname",
        "propertyname",
        "featureid",
        "resourceid",
        "sortby",
        "filter",
        "cql_filter",
    } <= OGC_REQUEST_PARAMS


def test_normalize_keeps_unknown_params_in_order_and_spelling() -> None:
    assert (
        normalize_address(
            "wms", "https://geo.example.org/wms?Zeta=1&SERVICE=WMS&alpha=2&Map=Abc"
        )
        == "https://geo.example.org/wms?Zeta=1&alpha=2&Map=Abc"
    )


def test_normalize_keeps_kept_segments_byte_for_byte() -> None:
    assert (
        normalize_address(
            "wms",
            "https://geo.example.org/wms?a=b%20c&SERVICE=WMS&d=e+f&m=a%2Fb"
            "&p={z}:{x}&map=/maps/a.map&flag&n=%7Bz%7D",
        )
        == "https://geo.example.org/wms"
        "?a=b%20c&d=e+f&m=a%2Fb&p={z}:{x}&map=/maps/a.map&flag&n=%7Bz%7D"
    )


def test_normalize_matches_percent_encoded_names() -> None:
    assert (
        normalize_address("wms", "https://geo.example.org/wms?SER%56ICE=WMS&a=1")
        == "https://geo.example.org/wms?a=1"
    )


def test_normalize_drops_empty_segments() -> None:
    assert (
        normalize_address("wfs", "https://geo.example.org/wfs?&a=1&&b=2&")
        == "https://geo.example.org/wfs?a=1&b=2"
    )


def test_normalize_raises_for_an_address_urllib_cannot_parse() -> None:
    # Neither the address nor urllib's words: a caller may show the message.
    with pytest.raises(ValueError, match=r"^The address cannot be read$"):
        normalize_address("cog", "https://data.example.org:abc/a.tif")
    with pytest.raises(ValueError, match=r"^The address cannot be read$"):
        normalize_address("xyz", "https://{switch:a,b}.example.org:x/{z}/{x}/{y}.png")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        # The placeholder stays as typed; the host around it in lower case.
        (
            "https://{s}.Tile.Example.org/{z}/{x}/{y}.png",
            "https://{s}.tile.example.org/{z}/{x}/{y}.png",
        ),
        # A list in the host is no port, and a default port still goes.
        (
            "HTTPS://{switch:T0,t1}.Example.org:443/{z}/{x}/{-y}.png#x",
            "https://{switch:t0,t1}.example.org/{z}/{x}/{-y}.png",
        ),
        (
            "http://tiles{switch:0,1}.example.org:8080/{z}/{x}/{y}.png",
            "http://tiles{switch:0,1}.example.org:8080/{z}/{x}/{y}.png",
        ),
        (
            "https://user@{s}.example.org/{z}/{x}/{y}.png",
            "https://user@{s}.example.org/{z}/{x}/{y}.png",
        ),
    ],
)
def test_normalize_keeps_a_subdomain_placeholder(url: str, expected: str) -> None:
    assert normalize_address("xyz", url) == expected
    assert normalize_address("xyz", expected) == expected


def test_templates_naming_other_subdomains_are_other_addresses() -> None:
    """The browser spreads tiles over every subdomain an address names, so
    another list (or another order of it), or `{s}` against one subdomain,
    is another connection."""
    a = normalize_address("xyz", "https://{switch:a,b}.example.org/{z}/{x}/{y}.png")
    assert a != normalize_address(
        "xyz", "https://{switch:b,a}.example.org/{z}/{x}/{y}.png"
    )
    assert normalize_address(
        "xyz", "https://{s}.example.org/{z}/{x}/{y}.png"
    ) != normalize_address("xyz", "https://a.example.org/{z}/{x}/{y}.png")


def test_normalize_trims_surrounding_whitespace() -> None:
    assert (
        normalize_address("wms", "  https://geo.example.org/wms?a=1  ")
        == "https://geo.example.org/wms?a=1"
    )


def test_normalize_matches_ogc_names_with_underscore_not_dashes() -> None:
    assert (
        normalize_address("wms", "https://geo.example.org/wms?SLD_BODY=x&sld-body=y")
        == "https://geo.example.org/wms?sld-body=y"
    )


def test_normalize_drops_fragment_and_trailing_question_mark() -> None:
    assert (
        normalize_address(
            "wms", "https://geo.example.org/wms?request=GetCapabilities#a"
        )
        == "https://geo.example.org/wms"
    )
    assert (
        normalize_address("xyz", "https://t.example.org/{z}/{x}/{y}.png#frag")
        == "https://t.example.org/{z}/{x}/{y}.png"
    )


def test_normalize_port_rules() -> None:
    assert normalize_address("cog", "https://d.example.org:80/a.tif") == (
        "https://d.example.org:80/a.tif"
    )
    assert normalize_address("cog", "http://d.example.org:443/a.tif") == (
        "http://d.example.org:443/a.tif"
    )
    assert normalize_address("cog", "http://d.example.org:8080/a.tif") == (
        "http://d.example.org:8080/a.tif"
    )
    assert normalize_address("cog", "https://[::1]:443/a.tif") == "https://[::1]/a.tif"


def test_normalize_keeps_userinfo_case() -> None:
    assert (
        normalize_address("cog", "https://User:Pw@Data.Example.org:443/a.tif")
        == "https://User:Pw@data.example.org/a.tif"
    )


def test_normalize_is_idempotent() -> None:
    for param in CASES:
        kind, url, _ = param.values
        assert isinstance(kind, str) and isinstance(url, str)
        once = normalize_address(kind, url)
        assert normalize_address(kind, once) == once


def test_strip_removes_every_occurrence_in_any_case() -> None:
    assert (
        strip_query_param("https://t.example.org/t.png?key=1&a=2&KEY=3&Key=4", "key")
        == "https://t.example.org/t.png?a=2"
    )


def test_strip_leaves_other_parameters_and_the_rest_of_the_url() -> None:
    assert (
        strip_query_param(
            "https://t.example.org/{z}/{x}/{y}.png?a=1&token=s&b={z}:{x}#f", "token"
        )
        == "https://t.example.org/{z}/{x}/{y}.png?a=1&b={z}:{x}#f"
    )


def test_strip_without_a_match_returns_the_url_unchanged() -> None:
    url = "https://T.example.org/a%20b?q=a%20b&x=%7Bz%7D"
    assert strip_query_param(url, "key") == url
    assert strip_query_param("https://t.example.org/a", "key") == (
        "https://t.example.org/a"
    )


def test_strip_the_only_parameter_drops_the_question_mark() -> None:
    assert (
        strip_query_param("https://t.example.org/a?key=1", "key")
        == "https://t.example.org/a"
    )


def test_strip_matches_registry_names_in_any_spelling() -> None:
    assert (
        strip_query_param(
            "https://a.example.org/x.tif?X-Amz-Signature=1&y=2", "x_amz_signature"
        )
        == "https://a.example.org/x.tif?y=2"
    )
    assert (
        strip_query_param(
            "https://a.example.org/x?API-KEY=1&api_key=2&apikey=3&ApiKey=4&other=5",
            "apikey",
        )
        == "https://a.example.org/x?other=5"
    )
    assert (
        strip_query_param("https://a.example.org/x?api%5Fkey=1&other=5", "api-key")
        == "https://a.example.org/x?other=5"
    )


def test_strip_keeps_everything_else_byte_for_byte() -> None:
    assert (
        strip_query_param(
            "HTTPS://T.example.org/a%20b?q=a%20b&key=1&d=e+f&x=%7Bz%7D&flag&&#f", "key"
        )
        == "HTTPS://T.example.org/a%20b?q=a%20b&d=e+f&x=%7Bz%7D&flag&&#f"
    )


def test_strip_and_key_params_work_on_text_urllib_rejects() -> None:
    url = "http://[bad/x?token=1&a=2"
    assert key_params_in(url) == ["token"]
    assert strip_query_param(url, "token") == "http://[bad/x?a=2"


def test_key_params_in_ignores_dashes_underscores_and_case() -> None:
    url = "https://a.example.org/?Api-Key=1&ACCESS_TOKEN=2&x-goog-signature=3&other=4"
    assert key_params_in(url) == ["apikey", "access_token", "x_goog_signature"]


def test_key_params_in_names_each_key_once() -> None:
    assert key_params_in(
        "https://a.example.org/?token=1&Token=2&api_key=3&apikey=4"
    ) == [
        "token",
        "apikey",
    ]


def test_key_params_in_without_keys() -> None:
    assert key_params_in("https://a.example.org/{z}/{x}/{y}.png?layer=a") == []
    assert key_params_in("https://a.example.org/a.tif") == []


@pytest.mark.parametrize(
    ("segment", "key"),
    [
        ("X-Amz-Signature=abc", "x_amz_signature"),
        ("api%5Fkey=abc", "apikey"),
        ("ApiKey=abc", "apikey"),
        ("token", "token"),
        ("layers=a", None),
        ("", None),
    ],
)
def test_key_param_of_names_the_registry_entry_of_a_segment(
    segment: str, key: str | None
) -> None:
    assert key_param_of(segment) == key


def test_host_of() -> None:
    assert host_of("HTTPS://Geo.Example.org:8443/wms?a=1") == "geo.example.org"
    assert host_of("https://User:Pw@Data.Example.org/a.tif") == "data.example.org"
    assert host_of("https://[::1]:8080/a") == "::1"
    assert host_of("/relative/path") is None
    assert host_of("") is None
    assert host_of("http://[bad/x") is None


@pytest.mark.parametrize(
    ("address", "filled"),
    [
        (
            "https://{s}.tile.example.org/{z}/{x}/{y}.png",
            "https://a.tile.example.org/{z}/{x}/{y}.png",
        ),
        (
            "https://{switch:t0,t1}.example.org/{z}/{x}/{y}.png",
            "https://t0.example.org/{z}/{x}/{y}.png",
        ),
        (
            "https://{switch:a}.example.org/{z}/{x}/{y}.png",
            "https://a.example.org/{z}/{x}/{y}.png",
        ),
        # Inside a label, with a TMS row, which stays for the gateway to fill.
        (
            "https://tiles{switch:0,1,2}.example.org/{z}/{x}/{-y}.png",
            "https://tiles0.example.org/{z}/{x}/{-y}.png",
        ),
        # Not a subdomain list: left as typed.
        (
            "https://{switch:}.example.org/{z}/{x}/{y}.png",
            "https://{switch:}.example.org/{z}/{x}/{y}.png",
        ),
        (
            "https://tile.example.org/{z}/{x}/{y}.png",
            "https://tile.example.org/{z}/{x}/{y}.png",
        ),
    ],
)
def test_one_subdomain(address: str, filled: str) -> None:
    assert one_subdomain(address) == filled


def test_module_imports_nothing_but_the_standard_library() -> None:
    # core imports goatlib.connections.address on a slim image
    code = (
        "import sys\n"
        "before = set(sys.modules)\n"
        "import goatlib.connections.address\n"
        "extra = sorted(\n"
        "    m for m in set(sys.modules) - before\n"
        "    if m.split('.')[0] not in sys.stdlib_module_names\n"
        ")\n"
        "print(extra)\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert out == "['goatlib', 'goatlib.connections', 'goatlib.connections.address']"
