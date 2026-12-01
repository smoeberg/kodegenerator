"""The factory's setup, kept in DOR and made in the web app.

An organization admin enters the producers' API keys and applies the role
assignment from ``config/first_run/factory.yaml`` under Administration →
Fabriksopsætning. The keys are stored encrypted (``BotProviderCredentialStore``),
the Bot Catalog entries are created through the governed API, and the
assignment of roles to Bot Catalog profiles and of the coding agents to their
connections is stored as the ``factory.setup`` runtime setting.

Everything that used to read a role's profile from an environment variable
reads it from here first; the environment variable remains only a fallback
for development and tests.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

SETTING_KEY = "factory.setup"
CONFIG_PATH = (
    Path(__file__).resolve().parents[1] / "config" / "first_run" / "factory.yaml"
)
AGENT_SLOTS = ("test_designer", "coder")


class FactorySetupError(RuntimeError):
    pass


def load_config(path: Path = CONFIG_PATH) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def in_dor_stack() -> bool:
    """This process is a DOR service (api or worker) with DOR's database.

    A process outside the stack (a developer's shell, a host worker, a test)
    must not read settings from whatever database URL happens to be set, nor
    fall back to a local SQLite file.
    """
    return os.getenv("DOR_RUNTIME_ROLE", "").strip().lower() in {
        "api",
        "factory-worker",
        "worker",
    } and bool(os.getenv("DATABASE_URL", "").strip())


def _store():
    """The runtime settings of this DOR installation, or None outside the stack."""
    if not in_dor_stack():
        return None
    from api.dependencies import get_dor
    from services.runtime_settings import RuntimeSettingsStore

    return RuntimeSettingsStore(get_dor().database)


def stored_setup(organization_id: str) -> dict[str, Any] | None:
    store = _store()
    if store is None or not organization_id:
        return None
    row = store.get(organization_id, SETTING_KEY)
    value = (row or {}).get("value")
    return dict(value) if isinstance(value, Mapping) else None


def setup_record(
    config: Mapping[str, Any], *, applied_by: str, catalog_log: list[str]
) -> dict[str, Any]:
    """What is stored: which profile holds which role, which connection each agent uses."""
    connections = {c["connection_id"] for c in config["connections"]}
    agents = {}
    for slot in AGENT_SLOTS:
        agent = dict(config["agents"][slot])
        if agent.get("connection_id") not in connections:
            raise FactorySetupError(
                f"agent {slot} names connection {agent.get('connection_id')!r}, "
                "which the configuration does not define"
            )
        agents[slot] = {
            "agent": agent["agent"],
            "brand": agent["brand"],
            "connection_id": agent["connection_id"],
        }
    return {
        "version": 1,
        "project": config.get("project"),
        "roles": {p["role"]: p["bot_profile_id"] for p in config["profiles"]},
        "agents": agents,
        "applied_by": applied_by,
        "applied_at": datetime.now(timezone.utc).isoformat(),
        "catalog_log": catalog_log,
    }


def profile_for(organization_id: str, role: str, env_name: str) -> str:
    """The Bot Catalog profile holding ``role``: from DOR, else the environment."""
    setup = stored_setup(organization_id)
    if setup:
        value = str((setup.get("roles") or {}).get(role) or "").strip()
        if value:
            return value
    return os.getenv(env_name, "").strip()


def agent_key(organization_id: str, slot: str) -> tuple[str, str, str]:
    """(agent, brand, key) for a coding-agent slot, the key decrypted from DOR.

    The key is returned to the caller only to start the agent's process; it is
    never written to disk. Without a stored setup the environment is used
    (development), as before.
    """
    if slot not in AGENT_SLOTS:
        raise FactorySetupError(f"unknown agent slot {slot!r}")
    setup = stored_setup(organization_id)
    if setup:
        agent = (setup.get("agents") or {}).get(slot) or {}
        from api.dependencies import get_dor
        from services.bot_provider_credentials import BotProviderCredentialStore

        key = BotProviderCredentialStore(get_dor().database).secret(
            organization_id, str(agent.get("connection_id") or "")
        )
        if not key:
            raise FactorySetupError(
                f"no key is stored for {agent.get('connection_id')}; enter it under "
                "Administration → Fabriksopsætning"
            )
        return str(agent["agent"]), str(agent["brand"]), key
    config = load_config()
    agent = config["agents"][slot]
    key = os.getenv(str(agent.get("key_env") or ""), "").strip()
    if not key:
        raise FactorySetupError(
            f"the factory is not set up for {organization_id}: apply it under "
            "Administration → Fabriksopsætning"
        )
    return str(agent["agent"]), str(agent["brand"]), key
