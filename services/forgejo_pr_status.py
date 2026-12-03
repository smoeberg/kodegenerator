"""Read pull request state back from Forgejo into DOR (D1, GAP-14).

Decision 44 keeps DOR's code in Forgejo, but until now only the write
direction existed (``services/forgejo.py`` pushes; the board approves in
DOR). The autonomous loop needs the read direction: after a bot delivers
its PR, DOR must observe the PR's state, head SHA and per-check statuses
and record them with the run.

The transport is injectable so tests never touch the network. The token
is sent as a header only and is redacted from every error message. This
module never merges anything; it only reads.
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

Transport = Callable[[str, str, str | None], tuple[int, Any]]

_SUCCESS_STATES = {"success"}
_PENDING_STATES = {"pending", "warning"}
_FAILURE_STATES = {"error", "failure"}


class ForgejoStatusError(RuntimeError):
    """Raised when the Forgejo read-back fails; the token is always redacted."""


@dataclass(frozen=True)
class CheckStatus:
    """One commit status reported by Forgejo."""

    context: str
    state: str  # normalized: "pending" | "success" | "failure"
    target_url: str = ""


@dataclass(frozen=True)
class PullRequestStatus:
    """Normalized read-back of one Forgejo pull request."""

    number: int
    state: str  # "open" | "closed"
    merged: bool
    title: str
    head_sha: str
    url: str
    checks: tuple[CheckStatus, ...]

    def all_checks_passed(self) -> bool:
        """True when every reported check passed and at least one exists."""
        return bool(self.checks) and all(c.state == "success" for c in self.checks)


def _normalize_state(state: str) -> str:
    if state in _SUCCESS_STATES:
        return "success"
    if state in _PENDING_STATES:
        return "pending"
    if state in _FAILURE_STATES:
        return "failure"
    return "pending"


def _redact(text: str, token: str | None) -> str:
    if token and token in text:
        return text.replace(token, "***")
    return text


def _default_transport(method: str, url: str, token: str | None) -> tuple[int, Any]:
    if not url.startswith(("http://", "https://")):
        raise ForgejoStatusError("forgejo url must use http or https")
    request = urllib.request.Request(url, method=method)
    if token:
        request.add_header("Authorization", f"token {token}")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:  # nosec B310 - URL is explicitly restricted to HTTP(S).
            return response.status, json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - redacted, wrapped below
        raise ForgejoStatusError(_redact(f"forgejo request failed: {exc}", token)) from exc


def fetch_pull_request_status(
    base_url: str,
    owner: str,
    repo: str,
    number: int,
    token: str | None = None,
    transport: Transport | None = None,
) -> PullRequestStatus:
    """Fetch and normalize one pull request's state and commit statuses."""
    call = transport or _default_transport
    base = base_url.rstrip("/")

    def call_redacted(method: str, url: str) -> tuple[int, Any]:
        try:
            return call(method, url, token)
        except ForgejoStatusError:
            raise
        except Exception as exc:  # noqa: BLE001 - redacted, wrapped below
            raise ForgejoStatusError(
                _redact(f"forgejo request failed: {exc}", token)
            ) from exc

    status, pr = call_redacted(
        "GET", f"{base}/api/v1/repos/{owner}/{repo}/pulls/{number}"
    )
    if status != 200 or not isinstance(pr, dict):
        raise ForgejoStatusError(f"unexpected pull request response (HTTP {status})")

    head = pr.get("head") or {}
    head_sha = str(head.get("sha") or "")
    checks: list[CheckStatus] = []
    if head_sha:
        status_code, combined = call_redacted(
            "GET", f"{base}/api/v1/repos/{owner}/{repo}/commits/{head_sha}/status"
        )
        if status_code == 200 and isinstance(combined, dict):
            for entry in combined.get("statuses") or []:
                if not isinstance(entry, dict):
                    continue
                checks.append(
                    CheckStatus(
                        context=str(entry.get("context") or "default"),
                        state=_normalize_state(str(entry.get("status") or "pending")),
                        target_url=str(entry.get("target_url") or ""),
                    )
                )

    return PullRequestStatus(
        number=int(pr.get("number") or number),
        state="merged" if pr.get("merged") else str(pr.get("state") or "open"),
        merged=bool(pr.get("merged")),
        title=str(pr.get("title") or ""),
        head_sha=head_sha,
        url=str(pr.get("html_url") or ""),
        checks=tuple(checks),
    )


def fetch_pull_request_status_from_settings(
    database: Any,
    organization_id: str,
    repo: str,
    number: int,
    *,
    transport: Transport | None = None,
) -> PullRequestStatus:
    """Read one pull request back using the stored Forgejo integration.

    The URL, owner and (encrypted-at-rest) token come from
    ``services.forgejo.load`` so the GUI transport never handles secrets
    itself. The token is never returned to callers; it only travels as a
    request header and is redacted from every error.
    """
    from services.forgejo import load as load_forgejo_settings

    config = load_forgejo_settings(database, organization_id)
    if not config or not config.get("url") or not config.get("owner"):
        raise ForgejoStatusError("forgejo integration is not configured")
    token = str(config.get("token") or "") or None
    return fetch_pull_request_status(
        str(config["url"]),
        str(config["owner"]),
        repo,
        number,
        token=token,
        transport=transport,
    )
