"""The factory worker container gets what its sandbox needs and nothing more."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


def service() -> dict:
    return yaml.safe_load((ROOT / "compose.yml").read_text())["services"]["factory-worker"]


def test_the_factory_worker_lifts_only_what_bubblewrap_needs() -> None:
    worker = service()
    assert set(worker["security_opt"]) == {
        "no-new-privileges:true",
        "seccomp=unconfined",
        "apparmor=unconfined",
        "systempaths=unconfined",
    }
    assert worker["cap_drop"] == ["ALL"] and "cap_add" not in worker
    assert worker.get("privileged") is not True
    assert worker["read_only"] is True
    mounts = " ".join(str(v) for v in worker.get("volumes") or [])
    assert "docker.sock" not in mounts and mounts == "factory-data:/srv/dor"
    assert worker["deploy"]["replicas"] == 1  # one repository writer per project
    assert worker["environment"]["DOR_CHECK_SANDBOX"] == "required"
    # Its own runtime role, validated at start; no queue-worker identity.
    assert worker["environment"]["DOR_RUNTIME_ROLE"] == "factory-worker"
    assert "dor_worker_credential" not in worker["secrets"]
    assert "DOR_WORKER_CREDENTIAL_FILE" not in worker["environment"]
    assert worker["build"]["target"] == "factory-worker"


def test_the_other_services_do_not_get_the_factory_image() -> None:
    services = yaml.safe_load((ROOT / "compose.yml").read_text())["services"]
    for name in ("api", "worker", "dashboard", "migrate"):
        assert services[name]["build"]["target"] == "runtime", name
        assert "seccomp=unconfined" not in (services[name].get("security_opt") or [])


def test_the_factory_image_runs_as_the_unprivileged_user() -> None:
    dockerfile = (ROOT / "docker" / "Dockerfile.runtime").read_text()
    stage = dockerfile.split("AS factory-worker", 1)[1]
    assert stage.strip().splitlines()[-2].strip() == "USER kodegen"
    assert "bubblewrap" in stage and "@openai/codex" in stage
