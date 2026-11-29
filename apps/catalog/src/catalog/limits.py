"""Page-size ceilings, shared by the ``/stac`` and NUTS routers, and the
ceiling on the regions one search names.

STAC API requires that a ``limit`` above the server's maximum be *served as*
the maximum rather than rejected, so these ceilings are applied by
``clamp_limit`` inside each handler instead of as a pydantic ``le=``
constraint -- ``le=`` would answer 422 to a request the spec says must
succeed. Enforcing the floor here too means ``limit=0`` gets a 400 (an
invalid parameter value, per OGC API - Features) in the API's own error
envelope rather than pydantic's 422.
"""

from catalog.errors import ApiError

DEFAULT_LIMIT = 10

#: Listing a single collection's items, or the collections themselves.
MAX_LIST_LIMIT = 1000

#: Item search, which can touch every collection -- hence the lower ceiling.
MAX_SEARCH_LIMIT = 100

#: The NUTS typeahead helper, which backs a UI dropdown.
MAX_NUTS_LIMIT = 100

#: The regions one search may name (`nuts`): distinct ids, and the points of
#: their boundaries together. Unlike the page ceilings these are a 400, not a
#: clamp: dropping regions would change what the search means.
#:
#: The id ceiling lets the area picker send every district of the largest
#: German state (Bavaria has 96). What a region costs is mostly its boundary:
#: every row near it is tested against all of its points. The point ceiling is
#: above the largest single country, so any one region passes, with room for
#: several countries or a hundred districts, and refuses the requests that hold
#: a DuckDB worker longest, such as every country at once or the hundred most
#: detailed districts.
MAX_NUTS_REGIONS = 100
MAX_NUTS_POINTS = 100_000

LIMIT_DESCRIPTION = (
    "Maximum number of results per page. A larger value is served as the "
    "endpoint's maximum rather than rejected."
)


def clamp_limit(limit: int, maximum: int) -> int:
    if limit < 1:
        raise ApiError(400, f"limit must be 1 or greater, got {limit}")
    return min(limit, maximum)
