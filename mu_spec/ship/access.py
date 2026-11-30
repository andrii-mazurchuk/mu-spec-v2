"""The pre-Ship access check and the one GET /user that learns the GitHub login outside any read.

access_check answers as the running unit's check_ship_access does: token, repository and client
before any send, then GET /user (asked anew, never from a cached Identity), then
GET /repos/{o}/{r}. Every outcome is the 200 answer, ok false with one of ACCESS_REASONS or ok true;
nothing is raised and nothing about issues is ever asked. Retries are the sender's alone, so a
reason shows only once send has given its final answer or raised after its last try.

learn_login sends one GET /user and answers None on every failure; the Ship part runs it off
every read's path and keeps the last Identity per process.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass

from mu_spec.github import GitHubUnreachable
from mu_spec.ship.plan import ANSWERED, TIMED_OUT, UNREACHABLE
from mu_spec.ship.sender import Answer, Sender

ACCESS_REASONS: Mapping[str, str] = {   # the ok-false reasons, verbatim from the running unit; 10
    "no_token": "No GitHub token is set (MU_SPEC_GITHUB_TOKEN in the unit's environment).",
    "no_repo": "No repository is set for this project.",
    "no_client": "No GitHub client is available to check the token.",
    "token_refused": "GitHub does not accept the token (401): it is expired, revoked or mistyped.",
    "token_unconfirmed": "GitHub could not confirm the token: {exc} ({status}).",
    "token_unreachable": "Could not reach GitHub to check the token: {exc}",
    "repo_unseen": "{who} cannot see {repo}: it does not exist or the token has no access to it.",
    "repo_refused": "GitHub refused to show {repo} to {who}: {exc} ({status}).",
    "repo_unreachable": "Could not reach GitHub to check {repo}: {exc}",
    "no_push": "{who} can read {repo} but not write to it; issues carry labels, which need write access."}
PUSH_UNKNOWN = "GitHub did not report {who}'s permissions on {repo}; the token is live."   # an ok-true reason, not an ACCESS_REASONS member
REASON_FIELDS = ("who", "repo", "exc", "status")   # the only str.format names any reason above uses; 4
WHO_FALLBACK = "the token's account"   # {who} when this check's GET /user answer has an empty or missing login
MESSAGE_LIMIT = 400                    # answer_message cuts to this many characters
MESSAGE_JOIN = " | "
NOT_JSON = "GitHub's answer was not JSON: {head}"   # {head}: repr(raw[:NOT_JSON_HEAD]), Python bytes notation
NOT_JSON_HEAD = 120

USER_PATH = "/user"
USER_OWN_STATUS = 401    # the status GET /user names as its own reason ('token_refused')
REPO_OWN_STATUS = 404    # the status GET /repos/{o}/{r} names as its own reason ('repo_unseen')


@dataclass(frozen=True)
class Identity:
    login: str
    type: str


def answer_message(status: int, body: object, reason_phrase: str, raw: bytes) -> str:
    """GitHub's message for an answer that is not a success; never Python's 'HTTP Error' text."""
    if not raw:
        return reason_phrase
    try:
        decoded = json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")[:MESSAGE_LIMIT]
    parts: list[object] = []
    if isinstance(decoded, dict):
        parts.append(decoded.get("message"))
        errors = decoded.get("errors")
        for entry in errors if isinstance(errors, list) else ():
            if isinstance(entry, dict):
                parts.append(entry.get("message") or entry.get("code") or str(entry))
            elif isinstance(entry, str):
                parts.append(entry)
            else:
                parts.append(str(entry))
    message = MESSAGE_JOIN.join(str(part) for part in parts if part)[:MESSAGE_LIMIT]
    return message or reason_phrase


def failure_exc(answer: Answer | None, error: BaseException | None) -> tuple[str, str]:
    """({exc}, {status} text) for the unconfirmed and refused reasons."""
    if isinstance(error, GitHubUnreachable):
        text = TIMED_OUT if error.timed_out else UNREACHABLE
        return text.format(reason=error.reason), "None"
    assert answer is not None
    if _success(answer):
        return NOT_JSON.format(head=repr(answer.raw[:NOT_JSON_HEAD])), "None"
    message = answer_message(answer.status, answer.body, answer.reason_phrase, answer.raw)
    return ANSWERED.format(status=answer.status, message=message), str(answer.status)


def _success(answer: Answer) -> bool:
    return 200 <= answer.status < 300


def _is_json(raw: bytes) -> bool:
    try:
        json.loads(raw)
    except ValueError:
        return False
    return True


def _identity(body: object) -> Identity:
    fields = body if isinstance(body, dict) else {}
    return Identity(login=str(fields.get("login") or ""), type=str(fields.get("type") or ""))


def _push(body: object) -> bool | None:
    permissions = body.get("permissions") if isinstance(body, dict) else None
    if not isinstance(permissions, dict) or "push" not in permissions:
        return None
    return bool(permissions["push"])


def _reason(key: str, **fields: str) -> str:
    return ACCESS_REASONS[key].format(**fields)


def access_check(project: str, repo: str | None, token: str | None,
                 sender: Sender | None) -> tuple[dict, Identity | None]:
    """The 200 answer of the pre-Ship access check, and the Identity its GET /user learned."""
    out: dict = {"project": project, "repo": repo, "token": token is not None,
                 "identity": None, "push": None, "ok": False, "reason": ""}
    if token is None:
        return {**out, "reason": _reason("no_token")}, None
    if repo is None:
        return {**out, "reason": _reason("no_repo")}, None
    if sender is None:
        return {**out, "reason": _reason("no_client")}, None

    try:
        user = sender.send("GET", USER_PATH)
    except GitHubUnreachable as exc:
        text, status = failure_exc(None, exc)
        return {**out, "reason": _reason("token_unconfirmed", exc=text, status=status)}, None
    except Exception as exc:  # noqa: BLE001 -- an answer cut off partway is a failed check, never raised
        return {**out, "reason": _reason("token_unreachable", exc=str(exc))}, None
    if user.status == USER_OWN_STATUS:
        return {**out, "reason": _reason("token_refused")}, None
    if user.status != 200 or not _is_json(user.raw):
        text, status = failure_exc(user, None)
        return {**out, "reason": _reason("token_unconfirmed", exc=text, status=status)}, None
    identity = _identity(user.body)
    out["identity"] = {"login": identity.login, "type": identity.type}
    who = identity.login or WHO_FALLBACK

    try:
        found = sender.send("GET", f"/repos/{repo}")
    except GitHubUnreachable as exc:
        text, status = failure_exc(None, exc)
        return {**out, "reason": _reason("repo_refused", repo=repo, who=who, exc=text, status=status)}, identity
    except Exception as exc:  # noqa: BLE001
        return {**out, "reason": _reason("repo_unreachable", repo=repo, exc=str(exc))}, identity
    if found.status == REPO_OWN_STATUS:
        return {**out, "reason": _reason("repo_unseen", who=who, repo=repo)}, identity
    if found.status != 200 or not _is_json(found.raw):
        text, status = failure_exc(found, None)
        return {**out, "reason": _reason("repo_refused", repo=repo, who=who, exc=text, status=status)}, identity
    out["push"] = _push(found.body)
    if out["push"] is False:
        return {**out, "reason": _reason("no_push", who=who, repo=repo)}, identity
    note = "" if out["push"] else PUSH_UNKNOWN.format(who=who, repo=repo)
    return {**out, "ok": True, "reason": note}, identity


def learn_login(sender: Sender) -> Identity | None:
    """Exactly one GET /user: the Identity from a 200 with a JSON body, else None."""
    try:
        answer = sender.send("GET", USER_PATH)
    except Exception:  # noqa: BLE001 -- GitHubUnreachable or any other failure answers None
        return None
    if answer.status != 200 or not _is_json(answer.raw):
        return None
    return _identity(answer.body)
