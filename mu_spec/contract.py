"""The unit-contract endpoints: health, counts, tool discovery, declared actions, skills, configuration
and prompt tiers.

Each answer is a function of the runtime's Prompts, the count read handed in for the route, the method,
the normalised path and the time of the call, read once per request by the request server and passed
in. This module reads no environment, no file, no clock and no path attribute; the request framing
(query string, trailing slash, request bodies, the 404 fall-through) is the request server's.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping

from mu_spec.declarations import actions_body, discovery_body
from mu_spec.outside import Prompts

ROUTES = (("GET", "/health"), ("GET", "/stats"), ("GET", "/stats/structure"), ("GET", "/tools"),
          ("GET", "/actions"), ("GET", "/skills"), ("GET", "/config"), ("GET", "/prompts/{tier}"))
COUNT_PATHS = ("/stats", "/stats/structure")   # the two ROUTES answered from a count read; 2
TIERS = ("default", "reference", "wayfinding", "insights")
TIME_FIELDS = ("computed_at",)            # top-level, on the COUNT_PATHS answers only
NOT_FOUND = {"error": "not found"}                   # 404
METHOD_NOT_ALLOWED = {"error": "method not allowed"} # 405
INVALID_JSON = {"error": "invalid JSON"}             # 400
NOT_AN_OBJECT = {"error": "body must be an object"}  # 400
NO_PROMPT = "no prompt for tier %r"                  # 404, %r is Python's repr of the tier
SKILL_NAMES = ("wayfinder", "grilling", "domain-modeling", "research", "prototype")
CONFIG_ITEMS = ("MU_SPEC_GITHUB_TOKEN", "MU_SPEC_PORT", "MU_SPEC_HOST",
                "HOLONIC_STATE_DIR", "MU_SPEC_ROOT", "MU_SPEC_PROMPTS_DIR")

UNIT_NAME = "mu-spec"
JSON_TYPE = "application/json"
TEXT_TYPE = "text/plain; charset=utf-8"
PROMPTS_PREFIX = "/prompts/"

# the running unit's literals, in SKILL_NAMES order
_SKILL_WHY = (
    ("Charts an effort as a map of decision tickets and works them one at a time. User-invoked: a "
     "person runs it, and it drives everything this unit stores."),
    ("Settles what somebody actually means. The default way a decision gets resolved, and what "
     "replaced this unit's own intake interview."),
    ("Keeps a glossary of what the words mean. Complementary: this unit holds claims, that holds "
     "definitions."),
    ("Resolves a fact a decision waits on, unattended. The one kind of ticket that needs no human in "
     "the loop."),
    ("Answers 'how should it behave' with something cheap to react to, when arguing about it in prose "
     "is slower."),
)

# the running unit's literals, in CONFIG_ITEMS order: (description, required, secret, default)
_CONFIG_DECL = (
    (("Personal access token used to create GitHub issues from a cut's work units. Needs the `repo` "
      "scope, since it writes issues and their dependencies. Without it emission is refused and "
      "GET /projects/{project}/emit reports `token: false`, so the Ship panel greys the button rather "
      "than failing at the press."), True, True, None),
    (("Port this unit listens on. The gateway injects it; the default is what makes "
      "`python -m mu_spec.main` work with no gateway."), False, False, "9006"),
    (("Interface this unit binds. Loopback by default, because the gateway is the only thing that "
      "should be able to reach it."), False, False, "127.0.0.1"),
    (("The directory this unit keeps its private storage under: the graph lives in <dir>/projects. "
      "The gateway injects it and creates it before this process starts. Not required only because "
      "there is a relative fallback for running standalone -- in the node, a wrong value writes an "
      "append-only graph somewhere nobody will look for it."), False, False, "state"),
    (("Overrides the projects directory outright, ignoring HOLONIC_STATE_DIR. For running against a "
      "copy of a graph; unset in the node."), False, False, None),
    (("Directory backing GET /prompts/<tier> -- this unit's self-description as a peer reads it. "
      "Absent, the tiers 404 and nothing else is affected."), False, False, "prompts"),
)


class CountsUnavailable(Exception):
    """Raised by a count read when what it needs cannot be read: the request is closed without an answer."""


class CountsRefused(Exception):
    """Raised by a count read for a refusal the running unit answers on a count route."""

    status: int                    # the running unit's status for it (400 for a malformed stored file, 404 for a project listed but gone)
    body: Mapping[str, object]     # the running unit's answer object, {"error": text}

    def __init__(self, status: int, body: Mapping[str, object]) -> None:
        super().__init__(status, body)
        self.status = status
        self.body = body


CountsRead = Callable[[], Mapping[str, object]]   # the metrics of one count route's answer; may raise CountsUnavailable or CountsRefused


class ContractAnswer:
    """status None: close the connection without an answer."""

    __slots__ = ("body", "content_type", "status")

    def __init__(self, status: int | None, content_type: str, body: bytes) -> None:
        self.status = status
        self.content_type = content_type
        self.body = body

    def __repr__(self) -> str:
        return f"ContractAnswer({self.status!r}, {self.content_type!r}, {self.body!r})"


def _json(status: int, value: object) -> ContractAnswer:
    return ContractAnswer(status, JSON_TYPE, json.dumps(value).encode("utf-8"))


_CLOSED = ContractAnswer(None, JSON_TYPE, b"")


def _skills_body() -> dict:
    return {"unit": UNIT_NAME, "prompt": "/prompts/wayfinding",
            "skills": [{"name": name, "why": why, "shipped_by_this_unit": False}
                       for name, why in zip(SKILL_NAMES, _SKILL_WHY)]}


def _config_body() -> dict:
    return {"unit": UNIT_NAME,
            "config": [{"name": name, "description": description, "required": required,
                        "secret": secret, "default": default}
                       for name, (description, required, secret, default) in zip(CONFIG_ITEMS, _CONFIG_DECL)]}


def _route(path: str) -> tuple[str, str | None] | None:
    """The ROUTES pattern path matches and its tier, or None when it matches none."""
    for _method, pattern in ROUTES:
        if pattern == path:
            return pattern, None
    if path.startswith(PROMPTS_PREFIX):
        tier = path[len(PROMPTS_PREFIX):]
        if tier and "/" not in tier:
            return "/prompts/{tier}", tier
    return None


def _prompt(prompts: Prompts, tier: str) -> ContractAnswer:
    if tier in TIERS:
        try:
            text = prompts.read(tier + ".md")
        except UnicodeDecodeError:
            return _CLOSED
        if text is not None:
            return ContractAnswer(200, TEXT_TYPE, text.encode("utf-8"))
    return _json(404, {"error": NO_PROMPT % (tier,)})


def answer(prompts: Prompts, counts: CountsRead, method: str, path: str, now: float) -> ContractAnswer | None:
    """The answer to method on the normalised path; None when the path is not a contract route, so the
    request server tries the tool registry next."""
    matched = _route(path)
    if matched is None:
        return None
    pattern, tier = matched
    if (method, pattern) not in ROUTES:
        return _json(405, METHOD_NOT_ALLOWED)
    if pattern == "/health":
        return _json(200, {"status": "ok"})
    if pattern in COUNT_PATHS:
        try:
            metrics = counts()
        except CountsRefused as e:
            return _json(e.status, e.body)
        except CountsUnavailable:
            return _CLOSED
        return _json(200, {"unit": UNIT_NAME, "computed_at": now, "metrics": metrics})
    if pattern == "/tools":
        return _json(200, discovery_body())
    if pattern == "/actions":
        return _json(200, actions_body())
    if pattern == "/skills":
        return _json(200, _skills_body())
    if pattern == "/config":
        return _json(200, _config_body())
    assert tier is not None
    return _prompt(prompts, tier)


__all__ = [
    "CONFIG_ITEMS", "COUNT_PATHS", "INVALID_JSON", "METHOD_NOT_ALLOWED", "NOT_AN_OBJECT", "NOT_FOUND",
    "NO_PROMPT", "ROUTES", "SKILL_NAMES", "TIERS", "TIME_FIELDS", "ContractAnswer", "CountsRead",
    "CountsRefused", "CountsUnavailable", "answer",
]
