"""Routes for Windmill jobs, not for users (spec 9.4).

A job authenticates with its own Windmill job token (`WM_TOKEN`) in the
`Authorization` header; nothing here reads a user's token. The ingress of
every deployment leaves `/internal/` out, but the routes do not rely on it:
the token binding, the single use and the expiry protect them on their own.
No request or response body, and no token, is ever logged.
"""

from __future__ import annotations

import base64
import logging
from uuid import UUID

from fastapi import APIRouter, Header
from fastapi.responses import JSONResponse

from processes.services import access, grants

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal", include_in_schema=False)


def bearer_token(authorization: str | None) -> str | None:
    """The token of an `Authorization: Bearer <token>` header, else None."""
    if not authorization:
        return None
    scheme, _, token = authorization.partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token or " " in token:
        return None
    return token


def _refused() -> JSONResponse:
    return JSONResponse(status_code=403, content={"detail": "Not allowed"})


@router.post("/grants/{grant_id}/redeem")
async def redeem_grant(
    grant_id: UUID,
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    """The grant's ciphertext for the job it was issued for, once: 200
    `{"ciphertext": <base64>}`; 403 for a token that is no job token of the
    grant's job (the grant stays); 404 for no grant (redeemed, never
    issued, or deleted after it expired); 410 `{"reason": "expired"}` for
    an expired one, which is deleted."""
    token = bearer_token(authorization)
    if token is None:
        logger.info("grant.redeem refused grant=%s reason=no_token", grant_id)
        return _refused()
    pool = await access.get_pool()
    try:
        ciphertext = await grants.redeem(pool, grant_id, token)
    except grants.GrantBindingError:
        logger.info("grant.redeem refused grant=%s reason=binding", grant_id)
        return _refused()
    except grants.GrantNotFound:
        logger.info("grant.redeem gone grant=%s", grant_id)
        return JSONResponse(status_code=404, content={"detail": "Not found"})
    except grants.GrantExpiredError:
        logger.info("grant.redeem expired grant=%s", grant_id)
        return JSONResponse(status_code=410, content={"reason": "expired"})
    logger.info("grant.redeem ok grant=%s", grant_id)
    return JSONResponse(
        status_code=200,
        content={"ciphertext": base64.b64encode(ciphertext).decode("ascii")},
    )
