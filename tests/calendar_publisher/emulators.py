"""Stateful local loopback HTTP protocol emulators for Frappe source confinement and Google Calendar v3 + OAuth."""

import base64
import hashlib
import importlib
import inspect
import json
import re
import sys
import threading
import types
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlsplit

_FIELDS_ITEMS_RE = re.compile(r"items\(([^)]+)\)")


class _FakeFrappePermissionError(Exception):
    pass


class _FakeFrappeValidationError(Exception):
    pass


class _FrappeShimModule(types.ModuleType):
    _calendar_emulator_shim: bool
    PermissionError: type[Exception]
    ValidationError: type[Exception]
    _: Any
    throw: Any
    whitelist: Any
    session: Any
    local: Any
    conf: dict[str, object]
    get_roles: Any
    get_all: Any
    db: Any


def _install_frappe_shim() -> _FrappeShimModule:
    """Install or return a minimal in-process Frappe shim mirroring whitelist registration and RPC state."""
    existing = sys.modules.get("frappe")
    if isinstance(existing, _FrappeShimModule):
        return existing

    mod = _FrappeShimModule("frappe")
    mod._calendar_emulator_shim = True
    mod.PermissionError = _FakeFrappePermissionError
    mod.ValidationError = _FakeFrappeValidationError
    mod._ = lambda text: text

    def _throw(msg: str, exc: type[Exception] = _FakeFrappeValidationError) -> None:
        raise exc(msg)

    def _whitelist(*, methods: list[str] | None = None) -> Any:
        allowed = [m.upper() for m in (methods or ["GET", "POST"])]

        def _decorator(fn: Any) -> Any:
            fn._frappe_whitelisted_methods = tuple(allowed)
            return fn

        return _decorator

    mod.throw = _throw
    mod.whitelist = _whitelist
    mod.session = types.SimpleNamespace(user="Guest")
    mod.local = types.SimpleNamespace(site="", request=None, form_dict={})
    mod.conf = {}
    mod.get_roles = lambda _user: []
    mod.get_all = lambda *_args, **_kwargs: []
    # Endpoints bind these by name at import, so they read the request's state from `mod.local`.
    utils = types.ModuleType("frappe.utils")
    utils.__dict__["nowdate"] = lambda: mod.local.today
    utils.__dict__["get_url_to_form"] = lambda doctype, name: (
        f"https://{mod.local.site}/desk/{doctype.lower().replace(' ', '-')}/{quote(name, safe='')}"
    )
    sys.modules["frappe"] = mod
    sys.modules["frappe.utils"] = utils
    return mod


def _matches(value: object, condition: object) -> bool:
    if isinstance(condition, list) and len(condition) == 2:
        operator, operand = condition
        if operator == "in":
            return value in operand
        if operator == ">":
            return float(str(value or 0)) > float(operand)
        raise ValueError(f"unsupported emulated filter operator {operator!r}")
    return bool(value == condition)


def _resolve_site_blueprint_callable(dotted_path: str) -> Callable[..., object]:
    module_name, _, attr_name = dotted_path.rpartition(".")
    full_module = f"apps.site_blueprint.{module_name}" if not module_name.startswith("apps.") else module_name
    loaded = importlib.import_module(full_module)
    target: object = getattr(loaded, attr_name)
    if not callable(target):
        raise TypeError(f"resolved hook {dotted_path!r} is not callable")
    return target


@dataclass
class FrappeEmulatorState:
    """In-memory synthetic ERPNext tenant state executing site_blueprint hooks.auth_hooks and Frappe RPC dispatch."""

    site_fqdn: str
    users: dict[str, tuple[str, set[str]]] = field(default_factory=dict)  # token -> (user_email, roles)
    bindings: dict[str, dict[str, Any]] = field(default_factory=dict)
    employees: list[dict[str, object]] = field(default_factory=list)
    leave_applications: list[dict[str, object]] = field(default_factory=list)
    events: list[dict[str, object]] = field(default_factory=list)
    timesheets: list[dict[str, object]] = field(default_factory=list)
    records: dict[str, list[dict[str, object]]] = field(default_factory=dict)  # doctype -> rows, child tables included
    time_zone: str = "UTC"
    today: str = "2026-06-01"
    arrives_mid_scan: dict[str, tuple[str, dict[str, object]]] = field(default_factory=dict)  # source -> (doctype, row)
    allow_overprivileged_generic_leave: bool = False
    mutate_on_second_page: dict[str, object] | None = None
    truncate_first_page: bool = False
    page_calls: int = 0
    write_attempts: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)


class _FrappeServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, state: FrappeEmulatorState) -> None:
        self.state = state
        super().__init__(("127.0.0.1", 0), _FrappeRequestHandler)


class _FrappeRequestHandler(BaseHTTPRequestHandler):
    server: _FrappeServer

    def log_message(self, format: str, *args: object) -> None:
        _ = (format, args)

    def _send_json(self, status: int, body: Mapping[str, object]) -> None:
        raw = json.dumps(dict(body)).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _handle(self, method: str) -> None:
        state = self.server.state
        parsed = urlsplit(self.path)
        query = {k: v[-1] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}
        length = int(self.headers.get("Content-Length", "0") or "0")
        body_bytes = self.rfile.read(length) if length > 0 else b""
        content_type = self.headers.get("Content-Type", "")
        form: dict[str, str] = {}
        form_dict: dict[str, object] = dict(query)
        if body_bytes and "application/x-www-form-urlencoded" in content_type:
            form = {k: v[-1] for k, v in parse_qs(body_bytes.decode("utf-8")).items()}
            form_dict.update(form)
        elif body_bytes and "application/json" in content_type:
            try:
                parsed_json: object = json.loads(body_bytes.decode("utf-8"))
            except ValueError:
                parsed_json = None
            if isinstance(parsed_json, Mapping):
                form_dict.update({str(k): v for k, v in parsed_json.items()})

        auth = self.headers.get("Authorization", "")
        token = auth.removeprefix("token ").strip() if auth.startswith("token ") else ""
        with state.lock:
            if method in {"POST", "PUT", "DELETE", "PATCH"}:
                state.write_attempts += 1
            user_info = state.users.get(token)
            if user_info is None:
                self._send_json(401, {"exc_type": "AuthenticationError"})
                return
            user_email, user_roles = user_info

            frappe_mod = _install_frappe_shim()
            hooks_mod = importlib.import_module("apps.site_blueprint.site_blueprint.hooks")

            def _get_all(
                doctype: str,
                *,
                filters: Mapping[str, object] | None = None,
                fields: list[str] | None = None,
                order_by: str | None = None,
                limit_page_length: int = 0,
            ) -> list[dict[str, object]]:
                _ = (order_by, limit_page_length)
                stored = {
                    "Leave Application": state.leave_applications,
                    "Employee": state.employees,
                    **state.records,
                }
                matched: list[dict[str, object]] = []
                for row in stored.get(doctype, []):
                    if all(_matches(row.get(name), condition) for name, condition in (filters or {}).items()):
                        matched.append({f: row.get(f) for f in fields} if fields is not None else dict(row))
                return matched

            frappe_mod.session = types.SimpleNamespace(user=user_email)
            frappe_mod.local = types.SimpleNamespace(
                site=state.site_fqdn,
                today=state.today,
                request=types.SimpleNamespace(
                    method=method,
                    path=parsed.path,
                    args=query,
                    form=form,
                    data=body_bytes,
                ),
                form_dict=form_dict,
            )
            frappe_mod.conf = {
                "host_name": f"https://{state.site_fqdn}",
                "calendar_publisher_bindings": state.bindings,
            }
            frappe_mod.get_roles = lambda _u: sorted(user_roles)
            frappe_mod.get_all = _get_all
            frappe_mod.db = types.SimpleNamespace(
                exists=lambda _doctype, name: name in state.records,
                get_single_value=lambda _doctype, _field: state.time_zone,
            )

            if state.allow_overprivileged_generic_leave and parsed.path == "/api/resource/Leave%20Application":
                self._send_json(200, {"data": list(state.leave_applications)})
                return

            # 1. Execute every auth hook actually registered in site_blueprint/hooks.py BEFORE routing.
            registered_auth_hooks: Sequence[str] = getattr(hooks_mod, "auth_hooks", [])
            try:
                for hook_path in registered_auth_hooks:
                    _resolve_site_blueprint_callable(hook_path)()
            except _FakeFrappePermissionError as exc:
                self._send_json(403, {"exc_type": "PermissionError", "message": str(exc)})
                return

            # 2. Mirror Frappe app.py: client-supplied form_dict["cmd"] dispatches BEFORE /api/method routing.
            if "cmd" in form_dict:
                self._send_json(200, {"message": {"dispatched_cmd": str(form_dict["cmd"])}})
                return

            # 3. Mirror Frappe api/v1.py + handler.py: set form_dict["cmd"] = method, check @frappe.whitelist, call with filtered kwargs!
            if parsed.path.startswith("/api/method/"):
                method_dotted = parsed.path.removeprefix("/api/method/").strip("/")
                frappe_mod.local.form_dict["cmd"] = method_dotted
                try:
                    target_fn = _resolve_site_blueprint_callable(method_dotted)
                except (ImportError, AttributeError, TypeError):
                    self._send_json(404, {"exc_type": "DoesNotExistError"})
                    return
                allowed_methods: object = getattr(target_fn, "_frappe_whitelisted_methods", None)
                if not isinstance(allowed_methods, tuple) or method.upper() not in allowed_methods:
                    self._send_json(403, {"exc_type": "PermissionError", "message": "not whitelisted for method"})
                    return

                state.page_calls += 1
                if state.mutate_on_second_page is not None and state.page_calls == 2:
                    state.leave_applications.append(state.mutate_on_second_page)
                    state.mutate_on_second_page = None

                if "after_name" in query and query.get("source") in state.arrives_mid_scan:
                    doctype, row = state.arrives_mid_scan.pop(query["source"])
                    state.records.setdefault(doctype, []).append(row)

                sig = inspect.signature(target_fn)
                call_kwargs = {
                    param: frappe_mod.local.form_dict[param]
                    for param in sig.parameters
                    if param in frappe_mod.local.form_dict
                }
                try:
                    result = target_fn(**call_kwargs)
                except _FakeFrappePermissionError as exc:
                    self._send_json(403, {"exc_type": "PermissionError", "message": str(exc)})
                    return
                except _FakeFrappeValidationError as exc:
                    status = 409 if "generation_mismatch" in str(exc) else 417
                    self._send_json(status, {"exc_type": "ValidationError", "message": str(exc)})
                    return
                if state.truncate_first_page and isinstance(result, Mapping):
                    truncated = dict(result)
                    truncated["items"] = []
                    truncated["has_more"] = False
                    self._send_json(200, {"message": truncated})
                    return
                self._send_json(200, {"message": result})
                return

            # Generic Frappe routes succeed if auth_hooks failed to deny the request!
            if parsed.path == "/api/resource/Leave%20Application" and method == "GET":
                self._send_json(200, {"data": list(state.leave_applications)})
                return
            if parsed.path == "/api/resource/Employee" and method == "GET":
                self._send_json(200, {"data": list(state.employees)})
                return
            if parsed.path == "/api/resource/Event":
                self._send_json(200, {"data": list(state.events)})
                return
            if parsed.path == "/api/resource/Timesheet" and method == "GET":
                self._send_json(200, {"data": list(state.timesheets)})
                return
            if parsed.path == "/api/v2/mcp":
                self._send_json(200, {"result": {"tools": ["get_document"]}})
                return

            self._send_json(404, {"exc_type": "DoesNotExistError"})

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_PUT(self) -> None:
        self._handle("PUT")

    def do_DELETE(self) -> None:
        self._handle("DELETE")


@contextmanager
def run_frappe_emulator(state: FrappeEmulatorState) -> Iterator[str]:
    """Start a local loopback Frappe HTTP emulator and return its base URL."""
    server = _FrappeServer(state)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)


@dataclass
class GoogleCalendarRecord:
    """In-memory Google Calendar container with ACLs and events."""

    calendar_id: str
    summary: str
    timezone: str
    data_owner: str
    acls: dict[str, dict[str, object]] = field(default_factory=dict)
    events: dict[str, dict[str, object]] = field(default_factory=dict)


@dataclass
class GoogleEmulatorState:
    """In-memory stateful Google OAuth 2.0 + Calendar v3 + Group ACL emulator enforcing real provider semantics."""

    refresh_tokens: dict[str, dict[str, object]] = field(default_factory=dict)
    access_tokens: dict[str, dict[str, object]] = field(default_factory=dict)
    auth_codes: dict[str, dict[str, object]] = field(default_factory=dict)
    calendars: dict[str, GoogleCalendarRecord] = field(default_factory=dict)
    calendar_lists: dict[str, set[str]] = field(default_factory=dict)  # user_email -> set[calendar_id]
    group_members: dict[str, set[str]] = field(default_factory=dict)  # group_email -> set[user_email]
    rotate_refresh_on_next: dict[str, str] = field(default_factory=dict)
    outage_calendars: set[str] = field(default_factory=set)
    quota_403_once: set[str] = field(default_factory=set)
    ambiguous_insert_once: set[str] = field(default_factory=set)
    bump_etag_before_put: set[str] = field(default_factory=set)
    revocation_400_tokens: set[str] = field(default_factory=set)
    omit_next_sync_token: bool = False
    duplicate_event_id_on_list: bool = False
    fail_acl_insert_on_scope: set[str] = field(default_factory=set)
    oauth_token_redirect_once: bool = False
    oauth_refresh_server_error: bool = False
    oauth_calls: int = 0
    conflict_412_count: int = 0
    event_page_size: int = 50
    acl_page_size: int = 50
    inject_empty_intermediate_page: bool = False
    etag_counter: int = 1
    created_cal_counter: int = 1
    token_counter: int = 1
    lock: threading.Lock = field(default_factory=threading.Lock)

    def next_etag(self) -> str:
        val = f'"etag-{self.etag_counter}"'
        self.etag_counter += 1
        return val

    def register_grant(
        self,
        *,
        refresh_token: str,
        client_id: str,
        client_secret: str,
        account_email: str,
        account_subject: str,
        scopes: tuple[str, ...],
        project_id: str = "publisher-project",
    ) -> None:
        self.refresh_tokens[refresh_token] = {
            "client_id": client_id,
            "client_secret": client_secret,
            "account_email": account_email.lower(),
            "account_subject": account_subject,
            "scopes": list(scopes),
            "project_id": project_id,
            "revoked": False,
        }

    def issue_member_token(
        self,
        *,
        token: str,
        email: str,
        scopes: tuple[str, ...] = (
            "https://www.googleapis.com/auth/calendar.calendarlist",
            "https://www.googleapis.com/auth/calendar.events.readonly",
        ),
    ) -> None:
        self.access_tokens[token] = {
            "account_email": email.lower(),
            "account_subject": f"sub-{email.lower()}",
            "scopes": list(scopes),
            "project_id": "member-client",
        }

    def effective_role(self, calendar_id: str, user_email: str) -> str | None:
        cal = self.calendars.get(calendar_id)
        if cal is None:
            return None
        email = user_email.lower()
        rank = {"none": 0, "freeBusyReader": 1, "reader": 2, "writer": 3, "owner": 4}
        best = "none"
        for rule in cal.acls.values():
            role = str(rule.get("role") or "none")
            scope = rule.get("scope")
            if not isinstance(scope, Mapping):
                continue
            stype = str(scope.get("type") or "")
            sval = str(scope.get("value") or "").lower()
            matched = (
                (stype == "user" and sval == email)
                or (stype == "group" and email in self.group_members.get(sval, set()))
                or stype == "default"
            )
            if matched and rank.get(role, 0) > rank[best]:
                best = role
        return None if best == "none" else best


class _GoogleServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, state: GoogleEmulatorState) -> None:
        self.state = state
        super().__init__(("127.0.0.1", 0), _GoogleRequestHandler)


def _as_str_list(raw: object) -> list[str]:
    if isinstance(raw, (list, tuple)):
        return [str(item) for item in raw]
    return []


def _scopes_set(caller: Mapping[str, object]) -> set[str]:
    return set(_as_str_list(caller.get("scopes")))


def _can_write_events(caller: Mapping[str, object], cal: GoogleCalendarRecord) -> bool:
    scopes = _scopes_set(caller)
    if "https://www.googleapis.com/auth/calendar" in scopes:
        return True
    if "https://www.googleapis.com/auth/calendar.events" in scopes:
        return True
    if "https://www.googleapis.com/auth/calendar.events.owned" in scopes:
        return cal.data_owner == str(caller["account_email"]).lower()
    return False


def _can_read_events(caller: Mapping[str, object], cal: GoogleCalendarRecord) -> bool:
    scopes = _scopes_set(caller)
    allowed = {
        "https://www.googleapis.com/auth/calendar",
        "https://www.googleapis.com/auth/calendar.readonly",
        "https://www.googleapis.com/auth/calendar.events",
        "https://www.googleapis.com/auth/calendar.events.readonly",
    }
    if scopes & allowed:
        return True
    if "https://www.googleapis.com/auth/calendar.events.owned" in scopes:
        return cal.data_owner == str(caller["account_email"]).lower()
    return False


def _project_event_for_caller(
    ev: Mapping[str, object],
    *,
    role: str,
    fields_param: str | None,
) -> dict[str, object]:
    """Enforce Google event visibility masking for readers and honor partial-response fields."""
    if role == "reader" and str(ev.get("visibility") or "default") == "private":
        projected: dict[str, object] = {
            "id": ev.get("id", ""),
            "etag": ev.get("etag", ""),
            "status": ev.get("status", "confirmed"),
            "summary": "Busy",
            "description": "",
            "start": ev.get("start"),
            "end": ev.get("end"),
            "visibility": "private",
            "attendees": [],
            "reminders": {"useDefault": False, "overrides": []},
        }
    else:
        projected = dict(ev)

    if fields_param:
        match = _FIELDS_ITEMS_RE.search(fields_param)
        if match:
            requested = [f.strip() for f in match.group(1).split(",") if f.strip()]
            return {k: projected[k] for k in requested if k in projected}
    return projected


class _GoogleRequestHandler(BaseHTTPRequestHandler):
    server: _GoogleServer

    def log_message(self, format: str, *args: object) -> None:
        _ = (format, args)

    def _send_json(self, status: int, body: Mapping[str, object]) -> None:
        raw = json.dumps(dict(body)).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _read_body(self) -> bytes:
        length = int(self.headers.get("Content-Length", "0") or "0")
        return self.rfile.read(length) if length > 0 else b""

    def _authenticate(self) -> dict[str, object] | None:
        auth = self.headers.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return None
        token = auth.removeprefix("Bearer ").strip()
        meta = self.server.state.access_tokens.get(token)
        if meta is None or meta.get("revoked"):
            return None
        return meta

    def do_POST(self) -> None:
        state = self.server.state
        parsed = urlsplit(self.path)
        body_bytes = self._read_body()
        with state.lock:
            if parsed.path == "/oauth2/token":
                state.oauth_calls += 1
                if state.oauth_token_redirect_once:
                    state.oauth_token_redirect_once = False
                    self.send_response(302)
                    self.send_header("Location", "https://evil.invalid/steal")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                form = {k: v[-1] for k, v in parse_qs(body_bytes.decode("utf-8")).items()}
                grant_type = form.get("grant_type")
                if grant_type == "authorization_code":
                    code_entry = state.auth_codes.pop(form.get("code", ""), None)
                    if code_entry is None:
                        self._send_json(400, {"error": "invalid_grant"})
                        return
                    verifier = form.get("code_verifier", "")
                    digest = hashlib.sha256(verifier.encode("ascii")).digest()
                    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
                    if challenge != code_entry["code_challenge"]:
                        self._send_json(400, {"error": "invalid_grant"})
                        return
                    if form.get("client_id") != code_entry["client_id"]:
                        self._send_json(400, {"error": "invalid_client"})
                        return
                    access = f"ya29.access-{state.token_counter}"
                    refresh = f"1//refresh-{state.token_counter}"
                    state.token_counter += 1
                    code_scopes = _as_str_list(code_entry.get("scopes"))
                    state.register_grant(
                        refresh_token=refresh,
                        client_id=str(code_entry["client_id"]),
                        client_secret=str(form.get("client_secret", "")),
                        account_email=str(code_entry["account_email"]),
                        account_subject=str(code_entry["account_subject"]),
                        scopes=tuple(code_scopes),
                        project_id=str(code_entry.get("project_id", "publisher-project")),
                    )
                    state.access_tokens[access] = {
                        "account_email": str(code_entry["account_email"]).lower(),
                        "account_subject": str(code_entry["account_subject"]),
                        "scopes": code_scopes,
                        "project_id": str(code_entry.get("project_id", "publisher-project")),
                        "refresh_token": refresh,
                    }
                    self._send_json(
                        200,
                        {
                            "access_token": access,
                            "refresh_token": refresh,
                            "expires_in": 3600,
                            "scope": " ".join(code_scopes),
                            "token_type": "Bearer",
                        },
                    )
                    return

                if grant_type == "refresh_token":
                    if state.oauth_refresh_server_error:
                        self._send_json(500, {"error": "server_error", "error_description": "backend unavailable"})
                        return
                    rt = form.get("refresh_token", "")
                    grant = state.refresh_tokens.get(rt)
                    if (
                        grant is None
                        or grant.get("revoked")
                        or grant.get("client_id") != form.get("client_id")
                        or grant.get("client_secret") != form.get("client_secret")
                    ):
                        self._send_json(400, {"error": "invalid_grant"})
                        return
                    access = f"ya29.access-{state.token_counter}"
                    state.token_counter += 1
                    resp_payload: dict[str, object] = {
                        "access_token": access,
                        "expires_in": 3600,
                        "token_type": "Bearer",
                    }
                    active_rt = rt
                    rotated = state.rotate_refresh_on_next.pop(rt, None)
                    if rotated is not None:
                        new_grant = dict(grant)
                        state.refresh_tokens[rotated] = new_grant
                        grant["revoked"] = True
                        resp_payload["refresh_token"] = rotated
                        active_rt = rotated
                    state.access_tokens[access] = {
                        "account_email": grant["account_email"],
                        "account_subject": grant["account_subject"],
                        "scopes": _as_str_list(grant.get("scopes")),
                        "project_id": grant["project_id"],
                        "refresh_token": active_rt,
                    }
                    self._send_json(200, resp_payload)
                    return
                self._send_json(400, {"error": "unsupported_grant_type"})
                return

            if parsed.path == "/oauth2/revoke":
                form = {k: v[-1] for k, v in parse_qs(body_bytes.decode("utf-8")).items()}
                tok = form.get("token", "")
                if tok in state.revocation_400_tokens:
                    self._send_json(400, {"error": "invalid_token"})
                    return
                grant = state.refresh_tokens.get(tok)
                if grant is not None:
                    proj = grant["project_id"]
                    for g in state.refresh_tokens.values():
                        if g["project_id"] == proj and g["account_email"] == grant["account_email"]:
                            g["revoked"] = True
                    for a in state.access_tokens.values():
                        if a.get("project_id") == proj and a["account_email"] == grant["account_email"]:
                            a["revoked"] = True
                self._send_json(200, {"revoked": True})
                return

            caller = self._authenticate()
            if caller is None:
                self._send_json(401, {"error": "unauthorized"})
                return
            caller_email = str(caller["account_email"])
            caller_scopes = _scopes_set(caller)
            payload: dict[str, object] = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}

            if parsed.path == "/calendar/v3/calendars":
                if "https://www.googleapis.com/auth/calendar" not in caller_scopes:
                    self._send_json(403, {"error": "insufficient_scope"})
                    return
                cal_id = f"cal-{state.created_cal_counter}@group.calendar.google.com"
                state.created_cal_counter += 1
                rec = GoogleCalendarRecord(
                    calendar_id=cal_id,
                    summary=str(payload.get("summary") or "Company Calendar"),
                    timezone=str(payload.get("timeZone") or "UTC"),
                    data_owner=caller_email,
                    acls={
                        f"user:{caller_email}": {
                            "id": f"user:{caller_email}",
                            "role": "owner",
                            "scope": {"type": "user", "value": caller_email},
                        }
                    },
                )
                state.calendars[cal_id] = rec
                state.calendar_lists.setdefault(caller_email, set()).add(cal_id)
                self._send_json(
                    201,
                    {
                        "id": rec.calendar_id,
                        "summary": rec.summary,
                        "timeZone": rec.timezone,
                        "dataOwner": rec.data_owner,
                    },
                )
                return

            if parsed.path == "/calendar/v3/users/me/calendarList":
                allowed_sub_scopes = {
                    "https://www.googleapis.com/auth/calendar",
                    "https://www.googleapis.com/auth/calendar.calendarlist",
                }
                if not (caller_scopes & allowed_sub_scopes):
                    self._send_json(403, {"error": "insufficient_scope"})
                    return
                cal_id = str(payload.get("id") or "")
                role = state.effective_role(cal_id, caller_email)
                if role is None:
                    self._send_json(403, {"error": "forbidden"})
                    return
                state.calendar_lists.setdefault(caller_email, set()).add(cal_id)
                cal = state.calendars[cal_id]
                self._send_json(
                    200,
                    {
                        "id": cal.calendar_id,
                        "summary": cal.summary,
                        "timeZone": cal.timezone,
                        "dataOwner": cal.data_owner,
                        "accessRole": role,
                    },
                )
                return

            parts = [unquote(p) for p in parsed.path.removeprefix("/calendar/v3/").split("/") if p]
            if len(parts) == 3 and parts[0] == "calendars" and parts[2] == "acl":
                if "https://www.googleapis.com/auth/calendar" not in caller_scopes:
                    self._send_json(403, {"error": "insufficient_scope"})
                    return
                cal_id = parts[1]
                acl_cal = state.calendars.get(cal_id)
                if acl_cal is None:
                    self._send_json(404, {"error": "not_found"})
                    return
                if state.effective_role(cal_id, caller_email) != "owner":
                    self._send_json(403, {"error": "forbidden"})
                    return
                scope = payload.get("scope")
                if not isinstance(scope, Mapping):
                    self._send_json(400, {"error": "bad_scope"})
                    return
                rule_id = f"{scope['type']}:{str(scope['value']).lower()}"
                if rule_id in state.fail_acl_insert_on_scope:
                    state.fail_acl_insert_on_scope.remove(rule_id)
                    self._send_json(503, {"error": "backend_error"})
                    return
                entry: dict[str, object] = {
                    "id": rule_id,
                    "role": str(payload.get("role") or "reader"),
                    "scope": {"type": str(scope["type"]), "value": str(scope["value"]).lower()},
                }
                acl_cal.acls[rule_id] = entry
                self._send_json(201, entry)
                return

            if len(parts) == 3 and parts[0] == "calendars" and parts[2] == "events":
                cal_id = parts[1]
                if cal_id in state.outage_calendars:
                    self._send_json(503, {"error": "service_unavailable"})
                    return
                if cal_id in state.quota_403_once:
                    state.quota_403_once.remove(cal_id)
                    self._send_json(403, {"error": {"errors": [{"reason": "userRateLimitExceeded"}]}})
                    return
                ev_cal = state.calendars.get(cal_id)
                if ev_cal is None:
                    self._send_json(404, {"error": "not_found"})
                    return
                role = state.effective_role(cal_id, caller_email)
                if role not in {"writer", "owner"} or not _can_write_events(caller, ev_cal):
                    self._send_json(403, {"error": "forbidden"})
                    return
                event_id = str(payload.get("id") or f"gen{state.etag_counter}")
                if event_id in ev_cal.events:
                    self._send_json(409, {"error": "duplicate_id"})
                    return
                stored = dict(payload)
                if stored.get("conferenceData") is None:
                    stored.pop("conferenceData", None)
                stored["id"] = event_id
                stored["status"] = "confirmed"
                stored["etag"] = state.next_etag()
                ev_cal.events[event_id] = stored
                if event_id in state.ambiguous_insert_once:
                    state.ambiguous_insert_once.remove(event_id)
                    self._send_json(502, {"error": "ambiguous_gateway_timeout"})
                    return
                self._send_json(201, stored)
                return

            self._send_json(404, {"error": "unknown_path"})

    def do_GET(self) -> None:
        state = self.server.state
        parsed = urlsplit(self.path)
        query = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        with state.lock:
            caller = self._authenticate()
            if caller is None:
                self._send_json(401, {"error": "unauthorized"})
                return
            caller_email = str(caller["account_email"])
            caller_scopes = _scopes_set(caller)

            if parsed.path == "/oauth2/userinfo":
                if not {"openid", "email"}.issubset(caller_scopes):
                    self._send_json(403, {"error": "insufficient_identity_scope"})
                    return
                self._send_json(
                    200,
                    {
                        "email": caller_email,
                        "sub": caller["account_subject"],
                        "email_verified": True,
                    },
                )
                return

            if parsed.path == "/calendar/v3/users/me/calendarList":
                items: list[dict[str, object]] = []
                for cal_id in sorted(state.calendar_lists.get(caller_email, set())):
                    cal = state.calendars.get(cal_id)
                    role = state.effective_role(cal_id, caller_email)
                    if cal is not None and role is not None:
                        items.append(
                            {
                                "id": cal.calendar_id,
                                "summary": cal.summary,
                                "timeZone": cal.timezone,
                                "dataOwner": cal.data_owner,
                                "accessRole": role,
                            }
                        )
                self._send_json(200, {"items": items})
                return

            parts = [unquote(p) for p in parsed.path.removeprefix("/calendar/v3/").split("/") if p]
            if len(parts) == 2 and parts[0] == "calendars":
                cal_id = parts[1]
                if cal_id in state.outage_calendars:
                    self._send_json(503, {"error": "service_unavailable"})
                    return
                cal = state.calendars.get(cal_id)
                if cal is None:
                    self._send_json(404, {"error": "not_found"})
                    return
                if state.effective_role(cal_id, caller_email) is None:
                    self._send_json(403, {"error": "forbidden"})
                    return
                self._send_json(
                    200,
                    {
                        "id": cal.calendar_id,
                        "summary": cal.summary,
                        "timeZone": cal.timezone,
                        "dataOwner": cal.data_owner,
                    },
                )
                return

            if len(parts) == 3 and parts[0] == "calendars" and parts[2] == "acl":
                cal_id = parts[1]
                if cal_id in state.outage_calendars:
                    self._send_json(503, {"error": "service_unavailable"})
                    return
                cal = state.calendars.get(cal_id)
                if cal is None:
                    self._send_json(404, {"error": "not_found"})
                    return
                acl_scopes = {
                    "https://www.googleapis.com/auth/calendar",
                    "https://www.googleapis.com/auth/calendar.acls.readonly",
                    "https://www.googleapis.com/auth/calendar.acls",
                }
                role = state.effective_role(cal_id, caller_email)
                if role not in {"writer", "owner"} or not (caller_scopes & acl_scopes):
                    self._send_json(403, {"error": "forbidden"})
                    return
                all_acls = [cal.acls[k] for k in sorted(cal.acls)]
                offset = int(query.get("pageToken", "0"))
                page = all_acls[offset : offset + state.acl_page_size]
                body: dict[str, object] = {"items": page}
                if offset + state.acl_page_size < len(all_acls):
                    body["nextPageToken"] = str(offset + state.acl_page_size)
                elif not state.omit_next_sync_token:
                    body["nextSyncToken"] = f"acl-sync-{len(all_acls)}"
                self._send_json(200, body)
                return

            if len(parts) == 3 and parts[0] == "calendars" and parts[2] == "events":
                cal_id = parts[1]
                if cal_id in state.outage_calendars:
                    self._send_json(503, {"error": "service_unavailable"})
                    return
                cal = state.calendars.get(cal_id)
                if cal is None:
                    self._send_json(404, {"error": "not_found"})
                    return
                role = state.effective_role(cal_id, caller_email)
                if role is None or not _can_read_events(caller, cal):
                    self._send_json(403, {"error": "forbidden"})
                    return
                show_deleted = query.get("showDeleted", "false").lower() == "true"
                fields_param = query.get("fields")
                all_events = [
                    _project_event_for_caller(cal.events[k], role=role, fields_param=fields_param)
                    for k in sorted(cal.events)
                    if show_deleted or cal.events[k].get("status") != "cancelled"
                ]
                token_str = query.get("pageToken", "0")
                if state.inject_empty_intermediate_page and token_str == "0" and all_events:
                    self._send_json(200, {"items": [], "nextPageToken": "empty-done"})
                    return
                offset = 0 if token_str == "empty-done" else int(token_str)
                page = all_events[offset : offset + state.event_page_size]
                if state.duplicate_event_id_on_list and page:
                    page = [*page, dict(page[0])]
                body = {"items": page}
                if query.get("timeZone"):
                    body["timeZone"] = query["timeZone"]
                if offset + state.event_page_size < len(all_events):
                    body["nextPageToken"] = str(offset + state.event_page_size)
                elif not state.omit_next_sync_token:
                    body["nextSyncToken"] = f"ev-sync-{len(all_events)}"
                self._send_json(200, body)
                return

            if len(parts) == 4 and parts[0] == "calendars" and parts[2] == "events":
                cal_id, event_id = parts[1], parts[3]
                cal = state.calendars.get(cal_id)
                if cal is None or event_id not in cal.events:
                    self._send_json(404, {"error": "not_found"})
                    return
                role = state.effective_role(cal_id, caller_email)
                if role is None or not _can_read_events(caller, cal):
                    self._send_json(403, {"error": "forbidden"})
                    return
                self._send_json(200, _project_event_for_caller(cal.events[event_id], role=role, fields_param=None))
                return

            self._send_json(404, {"error": "unknown_path"})

    def do_PUT(self) -> None:
        state = self.server.state
        parsed = urlsplit(self.path)
        query = {k: v[-1] for k, v in parse_qs(parsed.query).items()}
        body_bytes = self._read_body()
        with state.lock:
            caller = self._authenticate()
            if caller is None:
                self._send_json(401, {"error": "unauthorized"})
                return
            caller_email = str(caller["account_email"])
            parts = [unquote(p) for p in parsed.path.removeprefix("/calendar/v3/").split("/") if p]
            if len(parts) == 4 and parts[0] == "calendars" and parts[2] == "events":
                cal_id, event_id = parts[1], parts[3]
                cal = state.calendars.get(cal_id)
                if cal is None or event_id not in cal.events:
                    self._send_json(404, {"error": "not_found"})
                    return
                if state.effective_role(cal_id, caller_email) not in {"writer", "owner"} or not _can_write_events(
                    caller, cal
                ):
                    self._send_json(403, {"error": "forbidden"})
                    return
                if event_id in state.bump_etag_before_put:
                    state.bump_etag_before_put.remove(event_id)
                    cal.events[event_id]["etag"] = state.next_etag()
                if_match = self.headers.get("If-Match")
                if if_match and if_match != cal.events[event_id].get("etag"):
                    state.conflict_412_count += 1
                    self._send_json(412, {"error": "precondition_failed"})
                    return
                prior = cal.events[event_id]
                payload: dict[str, object] = json.loads(body_bytes.decode("utf-8"))
                stored = dict(payload)
                # Mirror Google Calendar API v3 flag semantics for attachments & conferenceData!
                if query.get("supportsAttachments", "").lower() != "true" and "attachments" in prior:
                    stored["attachments"] = prior["attachments"]
                if query.get("conferenceDataVersion") != "1" and "conferenceData" in prior:
                    stored["conferenceData"] = prior["conferenceData"]
                elif stored.get("conferenceData") is None:
                    stored.pop("conferenceData", None)
                stored["id"] = event_id
                stored["status"] = "confirmed"
                stored["etag"] = state.next_etag()
                cal.events[event_id] = stored
                self._send_json(200, stored)
                return
            self._send_json(404, {"error": "unknown_path"})

    def do_DELETE(self) -> None:
        state = self.server.state
        parsed = urlsplit(self.path)
        with state.lock:
            caller = self._authenticate()
            if caller is None:
                self._send_json(401, {"error": "unauthorized"})
                return
            caller_email = str(caller["account_email"])
            caller_scopes = _scopes_set(caller)
            parts = [unquote(p) for p in parsed.path.removeprefix("/calendar/v3/").split("/") if p]
            if len(parts) == 4 and parts[0] == "calendars" and parts[2] == "acl":
                if "https://www.googleapis.com/auth/calendar" not in caller_scopes:
                    self._send_json(403, {"error": "insufficient_scope"})
                    return
                cal_id, rule_id = parts[1], parts[3]
                cal = state.calendars.get(cal_id)
                if cal is None:
                    self._send_json(404, {"error": "not_found"})
                    return
                if state.effective_role(cal_id, caller_email) != "owner":
                    self._send_json(403, {"error": "forbidden"})
                    return
                cal.acls.pop(rule_id, None)
                self._send_json(204, {})
                return

            if len(parts) == 4 and parts[0] == "calendars" and parts[2] == "events":
                cal_id, event_id = parts[1], parts[3]
                cal = state.calendars.get(cal_id)
                if cal is None or event_id not in cal.events:
                    self._send_json(404, {"error": "not_found"})
                    return
                if state.effective_role(cal_id, caller_email) not in {"writer", "owner"} or not _can_write_events(
                    caller, cal
                ):
                    self._send_json(403, {"error": "forbidden"})
                    return
                if_match = self.headers.get("If-Match")
                if if_match and if_match != cal.events[event_id].get("etag"):
                    state.conflict_412_count += 1
                    self._send_json(412, {"error": "precondition_failed"})
                    return
                tombstone = dict(cal.events[event_id])
                tombstone["status"] = "cancelled"
                tombstone["etag"] = state.next_etag()
                cal.events[event_id] = tombstone
                self._send_json(204, {})
                return
            self._send_json(404, {"error": "unknown_path"})


@contextmanager
def run_google_emulator(state: GoogleEmulatorState) -> Iterator[str]:
    """Start a local loopback Google OAuth + Calendar v3 emulator and return its base URL."""
    server = _GoogleServer(state)
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5.0)
# Trial of the delivery gate; never merged.
