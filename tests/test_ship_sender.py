"""mu_spec.ship.sender: pacing, retrying and the Ship modules' GitHub holders (T-537, T-543).

The sender is driven through a fake GitHubClient answering from a list of
outcomes and a fake sleep recording every wait; no request leaves the process.
The holders check parses the Ship modules' source with ast and never imports them.
"""

import ast
import dataclasses
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
PATH = "repos/o/r/issues"
BODY = {"title": "t"}
WRITES = ("POST", "PATCH", "PUT", "DELETE")
RATE_LIMIT_MESSAGE = {"message": "API rate limit exceeded for user ID 1."}
ABUSE_MESSAGE = {"message": "You have triggered an abuse detection mechanism."}
NOT_ACCESSIBLE = {"message": "Resource not accessible by integration"}


class FakeClient:
    """Answers request() from outcomes in order: a GitHubResponse is returned, an exception raised."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def request(self, method, path, body=None):
        self.requests.append((method, path, body))
        outcome = self.outcomes[len(self.requests) - 1]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def run(method, outcomes):
    """Send one request through a Sender over a fake; return (answer or raised exception, sleeps, client)."""
    from mu_spec.ship.sender import Sender

    client = FakeClient(outcomes)
    sleeps = []
    sender = Sender(client, sleeps.append, lambda: 0.0)
    body = None if method == "GET" else BODY
    try:
        result = sender.send(method, PATH, body)
    except Exception as exc:  # noqa: BLE001 - the raised exception is the result under test
        result = exc
    assert client.requests == [(method, PATH, body)] * len(client.requests), "every try sends the same copy"
    return result, sleeps, client


def build(cls, status, body, headers):
    """A GitHubResponse or Answer with these status, body and headers; any other field empty."""
    empty = {"reason_phrase": "", "raw": b""}
    values = {"status": status, "body": body, "headers": dict(headers)}
    return cls(**{f.name: values.get(f.name, empty.get(f.name)) for f in dataclasses.fields(cls)})


def resp(status, headers=None, body="unset", n=0):
    """A GitHubResponse; unless given, its body tells the try apart."""
    from mu_spec.github import GitHubResponse

    if body == "unset":
        body = {"try": n, "status": status}
    return build(GitHubResponse, status, body, headers or {})


def answer(status, headers=None, body=None):
    from mu_spec.ship.sender import Answer

    return build(Answer, status, body, headers or {})


def conn_fail(n=0):
    from mu_spec.github import GitHubUnreachable

    return GitHubUnreachable(f"connection refused {n}", False)


def not_sent(n=0):
    from mu_spec.github import GitHubUnreachable

    return GitHubUnreachable("connection reset" if n == 0 else f"connection reset {n}", False)


def timed_out(n=0):
    from mu_spec.github import GitHubUnreachable

    return GitHubUnreachable("read timed out" if n == 0 else f"read timed out {n}", True)


def assert_answer(result, response):
    from mu_spec.ship.sender import Answer

    assert isinstance(result, Answer), f"expected an Answer, got {result!r}"
    assert result.status == response.status
    assert result.body == response.body
    assert dict(result.headers) == dict(response.headers)


def assert_raised(result, exc, timed):
    assert result is exc, f"expected {exc!r} raised unchanged, got {result!r}"
    assert result.timed_out is timed


# Each row: method, outcomes (built lazily), index of the outcome returned or raised, sleeps, requests.
TABLE = [
    ("GET", lambda: [resp(200)], 0, [], 1),
    ("POST", lambda: [resp(201)], 0, [1.0], 1),
    ("GET", lambda: [conn_fail(1), conn_fail(2), conn_fail(3), resp(200, n=4)], 3, [1.0, 2.0, 4.0], 4),
    ("POST", lambda: [conn_fail(1), conn_fail(2), conn_fail(3), conn_fail(4)], 3,
     [1.0, 1.0, 1.0, 2.0, 1.0, 4.0, 1.0], 4),
    ("PATCH", lambda: [resp(502, n=1), resp(500, n=2), resp(503, n=3), resp(201, n=4)], 3,
     [1.0, 1.0, 1.0, 2.0, 1.0, 4.0, 1.0], 4),
    ("DELETE", lambda: [conn_fail(1), resp(204, n=2)], 1, [1.0, 1.0, 1.0], 2),
    ("POST", lambda: [resp(429, {"retry-after": "3"}, n=1), resp(201, n=2)], 1, [1.0, 3.0, 1.0], 2),
    ("GET", lambda: [resp(503, {"retry-after": "7"}, n=1), resp(200, n=2)], 1, [7.0], 2),
    ("GET", lambda: [resp(504, n=1), resp(200, n=2)], 1, [1.0], 2),
    ("GET", lambda: [resp(501)], 0, [], 1),
    ("GET", lambda: [resp(505)], 0, [], 1),
    ("GET", lambda: [resp(403, body=RATE_LIMIT_MESSAGE), resp(200, n=2)], 1, [1.0], 2),
    ("GET", lambda: [resp(403, body=ABUSE_MESSAGE), resp(200, n=2)], 1, [1.0], 2),
    ("POST", lambda: [resp(403, body=RATE_LIMIT_MESSAGE), resp(201, n=2)], 1, [1.0, 1.0, 1.0], 2),
    ("GET", lambda: [resp(403, {"x-ratelimit-remaining": "0"}, body=NOT_ACCESSIBLE)], 0, [], 1),
    ("GET", lambda: [resp(403, {"x-ratelimit-remaining": "0"}, body=None)], 0, [], 1),
    ("GET", lambda: [resp(403, body=["rate limit"])], 0, [], 1),
    ("GET", lambda: [resp(503, {"x-try": str(n)}, n=n) for n in (1, 2, 3, 4)], 3, [1.0, 2.0, 4.0], 4),
    ("GET", lambda: [resp(404)], 0, [], 1),
]


@pytest.mark.parametrize(
    ("method", "make", "produced", "sleeps", "requests"),
    [*TABLE, (None, None, None, None, None)],
    ids=[*(f"{i}-{row[0]}" for i, row in enumerate(TABLE)), "direct"],
)
def test_pause_and_retry_table(method, make, produced, sleeps, requests):
    from mu_spec.github import GitHubUnreachable

    if method is None:
        check_retry_rule_directly()
        return
    outcomes = make()
    result, slept, client = run(method, outcomes)

    assert slept == sleeps
    assert len(client.requests) == requests
    expected = outcomes[produced]
    if isinstance(expected, GitHubUnreachable):
        assert_raised(result, expected, False)
    else:
        assert_answer(result, expected)


def check_retry_rule_directly():
    from mu_spec.ship.sender import (
        RATE_LIMIT_MARKS,
        RETRY_STATUSES,
        rate_limited,
        retryable,
    )

    limited = [answer(403, body=RATE_LIMIT_MESSAGE), answer(403, body=ABUSE_MESSAGE)]
    not_limited = [
        answer(403, {"x-ratelimit-remaining": "0"}, NOT_ACCESSIBLE),
        answer(403, {"x-ratelimit-remaining": "0"}, None),
        answer(403, body=["rate limit"]),
    ]
    assert [rate_limited(a) for a in limited] == [True, True]
    assert [rate_limited(a) for a in not_limited] == [False, False, False]

    for status in (429, 500, 502, 503, 504):
        assert retryable(answer(status)) is True, status
    for status in (501, 505, 404, 401):
        assert retryable(answer(status)) is False, status

    assert RETRY_STATUSES == (429, 500, 502, 503, 504)
    assert RATE_LIMIT_MARKS == ("rate limit", "abuse")


def module_path(name):
    parts = name.split(".")
    path = REPO.joinpath(*parts).with_suffix(".py")
    if not path.is_file():
        path = REPO.joinpath(*parts, "__init__.py")
    assert path.is_file(), f"{name} has no source file"
    return path


def resolve(module, node):
    """The absolute module an ImportFrom names, relative imports resolved against the importing module."""
    if node.level == 0:
        return node.module or ""
    package = module.split(".")
    if module_path(module).name != "__init__.py":
        package = package[:-1]
    base = package[: len(package) - (node.level - 1)]
    return ".".join(base + ([node.module] if node.module else []))


def names_client(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "GitHubClient":
            return True
        if isinstance(node, ast.Attribute) and node.attr == "GitHubClient":
            return True
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name.split(".")[-1] == "GitHubClient" or alias.asname == "GitHubClient":
                    return True
    return False


def github_imports(module, tree):
    """Every name imported from mu_spec.github; a plain import of the module itself counts as '*'."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "mu_spec.github" or alias.name.startswith("mu_spec.github."):
                    names.add("*")
        elif isinstance(node, ast.ImportFrom):
            source = resolve(module, node)
            if source == "mu_spec.github" or source.startswith("mu_spec.github."):
                names.update(alias.name for alias in node.names)
            elif source == "mu_spec":
                names.update("*" for alias in node.names if alias.name == "github")
    return names


def test_timeouts_and_holders():
    # 1. A write sent in full whose answer timed out is sent once and raised unchanged.
    for method in WRITES:
        exc = timed_out()
        result, slept, client = run(method, [exc, resp(201, n=2), resp(201, n=3), resp(201, n=4)])
        assert_raised(result, exc, True)
        assert result.reason == "read timed out", method
        assert len(client.requests) == 1, method
        assert slept == [1.0], method

    # 2. A write not sent in full is retried: pause, backoff, pause.
    for method in WRITES:
        created = resp(201, n=2)
        result, slept, client = run(method, [not_sent(), created])
        assert_answer(result, created)
        assert len(client.requests) == 2, method
        assert slept == [1.0, 1.0, 1.0], method

    outcomes = [not_sent(1), not_sent(2), not_sent(3), not_sent(4)]
    result, slept, client = run("POST", outcomes)
    assert_raised(result, outcomes[3], False)
    assert len(client.requests) == 4
    assert slept == [1.0, 1.0, 1.0, 2.0, 1.0, 4.0, 1.0]

    # 3. A read that times out is retried.
    ok = resp(200, n=2)
    result, slept, client = run("GET", [timed_out(1), ok])
    assert_answer(result, ok)
    assert len(client.requests) == 2
    assert slept == [1.0]

    outcomes = [timed_out(1), timed_out(2), timed_out(3), timed_out(4)]
    result, slept, client = run("GET", outcomes)
    assert_raised(result, outcomes[3], True)
    assert len(client.requests) == 4
    assert slept == [1.0, 2.0, 4.0]

    # 4. The Ship modules' holders and namers.
    from sweeps.source import GITHUB_HOLDERS

    from mu_spec.ship.sender import CLIENT_NAMERS, SHIP_GITHUB_HOLDERS

    assert SHIP_GITHUB_HOLDERS == (
        "mu_spec.ship.part", "mu_spec.ship.sender", "mu_spec.ship.plan", "mu_spec.ship.access", "mu_spec.actions",
    )
    for member in SHIP_GITHUB_HOLDERS:
        assert member in GITHUB_HOLDERS, f"{member} is not in GITHUB_HOLDERS"
    assert CLIENT_NAMERS == ("mu_spec.ship.part", "mu_spec.ship.sender")

    # 5. Over the SHIP_GITHUB_HOLDERS members' source only.
    trees = {m: ast.parse(module_path(m).read_text(encoding="utf-8"), filename=m) for m in SHIP_GITHUB_HOLDERS}
    assert {m for m, tree in trees.items() if names_client(tree)} == set(CLIENT_NAMERS)
    for member in ("mu_spec.ship.plan", "mu_spec.ship.access"):
        assert github_imports(member, trees[member]) == {"GitHubUnreachable"}, member
    assert github_imports("mu_spec.actions", trees["mu_spec.actions"]) == set()
