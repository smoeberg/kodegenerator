"""Factories and projects (decision 48).

A factory is role-process logic as data (decision 39): a role catalog, a
process, the roles' prompts and the assignment of roles to models. A factory
is made from a template. Today there is one template that can run, Software:
the role catalog ``config/role_process/catalog.v2.yaml``, the software
pipeline (requirements → architecture → contracts → packages → code →
control → milestone), ``config/prompts`` and the assignment in
``config/first_run/factory.yaml``, applied under Fabrik → Opsætning.

An organization may also define its own factory: its own role catalog,
validated by the same rules as the software catalog. It cannot run until
DOR has a general process engine; that is built after the first run.

Every DOR project (created as a case: Sager → Opret ny sag) chooses a factory
and gets a readable key, fixed then, that names its milestones and repositories. A pipeline
is started on a project, so the project's milestones, its repository in the
factory and in Forgejo, and its run log are its own.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

import yaml

FACTORIES_KEY = "factory.factories"
PROJECTS_KEY = "factory.projects"
SOFTWARE = "software"
TEMPLATES = {
    SOFTWARE: {
        "name": "Software",
        "description": (
            "Kravspec → arkitektur → kontrakter → arbejdspakker → kode → kontrol → "
            "milestone. Rollekatalog v2, prompts og rollefordeling fra "
            "Fabriksopsætning."
        ),
        "runnable": True,
    },
    "custom": {
        "name": "Egen fabrik",
        "description": (
            "Egne roller i et rollekatalog. Kan defineres nu; kan køre, når DOR's "
            "generelle procesmotor er bygget."
        ),
        "runnable": False,
    },
}
_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")

CUSTOM_SKELETON = """\
catalog_version: 1
independence_level: brand
roles:
  - id: project_board
    name: Styregruppe
    kind: human
    layer: governance
    authority: decides
    owns: Alle beslutninger og godkendelser
    input: Indstillinger
    output: Beslutninger
    controlled_by: []
  - id: fact_check
    name: Faktakontrol
    kind: system
    layer: system
    authority: executes
    input: Hver leverance
    output: Efterprøvede fakta
    controlled_by: []
  - id: producer
    name: Producent
    kind: agent
    layer: production
    authority: produces
    input: Opgaven
    output: Leverancen
    controlled_by: [fact_check, reviewer, project_board]
  - id: reviewer
    name: Kontrollant
    kind: agent
    layer: control
    authority: controls
    input: Leverancen
    output: Fund
    controlled_by: [fact_check, project_board]
"""


class FactoryError(ValueError):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def project_key(project_id: str) -> str:
    """A git-ref and repository-safe name for a DOR project."""
    key = re.sub(r"[^A-Za-z0-9_-]+", "-", str(project_id)).strip("-")
    if not key:
        raise FactoryError("project id is empty")
    return key[:64]


def milestone_id(project_id: str | None, number: int = 1) -> str:
    """The milestone's id: the project's key in front, so projects never collide."""
    return f"{project_key(project_id)}-M{number}" if project_id else f"M{number}"


def validate_catalog(text: str) -> dict[str, Any]:
    """A custom factory's role catalog, held to the software catalog's rules."""
    from domain.role_process import RoleProcessError, parse_catalog

    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise FactoryError(f"rollekataloget er ikke gyldig YAML: {exc}") from exc
    try:
        catalog = parse_catalog(data)
    except RoleProcessError as exc:
        raise FactoryError(f"rollekataloget holder ikke: {exc}") from exc
    return {
        "catalog": data,
        "fingerprint": catalog.fingerprint,
        "roles": [
            {
                "id": role.id,
                "name": role.name,
                "kind": role.kind.value,
                "layer": role.layer.value,
                "authority": role.authority.value,
                "controlled_by": list(role.controlled_by),
            }
            for role in catalog.roles.values()
        ],
    }


def _value(store: Any, organization_id: str, key: str) -> dict[str, Any]:
    row = store.get(organization_id, key)
    value = (row or {}).get("value")
    return dict(value) if isinstance(value, Mapping) else {}


def factories(store: Any, organization_id: str, *, software_applied: bool) -> list[dict[str, Any]]:
    """The organization's factories; the software factory is there once set up."""
    from domain.role_process import default_catalog

    result = []
    if software_applied:
        catalog = default_catalog()
        result.append(
            {
                "factory_id": SOFTWARE,
                "name": TEMPLATES[SOFTWARE]["name"],
                "template": SOFTWARE,
                "runnable": True,
                "catalog_fingerprint": catalog.fingerprint,
                "role_count": len(catalog.roles),
            }
        )
    for factory_id, factory in sorted(_value(store, organization_id, FACTORIES_KEY).items()):
        result.append(
            {
                "factory_id": factory_id,
                "name": factory["name"],
                "template": factory["template"],
                "runnable": False,
                "catalog_fingerprint": factory["fingerprint"],
                "role_count": len(factory["roles"]),
                "roles": factory["roles"],
                "catalog_yaml": factory["catalog_yaml"],
                "created_by": factory.get("created_by"),
                "updated_at": factory.get("updated_at"),
            }
        )
    return result


def save_custom(
    store: Any,
    organization_id: str,
    *,
    factory_id: str,
    name: str,
    catalog_yaml: str,
    actor: str,
) -> dict[str, Any]:
    factory_id = str(factory_id or "").strip().lower()
    if factory_id == SOFTWARE or not _SLUG.match(factory_id):
        raise FactoryError(
            "fabrikkens id skal være 2–48 tegn: små bogstaver, tal og bindestreg, "
            f"og ikke {SOFTWARE!r}"
        )
    name = str(name or "").strip()
    if not name:
        raise FactoryError("fabrikken skal have et navn")
    checked = validate_catalog(catalog_yaml)
    all_factories = _value(store, organization_id, FACTORIES_KEY)
    previous = all_factories.get(factory_id) or {}
    all_factories[factory_id] = {
        "name": name,
        "template": "custom",
        "catalog_yaml": catalog_yaml,
        "fingerprint": checked["fingerprint"],
        "roles": checked["roles"],
        "created_by": previous.get("created_by") or actor,
        "updated_at": _now(),
    }
    store.put(organization_id, FACTORIES_KEY, all_factories, updated_by=actor)
    return all_factories[factory_id]


def project_factories(store: Any, organization_id: str) -> dict[str, str]:
    """project_id → factory_id."""
    return {
        str(k): str(v.get("factory_id"))
        for k, v in _value(store, organization_id, PROJECTS_KEY).items()
        if isinstance(v, Mapping)
    }


def project_keys(store: Any, organization_id: str) -> dict[str, str]:
    """project_id → its key, fixed when its factory was first chosen."""
    return {
        str(k): str(v["key"])
        for k, v in _value(store, organization_id, PROJECTS_KEY).items()
        if isinstance(v, Mapping) and v.get("key")
    }


def new_key(name: str, project_id: str, taken: set[str]) -> str:
    """A readable key from the project's name; the id's start if it is taken."""
    base = re.sub(r"[^a-z0-9]+", "-", str(name).lower()).strip("-")[:40] or "projekt"
    if base not in taken:
        return base
    return f"{base}-{project_key(project_id)[:8].lower()}"


def assign(
    store: Any,
    organization_id: str,
    project_id: str,
    factory_id: str,
    *,
    known: set[str],
    actor: str,
    name: str = "",
) -> dict[str, Any]:
    """Choose a project's factory; its key is fixed the first time and never changes.

    The key names the project's milestones, branches, tags and repositories,
    so renaming the project does not move them.
    """
    if factory_id not in known:
        raise FactoryError(f"fabrikken {factory_id!r} findes ikke i organisationen")
    links = _value(store, organization_id, PROJECTS_KEY)
    previous = links.get(str(project_id)) or {}
    key = previous.get("key") or new_key(
        name or project_id,
        project_id,
        {str(v.get("key")) for k, v in links.items() if k != str(project_id)},
    )
    links[str(project_id)] = {
        "factory_id": factory_id,
        "key": key,
        "assigned_by": actor,
        "assigned_at": _now(),
    }
    store.put(organization_id, PROJECTS_KEY, links, updated_by=actor)
    return links[str(project_id)]
