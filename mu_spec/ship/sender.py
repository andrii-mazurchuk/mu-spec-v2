"""The Ship part's one caller of GitHubClient.request: one pause and retry rule for every request.

Every write send is preceded by WRITE_PAUSE_S, a repeated one included; reads never pause. A
request is tried up to MAX_ATTEMPTS times on a retryable answer (RETRY_STATUSES, or a 403 whose
message names a rate limit or abuse detection) or when it was not sent in full, waiting Retry-After
when the answer carries it, else BACKOFF_S. A write sent in full whose answer timed out is raised at
once and never sent again, because it may already have landed. Any other exception out of the
client (an answer cut off or malformed) propagates unchanged at the try that raised it. Waiting
only delays: no request and no order depends on time. The reason recorded for a raised
GitHubUnreachable is the plan's to choose; this module adds no text.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from mu_spec.github import GitHubClient, GitHubResponse, GitHubUnreachable

WRITE_METHODS = ("POST", "PATCH", "PUT", "DELETE")
WRITE_PAUSE_S = 1.0        # slept before every send of a write, a repeated one included; reads never pause
MAX_ATTEMPTS = 4           # tries in total for one request, first included
BACKOFF_S = (1.0, 2.0, 4.0)   # wait before the 2nd, 3rd and 4th try when no Retry-After applies
RETRY_STATUSES = (429, 500, 502, 503, 504)   # exactly these; 501, 505 and every other 5xx are never retried; 5
RATE_LIMIT_STATUS = 403    # retried only when rate_limited(answer)
RATE_LIMIT_MARKS = ("rate limit", "abuse")   # a 403 is retried when its message, lower-cased, contains one of these; 2
SHIP_GITHUB_HOLDERS = ("mu_spec.ship.part", "mu_spec.ship.sender", "mu_spec.ship.plan", "mu_spec.ship.access",
                       "mu_spec.actions")   # this slice's GITHUB_HOLDERS members; 5
CLIENT_NAMERS = ("mu_spec.ship.part", "mu_spec.ship.sender")   # the SHIP_GITHUB_HOLDERS members that name GitHubClient; 2
ANSWER_FIELDS = ("status", "reason_phrase", "raw", "body", "headers")   # every Answer field, each copied from the GitHubResponse field of the same name; 5


@dataclass(frozen=True)
class Answer:
    status: int                      # GitHubResponse.status
    reason_phrase: str = field(default="", kw_only=True)   # GitHubResponse.reason_phrase: the status line's phrase as received, '' when none
    raw: bytes = field(default=b"", kw_only=True)          # GitHubResponse.raw: the body bytes exactly as received, b'' for an empty body
    body: object                    # GitHubResponse.body: decoded JSON, None for an empty body or one that is not JSON (told apart by raw)
    headers: Mapping[str, str]       # GitHubResponse.headers, names lower-cased (iss-1961)


def _answer(response: GitHubResponse) -> Answer:
    return Answer(**{name: getattr(response, name) for name in ANSWER_FIELDS})


def rate_limited(answer: Answer) -> bool:
    """A 403 whose JSON object body carries a str message naming a rate limit or abuse detection."""
    if answer.status != RATE_LIMIT_STATUS or not isinstance(answer.body, dict):
        return False
    message = answer.body.get("message")
    if not isinstance(message, str):
        return False
    lowered = message.lower()
    return any(mark in lowered for mark in RATE_LIMIT_MARKS)


def retryable(answer: Answer) -> bool:
    return answer.status in RETRY_STATUSES or rate_limited(answer)


class Sender:
    """Sends one request through the client under the pause and retry rule."""

    def __init__(self, client: GitHubClient, sleep: Callable[[float], None], monotonic: Callable[[], float]) -> None:
        self._client = client
        self._sleep = sleep
        self._monotonic = monotonic

    def send(self, method: str, path: str, body: Mapping[str, object] | None = None) -> Answer:
        write = method.upper() in WRITE_METHODS
        for k in range(1, MAX_ATTEMPTS + 1):
            if write:
                self._sleep(WRITE_PAUSE_S)
            try:
                answer = _answer(self._client.request(method, path, body))
            except GitHubUnreachable as exc:
                if (exc.timed_out and write) or k == MAX_ATTEMPTS:
                    raise
                self._sleep(BACKOFF_S[k - 1])
                continue
            if not retryable(answer) or k == MAX_ATTEMPTS:
                return answer
            retry_after = answer.headers.get("retry-after")
            self._sleep(float(retry_after) if retry_after is not None else BACKOFF_S[k - 1])
        raise AssertionError("unreachable: the last try returns or raises")
