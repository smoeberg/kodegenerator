"""Read-only incident and repair chain for the factory run view.

Issue #348 layer: incidents, diagnoses and controlled repair assignments
are already persisted through the factory chain (migrations 043/044) and
exposed by ``/api/v1/factory/...``. This module only projects them for the
factory console: what failed, what was diagnosed, what was assigned for
repair and whether the independent verification accepted it.

Redaction discipline (same as the Command Center sections): stored,
bounded fields only. Acceptance test names are shown; raw output, agent
content and credentials are never rendered. Fail-closed: an unreadable
projection surfaces as unknown/empty - never as green.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

_BASE = "/api/v1/factory/organizations/{organization_id}"


def _url(organization_id: str, suffix: str) -> str:
    return _BASE.format(organization_id=organization_id) + suffix


# --------------------------------------------------------------------- #
# Fetching
# --------------------------------------------------------------------- #
def fetch_execution_receipts(
    client: Any, organization_id: str, milestone_id: str
) -> list[dict[str, Any]]:
    payload = client.get(
        _url(organization_id, f"/milestones/{milestone_id}/execution-receipts")
    )
    return list(payload.get("execution_receipts") or [])


def fetch_incidents(
    client: Any, organization_id: str, milestone_id: str
) -> list[dict[str, Any]]:
    payload = client.get(
        _url(organization_id, f"/milestones/{milestone_id}/incidents")
    )
    return list(payload.get("incidents") or [])


def fetch_incident(
    client: Any, organization_id: str, incident_id: str
) -> dict[str, Any]:
    return client.get(_url(organization_id, f"/incidents/{incident_id}"))


def fetch_diagnoses(
    client: Any, organization_id: str, incident_id: str
) -> list[dict[str, Any]]:
    payload = client.get(
        _url(organization_id, f"/incidents/{incident_id}/diagnoses")
    )
    return list(payload.get("diagnoses") or [])


def fetch_diagnosis(
    client: Any, organization_id: str, diagnosis_id: str
) -> dict[str, Any]:
    return client.get(_url(organization_id, f"/diagnoses/{diagnosis_id}"))


def fetch_repair_assignments(
    client: Any, organization_id: str, milestone_id: str
) -> list[dict[str, Any]]:
    payload = client.get(
        _url(organization_id, f"/milestones/{milestone_id}/repair-assignments")
    )
    return list(payload.get("repair_assignments") or [])


def fetch_repair_assignment(
    client: Any, organization_id: str, assignment_id: str
) -> dict[str, Any]:
    return client.get(_url(organization_id, f"/repair-assignments/{assignment_id}"))


# --------------------------------------------------------------------- #
# Projections
# --------------------------------------------------------------------- #
def _display(value: Any) -> str:
    text = str(value) if value is not None else ""
    return text if text else "—"


def incident_rows(incidents: Iterable[Any]) -> list[dict[str, str]]:
    """Project incidents into display rows, registration order kept."""
    rows: list[dict[str, str]] = []
    if incidents is None:
        return rows
    for incident in incidents:
        if not isinstance(incident, Mapping):
            rows.append(
                {
                    "Hændelse": "unknown",
                    "Status": "unknown",
                    "Trin": "unknown",
                    "Registreret": "—",
                }
            )
            continue
        rows.append(
            {
                "Hændelse": _display(incident.get("incident_id")),
                "Status": _display(incident.get("status")),
                "Trin": _display(incident.get("stage")),
                "Kandidat": _display(
                    str(incident.get("candidate_commit_sha") or "")[:12]
                ),
                "Registreret": _display(incident.get("registered_at")),
            }
        )
    return rows


def transition_rows(transitions: Iterable[Any]) -> list[dict[str, str]]:
    """Project the append-only transition timeline, sequence order kept."""
    rows: list[dict[str, str]] = []
    if transitions is None:
        return rows
    for transition in transitions:
        if not isinstance(transition, Mapping):
            rows.append({"Seq": "?", "Fra": "unknown", "Til": "unknown", "Aktør": "unknown", "Notat": "—"})
            continue
        rows.append(
            {
                "Seq": _display(transition.get("seq")),
                "Fra": _display(transition.get("from_status")),
                "Til": _display(transition.get("to_status")),
                "Aktør": _display(transition.get("actor")),
                "Notat": _display(transition.get("note")),
                "Tidspunkt": _display(transition.get("recorded_at")),
            }
        )
    return rows


def diagnosis_rows(diagnoses: Iterable[Any]) -> list[dict[str, str]]:
    """Project sealed diagnoses; only the documented signals are shown."""
    rows: list[dict[str, str]] = []
    if diagnoses is None:
        return rows
    for diagnosis in diagnoses:
        if not isinstance(diagnosis, Mapping):
            rows.append({"Diagnose": "unknown", "Oprindelse": "unknown", "Handling": "unknown", "Menneske": "unknown"})
            continue
        rows.append(
            {
                "Diagnose": _display(diagnosis.get("diagnosis_id")),
                "Oprindelse": _display(diagnosis.get("origin")),
                "Handling": _display(diagnosis.get("action")),
                "Menneske": "ja" if diagnosis.get("requires_human") else "nej",
                "Diagnostiseret": _display(diagnosis.get("diagnosed_at")),
            }
        )
    return rows


def repair_assignment_rows(assignments: Iterable[Any]) -> list[dict[str, str]]:
    """Project repair assignments with their verification state."""
    rows: list[dict[str, str]] = []
    if assignments is None:
        return rows
    for assignment in assignments:
        if not isinstance(assignment, Mapping):
            rows.append({"Opdrag": "unknown", "Status": "unknown", "Verifikation": "unknown", "Oprettet": "—"})
            continue
        rows.append(
            {
                "Opdrag": _display(assignment.get("assignment_id")),
                "Status": _display(assignment.get("status")),
                "Reparation": _display(assignment.get("repair_producer")),
                "Verifikator": _display(assignment.get("verifier_producer")),
                "Verifikation": _display(assignment.get("verified_at")),
                "Bevis": _display(assignment.get("evidence_receipt_id")),
            }
        )
    return rows


def acceptance_test_rows(assignment: Mapping[str, Any]) -> list[dict[str, str]]:
    """The named acceptance tests the repair must satisfy - names only."""
    tests = assignment.get("acceptance_tests")
    if not isinstance(tests, list):
        return []
    rows: list[dict[str, str]] = []
    for test in tests:
        if isinstance(test, Mapping):
            rows.append({"Test": _display(test.get("name") or test.get("test"))})
        else:
            rows.append({"Test": _display(test)})
    return rows


# --------------------------------------------------------------------- #
# Rendering (read-only, fail-closed)
# --------------------------------------------------------------------- #
def render_incident_chain(
    st: Any,
    client: Any,
    organization_id: str,
    milestone_id: str,
) -> None:
    """The milestone's incident -> diagnosis -> repair -> verification chain.

    Fail-closed: without an organization or milestone nothing is requested;
    an unreadable projection surfaces as unknown, never as green.
    """
    if not organization_id or not milestone_id:
        st.warning("Hændelseskæden er ukendt: ingen organisation eller milepæl er valgt.")
        return

    try:
        incidents = fetch_incidents(client, organization_id, milestone_id)
        assignments = fetch_repair_assignments(client, organization_id, milestone_id)
        receipts = fetch_execution_receipts(client, organization_id, milestone_id)
    except Exception:  # noqa: BLE001 - the view never lies about a failure
        st.warning("Hændelseskæden kunne ikke hentes - sektionen er ukendt, ikke grøn.")
        return

    st.caption(
        "Læses fra den persisted fabrikkskæde (migration 043/044): en fejlende "
        "kandidat registreres som hændelse, forsegles i en diagnose, og reparationen "
        "verificeres uafhængigt. POST-endpoints (transitions, diagnoser, opdrag, "
        "verifikation) tilhører arbejderkæden - GUI'en viser, den beslutter ikke."
    )

    rows = incident_rows(incidents)
    st.subheader("Hændelser")
    if rows:
        st.dataframe(rows, hide_index=True, use_container_width=True)
        for incident in incidents:
            if not isinstance(incident, Mapping):
                continue
            incident_id = str(incident.get("incident_id") or "")
            if not incident_id:
                continue
            with st.expander(f"Hændelse {incident_id} · {incident.get('status')}"):
                try:
                    detail = fetch_incident(client, organization_id, incident_id)
                    diagnoses = fetch_diagnoses(client, organization_id, incident_id)
                except Exception:  # noqa: BLE001
                    st.warning("Detaljen kunne ikke hentes - vises som ukendt.")
                    detail = {}
                    diagnoses = []
                transitions = transition_rows(
                    detail.get("transitions") if isinstance(detail, Mapping) else []
                )
                if transitions:
                    st.dataframe(transitions, hide_index=True, use_container_width=True)
                else:
                    st.info("Ingen overgange registreret endnu.")
                diagnosis_rows_ = diagnosis_rows(diagnoses)
                if diagnosis_rows_:
                    st.dataframe(diagnosis_rows_, hide_index=True, use_container_width=True)
                else:
                    st.info("Ingen diagnose forseglet endnu.")

    st.subheader("Reparationsopdrag")
    assignment_rows_ = repair_assignment_rows(assignments)
    if assignment_rows_:
        st.dataframe(assignment_rows_, hide_index=True, use_container_width=True)
        for assignment in assignments:
            if not isinstance(assignment, Mapping):
                continue
            assignment_id = str(assignment.get("assignment_id") or "")
            if not assignment_id:
                continue
            with st.expander(f"Opdrag {assignment_id} · {assignment.get('status')}"):
                try:
                    detail = fetch_repair_assignment(
                        client, organization_id, assignment_id
                    )
                except Exception:  # noqa: BLE001
                    st.warning("Detaljen kunne ikke hentes - vises som ukendt.")
                    detail = {}
                tests = acceptance_test_rows(
                    detail if isinstance(detail, Mapping) else {}
                )
                if tests:
                    st.dataframe(tests, hide_index=True, use_container_width=True)
                verified = (
                    detail.get("verified_at") if isinstance(detail, Mapping) else None
                )
                if verified:
                    st.success(
                        f"Uafhængig verifikation registreret {verified} "
                        f"af {detail.get('verified_by') or '—'}."
                    )
                elif str(assignment.get("status")) == "verified":
                    st.info("Status verified, men verifikationstidspunkt er ukendt.")
    else:
        st.info("Ingen reparationsopdrag registreret for denne milepæl endnu.")

    st.subheader("Eksekveringskvitteringer")
    receipt_rows = []
    for receipt in receipts:
        if not isinstance(receipt, Mapping):
            receipt_rows.append(
                {"Kvittering": "unknown", "Kandidat": "unknown", "Status": "unknown", "Tidspunkt": "—"}
            )
            continue
        manifest = receipt.get("manifest")
        manifest = manifest if isinstance(manifest, Mapping) else {}
        candidate = manifest.get("candidate")
        candidate = candidate if isinstance(candidate, Mapping) else {}
        receipt_rows.append(
            {
                "Kvittering": _display(receipt.get("receipt_id")),
                "Kandidat": _display(str(candidate.get("commit_sha") or "")[:12]),
                "Status": _display(manifest.get("status")),
                "Tidspunkt": _display(receipt.get("recorded_at")),
            }
        )
    if receipt_rows:
        st.dataframe(receipt_rows, hide_index=True, use_container_width=True)
    else:
        st.info("Ingen eksekveringskvitteringer for denne milepæl endnu.")
