"""Chart statistics of groups without a value.

A layer written by Aggregate Points or Aggregate Polygons holds no value
(NULL) for the mean, minimum, maximum and standard deviation of an area
without features. A chart group made only of such areas has no value either:
its statistic is None, never 0. A count is a number for every group.
"""

import duckdb
import pytest
from goatlib.analysis.schemas.statistics import AggregationStatsResult
from goatlib.analysis.statistics import (
    SortOrder,
    StatisticsOperation,
    calculate_aggregation_stats,
)


@pytest.fixture
def con() -> duckdb.DuckDBPyConnection:
    """Areas of three districts: district `empty` holds only areas without a
    value, district `mixed` one with and one without, district `full` two
    with a value."""
    con = duckdb.connect(":memory:")
    con.execute("""
        CREATE TABLE areas AS SELECT * FROM (VALUES
            ('empty', 0, NULL::DOUBLE, 'x'),
            ('empty', 0, NULL::DOUBLE, 'x'),
            ('mixed', 2, 4.0, 'x'),
            ('mixed', 0, NULL::DOUBLE, 'y'),
            ('full', 1, 1.0, 'x'),
            ('full', 3, 3.0, 'y')
        ) t(district, count, mean_value, kind)
    """)
    return con


def _by_group(result: AggregationStatsResult) -> dict[str | None, object]:
    return {item.grouped_value: item.operation_value for item in result.items}


@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        (StatisticsOperation.mean, {"empty": None, "mixed": 4.0, "full": 2.0}),
        (StatisticsOperation.min, {"empty": None, "mixed": 4.0, "full": 1.0}),
        (StatisticsOperation.max, {"empty": None, "mixed": 4.0, "full": 3.0}),
        (StatisticsOperation.sum, {"empty": None, "mixed": 4.0, "full": 4.0}),
    ],
)
def test_a_group_without_a_value_has_none(
    con: duckdb.DuckDBPyConnection,
    operation: StatisticsOperation,
    expected: dict[str, float | None],
) -> None:
    result = calculate_aggregation_stats(
        con,
        "areas",
        operation=operation,
        operation_column="mean_value",
        group_by_column="district",
    )
    assert _by_group(result) == expected


def test_a_count_of_a_group_without_a_value_is_0(
    con: duckdb.DuckDBPyConnection,
) -> None:
    """Counting the values of a column: a group without one counts 0."""
    result = calculate_aggregation_stats(
        con,
        "areas",
        operation=StatisticsOperation.count,
        operation_column="mean_value",
        group_by_column="district",
    )
    assert _by_group(result) == {"empty": 0, "mixed": 1, "full": 2}


def test_an_expression_without_a_value_has_none(
    con: duckdb.DuckDBPyConnection,
) -> None:
    result = calculate_aggregation_stats(
        con,
        "areas",
        operation=StatisticsOperation.expression,
        operation_column='AVG("mean_value")',
        group_by_column="district",
    )
    assert _by_group(result)["empty"] is None


def test_a_layer_without_a_value_has_none_without_groups(
    con: duckdb.DuckDBPyConnection,
) -> None:
    result = calculate_aggregation_stats(
        con,
        "areas",
        operation=StatisticsOperation.mean,
        operation_column="mean_value",
        where_clause="district = 'empty'",
    )
    assert [item.operation_value for item in result.items] == [None]


@pytest.mark.parametrize("order", [SortOrder.descendent, SortOrder.ascendent])
def test_groups_without_a_value_come_last_and_the_limit_cuts_them_first(
    con: duckdb.DuckDBPyConnection, order: SortOrder
) -> None:
    """In either order: they have no value to rank them by. The total still
    counts them."""
    result = calculate_aggregation_stats(
        con,
        "areas",
        operation=StatisticsOperation.mean,
        operation_column="mean_value",
        group_by_column="district",
        order=order,
    )
    assert [item.grouped_value for item in result.items][-1] == "empty"

    cut = calculate_aggregation_stats(
        con,
        "areas",
        operation=StatisticsOperation.mean,
        operation_column="mean_value",
        group_by_column="district",
        order=order,
        limit=2,
    )
    assert "empty" not in _by_group(cut)
    assert cut.total_items == 3


def test_a_pair_of_groups_without_a_value_has_none(
    con: duckdb.DuckDBPyConnection,
) -> None:
    result = calculate_aggregation_stats(
        con,
        "areas",
        operation=StatisticsOperation.max,
        operation_column="mean_value",
        group_by_column="district",
        group_by_secondary_column="kind",
    )
    values = {
        (item.grouped_value, item.grouped_secondary_value): item.operation_value
        for item in result.items
    }
    assert values[("empty", "x")] is None
    assert values[("mixed", "y")] is None
    assert values[("mixed", "x")] == 4.0


@pytest.mark.parametrize(
    ("operation", "expected"),
    [
        (StatisticsOperation.count, 0),
        (StatisticsOperation.sum, 0),
        (StatisticsOperation.mean, None),
        (StatisticsOperation.min, None),
        (StatisticsOperation.max, None),
    ],
)
def test_a_statistic_over_no_rows(
    con: duckdb.DuckDBPyConnection,
    operation: StatisticsOperation,
    expected: float | None,
) -> None:
    """A filter that selects nothing (a viewport without features): the sum
    of nothing is 0, as the tools write for an area without features; a
    mean, minimum or maximum of nothing has no value."""
    result = calculate_aggregation_stats(
        con,
        "areas",
        operation=operation,
        operation_column=None if operation == StatisticsOperation.count else "count",
        where_clause="district = 'nowhere'",
    )
    assert [item.operation_value for item in result.items] == [expected]
    assert result.total_count == 0


def test_a_sum_over_rows_without_a_value_has_none_without_groups(
    con: duckdb.DuckDBPyConnection,
) -> None:
    result = calculate_aggregation_stats(
        con,
        "areas",
        operation=StatisticsOperation.sum,
        operation_column="mean_value",
        where_clause="district = 'empty'",
    )
    assert [item.operation_value for item in result.items] == [None]


def test_a_filter_that_selects_nothing_gives_no_groups(
    con: duckdb.DuckDBPyConnection,
) -> None:
    result = calculate_aggregation_stats(
        con,
        "areas",
        operation=StatisticsOperation.sum,
        operation_column="count",
        group_by_column="district",
        where_clause="district = 'nowhere'",
    )
    assert result.items == []
