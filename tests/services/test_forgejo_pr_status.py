"""Tests for Forgejo pull request read-back (D1, GAP-14)."""

import pytest

from services.forgejo_pr_status import (
    ForgejoStatusError,
    fetch_pull_request_status,
)


def _transport(payloads: dict[str, tuple[int, object]]):
    def transport(method: str, url: str, token: str | None):
        entry = payloads.get(url)
        if entry is None:
            return 404, {"message": "not found"}
        return entry

    return transport


def test_normalizes_open_pr_with_passing_checks() -> None:
    transport = _transport(
        {
            "https://forge.example/api/v1/repos/org/dor/pulls/7": (
                200,
                {
                    "number": 7,
                    "state": "open",
                    "merged": False,
                    "title": "feat: dialog",
                    "html_url": "https://forge.example/org/dor/pulls/7",
                    "head": {"sha": "a" * 40},
                },
            ),
            "https://forge.example/api/v1/repos/org/dor/commits/"
            + "a" * 40
            + "/status": (
                200,
                {
                    "statuses": [
                        {"context": "test", "status": "success", "target_url": "u1"},
                        {"context": "lint", "status": "success", "target_url": "u2"},
                    ]
                },
            ),
        }
    )
    status = fetch_pull_request_status(
        "https://forge.example", "org", "dor", 7, token="secret-token", transport=transport
    )
    assert status.state == "open"
    assert not status.merged
    assert status.head_sha == "a" * 40
    assert status.all_checks_passed()


def test_failing_check_blocks() -> None:
    sha = "b" * 40
    transport = _transport(
        {
            "https://forge.example/api/v1/repos/org/dor/pulls/8": (
                200,
                {"number": 8, "state": "open", "merged": False, "head": {"sha": sha}},
            ),
            f"https://forge.example/api/v1/repos/org/dor/commits/{sha}/status": (
                200,
                {
                    "statuses": [
                        {"context": "test", "status": "success"},
                        {"context": "security", "status": "failure"},
                    ]
                },
            ),
        }
    )
    status = fetch_pull_request_status(
        "https://forge.example", "org", "dor", 8, transport=transport
    )
    assert not status.all_checks_passed()
    states = {check.context: check.state for check in status.checks}
    assert states == {"test": "success", "security": "failure"}


def test_merged_pr_reports_merged_state() -> None:
    transport = _transport(
        {
            "https://forge.example/api/v1/repos/org/dor/pulls/9": (
                200,
                {"number": 9, "state": "closed", "merged": True, "head": {"sha": "c" * 40}},
            ),
            "https://forge.example/api/v1/repos/org/dor/commits/" + "c" * 40 + "/status": (
                200,
                {"statuses": []},
            ),
        }
    )
    status = fetch_pull_request_status(
        "https://forge.example", "org", "dor", 9, transport=transport
    )
    assert status.merged
    assert status.state == "merged"
    assert not status.all_checks_passed()


def test_unknown_states_are_treated_as_pending() -> None:
    sha = "d" * 40
    transport = _transport(
        {
            "https://forge.example/api/v1/repos/org/dor/pulls/10": (
                200,
                {"number": 10, "state": "open", "merged": False, "head": {"sha": sha}},
            ),
            f"https://forge.example/api/v1/repos/org/dor/commits/{sha}/status": (
                200,
                {"statuses": [{"context": "weird", "status": "some-new-state"}]},
            ),
        }
    )
    status = fetch_pull_request_status(
        "https://forge.example", "org", "dor", 10, transport=transport
    )
    assert status.checks[0].state == "pending"


def test_error_response_is_redacted() -> None:
    def transport(method: str, url: str, token: str | None):
        raise RuntimeError("boom https://forge.example?token=supersecret")

    with pytest.raises(ForgejoStatusError) as excinfo:
        fetch_pull_request_status(
            "https://forge.example",
            "org",
            "dor",
            11,
            token="supersecret",
            transport=transport,
        )
    assert "supersecret" not in str(excinfo.value)


def test_non_200_pull_request_response_raises() -> None:
    transport = _transport({})
    with pytest.raises(ForgejoStatusError, match="HTTP 404"):
        fetch_pull_request_status(
            "https://forge.example", "org", "dor", 12, transport=transport
        )


def test_rejects_non_http_url() -> None:
    with pytest.raises(ForgejoStatusError, match="http or https"):
        fetch_pull_request_status("file:///etc", "org", "dor", 3)


def test_settings_based_fetch_uses_stored_config(monkeypatch) -> None:
    import services.forgejo
    from services.forgejo_pr_status import fetch_pull_request_status_from_settings

    captured: list[tuple[str, str | None]] = []

    def transport(method: str, url: str, token: str | None):
        captured.append((url, token))
        return (
            200,
            {
                "number": 9,
                "state": "open",
                "merged": False,
                "title": "feat: read-back",
                "html_url": "https://forge.example/org/dor/pulls/9",
                "head": {"sha": "c" * 40},
            },
        )

    monkeypatch.setattr(
        services.forgejo,
        "load",
        lambda database, organization_id: {
            "url": "https://forge.example",
            "owner": "org",
            "token": "stored-secret",
        },
    )
    status = fetch_pull_request_status_from_settings(
        object(), "org-a", "dor", 9, transport=transport
    )
    assert status.number == 9 and status.state == "open"
    urls = [url for url, _ in captured]
    assert any(url.endswith("/org/dor/pulls/9") for url in urls)
    assert all(token == "stored-secret" for _, token in captured)


def test_settings_based_fetch_requires_configuration(monkeypatch) -> None:
    import services.forgejo
    from services.forgejo_pr_status import (
        ForgejoStatusError,
        fetch_pull_request_status_from_settings,
    )

    monkeypatch.setattr(
        services.forgejo, "load", lambda database, organization_id: None
    )
    with pytest.raises(ForgejoStatusError, match="not configured"):
        fetch_pull_request_status_from_settings(object(), "org-a", "dor", 9)
