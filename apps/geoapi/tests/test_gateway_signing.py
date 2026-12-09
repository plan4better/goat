"""Signed gateway URLs: an HMAC over the route, the subject and the expiry,
with keys derived from the Fernet keys of `CONNECTION_SECRETS_KEY`."""

from urllib.parse import parse_qs
from uuid import UUID

import pytest
from cryptography.fernet import Fernet

from geoapi.services.gateway_signing import (
    URL_TTL_SECONDS,
    preview_subject,
    sign,
    signed_query,
    signing_keys,
    verify,
)

NOW = 1000
EXP = NOW + 900


@pytest.fixture
def keys() -> list[bytes]:
    return signing_keys([Fernet.generate_key().decode()])


def test_sign_verify(keys: list[bytes]) -> None:
    sig = sign(keys[0], "layer-tile", "abc", EXP)

    assert verify(keys, "layer-tile", "abc", EXP, sig, now=NOW)


def test_expired(keys: list[bytes]) -> None:
    sig = sign(keys[0], "layer-tile", "abc", 999)

    assert not verify(keys, "layer-tile", "abc", 999, sig, now=NOW)
    # An expiry equal to now has run out too.
    sig = sign(keys[0], "layer-tile", "abc", NOW)
    assert not verify(keys, "layer-tile", "abc", NOW, sig, now=NOW)


def test_other_layer_or_route(keys: list[bytes]) -> None:
    sig = sign(keys[0], "layer-tile", "abc", EXP)

    assert not verify(keys, "layer-tile", "abd", EXP, sig, now=NOW)
    assert not verify(keys, "connection-preview", "abc", EXP, sig, now=NOW)
    assert not verify(keys, "layer-legend", "abc", EXP, sig, now=NOW)


def test_expiry_is_signed(keys: list[bytes]) -> None:
    sig = sign(keys[0], "layer-tile", "abc", EXP)

    assert not verify(keys, "layer-tile", "abc", EXP + 3600, sig, now=NOW)


def test_style_is_signed(keys: list[bytes]) -> None:
    sig = sign(keys[0], "layer-tile", "L|5|default", EXP)

    assert not verify(keys, "layer-tile", "L|5|night", EXP, sig, now=NOW)
    assert not verify(keys, "layer-tile", "L|5|", EXP, sig, now=NOW)


def test_forged_version(keys: list[bytes]) -> None:
    """A URL signed for one version of a connection does not open another."""
    sig = sign(keys[0], "layer-tile", "L|5|default", EXP)

    assert verify(keys, "layer-tile", "L|5|default", EXP, sig, now=NOW)
    assert not verify(keys, "layer-tile", "L|6|default", EXP, sig, now=NOW)


def test_tampered(keys: list[bytes]) -> None:
    sig = sign(keys[0], "layer-tile", "abc", EXP)
    tampered = sig[:-1] + ("A" if sig[-1] != "A" else "B")

    assert not verify(keys, "layer-tile", "abc", EXP, tampered, now=NOW)
    assert not verify(keys, "layer-tile", "abc", EXP, "", now=NOW)


def test_a_signature_that_is_not_ascii_is_refused(keys: list[bytes]) -> None:
    """The signature comes from the query string: any text an attacker types
    must fail the check, never raise."""
    assert not verify(keys, "layer-tile", "abc", EXP, "é" * 43, now=NOW)
    assert not verify(keys, "layer-tile", "abc", EXP, "\udc80", now=NOW)


def test_rotation() -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    sig = sign(signing_keys([old])[0], "layer-tile", "abc", EXP)

    assert verify(signing_keys([new, old]), "layer-tile", "abc", EXP, sig, now=NOW)
    # Once the old key is dropped, its URLs stop working.
    assert not verify(signing_keys([new]), "layer-tile", "abc", EXP, sig, now=NOW)


def test_one_signing_key_per_secret_key_newest_first() -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()

    derived = signing_keys([new, old])

    assert derived == [signing_keys([new])[0], signing_keys([old])[0]]
    assert all(len(key) == 32 for key in derived)
    # The signing key is derived, never the encryption key itself.
    assert new.encode() not in derived


def test_keys_given_as_one_string_are_refused() -> None:
    """The setting is one comma separated string: passed as it is, every
    character would become a key of its own."""
    with pytest.raises(TypeError, match="parse_keys"):
        signing_keys(Fernet.generate_key().decode())


@pytest.mark.parametrize("blank", ["", "  "])
def test_a_blank_key_is_refused(blank: str) -> None:
    """A blank entry would derive a key anyone can compute."""
    with pytest.raises(ValueError, match="blank"):
        signing_keys([Fernet.generate_key().decode(), blank])


def test_no_keys_when_unset() -> None:
    assert signing_keys([]) == []
    assert not verify([], "layer-tile", "abc", EXP, "sig", now=NOW)


def test_signed_query_carries_version_expiry_and_signature(keys: list[bytes]) -> None:
    subject = "0b5e4a4c-0000-4000-8000-000000000001|5|default"

    query, exp = signed_query(keys, "layer-tile", subject, NOW, version=5)

    assert exp == NOW + URL_TTL_SECONDS == NOW + 900
    params = parse_qs(query, strict_parsing=True)
    assert list(params) == ["v", "exp", "sig"]
    assert params["v"] == ["5"]
    assert params["exp"] == [str(exp)]
    assert verify(keys, "layer-tile", subject, exp, params["sig"][0], now=NOW)
    assert not verify(keys, "layer-tile", subject, exp, params["sig"][0], now=exp)


def test_signed_query_signs_with_the_newest_key() -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()

    query, exp = signed_query(
        signing_keys([new, old]), "layer-tile", "abc", NOW, version=1
    )

    sig = parse_qs(query)["sig"][0]
    assert verify(signing_keys([new]), "layer-tile", "abc", exp, sig, now=NOW)


def test_signed_query_needs_a_key() -> None:
    with pytest.raises(ValueError, match="CONNECTION_SECRETS_KEY"):
        signed_query([], "layer-tile", "abc", NOW, version=1)


def test_the_signature_is_url_safe(keys: list[bytes]) -> None:
    for exp in range(EXP, EXP + 50):
        sig = sign(keys[0], "connection-preview", "c|1|a,b|", exp)
        assert len(sig) == 43
        assert set(sig) <= set(
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
        )


CONN = UUID("6f0c1c1e-5c43-4c55-9d1e-0d6d4f6b9a01")


def test_preview_subject() -> None:
    subject = preview_subject(CONN, 5, ["a", "b"], ["s1", ""])

    assert subject == f"{CONN}|5|a,b|s1,"
    assert preview_subject(CONN, 5, ["a"], []) == f"{CONN}|5|a|"


def test_preview_subject_names_holding_the_separator(keys: list[bytes]) -> None:
    """A "|" in a layer or style name cannot move a name from the layers to
    the styles: each name has "|" and "%" percent-encoded before the join."""
    one = preview_subject(CONN, 5, ["a|b"], ["c"])
    other = preview_subject(CONN, 5, ["a"], ["b|c"])

    assert one != other
    sig = sign(keys[0], "connection-preview", one, EXP)
    assert verify(keys, "connection-preview", one, EXP, sig, now=NOW)
    assert not verify(keys, "connection-preview", other, EXP, sig, now=NOW)
    other_sig = sign(keys[0], "connection-preview", other, EXP)
    assert not verify(keys, "connection-preview", one, EXP, other_sig, now=NOW)
    # "%" is encoded too, so a name cannot spell out an encoded "|".
    assert preview_subject(CONN, 5, ["a%7Cb"], ["c"]) != one
