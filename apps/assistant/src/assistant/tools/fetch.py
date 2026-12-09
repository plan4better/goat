"""Loading data from GOAT's own mirrors: OpenStreetMap and Overture features
for an area as a layer of the open project (goatlib's ``fetch_data``), and
GOAT's public transport network cut to an area as a GTFS bundle
(``fetch_pt_network``), as the Add layer dialog does.

Both come with the skill ``load-data`` (``registry.SKILL_TOOLS``), which says
which tags fit a request. Both run a processes job and write: each waits for
the user's pick in a card first (``asks.consented``), with an option whose
value names exactly this fetch (``fetch_value``), so a pick allows the fetch
the card described and no other. Before asking, the size of a feature fetch is
counted (``mirror-values``), so the card states it and a fetch the tool would
refuse is never offered.
"""

import asyncio
import hashlib
import json
import logging
from typing import Any, Literal

from goatlib.io.fetch.mirror.overture import OVERTURE_FIELDS, OVERTURE_TYPES
from pydantic import BaseModel, Field, model_validator
from pydantic_ai.exceptions import ToolFailed

from assistant.asks import consented
from assistant.context import NUTS_ID_PATTERN, ProjectMapContext
from assistant.tools.http import ServiceError, service_failed
from assistant.tools.runtime import InputInvalid, ToolEnv, ToolSpec
from assistant.tools.workflows import open_project, read_region

logger = logging.getLogger(__name__)

POLL_SECONDS = 2.0
#: How long a call waits for its job; a longer one keeps running and its
#: layer or bundle appears in the project when it is done.
FETCH_WAIT_SECONDS = 150.0
#: The most features a fetch is offered for; the tool itself stops at its own
#: cap (``MAX_FEATURES`` in goatlib), which a fetch is never sent close to.
MAX_FETCH_FEATURES = 200_000
#: The prefixes of the card values that allow a fetch (``asks.CONSENT_PREFIXES``).
FETCH_PREFIX = "fetch_data:"
PT_PREFIX = "fetch_pt_network:"
OSM_KINDS = ("points", "lines", "multipolygons")
#: The public transport modes as the routing tools name them (goatlib's
#: ``PTMode``, which this service cannot import: its package pulls in DuckDB).
PtMode = Literal[
    "bus", "tram", "rail", "subway", "ferry", "cable_car", "gondola", "funicular"
]

ASK_NOTE = (
    "Nothing was loaded yet: loading data needs the user's pick in a card. Ask "
    "with ask_user, one single-select question with one option that carries "
    "value and one that loads nothing, and say in a sentence what is loaded, "
    "from where and about how many features (facts). After the pick, send the "
    "same call again, with the same settings and area."
)
RUNNING_NOTE = (
    "The job still runs. Its result appears in the project's layers when it is "
    "done; say so and do not start it again."
)
NO_FOLDER = "The project has no folder to save into, so nothing was loaded."
NO_VIEW = (
    "The page sent no map view. Name the place's region instead "
    "(catalog_find_region)."
)


class Condition(BaseModel):
    key: str = Field(
        min_length=1,
        max_length=255,
        description=(
            "OSM: a tag key (amenity, shop, leisure). Overture: one of the "
            "type's attributes (places: category, basic_category, brand)."
        ),
    )
    values: list[str] = Field(
        default_factory=list,
        max_length=50,
        description="Any of these values; none: the key is set.",
    )
    operator: Literal["is", "is_not", "is_set", "is_not_set"] = Field(
        default="is",
        description="is: one of the values; is_not: none of them; is_set, is_not_set: the key is there or not.",
    )


class Where(BaseModel):
    region: str | None = Field(
        default=None,
        pattern=NUTS_ID_PATTERN,
        description="The place's nuts_id from catalog_find_region.",
    )
    view: bool = Field(
        default=False, description="The map's current view instead of a region."
    )

    @model_validator(mode="after")
    def _one(self) -> "Where":
        if (self.region is None) == (not self.view):
            raise ValueError("give either region or view true")
        return self


class FetchFeaturesInput(Where):
    source: Literal["osm", "overture"] = Field(
        description="osm: OpenStreetMap; overture: Overture Maps."
    )
    kind: str = Field(
        description=(
            "OSM: points, lines or multipolygons. Overture: places, buildings, "
            "land_use, water_areas, waterways or another Overture type."
        )
    )
    conditions: list[Condition] = Field(
        default_factory=list,
        max_length=10,
        description="What to keep; none: every feature of the kind.",
    )
    match: Literal["all", "any"] = Field(
        default="all", description="Every condition holds (all) or one (any)."
    )
    name: str = Field(
        min_length=1,
        max_length=100,
        description="The new layer's name, in the user's language.",
    )

    @model_validator(mode="after")
    def _kind_of_source(self) -> "FetchFeaturesInput":
        kinds = OSM_KINDS if self.source == "osm" else tuple(OVERTURE_TYPES)
        if self.kind not in kinds:
            raise ValueError(f"kind for {self.source} is one of {', '.join(kinds)}")
        if self.source == "overture":
            fields = OVERTURE_FIELDS.get(OVERTURE_TYPES[self.kind][0], {})
            if unknown := [c.key for c in self.conditions if c.key not in fields]:
                raise ValueError(
                    f"{self.kind} has no attribute {', '.join(unknown)}; "
                    f"it has {', '.join(fields) or 'none to filter by'}"
                )
        return self


class FetchPtNetworkInput(Where):
    modes: list[PtMode] | None = Field(
        default=None, description="The modes whose lines are kept; none: all."
    )
    exclude_long_distance: bool = Field(
        default=False, description="Leave out long-distance trains."
    )
    name: str = Field(
        min_length=1,
        max_length=100,
        description="The bundle's name, in the user's language.",
    )


class FetchConfirm(BaseModel):
    """A fetch that waits for the user's pick in a card."""

    #: The value of the card option that lets the call load.
    value: str
    #: What is loaded, from where and how many features.
    facts: str


class LoadedLayer(BaseModel):
    layer_project_id: int
    name: str


class Fetched(BaseModel):
    #: "loaded" (the result is in the project), "running" (still running when
    #: the call stopped waiting) or "ask" (nothing loaded, see confirm).
    status: Literal["loaded", "running", "ask"]
    confirm: FetchConfirm | None = None
    layer_project_id: int | None = None
    name: str | None = None
    features: int | None = None
    geometry: str | None = None
    job_id: str | None = None
    note: str | None = None
    #: The project and the layer it now holds, as the add tools name them: the
    #: dock reads the project's layers again for them.
    project_id: str | None = None
    layers: list[LoadedLayer] = []


def fetch_value(
    prefix: str, args: BaseModel, area: dict[str, Any] | None = None
) -> str:
    """The card value that allows exactly this load: what is loaded and where,
    whatever the layer is called (a model that renamed the layer after the
    pick asked the user a second time, 09.12.2026). ``area``: the map view's
    box, for a load of the view, so a pick allows the view it was asked for
    and not one the map was moved to since."""
    what = args.model_dump(mode="json", exclude={"name"})
    if area is not None:
        what["area"] = area
    digest = hashlib.sha256(json.dumps(what, sort_keys=True).encode()).hexdigest()[:16]
    return f"{prefix}{digest}"


async def _area(env: ToolEnv, where: Where) -> tuple[dict[str, Any], str]:
    """The area as GeoJSON and in words."""
    if where.region is not None:
        region = await read_region(env, where.region)
        return region.geometry, region.name
    viewport = env.page.viewport if isinstance(env.page, ProjectMapContext) else None
    if viewport is None or viewport.bbox is None:
        raise InputInvalid(NO_VIEW)
    west, south, east, north = viewport.bbox
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    return {"type": "Polygon", "coordinates": [ring]}, "the map's current view"


def _filters(args: FetchFeaturesInput) -> list[dict[str, Any]]:
    return [c.model_dump() for c in args.conditions]


async def _size(
    env: ToolEnv, args: FetchFeaturesInput, area: dict[str, Any]
) -> int | None:
    """About how many features the fetch writes; None when it cannot be told."""
    inputs: dict[str, Any] = {
        "area": area,
        "source": args.source,
        "feature_type": args.kind,
        "size_only": True,
    }
    if args.conditions:
        inputs |= {"tag_filters": _filters(args), "match_mode": args.match}
    try:
        result = await env.call(
            "processes",
            "POST",
            "/processes/mirror-values/execution",
            json_body={"inputs": inputs},
        )
    except (ServiceError, ToolFailed):
        return None
    if not isinstance(result, dict):
        return None
    if result.get("too_large") and not args.conditions:
        raise ToolFailed(
            "The area holds far more features than one fetch takes. Name what "
            "to load with conditions, or take a smaller area."
        )
    count = result.get("matches") if args.conditions else result.get("estimate")
    return count if isinstance(count, int) and not isinstance(count, bool) else None


async def _folder(env: ToolEnv, project_id: Any) -> str:
    project = await env.call("core", "GET", f"/api/v2/project/{project_id}")
    folder_id = project.get("folder_id") if isinstance(project, dict) else None
    if not folder_id:
        raise ToolFailed(NO_FOLDER)
    return str(folder_id)


async def _cancel(env: ToolEnv, job_id: str) -> None:
    try:
        async with asyncio.timeout(10):
            await env.call("processes", "DELETE", f"/jobs/{job_id}")
    except Exception:
        logger.warning("Cancelling fetch %s failed", job_id)


async def _start(env: ToolEnv, process: str, inputs: dict[str, Any]) -> str:
    started = await env.call(
        "processes",
        "POST",
        f"/processes/{process}/execution",
        json_body={"inputs": inputs},
        headers={"Accept-Language": env.locale},
    )
    job_id = started.get("jobID") if isinstance(started, dict) else None
    if not job_id:
        raise ToolFailed("The job did not start; nothing was loaded.")
    return str(job_id)


async def _wait(env: ToolEnv, job_id: str) -> dict[str, Any] | None:
    """The job's result once it succeeded; None while it still runs when the
    wait ends. Raises ``ToolFailed`` when it failed. A stopped answer stops
    its job."""
    if env.clock is not None:
        env.clock.extend()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + FETCH_WAIT_SECONDS
    try:
        while True:
            try:
                job = await env.call("processes", "GET", f"/jobs/{job_id}")
            except ToolFailed as exc:
                # The job runs whatever this read says: a retry would load twice.
                if not service_failed(exc):
                    return None
                job = None
            status = job.get("status") if isinstance(job, dict) else None
            if status == "successful":
                result = job.get("result") if isinstance(job, dict) else None
                if not isinstance(result, dict):
                    try:
                        answer = await env.call(
                            "processes", "GET", f"/jobs/{job_id}/results"
                        )
                    except ToolFailed:
                        answer = None
                    result = answer.get("result") if isinstance(answer, dict) else None
                return result if isinstance(result, dict) else {}
            if status in ("failed", "dismissed"):
                message = str((job or {}).get("message") or "no reason given")[:300]
                raise ToolFailed(f"Loading failed ({message}); nothing was loaded.")
            if loop.time() + POLL_SECONDS > deadline:
                return None
            await asyncio.sleep(POLL_SECONDS)
    except asyncio.CancelledError:
        if not env.stopping():
            await asyncio.shield(asyncio.ensure_future(_cancel(env, job_id)))
        raise


def _ask(env: ToolEnv, value: str, facts: str) -> Fetched:
    # A card may offer the value only as this tool asked for it (``asks.consent_problem``).
    env.confirm_values.add(value)
    return Fetched(
        status="ask", confirm=FetchConfirm(value=value, facts=facts), note=ASK_NOTE
    )


async def _fetch_features(env: ToolEnv, args: FetchFeaturesInput) -> Fetched:
    project_id = open_project(env)
    area, place = await _area(env, args)
    value = fetch_value(FETCH_PREFIX, args, area if args.view else None)
    if not consented(env.asks, value):
        size = await _size(env, args, area)
        if size is not None and size > MAX_FETCH_FEATURES:
            raise ToolFailed(
                f"About {size:,} features match, more than one fetch takes "
                f"({MAX_FETCH_FEATURES:,}). Narrow the conditions or the area."
            )
        source = "OpenStreetMap" if args.source == "osm" else "Overture"
        what = ", ".join(
            f"{c.key} {c.operator} {'/'.join(c.values)}".strip()
            for c in args.conditions
        )
        facts = (
            f"{args.kind} from {source}{f' where {what}' if what else ''}, in {place}, "
            f"as the layer {args.name!r}"
            + (f": about {size:,} features." if size is not None else ".")
        )
        return _ask(env, value, facts)
    inputs = {
        "project_id": str(project_id),
        "folder_id": await _folder(env, project_id),
        "result_layer_name": args.name.strip(),
        "source": args.source,
        "feature_type": args.kind if args.source == "osm" else "points",
        "overture_type": args.kind if args.source == "overture" else "places",
        "area": area,
        "match_mode": args.match,
        "tag_filters": _filters(args),
    }
    job_id = await _start(env, "fetch_data", inputs)
    result = await _wait(env, job_id)
    if result is None:
        return Fetched(status="running", job_id=job_id, note=RUNNING_NOTE)
    link = result.get("layer_project_id")
    count = result.get("feature_count")
    name = str(result.get("name") or args.name)
    link = link if isinstance(link, int) else None
    return Fetched(
        status="loaded",
        layer_project_id=link,
        name=name,
        features=count if isinstance(count, int) else None,
        geometry=str(result.get("geometry_type") or "") or None,
        job_id=job_id,
        project_id=str(project_id),
        layers=[LoadedLayer(layer_project_id=link, name=name)]
        if link is not None
        else [],
    )


async def _fetch_pt_network(env: ToolEnv, args: FetchPtNetworkInput) -> Fetched:
    project_id = open_project(env)
    area, place = await _area(env, args)
    value = fetch_value(PT_PREFIX, args, area if args.view else None)
    if not consented(env.asks, value):
        modes = ", ".join(args.modes) if args.modes else "all modes"
        facts = (
            f"GOAT's public transport network in {place} ({modes}"
            f"{', without long-distance trains' if args.exclude_long_distance else ''}) "
            f"as the GTFS bundle {args.name!r}, for routing in this area."
        )
        return _ask(env, value, facts)
    inputs: dict[str, Any] = {
        "project_id": str(project_id),
        "folder_id": await _folder(env, project_id),
        "result_bundle_name": args.name.strip(),
        "area": area,
    }
    if args.modes:
        inputs["pt_modes"] = list(args.modes)
    if args.exclude_long_distance:
        inputs["exclude_long_distance"] = True
    job_id = await _start(env, "fetch_pt_network", inputs)
    result = await _wait(env, job_id)
    if result is None:
        return Fetched(status="running", job_id=job_id, note=RUNNING_NOTE)
    return Fetched(
        status="loaded", name=str(result.get("name") or args.name), job_id=job_id
    )


FETCH_FEATURES: ToolSpec[FetchFeaturesInput, Fetched] = ToolSpec(
    name="project.fetch_features",
    description=(
        "Load OpenStreetMap or Overture features of one kind for a region or "
        "the map view into the open project as a new layer, filtered by tags or "
        "attributes. Asks for the user's pick in a card first (confirm)."
    ),
    input_model=FetchFeaturesInput,
    output_model=Fetched,
    run=_fetch_features,
    surfaces=frozenset({"project.map", "project.workflows"}),
    risk="write",
    scope="goat:write",
)

FETCH_PT_NETWORK: ToolSpec[FetchPtNetworkInput, Fetched] = ToolSpec(
    name="project.fetch_pt_network",
    description=(
        "Cut GOAT's public transport network to a region or the map view as a "
        "GTFS bundle in the project's folder, for routing there. Asks for the "
        "user's pick in a card first (confirm)."
    ),
    input_model=FetchPtNetworkInput,
    output_model=Fetched,
    run=_fetch_pt_network,
    surfaces=frozenset({"project.map", "project.workflows"}),
    risk="write",
    scope="goat:write",
)

FETCH_TOOLS = (FETCH_FEATURES, FETCH_PT_NETWORK)
