"""Functional tests for verification slot teardown volume tracking across upgrades."""

import json
import os
import signal
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from verification import __main__ as verification_main

PREVIOUS_IMAGE = "example/erpnext-hrms:1.0.0@sha256:" + "0" * 64

FAKE_DOCKER_SCRIPT = """#!{python}
import json
import os
import sys
from pathlib import Path

STATE_FILE = Path(os.environ["FAKE_DOCKER_STATE"])


def load_state() -> dict[str, object]:
    return json.loads(STATE_FILE.read_text(encoding="utf-8"))


def save_state(state: dict[str, object]) -> None:
    STATE_FILE.write_text(json.dumps(state), encoding="utf-8")


def main(args: list[str]) -> int:
    state = load_state()
    containers = state["containers"]
    volumes = state["volumes"]
    if args[:2] == ["image", "inspect"]:
        print("sha256:synthetic")
        return 0
    if args[:1] == ["compose"]:
        project = args[args.index("-p") + 1]
        if "up" in args:
            image = os.environ.get("VERIFY_BENCH_IMAGE", "")
            project_volumes = [f"{{project}}_sites", f"{{project}}_logs"]
            for name in project_volumes:
                volumes[name] = {{"project": project}}
            mounts = [{{"Type": "volume", "Name": name}} for name in project_volumes]
            leaked = state.get("leak_on_first_up")
            if leaked and not state.get("first_up_done"):
                volumes[leaked] = {{"project": None}}
                mounts.append({{"Type": "volume", "Name": leaked}})
                state["first_up_done"] = True
            containers[f"{{project}}-backend-1"] = {{
                "project": project,
                "image": image,
                "Mounts": mounts,
            }}
            save_state(state)
            return 0
        if "down" in args:
            for cid in [k for k, v in containers.items() if v["project"] == project]:
                del containers[cid]
            if "--volumes" in args:
                for vname in [k for k, v in volumes.items() if v["project"] == project]:
                    del volumes[vname]
            save_state(state)
            return 0
        return 0
    if args[:1] == ["ps"]:
        label = args[args.index("--filter") + 1]
        project = label.removeprefix("label=com.docker.compose.project=")
        for cid, info in containers.items():
            if info["project"] == project:
                print(cid)
        return 0
    if args[:1] == ["inspect"]:
        output = [containers[cid] for cid in args[1:] if cid in containers]
        print(json.dumps(output))
        return 0
    if args[:2] == ["volume", "ls"]:
        if "--filter" in args:
            label = args[args.index("--filter") + 1]
            project = label.removeprefix("label=com.docker.compose.project=")
            for vname, info in volumes.items():
                if info["project"] == project:
                    print(vname)
        else:
            for vname in volumes:
                print(vname)
        return 0
    if args[:2] == ["network", "ls"]:
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
"""


@dataclass(frozen=True)
class Harness:
    subject: Path
    state_file: Path

    def run_upgrade(self, monkeypatch: pytest.MonkeyPatch) -> int:
        mission = {
            "name": "teardown-check",
            "goal": "Upgrade tears down every volume the slot mounted.",
            "driver": "def test_noop(): pass\n",
            "upgrade": {
                "from": PREVIOUS_IMAGE,
                "driver": "def test_before(): pass\n",
            },
        }
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "python -m verification",
                "--mission",
                json.dumps(mission),
                "--subject",
                str(self.subject),
            ],
        )
        previous_sigterm = signal.getsignal(signal.SIGTERM)
        try:
            return verification_main.main()
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm)


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Harness:
    # Under a git hook these would point every git command at the host repository.
    # git has no Python interface in this project.
    local = subprocess.run(("git", "rev-parse", "--local-env-vars"), check=True, capture_output=True, text=True)
    for name in local.stdout.split():
        monkeypatch.delenv(name, raising=False)

    subject = tmp_path / "subject"
    for rel_path, content in {
        "image/Containerfile": "FROM scratch\n",
        "apps/site_blueprint/README.md": "blueprint\n",
        "pyproject.toml": "[project]\nname = 'synthetic'\n",
        "uv.lock": "version = 1\n",
    }.items():
        target = subject / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")

    identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false")
    # git has no Python interface in this project.
    subprocess.run(("git", *identity, "init", "--quiet", "--initial-branch", "main"), cwd=subject, check=True)
    subprocess.run(("git", *identity, "add", "--all"), cwd=subject, check=True)
    subprocess.run(("git", *identity, "commit", "--quiet", "--no-verify", "-m", "init"), cwd=subject, check=True)

    state_file = tmp_path / "docker-state.json"
    state_file.write_text(json.dumps({"containers": {}, "volumes": {}}), encoding="utf-8")

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(FAKE_DOCKER_SCRIPT.format(python=sys.executable), encoding="utf-8")
    fake_docker.chmod(0o755)

    monkeypatch.setenv("FAKE_DOCKER_STATE", str(state_file))
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    return Harness(subject=subject, state_file=state_file)


@pytest.mark.functional
def test_upgrade_fails_teardown_when_slot_leaves_unlabelled_volume_behind(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    harness.state_file.write_text(
        json.dumps({"containers": {}, "volumes": {}, "leak_on_first_up": "anon-bench-logs-deadbeef"}),
        encoding="utf-8",
    )

    exit_code = harness.run_upgrade(monkeypatch)
    final_state = json.loads(harness.state_file.read_text(encoding="utf-8"))

    assert exit_code == 1
    assert capsys.readouterr().err.strip()
    assert final_state["containers"] == {}
    assert final_state["volumes"] == {"anon-bench-logs-deadbeef": {"project": None}}


@pytest.mark.functional
def test_upgrade_teardown_ignores_unrelated_host_volumes(
    harness: Harness,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    harness.state_file.write_text(
        json.dumps({"containers": {}, "volumes": {"unrelated-host-volume": {"project": None}}}),
        encoding="utf-8",
    )

    exit_code = harness.run_upgrade(monkeypatch)
    final_state = json.loads(harness.state_file.read_text(encoding="utf-8"))

    assert exit_code == 0
    assert not capsys.readouterr().err
    assert final_state["containers"] == {}
    assert final_state["volumes"] == {"unrelated-host-volume": {"project": None}}
