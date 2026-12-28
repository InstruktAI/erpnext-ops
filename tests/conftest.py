"""Typed sandbox client, fail-fast boundary configuration, and cleanup fixtures for e2e tests."""

import json
import os
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import pytest
import requests
from tenacity import RetryCallState, Retrying, retry_if_result, stop_after_attempt, wait_none

JsonObject = dict[str, object]


class FrappeRequestError(RuntimeError):
    """Raised when a Frappe HTTP API call returns an unexpected error status."""

    def __init__(self, method: str, path: str, status_code: int, body: str) -> None:
        super().__init__(f"{method} {path} returned HTTP {status_code}: {body[:400]}")
        self.status_code = status_code
        self.body = body


@dataclass(frozen=True)
class SandboxConfig:
    """Validated runtime coordinates for the dedicated sandbox ERPNext site."""

    base_url: str
    site: str
    admin_password: str
    bench_container: str
    company: str
    ca_cert: str = ""

    @classmethod
    def from_environment(cls) -> "SandboxConfig":
        base_url = os.environ.get("ERPNEXT_SANDBOX_URL", "").strip().rstrip("/")
        site = os.environ.get("ERPNEXT_SANDBOX_SITE", "").strip()
        admin_password = os.environ.get("ERPNEXT_SANDBOX_ADMIN_PASSWORD", "").strip()
        bench_container = os.environ.get("ERPNEXT_SANDBOX_BENCH_CONTAINER", "").strip()
        company = os.environ.get("ERPNEXT_SANDBOX_COMPANY", "Sandbox Co").strip()
        ca_cert = os.environ.get("ERPNEXT_SANDBOX_CA_CERT", "").strip()

        missing = [
            name
            for name, value in (
                ("ERPNEXT_SANDBOX_URL", base_url),
                ("ERPNEXT_SANDBOX_SITE", site),
                ("ERPNEXT_SANDBOX_ADMIN_PASSWORD", admin_password),
                ("ERPNEXT_SANDBOX_BENCH_CONTAINER", bench_container),
            )
            if not value
        ]
        if missing:
            raise RuntimeError(f"missing required sandbox environment variables: {', '.join(missing)}")
        if "sandbox" not in site.lower():
            raise RuntimeError(f"refusing to run acceptance tests against non-sandbox site '{site}'")
        return cls(
            base_url=base_url,
            site=site,
            admin_password=admin_password,
            bench_container=bench_container,
            company=company,
            ca_cert=ca_cert,
        )


def _as_json_object(value: object, context: str) -> JsonObject:
    if not isinstance(value, dict):
        raise TypeError(f"expected JSON object for {context}, got {type(value).__name__}")
    return {str(k): v for k, v in value.items()}


def _as_json_list(value: object, context: str) -> list[JsonObject]:
    if not isinstance(value, list):
        raise TypeError(f"expected JSON list for {context}, got {type(value).__name__}")
    return [_as_json_object(item, f"{context}[]") for item in value]


def _response_exc_type(response: requests.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return ""
    if isinstance(payload, dict):
        exc_type = payload.get("exc_type")
        return exc_type if isinstance(exc_type, str) else ""
    return ""


def _is_deadlock_response(response: requests.Response) -> bool:
    return response.status_code >= 500 and _response_exc_type(response) == "QueryDeadlockError"


def _return_last_response(retry_state: RetryCallState) -> requests.Response:
    outcome = retry_state.outcome
    if outcome is None:
        raise RuntimeError("tenacity retry completed without an outcome")
    result = outcome.result()
    if not isinstance(result, requests.Response):
        raise TypeError(f"expected requests.Response from retry outcome, got {type(result).__name__}")
    return result


class FrappeSandboxClient:
    """Typed HTTP and bench client for a single authenticated user on the sandbox site."""

    def __init__(self, config: SandboxConfig) -> None:
        self.config = config
        self._session = requests.Session()
        parsed_base = urlsplit(config.base_url)
        host_header = parsed_base.netloc if parsed_base.hostname == config.site else config.site
        self._session.headers.update({"Host": host_header, "Accept": "application/json"})
        if config.ca_cert:
            self._session.verify = config.ca_cert

    def close(self) -> None:
        self._session.close()

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, str] | None = None,
        json_body: JsonObject | None = None,
        data: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        allow_redirects: bool = True,
    ) -> requests.Response:
        url = f"{self.config.base_url}{path}"
        # Frappe rolls back the entire HTTP transaction on MariaDB QueryDeadlockError
        # (for example, concurrent bench worker writes to tabContact/tabVersion), so
        # immediate bounded retry at this boundary is safe for rolled-back requests.
        retrying = Retrying(
            stop=stop_after_attempt(10),
            wait=wait_none(),
            retry=retry_if_result(_is_deadlock_response),
            retry_error_callback=_return_last_response,
        )
        return retrying(
            self._session.request,
            method=method,
            url=url,
            params=params,
            json=json_body,
            data=data,
            headers=headers,
            allow_redirects=allow_redirects,
            timeout=60,
        )

    def _expect_ok(self, response: requests.Response, method: str, path: str) -> JsonObject:
        if response.status_code >= 400:
            raise FrappeRequestError(method, path, response.status_code, response.text)
        return _as_json_object(response.json(), f"{method} {path}")

    def login(self, user: str, password: str) -> None:
        response = self.request("POST", "/api/method/login", data={"usr": user, "pwd": password})
        self._expect_ok(response, "POST", "/api/method/login")

    def new_anonymous_session(self) -> "FrappeSandboxClient":
        return FrappeSandboxClient(self.config)

    def new_session_for(self, user: str, password: str) -> "FrappeSandboxClient":
        client = FrappeSandboxClient(self.config)
        client.login(user, password)
        return client

    def get_doc(self, doctype: str, name: str) -> JsonObject:
        path = f"/api/resource/{quote(doctype, safe='')}/{quote(name, safe='')}"
        payload = self._expect_ok(self.request("GET", path), "GET", path)
        return _as_json_object(payload.get("data"), f"GET {path} data")

    def get_doc_response(self, doctype: str, name: str) -> requests.Response:
        path = f"/api/resource/{quote(doctype, safe='')}/{quote(name, safe='')}"
        return self.request("GET", path)

    def list_docs(
        self,
        doctype: str,
        *,
        fields: list[str] | None = None,
        filters: object = None,
        limit: int = 0,
    ) -> list[JsonObject]:
        path = f"/api/resource/{quote(doctype, safe='')}"
        params: dict[str, str] = {"limit_page_length": str(limit)}
        if fields is not None:
            params["fields"] = json.dumps(fields)
        if filters is not None:
            params["filters"] = json.dumps(filters)
        payload = self._expect_ok(self.request("GET", path, params=params), "GET", path)
        return _as_json_list(payload.get("data"), f"GET {path} data")

    def list_docs_response(
        self,
        doctype: str,
        *,
        fields: list[str] | None = None,
        filters: object = None,
        limit: int = 20,
    ) -> requests.Response:
        path = f"/api/resource/{quote(doctype, safe='')}"
        params: dict[str, str] = {"limit_page_length": str(limit)}
        if fields is not None:
            params["fields"] = json.dumps(fields)
        if filters is not None:
            params["filters"] = json.dumps(filters)
        return self.request("GET", path, params=params)

    def count_docs(self, doctype: str, *, filters: object = None) -> int:
        body: JsonObject = {"doctype": doctype}
        if filters is not None:
            body["filters"] = filters
        response = self.call_method("frappe.client.get_count", json_body=body)
        payload = self._expect_ok(response, "POST", "/api/method/frappe.client.get_count")
        raw = payload.get("message")
        if not isinstance(raw, int):
            raise TypeError(f"expected integer count for {doctype}, got {raw!r}")
        return raw

    def create_doc(self, doctype: str, payload: JsonObject) -> JsonObject:
        path = f"/api/resource/{quote(doctype, safe='')}"
        result = self._expect_ok(self.request("POST", path, json_body=payload), "POST", path)
        return _as_json_object(result.get("data"), f"POST {path} data")

    def create_doc_response(self, doctype: str, payload: JsonObject) -> requests.Response:
        path = f"/api/resource/{quote(doctype, safe='')}"
        return self.request("POST", path, json_body=payload)

    def update_doc(self, doctype: str, name: str, payload: JsonObject) -> JsonObject:
        path = f"/api/resource/{quote(doctype, safe='')}/{quote(name, safe='')}"
        result = self._expect_ok(self.request("PUT", path, json_body=payload), "PUT", path)
        return _as_json_object(result.get("data"), f"PUT {path} data")

    def update_doc_response(self, doctype: str, name: str, payload: JsonObject) -> requests.Response:
        path = f"/api/resource/{quote(doctype, safe='')}/{quote(name, safe='')}"
        return self.request("PUT", path, json_body=payload)

    def delete_doc_response(self, doctype: str, name: str) -> requests.Response:
        path = f"/api/resource/{quote(doctype, safe='')}/{quote(name, safe='')}"
        return self.request("DELETE", path)

    def delete_doc(self, doctype: str, name: str) -> None:
        response = self.delete_doc_response(doctype, name)
        if response.status_code != 404:
            self._expect_ok(response, "DELETE", f"/api/resource/{doctype}/{name}")

    def call_method(
        self,
        method: str,
        *,
        json_body: JsonObject | None = None,
        params: dict[str, str] | None = None,
        http_method: str = "POST",
    ) -> requests.Response:
        path = f"/api/method/{method}"
        return self.request(http_method, path, params=params, json_body=json_body)

    def submit_doc_response(self, doctype: str, name: str) -> requests.Response:
        doc = self.get_doc(doctype, name)
        return self.call_method("frappe.client.submit", json_body={"doc": doc})

    def cancel_doc_response(self, doctype: str, name: str) -> requests.Response:
        return self.call_method("frappe.client.cancel", json_body={"doctype": doctype, "name": name})

    def run_bench(self, *args: str) -> str:
        # docker exec -> bench is an external CLI with no in-process Python API from the host test runner.
        command = ("docker", "exec", self.config.bench_container, "bench", "--site", self.config.site, *args)
        completed = subprocess.run(command, capture_output=True, text=True, check=True)
        return completed.stdout

    def _run_bench_python(self, script: str, *args: str, stdin_text: str | None = None) -> str:
        # docker exec is the container boundary for sandbox site_config.json edits and gunicorn worker reload.
        # Sensitive payloads (such as site_config.json containing db_password/encryption_key) travel strictly
        # over stdin rather than argv so they never appear in Docker exec events, process tables, or errors.
        exec_flags = ("-i",) if stdin_text is not None else ()
        command = (
            "docker",
            "exec",
            *exec_flags,
            self.config.bench_container,
            "/home/frappe/frappe-bench/env/bin/python",
            "-c",
            script,
            *args,
        )
        try:
            completed = subprocess.run(
                command,
                input=stdin_text,
                capture_output=True,
                text=True,
                check=True,
            )
        except subprocess.CalledProcessError as exc:
            detail = (exc.stderr or "").strip()[:400]
            raise RuntimeError(f"bench python command failed (exit {exc.returncode}): {detail}") from None
        return completed.stdout

    def run_site_python(self, script: str, *args: str) -> str:
        """Run `script` in the bench with Frappe connected to the sandbox site; its arguments start at sys.argv[2]."""
        connect = (
            "import sys, frappe\n"
            "frappe.init(sys.argv[1], sites_path='/home/frappe/frappe-bench/sites')\n"
            "frappe.connect()\n"
        )
        return self._run_bench_python(connect + script, self.config.site, *args)

    def read_site_config(self) -> JsonObject:
        raw = self._run_bench_python(
            "import json, sys; from pathlib import Path; "
            "print(Path('/home/frappe/frappe-bench/sites', sys.argv[1], 'site_config.json').read_text(encoding='utf-8'))",
            self.config.site,
        )
        return _as_json_object(json.loads(raw), "site_config.json")

    def write_site_config_and_reload(self, config_data: JsonObject) -> None:
        payload = json.dumps(config_data, indent=1) + "\n"
        self._run_bench_python(
            """
import os, signal, sys, time
from pathlib import Path

site = sys.argv[1]
payload = sys.stdin.read()
cfg_path = Path("/home/frappe/frappe-bench/sites", site, "site_config.json")
tmp_path = cfg_path.with_suffix(".json.tmp")
tmp_path.write_text(payload, encoding="utf-8")
os.replace(tmp_path, cfg_path)

def find_gunicorn() -> tuple[int, set[int]]:
    self_pid = os.getpid()
    procs: dict[int, int] = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        if pid == self_pid:
            continue
        try:
            args = [part.decode("utf-8", "ignore") for part in Path(f"/proc/{pid}/cmdline").read_bytes().split(bytes([0])) if part]
            if "frappe.app:application" not in args or not any("gunicorn" in arg for arg in args):
                continue
            stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
            ppid = int(stat_text.rsplit(")", 1)[1].split()[1])
            procs[pid] = ppid
        except OSError:
            continue
    masters = [pid for pid, ppid in procs.items() if ppid not in procs]
    if len(masters) != 1:
        raise RuntimeError(f"expected one gunicorn master process, found {masters} from {procs}")
    master = masters[0]
    workers = {pid for pid in procs if pid != master}
    return master, workers

master, old_workers = find_gunicorn()
os.kill(master, signal.SIGHUP)
deadline = time.monotonic() + 20.0
while time.monotonic() < deadline:
    _, current_workers = find_gunicorn()
    if current_workers and current_workers.isdisjoint(old_workers):
        break
    time.sleep(0.05)
else:
    raise RuntimeError(f"timed out waiting for gunicorn worker reload (old={old_workers})")
""",
            self.config.site,
            stdin_text=payload,
        )
        anon = self.new_anonymous_session()
        try:
            for _ in range(80):
                try:
                    resp = anon.request("GET", "/api/method/ping")
                    if resp.status_code == 200:
                        return
                except requests.RequestException:
                    pass
                time.sleep(0.25)
            raise RuntimeError("timed out waiting for reloaded gunicorn worker to answer HTTP")
        finally:
            anon.close()


class CleanupTracker:
    """Tracks created sandbox records and state restores for guaranteed LIFO teardown."""

    def __init__(self, admin: FrappeSandboxClient) -> None:
        self._admin = admin
        self._records: list[tuple[str, str]] = []
        self._restores: list[Callable[[], object]] = []
        self._clients: list[FrappeSandboxClient] = []

    def track_doc(self, doctype: str, name: str) -> None:
        self._records.append((doctype, name))

    def track_restore(self, callback: Callable[[], object]) -> None:
        self._restores.append(callback)

    def track_client(self, client: FrappeSandboxClient) -> FrappeSandboxClient:
        self._clients.append(client)
        return client

    def cleanup(self) -> None:
        errors: list[str] = []
        for client in self._clients:
            client.close()
        for callback in reversed(self._restores):
            try:
                callback()
            except Exception as exc:  # noqa: BLE001 — cleanup must continue through all tracked restores
                errors.append(f"restore failed: {exc}")
        non_users = [(dt, name) for dt, name in reversed(self._records) if dt != "User"]
        users = [(dt, name) for dt, name in reversed(self._records) if dt == "User"]
        for doctype, name in (*non_users, *users):
            try:
                resp = self._admin.get_doc_response(doctype, name)
                if resp.status_code == 404:
                    continue
                if resp.status_code == 200:
                    data = _as_json_object(resp.json().get("data"), f"cleanup {doctype}/{name}")
                    if data.get("docstatus") == 1:
                        self._admin.cancel_doc_response(doctype, name)
                if doctype == "Employee":
                    self._admin.update_doc_response(doctype, name, {"user_id": ""})
                self._admin.delete_doc(doctype, name)
            except Exception as exc:  # noqa: BLE001 — cleanup must attempt every tracked record
                errors.append(f"delete {doctype}/{name} failed: {exc}")
        if errors:
            raise RuntimeError("sandbox cleanup errors:\n" + "\n".join(errors))


@pytest.fixture(scope="session")
def sandbox_config() -> SandboxConfig:
    return SandboxConfig.from_environment()


@pytest.fixture(scope="session")
def admin_client(sandbox_config: SandboxConfig) -> Iterator[FrappeSandboxClient]:
    client = FrappeSandboxClient(sandbox_config)
    client.login("Administrator", sandbox_config.admin_password)
    initial_gl = client.count_docs("GL Entry")
    initial_sle = client.count_docs("Stock Ledger Entry")
    try:
        yield client
    finally:
        try:
            final_gl = client.count_docs("GL Entry")
            final_sle = client.count_docs("Stock Ledger Entry")
            assert final_gl == initial_gl, f"expected zero new GL Entry rows (before={initial_gl}, after={final_gl})"
            assert final_sle == initial_sle, (
                f"expected zero new Stock Ledger Entry rows (before={initial_sle}, after={final_sle})"
            )
        finally:
            client.close()


@pytest.fixture
def cleanup(admin_client: FrappeSandboxClient) -> Iterator[CleanupTracker]:
    tracker = CleanupTracker(admin_client)
    try:
        yield tracker
    finally:
        tracker.cleanup()
