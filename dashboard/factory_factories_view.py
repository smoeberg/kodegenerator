"""Fabrik → Fabrikker: the organization's factories and which project uses which.

A factory is made from a template. Software is the template that runs; it
is set up under Opsætning. An organization may define its own factory with
its own role catalog; it is kept and validated now and runs when DOR's
general process engine is built (decision 48). Every DOR project chooses
the factory it is produced in; a pipeline is started on a project.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def _base(organization_id: str) -> str:
    return f"/api/v1/factory/organizations/{organization_id}"


def project_rows(
    projects: list[Mapping[str, Any]], factories: list[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    names = {f["factory_id"]: f["name"] for f in factories}
    return [
        {
            "projekt": p.get("name") or p["project_id"],
            "id": p["project_id"],
            "fabrik": names.get(p.get("factory_id"), "— ikke valgt"),
            "milestones": f"{p['key']}-M1, …" if p.get("key") else "når fabrikken er valgt",
            "repository": p.get("key") or "—",
        }
        for p in projects
    ]


def startable_projects(
    projects: list[Mapping[str, Any]], factories: list[Mapping[str, Any]]
) -> list[Mapping[str, Any]]:
    """Projects whose factory can run: a pipeline may be started on them."""
    runnable = {f["factory_id"] for f in factories if f.get("runnable")}
    return [p for p in projects if p.get("factory_id") in runnable]


def render_factories(client: Any, organization_id: str) -> None:
    import streamlit as st

    from dashboard.api_client import DORAPIError

    try:
        data = client.get(f"{_base(organization_id)}/factories")
        projects = client.get(f"{_base(organization_id)}/projects")
    except DORAPIError as exc:
        st.error(f"Fabrikkerne kunne ikke hentes: {exc}")
        return
    factories = list(data.get("factories") or [])

    st.markdown("#### Fabrikker")
    st.caption(
        "En fabrik er et rollekatalog, en proces, prompts og en rollefordeling. "
        "Skabelonen Software kører i dag; egne fabrikker kan defineres nu og køre, "
        "når DOR's generelle procesmotor er bygget."
    )
    for template in data.get("templates") or []:
        st.markdown(
            f"- **{template['name']}** — {template['description']}"
            + ("" if template["runnable"] else " *(kan ikke køre endnu)*")
        )
    if factories:
        st.dataframe(
            [
                {
                    "fabrik": f["name"],
                    "id": f["factory_id"],
                    "skabelon": f["template"],
                    "roller": f["role_count"],
                    "kan køre": "ja" if f["runnable"] else "ikke endnu",
                }
                for f in factories
            ],
            hide_index=True,
            use_container_width=True,
        )
    else:
        st.info("Softwarefabrikken findes, når den er sat op under Opsætning.")

    st.markdown("#### Projekter")
    st.caption(
        "Hvert DOR-projekt vælger sin fabrik. Projektets milestones, repository i "
        "fabrikken og i Forgejo bærer projektets navn. Projekter oprettes som sager "
        "(Sager → Opret ny sag)."
    )
    if not projects:
        st.info("Ingen projekter endnu. Opret et som sag under Sager → Opret ny sag.")
    else:
        st.dataframe(project_rows(projects, factories), hide_index=True, use_container_width=True)
        with st.form("factory-assign"):
            project = st.selectbox(
                "Projekt",
                projects,
                format_func=lambda p: f"{p.get('name') or p['project_id']} ({p['project_id']})",
            )
            factory = st.selectbox(
                "Fabrik", factories, format_func=lambda f: f"{f['name']} ({f['factory_id']})"
            ) if factories else None
            chosen = st.form_submit_button("Vælg fabrik til projektet", disabled=not factories)
        if chosen and project and factory:
            try:
                client.put(
                    f"{_base(organization_id)}/projects/{project['project_id']}/factory",
                    json={"factory_id": factory["factory_id"]},
                )
            except DORAPIError as exc:
                st.error(f"Fabrikken blev ikke valgt: {exc}")
            else:
                st.success(f"{project.get('name') or project['project_id']} bruger nu {factory['name']}.")
                st.rerun()

    st.markdown("#### Egen fabrik")
    own = [f for f in factories if f["template"] == "custom"]
    current = st.selectbox(
        "Ret en eksisterende eller opret ny",
        [None, *own],
        format_func=lambda f: "Ny fabrik" if f is None else f"{f['name']} ({f['factory_id']})",
        key="factory-custom-pick",
    )
    with st.form("factory-custom"):
        factory_id = st.text_input(
            "Id",
            value=current["factory_id"] if current else "",
            disabled=current is not None,
            help="Små bogstaver, tal og bindestreg, fx marketingkampagne.",
        )
        name = st.text_input("Navn", value=current["name"] if current else "")
        catalog = st.text_area(
            "Rollekatalog (YAML)",
            value=current["catalog_yaml"] if current else data.get("custom_skeleton", ""),
            height=360,
            help=(
                "Samme regler som softwarefabrikkens katalog: kun et menneske beslutter, "
                "hver agentrolle kontrolleres af faktakontrollen og af en anden rolle."
            ),
        )
        saved = st.form_submit_button("Gem fabrikken", type="primary")
    if saved:
        target = current["factory_id"] if current else factory_id.strip().lower()
        try:
            client.put(
                f"{_base(organization_id)}/factories/{target}",
                json={"name": name, "catalog_yaml": catalog},
            )
        except DORAPIError as exc:
            st.error(f"Fabrikken blev ikke gemt: {exc}")
        else:
            st.success("Fabrikken er gemt, og rollekataloget holder.")
            st.rerun()
