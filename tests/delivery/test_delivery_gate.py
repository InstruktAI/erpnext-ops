"""What a pull request owes before delivery, decided from a real git history and GitHub's answer about its base."""

import json
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest
from syrupy.assertion import SnapshotAssertion

from tools import delivery
from tools.tasks import Check

REPOSITORY = "example/erp"


@dataclass
class Forge:
    """A checkout with a pull request, and the part of GitHub the gate asks."""

    checkout: Path
    files: Path
    required: list[str] = field(default_factory=list)

    def git(self, *arguments: str) -> str:
        identity = ("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false")
        command = ("git", *identity, *arguments)
        return subprocess.run(command, cwd=self.checkout, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self) -> str:
        self.git("add", "--all")
        self.git("commit", "--quiet", "--no-verify", "--message", "change")
        return self.git("rev-parse", "HEAD")

    def write(self, path: str, content: str = "content\n") -> None:
        file = self.checkout / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

    def scope(self, base: str, branch: str = "integrate") -> dict[str, str]:
        """Judge the checkout as a pull request from the branch, and return what the workflow is told."""
        repository = {"full_name": REPOSITORY}
        head = {"sha": self.git("rev-parse", "HEAD"), "ref": branch, "repo": repository}
        event = {"pull_request": {"head": head, "base": {"sha": base, "ref": "main", "repo": repository}}}
        (self.files / "event").write_text(json.dumps(event), encoding="utf-8")
        (self.files / "output").write_text("", encoding="utf-8")
        assert delivery.main([delivery.Command.SCOPE]) == 0
        lines = (self.files / "output").read_text(encoding="utf-8").splitlines()
        return dict(line.split("=", 1) for line in lines)


@pytest.fixture
def forge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Forge]:
    checkout, files = tmp_path / "checkout", tmp_path / "files"
    checkout.mkdir()
    files.mkdir()
    # Under a git hook these would point every command at the repository being committed to.
    local = subprocess.run(("git", "rev-parse", "--local-env-vars"), check=True, capture_output=True, text=True)
    for name in local.stdout.split():
        monkeypatch.delenv(name, raising=False)
    state = Forge(checkout, files)

    class GitHub(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            assert self.path == f"/repos/{REPOSITORY}/branches/main"
            checks = {"enforcement_level": "everyone" if state.required else "off", "contexts": state.required}
            body = json.dumps({"protection": {"required_status_checks": checks}}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), GitHub)
    Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    for name, value in {
        "GITHUB_API_URL": f"http://127.0.0.1:{server.server_port}",
        "GITHUB_TOKEN": "synthetic",
        "GITHUB_EVENT_PATH": str(files / "event"),
        "GITHUB_OUTPUT": str(files / "output"),
        "GITHUB_STEP_SUMMARY": str(files / "summary"),
    }.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(checkout)
    state.git("init", "--quiet", "--initial-branch", "main")
    yield state
    server.shutdown()
    server.server_close()


@pytest.mark.functional
def test_a_site_file_moved_into_the_documents_still_owes_a_site(forge: Forge, snapshot: SnapshotAssertion) -> None:
    forge.write("tests/site_provisioning/notes.md")
    base = forge.commit()
    (forge.checkout / "docs").mkdir()
    forge.git("mv", "tests/site_provisioning/notes.md", "docs/notes.md")
    forge.commit()

    assert forge.scope(base) == snapshot


@pytest.mark.functional
def test_a_publisher_change_starts_no_site(forge: Forge, snapshot: SnapshotAssertion) -> None:
    forge.write("README.md")
    base = forge.commit()
    forge.write("apps/calendar_publisher/calendar_publisher/cli.py")
    forge.write("docs/project/note.md")
    forge.commit()

    assert forge.scope(base) == snapshot


@pytest.mark.functional
def test_a_path_nobody_named_owes_everything(forge: Forge, snapshot: SnapshotAssertion) -> None:
    forge.write("README.md")
    base = forge.commit()
    forge.write("docs/project/note.md")
    forge.write("scripts/new.py")
    forge.commit()

    assert forge.scope(base) == snapshot


@pytest.mark.functional
def test_a_base_git_does_not_have_owes_everything(forge: Forge, snapshot: SnapshotAssertion) -> None:
    forge.write("README.md")
    forge.commit()

    assert forge.scope("0" * 40) == snapshot


@pytest.mark.functional
def test_one_commit_is_deferred_on_its_work_branch_and_checked_in_integration(
    forge: Forge, snapshot: SnapshotAssertion
) -> None:
    forge.required = ["ci / ci", delivery.Gate.DELIVERY]
    forge.write("README.md")
    base = forge.commit()
    forge.write("image/Containerfile")
    forge.commit()

    assert [forge.scope(base, branch) for branch in ("example/work", "integrate")] == snapshot


@pytest.mark.functional
def test_a_work_branch_runs_its_checks_while_its_base_does_not_require_them(
    forge: Forge, snapshot: SnapshotAssertion
) -> None:
    forge.required = ["ci / ci"]
    forge.write("README.md")
    base = forge.commit()
    forge.write("tests/site_provisioning/test_new.py")
    forge.commit()

    assert forge.scope(base, "example/work") == snapshot


@pytest.mark.functional
def test_dependency_review_workflow_and_renovate_config_owe_no_delivery_checks(forge: Forge) -> None:
    forge.write("README.md")
    base = forge.commit()
    forge.write(".github/workflows/dep-review.yml")
    forge.write("renovate.json")
    forge.commit()

    assert forge.scope(base) == {
        "gate": delivery.Gate.DELIVERY,
        "image": "false",
        "publisher": "false",
        "missions": "[]",
    }


@pytest.mark.functional
def test_codeql_workflow_owes_no_delivery_checks(forge: Forge) -> None:
    forge.write("README.md")
    base = forge.commit()
    forge.write(".github/workflows/codeql.yml")
    forge.commit()

    assert forge.scope(base) == {
        "gate": delivery.Gate.DELIVERY,
        "image": "false",
        "publisher": "false",
        "missions": "[]",
    }


@pytest.mark.functional
def test_an_owed_check_that_was_skipped_fails_the_gate(forge: Forge, monkeypatch: pytest.MonkeyPatch) -> None:
    outputs = {"gate": delivery.Gate.DELIVERY, "publisher": "false", "missions": json.dumps([Check.BASELINE])}
    needs = {
        "scope": {"result": "success", "outputs": outputs},
        "publisher": {"result": "skipped", "outputs": {}},
        "mission": {"result": "skipped", "outputs": {}},
    }
    monkeypatch.setenv("NEEDS", json.dumps(needs))

    assert delivery.main([delivery.Command.CONCLUDE]) == 1
