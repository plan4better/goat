"""``map_find_address``: Pelias' answer as hits, its key instead of the user's
token, the map's centre as focus, and the tool offered only where a geocoder
is set up."""

from uuid import UUID

import httpx
import pytest
from pydantic import ValidationError
from pydantic_ai.exceptions import ToolFailed

from assistant.agent import RunDeps, build_agent
from assistant.config import AssistantSettings
from assistant.context import parse_context
from assistant.login import StaticLogin
from assistant.prompt import render_note, with_note
from assistant.tools.address import FIND_ADDRESS, FindAddressInput
from assistant.tools.http import ServiceClients, call_service
from assistant.tools.runtime import ToolEnv, client_secrets, execute
from assistant.tools.testing import Recorder, ScriptedModel, fake_clients, tool_env

PROJECT = UUID(int=7)
KEY = "Bearer pelias-key"

PELIAS = {
    "type": "FeatureCollection",
    "features": [
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [7.1574123, 50.6611234]},
            "properties": {
                "layer": "address",
                "label": "Giselherstraße 33, Bonn, Deutschland",
                "name": "Giselherstraße 33",
                "match_type": "exact",
                "confidence": 1,
                "postalcode": "53179",
                "locality": "Bonn",
                "borough": "Bad Godesberg",
                "neighbourhood": "Mehlem",
            },
        },
        {
            "type": "Feature",
            "geometry": {"type": "Point", "coordinates": [7.16, 50.66]},
            "properties": {
                "layer": "street",
                "label": "Giselherstraße, Bonn",
                "match_type": "fallback",
                "confidence": 0.6,
                "locality": "Bonn",
            },
        },
        # Without coordinates or a label: left out.
        {"type": "Feature", "geometry": None, "properties": {"label": "x"}},
        {"type": "Feature", "geometry": {"coordinates": [1, 2]}, "properties": {}},
    ],
}


def _env(recorder: Recorder, page: dict | None = None, key: str = KEY) -> ToolEnv:
    return tool_env(
        fake_clients(geocoder=recorder, geocoder_authorization=key),
        login=StaticLogin("user-token"),
        page=parse_context(page or {"surface": "none"}),
        locale="de",
    )


async def test_hits_from_pelias_with_its_key_not_the_users_token() -> None:
    recorder = Recorder({("GET", "/v1/search"): PELIAS})
    result = await execute(
        FIND_ADDRESS,
        _env(recorder),
        {"query": " Giselherstraße 33, 53179 Bonn "},
    )
    request = recorder.requests[0]
    assert request.headers["Authorization"] == KEY
    assert dict(request.url.params) == {
        "text": "Giselherstraße 33, 53179 Bonn",
        "size": "5",
        "lang": "de",
    }
    assert result["hits"] == [
        {
            "label": "Giselherstraße 33, Bonn, Deutschland",
            "longitude": 7.157412,
            "latitude": 50.661123,
            "kind": "address",
            "match": "exact",
            "confidence": 1.0,
            "postal_code": "53179",
            "town": "Bonn",
            "district": "Bad Godesberg",
        },
        {
            "label": "Giselherstraße, Bonn",
            "longitude": 7.16,
            "latitude": 50.66,
            "kind": "street",
            "match": "fallback",
            "confidence": 0.6,
            "town": "Bonn",
        },
    ]
    assert "map_update" in result["note"]


async def test_the_maps_centre_is_the_focus_and_no_key_sends_no_header() -> None:
    recorder = Recorder({("GET", "/v1/search"): PELIAS})
    page = {
        "surface": "project.map",
        "project_id": str(PROJECT),
        "viewport": {"center": [7.1, 50.7], "zoom": 12},
    }
    await execute(
        FIND_ADDRESS, _env(recorder, page, key=""), {"query": "Bahnhof", "limit": 2}
    )
    request = recorder.requests[0]
    assert "authorization" not in request.headers
    assert request.url.params["focus.point.lon"] == "7.1"
    assert request.url.params["focus.point.lat"] == "50.7"
    assert request.url.params["size"] == "2"


async def test_nothing_found_says_what_to_add() -> None:
    recorder = Recorder({("GET", "/v1/search"): {"features": []}})
    result = await execute(FIND_ADDRESS, _env(recorder), {"query": "Flurstück 1244"})
    assert result["hits"] == []
    assert "postcode" in result["note"]


async def test_a_geocoder_error_fails_the_call_with_its_own_name() -> None:
    recorder = Recorder({("GET", "/v1/search"): httpx.Response(401, json={})})
    with pytest.raises(ToolFailed, match="address search service"):
        await execute(FIND_ADDRESS, _env(recorder), {"query": "Bonn"})


async def test_without_a_geocoder_the_service_is_refused() -> None:
    with pytest.raises(ToolFailed, match="not set up"):
        await call_service(fake_clients(), "geocoder", "GET", "/v1/search", bearer="t")


def test_input_limits() -> None:
    with pytest.raises(ValidationError):
        FindAddressInput(query="x")
    with pytest.raises(ValidationError):
        FindAddressInput(query="Bonn", limit=11)


def test_settings_blank_url_is_unset_and_the_key_is_masked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GEOCODING_URL", "")
    assert AssistantSettings().geocoding_url is None
    monkeypatch.setenv("GEOCODING_URL", "ftp://geocoder")
    with pytest.raises(ValidationError):
        AssistantSettings()
    monkeypatch.setenv("GEOCODING_URL", "https://geocoder.example.org ")
    monkeypatch.setenv("GEOCODING_AUTHORIZATION", "secret-key")
    settings = AssistantSettings()
    assert settings.geocoding_url == "https://geocoder.example.org"
    assert "secret-key" in client_secrets(settings)
    clients = ServiceClients.from_settings(settings)
    assert clients.geocoder is not None
    assert clients.geocoder_authorization == "secret-key"
    assert "secret-key" not in repr(clients)


MAPBOX = {
    "type": "FeatureCollection",
    "features": [
        {
            "id": "address.1",
            "type": "Feature",
            "place_type": ["address"],
            "relevance": 1,
            "properties": {"accuracy": "rooftop"},
            "text": "Giselherstraße",
            "place_name": "Giselherstraße 33, 53179 Bonn, Deutschland",
            "center": [7.1574123, 50.6611234],
            "address": "33",
            "context": [
                {"id": "postcode.9", "text": "53179"},
                {"id": "locality.8", "text": "Mehlem"},
                {"id": "place.7", "text": "Bonn"},
                {"id": "region.6", "text": "Nordrhein-Westfalen"},
            ],
        },
        {
            "id": "address.2",
            "type": "Feature",
            "place_type": ["address"],
            "relevance": 0.7,
            "properties": {},
            "text": "Giselherstraße",
            "place_name": "Giselherstraße, 53179 Bonn, Deutschland",
            "center": [7.16, 50.66],
            "context": [{"id": "place.7", "text": "Bonn"}],
        },
        {"id": "poi.3", "place_type": ["poi"], "center": None, "place_name": "x"},
    ],
}


async def test_mapbox_where_no_pelias_is_set_up() -> None:
    recorder = Recorder()
    recorder.routes[
        (
            "GET",
            "/geocoding/v5/mapbox.places/Giselherstraße 33, 53179 Bonn.json",
        )
    ] = MAPBOX
    env = tool_env(
        fake_clients(
            geocoder=recorder, geocoder_kind="mapbox", geocoder_token="pk.mapbox"
        ),
        login=StaticLogin("user-token"),
        page=parse_context(
            {
                "surface": "project.map",
                "project_id": str(PROJECT),
                "viewport": {"center": [7.1, 50.7], "zoom": 12},
            }
        ),
        locale="de",
    )
    result = await execute(
        FIND_ADDRESS, env, {"query": "Giselherstraße 33, 53179 Bonn"}
    )
    request = recorder.requests[0]
    # The query is one escaped path segment.
    assert request.url.raw_path.startswith(
        b"/geocoding/v5/mapbox.places/Giselherstra%C3%9Fe%2033%2C%2053179%20Bonn.json?"
    )
    # The token goes as Mapbox wants it, never the user's token or a header.
    assert "authorization" not in request.headers
    assert dict(request.url.params) == {
        "limit": "5",
        "language": "de",
        "autocomplete": "false",
        "proximity": "7.1,50.7",
        "access_token": "pk.mapbox",
    }
    assert result["hits"] == [
        {
            "label": "Giselherstraße 33, 53179 Bonn, Deutschland",
            "longitude": 7.157412,
            "latitude": 50.661123,
            "kind": "address",
            "match": "rooftop",
            "confidence": 1.0,
            "postal_code": "53179",
            "town": "Bonn",
            "district": "Mehlem",
        },
        {
            "label": "Giselherstraße, 53179 Bonn, Deutschland",
            "longitude": 7.16,
            "latitude": 50.66,
            "kind": "address",
            "match": "street",
            "confidence": 0.7,
            "town": "Bonn",
        },
    ]


def test_pelias_wins_over_mapbox_and_mapbox_stands_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NEXT_PUBLIC_MAPBOX_TOKEN", "pk.mapbox")
    monkeypatch.delenv("GEOCODING_URL", raising=False)
    clients = ServiceClients.from_settings(AssistantSettings())
    assert clients.geocoder_kind == "mapbox"
    base_url = clients.geocoder.base_url  # type: ignore[union-attr]
    assert (base_url.scheme, base_url.host) == ("https", "api.mapbox.com")
    assert "pk.mapbox" not in repr(clients)
    assert "pk.mapbox" in client_secrets(AssistantSettings())
    monkeypatch.setenv("GEOCODING_URL", "https://geocoder.example.org")
    assert ServiceClients.from_settings(AssistantSettings()).geocoder_kind == "pelias"
    monkeypatch.delenv("GEOCODING_URL")
    monkeypatch.setenv("NEXT_PUBLIC_MAPBOX_TOKEN", "")
    assert ServiceClients.from_settings(AssistantSettings()).geocoder is None


@pytest.mark.parametrize("with_geocoder", [False, True])
async def test_offered_only_where_a_geocoder_is_set_up(with_geocoder: bool) -> None:
    script = ScriptedModel()
    agent = build_agent(script.model)
    page = parse_context({"surface": "project.map", "project_id": str(PROJECT)})
    services = fake_clients(geocoder=Recorder()) if with_geocoder else fake_clients()

    async def emit(event: object) -> None:
        return None

    deps = RunDeps(
        message_id="m1",
        emit=emit,
        env=tool_env(services, page=page),
        prompt_note=render_note(page, None, "de"),
    )
    await agent.run(
        with_note(deps.prompt_note, "Wo ist die Giselherstraße 33?"), deps=deps
    )
    names = {tool.name for tool in script.infos[0].function_tools}
    assert ("map_find_address" in names) is with_geocoder
    assert "map_update" in names
