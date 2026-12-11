"""The factory worker's side of the factory-run API.

The worker signs in with its worker identity and keeps a short-lived token,
renewed before it runs out, so a sprint longer than the token's lifetime
keeps reporting. Three adapters sit on top: the milestone store, the agent
log store and the event sink the milestone runner uses.
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import threading
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import requests

from services.agent_log_store import AgentLogError, _encode
from services.secure_http import validate_http_url
from services.tenant_paths import checked_organization

#: Renew the token this many seconds before it expires.
RENEW_MARGIN = 120
TIMEOUT = 30


class FactoryApiError(RuntimeError):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class FactoryApi:
    def __init__(
        self,
        base_url: str,
        organization_id: str,
        *,
        service_id: str,
        credential: str,
        instance_id: str | None = None,
        session: requests.Session | None = None,
    ) -> None:
        self.organization_id = checked_organization(organization_id)
        self._base = (
            f"{validate_http_url(base_url).rstrip('/')}"
            f"/api/v1/factory/organizations/{self.organization_id}"
        )
        self._service_id = service_id
        self._credential = credential
        self._instance_id = (
            instance_id or socket.gethostname().split(".")[0] or "worker"
        )
        self._http = session or requests.Session()
        self._token: str | None = None
        self._expires = 0.0
        self._lock = threading.Lock()

    @classmethod
    def from_environment(cls, organization_id: str) -> FactoryApi | None:
        """The registered worker, or None if this host has no worker identity."""
        url = os.getenv("DOR_API_URL", "").strip()
        service = os.getenv("DOR_FACTORY_WORKER_ID", "").strip()
        credential = os.getenv("DOR_FACTORY_WORKER_CREDENTIAL", "").strip()
        if not (url and service and credential):
            return None
        return cls(url, organization_id, service_id=service, credential=credential)

    @property
    def source(self) -> str:
        return f"{self._service_id}@{self._instance_id}"

    def _sign_in(self) -> str:
        with self._lock:
            if self._token and time.monotonic() < self._expires - RENEW_MARGIN:
                return self._token
            response = self._http.post(
                f"{self._base}/worker-token",
                json={
                    "service_id": self._service_id,
                    "instance_id": self._instance_id,
                    "credential": self._credential,
                },
                timeout=TIMEOUT,
            )
            if response.status_code != 200:
                raise FactoryApiError(
                    f"worker sign-in failed ({response.status_code})",
                    response.status_code,
                )
            body = response.json()
            self._token = body["access_token"]
            self._expires = time.monotonic() + int(body.get("expires_in", 1800))
            return self._token

    def call(
        self, method: str, path: str, *, json_body: Any = None, params: Any = None
    ) -> Any:
        for attempt in (1, 2):
            token = self._sign_in()
            response = self._http.request(
                method,
                f"{self._base}{path}",
                json=json_body,
                params=params,
                headers={"Authorization": f"Bearer {token}"},
                timeout=TIMEOUT,
            )
            if response.status_code == 401 and attempt == 1:
                with self._lock:
                    self._token = None  # signed in again with the next attempt
                continue
            if response.status_code >= 400:
                try:
                    detail = response.json().get("detail")
                except ValueError:
                    detail = response.text[:300]
                raise FactoryApiError(
                    f"{method} {path}: {response.status_code} {detail}",
                    response.status_code,
                )
            return response.json() if response.content else None
        raise FactoryApiError(f"{method} {path}: not authorized", 401)

    def send_events(self, events: Sequence[Mapping[str, Any]]) -> None:
        for start in range(0, len(events), 500):
            self.call(
                "POST",
                "/events",
                json_body={"events": list(events[start : start + 500])},
            )

    def record_execution_receipt(self, manifest: Mapping[str, Any]) -> dict[str, Any]:
        """Persist a runner-produced manifest under this authenticated worker."""
        return self.call(
            "POST", "/execution-receipts", json_body=_jsonable(manifest)
        )


class ApiMilestoneStore:
    """``FileMilestoneStore``'s interface, kept in DOR: the GUI sees the state."""

    def __init__(self, api: FactoryApi) -> None:
        self._api = api
        self.organization_id = api.organization_id

    def get(self, milestone_id: str) -> dict[str, Any]:
        from execution.milestone import MilestoneError

        try:
            return self._api.call("GET", f"/milestones/{milestone_id}")
        except FactoryApiError as exc:
            if exc.status == 404:
                raise MilestoneError(f"no milestone {milestone_id}") from exc
            raise

    def create(self, state: Mapping[str, Any]) -> dict[str, Any]:
        from execution.milestone import MilestoneError

        try:
            return self._api.call("POST", "/milestones", json_body=_jsonable(state))
        except FactoryApiError as exc:
            if exc.status == 409:
                raise MilestoneError(
                    f"milestone {state['milestone_id']} already exists"
                ) from exc
            raise

    def put(self, state: Mapping[str, Any]) -> dict[str, Any]:
        from execution.milestone import MilestoneError

        try:
            return self._api.call(
                "PUT",
                f"/milestones/{state['milestone_id']}",
                json_body=_jsonable(state),
            )
        except FactoryApiError as exc:
            if exc.status == 409:
                raise MilestoneError("milestone state changed concurrently") from exc
            raise

    def write_copy(self, milestone_id: str, target: Path) -> None:
        target.write_text(
            json.dumps(self.get(milestone_id), indent=2, sort_keys=True),
            encoding="utf-8",
        )


class ApiAgentLogStore:
    """``FileAgentLogStore``'s interface: entries go to DOR, content-addressed."""

    def __init__(self, api: FactoryApi) -> None:
        self._api = api
        self.organization_id = api.organization_id

    def put(self, entry: Mapping[str, Any], workflow_id: str | None = None) -> str:
        data = _encode(entry)
        digest = hashlib.sha256(data).hexdigest()
        body: dict[str, Any] = {"content": data.decode("utf-8")}
        if workflow_id is not None:
            body["workflow_id"] = workflow_id
        self._api.call("PUT", f"/agent-logs/{digest}", json_body=body)
        return f"sha256:{digest}"

    def get(self, reference: str) -> dict[str, Any]:
        if not reference.startswith("sha256:"):
            raise AgentLogError(f"invalid agent log reference {reference!r}")
        try:
            return self._api.call("GET", f"/agent-logs/{reference.split(':', 1)[1]}")
        except FactoryApiError as exc:
            raise AgentLogError(f"agent log {reference}: {exc}") from exc


def _jsonable(value: Mapping[str, Any]) -> dict[str, Any]:
    return json.loads(json.dumps(dict(value), default=str))
