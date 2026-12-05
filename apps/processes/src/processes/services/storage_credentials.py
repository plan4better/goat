"""Storage credentials of a job's own: the issuer seam.

`storage_issuer()` is the one place that picks how a job's storage
credentials are made for a `StorageScope` (`storage_scopes.py`). Today it
returns `NullIssuer`, which issues nothing: a job's grant then carries no
storage credentials (`GrantBundle.storage` is None), and goatlib's
`enter_grant` leaves the worker's own S3 settings as they are. Which issuer
replaces it (per-job keys from the store's admin API, or URLs signed by
processes) is still open; an issuer implements `StorageIssuer` and is
returned here from the settings.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from goatlib.grants import StorageCredentials

from processes.services.storage_scopes import StorageScope


class StorageIssuer(Protocol):
    async def issue(
        self, scope: StorageScope, *, expires_at: datetime
    ) -> StorageCredentials | None:
        """Credentials for `scope` that stop working at `expires_at`; None
        when this issuer issues none."""
        ...

    async def revoke_expired(self, *, now: datetime) -> int:
        """Revokes what it issued that expired before `now`; how many."""
        ...


class NullIssuer:
    """Issues no credentials and has nothing to revoke."""

    async def issue(
        self, scope: StorageScope, *, expires_at: datetime
    ) -> StorageCredentials | None:
        return None

    async def revoke_expired(self, *, now: datetime) -> int:
        return 0


def storage_issuer() -> StorageIssuer:
    """The issuer jobs get their storage credentials from."""
    return NullIssuer()
