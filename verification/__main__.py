"""Run one mission against a disposable ERPNext slot built from a candidate.

Usage: python -m verification [--mission JSON] [--subject DIRECTORY] [--candidate-ref REF] [--candidate-sha SHA]

Without arguments it runs the checked-in baseline against this checkout.
"""

import argparse
import os
import shlex
import signal
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from types import FrameType

from verification import images, subject
from verification.mission import Mission, MissionError, parse
from verification.slot import DRIVER_FILE, Slot, VerificationError, booted
from verification.subject import SubjectError


@dataclass(frozen=True)
class Request:
    mission: Mission
    subject: Path
    candidate_ref: str
    candidate_sha: str


def _request() -> Request:
    parser = argparse.ArgumentParser(prog="python -m verification", description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--mission", default=os.environ.get("VERIFY_MISSION_JSON") or '"baseline"')
    parser.add_argument("--subject", type=Path, default=Path(__file__).parent.parent)
    parser.add_argument("--candidate-ref", default=os.environ.get("VERIFY_CANDIDATE_REF", ""))
    parser.add_argument("--candidate-sha", default=os.environ.get("VERIFY_CANDIDATE_SHA", ""))
    options = parser.parse_args()
    return Request(parse(options.mission), options.subject.resolve(), options.candidate_ref, options.candidate_sha)


def _pursue(mission: Mission, slot: Slot) -> None:
    """Drive, then observe; every part reports before any failure ends the run."""
    failures: list[str] = []
    if mission.driver:
        print("== driver: the slot from outside", flush=True)
        try:
            slot.pytest("driver", "--rootdir", "/mission", "-s", f"/mission/{DRIVER_FILE}")
        except subprocess.CalledProcessError:
            failures.append("the driver did not reach its goal")
    if mission.observations:
        print("== observations: the sites' own databases", flush=True)
        for observation in mission.observations:
            try:
                if not slot.observe(observation):
                    failures.append(f"{observation.tenant} holds other rows than the mission expects")
            except subprocess.CalledProcessError:
                failures.append(f"{observation.tenant} refused an observation")
    if mission.suite:
        print("== suite: the candidate's own integration tests", flush=True)
        try:
            slot.pytest("suite", *mission.suite)
        except subprocess.CalledProcessError:
            failures.append("the candidate's suite failed")
    if failures:
        raise VerificationError("; ".join(failures))


def _stop(signum: int, frame: FrameType | None) -> None:
    raise SystemExit(128 + signum)


def main() -> int:
    # A cancelled run still has to tear its slot down.
    signal.signal(signal.SIGTERM, _stop)
    try:
        request = _request()
        mission = request.mission
        head = subject.identify(request.subject, request.candidate_ref, request.candidate_sha)
        print(f"== mission {mission.name}: {mission.goal}\n== subject {head}", flush=True)
        built = images.build(request.subject)
        with (
            tempfile.TemporaryDirectory(prefix="verify-") as handoff,
            booted(mission, built, request.subject, Path(handoff)) as slot,
        ):
            _pursue(mission, slot)
    except subprocess.CalledProcessError as error:
        print(f"error: exit status {error.returncode} from {shlex.join(error.cmd)}", file=sys.stderr)
        return 1
    except (MissionError, SubjectError, VerificationError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(f"== mission {mission.name} passed at {head}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
