"""answer_screen, the one dashboard-only screen read at POST /dash/screen (S-420).

Served from Published alone: it parses the small input and joins published bytes. It decodes no
record, combines no token, runs no analysis, waits on nothing, writes nothing and keeps no state
per page. Every answer carries the list token (and the names when the page's is stale); every
answer for a listed project carries its run part, read from the same projection as the screen part
but outside its token. The Ship progress read is a separate path (mu_spec.dash.progress).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from mu_spec.dash.projection import VIEWS, Part, Published, ViewProjection, part_json
from mu_spec.dash.runpart import RUN_NONE

SCREEN_METHOD = "POST"
SCREEN_PATH = "/dash/screen"
PARTS_WANTED = ("head", "rest", "whole")
PARTS_HELD = ("head", "whole")
STATUSES = ("unchanged", "parts", "preparing", "no_project", "refused")
REASONS = {
    "bad_input": "the screen read takes an object with project, fallback, view, filter, part, held"
                 " and list_token",
    "unknown_project": "no project named {project}",
    "unknown_view": "no view named {view}",
    "unknown_filter": "view {view} has no filter {filter}",
}
REASON_STATUS = {"bad_input": 400, "unknown_project": 404, "unknown_view": 404,
                 "unknown_filter": 404}
IDLE_ANSWER_MAX = 1024

_INPUT_KEYS = frozenset({"project", "fallback", "view", "filter", "part", "held", "list_token"})
_HELD_KEYS = frozenset({"token", "parts"})


@dataclass(frozen=True)
class ScreenAnswer:
    status: int
    body: bytes


def _dumps(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _str_or_none(value: object) -> bool:
    return value is None or isinstance(value, str)


def _valid(req: object) -> bool:
    if not isinstance(req, dict) or set(req) != _INPUT_KEYS:
        return False
    held = req["held"]
    if held is not None and not (
            isinstance(held, dict) and set(held) == _HELD_KEYS
            and isinstance(held["token"], str) and held["parts"] in PARTS_HELD):
        return False
    return (_str_or_none(req["project"]) and isinstance(req["fallback"], bool)
            and isinstance(req["view"], str) and _str_or_none(req["filter"])
            and isinstance(req["part"], str) and req["part"] in PARTS_WANTED
            and _str_or_none(req["list_token"])
            and not (req["project"] is None and req["fallback"] is False))


def _answer(code: int, fields: list[tuple[str, bytes]]) -> ScreenAnswer:
    body = b"{" + b",".join(_dumps(k) + b":" + v for k, v in fields) + b"}"
    return ScreenAnswer(code, body)


def answer_screen(published: Published, body: bytes) -> ScreenAnswer:
    lst = published.project_list()
    assert lst is not None, "the screen read is routed only after the start-up publish"

    def tail(held_list: object, run: bytes | None) -> list[tuple[str, bytes]]:
        out = [("list_token", _dumps(lst.token))]
        if held_list != lst.token:
            out.append(("names", _dumps(list(lst.names))))
        if run is not None:
            out.append(("run", run))
        return out

    def refused(name: str, held_list: object, run: bytes | None,
                lead: list[tuple[str, bytes]] | None = None,
                **values: object) -> ScreenAnswer:
        head = [("status", _dumps("refused"))] + (lead or []) + [
            ("token", b"null"), ("reason", _dumps(REASONS[name].format(**values)))]
        return _answer(REASON_STATUS[name], head + tail(held_list, run))

    try:
        req = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        req = None
    if not _valid(req):
        held_list = req.get("list_token") if isinstance(req, dict) else None
        return refused("bad_input", held_list if isinstance(held_list, str) else None, None)

    project, view, flt, part = req["project"], req["view"], req["filter"], req["part"]
    held_list = req["list_token"]
    lead: list[tuple[str, bytes]] = []

    if req["fallback"] and (project is None or project not in lst.names):
        if not lst.names:
            return _answer(200, [("status", _dumps("no_project")), ("token", b"null")]
                           + tail(held_list, None))
        project = lst.names[0]
        lead = [("project", _dumps(project))]

    if project not in lst.names:
        return refused("unknown_project", held_list, None, lead, project=project)
    p = published.projection(project)
    run = p.run if p is not None else RUN_NONE

    if view not in VIEWS:
        return refused("unknown_view", held_list, run, lead, view=view)
    if p is None:
        return _answer(200, [("status", _dumps("preparing"))] + lead + [("token", b"null")]
                       + tail(held_list, run))

    v: ViewProjection = p.views[view]
    if flt is not None and flt not in v.picks and flt not in v.selections:
        return refused("unknown_filter", held_list, run, lead, view=view, filter=flt)

    pick: str | None
    if flt is not None and flt in v.selections:
        head, rest = v.selections[flt]
        pick = None
    else:
        head, rest, pick = v.head, v.rest, flt
    parts: dict[str, Part] = {"head": head}
    if rest is not None:
        parts["rest"] = rest
    every = set(parts)

    held = req["held"]
    if held is not None and held["token"] == v.token:
        have = {"head"} if held["parts"] == "head" else every
        wanted = (every if part == "whole" else {part}) & every
        send = wanted - have
        if not send:
            return _answer(200, [("status", _dumps("unchanged"))] + lead
                           + [("token", _dumps(v.token))] + tail(held_list, run))
        complete = (send | have) >= every
    else:
        send = {"head"} if part == "head" else every
        complete = send >= every

    fields = [("status", _dumps("parts"))] + lead + [
        ("token", _dumps(v.token)), ("complete", b"true" if complete else b"false")]
    for name in ("head", "rest"):
        if name in send:
            fields.append((name, part_json(parts[name], pick)))
    return _answer(200, fields + tail(held_list, run))
