"""Administration → Forgejo: where the factory stores its code.

The admin enters Forgejo's address, the owner (a Forgejo user or
organization) and an access token. The token is stored encrypted in DOR and
never shown again. The factory worker creates one repository per project
under the owner and pushes to it after every board command.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

ERRORS = {
    "not_configured": "Forgejo er ikke sat færdigt op.",
    "authentication_failed": "Forgejo afviste adgangsnøglen.",
    "owner_not_found": "Ejeren findes ikke i Forgejo, eller nøglen må ikke se den.",
    "timeout": "Forgejo svarede ikke i tide.",
    "connection_error": "DOR kunne ikke oprette forbindelse til Forgejo.",
    "invalid_response": "Forgejo svarede ikke som forventet.",
}


def test_message(result: Mapping[str, Any]) -> tuple[str, str]:
    """(level, message) for a test result."""
    if result.get("verified"):
        kind = "organisationen" if result.get("owner_kind") == "org" else "brugeren"
        return (
            "success",
            f"Forbindelsen virker. DOR er logget ind som {result.get('user')} "
            f"og opretter repositories under {kind}.",
        )
    error = str(result.get("error") or "")
    return "error", ERRORS.get(error, f"Forgejo kan ikke bruges ({error}).")


def render_forgejo_integration(client: Any) -> None:
    import streamlit as st

    from dashboard.api_client import DORAPIError

    organization_id = str(st.session_state.get("organization_id") or "").strip()
    st.markdown("### Forgejo")
    st.caption(
        "Kodelageret for fabrikkens projekter. DOR beslutter; Forgejo opbevarer. "
        "Efter hver beslutning skubber fabrikken main, den kørende milestone-branch "
        "og known-good-tags. Der flettes ingen pull requests i Forgejo."
    )
    if not organization_id:
        st.info("Vælg en organisation i menuen til venstre.")
        return
    path = "/api/v1/integrations/forgejo/config"
    try:
        config = client.get(path, params={"organization_id": organization_id})
    except DORAPIError as exc:
        st.error(f"Indstillingerne kunne ikke hentes ({exc.status_code}).")
        return
    with st.form(f"forgejo-settings-{organization_id}"):
        url = st.text_input(
            "Forgejo-adresse",
            value=str(config.get("url") or ""),
            placeholder="http://forgejo:3000",
            help="Adressen, som fabrikkens arbejder kan nå Forgejo på.",
        )
        owner = st.text_input(
            "Ejer",
            value=str(config.get("owner") or ""),
            help="Den Forgejo-bruger eller -organisation, projekternes repositories oprettes under.",
        )
        token = st.text_input(
            "Ny adgangsnøgle (tom: behold den gemte)"
            if config.get("token_configured")
            else "Adgangsnøgle",
            type="password",
            help="Forgejo → Indstillinger → Applikationer. Rettigheder: repository (læs og skriv), organization (læs), user (læs).",
        )
        saved = st.form_submit_button("Gem Forgejo-indstillinger", type="primary")
    if saved:
        body: dict[str, Any] = {
            "organization_id": organization_id,
            "url": url.strip(),
            "owner": owner.strip(),
        }
        if token.strip():
            body["token"] = token.strip()
        try:
            config = client.put(path, json=body)
        except DORAPIError as exc:
            st.error(
                "En værdi er ugyldig. Kontrollér adresse og ejer."
                if exc.status_code == 422
                else f"Indstillingerne blev ikke gemt ({exc.status_code})."
            )
            return
        st.success("Gemt.")
    if config.get("token_configured"):
        st.caption(
            f"Nøgle gemt. Senest ændret af {config.get('updated_by') or '—'}."
        )
    if st.button("Test forbindelsen", key=f"forgejo-test-{organization_id}"):
        try:
            result = client.post(
                "/api/v1/integrations/forgejo/test",
                params={"organization_id": organization_id},
            )
        except DORAPIError as exc:
            st.error(f"Testen kunne ikke køres ({exc.status_code}).")
            return
        level, message = test_message(result)
        getattr(st, level)(message)
