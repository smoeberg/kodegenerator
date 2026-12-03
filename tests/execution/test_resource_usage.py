"""Resource capture per bot run (GAP-38): honest numbers or honest blanks."""

from __future__ import annotations

from execution.resource_usage import child_rusage, disk_usage, resources_between


def test_cpu_is_the_delta_between_two_snapshots() -> None:
    before = {"cpu_seconds": 10.0, "max_rss_kb": 4096.0}
    after = {"cpu_seconds": 12.25, "max_rss_kb": 8192.0}

    resources = resources_between(before, after)

    assert resources == {"cpu_seconds": 2.25, "max_rss_kb": 8192}


def test_a_missing_snapshot_is_an_honest_blank_not_a_zero() -> None:
    assert resources_between(None, {"cpu_seconds": 1.0, "max_rss_kb": 100.0}) == {}
    assert resources_between({"cpu_seconds": 1.0, "max_rss_kb": 100.0}, None) == {}


def test_cpu_never_going_backwards() -> None:
    before = {"cpu_seconds": 10.0, "max_rss_kb": 4096.0}
    after = {"cpu_seconds": 9.0, "max_rss_kb": 4096.0}

    assert resources_between(before, after)["cpu_seconds"] == 0.0


def test_disk_usage_counts_bytes_and_files_but_not_symlinks(tmp_path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x" * 100)
    (tmp_path / "README.md").write_text("y" * 50)
    (tmp_path / "link.py").symlink_to(tmp_path / "src" / "main.py")

    disk = disk_usage(tmp_path)

    assert disk == {"disk_bytes": 150, "disk_files": 2}


def test_disk_usage_of_a_missing_directory_is_blank(tmp_path) -> None:
    assert disk_usage(tmp_path / "gone") == {}


def test_child_rusage_returns_real_numbers() -> None:
    snapshot = child_rusage()

    assert snapshot["cpu_seconds"] >= 0.0
    assert snapshot["max_rss_kb"] >= 0.0
