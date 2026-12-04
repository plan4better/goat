"""Storage credentials of a job's own, issued through Garage's admin API.

The Compose bundle's object store is Garage. Its admin API (v2) creates a key
(``CreateKey``, with an ``expiration``), allows it on a bucket
(``AllowBucketKey``: read, write, owner) and deletes it (``DeleteKey``).
Garage grants per bucket, not per prefix: these tests pin down what a job's
key can read while it lives (every object of its bucket, nothing in another
bucket, no writes when only read is allowed) and that it is refused once
deleted or expired.

Runs against the stack's Garage, with the repository's ``.env`` in the
environment (GARAGE_ADMIN_TOKEN, S3_ENDPOINT_URL, S3_BUCKET_NAME and the
static S3 key, which only places and removes the test objects):
    uv run --no-sync pytest tests/integration/test_storage_credentials.py -m integration -v
"""

from __future__ import annotations

import os
import secrets
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

import boto3
import httpx
import pytest
from botocore.exceptions import ClientError
from goatlib.storage.s3_config import boto_client_kwargs

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (
            os.getenv("GARAGE_ADMIN_TOKEN")
            and os.getenv("S3_ACCESS_KEY_ID")
            and os.getenv("S3_BUCKET_NAME")
        ),
        reason="needs Garage: export GARAGE_ADMIN_TOKEN and the S3_* settings",
    ),
]

ADMIN_URL = os.getenv("GARAGE_ADMIN_URL", "http://localhost:3903")
# The uploads bucket, as the deployment names it (no default: a guessed name
# would test some other bucket, or none).
BUCKET = os.getenv("S3_BUCKET_NAME", "")
REFUSED = {"AccessDenied", "InvalidAccessKeyId", "Forbidden", "403"}


@dataclass(frozen=True)
class JobKey:
    access_key_id: str
    secret_access_key: str


class GarageAdmin:
    """The admin API v2 calls a job key needs, plus a throwaway bucket."""

    def __init__(self) -> None:
        # Ids of the keys this test created: the only keys its teardown may
        # delete (a shared Garage also holds live jobs' goat-job-* keys).
        self.created: list[str] = []
        self.http = httpx.Client(
            base_url=ADMIN_URL,
            headers={"Authorization": f"Bearer {os.environ['GARAGE_ADMIN_TOKEN']}"},
            timeout=10,
        )

    def bucket_id(self, alias: str) -> str:
        response = self.http.get("/v2/GetBucketInfo", params={"globalAlias": alias})
        response.raise_for_status()
        return response.json()["id"]

    def create_bucket(self, alias: str) -> str:
        response = self.http.post("/v2/CreateBucket", json={"globalAlias": alias})
        response.raise_for_status()
        return response.json()["id"]

    def delete_bucket(self, bucket_id: str) -> None:
        response = self.http.post("/v2/DeleteBucket", params={"id": bucket_id})
        if response.status_code != 404:
            response.raise_for_status()

    def create_key(self, *, expires_at: datetime) -> JobKey:
        name = f"goat-job-{int(expires_at.timestamp())}-{secrets.token_hex(6)}"
        response = self.http.post(
            "/v2/CreateKey",
            json={"name": name, "expiration": expires_at.isoformat()},
        )
        response.raise_for_status()
        body = response.json()
        self.created.append(body["accessKeyId"])
        return JobKey(body["accessKeyId"], body["secretAccessKey"])

    def allow(self, key: JobKey, bucket: str, *, read: bool, write: bool) -> None:
        response = self.http.post(
            "/v2/AllowBucketKey",
            json={
                "bucketId": self.bucket_id(bucket),
                "accessKeyId": key.access_key_id,
                "permissions": {"read": read, "write": write, "owner": False},
            },
        )
        response.raise_for_status()

    def key_info(self, key: JobKey) -> dict[str, Any]:
        response = self.http.get("/v2/GetKeyInfo", params={"id": key.access_key_id})
        response.raise_for_status()
        return response.json()

    def delete_key(self, key: JobKey) -> None:
        response = self.http.post("/v2/DeleteKey", params={"id": key.access_key_id})
        if response.status_code != 404:
            response.raise_for_status()

    def deny_static_key(self, bucket_id: str) -> None:
        response = self.http.post(
            "/v2/DenyBucketKey",
            json={
                "bucketId": bucket_id,
                "accessKeyId": os.environ["S3_ACCESS_KEY_ID"],
                "permissions": {"read": True, "write": True, "owner": True},
            },
        )
        if response.status_code != 404:
            response.raise_for_status()


def s3(access_key_id: str, secret_access_key: str) -> Any:
    return boto3.client(
        "s3",
        aws_access_key_id=access_key_id,
        aws_secret_access_key=secret_access_key,
        region_name=os.getenv("S3_REGION", "garage"),
        **boto_client_kwargs(
            endpoint_url=os.getenv("S3_ENDPOINT_URL", "http://localhost:3900"),
            provider=os.getenv("S3_PROVIDER", "garage"),
            force_path_style=True,
        ),
    )


def job_s3(key: JobKey) -> Any:
    return s3(key.access_key_id, key.secret_access_key)


def refusal(call: Any) -> str:
    """The error code of a refused S3 call; fails the test if it succeeds."""
    with pytest.raises(ClientError) as raised:
        call()
    return raised.value.response["Error"]["Code"]


@pytest.fixture()
def admin() -> Iterator[GarageAdmin]:
    garage = GarageAdmin()
    # The uploads bucket the tests read must exist, or every refusal below
    # could come from a missing bucket instead of the key's grants.
    assert garage.bucket_id(BUCKET)
    try:
        yield garage
    finally:
        try:
            for key_id in garage.created:
                garage.delete_key(JobKey(key_id, ""))
        finally:
            garage.http.close()


@pytest.fixture()
def other_bucket(admin: GarageAdmin) -> Iterator[str]:
    """A throwaway bucket holding one object, never allowed to the job key."""
    alias = f"goat-job-test-{os.getpid()}-{secrets.token_hex(3)}"
    bucket_id = admin.create_bucket(alias)
    static = s3(os.environ["S3_ACCESS_KEY_ID"], os.environ["S3_SECRET_ACCESS_KEY"])
    try:
        admin.http.post(
            "/v2/AllowBucketKey",
            json={
                "bucketId": bucket_id,
                "accessKeyId": os.environ["S3_ACCESS_KEY_ID"],
                "permissions": {"read": True, "write": True, "owner": False},
            },
        ).raise_for_status()
        static.put_object(Bucket=alias, Key="other.txt", Body=b"other bucket")
        yield alias
    finally:
        # Each step runs even when an earlier one fails, so neither the bucket
        # nor the static key's grant on it is left behind.
        try:
            static.delete_object(Bucket=alias, Key="other.txt")
        finally:
            try:
                admin.deny_static_key(bucket_id)
            finally:
                admin.delete_bucket(bucket_id)


@pytest.fixture()
def uploads() -> Iterator[dict[str, str]]:
    """One upload in each of two users' prefixes, placed with the static key."""
    static = s3(os.environ["S3_ACCESS_KEY_ID"], os.environ["S3_SECRET_ACCESS_KEY"])
    base = os.getenv("S3_BUCKET_PATH", "").strip("/")
    keys = {
        who: "/".join(
            part
            for part in (
                base,
                f"users/{uuid.uuid4()}/imports/uploads/job-key-test-{os.getpid()}.txt",
            )
            if part
        )
        for who in ("mine", "other")
    }
    for who, key in keys.items():
        static.put_object(Bucket=BUCKET, Key=key, Body=who.encode())
    yield keys
    for key in keys.values():
        static.delete_object(Bucket=BUCKET, Key=key)


def _in_one_hour() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0) + timedelta(hours=1)


def test_job_key_reads_its_bucket_until_deleted(
    admin: GarageAdmin, uploads: dict[str, str]
) -> None:
    key = admin.create_key(expires_at=_in_one_hour())
    admin.allow(key, BUCKET, read=True, write=False)
    client = job_s3(key)
    body = client.get_object(Bucket=BUCKET, Key=uploads["mine"])["Body"].read()
    assert body == b"mine"

    admin.delete_key(key)
    assert refusal(lambda: client.get_object(Bucket=BUCKET, Key=uploads["mine"])) in (
        REFUSED
    )


def test_job_key_scope_is_the_whole_bucket(
    admin: GarageAdmin, uploads: dict[str, str], other_bucket: str
) -> None:
    """Garage has no prefix grants: a key allowed on the uploads bucket reads
    another user's upload too. Read only means no writes; a bucket the key was
    not allowed on is out of reach (while the static key reads it)."""
    key = admin.create_key(expires_at=_in_one_hour())
    admin.allow(key, BUCKET, read=True, write=False)
    client = job_s3(key)
    assert client.get_object(Bucket=BUCKET, Key=uploads["other"])["Body"].read() == (
        b"other"
    )
    assert (
        refusal(
            lambda: client.put_object(
                Bucket=BUCKET, Key=uploads["mine"] + ".written", Body=b"x"
            )
        )
        in REFUSED
    )
    static = s3(os.environ["S3_ACCESS_KEY_ID"], os.environ["S3_SECRET_ACCESS_KEY"])
    assert static.get_object(Bucket=other_bucket, Key="other.txt")["Body"].read() == (
        b"other bucket"
    )
    assert (
        refusal(lambda: client.get_object(Bucket=other_bucket, Key="other.txt"))
        in REFUSED
    )
    assert refusal(lambda: client.list_objects_v2(Bucket=other_bucket)) in REFUSED


def test_job_key_stops_working_when_it_expires(
    admin: GarageAdmin, uploads: dict[str, str]
) -> None:
    expires_at = datetime.now(timezone.utc).replace(microsecond=0) + timedelta(
        seconds=6
    )
    key = admin.create_key(expires_at=expires_at)
    admin.allow(key, BUCKET, read=True, write=False)
    client = job_s3(key)
    assert client.get_object(Bucket=BUCKET, Key=uploads["mine"])["Body"].read() == (
        b"mine"
    )
    time.sleep(max(0.0, (expires_at - datetime.now(timezone.utc)).total_seconds()) + 2)
    assert admin.key_info(key)["expired"] is True
    assert refusal(lambda: client.get_object(Bucket=BUCKET, Key=uploads["mine"])) in (
        REFUSED
    )


def test_job_key_expiry_is_stored_by_garage(admin: GarageAdmin) -> None:
    """Garage keeps the requested expiration itself, and the expiry in the key's
    name (which revoke_expired, Task 7, reads without a table) agrees with it."""
    expires_at = _in_one_hour()
    key = admin.create_key(expires_at=expires_at)
    info = admin.key_info(key)
    stored = datetime.fromisoformat(info["expiration"].replace("Z", "+00:00"))
    assert abs((stored - expires_at).total_seconds()) <= 2
    assert info["expired"] is False
    name_epoch = int(info["name"].split("-")[2])
    assert abs(name_epoch - stored.timestamp()) <= 2
