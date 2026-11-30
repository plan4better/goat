"""The Join tool's spatial joins on features whose geometry is empty or missing.

Such a feature matches nothing: in an inner join its row is left out, in a
left join a target row stays without a match, and a layer of only such
features gives the result a layer without rows gives. DuckDB's spatial join
crashes the process when one of its inputs holds rows but no shape, so a run
that crashes here ends the whole test session (exit code 139) rather than
failing one test. Attribute joins are not affected.
"""

from pathlib import Path

import duckdb
import pytest
from goatlib.analysis.data_management.join import JoinTool
from goatlib.analysis.schemas.base import FieldStatistic
from goatlib.analysis.schemas.data_management import (
    AttributeRelationship,
    JoinOperationType,
    JoinParams,
    JoinType,
    MultipleMatchingRecordsType,
    SpatialRelationshipType,
)
from goatlib.io.config import parquet_copy_options

#: Squares about 70 m wide and 7 m apart in a row, in degrees, so that
#: within_distance measures in metres.
TARGETS = 20
SQUARE = "ST_MakeEnvelope(11 + i * 0.001, 48, 11 + i * 0.001 + 0.0009, 48.0009)"
#: Rows of the shapeless layers: fewer than the targets, so that a shapeless
#: layer is the smaller input of the spatial join.
ROWS = "(VALUES (0, 1.0), (1, 2.0), (2, 3.0)) t(jid, value)"

SHAPELESS = {
    "empty polygons": "ST_GeomFromText('POLYGON EMPTY')",
    "empty points": "ST_GeomFromText('POINT EMPTY')",
    "empty and missing": (
        "CASE WHEN jid = 1 THEN NULL ELSE ST_GeomFromText('MULTIPOLYGON EMPTY') END"
    ),
    "missing": "NULL::GEOMETRY",
}
RELATIONSHIPS = list(SpatialRelationshipType)


@pytest.fixture(scope="module")
def layers(tmp_path_factory: pytest.TempPathFactory) -> dict[str, str]:
    """The target squares, the shapeless layers, and layers without rows in
    the columns of each."""
    folder = tmp_path_factory.mktemp("join_empty_geometries")
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")

        def write(name: str, query: str) -> str:
            path = folder / f"{name.replace(' ', '_')}.parquet"
            con.execute(f"COPY ({query}) TO '{path}' {parquet_copy_options()}")
            return str(path)

        paths = {
            "squares": write(
                "squares",
                f"SELECT i AS id, i::DOUBLE AS value, {SQUARE} AS geom "
                f"FROM range({TARGETS}) r(i)",
            ),
            "no rows": write(
                "no rows",
                f"SELECT *, {SHAPELESS['empty polygons']} AS geom "
                f"FROM {ROWS} WHERE false",
            ),
        }
        paths["no squares"] = write(
            "no squares",
            f"SELECT * FROM read_parquet('{paths['squares']}') WHERE false",
        )
        for name, geom in SHAPELESS.items():
            paths[name] = write(name, f"SELECT *, {geom} AS geom FROM {ROWS}")
        # The first two squares hold a point each, the other rows have none.
        paths["points and empty points"] = write(
            "points and empty points",
            "SELECT * FROM (VALUES "
            "(0, 1.0, ST_Point(11.00045, 48.00045)), "
            "(1, 2.0, ST_Point(11.00145, 48.00045)), "
            "(2, 3.0, ST_GeomFromText('POINT EMPTY')), "
            "(3, 4.0, NULL::GEOMETRY)) t(jid, value, geom)",
        )
        # Three squares and three rows without a shape.
        paths["squares and shapeless"] = write(
            "squares and shapeless",
            f"SELECT i AS id, CASE WHEN i < 3 THEN {SQUARE} WHEN i = 3 THEN NULL "
            f"ELSE ST_GeomFromText('POLYGON EMPTY') END AS geom FROM range(6) r(i)",
        )
        return paths
    finally:
        con.close()


def _join(
    tmp_path: Path,
    target: str,
    join: str,
    relationship: SpatialRelationshipType,
    join_type: JoinType,
    **params: object,
) -> list[dict]:
    """The result's rows in a stable order, by column name, the geometry as
    text."""
    out = tmp_path / f"{Path(target).stem}__{Path(join).stem}.parquet"
    if relationship == SpatialRelationshipType.within_distance:
        params = {"distance": 1, "distance_units": "meters", **params}
    tool = JoinTool()
    try:
        tool.run(
            JoinParams(
                target_path=target,
                join_path=join,
                output_path=str(out),
                use_spatial_relationship=True,
                spatial_relationship=relationship,
                join_type=join_type,
                **{"use_attribute_relationship": False, **params},
            )
        )
    finally:
        tool.cleanup()
    con = duckdb.connect()
    try:
        con.execute("INSTALL spatial; LOAD spatial;")
        source = f"read_parquet('{out}')"
        columns = [
            f'ST_AsText("{name}")' if kind == "GEOMETRY" else f'"{name}"'
            for name, kind, *_ in con.execute(
                f"DESCRIBE SELECT * FROM {source}"
            ).fetchall()
        ]
        result = con.execute(f"SELECT {', '.join(columns)} FROM {source} ORDER BY ALL")
        names = [column[0] for column in result.description]
        return [dict(zip(names, row)) for row in result.fetchall()]
    finally:
        con.close()


@pytest.mark.parametrize("layer", list(SHAPELESS))
@pytest.mark.parametrize("join_type", list(JoinType))
@pytest.mark.parametrize("relationship", RELATIONSHIPS)
def test_a_shapeless_join_layer_matches_no_target(
    tmp_path: Path,
    layers: dict[str, str],
    relationship: SpatialRelationshipType,
    join_type: JoinType,
    layer: str,
) -> None:
    result = _join(tmp_path, layers["squares"], layers[layer], relationship, join_type)

    reference = _no_rows_result(
        tmp_path, layers["squares"], layers["no rows"], relationship, join_type
    )
    assert result == reference
    keeps_targets = (
        join_type == JoinType.left or relationship == SpatialRelationshipType.disjoint
    )
    assert len(result) == (TARGETS if keeps_targets else 0)


@pytest.mark.parametrize("layer", ["empty polygons", "empty and missing", "missing"])
@pytest.mark.parametrize("join_type", list(JoinType))
@pytest.mark.parametrize("relationship", RELATIONSHIPS)
def test_a_shapeless_target_layer_matches_nothing(
    tmp_path: Path,
    layers: dict[str, str],
    relationship: SpatialRelationshipType,
    join_type: JoinType,
    layer: str,
) -> None:
    """Each shapeless target stays in a left join (and in disjoint), without
    a match, as against a join layer without rows."""
    result = _join(tmp_path, layers[layer], layers["squares"], relationship, join_type)

    reference = _no_rows_result(
        tmp_path, layers[layer], layers["no squares"], relationship, join_type
    )
    assert result == reference
    keeps_targets = (
        join_type == JoinType.left or relationship == SpatialRelationshipType.disjoint
    )
    assert len(result) == (3 if keeps_targets else 0)


def _no_rows_result(
    tmp_path: Path,
    target: str,
    join: str,
    relationship: SpatialRelationshipType,
    join_type: JoinType,
) -> list[dict]:
    folder = tmp_path / "reference"
    folder.mkdir(exist_ok=True)
    return _join(folder, target, join, relationship, join_type)


@pytest.mark.parametrize("join_type", list(JoinType))
@pytest.mark.parametrize("relationship", RELATIONSHIPS)
def test_shapeless_targets_among_others_match_nothing(
    tmp_path: Path,
    layers: dict[str, str],
    relationship: SpatialRelationshipType,
    join_type: JoinType,
) -> None:
    """Each of the three squares meets only itself, the targets without a
    shape meet nothing."""
    result = _join(
        tmp_path,
        layers["squares and shapeless"],
        layers["squares"],
        relationship,
        join_type,
        join_operation=JoinOperationType.one_to_many,
    )
    shapeless = {3, 4, 5}
    if relationship == SpatialRelationshipType.disjoint:
        assert {row["id"] for row in result} == shapeless
        return
    meets_itself = relationship not in (
        SpatialRelationshipType.touches,
        SpatialRelationshipType.overlaps,
    )
    matches = {row["id"]: row["join_id"] for row in result}
    expected = {i: i for i in range(3)} if meets_itself else {}
    if join_type == JoinType.left:
        expected = {i: expected.get(i) for i in range(6)}
    assert matches == expected


@pytest.mark.parametrize(
    "relationship",
    [SpatialRelationshipType.intersects, SpatialRelationshipType.within_distance],
)
def test_shapeless_join_features_among_others_match_nothing(
    tmp_path: Path, layers: dict[str, str], relationship: SpatialRelationshipType
) -> None:
    """Only the two points count: an empty point is not within any distance
    of a square."""
    result = _join(
        tmp_path,
        layers["squares"],
        layers["points and empty points"],
        relationship,
        JoinType.left,
        multiple_matching_records=MultipleMatchingRecordsType.count_only,
    )
    counts = {row["id"]: row["match_count"] for row in result}
    assert counts == {i: 1 if i < 2 else 0 for i in range(TARGETS)}


@pytest.mark.parametrize(
    "operation",
    [
        {"join_operation": JoinOperationType.one_to_many},
        {"multiple_matching_records": MultipleMatchingRecordsType.count_only},
        {
            "multiple_matching_records": (
                MultipleMatchingRecordsType.calculate_statistics
            ),
            "field_statistics": [
                FieldStatistic(operation="count"),
                FieldStatistic(operation="sum", field="value"),
            ],
        },
    ],
    ids=["one to many", "count only", "statistics"],
)
@pytest.mark.parametrize("join_type", list(JoinType))
@pytest.mark.parametrize(
    ("target", "join", "no_rows"),
    [
        ("squares", "empty and missing", "no rows"),
        ("empty and missing", "squares", "no squares"),
    ],
    ids=["shapeless join layer", "shapeless target layer"],
)
def test_every_join_operation_reads_a_shapeless_layer_as_one_without_rows(
    tmp_path: Path,
    layers: dict[str, str],
    target: str,
    join: str,
    no_rows: str,
    join_type: JoinType,
    operation: dict[str, object],
) -> None:
    """Counts read 0 and statistics none, as against a layer without rows."""
    intersects = SpatialRelationshipType.intersects
    result = _join(
        tmp_path, layers[target], layers[join], intersects, join_type, **operation
    )
    folder = tmp_path / "reference"
    folder.mkdir()
    reference = _join(
        folder, layers[target], layers[no_rows], intersects, join_type, **operation
    )
    assert result == reference


@pytest.mark.parametrize(
    ("target", "join"),
    [("squares", "empty polygons"), ("empty polygons", "squares")],
)
def test_an_attribute_join_matches_features_without_a_shape(
    tmp_path: Path, layers: dict[str, str], target: str, join: str
) -> None:
    out = tmp_path / "out.parquet"
    target_field, join_field = ("id", "jid") if target == "squares" else ("jid", "id")
    tool = JoinTool()
    try:
        tool.run(
            JoinParams(
                target_path=layers[target],
                join_path=layers[join],
                output_path=str(out),
                use_spatial_relationship=False,
                use_attribute_relationship=True,
                attribute_relationships=[
                    AttributeRelationship(
                        target_field=target_field, join_field=join_field
                    )
                ],
                join_type=JoinType.inner,
            )
        )
    finally:
        tool.cleanup()
    con = duckdb.connect()
    try:
        matched = con.execute(
            f"SELECT {target_field}, join_{join_field} FROM read_parquet('{out}') "
            "ORDER BY ALL"
        ).fetchall()
    finally:
        con.close()
    assert matched == [(0, 0), (1, 1), (2, 2)]


@pytest.mark.parametrize(
    ("join", "expected"),
    [
        ("points and empty points", {0: 0, 1: 1, 2: None, 3: None}),
        ("empty polygons", {0: None, 1: None, 2: None, 3: None}),
    ],
)
def test_a_spatial_and_attribute_join_needs_a_shape(
    tmp_path: Path, layers: dict[str, str], join: str, expected: dict
) -> None:
    """Square 0 holds point 0 and square 1 point 1; the features without a
    shape share an id with squares 2 and 3 but match none."""
    result = _join(
        tmp_path,
        layers["squares"],
        layers[join],
        SpatialRelationshipType.intersects,
        JoinType.left,
        use_attribute_relationship=True,
        attribute_relationships=[
            AttributeRelationship(target_field="id", join_field="jid")
        ],
        join_operation=JoinOperationType.one_to_many,
    )
    matches = {row["id"]: row["join_jid"] for row in result if row["id"] < 4}
    assert matches == expected
