"""The issue read: list_issues, answered from the held store-wide issue log.

An issue's current state is the last line for its identifier, in the order identifiers first appear,
filtered to the project as the running unit filters it; like the running unit, it reads no project
record, so a project with no issues answers an empty list whether or not it exists.
"""

from __future__ import annotations

from collections.abc import Mapping

from mu_spec.reads.graph import answer, issue_json, issues
from mu_spec.refusals import CheckContext
from mu_spec.writer import Outcome


def list_issues(runtime, args: Mapping[str, object]) -> Outcome:
    def form(ctx: CheckContext) -> dict:
        rows = issues(runtime.store.read_issues(), project=ctx.project, status=ctx.args.get("status"),
                      target_slice=ctx.args.get("slice"))
        return {"project": ctx.project, "issues": [issue_json(i) for i in rows]}

    return answer(runtime, args, (), form, held=False)
