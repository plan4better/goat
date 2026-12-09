"""``map_find_address``: an address or place to coordinates, through the
geocoder that is set up: Pelias (``GEOCODING_URL``, the one the geocoding
analysis tool uses), else Mapbox (the web app's place search).

Offered only where one of them is. On the map the view's centre is the
geocoder's focus point (Pelias) or proximity (Mapbox), so of two streets of the
same name the one in view comes first. The tool only finds: it shows nothing
itself, the model shows a hit with ``map_update`` (a ``set_view``), as
it shows any place.
"""

from typing import Any
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field

from assistant.context import ProjectMapContext
from assistant.surfaces import Surface
from assistant.tools.http import call_service
from assistant.tools.runtime import ToolEnv, ToolSpec

#: Hits one search returns at most; Mapbox gives no more than 10.
MAX_HITS = 10
#: The pages with a map or a project open, and Home, where a question about
#: a place ("where is ...", "what lies at ...") comes up.
ADDRESS_SURFACES: frozenset[Surface] = frozenset(
    {"project.map", "project.workflows", "project.layouts", "project.dashboard", "none"}
)
_NOTE = (
    "Coordinates are WGS84 longitude and latitude. On the map page, show a hit "
    "right away with map_update, one set_view operation: center [longitude, "
    "latitude] of the hit, zoom 17 for an address, 15 for a street or district. A hit whose kind is not an "
    "address or a building ('address', 'venue', 'poi'), say a street, a district "
    "or a town, is not the exact address asked for, and match 'fallback' or "
    "'street' means only part of it was found: say so."
)
_NO_HIT = (
    "Nothing found. Ask for or add the postcode and the town, or check the "
    "spelling; a parcel (Flurstück) cannot be searched, only an address."
)


class FindAddressInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        min_length=2,
        max_length=200,
        description=(
            "An address or place as people write it, with the town: "
            "'Giselherstraße 33, 53179 Bonn', 'Bonn Hauptbahnhof'."
        ),
    )
    limit: int = Field(default=5, ge=1, le=MAX_HITS, description="Hits, 1 to 10.")


class AddressHit(BaseModel):
    label: str
    longitude: float
    latitude: float
    #: What was found: address, venue or poi, street, neighbourhood, town, ...
    kind: str | None = None
    #: How exactly: Pelias' exact, interpolated or fallback; Mapbox's rooftop,
    #: parcel, point, interpolated or street.
    match: str | None = None
    confidence: float | None = None
    postal_code: str | None = None
    town: str | None = None
    district: str | None = None
    #: Pelias' house number and name of what it found, to tell a hit from
    #: what was asked (``tools.layers``); not part of the tool's answer.
    housenumber: str | None = Field(default=None, exclude=True)
    name: str | None = Field(default=None, exclude=True)


class FindAddressResult(BaseModel):
    hits: list[AddressHit]
    note: str


def _point(value: Any) -> tuple[float, float] | None:
    if (
        isinstance(value, list)
        and len(value) >= 2
        and all(isinstance(c, (int, float)) for c in value[:2])
    ):
        return round(float(value[0]), 6), round(float(value[1]), 6)
    return None


def _score(value: Any) -> float | None:
    return round(float(value), 2) if isinstance(value, (int, float)) else None


def _pelias_hit(feature: Any) -> AddressHit | None:
    if not isinstance(feature, dict):
        return None
    geometry = feature.get("geometry") or {}
    props = feature.get("properties") or {}
    point = _point(geometry.get("coordinates") if isinstance(geometry, dict) else None)
    label = props.get("label") or props.get("name")
    if point is None or not label:
        return None
    return AddressHit(
        label=str(label),
        longitude=point[0],
        latitude=point[1],
        kind=props.get("layer"),
        match=props.get("match_type"),
        confidence=_score(props.get("confidence")),
        postal_code=props.get("postalcode"),
        town=props.get("locality") or props.get("localadmin") or props.get("county"),
        district=props.get("borough") or props.get("neighbourhood"),
        housenumber=_text(props.get("housenumber")),
        name=_text(props.get("name")),
    )


def _text(value: Any) -> str | None:
    return str(value) if isinstance(value, (str, int)) and str(value) else None


def _mapbox_hit(feature: Any) -> AddressHit | None:
    """A Mapbox Geocoding v5 feature: ``center``, ``place_name``, ``place_type``
    and the places it lies in as ``context`` (``postcode.123``, ``place.456``)."""
    if not isinstance(feature, dict):
        return None
    point = _point(feature.get("center"))
    label = feature.get("place_name")
    if point is None or not label:
        return None
    kinds = feature.get("place_type") or []
    kind = str(kinds[0]) if kinds else None
    context = {
        str(entry["id"]).split(".", 1)[0]: entry.get("text")
        for entry in feature.get("context") or []
        if isinstance(entry, dict) and entry.get("id")
    }
    # An address without its number found is the street: no accuracy then.
    accuracy = (feature.get("properties") or {}).get("accuracy")
    if kind == "address" and not feature.get("address"):
        accuracy = "street"
    return AddressHit(
        label=str(label),
        longitude=point[0],
        latitude=point[1],
        kind=kind,
        match=accuracy,
        confidence=_score(feature.get("relevance")),
        postal_code=context.get("postcode")
        or (feature.get("text") if kind == "postcode" else None),
        town=context.get("place") or (feature.get("text") if kind == "place" else None),
        district=context.get("locality") or context.get("neighborhood"),
    )


def _focus(env: ToolEnv) -> tuple[float, float] | None:
    page = env.page
    if isinstance(page, ProjectMapContext) and page.viewport is not None:
        longitude, latitude = page.viewport.center
        return round(longitude, 5), round(latitude, 5)
    return None


async def _pelias(env: ToolEnv, query: str, limit: int) -> list[AddressHit]:
    params: dict[str, object] = {
        "text": query.strip(),
        "size": limit,
        "lang": env.locale,
    }
    focus = _focus(env)
    if focus is not None:
        params["focus.point.lon"], params["focus.point.lat"] = focus
    body = await call_service(
        env.services, "geocoder", "GET", "/v1/search", bearer=None, params=params
    )
    features = body.get("features") if isinstance(body, dict) else None
    return [hit for hit in map(_pelias_hit, features or []) if hit is not None]


async def _mapbox(env: ToolEnv, query: str, limit: int) -> list[AddressHit]:
    params: dict[str, object] = {
        "limit": limit,
        "language": env.locale,
        "autocomplete": False,
    }
    focus = _focus(env)
    if focus is not None:
        params["proximity"] = f"{focus[0]},{focus[1]}"
    # The query is a path segment: every reserved character escaped.
    path = f"/geocoding/v5/mapbox.places/{quote(query.strip(), safe='')}.json"
    body = await call_service(
        env.services, "geocoder", "GET", path, bearer=None, params=params
    )
    features = body.get("features") if isinstance(body, dict) else None
    return [hit for hit in map(_mapbox_hit, features or []) if hit is not None]


async def geocode(env: ToolEnv, query: str, limit: int = 5) -> list[AddressHit]:
    """The geocoder's hits for ``query``, best first, at most ``limit``; also
    for ``project.create_layer``, which places rows by address."""
    if env.services.geocoder_kind == "mapbox":
        hits = await _mapbox(env, query, limit)
    else:
        hits = await _pelias(env, query, limit)
    return hits[:limit]


async def _find(env: ToolEnv, args: FindAddressInput) -> FindAddressResult:
    hits = await geocode(env, args.query, args.limit)
    return FindAddressResult(hits=hits, note=_NOTE if hits else _NO_HIT)


FIND_ADDRESS: ToolSpec[FindAddressInput, FindAddressResult] = ToolSpec(
    name="map.find_address",
    description=(
        "Find an address or place (street and number, a station, a building) "
        "and return its coordinates, best match first. Use it before anything "
        "that needs the place: showing it with map_update (set_view), or comparing "
        "it with a layer. It finds addresses, not parcels."
    ),
    input_model=FindAddressInput,
    output_model=FindAddressResult,
    run=_find,
    surfaces=ADDRESS_SURFACES,
    only_with_geocoder=True,
)
