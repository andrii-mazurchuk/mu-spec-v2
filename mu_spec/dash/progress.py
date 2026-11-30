"""answer_progress, the Ship progress read at POST /dash/progress (S-421).

The second dashboard-only read. It takes, in one hold of the run registry's lock (the Ship part's
progress_view), the project's last run's view and its last recorded end point, and compares that
end point with the generation and marker of the published projection. It decodes no record, runs
no analysis, reads no projection bytes, never waits for a build, writes nothing and keeps nothing
per page. Its answer carries only the run's state: no list part, no screen part and no token.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import cast

from mu_spec.dash.projection import Published
from mu_spec.dash.read import REASON_STATUS, REASONS
from mu_spec.dash.runpart import in_progress, run_fields, run_id, run_part
from mu_spec.outside import Clock

PROGRESS_METHOD = "POST"
PROGRESS_PATH = "/dash/progress"
STATES = ("running", "finishing", "ended", "refused")
PROGRESS_BAD_INPUT = "the progress read takes an object with project and run"

EndPoint = tuple[int, str, int]
ProgressView = Callable[[str], tuple[Mapping[str, object] | None, EndPoint | None]]

_INPUT_KEYS = frozenset({"project", "run"})


@dataclass(frozen=True)
class ProgressAnswer:
    status: int
    body: bytes


def _dumps(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _answer(code: int, fields: list[tuple[str, bytes]]) -> ProgressAnswer:
    body = b"{" + b",".join(_dumps(k) + b":" + v for k, v in fields) + b"}"
    return ProgressAnswer(code, body)


def _refused(code: int, reason: str) -> ProgressAnswer:
    return _answer(code, [("state", _dumps("refused")), ("reason", _dumps(reason))])


def _valid(req: object) -> bool:
    return (isinstance(req, dict) and set(req) == _INPUT_KEYS
            and isinstance(req["project"], str)
            and (req["run"] is None or isinstance(req["run"], str)))


def published_includes(published: Published, project: str, end: EndPoint) -> bool:
    p = published.projection(project)
    return (p is not None and p.generation >= end[0]
            and p.marker[0] == end[1] and p.marker[1] >= end[2])


def answer_progress(published: Published, progress_view: ProgressView, nonce: str, clock: Clock,
                    body: bytes) -> ProgressAnswer:
    try:
        req = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        req = None
    if not _valid(req):
        return _refused(400, PROGRESS_BAD_INPUT)

    project, run = req["project"], req["run"]
    lst = published.project_list()
    if lst is None or project not in lst.names:
        return _refused(REASON_STATUS["unknown_project"],
                        REASONS["unknown_project"].format(project=project))

    view, end = progress_view(project)
    if view is not None and in_progress(view) and (
            run is None or run == run_id(nonce, cast(int, view["admitted"]))):
        elapsed = clock.now().timestamp() - cast(float, view["started_at"])
        return _answer(200, [("state", _dumps("running")), ("run", run_part(view, nonce)),
                             ("elapsed", _dumps(elapsed))])
    if end is None or published_includes(published, project, end):
        return _answer(200, [("state", _dumps("ended"))])
    last = _dumps(run_fields(view, nonce)) if view is not None and not in_progress(view) else b"null"
    return _answer(200, [("state", _dumps("finishing")), ("run", last)])
