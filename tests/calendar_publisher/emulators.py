"""Stateful local loopback HTTP protocol emulators for Frappe source confinement and Google Calendar v3 + OAuth."""

import base64
import hashlib
import json
import sys
import threading
import types
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit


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


def _install_frappe_shim() -> _FrappeShimModule:
    """Install or return a minimal in-process Frappe shim used to invoke site_blueprint.calendar_source."""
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
        _ = methods

        def _decorator(fn: Any) -> Any:
            return fn

        return _decorator

    mod.throw = _throw
    mod.whitelist = _whitelist
    mod.session = types.SimpleNamespace(user="Guest")
    mod.local = types.SimpleNamespace(site="", request=None)
    mod.conf = {}
    mod.get_roles = lambda _user: []
    mod.get_all = lambda *_args, **_kwargs: []
    sys.modules["frappe"] = mod
    return mod


@dataclass
class FrappeEmulatorState:
    """In-memory synthetic ERPNext tenant state driving the real site_blueprint.calendar_source module."""

    site_fqdn: str
    users: dict[str, tuple[str, set[str]]] = field(default_factory=dict)  # token -> (user_email, roles)
    bindings: dict[str, dict[str, str]] = field(default_factory=dict)
    employees: list[dict[str, object]] = field(default_factory=list)
    leave_applications: list[dict[str, object]] = field(default_factory=list)
    events: list[dict[str, object]] = field(default_factory=list)
    timesheets: list[dict[str, object]] = field(default_factory=list)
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
        form: dict[str, str] = {}
        if body_bytes and "application/x-www-form-urlencoded" in self.headers.get("Content-Type", ""):
            form = {k: v[-1] for k, v in parse_qs(body_bytes.decode("utf-8")).items()}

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
            # Local import ensures the Frappe shim is registered before site_blueprint.calendar_source loads.
            from apps.site_blueprint.site_blueprint import (  # noqa: PLC0415 — loaded after Frappe shim registration
                calendar_source,
            )

            def _get_all(
                doctype: str,
                *,
                filters: Mapping[str, object] | None = None,
                fields: list[str] | None = None,
                order_by: str | None = None,
                limit_page_length: int = 0,
            ) -> list[dict[str, object]]:
                _ = (order_by, limit_page_length)
                if doctype == "Leave Application":
                    rows = list(state.leave_applications)
                elif doctype == "Employee":
                    rows = list(state.employees)
                else:
                    rows = []
                matched: list[dict[str, object]] = []
                for row in rows:
                    ok = True
                    for fk, fv in (filters or {}).items():
                        if isinstance(fv, list) and len(fv) == 2 and fv[0] == "in":
                            if row.get(fk) not in fv[1]:
                                ok = False
                                break
                        elif row.get(fk) != fv:
                            ok = False
                            break
                    if ok:
                        if fields is not None:
                            matched.append({f: row.get(f) for f in fields})
                        else:
                            matched.append(dict(row))
                return matched

            frappe_mod.session = types.SimpleNamespace(user=user_email)
            frappe_mod.local = types.SimpleNamespace(
                site=state.site_fqdn,
                request=types.SimpleNamespace(method=method, path=parsed.path, args=query, form=form),
            )
            frappe_mod.conf = {
                "host_name": f"https://{state.site_fqdn}",
                "calendar_publisher_bindings": state.bindings,
            }
            frappe_mod.get_roles = lambda _u: sorted(user_roles)
            frappe_mod.get_all = _get_all

            if state.allow_overprivileged_generic_leave and parsed.path == "/api/resource/Leave%20Application":
                self._send_json(200, {"data": list(state.leave_applications)})
                return

            try:
                calendar_source.restrict_calendar_publisher_request()
            except _FakeFrappePermissionError as exc:
                self._send_json(403, {"exc_type": "PermissionError", "message": str(exc)})
                return

            if parsed.path == calendar_source.PROJECTION_PATH and method == "GET":
                state.page_calls += 1
                if state.mutate_on_second_page is not None and state.page_calls == 2:
                    state.leave_applications.append(state.mutate_on_second_page)
                    state.mutate_on_second_page = None
                try:
                    result = calendar_source.list_approved_absences(
                        company=query.get("company"),
                        after_name=query.get("after_name"),
                        page_size=query.get("page_size"),
                        expected_generation=query.get("expected_generation"),
                    )
                except _FakeFrappePermissionError as exc:
                    self._send_json(403, {"exc_type": "PermissionError", "message": str(exc)})
                    return
                except _FakeFrappeValidationError as exc:
                    status = 409 if "generation_mismatch" in str(exc) else 417
                    self._send_json(status, {"exc_type": "ValidationError", "message": str(exc)})
                    return
                if state.truncate_first_page:
                    truncated = dict(result)
                    truncated["items"] = []
                    truncated["has_more"] = False
                    self._send_json(200, {"message": truncated})
                    return
                self._send_json(200, {"message": result})
                return

            self._send_json(403, {"exc_type": "PermissionError"})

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
    """In-memory stateful Google OAuth 2.0 + Calendar v3 + Group ACL emulator."""

    refresh_tokens: dict[str, dict[str, object]] = field(default_factory=dict)  # refresh -> meta
    access_tokens: dict[str, dict[str, object]] = field(default_factory=dict)  # access -> meta
    auth_codes: dict[str, dict[str, object]] = field(default_factory=dict)
    mcp_tokens: dict[str, dict[str, object]] = field(default_factory=dict)
    calendars: dict[str, GoogleCalendarRecord] = field(default_factory=dict)
    calendar_lists: dict[str, set[str]] = field(default_factory=dict)  # user_email -> set[calendar_id]
    group_members: dict[str, set[str]] = field(default_factory=dict)  # group_email -> set[user_email]
    rotate_refresh_on_next: dict[str, str] = field(default_factory=dict)
    outage_calendars: set[str] = field(default_factory=set)
    ambiguous_insert_once: set[str] = field(default_factory=set)  # event_id -> commit then drop response once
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

    def issue_member_token(self, *, token: str, email: str) -> None:
        self.access_tokens[token] = {
            "account_email": email.lower(),
            "account_subject": f"sub-{email.lower()}",
            "scopes": ["https://www.googleapis.com/auth/calendar.readonly"],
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
            payload: dict[str, object] = json.loads(body_bytes.decode("utf-8")) if body_bytes else {}

            if parsed.path == "/calendar/v3/calendars":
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
                ev_cal = state.calendars.get(cal_id)
                if ev_cal is None:
                    self._send_json(404, {"error": "not_found"})
                    return
                role = state.effective_role(cal_id, caller_email)
                if role not in {"writer", "owner"}:
                    self._send_json(403, {"error": "forbidden"})
                    return
                event_id = str(payload.get("id") or f"gen{state.etag_counter}")
                if event_id in ev_cal.events:
                    self._send_json(409, {"error": "duplicate_id"})
                    return
                stored = dict(payload)
                stored["id"] = event_id
                stored["status"] = "confirmed"
                stored["etag"] = state.next_etag()
                ev_cal.events[event_id] = stored
                if event_id in state.ambiguous_insert_once:
                    state.ambiguous_insert_once.remove(event_id)
                    # Simulate ambiguous timeout/502 AFTER the write succeeded on Google's side.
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

            if parsed.path == "/oauth2/userinfo":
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
                role = state.effective_role(cal_id, caller_email)
                if role not in {"writer", "owner"}:
                    self._send_json(403, {"error": "forbidden"})
                    return
                all_acls = [cal.acls[k] for k in sorted(cal.acls)]
                offset = int(query.get("pageToken", "0"))
                page = all_acls[offset : offset + state.acl_page_size]
                body: dict[str, object] = {"items": page}
                if offset + state.acl_page_size < len(all_acls):
                    body["nextPageToken"] = str(offset + state.acl_page_size)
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
                if state.effective_role(cal_id, caller_email) is None:
                    self._send_json(403, {"error": "forbidden"})
                    return
                show_deleted = query.get("showDeleted", "false").lower() == "true"
                all_events = [
                    cal.events[k]
                    for k in sorted(cal.events)
                    if show_deleted or cal.events[k].get("status") != "cancelled"
                ]
                token_str = query.get("pageToken", "0")
                if state.inject_empty_intermediate_page and token_str == "0" and all_events:
                    self._send_json(200, {"items": [], "nextPageToken": "empty-done"})
                    return
                offset = 0 if token_str == "empty-done" else int(token_str)
                page = all_events[offset : offset + state.event_page_size]
                body = {"items": page}
                if offset + state.event_page_size < len(all_events):
                    body["nextPageToken"] = str(offset + state.event_page_size)
                self._send_json(200, body)
                return

            if len(parts) == 4 and parts[0] == "calendars" and parts[2] == "events":
                cal_id, event_id = parts[1], parts[3]
                cal = state.calendars.get(cal_id)
                if cal is None or event_id not in cal.events:
                    self._send_json(404, {"error": "not_found"})
                    return
                if state.effective_role(cal_id, caller_email) is None:
                    self._send_json(403, {"error": "forbidden"})
                    return
                self._send_json(200, cal.events[event_id])
                return

            self._send_json(404, {"error": "unknown_path"})

    def do_PUT(self) -> None:
        state = self.server.state
        parsed = urlsplit(self.path)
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
                if state.effective_role(cal_id, caller_email) not in {"writer", "owner"}:
                    self._send_json(403, {"error": "forbidden"})
                    return
                if_match = self.headers.get("If-Match")
                if if_match and if_match != cal.events[event_id].get("etag"):
                    self._send_json(412, {"error": "precondition_failed"})
                    return
                payload: dict[str, object] = json.loads(body_bytes.decode("utf-8"))
                stored = dict(payload)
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
            parts = [unquote(p) for p in parsed.path.removeprefix("/calendar/v3/").split("/") if p]
            if len(parts) == 4 and parts[0] == "calendars" and parts[2] == "acl":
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
                if state.effective_role(cal_id, caller_email) not in {"writer", "owner"}:
                    self._send_json(403, {"error": "forbidden"})
                    return
                if_match = self.headers.get("If-Match")
                if if_match and if_match != cal.events[event_id].get("etag"):
                    self._send_json(412, {"error": "precondition_failed"})
                    return
                # Leave a real deleted tombstone matching Google Calendar v3 semantics.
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
