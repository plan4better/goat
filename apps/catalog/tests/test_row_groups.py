"""Searches over a mirror of several row groups.

The store reads the mirror through views, and DuckDB scans a file with one
thread per row group, so a mirror of several groups is searched in parallel.
Rows an explicit ``sortby`` leaves equal must still come back in one order,
or offset paging serves one row on two pages and skips another.
"""

from collections.abc import Iterator
from pathlib import Path

import duckdb
import pytest

from catalog.config import CatalogSettings
from catalog.services.search import SearchParams, search_collections, search_items
from catalog.store import CatalogStore

from .fixtures.gen_catalog import write_catalog

#: More rows than two of the mirror's row groups hold.
_ROWS = 5000


@pytest.fixture(scope="module")
def big_store(tmp_path_factory: pytest.TempPathFactory) -> Iterator[CatalogStore]:
    path = tmp_path_factory.mktemp("big_catalog")
    write_catalog(path, n=_ROWS)
    yield CatalogStore(CatalogSettings(data_dir=path, duckdb_threads=4))


def _sorted_by_license(path: Path) -> list[str]:
    """Every row's id, by licence, then newest first, then id: one thread over
    the file, so this order does not depend on how the file is scanned."""
    con = duckdb.connect()
    con.execute("SET threads=1")
    rows = con.execute(
        "SELECT id FROM read_parquet(?) ORDER BY license, updated DESC, id",
        [path.as_posix()],
    ).fetchall()
    con.close()
    return [row[0] for row in rows]


def test_the_fixture_mirror_has_several_row_groups(big_store: CatalogStore) -> None:
    for path in (big_store.settings.items_path, big_store.settings.collections_path):
        groups = duckdb.execute(
            "SELECT count(DISTINCT row_group_id) FROM parquet_metadata(?)",
            [path.as_posix()],
        ).fetchone()
        assert groups is not None and groups[0] > 1, path.name


@pytest.mark.parametrize("kind", ["items", "collections"])
def test_ties_under_a_sortby_come_back_in_one_order(
    big_store: CatalogStore, kind: str
) -> None:
    """The licence leaves hundreds of rows equal; newest first, then the id,
    order them, on every page and every time."""
    search, path = {
        "items": (search_items, big_store.settings.items_path),
        "collections": (search_collections, big_store.settings.collections_path),
    }[kind]
    expected = _sorted_by_license(path)[:150]

    for _ in range(5):
        paged = [
            row["id"]
            for offset in range(0, 150, 30)
            for row in search(
                big_store,
                SearchParams(sortby=[("license", "asc")], limit=30, offset=offset),
            )[0]
        ]
        assert paged == expected
