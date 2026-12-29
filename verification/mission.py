"""What one slot is asked to show: the read-only handoff a verifier passes to a run."""

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import cast

BASELINE = "baseline"
UPGRADE = "upgrade"
CHECKED_IN = (BASELINE, UPGRADE)
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")
PINNED_IMAGE = re.compile(r"[a-z0-9./-]+:[\w.-]+@sha256:[0-9a-f]{64}")


class MissionError(ValueError):
    """The handoff does not describe a mission."""


class Tenant(StrEnum):
    ALPHA = "alpha"
    BETA = "beta"


@dataclass(frozen=True)
class Observation:
    """A read of a site's own database after the driver has finished, and the rows it must return."""

    tenant: Tenant
    sql: str
    expect: list[list[str]] | None


@dataclass(frozen=True)
class Upgrade:
    """The published image the slot starts on, and who writes there what the upgrade must keep.

    `driver` is the source of a pytest module, as for the mission itself.
    """

    image: str
    driver: str


@dataclass(frozen=True)
class Mission:
    """A goal, who pursues it, and what must be true in the database afterwards.

    `driver` is the source of a pytest module that acts on the slot from outside.
    With an `upgrade` it runs twice: on the previous image restored from its
    backup, and on the candidate.
    `suite` holds pytest arguments that select tests the candidate itself carries.
    `tenants` are the sites the slot gets: both, or only the first.
    """

    name: str
    goal: str
    driver: str
    suite: list[str]
    observations: list[Observation]
    upgrade: Upgrade | None
    tenants: list[Tenant]


def _strings(value: object, field: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise MissionError(f"'{field}' must be a list of strings")
    return cast(list[str], value)


def _text(value: object, field: str) -> str:
    if not isinstance(value, str):
        raise MissionError(f"'{field}' must be a string")
    return value


def _fields(value: object, what: str, required: set[str], optional: set[str]) -> dict[str, object]:
    if not isinstance(value, dict):
        raise MissionError(f"{what} must be an object")
    names = {str(name) for name in value}
    if required - names or names - required - optional:
        raise MissionError(f"{what} takes {sorted(required)} and optionally {sorted(optional)}, not {sorted(names)}")
    return cast(dict[str, object], value)


def _observation(value: object) -> Observation:
    fields = _fields(value, "an observation", {"tenant", "sql"}, {"expect"})
    try:
        tenant = Tenant(_text(fields["tenant"], "tenant"))
    except ValueError as error:
        raise MissionError(f"'tenant' must be one of {[str(tenant) for tenant in Tenant]}") from error
    expect: list[list[str]] | None = None
    if "expect" in fields:
        rows = fields["expect"]
        if not isinstance(rows, list):
            raise MissionError("'expect' must be a list of rows")
        expect = [_strings(row, "expect") for row in rows]
    return Observation(tenant, _text(fields["sql"], "sql"), expect)


def _upgrade(value: object) -> Upgrade:
    fields = _fields(value, "an upgrade", {"from", "driver"}, set())
    image = _text(fields["from"], "from")
    if not PINNED_IMAGE.fullmatch(image):
        raise MissionError("'from' must name an image by tag and digest")
    return Upgrade(image, _text(fields["driver"], "driver"))


def _tenants(value: object) -> list[Tenant]:
    # Every client in a slot works for the first site; the second is there to compare it with.
    choices = [[Tenant.ALPHA], list(Tenant)]
    for tenants in choices:
        if value == tenants:
            return tenants
    raise MissionError(f"'tenants' must be one of {json.dumps(choices)}")


def load(name: str, missions: Path = Path(__file__).parent) -> dict[str, object]:
    """Read a checked-in mission; its drivers are files beside it."""
    directory = missions / name
    handoff: dict[str, object] = json.loads((directory / "mission.json").read_text(encoding="utf-8"))
    handoff["driver"] = (directory / "driver.py").read_text(encoding="utf-8")
    if "upgrade" in handoff:
        before = (directory / "before.py").read_text(encoding="utf-8")
        handoff["upgrade"] = {**cast(dict[str, object], handoff["upgrade"]), "driver": before}
    return handoff


def parse(handoff: str) -> Mission:
    """Read a mission from its JSON; a string names a checked-in one."""
    try:
        value: object = json.loads(handoff)
    except json.JSONDecodeError as error:
        raise MissionError(f"the mission is not JSON: {error}") from error
    if isinstance(value, str) and value in CHECKED_IN:
        value = load(value)
    fields = _fields(value, "a mission", {"name", "goal"}, {"driver", "suite", "observations", "upgrade", "tenants"})
    name = _text(fields["name"], "name")
    if not NAME.fullmatch(name):
        raise MissionError(f"'name' must match {NAME.pattern}")
    observations = fields.get("observations", [])
    if not isinstance(observations, list):
        raise MissionError("'observations' must be a list")
    mission = Mission(
        name=name,
        goal=_text(fields["goal"], "goal"),
        driver=_text(fields.get("driver", ""), "driver"),
        suite=_strings(fields.get("suite", []), "suite"),
        observations=[_observation(observation) for observation in observations],
        upgrade=_upgrade(fields["upgrade"]) if "upgrade" in fields else None,
        tenants=_tenants(fields["tenants"]) if "tenants" in fields else list(Tenant),
    )
    if not mission.driver and not mission.suite:
        raise MissionError("a mission needs a 'driver', a 'suite' selection, or both")
    if mission.upgrade and not mission.driver:
        raise MissionError("an upgrade needs a 'driver' that proves what it keeps")
    if mission.upgrade and mission.tenants != list(Tenant):
        raise MissionError("an upgrade needs every tenant")
    for observation in mission.observations:
        if observation.tenant not in mission.tenants:
            raise MissionError(f"the mission observes {observation.tenant}, which is not one of its tenants")
    return mission
