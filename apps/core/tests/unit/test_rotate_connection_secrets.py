"""`python -m core.scripts.rotate_connection_secrets` re-encrypts every
stored connection sign-in with the newest `CONNECTION_SECRETS_KEY`.

Rotation: put the new key first, keep the old one behind it, run the command,
then drop the old key. Exit 1 when a stored value cannot be read with any
configured key, 2 when no key is set, the same as the assistant's
`python -m assistant.llm.vault rotate`.
"""

import asyncio
from uuid import UUID

import pytest
from core.core.config import settings
from core.db.session import DatabaseSessionManager
from core.scripts import rotate_connection_secrets
from cryptography.fernet import Fernet
from goatlib.secrets import CredentialsUnreadable, SecretBox
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from tests.authz.conftest import insert_connection

S = settings.SCHEMA
SIGN_IN = {"username": "ann", "password": "pw-s3cr3t"}


@pytest.fixture
async def keys(db_session: AsyncSession) -> tuple[str, str]:
    """(old, new). Signed-in rows other tests left in this worker's schema
    were encrypted with keys of their own and would count as unreadable."""
    await db_session.execute(
        text(f"DELETE FROM {S}.connection WHERE secret_encrypted IS NOT NULL")
    )
    await db_session.commit()
    return Fernet.generate_key().decode(), Fernet.generate_key().decode()


async def _signed_in(db: AsyncSession, token: str) -> UUID:
    """A gallery-like row (no space): the command rotates every row."""
    connection_id = await insert_connection(
        db,
        None,
        None,
        None,
        gallery_id="test",
        auth_kind="basic",
        delivery="server",
        secret_encrypted=token,
    )
    await db.commit()
    return connection_id


async def _stored(db: AsyncSession, connection_id: UUID) -> tuple[str, object]:
    row = (
        await db.execute(
            text(
                f"SELECT secret_encrypted, updated_at FROM {S}.connection WHERE id = :id"
            ),
            {"id": connection_id},
        )
    ).one()
    return row.secret_encrypted, row.updated_at


def _main_in_its_own_process_state(monkeypatch: pytest.MonkeyPatch) -> int:
    """Run `main()` as the command would, off the test's event loop and with
    its own engine: `main()` initialises and closes the session manager, and
    the test session's one must survive it."""
    monkeypatch.setattr(
        rotate_connection_secrets, "session_manager", DatabaseSessionManager()
    )
    return rotate_connection_secrets.main([])


@pytest.mark.asyncio
async def test_rotate_reencrypts_with_the_newest_key(
    db_session: AsyncSession,
    keys: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old, new = keys
    first = await _signed_in(db_session, SecretBox([old]).encrypt(SIGN_IN))
    second = await _signed_in(db_session, SecretBox([old]).encrypt({"key": "k-1"}))
    before = await _stored(db_session, first)
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(f"{new},{old}"))

    code = await asyncio.to_thread(_main_in_its_own_process_state, monkeypatch)

    assert code == 0
    assert capsys.readouterr().out.strip() == (
        "Re-encrypted 2 connection(s); 0 could not be read."
    )
    token, updated_at = await _stored(db_session, first)
    assert SecretBox([new]).decrypt(token) == SIGN_IN
    assert SecretBox([new]).decrypt((await _stored(db_session, second))[0]) == {
        "key": "k-1"
    }
    with pytest.raises(CredentialsUnreadable):
        SecretBox([old]).decrypt(token)
    # Not an address or sign-in change: the version signed URLs carry stays.
    assert updated_at == before[1]


@pytest.mark.asyncio
async def test_an_unreadable_row_exits_1(
    db_session: AsyncSession,
    keys: tuple[str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old, new = keys
    readable = await _signed_in(db_session, SecretBox([old]).encrypt(SIGN_IN))
    lost_key = Fernet.generate_key().decode()
    unreadable_token = SecretBox([lost_key]).encrypt(SIGN_IN)
    unreadable = await _signed_in(db_session, unreadable_token)
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(f"{new},{old}"))

    code = await asyncio.to_thread(_main_in_its_own_process_state, monkeypatch)

    assert code == 1
    assert capsys.readouterr().out.strip() == (
        "Re-encrypted 1 connection(s); 1 could not be read."
    )
    assert SecretBox([new]).decrypt((await _stored(db_session, readable))[0]) == SIGN_IN
    assert (await _stored(db_session, unreadable))[0] == unreadable_token


@pytest.mark.asyncio
async def test_rotate_all_in_one_transaction(
    db_session: AsyncSession, keys: tuple[str, str]
) -> None:
    old, new = keys
    first = await _signed_in(db_session, SecretBox([old]).encrypt(SIGN_IN))
    box = SecretBox([new, old])

    assert await rotate_connection_secrets.rotate_all(box) == (1, 0)
    assert SecretBox([new]).decrypt((await _stored(db_session, first))[0]) == SIGN_IN


def test_no_key_exits_2(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(settings, "CONNECTION_SECRETS_KEY", SecretStr(""))
    assert _main_in_its_own_process_state(monkeypatch) == 2
    assert "CONNECTION_SECRETS_KEY is not set." in capsys.readouterr().err
