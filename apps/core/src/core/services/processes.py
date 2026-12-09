import logging
from typing import Any
from uuid import UUID

import aiohttp
from core.core.config import settings
from fastapi import HTTPException, status

logger = logging.getLogger(__name__)


def dispatch_never_started(error: BaseException) -> bool:
    """Whether an ``execute_process`` failure rules out the job having started.

    Only two failures do: the processes service is not configured, so no
    request left this process, and the connection was never established, so
    nothing was sent. Everything else is ambiguous — a timeout, a 502 from the
    ingress, a disconnect while waiting — because the submission may have been
    accepted and the job may already be running. A caller that compensates by
    removing what the job operates on must therefore only do so when this
    returns True; otherwise it would pull the ground out from under a live job.
    """
    if isinstance(error, HTTPException):
        # `execute_process` maps every response it did get to 502; 503 is the
        # unconfigured-service guard, raised before any request is made.
        return error.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    # Connecting failed (DNS, refused, TLS): the request was never sent. A
    # ServerDisconnectedError is deliberately not included — that one happens
    # after the request went out.
    return isinstance(error, aiohttp.ClientConnectorError)


#: Submitting a job is one round trip to processes, which hands it to Windmill
#: and answers with the job id. Without a bound, a processes service that
#: accepts the connection and never answers holds the caller for aiohttp's
#: default of five minutes. A timeout is ambiguous (the job may have been
#: accepted), so `dispatch_never_started` stays False for it.
EXECUTE_PROCESS_TIMEOUT_S = 30


async def execute_process(
    *,
    process_id: str,
    inputs: dict,
    access_token: str,
) -> str:
    """Trigger an OGC process (a Windmill job) via the processes service.

    Returns the submitted job id. Raises HTTPException on failure so callers can
    surface the problem (and run any compensating action, e.g. marking a created
    record failed). Callers that want best-effort behaviour should catch it (see
    ``delete_layers_via_processes``).
    """
    if not settings.processes_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Processes service (GOAT_PROCESSES_URL) is not configured",
        )

    url = f"{settings.processes_url}/processes/{process_id}/execution"
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }
    async with aiohttp.ClientSession(
        timeout=aiohttp.ClientTimeout(total=EXECUTE_PROCESS_TIMEOUT_S)
    ) as session:
        async with session.post(
            url, json={"inputs": inputs}, headers=headers
        ) as response:
            if response.status in (200, 201):
                result = await response.json()
                job_id = result.get("jobID", "")
                logger.info("Submitted process %s as job %s", process_id, job_id)
                return job_id
            error_text = await response.text()
            if response.status == 402:
                # Out of credits: say so instead of a generic gateway error.
                raise HTTPException(
                    status_code=status.HTTP_402_PAYMENT_REQUIRED,
                    detail="Organization is out of credits for this period.",
                )
            logger.error(
                "Failed to submit process %s: %s %s",
                process_id,
                response.status,
                error_text,
            )
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=f"Failed to start '{process_id}' job",
            )


def processes_unreachable(error: BaseException) -> bool:
    """Whether an ``execute_process`` failure says processes is not answering
    at all: it is not configured, could not be connected to, or took the
    request and never replied. A refusal it did answer (502) is about one job,
    so the next one may well start; these three would fail every next job too.
    """
    return dispatch_never_started(error) or isinstance(error, TimeoutError)


async def submit_each(*, process_id: str, inputs: list[dict], access_token: str) -> int:
    """Submit one ``process_id`` job per entry of ``inputs``, best effort.

    For callers whose jobs may stay unstarted, because what they operate on
    keeps a pending state that a later request picks up again (a catalog
    layer's materialize). A failure is logged, never raised. Once processes is
    unreachable the rest are not submitted: each would wait for the same
    timeout, so a batch of N would hold its request N times as long for no
    different outcome. Returns how many jobs were submitted.
    """
    submitted = 0
    for index, job_inputs in enumerate(inputs):
        try:
            await execute_process(
                process_id=process_id, inputs=job_inputs, access_token=access_token
            )
        except Exception as e:
            logger.warning("%s for %s did not start: %r", process_id, job_inputs, e)
            if processes_unreachable(e):
                left = len(inputs) - index - 1
                if left:
                    logger.warning(
                        "processes is not answering; %d more %s job(s) not submitted",
                        left,
                        process_id,
                    )
                break
        else:
            submitted += 1
    return submitted


async def delete_bundle_artifacts_via_processes(
    bundle_ids: list[str], access_token: str
) -> None:
    """Remove bundles' built artifacts via the ``bundle_artifact_delete`` process.

    Artifacts live on the data volume, which core does not mount — the same
    reason a layer's DuckLake table and PMTiles are dropped by a worker rather
    than here. Best-effort: called after the bundle rows are already gone, and
    artifacts are regenerable, so a failure is logged and never raised.
    """
    if not bundle_ids:
        return
    try:
        await execute_process(
            process_id="bundle_artifact_delete",
            inputs={"bundle_ids": bundle_ids},
            access_token=access_token,
        )
    except Exception as e:
        logger.warning(
            "Artifact cleanup for %d bundle(s) did not start: %s",
            len(bundle_ids),
            e,
        )


async def delete_layers_via_processes(layer_ids: list[str], access_token: str) -> None:
    """Delete layers' DuckLake tables via the ``layer_delete_multi`` process.

    Best-effort: called after the layers' PostgreSQL records are already gone, so
    a failure here (unconfigured host, processes error) is logged but never
    raised — it must not undo the completed delete.
    """
    if not layer_ids:
        return
    try:
        await execute_process(
            process_id="layer_delete_multi",
            inputs={"layer_ids": layer_ids},
            access_token=access_token,
        )
    except Exception as e:
        logger.warning(
            "DuckLake cleanup for %d layers did not start: %s", len(layer_ids), e
        )


class StyleCheckUnavailable(Exception):  # noqa: N818
    """processes could not check a style (down, timed out, or answered an error)."""


class StyleCheckRefused(StyleCheckUnavailable):
    """processes refused the check (4xx other than 408 and 429): a retry would get
    the same answer, so a save says so instead of being retried."""

    def __init__(self, status: int, message: str = "") -> None:
        super().__init__(message or f"style-check answered {status}")
        self.status = status


#: Refusals that are worth retrying all the same: a timeout, too many requests.
_RETRYABLE_4XX = {408, 429}


#: A style check reads statistics of one layer; it answers in well under this.
STYLE_CHECK_TIMEOUT_S = 30


async def style_check(
    *,
    layer_id: UUID,
    document: dict[str, Any],
    geometry: str | None,
    fingerprint: str | None,
    access_token: str,
    compute: bool = True,
    stored: bool = False,
    filter_cql: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """processes' `style-check`: the document checked against the layer's
    data, with its computed values filled when `compute` (spec 12). Returns
    `{document, issues, feature_count, fields}`; any failure raises
    StyleCheckUnavailable, so a save stores nothing and the browser retries, or
    StyleCheckRefused when a retry would get the same answer."""
    if not settings.processes_url:
        raise StyleCheckUnavailable("GOAT_PROCESSES_URL is not configured")
    url = f"{settings.processes_url}/processes/style-check/execution"
    inputs = {
        "collection": str(layer_id),
        "document": document,
        "geometry": geometry,
        "compute": compute,
        "stored": stored,
        "fingerprint": fingerprint,
    }
    if filter_cql:
        # The project layer's saved filter: classes are computed over the features it keeps.
        inputs["filter"] = filter_cql
    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=STYLE_CHECK_TIMEOUT_S)
        ) as session:
            # Asks for the issues' `params`, what the panel words them from; a
            # processes that does not know the ask ignores the query parameter.
            async with session.post(
                url,
                json={"inputs": inputs},
                params={"issue_params": "true"},
                headers={"Authorization": f"Bearer {access_token}"},
            ) as response:
                if (
                    400 <= response.status < 500
                    and response.status not in _RETRYABLE_4XX
                ):
                    raise StyleCheckRefused(response.status)
                if response.status != 200:
                    raise StyleCheckUnavailable(
                        f"style-check answered {response.status}"
                    )
                return await response.json()
    except (aiohttp.ClientError, TimeoutError) as error:
        raise StyleCheckUnavailable(str(error)) from error
