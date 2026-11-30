"""The unit's only outbound client: one HTTP request to GitHub per call, and its answer.

GitHubClient sends exactly one request per request() call and returns whatever status came back,
3xx, 4xx and 5xx included (a redirect is returned, never followed), with its reason phrase, its raw
body bytes, the body decoded (None when empty or not JSON) and the header names lower-cased. It
never retries, never sleeps and never paces: that policy is the Ship part's sender's, which reads
the answer and, when no answer came, GitHubUnreachable.timed_out. build_runtime builds the one
instance from Config.github_token and hands it to the Ship part alone.

Three failure kinds, kept apart as the running unit's catch keeps them: a URLError (nothing sent in
full: resolve, connect, a connect that timed out, a send) is unreachable; a timeout while reading
the answer is timed out; anything else met reading the answer (a connection closed with no answer
or partway through one, a malformed status line, a short body) propagates unchanged.

Stdlib urllib.request, as the running unit uses it, so the same TLS trust and the same failure
texts come out of the same calls.
"""

from __future__ import annotations

import dataclasses
import json
import types
import urllib.error
import urllib.request
from collections.abc import Mapping

API_ROOT: str = "https://api.github.com"
TIMEOUT_SECONDS: float = 30.0
REQUEST_HEADERS: tuple[tuple[str, str], ...] = (
    ("Accept", "application/vnd.github+json"),
    ("X-GitHub-Api-Version", "2026-03-10"),
    ("User-Agent", "mu-spec"),
)

METHODS = frozenset({"GET", "POST", "PATCH", "PUT", "DELETE"})


class GitHubUnreachable(Exception):
    """No answer came: timed_out when the request was sent in full and TIMEOUT_SECONDS passed first."""

    def __init__(self, reason: str, timed_out: bool) -> None:
        super().__init__(reason)
        self.reason = reason
        self.timed_out = timed_out

    def __repr__(self) -> str:
        return f"GitHubUnreachable({self.reason!r}, timed_out={self.timed_out!r})"


@dataclasses.dataclass(frozen=True)
class GitHubResponse:
    status: int
    reason_phrase: str
    raw: bytes
    body: object
    headers: Mapping[str, str]


def _decode(raw: bytes) -> object:
    """Decoded JSON as the running unit decodes it; None for an empty body or one that is not JSON."""
    if not raw:
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None


def _answer(status: int, reason_phrase: object, raw: bytes, message: object) -> GitHubResponse:
    return GitHubResponse(status, str(reason_phrase or ""), raw, _decode(raw), _headers(message))


def _headers(message: object) -> Mapping[str, str]:
    items = message.items() if message is not None else ()  # type: ignore[attr-defined]
    return types.MappingProxyType({name.lower(): value for name, value in items})


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Follows nothing: a 3xx is an answer with a status, raised as HTTPError and returned as such."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


class GitHubClient:
    """A token, or none, and one request at a time."""

    def __init__(self, token: str | None) -> None:
        self._token = token

    def __repr__(self) -> str:
        return "GitHubClient(...)"

    def request(self, method: str, path: str, body: Mapping[str, object] | None = None) -> GitHubResponse:
        method = method.upper()
        if method not in METHODS:
            raise ValueError(f"not a GitHub request method: {method!r}")
        headers = dict(REQUEST_HEADERS)
        if self._token is not None:
            headers["Authorization"] = "Bearer " + self._token
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            API_ROOT.rstrip("/") + "/" + path.lstrip("/"), data=data, method=method, headers=headers)
        try:
            with _OPENER.open(request, timeout=TIMEOUT_SECONDS) as response:
                return _answer(response.status, response.reason, response.read(), response.headers)
        except urllib.error.HTTPError as exc:
            # an answer with a status, returned as any other; a body cut short propagates
            with exc:
                try:
                    raw = exc.read()
                except TimeoutError as timeout:
                    # its body was not read within TIMEOUT_SECONDS, as on the 2xx read path
                    raise GitHubUnreachable(str(timeout), True) from None
                return _answer(exc.code, exc.reason, raw, exc.headers)
        except urllib.error.URLError as exc:
            # not sent in full: resolve, connect, a connect that timed out, a send
            raise GitHubUnreachable(str(exc.reason), False) from None
        except TimeoutError as exc:
            # sent in full, and its answer was not read within TIMEOUT_SECONDS
            raise GitHubUnreachable(str(exc), True) from None
