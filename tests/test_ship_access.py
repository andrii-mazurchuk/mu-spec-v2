"""mu_spec.ship.access: the pre-Ship access check, answer_message and learn_login (T-538).

All of them are driven through a fake Sender answering each path from a script and recording
every send; no request leaves the process.
"""

import json
import string
from types import SimpleNamespace

USER = json.dumps({"login": "octo", "type": "User"}).encode()
TOKEN_UNCONFIRMED = "GitHub could not confirm the token: "


def ans(status, raw, reason_phrase="", headers=None):
    """An answer as the sender gives it: body is raw decoded, None when raw is empty or not JSON."""
    try:
        body = json.loads(raw) if raw else None
    except ValueError:
        body = None
    return SimpleNamespace(status=status, raw=raw, reason_phrase=reason_phrase,
                           headers=headers if headers is not None else {}, body=body)


def js(obj, status=200):
    return ans(status, json.dumps(obj).encode())


def unreachable(reason, timed_out=False):
    from mu_spec.github import GitHubUnreachable

    return GitHubUnreachable(reason, timed_out)


class FakeSender:
    """Answers each path from its script: an exception is raised, anything else returned."""

    def __init__(self, script):
        self.script = dict(script)
        self.sends = []

    def send(self, method, path, body=None):
        self.sends.append((method, path))
        assert path in self.script, f"unscripted send {method} {path}"
        outcome = self.script[path]
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome


def R(a):
    return a["reason"]


def test_access_check_and_learn_login():
    from mu_spec.ship.access import (
        ACCESS_REASONS,
        PUSH_UNKNOWN,
        REASON_FIELDS,
        WHO_FALLBACK,
        Identity,
        access_check,
        answer_message,
        learn_login,
    )

    senders = []

    def sender_of(script):
        sender = FakeSender(script)
        senders.append(sender)
        return sender

    def c(script):
        sender = sender_of(script)
        answer, identity = access_check("p", "o/r", "t", sender)
        return answer, identity, sender.sends

    # 1. Tables.
    assert len(ACCESS_REASONS) == 10
    assert set(ACCESS_REASONS) == {
        "no_token", "no_repo", "no_client", "token_refused", "token_unconfirmed", "token_unreachable",
        "repo_unseen", "repo_refused", "repo_unreachable", "no_push"}
    assert "unreachable" not in ACCESS_REASONS
    assert REASON_FIELDS == ("who", "repo", "exc", "status")
    for text in [*ACCESS_REASONS.values(), PUSH_UNKNOWN]:
        for _, field, _, _ in string.Formatter().parse(text):
            assert field is None or field in REASON_FIELDS, (field, text)
    assert WHO_FALLBACK == "the token's account"

    # 2. Before any send: token, then repository, then client.
    no_token = "No GitHub token is set (MU_SPEC_GITHUB_TOKEN in the unit's environment)."
    for repo, token, reason in (
        ("o/r", None, no_token),
        (None, None, no_token),
        (None, "t", "No repository is set for this project."),
    ):
        sender = sender_of({})
        answer, identity = access_check("p", repo, token, sender)
        assert answer["ok"] is False, (repo, token)
        assert R(answer) == reason, (repo, token)
        assert identity is None
        assert sender.sends == []
    answer, identity = access_check("p", "o/r", "t", None)
    assert answer["ok"] is False
    assert R(answer) == "No GitHub client is available to check the token."
    assert identity is None

    # 3. GET /user failures: one send each, no identity.
    errors_422 = json.dumps({"message": "Validation Failed",
                             "errors": [{"code": "custom", "message": "x"}, {"code": "missing"}, "plain"]}).encode()
    for outcome, reason in (
        (ans(401, b'{"message": "Bad credentials"}'),
         "GitHub does not accept the token (401): it is expired, revoked or mistyped."),
        (ans(404, b'{"message": "Not Found"}'), TOKEN_UNCONFIRMED + "GitHub answered 404: Not Found (404)."),
        (ans(500, b'{"message": "Server Error"}'), TOKEN_UNCONFIRMED + "GitHub answered 500: Server Error (500)."),
        (ans(502, b"", "Bad Gateway"), TOKEN_UNCONFIRMED + "GitHub answered 502: Bad Gateway (502)."),
        (ans(400, b"{}", "Bad Request"), TOKEN_UNCONFIRMED + "GitHub answered 400: Bad Request (400)."),
        (ans(422, errors_422, "Unprocessable Entity"),
         TOKEN_UNCONFIRMED + "GitHub answered 422: Validation Failed | x | missing | plain (422)."),
        (unreachable("timed out", False), TOKEN_UNCONFIRMED + "GitHub was unreachable: timed out (None)."),
        (unreachable("timed out", True), TOKEN_UNCONFIRMED + "GitHub did not answer in time: timed out (None)."),
        (ans(200, b"<html>"), TOKEN_UNCONFIRMED + "GitHub's answer was not JSON: b'<html>' (None)."),
        (ValueError("cut off"), "Could not reach GitHub to check the token: cut off"),
    ):
        answer, identity, sends = c({"/user": outcome})
        assert answer["ok"] is False, outcome
        assert R(answer) == reason, outcome
        assert identity is None, outcome
        assert sends == [("GET", "/user")], outcome

    # 4. GET /user, then GET /repos/o/r.
    for outcome, ok, reason in (
        (ans(404, b'{"message": "Not Found"}'), False,
         "octo cannot see o/r: it does not exist or the token has no access to it."),
        (js({"permissions": {"push": False}}), False,
         "octo can read o/r but not write to it; issues carry labels, which need write access."),
        (js({"permissions": {"push": True}}), True, ""),
        (js({"id": 1}), True, "GitHub did not report octo's permissions on o/r; the token is live."),
        (ans(401, b'{"message": "Bad credentials"}'), False,
         "GitHub refused to show o/r to octo: GitHub answered 401: Bad credentials (401)."),
        (ValueError("cut off"), False, "Could not reach GitHub to check o/r: cut off"),
    ):
        answer, identity, sends = c({"/user": ans(200, USER), "/repos/o/r": outcome})
        assert answer["ok"] is ok, outcome
        assert R(answer) == reason, outcome
        assert sends == [("GET", "/user"), ("GET", "/repos/o/r")], outcome
        assert identity == Identity("octo", "User"), outcome

    # 5. {who} falls back to the token's account when the login is empty or missing.
    answer, identity, sends = c({"/user": js({"login": ""}), "/repos/o/r": js({"permissions": {"push": False}})})
    assert answer["ok"] is False
    assert R(answer) == "the token's account can read o/r but not write to it; issues carry labels, which need write access."
    assert sends == [("GET", "/user"), ("GET", "/repos/o/r")]
    answer, identity, sends = c({"/user": js({"type": "User"}), "/repos/o/r": unreachable("timed out", False)})
    assert answer["ok"] is False
    assert R(answer) == "GitHub refused to show o/r to the token's account: GitHub was unreachable: timed out (None)."
    assert sends == [("GET", "/user"), ("GET", "/repos/o/r")]

    # 7. answer_message directly.
    messages = [
        (answer_message(500, None, "Internal Server Error", b"x" * 1000), "x" * 400),
        (answer_message(502, None, "Bad Gateway", b""), "Bad Gateway"),
        (answer_message(400, {}, "Bad Request", b"{}"), "Bad Request"),
        (answer_message(404, {"message": "Not Found"}, "Not Found", b'{"message": "Not Found"}'), "Not Found"),
    ]
    for got, expected in messages:
        assert got == expected
        assert not got.startswith("HTTP Error")

    # 8. learn_login: exactly one GET /user, None on any failure.
    for outcome, expected in (
        (ans(200, USER), Identity("octo", "User")),
        (ans(401, b'{"message": "Bad credentials"}'), None),
        (ans(500, b'{"message": "Server Error"}'), None),
        (unreachable("x"), None),
        (ValueError("x"), None),
    ):
        sender = sender_of({"/user": outcome})
        assert learn_login(sender) == expected, outcome
        assert sender.sends == [("GET", "/user")], outcome

    # 6. Nothing about issues is ever asked, in any case above.
    for sender in senders:
        assert not any("/issues" in path for _, path in sender.sends), sender.sends
