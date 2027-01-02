"""One isolated slot: boot it, seed it, act on it, read its state back, and leave nothing behind."""

import json
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from verification.command import read, run, run_quietly
from verification.images import Images
from verification.mission import Mission, Observation, Tenant

STACK = Path(__file__).parent / "docker-compose.verify.yml"
DRIVER_FILE = "test_mission.py"
BEFORE_FILE = "test_before.py"


class VerificationError(RuntimeError):
    """The slot ran, and what it showed is not what the mission requires."""


@dataclass(frozen=True)
class Slot:
    project: str
    environment: dict[str, str]
    _volumes: set[str] = field(default_factory=set, init=False, repr=False)

    def _command(self, *arguments: str) -> tuple[str, ...]:
        return ("docker", "compose", "-p", self.project, "-f", str(STACK), *arguments)

    def _record_volumes(self) -> None:
        """Remember every volume mounted on this slot's containers, named or anonymous."""
        label = f"label=com.docker.compose.project={self.project}"
        containers = read("docker", "ps", "--all", "--quiet", "--filter", label).split()
        if not containers:
            return
        inspected = cast(list[dict[str, object]], json.loads(read("docker", "inspect", *containers)))
        for container in inspected:
            mounts = container.get("Mounts")
            if not isinstance(mounts, list):
                continue
            for mount in mounts:
                if not isinstance(mount, dict):
                    continue
                name = mount.get("Name")
                if mount.get("Type") == "volume" and isinstance(name, str) and name:
                    self._volumes.add(name)

    def compose(self, *arguments: str) -> None:
        run(*self._command(*arguments), environment=self.environment)

    def bench_script(self, script: str, *arguments: str) -> None:
        # Bench draws thousands of progress lines, which would bury the evidence.
        command = self._command("exec", "-T", "backend", "bash", f"/verify/seed/{script}", *arguments)
        run_quietly(*command, environment=self.environment)

    def serve(self, image: str) -> None:
        """Run the slot's bench containers from an image; the sites and databases stay."""
        self._record_volumes()
        self.environment["VERIFY_BENCH_IMAGE"] = image
        self.compose("up", "--detach", "--wait", "--quiet-pull", "proxy", "worker", "mail")
        self._record_volumes()

    def seed(self, tenants: list[Tenant]) -> None:
        for tenant in tenants:
            self.bench_script("create_site.sh", tenant)
            self._seed_company("company", tenant)
            self.bench_script("apply_blueprint.sh", tenant)
            self._seed_company("people", tenant)

    def _seed_company(self, step: str, tenant: Tenant) -> None:
        self.compose("run", "--rm", "-T", "driver", "python", "/verify/seed/seed_company.py", step, tenant)

    def pytest(self, service: str, *arguments: str) -> None:
        self.compose(
            *("run", "--rm", "-T", service, "python", "-m", "pytest"),
            # Twice verbose, because pytest otherwise cuts the difference a failed snapshot shows.
            *("-p", "no:cacheprovider", "-ra", "-vv"),
            *arguments,
        )

    def drive(self, module: str) -> None:
        self.pytest("driver", "--rootdir", "/mission", "-s", f"/mission/{module}")

    def upgrade(self, previous: str, candidate: str) -> None:
        """Take the seeded sites to the candidate, back by restoring the backup, and to the candidate again."""
        print("== before: what the upgrade must keep", flush=True)
        self.drive(BEFORE_FILE)
        for tenant in Tenant:
            self.bench_script("back_up.sh", tenant)
        print(f"== upgrade: {candidate}", flush=True)
        self.serve(candidate)
        self._migrate()
        print(f"== rollback: {previous}, from the backup", flush=True)
        self.serve(previous)
        for tenant in Tenant:
            self.bench_script("restore.sh", tenant)
        self.drive(DRIVER_FILE)
        print(f"== upgrade again: {candidate}", flush=True)
        self.serve(candidate)
        self._migrate()

    def _migrate(self) -> None:
        for tenant in Tenant:
            self.bench_script("migrate.sh", tenant)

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
        self._record_volumes()
        self.compose("--profile", "client", "down", "--volumes", "--remove-orphans", "--timeout", "5")
        label = f"label=com.docker.compose.project={self.project}"
        volumes = set(read("docker", "volume", "ls", "--quiet", "--filter", label).split())
        if self._volumes:
            volumes |= self._volumes & set(read("docker", "volume", "ls", "--quiet").split())
        listings = {
            "containers": read("docker", "ps", "--all", "--quiet", "--filter", label),
            "volumes": "\n".join(sorted(volumes)),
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
    start = images.bench
    if mission.upgrade:
        (handoff / BEFORE_FILE).write_text(mission.upgrade.driver, encoding="utf-8")
        start = mission.upgrade.image
    slot = Slot(
        project=f"verify-{mission.name}-{secrets.token_hex(4)}",
        environment={
            "VERIFY_BENCH_IMAGE": start,
            "VERIFY_DRIVER_IMAGE": images.driver,
            "VERIFY_SUBJECT": str(subject),
            "VERIFY_MISSION": str(handoff),
            # Without the second site a driver gets no address for it: a refusal there would look like isolation.
            "VERIFY_BETA_URL": "https://beta.sandbox.test" if Tenant.BETA in mission.tenants else "",
            "VERIFY_PASSWORD": secrets.token_urlsafe(24),
        },
    )
    try:
        slot.serve(start)
        slot.seed(mission.tenants)
        if mission.upgrade:
            slot.upgrade(mission.upgrade.image, images.bench)
        yield slot
    except BaseException:
        slot.compose("logs", "--no-color", "--tail", "100")
        raise
    finally:
        slot.tear_down()
