"""Re-encrypt every stored connection sign-in with the newest key.

Rotating CONNECTION_SECRETS_KEY: put the new key first and keep the old one
behind it (comma separated) in core, geoapi and the tools workers, run this
command, then drop the old key everywhere. The encryption is goatlib's
`SecretBox`; this command lives in core because core holds the rows.

Command: ``python -m core.scripts.rotate_connection_secrets`` (exit code 1
when a stored value could not be read with any configured key, 2 when the key
is not set).
"""

import argparse
import asyncio
import logging
import sys

from goatlib.secrets import CredentialsUnreadable, SecretBox
from sqlalchemy import text

from core.core.config import settings
from core.db.session import session_manager

logger = logging.getLogger(__name__)


async def rotate_all(box: SecretBox) -> tuple[int, int]:
    """Re-encrypt every stored sign-in, trashed connections included, with
    the newest key, in one transaction. Returns (rotated, unreadable).

    Raw SQL, so `updated_at` (the version geoapi signs and caches by) stays:
    the sign-in itself does not change.
    """
    rotated = unreadable = 0
    async with session_manager.transaction() as conn:
        rows = (
            await conn.execute(
                text(
                    f"SELECT id, secret_encrypted FROM {settings.SCHEMA}.connection "
                    "WHERE secret_encrypted IS NOT NULL ORDER BY id FOR UPDATE"
                )
            )
        ).all()
        for row in rows:
            try:
                token = box.rotate(row.secret_encrypted)
            except CredentialsUnreadable:
                unreadable += 1
                logger.warning(
                    "Connection %s: the sign-in cannot be read with any configured key",
                    row.id,
                )
                continue
            await conn.execute(
                text(
                    f"UPDATE {settings.SCHEMA}.connection SET secret_encrypted = :token "
                    "WHERE id = :id"
                ),
                {"id": row.id, "token": token},
            )
            rotated += 1
    return rotated, unreadable


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m core.scripts.rotate_connection_secrets",
        description="Re-encrypt stored connection sign-ins with the newest "
        "CONNECTION_SECRETS_KEY.",
    )
    parser.parse_args(argv)
    box = settings.connection_secret_box()
    if box is None:
        print("CONNECTION_SECRETS_KEY is not set.", file=sys.stderr)
        return 2

    async def run() -> tuple[int, int]:
        session_manager.init(settings.ASYNC_SQLALCHEMY_DATABASE_URI)
        try:
            return await rotate_all(box)
        finally:
            await session_manager.close()

    rotated, unreadable = asyncio.run(run())
    print(f"Re-encrypted {rotated} connection(s); {unreadable} could not be read.")
    return 1 if unreadable else 0


if __name__ == "__main__":
    raise SystemExit(main())
