"""HTTP client through which the runner executes Dagster bundles.

manager.PipelineRunManager uses it to submit a run's bundle to the code
generation service (``/v1/validate/deployment-bundle`` in background mode),
to poll the durable execution receipt and live progress, and to cancel.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any
from urllib.parse import quote
import httpx


class DagsterExecutionServiceError(RuntimeError):
    """A request to the execution service failed, or the execution did not complete.

    Messages never contain upstream response bodies.
    """

    pass


class CodegenDagsterExecutor:
    """Execute immutable Dagster bundle snapshots in the private codegen service.

    Settings that are not passed come from ``INLUMEN_CODEGEN_SERVICE_URL``,
    ``INLUMEN_CODEGEN_SERVICE_API_KEY`` and ``RUNNER_DAGSTER_TIMEOUT_SECONDS``
    (seconds, default 1800). Instances made by ``for_workspace`` share one
    HTTP client; ``aclose`` closes it for all of them.
    """

    def __init__(
        self,
        *,
        service_url: str | None = None,
        api_key: str | None = None,
        timeout_seconds: int | None = None,
        workspace_id: str = "local-workspace",
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._client = client or httpx.AsyncClient(limits=httpx.Limits(max_connections=100, max_keepalive_connections=50))
        self.workspace_id = workspace_id
        self.service_url = (
            service_url
            or os.getenv("INLUMEN_CODEGEN_SERVICE_URL", "http://codegen:8010")
        ).rstrip("/")
        self.api_key = (
            api_key
            if api_key is not None
            else os.getenv("INLUMEN_CODEGEN_SERVICE_API_KEY", "").strip()
        )
        self.timeout_seconds = timeout_seconds or int(
            os.getenv("RUNNER_DAGSTER_TIMEOUT_SECONDS", "1800")
        )

    def for_workspace(self, workspace_id: str) -> "CodegenDagsterExecutor":
        """Return an executor that sends requests on behalf of the given workspace."""
        return CodegenDagsterExecutor(service_url=self.service_url, api_key=self.api_key,
                                     timeout_seconds=self.timeout_seconds, workspace_id=workspace_id, client=self._client)

    @property
    def configured(self) -> bool:
        """True when both a service URL and an API key are set."""
        return bool(self.service_url and self.api_key)

    async def execute(
        self,
        run_id: str,
        files: list[dict[str, Any]],
        runtime_secrets: dict[str, str],
        options: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Submit a bundle once and wait for the result of its execution.

        ``options`` may hold ``cache`` ("reuse" or "refresh") and
        ``rerun_from``. Returns the execution result (with ``ok``,
        ``validation_report``, ``run_outputs`` and ``step_receipts``). The
        receipt is polled every 2 seconds until ``timeout_seconds`` plus 30
        seconds have passed. Raises DagsterExecutionServiceError when the
        submission fails, the execution was interrupted, or the deadline passes.
        """
        options = options or {}
        accepted = await self._request("POST", "/v1/validate/deployment-bundle?background=true", {
            "execution_id": run_id, "files": files,
            "targets": {"argo": False, "dagster": True}, "mode": "validate",
            "validate_argo": False, "validate_dagster": True, "materialize": True,
            "timeout_seconds": self.timeout_seconds, "runtime_secrets": runtime_secrets,
            "cache_mode": options.get("cache", "reuse"),
            "rerun_from": options.get("rerun_from"),
        }, 30)
        # The worker now owns the durable snapshot. Release uploaded audio/code
        # while this coroutine only polls, rather than retaining every queued bundle.
        files = []
        if accepted.get("status") != "accepted":
            return accepted  # Completed immutable receipt on a duplicate submission.
        deadline = asyncio.get_running_loop().time() + self.timeout_seconds + 30
        while asyncio.get_running_loop().time() < deadline:
            try:
                receipt = await self.result(run_id)
            except DagsterExecutionServiceError:
                # Observation is safe to retry. Submission is never retried: an
                # unknown POST outcome may already own a durable execution.
                await asyncio.sleep(2)
                continue
            if receipt.get("status") == "completed":
                return receipt["result"]
            if receipt.get("status") == "interrupted":
                raise DagsterExecutionServiceError("Execution was interrupted; it will not be replayed.")
            await asyncio.sleep(2)
        raise DagsterExecutionServiceError("Execution did not finish before its deadline.")

    async def aclose(self) -> None:
        await self._client.aclose()

    async def workload(self) -> dict[str, Any]:
        """Return the execution counts of the codegen worker; the request may take at most 2 seconds."""
        return await self._request("GET", "/v1/execution-workload", None, 2)

    async def result(self, run_id: str) -> dict[str, Any]:
        """Return the durable execution receipt of a run; its ``status`` is checked for "completed" or "interrupted"."""
        return await self._request("GET", f"/v1/validate/deployment-bundle/{quote(run_id, safe='')}/result", None, 10)

    async def cancel(self, run_id: str) -> None:
        """Ask the codegen service to stop the installation or materialization of a run."""
        await self._request("DELETE", f"/v1/validate/deployment-bundle/{quote(run_id, safe='')}", None, 10)

    async def progress(self, run_id: str) -> dict[str, Any]:
        """Return the live progress of an active execution (phase, message, recent logs, resources)."""
        return await self._request("GET", f"/v1/validate/deployment-bundle/{quote(run_id, safe='')}/progress", None, 10)

    async def _request(self, method: str, path: str, payload: dict[str, Any] | None,
                       request_timeout_seconds: int | None = None) -> dict[str, Any]:
        if not self.configured:
            raise DagsterExecutionServiceError("Dagster execution service authentication is not configured.")
        try:
            response = await self._client.request(method, f"{self.service_url}{path}", json=payload,
                headers={"Accept": "application/json", "X-InLumen-Workspace-Id": self.workspace_id,
                         "Authorization": f"Bearer {self.api_key}"},
                timeout=request_timeout_seconds or self.timeout_seconds + 30)
            response.raise_for_status()
            parsed = response.json()
        except httpx.HTTPError as exc:
            # Do not echo response bodies: upstream errors can contain runtime secrets.
            raise DagsterExecutionServiceError("Execution service request failed. Check service health and run status.") from exc
        except ValueError as exc:
            raise DagsterExecutionServiceError("Execution service returned invalid JSON.") from exc
        if not isinstance(parsed, dict):
            raise DagsterExecutionServiceError("Execution service returned a non-object response.")
        return parsed
