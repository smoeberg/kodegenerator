"""The two ways to set up a worker host agree and keep agents away from root."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

WORKER = Path(__file__).resolve().parents[1] / "deploy" / "worker"


def test_cloud_init_carries_the_same_settings_example_as_the_script() -> None:
    config = yaml.safe_load((WORKER / "cloud-init.yaml").read_text())
    embedded = next(
        f["content"]
        for f in config["write_files"]
        if f["path"] == "/etc/dor/worker.env.example"
    )
    assert embedded == (WORKER / "worker.env.example").read_text()


def test_the_agent_user_has_no_sudo_on_a_new_host() -> None:
    config = yaml.safe_load((WORKER / "cloud-init.yaml").read_text())
    users = {u["name"]: u for u in config["users"] if isinstance(u, dict)}
    assert "sudo" not in users["dor"] and "ssh_authorized_keys" not in users["dor"]
    assert "sudo" in users["admin"]


def test_the_existing_host_script_refuses_an_agent_user_with_root_paths() -> None:
    script = (WORKER / "setup_existing_host.sh").read_text()
    subprocess.run(["bash", "-n", str(WORKER / "setup_existing_host.sh")], check=True)
    assert re.search(r"for group in sudo admin wheel docker lxd", script)
    assert "/etc/sudoers.d" in script
    # Never writes keys: only the example is copied.
    assert "API_KEY=" not in script
