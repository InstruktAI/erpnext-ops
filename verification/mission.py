"""What one slot is asked to show: the read-only handoff a verifier passes to a run."""

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import cast

BASELINE = "baseline"
BASELINE_DIRECTORY = Path(__file__).parent / "baseline"
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,30}")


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
class Mission:
    """A goal, who pursues it, and what must be true in the database afterwards.

    `driver` is the source of a pytest module that acts on the slot from outside.
    `suite` holds pytest arguments that select tests the candidate itself carries.
    """

    name: str
    goal: str
    driver: str
    suite: list[str]
    observations: list[Observation]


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


def _baseline_handoff() -> dict[str, object]:
    handoff: dict[str, object] = json.loads((BASELINE_DIRECTORY / "mission.json").read_text(encoding="utf-8"))
    return {**handoff, "driver": (BASELINE_DIRECTORY / "driver.py").read_text(encoding="utf-8")}


def parse(handoff: str) -> Mission:
    """Read a mission from its JSON; the string "baseline" names the checked-in one."""
    try:
        value: object = json.loads(handoff)
    except json.JSONDecodeError as error:
        raise MissionError(f"the mission is not JSON: {error}") from error
    if value == BASELINE:
        value = _baseline_handoff()
    fields = _fields(value, "a mission", {"name", "goal"}, {"driver", "suite", "observations"})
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
    )
    if not mission.driver and not mission.suite:
        raise MissionError("a mission needs a 'driver', a 'suite' selection, or both")
    return mission
