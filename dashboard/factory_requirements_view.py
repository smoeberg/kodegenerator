"""Fabrik → Krav: a project's requirement versions and its baseline (decision 49).

A draft is written (or uploaded) and changed; the requirements validator
shows on every save whether it is ready for approval. Submitted, it is
frozen and waits for the board. The board approves only a ready version; it
becomes the project's baseline, and a pipeline is started on it. A change is
a new draft based on the baseline; the view shows which requirements it
adds, changes or removes.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

STATUS = {
    "draft": "kladde",
    "submitted": "venter på styregruppen",
    "approved": "baseline",
    "superseded": "erstattet",
    "rejected": "afvist",
}


def _base(organization_id: str, project_id: str) -> str:
    return f"/api/v1/factory/organizations/{organization_id}/projects/{project_id}/requirements"


def version_rows(versions: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "version": v["version"],
            "status": STATUS.get(v["status"], v["status"]),
            "klar": "ja" if v.get("ready") else "nej",
            "bygger på": v.get("based_on") or "—",
            "oprettet af": v.get("created_by"),
            "afgjort af": v.get("decided_by") or "—",
            "fingeraftryk": str(v.get("fingerprint") or "")[:12],
        }
        for v in versions
    ]


REQUEST_STATUS = {
    "received": "modtaget",
    "in_version": "i kravversion",
    "approved": "indarbejdet",
    "rejected": "afvist",
}


def request_rows(requests: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": r["request_id"],
            "titel": r["title"],
            "kilde": "Redmine #" + str(r["external_ref"]) if r["source"] == "redmine" else "DOR",
            "status": REQUEST_STATUS.get(r["status"], r["status"])
            + (f" {r['requirement_version']}" if r.get("requirement_version") else ""),
            "bedt om af": r["requested_by"],
            "beslutning": r.get("decision_note") or "—",
        }
        for r in requests
    ]


def render_change_requests(client: Any, organization_id: str, project_id: str) -> None:
    import streamlit as st

    from dashboard.api_client import DORAPIError

    base = f"/api/v1/factory/organizations/{organization_id}/projects/{project_id}/change-requests"
    st.markdown("#### Kravændringer")
    st.caption(
        "Ønsker om ændring af kravene, fra DOR eller fra Redmine-trackeren «Kravændring». "
        "Styregruppen tager en ændring ind i projektets kladde (lavet ud fra baselinen) eller "
        "afviser den med en begrundelse. Den afgøres endeligt med kravversionen."
    )
    try:
        requests = client.get(base)
    except DORAPIError as exc:
        st.error(f"Kravændringerne kunne ikke hentes: {exc}")
        return
    if requests:
        st.dataframe(request_rows(requests), hide_index=True, use_container_width=True)
    waiting = [r for r in requests if r["status"] == "received"]
    if waiting:
        chosen = st.selectbox(
            "Afgør en modtaget ændring",
            waiting,
            format_func=lambda r: f"{r['request_id']}: {r['title']}",
            key=f"cr_pick_{project_id}",
        )
        if chosen.get("description"):
            st.caption(chosen["description"])
        note = st.text_input("Begrundelse (skal udfyldes ved afvisning)", key=f"cr_note_{project_id}")
        take, reject = st.columns(2)
        for column, label, decision in (
            (take, "📥 Tag ind i kravversion", "take_in"),
            (reject, "❌ Afvis", "rejected"),
        ):
            if column.button(label, key=f"cr_{decision}_{project_id}"):
                try:
                    client.post(
                        f"{base}/{chosen['request_id']}/decide",
                        json={"decision": decision, "note": note},
                    )
                except DORAPIError as exc:
                    st.error(f"Beslutningen blev ikke registreret: {exc}")
                else:
                    st.rerun()
    with st.expander("Bed om en ændring"):
        with st.form(f"cr_new_{project_id}"):
            title = st.text_input("Hvad skal ændres?")
            description = st.text_area("Begrundelse og detaljer")
            sent = st.form_submit_button("Send ændringsønsket")
        if sent:
            try:
                client.post(base, json={"title": title, "description": description})
            except DORAPIError as exc:
                st.error(f"Ændringsønsket blev ikke sendt: {exc}")
            else:
                st.rerun()


def impact_rows(report: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "krav": item["requirement"],
            "ændring": item["change"],
            "moduler": ", ".join(item["modules"]) or "—",
            "kriterier": ", ".join(item["criteria"]) or "—",
            "pakker": ", ".join(f"{p['package']} ({p['status']})" for p in item["packages"]) or "—",
        }
        for item in report.get("requirements") or []
    ]


def diff_text(diff: Mapping[str, list[str]] | None) -> str:
    if not diff:
        return ""
    parts = [
        f"{label}: {', '.join(diff.get(key) or [])}"
        for key, label in (("added", "tilføjet"), ("changed", "ændret"), ("removed", "fjernet"))
        if diff.get(key)
    ]
    return " · ".join(parts) or "ingen krav ændret"


def render_requirements(client: Any, organization_id: str) -> None:
    import streamlit as st
    import yaml

    from dashboard.api_client import DORAPIError
    from dashboard.factory_console import render_readiness

    st.markdown("#### Krav")
    st.caption(
        "Projektets kravversioner. En kladde kan rettes; validatoren viser, om den er klar til "
        "godkendelse. Styregruppen godkender en indsendt version, og den bliver projektets "
        "baseline, som pipelinen bygger på. En godkendt version ændres aldrig: en ændring er en "
        "ny version."
    )
    try:
        projects = client.get(f"/api/v1/factory/organizations/{organization_id}/projects")
    except DORAPIError as exc:
        st.error(f"Projekterne kunne ikke hentes: {exc}")
        return
    projects = [p for p in projects if p.get("factory_id")]
    if not projects:
        st.info("Intet projekt har en fabrik endnu. Vælg fabrik under Fabrikker.")
        return
    project = st.selectbox(
        "Projekt",
        projects,
        format_func=lambda p: f"{p.get('name') or p['project_id']} ({p.get('key')})",
        key="factory_requirements_project",
    )
    base = _base(organization_id, project["project_id"])
    try:
        listing = client.get(base)
    except DORAPIError as exc:
        st.error(f"Kravversionerne kunne ikke hentes: {exc}")
        return
    versions = listing.get("versions") or []
    if listing.get("baseline"):
        st.success(f"Baseline: version {listing['baseline']}. En ny pipeline bygger på den.")
    else:
        st.warning("Projektet har ingen godkendt baseline endnu; der kan ikke startes en pipeline.")
    if versions:
        st.dataframe(version_rows(versions), hide_index=True, use_container_width=True)
    render_change_requests(client, organization_id, project["project_id"])
    st.markdown("#### Åben kravversion")

    open_version = next((v for v in versions if v["status"] in ("draft", "submitted")), None)
    if open_version is None:
        st.markdown("**Ny version**" + (" (bygger på baseline)" if listing.get("baseline") else ""))
        start = ""
        if listing.get("baseline"):
            current = client.get(f"{base}/{listing['baseline']}")
            start = yaml.safe_dump(current["spec"], allow_unicode=True, sort_keys=False)
        uploaded = st.file_uploader("Kravspec (YAML)", type=["yaml", "yml"], key="req_upload")
        text = st.text_area(
            "Kravspec",
            value=uploaded.getvalue().decode("utf-8") if uploaded is not None else start,
            height=320,
            key="req_new_text",
        )
        if st.button("Opret kladde", type="primary", key="req_create"):
            try:
                client.post(base, json={"spec_yaml": text})
            except DORAPIError as exc:
                st.error(f"Kladden blev ikke oprettet: {exc}")
            else:
                st.rerun()
        return

    version = client.get(f"{base}/{open_version['version']}")
    st.markdown(
        f"**Version {version['version']}** · {STATUS.get(version['status'], version['status'])}"
        + (f" · bygger på version {version['based_on']}" if version.get("based_on") else "")
    )
    if version.get("diff"):
        st.caption("Forskel: " + diff_text(version["diff"]))
    if version.get("based_on"):
        try:
            consequences = client.get(f"{base}/{version['version']}/impact")
        except DORAPIError as exc:
            st.error(f"Konsekvenserne kunne ikke beregnes: {exc}")
        else:
            st.markdown("**Konsekvenser**")
            for line in consequences.get("summary") or []:
                st.markdown(f"- {line}")
            if consequences.get("requirements"):
                with st.expander("Pr. krav"):
                    st.dataframe(impact_rows(consequences), hide_index=True, use_container_width=True)
    ready = render_readiness(st, version.get("readiness"))
    if version["status"] == "draft":
        text = st.text_area(
            "Kravspec",
            value=yaml.safe_dump(version["spec"], allow_unicode=True, sort_keys=False),
            height=360,
            key=f"req_edit_{version['version']}",
        )
        save_col, submit_col = st.columns(2)
        if save_col.button("Gem og validér", key="req_save"):
            try:
                client.put(f"{base}/{version['version']}", json={"spec_yaml": text})
            except DORAPIError as exc:
                st.error(f"Kladden blev ikke gemt: {exc}")
            else:
                st.rerun()
        if submit_col.button(
            "Indsend til styregruppen", key="req_submit", disabled=not ready, type="primary"
        ):
            try:
                client.post(f"{base}/{version['version']}/submit")
            except DORAPIError as exc:
                st.error(f"Versionen blev ikke indsendt: {exc}")
            else:
                st.rerun()
        return

    with st.expander("Kravspec (låst, indsendt)"):
        st.code(yaml.safe_dump(version["spec"], allow_unicode=True, sort_keys=False), language="yaml")
    note = st.text_input("Bemærkning til beslutningen", key="req_note")
    approve_col, reject_col, reopen_col = st.columns(3)
    for column, label, decision, enabled in (
        (approve_col, "✅ Godkend som baseline", "approved", ready),
        (reject_col, "❌ Afvis", "rejected", True),
    ):
        if column.button(label, key=f"req_{decision}", disabled=not enabled):
            try:
                client.post(
                    f"{base}/{version['version']}/decide",
                    json={"decision": decision, "note": note},
                )
            except DORAPIError as exc:
                st.error(f"Beslutningen blev ikke registreret: {exc}")
            else:
                st.rerun()
    if reopen_col.button("↩️ Tilbage til kladde", key="req_reopen"):
        try:
            client.post(f"{base}/{version['version']}/reopen")
        except DORAPIError as exc:
            st.error(f"Versionen blev ikke åbnet igen: {exc}")
        else:
            st.rerun()
