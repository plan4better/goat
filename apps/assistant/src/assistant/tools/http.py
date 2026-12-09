"""HTTP calls from tools to GOAT's services (spec §7.5, §8.3).

One client per service, bound to its base URL: a tool names a path, never a
host, so no tool can reach anything but core, geoapi, processes, catalog and,
where one is set up, a geocoder (Pelias, else Mapbox). Every call to GOAT's
services carries the run's user token, one to the geocoder its own key instead; the services check permissions as
they do for the web app (but see ``assistant.tools.project`` for the per-layer
gap). Errors become ``ToolFailed`` with a message the model can act on; server
internals of a 5xx are not passed on.
"""

import json
import logging
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import unquote, urlsplit

import httpx
from pydantic_ai.exceptions import ToolFailed

from assistant.config import AssistantSettings
from assistant.login import LoginFailed, token_claims
from assistant.lookup_sandbox import SandboxConfig
from assistant.tls import ssl_context

logger = logging.getLogger(__name__)

Service = Literal["core", "geoapi", "processes", "catalog", "geocoder"]

SERVICE_LABELS: dict[Service, str] = {
    "core": "GOAT core service",
    "geoapi": "GOAT data service",
    "processes": "GOAT analytics service",
    "catalog": "GOAT data catalog",
    "geocoder": "address search service",
}

_DETAIL_CHARS = 300
#: Mapbox's API, for the address search where no Pelias is set up.
MAPBOX_URL = "https://api.mapbox.com"
#: One upload to storage (``upload_presigned``): a layer's file is small, the
#: storage may be far.
UPLOAD_TIMEOUT_SECONDS = 60.0
#: Headers core's presigned upload may ask for; anything else is not sent.
_UPLOAD_HEADERS = frozenset({"content-type", "content-length", "content-md5"})

#: A tool's failure when a service refused the run's sign-in itself
#: (``sign_in_expired``).
SIGN_IN_EXPIRED = (
    "The sign-in expired: the user needs to sign in again (reload the page). "
    "Nothing was read."
)


def _message(service: Service, status: int, detail: str, token_expired: bool) -> str:
    label = SERVICE_LABELS[service]
    # Core answers 401 also when its authorization denies a request, so only a
    # request sent without a token or with an expired one names the sign-in.
    if status == 401 and token_expired:
        return f"The {label} did not accept the user's sign-in. The user may need to sign in again."
    if status == 401:
        return f"The {label} refused the request: the user has no access to this."
    if status == 403:
        return f"The user has no access to this in the {label}."
    if status == 404:
        return f"Not found in the {label}: {detail}"
    if status == 429 or status >= 500:
        return (
            f"The {label} is not available right now (HTTP {status}). Try again later."
        )
    if 300 <= status < 400:
        return f"The {label} answered with a redirect (HTTP {status}), which tools do not follow."
    return f"The {label} rejected the request (HTTP {status}): {detail}"


class ServiceError(ToolFailed):
    """A service answered with an error. ``status`` lets a tool turn a 404 into
    a message that names what was not found."""

    def __init__(
        self,
        service: Service,
        status: int,
        detail: str,
        issues: list[dict[str, Any]] | None = None,
        *,
        token_expired: bool = False,
        body: Any = None,
    ) -> None:
        self.service = service
        self.status = status
        self.detail = detail
        #: The answer's JSON body, None when it had none: core's conflict
        #: answer names the stored revision and who saved it.
        self.body = body
        #: A workflow check's issues when the service refused with them
        #: (processes' 422 for a run with blocking issues); None otherwise.
        self.issues = issues
        #: Whether the request went without a token or with one whose ``exp``
        #: had passed (``sign_in_expired``).
        self.token_expired = token_expired
        super().__init__(_message(service, status, detail, token_expired))


def _token_expired(bearer: str | None) -> bool:
    """Whether ``bearer`` is missing or its ``exp`` has passed. Its claims are
    read without checking the signature: it is the run's own token, and the
    answer only picks the message. A token without a readable ``exp`` counts
    as valid."""
    if not bearer:
        return True
    try:
        exp = token_claims(bearer).get("exp")
    except LoginFailed:
        return False
    if not isinstance(exp, (int, float)) or isinstance(exp, bool):
        return False
    return exp <= time.time()


def sign_in_expired(exc: ServiceError) -> bool:
    """Whether a 401 refused the run's sign-in rather than the request. Core
    answers 401 also when its authorization denies a request (no access, or
    nothing under that id), so only a request sent without a token or with an
    expired one counts; any other 401 means what the tool's 403 means."""
    return exc.status == 401 and exc.token_expired


def service_failed(exc: BaseException) -> bool:
    """Whether a call failed because a service did, not because of what it
    asked: the service answered 429 or a 5xx, did not answer in time, or
    could not be reached. Read from ``exc`` and what caused it (``raise ...
    from``), since a tool may put the failure in words of its own."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        if isinstance(current, ServiceError):
            return current.status == 429 or current.status >= 500
        if isinstance(current, httpx.HTTPError):
            return True
        seen.add(id(current))
        current = current.__cause__
    return False


def _detail(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return response.text[:_DETAIL_CHARS]
    if isinstance(body, dict):
        for key in ("detail", "description", "message"):
            value = body.get(key)
            if isinstance(value, dict):
                value = value.get("detail") or value.get("message") or json.dumps(value)
            if value:
                return str(value)[:_DETAIL_CHARS]
    return json.dumps(body)[:_DETAIL_CHARS]


def _body(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _issues(response: httpx.Response) -> list[dict[str, Any]] | None:
    try:
        body = response.json()
    except ValueError:
        return None
    detail = body.get("detail") if isinstance(body, dict) else None
    issues = detail.get("issues") if isinstance(detail, dict) else None
    if not isinstance(issues, list):
        return None
    return [issue for issue in issues if isinstance(issue, dict)]


def _query(params: Mapping[str, object] | None) -> dict[str, str] | None:
    if params is None:
        return None
    query: dict[str, str] = {}
    for key, value in params.items():
        if value is None:
            continue
        if isinstance(value, bool):
            query[key] = "true" if value else "false"
        elif isinstance(value, (list, tuple)):
            query[key] = ",".join(str(item) for item in value)
        else:
            query[key] = str(value)
    return query


def sandbox_config(settings: AssistantSettings) -> SandboxConfig | None:
    """The lookup sandbox's settings; None (the tool is not offered) without
    ``ASSISTANT_SANDBOX_NSJAIL`` or where that file is not an executable."""
    path = settings.sandbox_nsjail
    if path is None:
        return None
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        logger.warning(
            "ASSISTANT_SANDBOX_NSJAIL is %s, which is not an executable file: "
            "the lookup script is not offered",
            path,
        )
        return None
    return SandboxConfig(
        nsjail=path,
        library_path=settings.sandbox_library_path,
        python=settings.sandbox_python,
    )


@dataclass
class ServiceClients:
    core: httpx.AsyncClient
    geoapi: httpx.AsyncClient
    processes: httpx.AsyncClient
    catalog: httpx.AsyncClient
    #: For refreshing a run's login (``assistant.login``); None with AUTH=False.
    keycloak: httpx.AsyncClient | None = None
    #: The address search's geocoder, None where none is set up: Pelias
    #: (``GEOCODING_URL``) with the Authorization header it takes, else Mapbox
    #: with its access token, sent as the ``access_token`` parameter.
    geocoder: httpx.AsyncClient | None = None
    geocoder_kind: Literal["pelias", "mapbox"] | None = None
    geocoder_authorization: str = field(default="", repr=False)
    geocoder_token: str = field(default="", repr=False)
    #: Uploads to storage through a URL core signed (``upload_presigned``):
    #: no base URL and no credentials of its own, the URL carries them.
    storage: httpx.AsyncClient | None = None
    #: Where nsjail is, for the lookup script (``assistant.lookup_sandbox``);
    #: None where it is not set up, and the tool is then not offered.
    sandbox: SandboxConfig | None = None

    @classmethod
    def from_settings(cls, settings: AssistantSettings) -> "ServiceClients":
        timeout = httpx.Timeout(settings.tool_timeout_seconds, connect=5.0)
        # GOAT_CA_BUNDLE on top of the system CAs, for services and a Keycloak
        # behind a company CA; without it httpx's default verification.
        verify = ssl_context(settings.goat_ca_bundle)

        def client(base_url: str) -> httpx.AsyncClient:
            # No redirects: a service never sends a tool somewhere else.
            return httpx.AsyncClient(
                base_url=base_url.rstrip("/"),
                timeout=timeout,
                follow_redirects=False,
                verify=verify,
            )

        mapbox_token = settings.mapbox_token.get_secret_value().strip()
        geocoder_kind: Literal["pelias", "mapbox"] | None = (
            "pelias" if settings.geocoding_url else "mapbox" if mapbox_token else None
        )
        geocoder_url = {"pelias": settings.geocoding_url, "mapbox": MAPBOX_URL}
        keycloak = (
            client(settings.keycloak_server_url)
            if settings.auth and settings.keycloak_server_url
            else None
        )
        return cls(
            sandbox=sandbox_config(settings),
            core=client(settings.core_url),
            geoapi=client(settings.geoapi_url),
            processes=client(settings.processes_url),
            catalog=client(settings.catalog_url),
            keycloak=keycloak,
            geocoder=client(geocoder_url[geocoder_kind] or "")
            if geocoder_kind
            else None,
            geocoder_kind=geocoder_kind,
            geocoder_authorization=settings.geocoding_authorization.get_secret_value(),
            geocoder_token=mapbox_token,
            storage=httpx.AsyncClient(
                timeout=httpx.Timeout(UPLOAD_TIMEOUT_SECONDS, connect=5.0),
                follow_redirects=False,
                verify=verify,
            ),
        )

    def client(self, service: Service) -> httpx.AsyncClient:
        if service == "geocoder":
            if self.geocoder is None:
                raise ToolFailed("Address search is not set up on this GOAT.")
            return self.geocoder
        by_service: dict[str, httpx.AsyncClient] = {
            "core": self.core,
            "geoapi": self.geoapi,
            "processes": self.processes,
            "catalog": self.catalog,
        }
        try:
            return by_service[service]
        except KeyError:
            raise ValueError(f"Unknown service {service!r}") from None

    async def aclose(self) -> None:
        for client in (
            self.core,
            self.geoapi,
            self.processes,
            self.catalog,
            self.keycloak,
            self.geocoder,
            self.storage,
        ):
            if client is not None:
                await client.aclose()


async def upload_presigned(
    clients: ServiceClients,
    url: str,
    data: bytes,
    headers: Mapping[str, str] | None = None,
) -> None:
    """PUT ``data`` to the URL core signed for an upload (its
    ``datasets/request-upload``), with the headers core named and nothing else:
    no token, since the signature is the permission. The URL comes from core's
    answer, never from the model, so a tool cannot send data anywhere else
    (spec §8.3). Raises ``ToolFailed``."""
    parts = urlsplit(url)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username
        or parts.password
        or clients.storage is None
    ):
        raise ToolFailed("The storage for uploads is not set up on this GOAT.")
    sent = {
        name: value
        for name, value in (headers or {}).items()
        if name.lower() in _UPLOAD_HEADERS
    }
    try:
        response = await clients.storage.put(url, content=data, headers=sent)
    except httpx.HTTPError as exc:
        raise ToolFailed(
            "The storage could not be reached, so the layer was not created."
        ) from exc
    if not response.is_success:
        raise ToolFailed(
            f"The storage refused the upload (HTTP {response.status_code}), so the "
            "layer was not created."
        )


async def call_service(
    clients: ServiceClients,
    service: Service,
    method: str,
    path: str,
    *,
    bearer: str | None,
    params: Mapping[str, object] | None = None,
    json_body: object | None = None,
    headers: Mapping[str, str] | None = None,
) -> Any:
    """One request to a service; the decoded JSON body, or None for an empty one.

    ``headers`` are added to the request's (``Accept-Language``). An
    ``Authorization`` among them, in any spelling, is dropped, with a bearer or
    without one: only the run's own sign-in is sent, and to the geocoder only
    its configured key, never the user's token."""
    # A path on the client's own service and nothing else: no host, no scheme,
    # no query or fragment (those go through ``params``), no control characters,
    # and no dot segments that would climb out of the intended route. Segments
    # are checked after percent-decoding, since a server decodes ``%2e%2e``
    # before it routes; other ``%XX`` escapes (quoted ids) stay allowed.
    if (
        not path.startswith("/")
        or path.startswith("//")
        or "://" in path
        or "?" in path
        or "#" in path
        or "\\" in path
        or not path.isprintable()
        or any(segment in (".", "..") for segment in unquote(path).split("/")[1:])
    ):
        raise ValueError(
            f"A tool may only name a path on its service, got {path[:80]!r}"
        )
    label = SERVICE_LABELS[service]
    # A caller's header never stands in for the run's sign-in, in any spelling.
    sent = {"Accept": "application/json"}
    sent.update(
        (name, value)
        for name, value in (headers or {}).items()
        if name.lower() != "authorization"
    )
    if service == "geocoder":
        if clients.geocoder_kind == "mapbox" and clients.geocoder_token:
            params = {**(params or {}), "access_token": clients.geocoder_token}
        elif clients.geocoder_authorization:
            sent["Authorization"] = clients.geocoder_authorization
    elif bearer:
        sent["Authorization"] = f"Bearer {bearer}"
    try:
        response = await clients.client(service).request(
            method, path, params=_query(params), json=json_body, headers=sent
        )
    except httpx.InvalidURL as exc:
        raise ValueError(
            f"A tool may only name a path on its service, got {path[:80]!r}"
        ) from exc
    except httpx.TimeoutException as exc:
        raise ToolFailed(
            f"The {label} did not answer in time. Try a narrower request."
        ) from exc
    except httpx.HTTPError as exc:
        raise ToolFailed(f"The {label} is not reachable right now.") from exc
    # Redirects are not followed (``follow_redirects=False``); a 3xx is an error too.
    if response.status_code >= 300:
        raise ServiceError(
            service,
            response.status_code,
            _detail(response),
            _issues(response),
            token_expired=service != "geocoder"
            and response.status_code == 401
            and _token_expired(bearer),
            body=_body(response),
        )
    if not response.content:
        return None
    try:
        return response.json()
    except ValueError as exc:
        raise ToolFailed(f"The {label} sent an answer that is not JSON.") from exc
