"""``project_fetch_features`` and ``project_fetch_pt_network``: data loaded from
GOAT's mirrors after the user's pick in a card, for a region or the map view."""

import json
import typing
from typing import Any
from uuid import UUID

import httpx
import pytest
from pydantic import ValidationError

from assistant.asks import AskHistory, AskUserInput, CardAnswer, QuestionAnswer
from assistant.context import parse_context
from assistant.login import StaticLogin
from assistant.tools.fetch import (
    FETCH_FEATURES,
    FETCH_PT_NETWORK,
    FetchFeaturesInput,
    PtMode,
    fetch_value,
)
from assistant.tools.runtime import ToolEnv, execute
from assistant.tools.testing import Recorder, fake_clients, tool_env

PROJECT = UUID(int=7)
FOLDER = "f0000000-0000-0000-0000-000000000001"
MANNHEIM = {
    "type": "Feature",
    "properties": {"nuts_name": "Mannheim, Stadtkreis"},
    "geometry": {
        "type": "Polygon",
        "coordinates": [
            [[8.4, 49.4], [8.6, 49.4], [8.6, 49.6], [8.4, 49.6], [8.4, 49.4]]
        ],
    },
}
PLAYGROUNDS = {
    "source": "osm",
    "kind": "points",
    "conditions": [{"key": "leisure", "values": ["playground"]}],
    "region": "DE126",
    "name": "Spielplätze (OSM)",
}
LOADED = {
    "layer_id": "5b1a0000-0000-0000-0000-000000000001",
    "layer_project_id": 88,
    "name": "Spielplätze (OSM)",
    "geometry_type": "point",
    "feature_count": 412,
}


class Services:
    def __init__(self, size: dict[str, Any] | None = None) -> None:
        self.core = Recorder(
            {
                ("GET", f"/api/v2/project/{PROJECT}"): {
                    "id": str(PROJECT),
                    "folder_id": FOLDER,
                }
            }
        )
        self.catalog = Recorder({("GET", "/stac/nuts/DE126/geometry"): MANNHEIM})
        states = [
            {"jobID": "job-1", "status": "running"},
            {"jobID": "job-1", "status": "successful", "result": LOADED},
        ]

        def status(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, json=states.pop(0) if len(states) > 1 else states[0]
            )

        self.processes = Recorder(
            {
                ("POST", "/processes/mirror-values/execution"): size
                or {"matches": 412, "estimate": 90_000, "too_large": False},
                ("POST", "/processes/fetch_data/execution"): httpx.Response(
                    201, json={"jobID": "job-1", "status": "accepted"}
                ),
                ("POST", "/processes/fetch_pt_network/execution"): httpx.Response(
                    201, json={"jobID": "job-1", "status": "accepted"}
                ),
                ("GET", "/jobs/job-1"): status,
            }
        )

    def env(self) -> ToolEnv:
        return tool_env(
            fake_clients(
                core=self.core, catalog=self.catalog, processes=self.processes
            ),
            login=StaticLogin("user-token"),
            page=parse_context(
                {
                    "surface": "project.map",
                    "project_id": str(PROJECT),
                    "viewport": {
                        "center": [8.47, 49.49],
                        "zoom": 13,
                        "bbox": [8.45, 49.47, 8.49, 49.51],
                    },
                }
            ),
        )

    def started(self, process: str) -> list[dict[str, Any]]:
        return [
            json.loads(r.content)["inputs"]
            for r in self.processes.requests
            if r.method == "POST" and r.url.path == f"/processes/{process}/execution"
        ]


def _picked(value: str) -> AskHistory:
    card = AskUserInput.model_validate(
        {
            "questions": [
                {
                    "question": "Load the playgrounds?",
                    "header": "Load",
                    "options": [
                        {"label": "Load", "value": value},
                        {"label": "Not now"},
                    ],
                }
            ]
        }
    )
    answer = CardAnswer(
        card_id="ask-f", answers=[QuestionAnswer(question=0, options=[0])]
    )
    return AskHistory(cards={"ask-f": card}, answers={"ask-f": answer})


async def test_a_fetch_asks_first_with_what_and_how_many() -> None:
    services = Services()
    env = services.env()
    result = await execute(FETCH_FEATURES, env, PLAYGROUNDS)
    assert result["status"] == "ask"
    value = result["confirm"]["value"]
    assert value == fetch_value(
        "fetch_data:", FetchFeaturesInput.model_validate(PLAYGROUNDS)
    )
    assert "Mannheim" in result["confirm"]["facts"]
    assert "412" in result["confirm"]["facts"]
    # A card may offer the value now; nothing was started.
    assert value in env.confirm_values
    assert services.started("fetch_data") == []
    [counted] = services.started("mirror-values")
    assert counted["size_only"] is True
    assert counted["tag_filters"] == [
        {"key": "leisure", "values": ["playground"], "operator": "is"}
    ]


async def test_after_the_pick_the_same_call_loads_the_layer() -> None:
    services = Services()
    env = services.env()
    value = fetch_value("fetch_data:", FetchFeaturesInput.model_validate(PLAYGROUNDS))
    env.asks = _picked(value)
    result = await execute(FETCH_FEATURES, env, PLAYGROUNDS)
    assert result["status"] == "loaded"
    assert (result["layer_project_id"], result["features"]) == (88, 412)
    # As the add tools: the dock reads the project's layers again.
    assert result["project_id"] == str(PROJECT)
    assert result["layers"] == [{"layer_project_id": 88, "name": "Spielplätze (OSM)"}]
    [inputs] = services.started("fetch_data")
    assert inputs["project_id"] == str(PROJECT) and inputs["folder_id"] == FOLDER
    assert inputs["area"] == MANNHEIM["geometry"]
    assert (inputs["source"], inputs["feature_type"]) == ("osm", "points")
    assert inputs["result_layer_name"] == "Spielplätze (OSM)"


async def test_a_pick_of_another_fetch_allows_none_of_this_one() -> None:
    services = Services()
    env = services.env()
    other = {**PLAYGROUNDS, "conditions": [{"key": "amenity", "values": ["school"]}]}
    env.asks = _picked(
        fetch_value("fetch_data:", FetchFeaturesInput.model_validate(other))
    )
    result = await execute(FETCH_FEATURES, env, PLAYGROUNDS)
    assert result["status"] == "ask"
    assert services.started("fetch_data") == []


async def test_a_fetch_of_far_too_many_features_is_refused() -> None:
    services = Services(size={"matches": 900_000, "too_large": True})
    with pytest.raises(Exception, match="Narrow"):
        await execute(FETCH_FEATURES, services.env(), PLAYGROUNDS)


async def test_the_map_view_is_an_area_too_and_the_pick_holds_for_that_view() -> None:
    services = Services()
    env = services.env()
    args = {**PLAYGROUNDS, "region": None, "view": True}
    asked = await execute(FETCH_FEATURES, env, args)
    env.asks = _picked(asked["confirm"]["value"])
    await execute(FETCH_FEATURES, env, args)
    [inputs] = services.started("fetch_data")
    assert inputs["area"]["coordinates"][0][0] == [8.45, 49.47]
    # The map moved after the pick: it allows the view it was asked for only.
    moved = Services()
    elsewhere = tool_env(
        fake_clients(core=moved.core, catalog=moved.catalog, processes=moved.processes),
        login=StaticLogin("user-token"),
        page=parse_context(
            {
                "surface": "project.map",
                "project_id": str(PROJECT),
                "viewport": {
                    "center": [8.6, 49.6],
                    "zoom": 13,
                    "bbox": [8.58, 49.58, 8.62, 49.62],
                },
            }
        ),
    )
    elsewhere.asks = _picked(asked["confirm"]["value"])
    again = await execute(FETCH_FEATURES, elsewhere, args)
    assert again["status"] == "ask" and moved.started("fetch_data") == []


def test_overture_takes_only_the_attributes_of_its_type() -> None:
    FetchFeaturesInput.model_validate(
        {
            "source": "overture",
            "kind": "places",
            "conditions": [{"key": "category", "values": ["supermarket"]}],
            "region": "DE126",
            "name": "Supermärkte (Overture)",
        }
    )
    with pytest.raises(ValidationError, match="has no attribute amenity"):
        FetchFeaturesInput.model_validate(
            {
                "source": "overture",
                "kind": "places",
                "conditions": [{"key": "amenity", "values": ["school"]}],
                "region": "DE126",
                "name": "Schulen",
            }
        )
    with pytest.raises(ValidationError, match="kind for osm"):
        FetchFeaturesInput.model_validate({**PLAYGROUNDS, "kind": "places"})
    with pytest.raises(ValidationError, match="either region or view"):
        FetchFeaturesInput.model_validate({**PLAYGROUNDS, "view": True})


async def test_the_pt_network_is_cut_after_the_pick() -> None:
    services = Services()
    env = services.env()
    args = {"region": "DE126", "modes": ["bus", "tram"], "name": "ÖV Mannheim"}
    first = await execute(FETCH_PT_NETWORK, env, args)
    assert first["status"] == "ask" and "bus, tram" in first["confirm"]["facts"]
    env.asks = _picked(first["confirm"]["value"])
    second = await execute(FETCH_PT_NETWORK, env, args)
    assert second["status"] == "loaded"
    [inputs] = services.started("fetch_pt_network")
    assert inputs["pt_modes"] == ["bus", "tram"]
    assert (
        inputs["result_bundle_name"] == "ÖV Mannheim" and inputs["folder_id"] == FOLDER
    )


def test_the_modes_are_goatlibs() -> None:
    from goatlib.analysis.schemas.catchment_area_v2 import PTMode

    assert set(typing.get_args(PtMode)) == {mode.value for mode in PTMode}


async def test_the_pick_allows_the_same_load_under_another_name() -> None:
    """Live, 09.12.2026: after the pick the model named the layer
    "Spielplätze Mannheim (OSM)" and the load asked a second time."""
    services = Services()
    env = services.env()
    env.asks = _picked(
        fetch_value("fetch_data:", FetchFeaturesInput.model_validate(PLAYGROUNDS))
    )
    renamed = {**PLAYGROUNDS, "name": "Spielplätze Mannheim (OSM)"}
    result = await execute(FETCH_FEATURES, env, renamed)
    assert result["status"] == "loaded"
    [inputs] = services.started("fetch_data")
    assert inputs["result_layer_name"] == "Spielplätze Mannheim (OSM)"
