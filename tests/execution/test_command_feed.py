"""GAP-35/37: live command feed read-model tests."""

from __future__ import annotations

from execution.command_feed import command_feed
from execution.factory_events import record


def events():
    return [
        record("package_started", "start", milestone_id="M1", package="module-a"),
        record(
            "coder_started",
            "Forsøg 1 (initial): claude-code",
            milestone_id="M1",
            package="module-a",
            attempt=1,
            attempt_kind="initial",
            agent="claude-code",
            model="claude-x",
        ),
        record(
            "coder_finished",
            "Forsøg 1: delivered, 12,0 s",
            milestone_id="M1",
            package="module-a",
            attempt=1,
            status="delivered",
            branch="factory/module-a-a1",
            head_sha="a" * 40,
            log_reference="sha256:" + "1" * 64,
            job={"seconds": 12.0},
        ),
        record(
            "tests_finished",
            "Forsøg 1: tests passed (8.4 s)",
            milestone_id="M1",
            package="module-a",
            attempt=1,
            status="passed",
            argv=["make", "test"],
            source="Makefile: test target",
            exit_code=0,
            duration_seconds=8.4,
        ),
        record(
            "suite_started",
            "Hele testsuiten kører på den integrerede milestone",
            milestone_id="M1",
            head_sha="b" * 40,
        ),
        record(
            "suite_finished",
            "Hele testsuiten: passed (exit 0)",
            milestone_id="M1",
            status="passed",
            exit_code=0,
        ),
    ]


def test_one_row_per_executed_command() -> None:
    feed = command_feed(events())

    assert [(row["kind"], row["status"]) for row in feed] == [
        ("agent", "delivered"),
        ("test", "passed"),
        ("suite", "passed"),
    ]
    agent = feed[0]
    assert agent["command"] == "claude-code"
    assert agent["agent"] == "claude-code · claude-x"
    assert agent["duration_seconds"] == 12.0
    assert agent["package"] == "module-a"
    test_row = feed[1]
    assert test_row["command"] == "make test"
    assert test_row["exit_code"] == 0
    assert test_row["duration_seconds"] == 8.4
    assert test_row["agent"] == "claude-code · claude-x"
    suite = feed[2]
    assert suite["command"] == "milestone test suite"
    assert suite["exit_code"] == 0
    assert suite["finished_at"]


def test_a_command_without_its_closing_event_is_running() -> None:
    feed = command_feed(events()[:2])

    assert len(feed) == 1
    assert feed[0]["status"] == "running"
    assert feed[0]["duration_seconds"] is None
    assert feed[0]["finished_at"] is None


def test_a_suite_that_never_finishes_stays_visible() -> None:
    feed = command_feed([e for e in events() if e["kind"] != "suite_finished"])

    assert [row["status"] for row in feed if row["kind"] == "suite"] == ["running"]


def test_test_command_falls_back_to_its_source() -> None:
    feed = command_feed(
        [
            record(
                "tests_finished",
                "Forsøg 1: tests not_run",
                milestone_id="M1",
                package="module-a",
                attempt=1,
                status="not_run",
                source="no test command discovered",
            )
        ]
    )

    assert feed[0]["command"] == "no test command discovered"
    assert feed[0]["agent"] is None
