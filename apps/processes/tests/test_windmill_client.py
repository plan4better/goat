"""Tests for Windmill client."""

from unittest.mock import MagicMock, patch

import httpx
import pytest

from processes.services.windmill_client import (
    WindmillClient,
    WindmillError,
    WindmillJobNotFound,
    windmill_client,
)


class TestWindmillClientInit:
    """Tests for WindmillClient initialization."""

    def test_client_instance_exists(self):
        """Test global client instance is available."""
        assert windmill_client is not None
        assert isinstance(windmill_client, WindmillClient)

    def test_client_lazy_init(self):
        """Test client initializes lazily."""
        client = WindmillClient()
        assert client._client is None

    def test_get_client_creates_instance(self):
        """Test _get_client creates Windmill instance."""
        client = WindmillClient()
        with patch("processes.services.windmill_client.Windmill") as mock_windmill:
            mock_instance = MagicMock()
            mock_windmill.return_value = mock_instance

            result = client._get_client()

            assert result == mock_instance
            mock_windmill.assert_called_once()


class TestWindmillClientRunScriptAsync:
    """Tests for run_script_async method."""

    @pytest.mark.asyncio
    async def test_run_script_async_success(self):
        """Test successful async script execution."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.workspace = "goat"
            mock_response = MagicMock()
            mock_response.text = "job-123-456"
            mock_wm.post.return_value = mock_response
            mock_get_client.return_value = mock_wm

            job_id = await client.run_script_async(
                script_path="f/goat/buffer",
                args={"distance": 100},
            )

            assert job_id == "job-123-456"

    @pytest.mark.asyncio
    async def test_run_script_async_with_schedule(self):
        """Test async script execution with scheduled delay."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.workspace = "goat"
            mock_response = MagicMock()
            mock_response.text = "job-789"
            mock_wm.post.return_value = mock_response
            mock_get_client.return_value = mock_wm

            job_id = await client.run_script_async(
                script_path="f/goat/clip",
                args={"input": "layer-1"},
                scheduled_in_secs=60,
            )

            assert job_id == "job-789"

    @pytest.mark.asyncio
    async def test_run_script_async_error(self):
        """Test error handling in run_script_async."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.workspace = "goat"
            mock_wm.post.side_effect = Exception("Connection failed")
            mock_get_client.return_value = mock_wm

            with pytest.raises(WindmillError) as exc_info:
                await client.run_script_async(
                    script_path="f/goat/buffer",
                    args={},
                )

            assert "Failed to submit job" in str(exc_info.value)


class TestWindmillClientGetJobStatus:
    """Tests for get_job_status method."""

    @pytest.mark.asyncio
    async def test_get_job_status_success(self):
        """Test getting job status."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.get_job.return_value = {
                "id": "job-123",
                "running": True,
                "success": None,
            }
            mock_get_client.return_value = mock_wm

            status = await client.get_job_status("job-123")

            assert status["id"] == "job-123"
            assert status["running"] is True

    @pytest.mark.asyncio
    async def test_get_job_status_not_found(self):
        """Test getting status for nonexistent job."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.get_job.side_effect = Exception("Job not found: 404")
            mock_get_client.return_value = mock_wm

            with pytest.raises(WindmillJobNotFound):
                await client.get_job_status("nonexistent-job")


class TestWindmillClientGetJobStatusSimple:
    """Tests for get_job_status_simple method."""

    @pytest.mark.asyncio
    async def test_get_job_status_simple_running(self):
        """Test getting simple status for running job."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.get_job_status.return_value = "RUNNING"
            mock_get_client.return_value = mock_wm

            status = await client.get_job_status_simple("job-123")

            assert status == "RUNNING"

    @pytest.mark.asyncio
    async def test_get_job_status_simple_completed(self):
        """Test getting simple status for completed job."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.get_job_status.return_value = "COMPLETED"
            mock_get_client.return_value = mock_wm

            status = await client.get_job_status_simple("job-456")

            assert status == "COMPLETED"


class TestWindmillClientGetJobResult:
    """Tests for get_job_result method."""

    @pytest.mark.asyncio
    async def test_get_job_result_success(self):
        """Test getting job result."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.get_result.return_value = {"output": "result-data"}
            mock_get_client.return_value = mock_wm

            result = await client.get_job_result("job-123")

            assert result["output"] == "result-data"

    @pytest.mark.asyncio
    async def test_get_job_result_not_found(self):
        """Test getting result for nonexistent job."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.get_result.side_effect = Exception("not found")
            mock_get_client.return_value = mock_wm

            with pytest.raises(WindmillJobNotFound):
                await client.get_job_result("nonexistent")


class TestWindmillClientCancelJob:
    """Tests for cancel_job method."""

    @pytest.mark.asyncio
    async def test_cancel_job_success(self):
        """Test cancelling a job."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.cancel_job.return_value = "Job cancelled"
            mock_get_client.return_value = mock_wm

            response = await client.cancel_job("job-123", "User requested")

            assert response == "Job cancelled"

    @pytest.mark.asyncio
    async def test_cancel_job_not_found(self):
        """Test cancelling nonexistent job."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.cancel_job.side_effect = Exception("404 not found")
            mock_get_client.return_value = mock_wm

            with pytest.raises(WindmillJobNotFound):
                await client.cancel_job("nonexistent")


class TestWindmillClientListJobs:
    """Tests for list_jobs method."""

    @pytest.mark.asyncio
    async def test_list_jobs_all(self):
        """Test listing all jobs."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_response = MagicMock()
            mock_response.json.return_value = [
                {"id": "job-1", "running": True},
                {"id": "job-2", "running": False},
            ]
            mock_wm.get.return_value = mock_response
            mock_get_client.return_value = mock_wm

            jobs = await client.list_jobs()

            assert len(jobs) == 2
            assert jobs[0]["id"] == "job-1"

    @pytest.mark.asyncio
    async def test_list_jobs_filtered(self):
        """Test listing jobs with filters."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_response = MagicMock()
            mock_response.json.return_value = [{"id": "job-1"}]
            mock_wm.get.return_value = mock_response
            mock_get_client.return_value = mock_wm

            jobs = await client.list_jobs(
                running=True,
                script_path="f/goat/buffer",
                limit=10,
            )

            assert len(jobs) == 1


class TestWindmillClientRunScriptSync:
    """Tests for run_script_sync method."""

    @pytest.mark.asyncio
    async def test_run_script_sync_success(self):
        """Test synchronous script execution."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.run_script_by_path.return_value = {"result": "done"}
            mock_get_client.return_value = mock_wm

            result = await client.run_script_sync(
                script_path="f/goat/simple",
                args={"input": "data"},
            )

            assert result["result"] == "done"

    @pytest.mark.asyncio
    async def test_run_script_sync_with_timeout(self):
        """Test synchronous script execution with timeout."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.run_script_by_path.return_value = {"status": "ok"}
            mock_get_client.return_value = mock_wm

            result = await client.run_script_sync(
                script_path="f/goat/long-running",
                args={},
                timeout=300.0,
            )

            assert result["status"] == "ok"


class TestWindmillClientWaitForJob:
    """Tests for wait_for_job method."""

    @pytest.mark.asyncio
    async def test_wait_for_job_success(self):
        """Test waiting for job completion."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.wait_job.return_value = {"completed": True}
            mock_get_client.return_value = mock_wm

            result = await client.wait_for_job("job-123")

            assert result["completed"] is True

    @pytest.mark.asyncio
    async def test_wait_for_job_with_timeout(self):
        """Test waiting with timeout."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.wait_job.return_value = {"done": True}
            mock_get_client.return_value = mock_wm

            result = await client.wait_for_job("job-456", timeout=60.0)

            assert result["done"] is True


class TestWindmillClientClose:
    """Tests for close method."""

    @pytest.mark.asyncio
    async def test_close_with_client(self):
        """Test closing client with active connection."""
        client = WindmillClient()
        mock_wm = MagicMock()
        mock_http_client = MagicMock()
        mock_wm.client = mock_http_client
        client._client = mock_wm

        await client.close()

        mock_http_client.close.assert_called_once()
        assert client._client is None

    @pytest.mark.asyncio
    async def test_close_without_client(self):
        """Test closing client without active connection."""
        client = WindmillClient()
        client._client = None

        # Should not raise
        await client.close()

        assert client._client is None


class TestWindmillClientWhoami:
    """Tests for whoami method."""

    @pytest.mark.asyncio
    async def test_whoami_success(self):
        """Test getting current user info."""
        client = WindmillClient()

        with patch.object(client, "_get_client") as mock_get_client:
            mock_wm = MagicMock()
            mock_wm.whoami.return_value = {
                "email": "test@example.com",
                "username": "testuser",
            }
            mock_get_client.return_value = mock_wm

            user = await client.whoami()

            assert user["email"] == "test@example.com"
            assert user["username"] == "testuser"


@pytest.mark.asyncio
async def test_run_script_async_names_its_parent_job() -> None:
    client = WindmillClient()
    with patch.object(client, "_get_client") as mock_get_client:
        mock_wm = MagicMock()
        mock_wm.workspace = "goat"
        mock_wm.post.return_value = MagicMock(text="job-1")
        mock_get_client.return_value = mock_wm
        await client.run_script_async("f/goat/tools/buffer", {}, parent_job="p-1")
        assert mock_wm.post.call_args.kwargs["params"] == {"parent_job": "p-1"}
        await client.run_script_async("f/goat/tools/buffer", {})
        assert mock_wm.post.call_args.kwargs["params"] is None


# job_of_token: the job a Windmill job token belongs to (spec 9.4).

STEP = "01a23228-9907-fb20-0dac-f60ba7077089"


def _job_token(**claims: object) -> str:
    import base64
    import json

    def b64(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()

    body = {"workspace_id": "goat", "job_id": STEP, **claims}
    header = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
    return f"jwt_{header}.{b64(json.dumps(body).encode())}.c2lnbmF0dXJl"


class _Windmill:
    """Windmill's whoami and jobs_u/get, recording what is asked."""

    def __init__(self, whoami: int = 200, job: dict | None = None) -> None:
        self.whoami = whoami
        self.job = (
            job
            if job is not None
            else {
                "type": "QueuedJob",
                "id": STEP,
                "running": True,
                "canceled": False,
            }
        )
        self.requests: list[tuple[str, str]] = []

    def __call__(self, request: "httpx.Request") -> "httpx.Response":
        import httpx

        self.requests.append((request.url.path, request.headers["authorization"]))
        if request.url.path.endswith("/users/whoami"):
            return httpx.Response(self.whoami, json={"username": "u"})
        if request.url.path.endswith(f"/jobs_u/get/{STEP}"):
            return httpx.Response(200, json=self.job)
        return httpx.Response(404)


@pytest.fixture
def windmill(monkeypatch: pytest.MonkeyPatch) -> _Windmill:
    import httpx

    from processes.services import windmill_client as module

    fake = _Windmill()
    real = httpx.AsyncClient

    def client(**kwargs: object) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(fake), **kwargs)

    monkeypatch.setattr(module.httpx, "AsyncClient", client)
    monkeypatch.setattr(module.settings, "WINDMILL_URL", "http://windmill.test")
    monkeypatch.setattr(module.settings, "WINDMILL_WORKSPACE", "goat")
    monkeypatch.setenv("WINDMILL_TOKEN", "admin-token")
    return fake


@pytest.mark.asyncio
async def test_job_of_token_of_a_running_job(windmill: _Windmill) -> None:
    token = _job_token()
    assert await WindmillClient().job_of_token(token) == STEP
    # The token itself proves its signature; the job is asked as processes.
    assert windmill.requests == [
        ("/api/w/goat/users/whoami", f"Bearer {token}"),
        (f"/api/w/goat/jobs_u/get/{STEP}", "Bearer admin-token"),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "token",
    [
        "not-a-job-token",
        "jwt_not.a.jwt",
        _job_token(job_id="../../users/whoami"),
        _job_token(job_id=None),
        _job_token(workspace_id="other"),
    ],
    ids=["no jwt", "garbage", "path in claim", "no job id", "other workspace"],
)
async def test_job_of_token_without_a_job_claim(
    windmill: _Windmill, token: str
) -> None:
    assert await WindmillClient().job_of_token(token) is None
    assert windmill.requests == []


@pytest.mark.asyncio
async def test_job_of_token_refused_by_windmill(windmill: _Windmill) -> None:
    """A signature Windmill does not accept (a changed claim): 401."""
    windmill.whoami = 401
    assert await WindmillClient().job_of_token(_job_token()) is None
    assert len(windmill.requests) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "job",
    [
        {"type": "CompletedJob", "id": STEP, "canceled": False},
        {"type": "QueuedJob", "id": STEP, "canceled": True},
        {"type": "QueuedJob", "id": "01a23228-98ce-763f-9d7d-99c70a75df91"},
        [],
    ],
    ids=["completed", "canceled", "other id", "no object"],
)
async def test_job_of_token_of_a_job_that_ended(
    windmill: _Windmill, job: object
) -> None:
    """A job token stays valid for days after its job ended."""
    windmill.job = job  # type: ignore[assignment]
    assert await WindmillClient().job_of_token(_job_token()) is None


@pytest.mark.asyncio
async def test_job_of_token_when_windmill_is_down(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import httpx

    from processes.services import windmill_client as module

    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    real = httpx.AsyncClient
    monkeypatch.setattr(
        module.httpx,
        "AsyncClient",
        lambda **kw: real(transport=httpx.MockTransport(down), **kw),
    )
    token = _job_token()
    assert await WindmillClient().job_of_token(token) is None
    assert token not in caplog.text


@pytest.mark.asyncio
async def test_queued_job_of_token_answers_the_job_record(windmill: _Windmill) -> None:
    """The child-job route reads the parent's script, kind and arguments
    from the record the same checks let through."""
    windmill.job = {
        "type": "QueuedJob",
        "id": STEP,
        "running": True,
        "canceled": False,
        "job_kind": "script",
        "script_path": "f/goat/tools/workflow_runner",
        "args": {"user_id": "u"},
    }
    found = await WindmillClient().queued_job_of_token(_job_token())
    assert found == windmill.job
    windmill.job = {**windmill.job, "canceled": True}
    assert await WindmillClient().queued_job_of_token(_job_token()) is None


# get_variable against the real SDK client over a MockTransport: an absent
# variable is an expected answer (processes asks for optional ones at start),
# so nothing logs it as an error, the SDK included.


def _sdk_client(status: int, body: object = None) -> WindmillClient:
    from wmill import Windmill

    def answer(request: httpx.Request) -> httpx.Response:
        assert (
            request.url.path == "/api/w/goat/variables/get_value/f/goat/SOME_VARIABLE"
        )
        return httpx.Response(status, json=body)

    sdk = Windmill(base_url="http://windmill.test", token="t", workspace="goat")
    sdk.client = httpx.Client(
        base_url=sdk.base_url,
        headers=sdk.headers,
        transport=httpx.MockTransport(answer),
    )
    client = WindmillClient()
    client._client = sdk
    return client


@pytest.mark.asyncio
async def test_get_variable_absent_logs_no_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    client = _sdk_client(404, "Variable f/goat/SOME_VARIABLE not found")
    with caplog.at_level(logging.DEBUG):
        assert await client.get_variable("f/goat/SOME_VARIABLE") is None
    loud = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert loud == [], [(r.name, r.getMessage()) for r in loud]


@pytest.mark.asyncio
async def test_get_variable_value() -> None:
    client = _sdk_client(200, "value")
    assert await client.get_variable("f/goat/SOME_VARIABLE") == "value"


@pytest.mark.asyncio
async def test_get_variable_other_failure_raises() -> None:
    client = _sdk_client(500, "boom")
    with pytest.raises(WindmillError):
        await client.get_variable("f/goat/SOME_VARIABLE")


@pytest.mark.asyncio
async def test_run_script_async_posts_off_the_event_loop() -> None:
    """A slow Windmill blocks a worker thread, never the event loop (which
    serves every other request, the grant redemptions included)."""
    import threading

    loop_thread = threading.get_ident()
    posted_on: list[int] = []

    def post(*args: object, **kwargs: object) -> MagicMock:
        posted_on.append(threading.get_ident())
        return MagicMock(text="job-1")

    client = WindmillClient()
    with patch.object(client, "_get_client") as mock_get_client:
        mock_wm = MagicMock()
        mock_wm.workspace = "goat"
        mock_wm.post.side_effect = post
        mock_get_client.return_value = mock_wm
        assert await client.run_script_async("f/goat/tools/buffer", {}) == "job-1"
    assert posted_on and posted_on[0] != loop_thread
