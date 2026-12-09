import pytest
from cryptography.fernet import Fernet
from goatlib.secrets import CredentialsUnreadable, SecretBox, parse_keys


def _key() -> str:
    return Fernet.generate_key().decode()


def test_round_trip_and_ciphertext_hides_the_values() -> None:
    box = SecretBox([_key()])
    token = box.encrypt({"username": "u", "password": "p-plain-1234"})
    assert "p-plain" not in token
    assert box.decrypt(token) == {"username": "u", "password": "p-plain-1234"}


def test_other_key_unreadable() -> None:
    token = SecretBox([_key()]).encrypt({"key": "x"})
    with pytest.raises(CredentialsUnreadable):
        SecretBox([_key()]).decrypt(token)


def test_garbage_unreadable() -> None:
    with pytest.raises(CredentialsUnreadable):
        SecretBox([_key()]).decrypt("garbage")


def test_rotate_to_newest() -> None:
    old, new = _key(), _key()
    token = SecretBox([old]).encrypt({"key": "abcd1234"})
    rotated = SecretBox([new, old]).rotate(token)
    assert rotated != token
    assert SecretBox([new]).decrypt(rotated) == {"key": "abcd1234"}


def test_rotate_unreadable() -> None:
    token = SecretBox([_key()]).encrypt({"key": "x"})
    with pytest.raises(CredentialsUnreadable):
        SecretBox([_key()]).rotate(token)


def test_no_keys_is_an_error() -> None:
    with pytest.raises(ValueError):
        SecretBox([])


def test_parse_keys() -> None:
    assert parse_keys(" a, ,b ") == ["a", "b"]
    assert parse_keys("b,a") == ["b", "a"]
    assert parse_keys("") == []
    assert parse_keys(None) == []


def test_from_keys_empty_is_none() -> None:
    assert SecretBox.from_keys([]) is None


def test_from_keys_builds_a_box() -> None:
    key = _key()
    box = SecretBox.from_keys([key])
    assert isinstance(box, SecretBox)
    assert box.decrypt(SecretBox([key]).encrypt({"key": "x"})) == {"key": "x"}


def test_json_not_object_unreadable() -> None:
    key = _key()
    token = Fernet(key.encode()).encrypt(b"[1]").decode()
    with pytest.raises(CredentialsUnreadable):
        SecretBox([key]).decrypt(token)


def test_json_invalid_unreadable() -> None:
    key = _key()
    token = Fernet(key.encode()).encrypt(b"not json").decode()
    with pytest.raises(CredentialsUnreadable):
        SecretBox([key]).decrypt(token)
