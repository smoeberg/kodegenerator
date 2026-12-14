"""Read-only decision-detail drilldown for the human approval surface.

The case workbench already renders the decision inbox
(``GET /api/v1/decisions/pending``) and the human resolution
(``POST /api/v1/decisions/{decision_id}/resolve``). This module adds the
missing read: the full persisted decision record behind each inbox entry
(``GET /api/v1/decisions/{decision_id}``), so the controller approves with
the same evidence the backend stored - category, provenance, agent votes,
alternatives with pros/cons/risks.

Fail-closed and redacted by the standing principles: an unreadable
projection surfaces as unknown, never as green, and only stored,
bounded fields are shown. The GUI never creates decisions
(``POST /api/v1/decisions`` belongs to the backend/agents) and never
fakes a resolution.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from dashboard.api_client import DORAPIError, DORAPIClient
from dashboard.user_feedback import render_api_error

#: Fields shown in the detail projection, in order. Anything not listed is
#: deliberately not shown (redaction by allow-list, not by block-list).
_DETAIL_FIELDS: tuple[tuple[str, str], ...] = (
    ("decision_id", "Beslutnings-id"),
    ("project_id", "Sag"),
    ("category", "Kategori"),
    ("status", "Status"),
    ("risk_level", "Risiko"),
    ("provenance_id", "Proveniens"),
    ("created_at", "Oprettet"),
    ("resolved_at", "Afgjort"),
)

_TRUNC = 12


def _short(value: Any) -> str:
    text = str(value or "").strip()
    if not text:
        return "unknown"
    return text


def _identifier(value: Any) -> str:
    text = _short(value)
    try:
        return str(UUID(text))[:_TRUNC]
    except ValueError:
        return text[:_TRUNC]


def fetch_decision(client: DORAPIClient, decision_id: str) -> Any:
    """Fetch one persisted decision record; the caller owns error handling."""
    return client.get(f"/api/v1/decisions/{decision_id}")


def decision_detail_rows(decision: Mapping[str, Any]) -> list[dict[str, str]]:
    """Project the decision onto redacted attribute/value rows (fail-closed)."""
    rows: list[dict[str, str]] = []
    for field, label in _DETAIL_FIELDS:
        value = decision.get(field)
        if field in ("decision_id", "provenance_id"):
            shown = _identifier(value)
        else:
            shown = _short(value)
        rows.append({"felt": label, "vaerdi": shown})
    question = str(decision.get("question") or "").strip()
    if question:
        rows.append({"felt": "Sporgsmal", "vaerdi": question})
    else:
        rows.append({"felt": "Sporgsmal", "vaerdi": "unknown"})
    return rows


def decision_alternative_rows(decision: Mapping[str, Any]) -> list[dict[str, str]]:
    """The backend-provided alternatives with their pros/cons/risks counts."""
    rows: list[dict[str, str]] = []
    alternatives = decision.get("alternatives")
    if not isinstance(alternatives, list):
        return rows
    for alternative in alternatives:
        if not isinstance(alternative, Mapping):
            continue
        rows.append(
            {
                "noegle": _short(alternative.get("key")),
                "titel": _short(alternative.get("title")),
                "risiko": _short(alternative.get("risk_level")),
                "for": str(len(alternative.get("pros") or [])),
                "imod": str(len(alternative.get("cons") or [])),
                "risici": str(len(alternative.get("risks") or [])),
            }
        )
    return rows


def agent_vote_rows(decision: Mapping[str, Any]) -> list[dict[str, str]]:
    """The agents' independent votes; argument text is not shown (redaction)."""
    rows: list[dict[str, str]] = []
    votes = decision.get("agent_votes")
    if not isinstance(votes, list):
        return rows
    for vote in votes:
        if not isinstance(vote, Mapping):
            continue
        confidence = vote.get("confidence")
        shown_confidence = f"{float(confidence):.2f}" if isinstance(confidence, (int, float)) else "unknown"
        rows.append(
            {
                "agent": _identifier(vote.get("agent_id")),
                "stemme": _short(vote.get("selected_alternative")),
                "selvtillid": shown_confidence,
                "proveniens": _identifier(vote.get("provenance_id")),
            }
        )
    return rows


def render_decision_detail(
    st: Any,
    client: DORAPIClient,
    decision_id: str,
) -> None:
    """The expander body: full decision record, fail-closed and redacted."""
    try:
        decision = fetch_decision(client, decision_id)
    except DORAPIError as exc:
        render_api_error(
            exc,
            key=f"decision-detail-error-{decision_id}",
            operation="Beslutningsrekorden kunne ikke hentes",
        )
        return
    if not isinstance(decision, Mapping):
        st.warning("Beslutningsrekorden er ukendt (ugyldigt svar) - ikke gron.")
        return

    st.dataframe(decision_detail_rows(decision), hide_index=True, use_container_width=True)

    alternative_rows = decision_alternative_rows(decision)
    if alternative_rows:
        st.caption("Alternativer (backend-leveret):")
        st.dataframe(alternative_rows, hide_index=True, use_container_width=True)

    vote_rows = agent_vote_rows(decision)
    if vote_rows:
        st.caption("Agentstemmer (kun agenterne, argumenter vises ikke):")
        st.dataframe(vote_rows, hide_index=True, use_container_width=True)
