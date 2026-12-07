"""Scenario-bound and single-path sandbox acceptance tests for MCP client sign-in."""

import base64
import hashlib
import json
import re
import secrets
import subprocess
import uuid
from functools import partial
from html.parser import HTMLParser
from typing import cast
from urllib.parse import SplitResult, parse_qsl, urlsplit

import pytest
import requests
from syrupy.assertion import SnapshotAssertion

from tests.conftest import CleanupTracker, FrappeSandboxClient, JsonObject

SPEC_ID = "project/erpnext-ops/spec/feature/site-provisioning/mcp-client-sign-in"
MCP_ENDPOINT = "/api/v2/mcp"
MCP_RESOURCE_METADATA_PATH = f"/.well-known/oauth-protected-resource{MCP_ENDPOINT}"
SITE_ROOT_RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource"
AUTH_SERVER_METADATA_PATH = "/.well-known/oauth-authorization-server"
OPENID_CONFIG_PATH = "/.well-known/openid-configuration"
AUTHORIZE_PATH = "/api/method/frappe.integrations.oauth2.authorize"
TOKEN_PATH = "/api/method/frappe.integrations.oauth2.get_token"
OPENID_PROFILE_PATH = "/api/method/frappe.integrations.oauth2.openid_profile"
DCR_PATH = "/api/method/frappe.integrations.oauth2.register_client"
RESOURCE_METADATA_RE = re.compile(r'resource_metadata="([^"]+)"')


def _uid() -> str:
    return uuid.uuid4().hex[:8]


def _pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def _as_dict(value: object, context: str) -> JsonObject:
    if not isinstance(value, dict):
        raise TypeError(f"expected JSON object for {context}, got {type(value).__name__}: {value!r}")
    return {str(k): v for k, v in value.items()}


def _as_str(value: object, context: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"expected string for {context}, got {type(value).__name__}: {value!r}")
    return value


def _as_str_list(value: object, context: str) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise TypeError(f"expected list[str] for {context}, got {value!r}")
    return cast(list[str], value)


def _extract_resource_metadata_url(www_authenticate: str) -> str:
    match = RESOURCE_METADATA_RE.search(www_authenticate)
    assert match is not None, f"missing resource_metadata in WWW-Authenticate: {www_authenticate!r}"
    return match.group(1)


def _assert_callback_preserved(
    parsed: SplitResult,
    *,
    redirect_uri: str,
    params_map: dict[str, str],
) -> None:
    expected = urlsplit(redirect_uri)
    assert (parsed.scheme, parsed.netloc, parsed.path) == (expected.scheme, expected.netloc, expected.path)
    for key, value in parse_qsl(expected.query, keep_blank_values=True):
        assert params_map.get(key) == value


class _ConsentFormParser(HTMLParser):
    """Extract approval form action, CSRF token, and denial href from Frappe's consent page."""

    def __init__(self) -> None:
        super().__init__()
        self.form_action: str | None = None
        self.csrf_token: str | None = None
        self.denial_href: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {name: (value or "") for name, value in attrs}
        if tag == "form" and attr_map.get("method", "").upper() == "POST":
            action = attr_map.get("action", "")
            if "frappe.integrations.oauth2.approve" in action:
                self.form_action = action
        elif tag == "input" and attr_map.get("name") == "csrf_token":
            self.csrf_token = attr_map.get("value", "")
        elif tag == "a":
            href = attr_map.get("href", "")
            classes = set(attr_map.get("class", "").split())
            if "btn-light" in classes and href:
                self.denial_href = href


def _parse_consent_page(html: str) -> tuple[str, str, str]:
    parser = _ConsentFormParser()
    parser.feed(html)
    assert parser.form_action, "consent page missing approval form action"
    assert parser.csrf_token, "consent page missing csrf_token input"
    assert parser.denial_href, "consent page missing denial link"
    return parser.form_action, parser.csrf_token, parser.denial_href


def _docker_python(admin: FrappeSandboxClient, script: str, *args: str) -> str:
    # docker exec is the container boundary for sandbox site_config.json edits and gunicorn worker reload.
    command = (
        "docker",
        "exec",
        admin.config.bench_container,
        "/home/frappe/frappe-bench/env/bin/python",
        "-c",
        script,
        *args,
    )
    completed = subprocess.run(command, capture_output=True, text=True, check=True)
    return completed.stdout


def _read_site_config(admin: FrappeSandboxClient) -> JsonObject:
    raw = _docker_python(
        admin,
        "import json, sys; from pathlib import Path; "
        "print(Path('/home/frappe/frappe-bench/sites', sys.argv[1], 'site_config.json').read_text(encoding='utf-8'))",
        admin.config.site,
    )
    return _as_dict(json.loads(raw), "site_config.json")


def _write_site_config_and_reload(admin: FrappeSandboxClient, config_data: JsonObject) -> None:
    payload = json.dumps(config_data, indent=1) + "\n"
    _docker_python(
        admin,
        """
import os, signal, sys, time
from pathlib import Path

site, payload = sys.argv[1], sys.argv[2]
cfg_path = Path("/home/frappe/frappe-bench/sites", site, "site_config.json")
cfg_path.write_text(payload, encoding="utf-8")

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
        admin.config.site,
        payload,
    )
    anon = admin.new_anonymous_session()
    try:
        for _ in range(40):
            try:
                resp = anon.request("GET", OPENID_CONFIG_PATH)
                if resp.status_code == 200:
                    return
            except requests.RequestException:
                pass
        raise RuntimeError("timed out waiting for reloaded gunicorn worker to answer HTTP")
    finally:
        anon.close()


def _track_site_config_restore(admin: FrappeSandboxClient, cleanup: CleanupTracker) -> JsonObject:
    original = _read_site_config(admin)
    cleanup.track_restore(lambda: _write_site_config_and_reload(admin, original))
    return dict(original)


def _track_baseline_settings(admin: FrappeSandboxClient, cleanup: CleanupTracker) -> None:
    oauth_before = admin.get_doc("OAuth Settings", "OAuth Settings")
    system_before = admin.get_doc("System Settings", "System Settings")
    saved_oauth: JsonObject = {
        "show_auth_server_metadata": oauth_before.get("show_auth_server_metadata", 0),
        "show_protected_resource_metadata": oauth_before.get("show_protected_resource_metadata", 0),
        "enable_dynamic_client_registration": oauth_before.get("enable_dynamic_client_registration", 0),
        "skip_authorization": oauth_before.get("skip_authorization", 0),
    }
    saved_system: JsonObject = {
        "enable_mcp": system_before.get("enable_mcp", 0),
    }
    cleanup.track_restore(lambda: admin.update_doc("OAuth Settings", "OAuth Settings", saved_oauth))
    cleanup.track_restore(lambda: admin.update_doc("System Settings", "System Settings", saved_system))

    admin.update_doc(
        "OAuth Settings",
        "OAuth Settings",
        {
            "show_auth_server_metadata": 1,
            "show_protected_resource_metadata": 1,
            "enable_dynamic_client_registration": 1,
            "skip_authorization": 0,
        },
    )
    admin.update_doc("System Settings", "System Settings", {"enable_mcp": 1})


def _purge_client_oauth_rows(admin: FrappeSandboxClient, client_id: str) -> None:
    for doctype in ("OAuth Authorization Code", "OAuth Bearer Token"):
        rows = admin.list_docs(doctype, fields=["name"], filters={"client": client_id})
        for row in rows:
            name = _as_str(row.get("name"), f"{doctype}.name")
            admin.delete_doc(doctype, name)


def _create_worker(
    admin: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    roles: list[str] | None = None,
) -> tuple[str, FrappeSandboxClient]:
    uid = _uid()
    email = f"mcp-worker-{uid}@sandbox.invalid"
    password = f"Worker-{secrets.token_urlsafe(12)}!9a"
    assigned_roles = roles if roles is not None else ["Stock User"]
    admin.create_doc(
        "User",
        {
            "email": email,
            "first_name": f"Worker {uid}",
            "send_welcome_email": 0,
            "enabled": 1,
            "user_type": "System User",
            "new_password": password,
            "roles": [{"role": role} for role in assigned_roles],
        },
    )
    cleanup.track_doc("User", email)
    worker = cleanup.track_client(admin.new_session_for(email, password))
    return email, worker


def _register_public_client(
    anon: FrappeSandboxClient,
    admin: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    redirect_uri: str,
    scope: str = "all openid",
    skip_authorization: bool = False,
) -> str:
    resp = anon.request(
        "POST",
        DCR_PATH,
        json_body={
            "client_name": f"MCP Sandbox Client {_uid()}",
            "redirect_uris": [redirect_uri],
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
            "scope": scope,
        },
    )
    assert resp.status_code == 201, f"DCR failed ({resp.status_code}): {resp.text}"
    payload = _as_dict(resp.json(), "DCR response")
    assert "client_secret" not in payload
    client_id = _as_str(payload.get("client_id"), "DCR client_id")
    cleanup.track_doc("OAuth Client", client_id)
    cleanup.track_restore(partial(_purge_client_oauth_rows, admin, client_id))
    if skip_authorization:
        admin.update_doc("OAuth Client", client_id, {"skip_authorization": 1})
    return client_id


def _create_oauth_client(
    admin: FrappeSandboxClient,
    cleanup: CleanupTracker,
    *,
    redirect_uri: str,
    response_type: str = "Code",
    grant_type: str = "Authorization Code",
    scopes: str = "all openid",
    skip_authorization: int = 0,
    allowed_roles: list[str] | None = None,
) -> str:
    payload: JsonObject = {
        "app_name": f"Sandbox OAuth Client {_uid()}",
        "redirect_uris": redirect_uri,
        "default_redirect_uri": redirect_uri,
        "response_type": response_type,
        "grant_type": grant_type,
        "scopes": scopes,
        "skip_authorization": skip_authorization,
    }
    if allowed_roles is not None:
        payload["allowed_roles"] = [{"role": role} for role in allowed_roles]
    created = admin.create_doc("OAuth Client", payload)
    client_id = _as_str(created.get("client_id") or created.get("name"), "OAuth Client client_id")
    cleanup.track_doc("OAuth Client", client_id)
    cleanup.track_restore(partial(_purge_client_oauth_rows, admin, client_id))
    return client_id


def _exchange_code(
    anon: FrappeSandboxClient,
    *,
    client_id: str,
    code: str,
    redirect_uri: str,
    code_verifier: str,
) -> requests.Response:
    return anon.request(
        "POST",
        TOKEN_PATH,
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": redirect_uri,
            "client_id": client_id,
            "code_verifier": code_verifier,
        },
    )


def _mcp_rpc(
    anon: FrappeSandboxClient,
    *,
    access_token: str | None,
    method: str,
    params: JsonObject | None = None,
    req_id: int = 1,
) -> requests.Response:
    headers: dict[str, str] = {"Accept": "application/json, text/event-stream"}
    if access_token is not None:
        headers["Authorization"] = f"Bearer {access_token}"
    return anon.request(
        "POST",
        MCP_ENDPOINT,
        headers=headers,
        json_body={
            "jsonrpc": "2.0",
            "id": req_id,
            "method": method,
            "params": params or {},
        },
    )


def _assert_bearer_worker_identity_and_mcp(
    anon: FrappeSandboxClient,
    *,
    access_token: str,
    worker_email: str,
) -> None:
    profile_resp = anon.request(
        "GET",
        OPENID_PROFILE_PATH,
        headers={"Authorization": f"Bearer {access_token}"},
    )
    assert profile_resp.status_code == 200, profile_resp.text
    profile = _as_dict(profile_resp.json(), "openid_profile")
    assert profile.get("email") == worker_email

    tools_resp = _mcp_rpc(anon, access_token=access_token, method="tools/list", req_id=1)
    assert tools_resp.status_code == 200, tools_resp.text
    tools_payload = _as_dict(tools_resp.json(), "mcp tools/list")
    tools_result = _as_dict(tools_payload.get("result"), "mcp tools/list result")
    tools_raw = tools_result.get("tools")
    assert isinstance(tools_raw, list)
    tool_names = {item.get("name") for item in tools_raw if isinstance(item, dict)}
    assert tool_names

    list_resp = _mcp_rpc(
        anon,
        access_token=access_token,
        method="tools/call",
        params={"name": "list_documents", "arguments": {"doctype": "UOM", "fields": ["name"], "limit": 1}},
        req_id=2,
    )
    assert list_resp.status_code == 200, list_resp.text
    list_payload = _as_dict(list_resp.json(), "mcp list_documents")
    list_result = _as_dict(list_payload.get("result"), "mcp list_documents result")
    assert list_result.get("isError") is not True


def _assert_untrusted_discovery_and_refusal(
    admin: FrappeSandboxClient,
    worker: FrappeSandboxClient,
    anon: FrappeSandboxClient,
    *,
    client_id: str,
    redirect_uri: str,
    site_root: str,
) -> None:
    _, challenge = _pkce_pair()
    codes_before = admin.count_docs("OAuth Authorization Code")
    auth_resp = worker.request(
        "GET",
        AUTHORIZE_PATH,
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": "all openid",
            "state": f"st-{_uid()}",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        allow_redirects=False,
    )
    assert auth_resp.status_code >= 400
    assert "Location" not in auth_resp.headers
    assert admin.count_docs("OAuth Authorization Code") == codes_before

    as_meta_resp = anon.request("GET", AUTH_SERVER_METADATA_PATH)
    assert as_meta_resp.status_code == 200
    as_meta = _as_dict(as_meta_resp.json(), "oauth-authorization-server")
    assert "authorization_response_iss_parameter_supported" not in as_meta

    oid_resp = anon.request("GET", OPENID_CONFIG_PATH)
    assert oid_resp.status_code == 200
    oid_meta = _as_dict(oid_resp.json(), "openid-configuration")
    assert "authorization_response_iss_parameter_supported" not in oid_meta

    pr_resp = anon.request("GET", MCP_RESOURCE_METADATA_PATH)
    assert pr_resp.status_code == 200
    pr_meta = _as_dict(pr_resp.json(), "oauth-protected-resource/api/v2/mcp")
    assert pr_meta.get("resource") == site_root

    mcp_resp = _mcp_rpc(anon, access_token=None, method="tools/list")
    assert mcp_resp.status_code == 401
    www_auth = mcp_resp.headers.get("WWW-Authenticate", "")
    challenge_url = urlsplit(_extract_resource_metadata_url(www_auth))
    assert f"{challenge_url.scheme}://{challenge_url.netloc}" == site_root
    assert challenge_url.path != MCP_RESOURCE_METADATA_PATH
    challenge_doc_resp = anon.request("GET", challenge_url.path)
    assert challenge_doc_resp.status_code == 200
    assert _as_dict(challenge_doc_resp.json(), "untrusted challenge resource metadata").get("resource") == site_root


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-MCS1")
def test_worker_signs_in_from_mcp_client_with_issuer_and_discovery(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    snapshot: SnapshotAssertion,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    canonical = admin_client.config.base_url
    anon = cleanup.track_client(admin_client.new_anonymous_session())

    # Discover resource metadata and authorization server from /api/v2/mcp alone.
    challenge_resp = _mcp_rpc(anon, access_token=None, method="tools/list")
    assert challenge_resp.status_code == 401
    metadata_url = _extract_resource_metadata_url(challenge_resp.headers.get("WWW-Authenticate", ""))
    parsed_meta_url = urlsplit(metadata_url)
    assert f"{parsed_meta_url.scheme}://{parsed_meta_url.netloc}" == canonical
    assert parsed_meta_url.path == snapshot

    pr_resp = anon.request("GET", parsed_meta_url.path)
    assert pr_resp.status_code == 200
    pr_meta = _as_dict(pr_resp.json(), "protected resource metadata")
    assert pr_meta.get("resource") == f"{canonical}{MCP_ENDPOINT}"
    auth_servers = _as_str_list(pr_meta.get("authorization_servers"), "authorization_servers")
    assert auth_servers[0] == canonical

    as_resp = anon.request("GET", AUTH_SERVER_METADATA_PATH)
    assert as_resp.status_code == 200
    as_meta = _as_dict(as_resp.json(), "authorization server metadata")
    assert as_meta.get("issuer") == canonical
    assert as_meta.get("authorization_response_iss_parameter_supported") is True

    oid_resp = anon.request("GET", OPENID_CONFIG_PATH)
    assert oid_resp.status_code == 200
    oid_meta = _as_dict(oid_resp.json(), "openid configuration")
    assert oid_meta.get("issuer") == canonical
    assert oid_meta.get("authorization_response_iss_parameter_supported") is True

    worker_email, worker = _create_worker(admin_client, cleanup)
    redirect_uri = "https://client.sandbox.invalid/callback?keep=1"

    # Example row 1: approves access on the consent screen.
    client_id_consent = _register_public_client(anon, admin_client, cleanup, redirect_uri=redirect_uri)
    verifier_1, challenge_1 = _pkce_pair()
    state_1 = f"st-consent-{_uid()}"
    consent_resp = worker.request(
        "GET",
        AUTHORIZE_PATH,
        params={
            "response_type": "code",
            "client_id": client_id_consent,
            "redirect_uri": redirect_uri,
            "scope": "all openid",
            "state": state_1,
            "code_challenge": challenge_1,
            "code_challenge_method": "S256",
        },
        headers={"Accept": "text/html"},
        allow_redirects=False,
    )
    assert consent_resp.status_code == 200, consent_resp.text
    approve_action, csrf_token, _ = _parse_consent_page(consent_resp.text)

    approve_resp = worker.request(
        "POST",
        approve_action,
        data={"csrf_token": csrf_token},
        allow_redirects=False,
    )
    assert approve_resp.status_code in (301, 302, 303), approve_resp.text
    location_1 = approve_resp.headers["Location"]
    parsed_1 = urlsplit(location_1)
    assert not parsed_1.fragment
    q1 = parse_qsl(parsed_1.query, keep_blank_values=True)
    q1_map = dict(q1)
    _assert_callback_preserved(parsed_1, redirect_uri=redirect_uri, params_map=q1_map)
    assert q1_map.get("state") == state_1
    assert q1_map.get("iss") == canonical
    assert sum(1 for k, _ in q1 if k == "iss") == 1
    code_1 = _as_str(q1_map.get("code"), "authorization code (consent)")

    token_resp_1 = _exchange_code(
        anon,
        client_id=client_id_consent,
        code=code_1,
        redirect_uri=redirect_uri,
        code_verifier=verifier_1,
    )
    assert token_resp_1.status_code == 200, token_resp_1.text
    token_1 = _as_str(_as_dict(token_resp_1.json(), "token 1").get("access_token"), "access_token 1")
    _assert_bearer_worker_identity_and_mcp(anon, access_token=token_1, worker_email=worker_email)

    # Example row 2: the site skips the consent screen because the client is pre-authorized.
    client_id_preauth = _register_public_client(
        anon,
        admin_client,
        cleanup,
        redirect_uri=redirect_uri,
        skip_authorization=True,
    )
    verifier_2, challenge_2 = _pkce_pair()
    state_2 = f"st-preauth-{_uid()}"
    preauth_resp = worker.request(
        "GET",
        AUTHORIZE_PATH,
        params={
            "response_type": "code",
            "client_id": client_id_preauth,
            "redirect_uri": redirect_uri,
            "scope": "all openid",
            "state": state_2,
            "code_challenge": challenge_2,
            "code_challenge_method": "S256",
        },
        allow_redirects=False,
    )
    assert preauth_resp.status_code in (301, 302, 303), preauth_resp.text
    location_2 = preauth_resp.headers["Location"]
    parsed_2 = urlsplit(location_2)
    assert not parsed_2.fragment
    q2 = parse_qsl(parsed_2.query, keep_blank_values=True)
    q2_map = dict(q2)
    _assert_callback_preserved(parsed_2, redirect_uri=redirect_uri, params_map=q2_map)
    assert q2_map.get("state") == state_2
    assert q2_map.get("iss") == canonical
    assert sum(1 for k, _ in q2 if k == "iss") == 1
    code_2 = _as_str(q2_map.get("code"), "authorization code (pre-authorized)")

    token_resp_2 = _exchange_code(
        anon,
        client_id=client_id_preauth,
        code=code_2,
        redirect_uri=redirect_uri,
        code_verifier=verifier_2,
    )
    assert token_resp_2.status_code == 200, token_resp_2.text
    token_2 = _as_str(_as_dict(token_resp_2.json(), "token 2").get("access_token"), "access_token 2")
    _assert_bearer_worker_identity_and_mcp(anon, access_token=token_2, worker_email=worker_email)


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-MCS2")
def test_worker_denies_mcp_client_consent(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    snapshot: SnapshotAssertion,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    canonical = admin_client.config.base_url
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    _, worker = _create_worker(admin_client, cleanup)
    redirect_uri = "https://client.sandbox.invalid/deny-cb?keep=1"
    client_id = _register_public_client(anon, admin_client, cleanup, redirect_uri=redirect_uri)
    _, challenge = _pkce_pair()
    state = f"st-deny-{_uid()}"

    codes_before = admin_client.count_docs("OAuth Authorization Code")
    consent_resp = worker.request(
        "GET",
        AUTHORIZE_PATH,
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": "all openid",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        headers={"Accept": "text/html"},
        allow_redirects=False,
    )
    assert consent_resp.status_code == 200, consent_resp.text
    _, _, denial_href = _parse_consent_page(consent_resp.text)

    parsed = urlsplit(denial_href)
    assert not parsed.fragment
    q = parse_qsl(parsed.query, keep_blank_values=True)
    q_map = dict(q)
    _assert_callback_preserved(parsed, redirect_uri=redirect_uri, params_map=q_map)
    assert q_map.get("error") == snapshot
    assert q_map.get("state") == state
    assert q_map.get("iss") == canonical
    assert sum(1 for k, _ in q if k == "iss") == 1
    assert "code" not in q_map
    assert admin_client.count_docs("OAuth Authorization Code") == codes_before


@pytest.mark.integration
@pytest.mark.spec(SPEC_ID, "UC-MCS4")
def test_site_refuses_sign_in_when_issuer_untrusted(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    original_config = _track_site_config_restore(admin_client, cleanup)
    canonical = admin_client.config.base_url
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    _, worker = _create_worker(admin_client, cleanup)
    redirect_uri = "https://client.sandbox.invalid/untrusted-cb"
    client_id = _register_public_client(anon, admin_client, cleanup, redirect_uri=redirect_uri)

    # Row 1: configured public address is missing.
    missing_cfg = dict(original_config)
    missing_cfg.pop("host_name", None)
    _write_site_config_and_reload(admin_client, missing_cfg)
    _assert_untrusted_discovery_and_refusal(
        admin_client,
        worker,
        anon,
        client_id=client_id,
        redirect_uri=redirect_uri,
        site_root=canonical,
    )

    # Row 2: configured public address is not HTTPS.
    parsed_canonical = urlsplit(canonical)
    http_cfg = dict(original_config)
    http_cfg["host_name"] = f"http://{parsed_canonical.netloc}"
    _write_site_config_and_reload(admin_client, http_cfg)
    _assert_untrusted_discovery_and_refusal(
        admin_client,
        worker,
        anon,
        client_id=client_id,
        redirect_uri=redirect_uri,
        site_root=canonical,
    )

    # Row 3: configured public address disagrees with the address the site serves.
    disagree_cfg = dict(original_config)
    disagree_cfg["host_name"] = "https://other.sandbox.invalid"
    _write_site_config_and_reload(admin_client, disagree_cfg)
    _assert_untrusted_discovery_and_refusal(
        admin_client,
        worker,
        anon,
        client_id=client_id,
        redirect_uri=redirect_uri,
        site_root=canonical,
    )


@pytest.mark.integration
def test_automatic_consent_with_active_grant_returns_issuer(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    canonical = admin_client.config.base_url
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    worker_email, worker = _create_worker(admin_client, cleanup)
    redirect_uri = "https://client.sandbox.invalid/auto-cb?keep=1"
    client_id = _register_public_client(anon, admin_client, cleanup, redirect_uri=redirect_uri)

    # Establish an active bearer token via initial explicit consent.
    verifier_1, challenge_1 = _pkce_pair()
    consent_resp = worker.request(
        "GET",
        AUTHORIZE_PATH,
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": "all openid",
            "state": f"st-seed-{_uid()}",
            "code_challenge": challenge_1,
            "code_challenge_method": "S256",
        },
        headers={"Accept": "text/html"},
        allow_redirects=False,
    )
    assert consent_resp.status_code == 200
    approve_action, csrf_token, _ = _parse_consent_page(consent_resp.text)
    approve_resp = worker.request("POST", approve_action, data={"csrf_token": csrf_token}, allow_redirects=False)
    assert approve_resp.status_code in (301, 302, 303)
    code_1 = dict(parse_qsl(urlsplit(approve_resp.headers["Location"]).query))["code"]
    seed_token_resp = _exchange_code(
        anon,
        client_id=client_id,
        code=code_1,
        redirect_uri=redirect_uri,
        code_verifier=verifier_1,
    )
    assert seed_token_resp.status_code == 200

    # Enable OAuth Settings skip_authorization (Auto) and verify second authorization skips consent with iss.
    admin_client.update_doc("OAuth Settings", "OAuth Settings", {"skip_authorization": 1})
    verifier_2, challenge_2 = _pkce_pair()
    state_2 = f"st-auto-{_uid()}"
    auto_resp = worker.request(
        "GET",
        AUTHORIZE_PATH,
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": "all openid",
            "state": state_2,
            "code_challenge": challenge_2,
            "code_challenge_method": "S256",
        },
        allow_redirects=False,
    )
    assert auto_resp.status_code in (301, 302, 303), auto_resp.text
    parsed_auto = urlsplit(auto_resp.headers["Location"])
    assert not parsed_auto.fragment
    q2 = dict(parse_qsl(parsed_auto.query, keep_blank_values=True))
    _assert_callback_preserved(parsed_auto, redirect_uri=redirect_uri, params_map=q2)
    assert q2.get("state") == state_2
    assert q2.get("iss") == canonical
    code_2 = _as_str(q2.get("code"), "auto authorization code")

    token_resp_2 = _exchange_code(
        anon,
        client_id=client_id,
        code=code_2,
        redirect_uri=redirect_uri,
        code_verifier=verifier_2,
    )
    assert token_resp_2.status_code == 200, token_resp_2.text
    token_2 = _as_str(_as_dict(token_resp_2.json(), "auto token").get("access_token"), "auto access_token")
    profile_resp = anon.request("GET", OPENID_PROFILE_PATH, headers={"Authorization": f"Bearer {token_2}"})
    assert profile_resp.status_code == 200
    assert _as_dict(profile_resp.json(), "auto profile").get("email") == worker_email


@pytest.mark.integration
def test_legacy_hostname_disagreement_fails_closed(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    original_config = _track_site_config_restore(admin_client, cleanup)
    canonical = admin_client.config.base_url
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    _, worker = _create_worker(admin_client, cleanup)
    redirect_uri = "https://client.sandbox.invalid/legacy-cb"
    client_id = _register_public_client(anon, admin_client, cleanup, redirect_uri=redirect_uri)

    conflict_cfg = dict(original_config)
    conflict_cfg["hostname"] = "https://legacy-other.sandbox.invalid"
    _write_site_config_and_reload(admin_client, conflict_cfg)

    _assert_untrusted_discovery_and_refusal(
        admin_client,
        worker,
        anon,
        client_id=client_id,
        redirect_uri=redirect_uri,
        site_root=canonical,
    )


@pytest.mark.integration
def test_social_login_key_base_url_disagreement_fails_closed(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    canonical = admin_client.config.base_url
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    _, worker = _create_worker(admin_client, cleanup)
    redirect_uri = "https://client.sandbox.invalid/slk-cb"
    client_id = _register_public_client(anon, admin_client, cleanup, redirect_uri=redirect_uri)

    existing_resp = admin_client.get_doc_response("Social Login Key", "frappe")
    if existing_resp.status_code == 200:
        old_base_url = _as_dict(existing_resp.json().get("data"), "Social Login Key").get("base_url")
        cleanup.track_restore(
            lambda: admin_client.update_doc("Social Login Key", "frappe", {"base_url": old_base_url or ""})
        )
        admin_client.update_doc("Social Login Key", "frappe", {"base_url": "https://slk-other.sandbox.invalid"})
    else:
        admin_client.create_doc(
            "Social Login Key",
            {
                "social_login_provider": "Frappe",
                "provider_name": "Frappe",
                "enable_social_login": 0,
                "base_url": "https://slk-other.sandbox.invalid",
                "authorize_url": "/api/method/frappe.integrations.oauth2.authorize",
                "access_token_url": "/api/method/frappe.integrations.oauth2.get_token",
                "redirect_url": "/api/method/frappe.integrations.oauth2_logins.login_via_frappe",
            },
        )
        cleanup.track_doc("Social Login Key", "frappe")

    _assert_untrusted_discovery_and_refusal(
        admin_client,
        worker,
        anon,
        client_id=client_id,
        redirect_uri=redirect_uri,
        site_root=canonical,
    )


@pytest.mark.integration
def test_non_canonical_host_name_fails_closed(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    original_config = _track_site_config_restore(admin_client, cleanup)
    canonical = admin_client.config.base_url
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    _, worker = _create_worker(admin_client, cleanup)
    redirect_uri = "https://client.sandbox.invalid/case-cb"
    client_id = _register_public_client(anon, admin_client, cleanup, redirect_uri=redirect_uri)

    parsed_canonical = urlsplit(canonical)
    uppercase_cfg = dict(original_config)
    uppercase_cfg["host_name"] = f"https://{parsed_canonical.netloc.upper()}"
    _write_site_config_and_reload(admin_client, uppercase_cfg)

    _assert_untrusted_discovery_and_refusal(
        admin_client,
        worker,
        anon,
        client_id=client_id,
        redirect_uri=redirect_uri,
        site_root=canonical,
    )


@pytest.mark.integration
def test_mcp_disabled_serves_404_and_site_root_resource_metadata(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    canonical = admin_client.config.base_url
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    admin_client.update_doc("System Settings", "System Settings", {"enable_mcp": 0})

    mcp_resp = _mcp_rpc(anon, access_token=None, method="tools/list")
    assert mcp_resp.status_code == 404

    pr_resp = anon.request("GET", MCP_RESOURCE_METADATA_PATH)
    assert pr_resp.status_code == 200
    assert _as_dict(pr_resp.json(), "disabled mcp resource metadata").get("resource") == canonical


@pytest.mark.integration
def test_auth_server_metadata_disabled_serves_404(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    admin_client.update_doc("OAuth Settings", "OAuth Settings", {"show_auth_server_metadata": 0})

    resp = anon.request("GET", AUTH_SERVER_METADATA_PATH)
    assert resp.status_code == 404


@pytest.mark.integration
def test_protected_resource_metadata_disabled_omits_discovery_and_challenge(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    admin_client.update_doc("OAuth Settings", "OAuth Settings", {"show_protected_resource_metadata": 0})

    pr_resp = anon.request("GET", MCP_RESOURCE_METADATA_PATH)
    assert pr_resp.status_code == 404

    mcp_resp = _mcp_rpc(anon, access_token=None, method="tools/list")
    assert mcp_resp.status_code == 401
    assert "WWW-Authenticate" not in mcp_resp.headers


@pytest.mark.integration
def test_site_root_resource_metadata_and_non_mcp_challenge_remain_site_root(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    snapshot: SnapshotAssertion,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    canonical = admin_client.config.base_url
    anon = cleanup.track_client(admin_client.new_anonymous_session())

    root_pr_resp = anon.request("GET", SITE_ROOT_RESOURCE_METADATA_PATH)
    assert root_pr_resp.status_code == 200
    root_pr = _as_dict(root_pr_resp.json(), "site-root resource metadata")
    assert root_pr.get("resource") == canonical

    non_mcp_resp = anon.request("GET", "/api/resource/User/Administrator")
    assert non_mcp_resp.status_code in (401, 403)
    www_auth = non_mcp_resp.headers.get("WWW-Authenticate", "")
    parsed_challenge = urlsplit(_extract_resource_metadata_url(www_auth))
    assert f"{parsed_challenge.scheme}://{parsed_challenge.netloc}" == canonical
    assert parsed_challenge.path == snapshot


@pytest.mark.integration
def test_invalid_client_or_redirect_uri_answered_directly_without_redirect(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    _, worker = _create_worker(admin_client, cleanup)
    registered_uri = "https://client.sandbox.invalid/registered-cb"
    client_id = _register_public_client(anon, admin_client, cleanup, redirect_uri=registered_uri)

    codes_before = admin_client.count_docs("OAuth Authorization Code")
    resp = worker.request(
        "GET",
        AUTHORIZE_PATH,
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": "https://evil.sandbox.invalid/other-cb",
            "scope": "all openid",
            "state": f"st-bad-uri-{_uid()}",
        },
        allow_redirects=False,
    )
    assert resp.status_code >= 400
    assert "Location" not in resp.headers
    assert admin_client.count_docs("OAuth Authorization Code") == codes_before


@pytest.mark.integration
def test_worker_outside_client_allowed_roles_refused_without_code(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    _, worker = _create_worker(admin_client, cleanup, roles=["Stock User"])
    redirect_uri = "https://client.sandbox.invalid/roles-cb"
    client_id = _create_oauth_client(
        admin_client,
        cleanup,
        redirect_uri=redirect_uri,
        skip_authorization=1,
        allowed_roles=["Accounts Manager"],
    )
    _, challenge = _pkce_pair()

    codes_before = admin_client.count_docs("OAuth Authorization Code")
    resp = worker.request(
        "GET",
        AUTHORIZE_PATH,
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": "all openid",
            "state": f"st-roles-{_uid()}",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        allow_redirects=False,
    )
    assert resp.status_code >= 400
    assert "Location" not in resp.headers
    assert admin_client.count_docs("OAuth Authorization Code") == codes_before


@pytest.mark.integration
def test_mismatched_pkce_verifier_rejected_at_token_exchange(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    _, worker = _create_worker(admin_client, cleanup)
    redirect_uri = "https://client.sandbox.invalid/pkce-cb"
    client_id = _register_public_client(
        anon,
        admin_client,
        cleanup,
        redirect_uri=redirect_uri,
        skip_authorization=True,
    )
    _, challenge = _pkce_pair()
    wrong_verifier, _ = _pkce_pair()

    auth_resp = worker.request(
        "GET",
        AUTHORIZE_PATH,
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": "all openid",
            "state": f"st-pkce-{_uid()}",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        allow_redirects=False,
    )
    assert auth_resp.status_code in (301, 302, 303)
    code = dict(parse_qsl(urlsplit(auth_resp.headers["Location"]).query))["code"]

    token_resp = _exchange_code(
        anon,
        client_id=client_id,
        code=code,
        redirect_uri=redirect_uri,
        code_verifier=wrong_verifier,
    )
    assert token_resp.status_code >= 400
    payload = _as_dict(token_resp.json(), "pkce mismatch response")
    assert "access_token" not in payload


@pytest.mark.integration
def test_duplicate_iss_in_registered_callback_refused_before_code_creation(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    _, worker = _create_worker(admin_client, cleanup)
    redirect_uri = "https://client.sandbox.invalid/dup-iss?iss=https://preexisting.sandbox.invalid"
    client_id = _create_oauth_client(
        admin_client,
        cleanup,
        redirect_uri=redirect_uri,
        skip_authorization=0,
    )
    _, challenge = _pkce_pair()
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "scope": "all openid",
        "state": f"st-dup-{_uid()}",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }

    codes_before = admin_client.count_docs("OAuth Authorization Code")
    # Consent branch refuses before rendering any consent denial link.
    consent_resp = worker.request("GET", AUTHORIZE_PATH, params=params, allow_redirects=False)
    assert consent_resp.status_code >= 400
    assert "Location" not in consent_resp.headers
    assert admin_client.count_docs("OAuth Authorization Code") == codes_before

    # Auto-approval branch refuses before save_authorization_code can commit a code.
    admin_client.update_doc("OAuth Client", client_id, {"skip_authorization": 1})
    auto_resp = worker.request("GET", AUTHORIZE_PATH, params=params, allow_redirects=False)
    assert auto_resp.status_code >= 400
    assert "Location" not in auto_resp.headers
    assert admin_client.count_docs("OAuth Authorization Code") == codes_before


@pytest.mark.integration
def test_token_response_type_places_issuer_in_fragment_on_approval_and_denial(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
    snapshot: SnapshotAssertion,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    canonical = admin_client.config.base_url
    _, worker = _create_worker(admin_client, cleanup)
    redirect_uri = "https://client.sandbox.invalid/implicit-cb?keep=1"
    expected_query = parse_qsl(urlsplit(redirect_uri).query, keep_blank_values=True)
    client_id = _create_oauth_client(
        admin_client,
        cleanup,
        redirect_uri=redirect_uri,
        response_type="Token",
        grant_type="Implicit",
        scopes="all",
        skip_authorization=0,
    )
    state = f"st-token-{_uid()}"

    consent_resp = worker.request(
        "GET",
        AUTHORIZE_PATH,
        params={
            "response_type": "token",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": "all",
            "state": state,
        },
        headers={"Accept": "text/html"},
        allow_redirects=False,
    )
    assert consent_resp.status_code == 200, consent_resp.text
    approve_action, csrf_token, denial_href = _parse_consent_page(consent_resp.text)

    # Denial target places error, state, and iss in fragment while keeping callback query.
    parsed_deny = urlsplit(denial_href)
    assert parse_qsl(parsed_deny.query, keep_blank_values=True) == expected_query
    deny_frag = parse_qsl(parsed_deny.fragment, keep_blank_values=True)
    deny_frag_map = dict(deny_frag)
    assert deny_frag_map.get("error") == snapshot
    assert deny_frag_map.get("state") == state
    assert deny_frag_map.get("iss") == canonical
    assert sum(1 for k, _ in deny_frag if k == "iss") == 1

    # Approval places access_token, state, and iss in fragment while keeping callback query.
    approve_resp = worker.request("POST", approve_action, data={"csrf_token": csrf_token}, allow_redirects=False)
    assert approve_resp.status_code in (301, 302, 303), approve_resp.text
    parsed_ok = urlsplit(approve_resp.headers["Location"])
    assert parse_qsl(parsed_ok.query, keep_blank_values=True) == expected_query
    ok_frag = parse_qsl(parsed_ok.fragment, keep_blank_values=True)
    ok_frag_map = dict(ok_frag)
    assert ok_frag_map.get("access_token")
    assert ok_frag_map.get("state") == state
    assert ok_frag_map.get("iss") == canonical
    assert sum(1 for k, _ in ok_frag if k == "iss") == 1


@pytest.mark.integration
def test_code_with_fragment_response_mode_keeps_issuer_in_query(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    canonical = admin_client.config.base_url
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    _, worker = _create_worker(admin_client, cleanup)
    redirect_uri = "https://client.sandbox.invalid/rm-cb?keep=1"
    client_id = _register_public_client(
        anon,
        admin_client,
        cleanup,
        redirect_uri=redirect_uri,
        skip_authorization=True,
    )
    _, challenge = _pkce_pair()
    state = f"st-rm-{_uid()}"

    resp = worker.request(
        "GET",
        AUTHORIZE_PATH,
        params={
            "response_type": "code",
            "response_mode": "fragment",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": "all openid",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        allow_redirects=False,
    )
    assert resp.status_code in (301, 302, 303), resp.text
    parsed = urlsplit(resp.headers["Location"])
    assert not parsed.fragment
    q = parse_qsl(parsed.query, keep_blank_values=True)
    q_map = dict(q)
    _assert_callback_preserved(parsed, redirect_uri=redirect_uri, params_map=q_map)
    assert q_map.get("code")
    assert q_map.get("state") == state
    assert q_map.get("iss") == canonical
    assert sum(1 for k, _ in q if k == "iss") == 1


@pytest.mark.integration
def test_repeated_site_migration_preserves_sign_in_and_discovery(
    admin_client: FrappeSandboxClient,
    cleanup: CleanupTracker,
) -> None:
    _track_baseline_settings(admin_client, cleanup)
    canonical = admin_client.config.base_url
    anon = cleanup.track_client(admin_client.new_anonymous_session())
    _, worker = _create_worker(admin_client, cleanup)
    redirect_uri = "https://client.sandbox.invalid/migrate-cb?keep=1"
    client_id = _register_public_client(
        anon,
        admin_client,
        cleanup,
        redirect_uri=redirect_uri,
        skip_authorization=True,
    )

    admin_client.run_bench("migrate")
    admin_client.run_bench("migrate")

    as_meta = _as_dict(anon.request("GET", AUTH_SERVER_METADATA_PATH).json(), "post-migrate AS metadata")
    assert as_meta.get("issuer") == canonical
    assert as_meta.get("authorization_response_iss_parameter_supported") is True

    pr_meta = _as_dict(anon.request("GET", MCP_RESOURCE_METADATA_PATH).json(), "post-migrate PR metadata")
    assert pr_meta.get("resource") == f"{canonical}{MCP_ENDPOINT}"

    verifier, challenge = _pkce_pair()
    state = f"st-mig-{_uid()}"
    auth_resp = worker.request(
        "GET",
        AUTHORIZE_PATH,
        params={
            "response_type": "code",
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "scope": "all openid",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        },
        allow_redirects=False,
    )
    assert auth_resp.status_code in (301, 302, 303), auth_resp.text
    q = dict(parse_qsl(urlsplit(auth_resp.headers["Location"]).query, keep_blank_values=True))
    assert q.get("iss") == canonical
    assert q.get("state") == state
    token_resp = _exchange_code(
        anon,
        client_id=client_id,
        code=_as_str(q.get("code"), "post-migrate code"),
        redirect_uri=redirect_uri,
        code_verifier=verifier,
    )
    assert token_resp.status_code == 200, token_resp.text
