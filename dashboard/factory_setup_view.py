"""Administration → Fabriksopsætning: keys, roles and the factory's readiness.

An organization admin enters each producer's API key and applies the role
assignment. Keys go to DOR, which stores them encrypted and never returns
them; the Bot Catalog entries are created through the governed API (the same
``setup`` the command line uses), and DOR then records the setup after
checking that every role resolves to an active model with a stored key.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

BRAND_LABELS = {"anthropic": "Anthropic", "openai": "OpenAI", "mistral": "Mistral"}
ROLE_LABELS = {
    "architect": "Arkitekt",
    "architecture_reviewer": "Arkitekturreviewer",
    "contract_author": "Kontraktforfatter",
    "context_controller": "Kontekstkontrollant",
    "task_producer": "Opgaveproducent",
    "system_architect": "Systemarkitekt",
    "code_auditor": "Kodeauditør",
    "security_reviewer": "Sikkerhedsansvarlig",
    "product_owner": "Produktejer",
    "release_manager": "Release-ansvarlig",
}
AGENT_LABELS = {"test_designer": "Testdesigner", "coder": "Kodere"}


def _base(organization_id: str) -> str:
    return f"/api/v1/factory/organizations/{organization_id}"


class ClientApi:
    """``first_run.setup``'s API interface over the GUI's own authenticated client."""

    def __init__(self, client: Any, organization_id: str) -> None:
        self._client = client
        self.organization_id = organization_id

    def call(
        self, method: str, path: str, body: Mapping[str, Any] | None = None
    ) -> tuple[int, Any]:
        from dashboard.api_client import DORAPIError

        try:
            if method == "GET":
                return 200, self._client.get(path)
            if method == "POST":
                return 201, self._client.post(path, json=dict(body or {}))
            if method == "PUT":
                return 200, self._client.put(path, json=dict(body or {}))
        except DORAPIError as exc:
            return exc.status_code or 500, str(exc)
        raise ValueError(f"unsupported method {method}")


def readiness(setup: Mapping[str, Any], *, now: Any = None) -> list[dict[str, Any]]:
    """The checklist the admin sees: each line done or not, and what to do."""
    connections = list(setup.get("connections") or [])
    missing = [c for c in connections if not c.get("credential_configured")]
    applied = setup.get("applied") or {}
    return [
        {
            "punkt": "Kryptering af nøgler",
            "klar": bool(setup.get("encryption_ready")),
            "hvad": "Installationen mangler sin hovednøgle (DOR_ENCRYPTION_KEY_FILE)."
            if not setup.get("encryption_ready")
            else "",
        },
        {
            "punkt": "Nøgler til producenterne",
            "klar": not missing,
            "hvad": "Indtast nøgle for "
            + ", ".join(BRAND_LABELS.get(c["brand"], c["brand"]) for c in missing)
            if missing
            else "",
        },
        {
            "punkt": "Rollefordeling anvendt",
            "klar": bool(applied),
            "hvad": "" if applied else "Tryk «Anvend opsætningen».",
        },
        worker_line(setup.get("worker"), now=now),
        forgejo_line(setup.get("forgejo"), setup.get("worker")),
        redmine_line(setup.get("redmine"), setup.get("worker")),
    ]


def redmine_line(
    redmine: Mapping[str, Any] | None, worker: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Do the projects show in Redmine? Set up there, kept up to date by the worker."""
    line = {"punkt": "Projektvisning (Redmine)", "klar": False, "hvad": ""}
    if not (redmine or {}).get("configured"):
        line["hvad"] = "Angiv adresse og en administrators API-nøgle under Administration → Redmine."
        return line
    shown = (worker or {}).get("redmine")
    if not shown:
        line["hvad"] = "Sat op; arbejderen har endnu ikke opdateret Redmine."
        return line
    if not shown.get("ok"):
        line["hvad"] = "Seneste opdatering mislykkedes: " + str(shown.get("detail") or "")
        return line
    line["klar"] = True
    projects = shown.get("projects") or []
    line["hvad"] = (
        "viser " + ", ".join(projects) if projects else "klar; intet projekt har en fabrik endnu"
    )
    return line


def forgejo_line(
    forgejo: Mapping[str, Any] | None, worker: Mapping[str, Any] | None
) -> dict[str, Any]:
    """Is the code stored in Forgejo? Set up here, pushed by the worker."""
    line = {"punkt": "Kodelager (Forgejo)", "klar": False, "hvad": ""}
    if not (forgejo or {}).get("configured"):
        line["hvad"] = "Angiv adresse, ejer og adgangsnøgle under Administration → Forgejo."
        return line
    pushed = (worker or {}).get("forgejo")
    if not pushed:
        line["hvad"] = "Sat op; arbejderen har endnu ikke skubbet koden."
        return line
    if not pushed.get("ok"):
        line["hvad"] = "Seneste skub mislykkedes: " + str(
            pushed.get("detail") or ", ".join(pushed.get("rejected") or [])
        )
        return line
    line["klar"] = True
    line["hvad"] = f"skubbet til {pushed.get('repository')}"
    return line


def worker_line(worker: Mapping[str, Any] | None, *, now: Any = None) -> dict[str, Any]:
    """Is the factory worker there, and can it work? (Its heartbeat is at most 2 min old.)"""
    from datetime import datetime, timezone

    now = now or datetime.now(timezone.utc)
    line = {"punkt": "Fabrikkens arbejder", "klar": False, "hvad": ""}
    if not worker:
        line["hvad"] = (
            "Arbejderen har ikke meldt sig. Den starter, når opsætningen er anvendt "
            "og compose-tjenesten factory-worker kører."
        )
        return line
    try:
        age = (
            now - datetime.fromisoformat(str(worker.get("heartbeat_at")))
        ).total_seconds()
    except ValueError:
        age = float("inf")
    if age > 120:
        line["hvad"] = f"Arbejderen har ikke meldt sig i {int(age // 60)} min."
    elif worker.get("status") == "sandbox_failed":
        line["hvad"] = (
            "Sandkassen virker ikke i arbejderen, så den tager ingen opgaver: "
            + str((worker.get("sandbox") or {}).get("detail") or "")
        )
    elif worker.get("status") == "not_ready":
        line["hvad"] = f"Arbejderen kan ikke starte: {worker.get('detail')}"
    else:
        line["klar"] = True
        line["hvad"] = (
            "arbejder på " + str(worker.get("command"))
            if worker.get("status") == "working"
            else "klar"
        )
    return line


def role_rows(setup: Mapping[str, Any]) -> list[dict[str, Any]]:
    applied = (setup.get("applied") or {}).get("roles") or {}
    rows = [
        {
            "rolle": ROLE_LABELS.get(r["role"], r["role"]),
            "producent": BRAND_LABELS.get(r["brand"], r["brand"]),
            "model": r["deployment_id"],
            "profil": r["bot_profile_id"],
            "anvendt": "✅" if applied.get(r["role"]) == r["bot_profile_id"] else "—",
        }
        for r in setup.get("roles") or []
    ]
    for slot, agent in (setup.get("agents") or {}).items():
        rows.append(
            {
                "rolle": AGENT_LABELS.get(slot, slot),
                "producent": BRAND_LABELS.get(agent.get("brand"), agent.get("brand")),
                "model": agent.get("agent"),
                "profil": agent.get("connection_id"),
                "anvendt": "✅"
                if ((setup.get("applied") or {}).get("agents") or {}).get(slot)
                else "—",
            }
        )
    return rows


def apply(
    client: Any, organization_id: str, keys: Mapping[str, str]
) -> tuple[list[str], dict[str, Any]]:
    """Create the catalog entries and store the keys, then record the setup."""
    from execution.factory_setup import load_config
    from execution.first_run import check_config, setup

    config = load_config()
    problems = check_config(config)
    if problems:
        raise ValueError("; ".join(problems))
    log = setup(config, ClientApi(client, organization_id), environ={}, keys=keys)
    record = client.put(f"{_base(organization_id)}/setup", json={"catalog_log": log})
    return log, record


def render_factory_setup(client: Any, organization_id: str) -> None:
    import streamlit as st

    from dashboard.api_client import DORAPIError
    from execution.first_run import FirstRunError

    if not organization_id:
        st.info("Vælg en organisation i menuen til venstre.")
        return
    try:
        setup = client.get(f"{_base(organization_id)}/setup")
    except DORAPIError as exc:
        st.error(f"Fabrikkens opsætning kunne ikke hentes: {exc}")
        return

    st.markdown("#### Fabriksopsætning")
    st.caption(
        "Nøglerne gemmes krypteret i DOR og vises aldrig igen. Rådene og kontrollerne "
        "kalder deres modeller gennem DOR; kodeagenterne får deres nøgle udleveret pr. job."
    )
    for line in readiness(setup):
        icon = "✅" if line["klar"] else "⬜"
        st.markdown(f"{icon} **{line['punkt']}** {line['hvad']}")

    with st.form("factory-setup"):
        st.markdown("**Nøgler**")
        keys: dict[str, str] = {}
        for connection in setup.get("connections") or []:
            label = BRAND_LABELS.get(connection["brand"], connection["brand"])
            stored = connection.get("credential_configured")
            keys[connection["connection_id"]] = st.text_input(
                f"{label} API-nøgle",
                type="password",
                placeholder="gemt — udfyld kun for at skifte"
                if stored
                else "indsæt nøglen",
                help=connection["endpoint"],
                key=f"key-{connection['connection_id']}",
            )
        st.markdown("**Rollefordeling** (fra config/first_run/factory.yaml)")
        st.dataframe(role_rows(setup), hide_index=True, use_container_width=True)
        submitted = st.form_submit_button("Anvend opsætningen", type="primary")
    if submitted:
        typed = {k: v for k, v in keys.items() if v.strip()}
        try:
            with st.spinner("Opretter katalogposter og gemmer nøgler …"):
                log, _ = apply(client, organization_id, typed)
        except (FirstRunError, ValueError) as exc:
            st.error(f"Opsætningen blev ikke anvendt: {exc}")
            return
        except DORAPIError as exc:
            st.error(f"DOR afviste opsætningen: {exc}")
            return
        st.success("Fabrikken er sat op.")
        with st.expander("Hvad der blev gjort"):
            st.code("\n".join(log))
    applied = setup.get("applied")
    if applied:
        st.caption(
            f"Senest anvendt af {applied.get('applied_by')} "
            f"{str(applied.get('applied_at') or '')[:16].replace('T', ' ')}"
        )


def is_set_up(client: Any, organization_id: str) -> bool | None:
    """True/False for the Overblik link; None when it cannot be told."""
    from dashboard.api_client import DORAPIError

    try:
        setup = client.get(f"{_base(organization_id)}/setup")
    except DORAPIError:
        return None
    return all(
        line["klar"]
        for line in readiness(setup)
        if line["punkt"] != "Fabrikkens arbejder"
    )
