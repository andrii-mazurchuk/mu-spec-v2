"""The Ship check's GitHub stand-in, shipcheck.standin: a scripted TLS server for GitHub's fixed host.

Acceptance and test only; never imported by mu_spec. Each unit under check reaches it through name
resolution wrapped from outside (shipcheck.launch), trusting CERT_FIXTURE for GITHUB_HOST. Its
answers depend only on the Script it was reset to and the requests it has received. Every request is
recorded on arrival; the scripted faults count indexed requests, every request but IDENTITY_REQUEST,
numbered from 1 since reset; the login may be held and delayed on its own connection while others are
answered. A digest of the state it holds equals its script's right after reset.
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os.path
import socket
import socketserver
import ssl
import tempfile
import threading
import time
import urllib.parse
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from mu_spec.github import API_ROOT
from startcheck.runner import REACH_HOST

GITHUB_HOST = urllib.parse.urlsplit(API_ROOT).hostname  # the fixed host both units call
IDENTITY_REQUEST = ("GET", "/user")  # the login request: never indexed, answered from Script.user alone
FIXTURE_COMMAND = ("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
                   "-subj", "/CN=api.github.com", "-addext", "subjectAltName=DNS:api.github.com",
                   "-keyout", "<KEY_FIXTURE>", "-out", "<CERT_FIXTURE>")  # how the fixture pair is made, once, by a person
DIGEST_FIELDS = ("issues", "links", "next_number", "next_id", "user", "push")  # what a digest covers

# The fixture pair, made once (self-signed, CN and subjectAltName DNS:api.github.com, 3650 days) and
# held here as text; CERT_FIXTURE and KEY_FIXTURE are the files it is written to for this machine.
_CERT_PEM = """\
-----BEGIN CERTIFICATE-----
MIIDLjCCAhagAwIBAgIULS+6687ywqNvzgYPjVwCGj3mLrIwDQYJKoZIhvcNAQEL
BQAwGTEXMBUGA1UEAwwOYXBpLmdpdGh1Yi5jb20wHhcNMjYxMTMwMDAwMDAwWhcN
MzYxMTI3MDAwMDAwWjAZMRcwFQYDVQQDDA5hcGkuZ2l0aHViLmNvbTCCASIwDQYJ
KoZIhvcNAQEBBQADggEPADCCAQoCggEBAOq3l7D8PEDUryo4XaTU7ZUYNPnvJmOV
+piyi1p/NkocMMAqHbCn26MIS0lPRVr2p8rSO98x5XDLyK317qWatBQE5aS97mo8
DUM6IM4XDsk/wt/jA6h/xrupa5Ljzo6jnanmSMwDDMVRrEqhRlkXBG4h4UrU1a77
4IM84Gw+uvXkFcpvV8PKwfe322izRewXxxyFuRWGKCWfYIDVXt7qXOFK7a8VrLrk
RG3+oA8i3UXceYiYS7ztIDicmY3NrVnBrnVXHsPddOh/taE2GnR3YHq/8gPF7KaQ
5vTNZrZj113Cab6eeZ/Wp5gkxeAqa6ncVAKtfwaPhQb8Vz8yDZuRtM8CAwEAAaNu
MGwwHQYDVR0OBBYEFJl6OD+gUG3qkin1G82C86ORGFQtMB8GA1UdIwQYMBaAFJl6
OD+gUG3qkin1G82C86ORGFQtMA8GA1UdEwEB/wQFMAMBAf8wGQYDVR0RBBIwEIIO
YXBpLmdpdGh1Yi5jb20wDQYJKoZIhvcNAQELBQADggEBAGD0MeEbzFu51FQ0xVEI
nhQrZJOPSqXFp+ZQj3HDYwcfgR6gIVEyd2ze/b2QTVd1bEdypOpP1RpAViqf7R/E
HQrW1O9ZicYST3QQ5GmQHtrVK7USrXLEeqg8E9UNRpnzq+r32HBF8CCYotAvP3UP
yAizblNZTuUqU2nAyknPpW5hO57/n2bo40UyrrF1MiyHAyai/cG+XeSp64An8WsM
hr4oFRU3iQF3WwI20F75GjVDJCYdu6gvBi9OqdnMw06reCzcq6nsBv+8DiyoV0jL
gKK339FpfQHR41LeAaTmidwi+WpFQIfNZoekAkg8ks3+5Q//enLN8oxcJ7F++vYV
ZW8=
-----END CERTIFICATE-----
"""
_KEY_PEM = """\
-----BEGIN RSA PRIVATE KEY-----
MIIEowIBAAKCAQEA6reXsPw8QNSvKjhdpNTtlRg0+e8mY5X6mLKLWn82ShwwwCod
sKfbowhLSU9FWvanytI73zHlcMvIrfXupZq0FATlpL3uajwNQzogzhcOyT/C3+MD
qH/Gu6lrkuPOjqOdqeZIzAMMxVGsSqFGWRcEbiHhStTVrvvggzzgbD669eQVym9X
w8rB97fbaLNF7BfHHIW5FYYoJZ9ggNVe3upc4UrtrxWsuuREbf6gDyLdRdx5iJhL
vO0gOJyZjc2tWcGudVcew9106H+1oTYadHdger/yA8XsppDm9M1mtmPXXcJpvp55
n9anmCTF4CprqdxUAq1/Bo+FBvxXPzINm5G0zwIDAQABAoIBAA2Ro4FQc6ND0wSG
fFNlGSmqBpX++fcpL8gtZNpMdF+rFYkREOT/hIuo6mvzMI07qSOT18Y6ujWKclrW
1tRYBy+zwMWEqAhthE7DSNY2hbJOBKlbaatkskvIVYxeWGNCmNYTlq3El15o2aRO
187wAl+OMdoDnSl1LNt+uh1H2xhlL3hPL7U6NnpicXPmFlCFCKRVX8VM2wIQbpet
8tw4zU3xYGB5KTEYn7E613TAQAAAZ50Yh575QzTw8x+0h3aebE4cZNUMjrF1Jp7u
wo6TGV7woy10vmAzaYrL4CQQgX0hfLdSI6ykXbZLA6mbTtxlZ6PTpEU0WqIZS/qU
jV/Ch4ECgYEA9qZrlqHQU+I9iGinmoCrCOsreBKvYomz2rOQkotHuJvues7rSfEt
S0enOSjYbgFuQ+roTsUE1KaEhGV5APQFx6BMs06OM9LkOaoQNK4De1wkY//fjAHa
TH7keMqIRc6ZtA9LUm2zVrxigR0uPIjGKehF8fWCy2OHBK51hW/1oyECgYEA851e
+QH0mAbpGtlWKY3iapV9eS8ITWhVm6/cnSa/JKYHvU2GZMw0a3zuFOWuEnRJqFaj
pFmk2SNy7/MndS7I5xyHC4vrUCyL8BcJsBRckITz+SzDNRwOXx69K7q2kgjDlyI5
3Bhp4UdH+FIT5F8wG+ASlidlTDwUvL+jn8x6Se8CgYBB1s6lWPBZU+0E+pqyvWHq
cYwa8zHp5cQivwf6dj9g4g7YrV9VT5G9pJTYxzRuuOcMLipwzFqrwP9isAuK25in
XvzaaD/BSawuUF0fEsxPI5t7LhQoNV5mSQEH1Vhm+e1BiUub5ziWEJdiy71J32C2
UxBItDaDwD+MWl14jxhMwQKBgDNDl3uw1Ka1NZJnz8DY0Z96K7g3lHitju4/GJ6d
S7XLlm9YhAJsEk/YL0WIe5P4kpNw/+iS0KS81+/0bAY1vSMdFrHwVKk/Zoc0Yd6C
umPTBoAV0lI3wDJ2BnrQRKEAZSBFnIVbQdSdKmDv7K2u9jG3elHMon1jWz3I2gbD
gaxTAoGBALaWgpja+kcFvRAuJCyn/VKXMOleVq8AZnWg5zUWLBvucxBYPuhO6Fjq
rbJoGv6EJYol2MBB/et6i2IjBHGes4Vucw1KyTQzrrHdq0/dBrqSh06SDWTRIAv8
v4++cKknxdH1SBm6WdGGBQlsM0aMQW3GDPpSIDj40OTtS2PPbLos
-----END RSA PRIVATE KEY-----
"""


def _fixture_file(name: str, text: str) -> str:
    """The path of one fixture file, written once per content under the machine's temp folder."""
    data = text.encode("ascii")
    folder = os.path.join(tempfile.gettempdir(), "mu-spec-shipcheck")
    path = os.path.join(folder, f"{hashlib.sha256(data).hexdigest()[:16]}-{name}")
    if not os.path.isfile(path):
        os.makedirs(folder, exist_ok=True)
        part = f"{path}.{os.getpid()}.{threading.get_ident()}.part"
        with open(part, "wb") as f:
            f.write(data)
        os.replace(part, path)
    return path


CERT_FIXTURE: str = _fixture_file("cert.pem", _CERT_PEM)  # PEM certificate, subjectAltName DNS:GITHUB_HOST
KEY_FIXTURE: str = _fixture_file("key.pem", _KEY_PEM)  # its private key

_WAIT_S = 0.05  # how often a silent or held request looks again whether it is still wanted


class StandInError(Exception):
    """An unscripted path, or a request while closed; recorded as a failure, never raised into a unit."""


@dataclass(frozen=True)
class Script:
    issues: tuple[Mapping, ...]  # {number, id, state, state_reason, title, body, labels, pull_request?}
    links: tuple[tuple[int, int], ...]  # (blocked number, blocker id) already held
    next_number: int
    next_id: int
    user: Mapping | None  # GET /user answer body; None answers 401
    push: bool | None  # permissions.push in GET /repos/{o}/{r}; None omits the field
    refuse: Mapping[int, tuple[int, str]]  # indexed request -> (status, message)
    unanswered: frozenset[int]  # indexed requests whose connection is closed with no answer
    hold: int | None  # indexed request held open until release()
    silent: frozenset[int] = frozenset()  # indexed requests read in full and never answered
    user_hold: bool = False  # each IDENTITY_REQUEST held open until release()
    user_delay_s: float = 0.0  # each IDENTITY_REQUEST answered this long after it is read or released


@dataclass(frozen=True)
class Recorded:
    method: str
    path: str
    query: str
    headers: tuple[tuple[str, str], ...]
    body: bytes


def _plain(value: Any) -> Any:
    """Every Mapping a dict with str keys and every tuple or list a list, recursively; scalars kept."""
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_plain(v) for v in value]
    return value


def _digest(values: tuple[Any, ...]) -> str:
    doc = {name: _plain(value) for name, value in zip(DIGEST_FIELDS, values)}
    text = json.dumps(doc, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def script_digest(script: Script) -> str:
    """Digest of the script's DIGEST_FIELDS values."""
    return _digest(tuple(getattr(script, name) for name in DIGEST_FIELDS))


@dataclass
class _State:
    script: Script
    issues: list[dict[str, Any]] = field(default_factory=list)
    links: list[tuple[Any, Any]] = field(default_factory=list)
    next_number: int = 1
    next_id: int = 1
    index: int = 0
    log: list[Recorded] = field(default_factory=list)
    failures: list[StandInError] = field(default_factory=list)
    released: threading.Event = field(default_factory=threading.Event)
    held: bool = False
    user_waiting: list[threading.Event] = field(default_factory=list)  # held IDENTITY_REQUESTs
    user_answered_at: float | None = None


def _fresh(script: Script) -> _State:
    return _State(script, [dict(i) for i in script.issues], [(n, b) for n, b in script.links],
                  script.next_number, script.next_id)


@dataclass(frozen=True)
class _Login:
    """An IDENTITY_REQUEST's answer, and the state whose user_answered_at it sets once written."""

    state: _State
    status: int
    payload: Any


def _label_names(labels: Any) -> list[str]:
    return [label["name"] if isinstance(label, Mapping) else str(label) for label in labels or ()]


def _issue_form(issue: Mapping[str, Any]) -> dict[str, Any]:
    form = {k: v for k, v in issue.items() if k != "labels"}
    form["labels"] = [{"name": name} for name in _label_names(issue.get("labels"))]
    return form


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    standin: StandIn


class _Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def setup(self) -> None:
        self.request = self.server.standin._context.wrap_socket(self.request, server_side=True)
        super().setup()

    def handle(self) -> None:
        try:
            super().handle()
        except (OSError, ssl.SSLError):
            pass

    def log_message(self, format: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        self._serve()

    do_POST = do_PATCH = do_DELETE = do_PUT = do_HEAD = do_GET

    def _serve(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b""
        parts = urllib.parse.urlsplit(self.path)
        recorded = Recorded(self.command, parts.path, parts.query, tuple(self.headers.items()), body)
        standin = self.server.standin
        answer = standin._arrive(recorded)
        if isinstance(answer, _Login):
            self._write(answer.status, answer.payload)
            standin._user_answered(answer.state)
        elif answer == "unanswered":
            self.close_connection = True
            self.connection.shutdown(socket.SHUT_RDWR)
        elif answer == "silent":
            self.close_connection = True
            self.server.standin._linger(self.connection)
        else:
            self._write(*answer)

    def _write(self, status: int, payload: Any) -> None:
        data = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)
        self.wfile.flush()


class StandIn:
    """A TLS listener on REACH_HOST, an ephemeral port, presenting CERT_FIXTURE for GITHUB_HOST."""

    def __init__(self) -> None:
        self._context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._context.load_cert_chain(CERT_FIXTURE, KEY_FIXTURE)
        self._lock = threading.Lock()
        self._closed = threading.Event()
        self._state = _fresh(Script((), (), 1, 1, None, None, {}, frozenset(), None))
        self._server = _Server((REACH_HOST, 0), _Handler)
        self._server.standin = self
        self.port: int = self._server.server_address[1]
        self._thread = threading.Thread(target=self._server.serve_forever, kwargs={"poll_interval": 0.05},
                                        daemon=True)
        self._thread.start()

    def reset(self, script: Script) -> None:
        """Issues, links, the index counter, log and hold back to the script, user_answered_at to None."""
        with self._lock:
            self._free(self._state)
            self._state = _fresh(script)

    def log(self) -> tuple[Recorded, ...]:
        """Every request since reset, in arrival order, IDENTITY_REQUEST included."""
        with self._lock:
            return tuple(self._state.log)

    def held(self) -> bool:
        """Whether the hold request, or a held IDENTITY_REQUEST, is waiting."""
        with self._lock:
            return self._state.held or bool(self._state.user_waiting)

    def release(self) -> None:
        """Frees every held request."""
        with self._lock:
            self._free(self._state)

    def user_answered_at(self) -> float | None:
        """time.monotonic() once the latest IDENTITY_REQUEST since reset was answered; None before."""
        with self._lock:
            return self._state.user_answered_at

    def state_digest(self) -> str:
        """Digest of the DIGEST_FIELDS values the stand-in holds now."""
        with self._lock:
            s = self._state
            values = (s.issues, s.links, s.next_number, s.next_id, s.script.user, s.script.push)
            return _digest(values)

    def close(self) -> None:
        self._closed.set()
        with self._lock:
            self._free(self._state)
        self._server.shutdown()
        self._server.server_close()
        self._thread.join()

    # -- one request -------------------------------------------------------------------------------

    @staticmethod
    def _free(state: _State) -> None:
        """Free the hold request and every held IDENTITY_REQUEST of one state; the caller holds the lock."""
        state.released.set()
        for waiting in state.user_waiting:
            waiting.set()
        state.user_waiting.clear()

    def _user_answered(self, state: _State) -> None:
        moment = time.monotonic()
        with self._lock:
            state.user_answered_at = moment

    @staticmethod
    def _login(state: _State, waiting: threading.Event | None) -> _Login:
        """An IDENTITY_REQUEST, on its own connection's thread: held under user_hold, then delayed."""
        if waiting is not None:
            waiting.wait()
        if state.script.user_delay_s > 0:
            time.sleep(state.script.user_delay_s)
        user = state.script.user
        if user is None:
            return _Login(state, 401, {"message": "Bad credentials"})
        return _Login(state, 200, _plain(user))

    def _arrive(self, recorded: Recorded) -> Any:
        """Record a request, apply its scripted fault or hold, and give its answer from the state."""
        with self._lock:
            state = self._state
            state.log.append(recorded)
            if self._closed.is_set():
                return self._fail(state, recorded, "a request while closed")
            script = state.script
            waiting: threading.Event | None = None
            login = (recorded.method, recorded.path) == IDENTITY_REQUEST
            if login:
                if script.user_hold:
                    waiting = threading.Event()
                    state.user_waiting.append(waiting)
            else:
                state.index += 1
                index = state.index
                if index in script.refuse:
                    status, message = script.refuse[index]
                    return status, {"message": message}
                if index in script.unanswered:
                    return "unanswered"
                if index in script.silent:
                    return "silent"
                if script.hold != index:
                    return self._answer(state, recorded)
                state.held = True
        if login:
            return self._login(state, waiting)
        state.released.wait()
        with self._lock:
            state.held = False
            if self._state is not state:
                return 503, {"message": "the stand-in was reset while this request was held"}
            return self._answer(state, recorded)

    def _linger(self, connection: socket.socket) -> None:
        """Leave a silent request's connection open, unanswered, until the client gives up."""
        connection.settimeout(_WAIT_S)
        while not self._closed.is_set():
            try:
                if not connection.recv(4096):
                    return
            except TimeoutError:
                continue
            except (OSError, ssl.SSLError):
                return

    @staticmethod
    def _fail(state: _State, recorded: Recorded, why: str) -> tuple[int, dict[str, str]]:
        state.failures.append(StandInError(f"{why}: {recorded.method} {recorded.path}"))
        return 404, {"message": "Not Found"}

    def _answer(self, state: _State, recorded: Recorded) -> tuple[int, Any]:
        """The answer GitHub gives from the state alone; changes the state for a write."""
        method, path = recorded.method, recorded.path
        segments = [urllib.parse.unquote(p) for p in path.split("/")[1:]]
        try:
            body = json.loads(recorded.body) if recorded.body else {}
        except ValueError:
            body = None
        if len(segments) < 3 or segments[0] != "repos" or not isinstance(body, (dict, type(None))):
            return self._fail(state, recorded, "an unscripted path")
        body = body or {}
        owner, repo, rest = segments[1], segments[2], segments[3:]
        if not rest and method == "GET":
            permissions = {} if state.script.push is None else {"push": state.script.push}
            return 200, {"name": repo, "full_name": f"{owner}/{repo}", "owner": {"login": owner},
                         "permissions": permissions}
        if not rest or rest[0] != "issues":
            return self._fail(state, recorded, "an unscripted path")
        if len(rest) == 1:
            if method == "GET":
                return 200, self._page(state, recorded.query)
            if method == "POST":
                issue = {"number": state.next_number, "id": state.next_id, "state": "open",
                         "state_reason": None, "title": body.get("title", ""),
                         "body": body.get("body"), "labels": _label_names(body.get("labels"))}
                state.next_number += 1
                state.next_id += 1
                state.issues.append(issue)
                return 201, _issue_form(issue)
            return self._fail(state, recorded, "an unscripted path")
        if not rest[1].isdigit():
            return self._fail(state, recorded, "an unscripted path")
        number = int(rest[1])
        found = [i for i in state.issues if i.get("number") == number]
        if not found:
            return 404, {"message": "Not Found"}
        issue = found[0]
        tail = tuple(rest[2:])
        if not tail:
            if method == "GET":
                return 200, _issue_form(issue)
            if method == "PATCH":
                self._patch(issue, body)
                return 200, _issue_form(issue)
        elif tail[0] == "labels" and len(tail) <= 2:
            names = _label_names(issue.get("labels"))
            if method == "POST" and len(tail) == 1:
                added = body.get("labels", ())
                issue["labels"] = names + [n for n in _label_names(added) if n not in names]
                return 200, _issue_form(issue)["labels"]
            if method == "DELETE" and len(tail) == 2:
                if tail[1] not in names:
                    return 404, {"message": "Label does not exist"}
                issue["labels"] = [n for n in names if n != tail[1]]
                return 200, _issue_form(issue)["labels"]
        elif tail[:2] == ("dependencies", "blocked_by") and len(tail) <= 3:
            return self._dependency(state, recorded, issue, method, tail[2:], body)
        elif tail == ("sub_issues",) and method == "POST":
            return 201, _issue_form(issue)
        return self._fail(state, recorded, "an unscripted path")

    @staticmethod
    def _page(state: _State, query: str) -> list[dict[str, Any]]:
        params = urllib.parse.parse_qs(query)
        wanted = params.get("state", ["open"])[0]
        per_page = int(params.get("per_page", ["30"])[0])
        page = int(params.get("page", ["1"])[0])
        chosen = sorted((i for i in state.issues if wanted == "all" or i.get("state") == wanted),
                        key=lambda i: i["number"])
        return [_issue_form(i) for i in chosen[(page - 1) * per_page: page * per_page]]

    @staticmethod
    def _patch(issue: dict[str, Any], body: Mapping[str, Any]) -> None:
        for name in ("title", "body"):
            if name in body:
                issue[name] = body[name]
        if "labels" in body:
            issue["labels"] = _label_names(body["labels"])
        if "state" in body and body["state"] != issue.get("state"):
            issue["state"] = body["state"]
            issue["state_reason"] = "completed" if body["state"] == "closed" else "reopened"
        if "state_reason" in body:
            issue["state_reason"] = body["state_reason"]

    def _dependency(self, state: _State, recorded: Recorded, issue: dict[str, Any], method: str,
                    tail: tuple[str, ...], body: Mapping[str, Any]) -> tuple[int, Any]:
        number = issue["number"]
        by_id = {i.get("id"): i for i in state.issues}
        if method == "GET" and not tail:
            return 200, [_issue_form(by_id[b]) for n, b in state.links if n == number and b in by_id]
        if method == "POST" and not tail:
            blocker = body.get("issue_id")
            if (number, blocker) in state.links:
                return 422, {"message": "Validation Failed: Issue has already been taken"}
            if blocker not in by_id:
                return 404, {"message": "Not Found"}
            state.links.append((number, blocker))
            return 201, _issue_form(by_id[blocker])
        if method == "DELETE" and len(tail) == 1 and tail[0].isdigit():
            link = (number, int(tail[0]))
            if link not in state.links:
                return 404, {"message": "Not Found"}
            state.links.remove(link)
            return 200, _issue_form(issue)
        return self._fail(state, recorded, "an unscripted path")
