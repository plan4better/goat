"""Signed URLs for the connections gateway.

A map loads a server delivered layer's tiles and legends from the gateway
with no bearer token (MapLibre cannot send one per tile, and a public project
has no user). geoapi checks access once, when it hands out the URLs, and signs
them: an HMAC-SHA256 over the route, the subject and the expiry, so a URL
opens only what it was issued for and only for `URL_TTL_SECONDS`.

The signing keys derive from the Fernet keys of `CONNECTION_SECRETS_KEY` with
HKDF, one per key and newest first: URLs are signed with the newest and
checked against all, so rotating the encryption key (a new key in front, the
old one behind) keeps every URL issued before it valid until it expires, and
the Fernet key itself is never used as a MAC key.

Subjects, by route:

- `layer-tile`, `layer-legend`: `f"{normalize_layer_id(layer_id)}|{version}|{style}"`
  (`geoapi.dependencies.normalize_layer_id`; `style` the chosen service style,
  `""` for none, and it travels in the query as `style`);
- `connection-preview`: `f"{connection_id}|{version}|{layers}|{styles}"`, the
  layer and style names each with "%" and "|" percent-encoded and joined by
  commas (`preview_subject`), as the query names them (`layers`, `styles`);
- `connection-legend`: `f"{connection_id}|{layer}|legend|{n}"`, the decoded
  layer name and `n` the style's index in that layer's styles. No version and
  no `v` in its query, so it is signed with `sign` directly.
- `connection-offer-legend`: the same for a layer of one service of an OGC
  services entry (`offer_legend_subject`): the entry's id, the offer kind
  (in the query as `offer`), then as `connection-legend`.

`version` is the connection's `updated_at` in epoch milliseconds and travels
in the query as `v`. No tile matrix set or zoom prefix is signed: the gateway
takes both from the service description.
"""

import base64
import hashlib
import hmac
from collections.abc import Sequence
from typing import Literal
from uuid import UUID

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

URL_TTL_SECONDS = 900

Route = Literal[
    "layer-tile",
    "layer-legend",
    "connection-preview",
    "connection-legend",
    "connection-offer-legend",
]

_HKDF_INFO = b"goat-connection-url-signing-v1"


def preview_subject(
    connection_id: UUID, version: int, layers: Sequence[str], styles: Sequence[str]
) -> str:
    """The `connection-preview` subject. Each layer and style name has "%"
    and "|" percent-encoded before the names are joined by commas: a "|" in
    a name would otherwise let layers "a|b" with style "c" and layer "a"
    with styles "b|c" share one subject, and an unencoded "%" would let a
    name spell out an encoded "|". The names never hold a comma: they come
    from splitting the query's values on commas."""

    def joined(names: Sequence[str]) -> str:
        return ",".join(name.replace("%", "%25").replace("|", "%7C") for name in names)

    return f"{connection_id}|{version}|{joined(layers)}|{joined(styles)}"


def offer_legend_subject(connection_id: UUID, offer: str, layer: str, n: int) -> str:
    """The `connection-offer-legend` subject. The offer kind is one of a
    fixed set without "|", so it cannot shift the layer name."""
    return f"{connection_id}|{offer}|{layer}|legend|{n}"


def signing_keys(secret_keys: Sequence[str]) -> list[bytes]:
    """One signing key per Fernet key, in the same order (newest first); empty
    when `CONNECTION_SECRETS_KEY` is unset.

    Callers pass the parsed keys,
    `parse_keys(settings.CONNECTION_SECRETS_KEY.get_secret_value())`
    (`goatlib.secrets`), never the setting's string itself.
    """
    if isinstance(secret_keys, str):
        # Every character of the string would be a key of its own.
        raise TypeError("signing_keys takes parse_keys(...) of the setting, not a str")
    if any(not key.strip() for key in secret_keys):
        # A blank key would derive a signing key anyone can compute.
        raise ValueError("CONNECTION_SECRETS_KEY holds a blank key")
    return [
        HKDF(algorithm=hashes.SHA256(), length=32, salt=None, info=_HKDF_INFO).derive(
            key.encode()
        )
        for key in secret_keys
    ]


def sign(key: bytes, route: Route, subject: str, exp: int) -> str:
    """The URL-safe base64 HMAC of `route`, `subject` and `exp`, unpadded."""
    mac = hmac.new(key, f"{route}\n{subject}\n{exp}".encode(), hashlib.sha256).digest()
    return base64.urlsafe_b64encode(mac).rstrip(b"=").decode()


def verify(
    keys: Sequence[bytes], route: Route, subject: str, exp: int, sig: str, now: int
) -> bool:
    """Whether `sig` signs `route`, `subject` and `exp` with one of `keys`
    and `exp` is still ahead of `now`."""
    # `sig` is whatever the query string held; `compare_digest` raises on text
    # that is not ASCII, and a signature never is.
    if exp <= now or not sig.isascii():
        return False
    return any(hmac.compare_digest(sign(k, route, subject, exp), sig) for k in keys)


def signed_query(
    keys: Sequence[bytes], route: Route, subject: str, now: int, *, version: int
) -> tuple[str, int]:
    """`"v=…&exp=…&sig=…"` for a URL that expires `URL_TTL_SECONDS` after
    `now`, signed with the newest key, and that expiry. `subject` already
    holds `version`."""
    if not keys:
        raise ValueError("signing a URL needs CONNECTION_SECRETS_KEY")
    exp = now + URL_TTL_SECONDS
    return f"v={version}&exp={exp}&sig={sign(keys[0], route, subject, exp)}", exp
