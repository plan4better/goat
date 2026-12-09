"""The connections gateway's instances, one per process.

The lifespan in ``geoapi.main`` creates them on startup and closes them on
shutdown; outside it they are None. Read them through the module
(``gateway_state.upstream_client``), never with ``from
geoapi.services.gateway_state import upstream_client``, which would keep the
None bound at import time.
"""

from goatlib.connections.fetch import UpstreamClient

from geoapi.services.description_cache import DescriptionCache

# Every upstream request of a connection goes through it (guard, pinned
# address, sign-in, limits).
upstream_client: UpstreamClient | None = None

# Service descriptions of server delivered connections, read with
# upstream_client (description_cache.description_cache_for).
description_cache: DescriptionCache | None = None
