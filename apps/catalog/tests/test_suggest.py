"""`GET /stac/suggest`: the term probe the assistant's catalog_suggest_terms
tool calls (was the MCP tool `suggest_terms`)."""

from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from catalog.app import create_app
from catalog.config import CatalogSettings

from .fixtures.gen_catalog import Row, write_catalog


def test_suggest_finds_a_word_by_its_stem(client: TestClient) -> None:
    response = client.get("/stac/suggest", params={"prefix": "radver"})
    assert response.status_code == 200
    body = response.json()
    assert body["prefix"] == "radver"
    assert body["matches"], "the fixture has Radverkehrsnetz titles"
    assert any("Radverkehrsnetz" in match["title"] for match in body["matches"])
    assert all(set(match) == {"title", "id"} for match in body["matches"])


def test_suggest_anchors_at_word_boundaries(client: TestClient) -> None:
    """'erkehrsnetz' must not match 'Radverkehrsnetz' mid-word: a term probe
    that reported a hit for any infix would claim a word exists when it does not."""
    response = client.get("/stac/suggest", params={"prefix": "erkehrsnetz"})
    assert response.json()["matches"] == []


def test_suggest_blank_prefix_is_empty_not_everything(client: TestClient) -> None:
    response = client.get("/stac/suggest", params={"prefix": "   "})
    assert response.json() == {"prefix": "   ", "matches": []}


def test_suggest_limit_is_clamped(client: TestClient) -> None:
    assert (
        len(
            client.get("/stac/suggest", params={"prefix": "r", "limit": 1}).json()[
                "matches"
            ]
        )
        == 1
    )
    many = client.get("/stac/suggest", params={"prefix": "r", "limit": 1000}).json()[
        "matches"
    ]
    assert 1 <= len(many) <= 50
    assert (
        client.get("/stac/suggest", params={"prefix": "r", "limit": 0}).status_code
        == 200
    )


def test_suggest_treats_the_prefix_as_text(client: TestClient) -> None:
    response = client.get("/stac/suggest", params={"prefix": "rad(.*"})
    assert response.status_code == 200
    assert response.json()["matches"] == []


def test_suggest_rejects_a_huge_prefix(client: TestClient) -> None:
    assert client.get("/stac/suggest", params={"prefix": "x" * 101}).status_code == 400


def _tied_row(i: int) -> Row:
    """One of twenty layers alike in everything suggest orders by: one layer
    per dataset, one harvest time. Their datasets sort opposite to their ids,
    so the file holds them in the reverse of id order."""
    when = datetime(2026, 1, 3, tzinfo=timezone.utc)
    return Row(
        id=f"zwirbel-{i:02d}",
        collection=f"zwirbel-set-{19 - i:02d}",
        type="feature",
        geom_type="polygon",
        title=f"Zwirbelkarte {i:02d}",
        description="",
        license="CC-BY-4.0",
        category="transportation",
        language="de",
        publisher="Landesamt 1",
        geometry_wkt="POLYGON((6 48, 6.5 48, 6.5 48.5, 6 48.5, 6 48))",
        geometry_geojson={
            "type": "Polygon",
            "coordinates": [[[6, 48], [6.5, 48], [6.5, 48.5], [6, 48.5], [6, 48]]],
        },
        item_datetime=when,
        created=when,
        updated=when,
        version="v1",
        parquet_url=None,
    )


def test_suggest_orders_ties_by_id(tmp_path: Path) -> None:
    """Matches alike in `member_count` and `updated` come back by id, so the
    list does not depend on how DuckDB reads the file."""
    write_catalog(tmp_path, extra_rows=[_tied_row(i) for i in range(20)])
    app = create_app(CatalogSettings(data_dir=tmp_path, auth=False))
    with TestClient(app) as client:
        matches = client.get(
            "/stac/suggest", params={"prefix": "zwirbel", "limit": 50}
        ).json()["matches"]
    assert [m["id"] for m in matches] == [f"zwirbel-{i:02d}" for i in range(20)]
