"""Forgejo as the store for the factory's code (decision 44).

DOR decides; Forgejo keeps. The factory keeps each project's repository
itself and, after every board command, pushes it to Forgejo:

* ``main`` and the ``known-good/*`` tags, never forced: they only move
  forward, and a rejected push means someone changed Forgejo by hand;
* the running ``milestone/*`` branch, forced and pruned: it is rebased on
  ``main`` at every sprint start and deleted when merged (decision 34), so
  Forgejo shows the same branch DOR works on.

No pull request is merged in Forgejo; the board approves in DOR.

The address, the owner (a Forgejo user or organization) and an access token
are entered under Administration → Forgejo. The token is stored encrypted and
reaches git only through the environment of the push, never its arguments,
a file or the log.
"""

from __future__ import annotations

import base64
import os
import subprocess
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlparse

import requests

SETTING_KEY = "integration.forgejo"
TIMEOUT = (3.05, 10.0)
PUSH_TIMEOUT = 300
REFSPECS = (
    "refs/heads/main:refs/heads/main",
    "+refs/heads/milestone/*:refs/heads/milestone/*",
    "refs/tags/known-good/*:refs/tags/known-good/*",
)


class ForgejoError(RuntimeError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def clean_url(value: str) -> str:
    """An http(s) base URL without credentials, query or trailing slash."""
    value = str(value or "").strip().rstrip("/")
    try:
        parsed = urlparse(value)
    except ValueError as exc:
        raise ValueError("URL'en er ugyldig") from exc
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("URL'en skal starte med http:// eller https://")
    if parsed.username or parsed.password:
        raise ValueError("Brugernavn eller adgangskode må ikke ligge i URL'en")
    if parsed.query or parsed.fragment:
        raise ValueError("URL'en må ikke have parametre")
    return value


def repository_name(project: str) -> str:
    name = "".join(c if c.isalnum() or c in "-_." else "-" for c in str(project))
    return name.strip(".-") or "project"


def load(database: Any, organization_id: str) -> dict[str, Any] | None:
    """The stored configuration with its token, or None when not set up."""
    from services.runtime_settings import RuntimeSettingsStore

    store = RuntimeSettingsStore(database)
    row = store.get(organization_id, SETTING_KEY)
    if not row:
        return None
    value = row.get("value") or {}
    token = store.secret(organization_id, SETTING_KEY)
    return {
        "url": str(value.get("url") or ""),
        "owner": str(value.get("owner") or ""),
        "token": token or "",
        "updated_by": row.get("updated_by"),
        "updated_at": row.get("updated_at"),
    }


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"token {token}", "Accept": "application/json"}


def check(
    url: str, owner: str, token: str, *, session: Any = None
) -> dict[str, Any]:
    """Bounded status: can DOR sign in and does the owner exist?

    Never returns the token, upstream bodies or headers.
    """
    result: dict[str, Any] = {
        "integration": "forgejo",
        "checked_at": _now(),
        "configured": bool(url and owner and token),
        "reachable": False,
        "verified": False,
        "error": None,
        "user": None,
        "owner_kind": None,
    }
    if not result["configured"]:
        result["error"] = "not_configured"
        return result
    http = session or requests
    try:
        response = http.get(f"{url}/api/v1/user", headers=_headers(token), timeout=TIMEOUT)
    except requests.Timeout:
        result["error"] = "timeout"
        return result
    except requests.RequestException:
        result["error"] = "connection_error"
        return result
    result["reachable"] = True
    if response.status_code in {401, 403}:
        result["error"] = "authentication_failed"
        return result
    if response.status_code != 200:
        result["error"] = f"http_{response.status_code}"
        return result
    try:
        user = str(response.json().get("login") or "")
    except ValueError:
        result["error"] = "invalid_response"
        return result
    result["user"] = user
    kind = owner_kind(url, owner, token, user=user, session=http)
    if kind is None:
        result["error"] = "owner_not_found"
        return result
    result.update(owner_kind=kind, verified=True)
    return result


def owner_kind(
    url: str, owner: str, token: str, *, user: str, session: Any = None
) -> str | None:
    """"user" when the owner is the token's own user, "org" for an organization."""
    if owner.lower() == user.lower():
        return "user"
    http = session or requests
    response = http.get(
        f"{url}/api/v1/orgs/{quote(owner, safe='')}",
        headers=_headers(token),
        timeout=TIMEOUT,
    )
    return "org" if response.status_code == 200 else None


def ensure_repository(
    url: str, owner: str, token: str, name: str, *, session: Any = None
) -> dict[str, Any]:
    """The project's repository in Forgejo; created private and empty if missing."""
    http = session or requests
    path = f"{quote(owner, safe='')}/{quote(name, safe='')}"
    response = http.get(f"{url}/api/v1/repos/{path}", headers=_headers(token), timeout=TIMEOUT)
    if response.status_code == 200:
        return {"created": False, "repository": f"{owner}/{name}"}
    if response.status_code != 404:
        raise ForgejoError(f"Forgejo svarede {response.status_code} på {owner}/{name}")
    status = check(url, owner, token, session=http)
    if not status["verified"]:
        raise ForgejoError(f"Forgejo kan ikke bruges: {status['error']}")
    target = (
        f"{url}/api/v1/user/repos"
        if status["owner_kind"] == "user"
        else f"{url}/api/v1/orgs/{quote(owner, safe='')}/repos"
    )
    created = http.post(
        target,
        headers=_headers(token),
        json={
            "name": name,
            "private": True,
            "auto_init": False,
            "default_branch": "main",
            "description": "Bygget af DOR's fabrik. Ændres kun gennem DOR.",
        },
        timeout=TIMEOUT,
    )
    if created.status_code not in {201, 409}:
        raise ForgejoError(
            f"Forgejo kunne ikke oprette {owner}/{name} ({created.status_code})"
        )
    return {"created": created.status_code == 201, "repository": f"{owner}/{name}"}


def remote_url(url: str, owner: str, name: str) -> str:
    return f"{url}/{quote(owner, safe='')}/{quote(name, safe='')}.git"


def _auth_environment(user: str, token: str) -> dict[str, str]:
    """git reads the header from its environment; ``ps`` and logs never see it."""
    basic = base64.b64encode(f"{user}:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.extraHeader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
    }


def _redact(text: str, *secrets: str) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


def push(
    repository: Path | str,
    remote: str,
    *,
    auth: Mapping[str, str] | None = None,
    secrets: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Push main, the milestone branches and the known-good tags to ``remote``.

    Returns {"ok", "refs", "detail"}; a rejected ref is reported, not raised.
    """
    env = {
        **os.environ,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_ASKPASS": "/bin/false",
        **(auth or {}),
    }
    result = subprocess.run(
        ["git", "push", "--porcelain", "--prune", remote, *REFSPECS],
        cwd=repository,
        env=env,
        text=True,
        capture_output=True,
        timeout=PUSH_TIMEOUT,
        check=False,
    )
    # --porcelain: "<flag>\t<from>:<to>\t<summary>"; "=" is up to date, "!" rejected.
    lines = [line.split("\t") for line in result.stdout.splitlines() if "\t" in line]
    refs = [p[1].split(":")[-1] for p in lines if p[0][:1] in {" ", "+", "-", "*"}]
    rejected = [p[1].split(":")[-1] for p in lines if p[0][:1] == "!"]
    detail = _redact((result.stderr or result.stdout).strip(), *secrets)[-1500:]
    ok = result.returncode == 0 and not rejected
    return {
        "ok": ok,
        "refs": refs,
        "rejected": rejected,
        "detail": "" if ok else detail,
    }


def mirror(
    database: Any, organization_id: str, repository: Path | str, project: str
) -> dict[str, Any] | None:
    """Push the project's repository to the organization's Forgejo.

    None when Forgejo is not set up for the organization.
    """
    config = load(database, organization_id)
    if not config or not (config["url"] and config["owner"] and config["token"]):
        return None
    url, owner, token = config["url"], config["owner"], config["token"]
    name = repository_name(project)
    pushed_at = _now()
    try:
        status = check(url, owner, token)
        if not status["verified"]:
            raise ForgejoError(f"Forgejo kan ikke bruges: {status['error']}")
        ensure_repository(url, owner, token, name)
        outcome = push(
            repository,
            remote_url(url, owner, name),
            auth=_auth_environment(str(status["user"]), token),
            secrets=(token,),
        )
    except (ForgejoError, requests.RequestException, subprocess.SubprocessError) as exc:
        outcome = {
            "ok": False,
            "refs": [],
            "rejected": [],
            "detail": _redact(f"{type(exc).__name__}: {exc}", token),
        }
    return {**outcome, "repository": f"{owner}/{name}", "url": url, "at": pushed_at}
