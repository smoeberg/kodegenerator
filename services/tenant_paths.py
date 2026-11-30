"""Per-organization directories for the factory's file-backed state.

The factory keeps milestone state, agent logs and backups as files under
``var/``. Organization is an authorization boundary (README), so each
organization gets its own directory and a store bound to one organization
cannot name a file in another's.
"""

from __future__ import annotations

import re
from pathlib import Path

# The same identifier rule as worker identities and allocation scopes.
_ORGANIZATION_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


class TenantPathError(ValueError):
    """An organization id that cannot name a directory of its own."""


def checked_organization(organization_id: str) -> str:
    if not isinstance(organization_id, str) or not _ORGANIZATION_ID.fullmatch(
        organization_id
    ):
        raise TenantPathError(f"invalid organization id {organization_id!r}")
    return organization_id


def tenant_directory(root: str | Path, organization_id: str) -> Path:
    """``root/<organization_id>``; the id is validated, never interpreted."""
    return Path(root) / checked_organization(organization_id)
