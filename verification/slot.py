"""One isolated slot: boot it, seed it, act on it, read its state back, and leave nothing behind."""

import json
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from verification.command import read, run, run_quietly
from verification.images import Images
from verification.mission import Mission, Observation, Tenant

STACK = Path(__file__).parent / "docker-compose.verify.yml"
DRIVER_FILE = "test_mission.py"


class VerificationError(RuntimeError):
    """The slot ran, and what it showed is not what the mission requires."""


@dataclass(frozen=True)
class Slot:
    project: str
    environment: dict[str, str]

    def _command(self, *arguments: str) -> tuple[str, ...]:
        return ("docker", "compose", "-p", self.project, "-f", str(STACK), *arguments)

    def compose(self, *arguments: str) -> None:
        run(*self._command(*arguments), environment=self.environment)

    def bench_script(self, script: str, *arguments: str) -> None:
        # Bench draws thousands of progress lines, which would bury the evidence.
        command = self._command("exec", "-T", "backend", "bash", f"/verify/seed/{script}", *arguments)
        run_quietly(*command, environment=self.environment)

    def seed(self) -> None:
        for tenant in Tenant:
            self.bench_script("create_site.sh", tenant)
            self._seed_company("company", tenant)
            self.bench_script("apply_blueprint.sh", tenant)
            self._seed_company("people", tenant)

    def _seed_company(self, step: str, tenant: Tenant) -> None:
        self.compose("run", "--rm", "-T", "driver", "python", "/verify/seed/seed_company.py", step, tenant)

    def pytest(self, service: str, *arguments: str) -> None:
        self.compose(
            *("run", "--rm", "-T", service, "python", "-m", "pytest"),
            *("-p", "no:cacheprovider", "-ra", "-v"),
            *arguments,
        )

    def observe(self, observation: Observation) -> bool:
        """Print the rows a site's database holds, and tell whether they are the expected ones."""
        printed = read(
            *self._command("exec", "-T", "-e", "MYSQL_PWD", "db"),
            *("mariadb", "--user=root", "--batch", "--raw", "--skip-column-names"),
            *("--init-command=SET SESSION TRANSACTION READ ONLY", f"--execute={observation.sql}", observation.tenant),
            environment={**self.environment, "MYSQL_PWD": self.environment["VERIFY_PASSWORD"]},
        )
        rows = [line.split("\t") for line in printed.splitlines()]
        met = observation.expect is None or rows == observation.expect
        report = {"tenant": observation.tenant, "sql": observation.sql, "rows": rows, "expect": observation.expect}
        print(json.dumps({**report, "met": met}), flush=True)
        return met

    def tear_down(self) -> None:
        self.compose("--profile", "client", "down", "--volumes", "--remove-orphans", "--timeout", "5")
        label = f"label=com.docker.compose.project={self.project}"
        listings = {
            "containers": read("docker", "ps", "--all", "--quiet", "--filter", label),
            "volumes": read("docker", "volume", "ls", "--quiet", "--filter", label),
            "networks": read("docker", "network", "ls", "--quiet", "--filter", label),
        }
        left = [kind for kind, listed in listings.items() if listed.strip()]
        if left:
            raise VerificationError(f"slot {self.project} left {', '.join(left)} behind")
        print(f"slot {self.project} is gone: no containers, volumes or networks remain", flush=True)


@contextmanager
def booted(mission: Mission, images: Images, subject: Path, handoff: Path) -> Iterator[Slot]:
    """Hold a running, seeded slot for one mission; it is torn down however the mission ends."""
    # The driver's user inside the container is not the one that created this directory.
    handoff.chmod(0o755)
    (handoff / DRIVER_FILE).write_text(mission.driver, encoding="utf-8")
    slot = Slot(
        project=f"verify-{mission.name}-{secrets.token_hex(4)}",
        environment={
            "VERIFY_BENCH_IMAGE": images.bench,
            "VERIFY_DRIVER_IMAGE": images.driver,
            "VERIFY_SUBJECT": str(subject),
            "VERIFY_MISSION": str(handoff),
            "VERIFY_PASSWORD": secrets.token_urlsafe(24),
        },
    )
    try:
        slot.compose("up", "--detach", "--wait", "--quiet-pull", "proxy", "worker", "mail")
        slot.seed()
        yield slot
    except BaseException:
        slot.compose("logs", "--no-color", "--tail", "100")
        raise
    finally:
        slot.tear_down()
