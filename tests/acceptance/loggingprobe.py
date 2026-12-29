"""The probe history of Harness recording, tests.acceptance.loggingprobe (S-923).

The seed of loggingworld followed by a B deriving from the seed's I, a B deriving from nothing and an
issue raised on the I. The id the seed gives, which calls are admitted and raise_issue's input names are
wire facts settled on the running unit by this unit's own tests; the 'exactly one dropped' count under
KTH_SETTING follows from one mutation record per POST and the fault being set before call KTH_AT is sent.
"""

import json

from tests.acceptance.loggingworld import (
    FIRST_MESSAGE,
    WORLD_ACTOR,
    WORLD_PROJECT,
    history,
    seed_calls,
    world_call,
)
from unitcheck.runs import CallResult, ReplayHistory, RunSetting

SEED_I = "I-01"   # the id the seed amendment's one I entry is given on an empty store
PROBE_ROLES = ("post", "create", "seed", "derived_b", "orphan_b", "issue")   # PROBE_HISTORY's calls, index for index


def index_of(role: str) -> int:
    return PROBE_ROLES.index(role)


PROBE_HISTORY: ReplayHistory = history("logging-probe", seed_calls() + (
    world_call("submit_amendment", project=WORLD_PROJECT, in_response_to=FIRST_MESSAGE, actor=WORLD_ACTOR,
               entries=[{"layer": "B", "title": "lw-b", "derives_from": [SEED_I]}]),
    world_call("submit_amendment", project=WORLD_PROJECT, in_response_to=FIRST_MESSAGE, actor=WORLD_ACTOR,
               entries=[{"layer": "B", "title": "lw-orphan"}]),
    world_call("raise_issue", project=WORLD_PROJECT, target=SEED_I, kind="additive", claim="lw-claim",
               raised_by=WORLD_ACTOR, actor=WORLD_ACTOR),
))
KTH_AT = index_of("derived_b")   # the call before whose send 'kth' 1 is set
KTH_SETTING = RunSetting("kth_probe", faults=((KTH_AT, "kth", 1), (KTH_AT + 1, "off", None)))


def created_ids(result: CallResult) -> tuple[str, ...]:
    """The 'created' list of a 2xx answer whose body is an object holding a list of str; otherwise ()."""
    if result.status is None or not 200 <= result.status < 300:
        return ()
    try:
        doc = json.loads(result.body)
    except ValueError:
        return ()
    created = doc.get("created") if isinstance(doc, dict) else None
    if not isinstance(created, list) or not all(isinstance(x, str) for x in created):
        return ()
    return tuple(created)
