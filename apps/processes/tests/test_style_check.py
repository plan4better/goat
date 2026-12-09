"""The style-check process: a GOAT Style document checked and computed against its layer."""

import contextlib
from typing import Any
from unittest.mock import MagicMock, patch

import duckdb
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from processes.main import app
from processes.routers.processes import (
    PUBLIC_ALLOWED_PROCESSES,
    SYNC_ANALYTICS_PROCESSES,
    _execute_analytics_sync,
)
from processes.services.access import analytics_references
from processes.services.analytics_registry import ANALYTICS_DEFINITIONS
from processes.services.analytics_service import AnalyticsService

LAYER = "3cdd1ea4-db25-414c-88ec-399ac841300c"
TABLE = "t_3cdd1ea4db25414c88ec399ac841300c"
QUANTILE_DOC = {
    "version": "1.0.0",
    "kind": "vector",
    "symbol": {"fill": {"color": "#cccccc"}},
    "classify": [
        {
            "id": "density",
            "field": "density",
            "method": "quantile",
            "count": 5,
            "palette": "colorbrewer:OrRd",
        }
    ],
}


def _fresh_connections() -> MagicMock:
    """A new in-memory connection per call, as production opens several."""
    manager = MagicMock()

    @contextlib.contextmanager
    def connection():
        con = duckdb.connect()
        try:
            yield con
        finally:
            con.close()

    manager.connection = connection
    return manager


@pytest.fixture
def catalog_layer(tmp_path, monkeypatch) -> AnalyticsService:
    """A promoted catalog layer of 100 districts, read through its parquet view."""
    monkeypatch.setenv("CATALOG_LAYERS_DIR", str(tmp_path))
    con = duckdb.connect()
    con.execute(
        "COPY (SELECT (i * 100)::DOUBLE AS density, "
        "CASE WHEN i % 3 = 0 THEN 'school' ELSE 'park' END AS kind "
        f"FROM range(100) r(i)) TO '{tmp_path / f'{TABLE}.parquet'}' (FORMAT PARQUET)"
    )
    con.close()
    with patch(
        "processes.services.analytics_service.ducklake_manager", _fresh_connections()
    ):
        yield AnalyticsService()


def check(
    service: AnalyticsService, document: dict[str, Any], **kw: Any
) -> dict[str, Any]:
    return service.style_check(
        collection=LAYER,
        document=document,
        geometry=kw.get("geometry", "polygon"),
        compute=kw.get("compute", True),
        stored=kw.get("stored", False),
        fingerprint=kw.get("fingerprint", "ducklake:3"),
    )


def test_style_check_computes_and_validates(catalog_layer) -> None:
    result = check(catalog_layer, QUANTILE_DOC)
    c = result["document"]["classify"][0]
    assert len(c["classes"]) == 5 and c["computed"]["data"] == "ducklake:3"
    assert c["computed"]["at"].endswith("Z")
    assert result["issues"] == [] and result["feature_count"] == 100
    assert result["fields"] == [
        {"name": "density", "type": "number"},
        {"name": "kind", "type": "string"},
    ]


def test_without_compute_the_document_comes_back_as_it_was(catalog_layer) -> None:
    result = check(catalog_layer, QUANTILE_DOC, compute=False)
    assert result["document"] == QUANTILE_DOC


def test_unknown_fields_are_reported(catalog_layer) -> None:
    doc = {
        **QUANTILE_DOC,
        "classify": [{**QUANTILE_DOC["classify"][0], "field": "gone"}],
    }
    result = check(catalog_layer, doc, fingerprint=None)
    assert "unknown_field" in {i["code"] for i in result["issues"]}
    stored = check(catalog_layer, doc, stored=True)
    assert {i["level"] for i in stored["issues"] if i["code"] == "unknown_field"} == {
        "damaged"
    }


def test_top_categories_are_computed(catalog_layer) -> None:
    doc = {
        **QUANTILE_DOC,
        "classify": [
            {
                **QUANTILE_DOC["classify"][0],
                "field": "kind",
                "method": "categories",
                "count": 2,
            }
        ],
    }
    result = check(catalog_layer, doc)
    assert [k["values"] for k in result["document"]["classify"][0]["classes"]] == [
        ["park"],
        ["school"],
    ]


def test_a_raster_document_is_validated_only() -> None:
    service = AnalyticsService()
    with patch.object(service, "_get_table_name") as table:
        result = service.style_check(
            collection=LAYER,
            document={
                "version": "1.0.0",
                "kind": "raster",
                "render": {"type": "image"},
            },
            geometry=None,
            compute=True,
            stored=False,
            fingerprint=None,
        )
    table.assert_not_called()
    assert result["issues"] == [] and result["fields"] == []


def test_the_dispatch_validates_its_inputs() -> None:
    with pytest.raises(Exception) as err:
        _execute_analytics_sync("style-check", {"collection": LAYER, "document": "x"})
    assert getattr(err.value, "status_code", None) in (400, 422)


def test_style_check_needs_a_token() -> None:
    client = TestClient(app)
    response = client.post(
        "/processes/style-check/execution",
        json={"inputs": {"collection": LAYER, "document": QUANTILE_DOC}},
    )
    assert response.status_code == 401
    # The sync gate's answer, not the generic one every unknown process gets.
    assert response.json()["detail"]["title"] == "Authentication required"


def test_style_check_is_registered_hidden_and_reads_its_layer() -> None:
    assert ANALYTICS_DEFINITIONS["style-check"]["hidden"] is True
    assert "style-check" in SYNC_ANALYTICS_PROCESSES
    assert "style-check" not in PUBLIC_ALLOWED_PROCESSES
    refs = analytics_references("style-check", {"collection": LAYER, "document": {}})
    assert refs.entries == [{"kind": "layer", "id": LAYER, "action": "read"}]


def test_a_malformed_document_comes_back_as_issues(catalog_layer) -> None:
    doc = {**QUANTILE_DOC, "classify": [{**QUANTILE_DOC["classify"][0], "palette": 5}]}
    result = check(catalog_layer, doc)
    assert "invalid_value" in {i["code"] for i in result["issues"]}
    assert "classes" not in result["document"]["classify"][0]


def test_the_deployment_supports_rasters_and_h3(catalog_layer) -> None:
    h3 = check(
        catalog_layer,
        {"version": "1.0.0", "kind": "vector", "render": {"type": "h3"}},
        geometry="point",
    )
    assert "not_supported_yet" not in {i["code"] for i in h3["issues"]}
    service = AnalyticsService()
    result = service.style_check(
        collection=LAYER,
        document={
            "version": "1.0.0",
            "kind": "raster",
            "render": {"type": "continuous", "band": NDVI, "palette": "goat:elevation"},
        },
        geometry=None,
        compute=False,
        stored=False,
        fingerprint=None,
    )
    assert "not_supported_yet" not in {i["code"] for i in result["issues"]}


NDVI = {"name": "NDVI", "expression": "(b4 - b1) / (b4 + b1)"}


class FakeRaster:
    """A raster file as goatlib.raster reads it: one band of 100 to 400, or unreachable."""

    def __init__(
        self, url: str, private_hosts: object = (), *, fail: bool = False
    ) -> None:
        self.url, self.fail = url, fail

    def __enter__(self) -> "FakeRaster":
        if self.fail:
            from goatlib.raster.source import RasterUnavailableError

            raise RasterUnavailableError("timed out")
        return self

    def __exit__(self, *args: object) -> None:
        pass

    def info(self) -> Any:
        from goatlib.raster.source import RasterInfo

        return RasterInfo(
            512,
            512,
            (0, 0, 1, 1),
            1,
            "float32",
            -9999,
            (32,),
            None,
            (1.0,),
            (0.0,),
            ("Band 1",),
        )

    def statistics(self) -> list[Any]:
        from goatlib.raster.source import BandStats

        return [
            BandStats(
                1, 100.0, 400.0, 250.0, 80.0, 106.0, 394.0, ([1], [100.0, 400.0]), None
            )
        ]

    def sample(self, formula: Any) -> Any:
        import numpy as np

        return np.linspace(100, 400, 1001)


def raster_check(
    document: dict[str, Any],
    *,
    fail: bool = False,
    url: str | None = "https://cdn.example/dem.tif",
) -> dict[str, Any]:
    from processes.services.access import RasterFile

    service = AnalyticsService()
    with patch(
        "processes.services.analytics_service.RasterSource",
        lambda u, hosts=(), stored_file=None: FakeRaster(u, hosts, fail=fail),
    ):
        return service.style_check(
            collection=LAYER,
            document=document,
            geometry=None,
            compute=True,
            stored=False,
            fingerprint="url:abc",
            raster_file=RasterFile(external_url=url) if url else None,
        )


def test_the_check_of_a_raster_file_computes_its_domain_and_classes() -> None:
    doc = {
        "version": "1.0.0",
        "kind": "raster",
        "render": {
            "type": "continuous",
            "palette": "goat:elevation",
            "classify": {"method": "quantile", "count": 4},
        },
    }
    result = raster_check(doc)
    render = result["document"]["render"]
    assert (
        render["computed"]["domain"] == [100.0, 400.0]
        and render["computed"]["data"] == "url:abc"
    )
    assert len(render["classify"]["classes"]) == 4
    assert result["issues"] == []


def test_a_rasters_unknown_band_is_still_unknown_band() -> None:
    doc = {
        "version": "1.0.0",
        "kind": "raster",
        "render": {"type": "continuous", "band": 3, "domain": [0, 1]},
    }
    assert "unknown_band" in {i["code"] for i in raster_check(doc)["issues"]}


def test_an_unreachable_raster_file_answers_503_so_core_keeps_the_style_stale() -> None:
    doc = {
        "version": "1.0.0",
        "kind": "raster",
        "render": {"type": "continuous", "palette": "goat:elevation"},
    }
    with pytest.raises(HTTPException) as err:
        raster_check(doc, fail=True)
    assert err.value.status_code == 503


def test_a_raster_file_is_read_from_the_layer_row_never_from_the_request() -> None:
    with pytest.raises(Exception) as err:
        _execute_analytics_sync(
            "style-check",
            {
                "collection": LAYER,
                "document": {"version": "1.0.0", "kind": "raster"},
                "raster_url": "http://10.0.0.1/x.tif",
            },
        )
    assert getattr(err.value, "status_code", None) in (400, 422)


def test_the_route_hands_the_layer_rows_raster_address_to_the_check() -> None:
    seen: dict[str, Any] = {}

    def fake_check(**kw: Any) -> dict[str, Any]:
        seen.update(kw)
        return {
            "document": kw["document"],
            "issues": [],
            "feature_count": None,
            "fields": [],
        }

    from processes.services.access import RasterFile

    raster = RasterFile(external_url="https://cdn.example/dem.tif")
    with patch("processes.routers.processes.analytics_service.style_check", fake_check):
        _execute_analytics_sync(
            "style-check",
            {"collection": LAYER, "document": {"version": "1.0.0", "kind": "raster"}},
            None,
            raster_file=raster,
        )
    assert seen["raster_file"] == raster


async def test_the_raster_address_comes_from_a_raster_file_layer_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from processes.services import access

    class Pool:
        async def fetchrow(self, sql: str, layer_id: str) -> dict | None:
            assert "type = 'raster'" in sql and "data_type = 'cog'" in sql
            if layer_id != LAYER:
                return None
            return {"url": "https://cdn.example/dem.tif", "catalog": False}

    async def pool() -> Pool:
        return Pool()

    monkeypatch.setattr(access, "get_pool", pool)
    assert await access.raster_file(LAYER) == access.RasterFile(
        external_url="https://cdn.example/dem.tif"
    )
    assert await access.raster_file("8b3b4b8e-0000-4000-8000-000000000000") is None
    assert await access.raster_file("not-a-uuid") is None


async def test_a_catalog_raster_is_read_from_its_copy(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """The catalog bucket is private: a promoted raster is read from the copy
    the materialize job wrote, found by the layer's id, not by its url."""
    from processes.services import access

    monkeypatch.setenv("CATALOG_LAYERS_DIR", str(tmp_path))

    class Pool:
        async def fetchrow(self, sql: str, layer_id: str) -> dict | None:
            assert "catalog_external_uid" in sql
            return {"url": None, "catalog": True}

    async def pool() -> Pool:
        return Pool()

    monkeypatch.setattr(access, "get_pool", pool)
    assert await access.raster_file(LAYER) == access.RasterFile(
        stored_file=tmp_path / f"t_{LAYER.replace('-', '')}.tif"
    )


def test_the_check_opens_a_catalog_rasters_copy_as_a_file(tmp_path) -> None:
    from processes.services.access import RasterFile

    opened: list[tuple[Any, ...]] = []

    def source(url: str | None, hosts: object = (), **kwargs: Any) -> FakeRaster:
        opened.append((url, kwargs))
        return FakeRaster(url, hosts)

    copy = tmp_path / "t_x.tif"
    with patch("processes.services.analytics_service.RasterSource", source):
        AnalyticsService().style_check(
            collection=LAYER,
            document={
                "version": "1.0.0",
                "kind": "raster",
                "render": {"type": "image"},
            },
            geometry=None,
            compute=True,
            stored=False,
            fingerprint="catalog:1",
            raster_file=RasterFile(stored_file=copy),
        )
    assert opened == [(None, {"stored_file": copy})]


def _document_of(size: int) -> dict[str, Any]:
    """A document of exactly `size` bytes of compact UTF-8 JSON."""
    from goatlib.style.map_rows import json_bytes

    doc: dict[str, Any] = {"version": "1.0.0", "kind": "vector", "name": ""}
    doc["name"] = "x" * (size - json_bytes(doc))
    assert json_bytes(doc) == size
    return doc


def _post_signed_in(
    document: dict[str, Any], query: str = ""
) -> tuple[Any, list, list]:
    """The route's answer for a signed-in caller, the access checks it asked for
    and the checks it ran."""
    from processes.deps.auth import get_optional_user_id
    from processes.routers import processes as router

    allowed: list[Any] = []
    checked: list[Any] = []

    async def ensure_allowed(*args: Any) -> None:
        allowed.append(args)

    def style_check(**kw: Any) -> dict[str, Any]:
        checked.append(kw)
        return {
            "document": kw["document"],
            "issues": [],
            "feature_count": None,
            "fields": [],
        }

    app.dependency_overrides[get_optional_user_id] = lambda: LAYER
    try:
        with (
            patch.object(router, "ensure_allowed", ensure_allowed),
            patch.object(router.analytics_service, "style_check", style_check),
        ):
            response = TestClient(app).post(
                f"/processes/style-check/execution{query}",
                json={"inputs": {"collection": LAYER, "document": document}},
            )
    finally:
        app.dependency_overrides.pop(get_optional_user_id, None)
    return response, allowed, checked


def test_a_document_over_the_size_limit_is_refused_before_any_work() -> None:
    from goatlib.style.map_rows import MAX_DOCUMENT_BYTES

    response, allowed, checked = _post_signed_in(_document_of(MAX_DOCUMENT_BYTES + 1))
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail["title"] == "Invalid parameter"
    assert "document" in detail["detail"]
    assert allowed == [] and checked == []


def test_a_document_at_the_size_limit_is_checked() -> None:
    from goatlib.style.map_rows import MAX_DOCUMENT_BYTES

    response, allowed, checked = _post_signed_in(_document_of(MAX_DOCUMENT_BYTES))
    assert response.status_code == 200, response.text
    assert len(allowed) == 1 and len(checked) == 1


def test_a_document_over_the_size_limit_without_a_token_is_still_401() -> None:
    from goatlib.style.map_rows import MAX_DOCUMENT_BYTES

    response = TestClient(app).post(
        "/processes/style-check/execution",
        json={
            "inputs": {
                "collection": LAYER,
                "document": _document_of(MAX_DOCUMENT_BYTES + 1),
            }
        },
    )
    assert response.status_code == 401


def test_issues_carry_params_only_for_a_caller_that_asks(catalog_layer) -> None:
    """A core that does not know `params` reads every issue with a strict model:
    it gets them without, as before; one that asks gets them."""
    doc = {**QUANTILE_DOC, "classify": [{**QUANTILE_DOC["classify"][0], "count": 8}]}
    plain = check(catalog_layer, doc)
    assert "too_many_classes" in {i["code"] for i in plain["issues"]}
    assert all("params" not in i for i in plain["issues"])
    asked = catalog_layer.style_check(
        collection=LAYER,
        document=doc,
        geometry="polygon",
        fingerprint="ducklake:3",
        issue_params=True,
    )
    [many] = [i for i in asked["issues"] if i["code"] == "too_many_classes"]
    assert many["params"] == {"classes": 8, "limit": 7}


def test_the_route_asks_for_params_with_a_query_parameter() -> None:
    response, _, checked = _post_signed_in(QUANTILE_DOC, "?issue_params=true")
    assert response.status_code == 200, response.text
    assert checked[0]["issue_params"] is True
    response, _, checked = _post_signed_in(QUANTILE_DOC)
    assert response.status_code == 200, response.text
    assert checked[0]["issue_params"] is False


def test_a_query_parameter_the_route_does_not_know_is_ignored() -> None:
    """Why the ask is a query parameter: a processes from before it answers as
    usual instead of refusing (the inputs model forbids unknown inputs)."""
    response, _, checked = _post_signed_in(QUANTILE_DOC, "?a_later_ask=true")
    assert response.status_code == 200, response.text
    assert len(checked) == 1


@pytest.fixture
def tied_layer(tmp_path, monkeypatch) -> tuple[AnalyticsService, str]:
    """A catalog layer whose `density` holds four values, one of them in most
    rows: quantile breaks fall together on it."""
    monkeypatch.setenv("CATALOG_LAYERS_DIR", str(tmp_path))
    path = tmp_path / f"{TABLE}.parquet"
    con = duckdb.connect()
    con.execute(
        "COPY (SELECT (CASE WHEN i < 20 THEN 0 WHEN i < 25 THEN 1 "
        "WHEN i < 27 THEN 2 ELSE 5 END)::DOUBLE AS density "
        f"FROM range(28) r(i)) TO '{path}' (FORMAT PARQUET)"
    )
    con.close()
    with patch(
        "processes.services.analytics_service.ducklake_manager", _fresh_connections()
    ):
        yield AnalyticsService(), f"read_parquet('{path}')"


def test_a_fitted_tool_default_is_computed_again_unchanged(tied_layer) -> None:
    """A tool's default fitted to its result (goatlib's `fit_classes`) keeps its
    classes when the style check computes it for a new data stamp, on a field
    whose tied values make the quantile breaks fall together."""
    from goatlib.style.compute import same_ignoring_stamps
    from goatlib.style.data import compute_into
    from goatlib.tools import style as tool_style

    service, relation = tied_layer
    con = duckdb.connect()
    intent = tool_style.classified("density", "colorbrewer:OrRd", "polygon")
    stored, _ = compute_into(
        con,
        relation,
        tool_style.fit_classes(con, relation, intent),
        geometry="polygon",
        fingerprint="temp",
    )
    con.close()
    [c] = stored["classify"]
    # Four values: the wish (7) makes 3 classes, one of them empty; a count of 4
    # makes 2 holding the same features, and is stored.
    assert (c["count"], len(c["classes"])) == (4, 2)

    result = service.style_check(
        collection=LAYER,
        document=stored,
        geometry="polygon",
        fingerprint="ducklake:3",
        issue_params=True,
    )
    assert same_ignoring_stamps(result["document"], stored)
    assert result["document"]["classify"][0]["computed"]["data"] == "ducklake:3"


FILTER = {"op": ">=", "args": [{"property": "density"}, 5000]}
OTHER_FILTER = {"op": "<", "args": [{"property": "density"}, 5000]}


def test_classes_are_computed_over_the_features_the_saved_filter_keeps(
    catalog_layer,
) -> None:
    from goatlib.style.filter_scope import filter_fingerprint

    result = catalog_layer.style_check(
        collection=LAYER,
        document=QUANTILE_DOC,
        geometry="polygon",
        compute=True,
        stored=False,
        fingerprint="ducklake:3",
        filter_cql=FILTER,
    )
    computed = result["document"]["classify"][0]["computed"]
    assert computed["domain"] == [5000, 9900]
    assert (computed["scope"], computed["filter"]) == (
        "filter",
        filter_fingerprint(FILTER),
    )
    assert result["feature_count"] == 100
    assert "filter_changed" not in {i["code"] for i in result["issues"]}


def test_without_a_filter_the_classes_cover_the_whole_dataset(catalog_layer) -> None:
    result = check(catalog_layer, QUANTILE_DOC)
    computed = result["document"]["classify"][0]["computed"]
    assert computed["domain"] == [0, 9900]
    assert computed["scope"] == "dataset"


def test_a_changed_filter_gives_an_info_and_leaves_the_style(catalog_layer) -> None:
    first = catalog_layer.style_check(
        collection=LAYER,
        document=QUANTILE_DOC,
        geometry="polygon",
        compute=True,
        stored=False,
        fingerprint="ducklake:3",
        filter_cql=FILTER,
    )["document"]
    again = catalog_layer.style_check(
        collection=LAYER,
        document=first,
        geometry="polygon",
        compute=False,
        stored=True,
        fingerprint="ducklake:3",
        filter_cql=OTHER_FILTER,
    )
    assert again["document"] == first
    [info] = [i for i in again["issues"] if i["code"] == "filter_changed"]
    assert info["level"] == "info" and info["path"] == "/classify/density"


def test_the_input_takes_a_filter() -> None:
    from processes.services.analytics_registry import StyleCheckProcessInput

    parsed = StyleCheckProcessInput.model_validate(
        {"collection": LAYER, "document": {}, "filter": FILTER}
    )
    assert parsed.filter == FILTER


def _locked_connections(spatial: bool = False) -> MagicMock:
    """One non-reentrant lock for every connection, as the DuckLake manager has
    (goatlib `BaseDuckLakeManager`): a second `connection()` taken while one is
    open waits for ever. The tests above give every call a connection of its
    own and would never notice."""
    import threading

    lock = threading.Lock()
    manager = MagicMock()

    @contextlib.contextmanager
    def connection():
        if not lock.acquire(timeout=5):
            raise AssertionError("connection() taken again while one is open")
        con = duckdb.connect()
        if spatial:
            con.execute("LOAD spatial")
        try:
            yield con
        finally:
            con.close()
            lock.release()

    manager.connection = connection
    return manager


@pytest.fixture
def locked_layer(tmp_path, monkeypatch) -> AnalyticsService:
    """Points with an `amount`, behind a manager with one shared lock."""
    monkeypatch.setenv("CATALOG_LAYERS_DIR", str(tmp_path))
    con = duckdb.connect()
    con.execute("LOAD spatial")
    con.execute(
        "COPY (SELECT ST_Point(11 + i * 0.01, 48) AS geom, (i * 100)::DOUBLE AS "
        "density FROM range(100) r(i)) "
        f"TO '{tmp_path / f'{TABLE}.parquet'}' (FORMAT PARQUET)"
    )
    con.close()
    with patch(
        "processes.services.analytics_service.ducklake_manager",
        _locked_connections(spatial=True),
    ):
        yield AnalyticsService()


def _filtered_check(
    service: AnalyticsService, document: dict[str, Any], filter_cql: Any
) -> dict[str, Any]:
    return service.style_check(
        collection=LAYER,
        document=document,
        geometry="point",
        compute=True,
        stored=False,
        fingerprint="ducklake:3",
        filter_cql=filter_cql,
    )


def test_a_check_with_a_saved_filter_does_not_wait_for_its_own_connection(
    locked_layer,
) -> None:
    result = _filtered_check(locked_layer, QUANTILE_DOC, FILTER)
    assert result["document"]["classify"][0]["computed"]["domain"] == [5000, 9900]


def test_a_saved_filter_the_layer_cannot_read_does_not_fail_the_check(
    locked_layer,
) -> None:
    broken = {"op": ">=", "args": [{"property": "removed"}, 1]}
    result = _filtered_check(locked_layer, QUANTILE_DOC, broken)
    computed = result["document"]["classify"][0]["computed"]
    assert computed["domain"] == [0, 9900]
    assert (computed["scope"], computed["filter"]) == ("dataset", "none")
    [info] = [i for i in result["issues"] if i["code"] == "filter_unreadable"]
    assert info["level"] == "info"
    assert "filter_changed" not in {i["code"] for i in result["issues"]}


H3_DOC = {
    "version": "1.0.0",
    "kind": "vector",
    "render": {
        "type": "h3",
        "resolution": 6,
        "value": {"op": "sum", "field": "density"},
        "classify": {"method": "quantile", "count": 3},
    },
}


def test_an_h3_style_on_a_filtered_layer_gets_its_cells_from_the_kept_rows(
    locked_layer,
) -> None:
    from goatlib.style.filter_scope import filter_fingerprint

    whole = _filtered_check(locked_layer, H3_DOC, None)["document"]["render"]
    kept = _filtered_check(locked_layer, H3_DOC, FILTER)
    computed = kept["document"]["render"]["computed"]
    cells = computed["resolutions"]["6"]
    assert cells["min"] is not None and cells["breaks"]
    assert cells["min"] > whole["computed"]["resolutions"]["6"]["min"]
    assert (computed["scope"], computed["filter"]) == (
        "filter",
        filter_fingerprint(FILTER),
    )
    assert "unknown_key" not in {i["code"] for i in kept["issues"]}


def test_a_style_computed_before_filters_were_recorded_keeps_its_scope(
    locked_layer,
) -> None:
    legacy = _filtered_check(locked_layer, QUANTILE_DOC, None)["document"]
    del legacy["classify"][0]["computed"]["filter"]
    again = _filtered_check(locked_layer, legacy, FILTER)
    computed = again["document"]["classify"][0]["computed"]
    assert computed["domain"] == [0, 9900]
    assert computed["scope"] == "dataset" and "filter" not in computed
    assert "filter_changed" not in {i["code"] for i in again["issues"]}


def test_a_new_style_and_one_that_carries_the_key_use_the_filter(
    locked_layer,
) -> None:
    from goatlib.style.filter_scope import filter_fingerprint

    first = _filtered_check(locked_layer, QUANTILE_DOC, FILTER)["document"]
    assert first["classify"][0]["computed"]["domain"] == [5000, 9900]
    # The key is there now: a recompute (new data stamp) is over the filter again.
    again = locked_layer.style_check(
        collection=LAYER,
        document=first,
        geometry="point",
        fingerprint="ducklake:4",
        filter_cql=FILTER,
    )["document"]["classify"][0]["computed"]
    assert again["domain"] == [5000, 9900]
    assert again["filter"] == filter_fingerprint(FILTER)
