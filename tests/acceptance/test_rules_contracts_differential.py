"""submit_amendment dry runs carry would_ship as the running unit's preview does (T-854).

A differential test: neither unit is imported by this process. The harness is the acceptance convention
of tests/acceptance/test_refusal_catalogue.py: the inputs from S-782's acceptance_inputs fixture; each
unit started alone by S-692's start through the shared launch, the same healthy variant and the build G
on both, over its own copy restored from the staged store, stopped on every path; tools only, at the
method and path GET /tools lists; the GitHub stand-in a fresh instance per unit run, recording every
request. No person-only action is pressed: the shipped state is the acceptance copy's own Ship log, so
the shipped previews run on an acceptance project itself, and a dry run writes nothing. The source P, its
spec entry S0 and the cited request are chosen on the running unit alone; then the whole sequence runs on
the running unit and, the copy restored, on the rebuilt unit, every answer compared call for call under
the clock rule of test_replayed_store_equals_running_unit. The 'cd-none' fork is seeded with an intent
amendment citing its own initiate request, so no preview citing that request originates.
"""

import re
import time
from pathlib import Path

from tests.acceptance.test_refusal_catalogue import (
    Harness,
    Precondition,
    Unit,
    action_routes,
    conftest_of,
    decode,
    objects,
    strings,
    take,
    under,
)
from tests.acceptance.test_replay_identical import text_differs

ACTOR = "contracts-diff"
NONE = "cd-none"
SEED = {"entries": [{"layer": "I", "title": "cd seed"}]}
WOULD_SHIP_FIELDS = ["key", "number", "ship"]  # S-753's, mirrored: this process imports no mu_spec module
SHIP_KINDS = ("edit", "follow_up")
S_ID = re.compile(r"^S-\d+$")
A_ID = re.compile(r"^A-\d+$")
MESSAGE_ID = re.compile(r"^msg-\d+$")
REQUESTS = 10  # how many of P's requests the choice tries as the cited one


class Recorder(Unit):
    """A started unit whose answers are kept in order, (label, status, body bytes), and whose actor is
    this test's wherever a tool declares one. The tool name is positional-only, so no tool argument
    (fork_project's 'name') can collide with it."""

    def __init__(self, call, fill, port: int, routes: dict):
        super().__init__(call, fill, port, routes)
        self.answers: list[tuple[str, int, bytes]] = []
        self.keep = True

    def send(self, name: str, /, args: dict) -> tuple[int, bytes]:
        args = dict(args)
        spec = self.tools.get(name)
        if spec is not None and "actor" in spec.get("input_schema", {}).get("properties", {}):
            args.setdefault("actor", ACTOR)
        status, raw = super().send(name, args)
        if self.keep:
            self.answers.append((name, status, raw))
        return status, raw


def started(harness: Harness, label: str, routes) -> Recorder:
    unit = harness.start(label)
    conftest = conftest_of(harness.inputs)
    return Recorder(conftest.call, conftest.fill, unit.port, routes)


def admitted(answer: tuple[int, bytes]) -> bool:
    doc = decode(answer[1])
    return answer[0] == 200 and isinstance(doc, dict) and doc.get("admitted") is True


class Project:
    """One project F as its own answers give it: E(x), and the three previews citing req."""

    def __init__(self, unit: Recorder, name: str, req: str):
        self.unit, self.name, self.req = unit, name, req
        self._entries: dict[str, dict] = {}

    def E(self, x: str) -> dict:
        if x not in self._entries:
            doc = decode(self.unit.ok("get_entry", {"project": self.name, "id": x}))
            if not isinstance(doc, dict):
                raise Precondition(f"{self.name}: get_entry {x} is no object")
            self._entries[x] = doc
        return self._entries[x]

    def preview(self, amendment: dict) -> tuple[int, bytes]:
        return self.unit.send("submit_amendment",
                              {"project": self.name, "in_response_to": self.req, "dry_run": True, **amendment})

    def superseding(self, x: str, entry: dict) -> tuple[int, bytes]:
        own = self.E(x).get("slice")
        return self.preview({"entries": [entry]} if own is None else {"entries": [entry], "slice": own})

    def a(self, s0: str) -> tuple[int, bytes]:
        e = self.E(s0)
        return self.superseding(s0, {"layer": "S", "title": e["title"] + " (moved)", "derives_from": e["derives_from"],
                                     "body": "A changed contract for this unit.", "supersedes": s0})

    def b(self) -> tuple[int, bytes]:
        return self.preview({"entries": [{"layer": "I", "title": "contracts untouched"}]})

    def c(self) -> tuple[int, bytes]:
        spine = decode(self.unit.ok("get_spine", {"project": self.name}))
        a0 = next((s for s in strings(spine) if A_ID.match(s)), None)
        if a0 is None:
            raise Precondition(f"{self.name}: get_spine names no architecture entry")
        parents = self.E(a0).get("derives_from")
        if not isinstance(parents, list) or not parents:
            raise Precondition(f"{self.name}: {a0} derives from nothing")
        b0 = parents[0]
        return self.superseding(b0, {"layer": "B", "title": "contracts unsound",
                                     "derives_from": self.E(b0)["derives_from"], "supersedes": b0})


def shipped_list(answer: tuple[int, bytes]) -> bool:
    doc = decode(answer[1])
    return admitted(answer) and isinstance(doc.get("would_ship"), list) and bool(doc["would_ship"])


def message_ids(doc: object) -> list[str]:
    """The listed requests' message ids, in listed order: post_request answers one as 'message_id', the
    running unit's list_requests carries it as each request's 'id'."""
    found = [v for v in under(doc, "message_id") if isinstance(v, str)]
    found += [o["id"] for o in objects(doc) if isinstance(o.get("id"), str) and MESSAGE_ID.match(o["id"])]
    return list(dict.fromkeys(found))


def choose(harness: Harness, routes) -> tuple[str, str, str]:
    """(P, S0, req): over the acceptance projects in sorted() order, each live unit carrying a spec entry
    (S0 its first), each of P's first REQUESTS requests as req, the first whose preview (a) is admitted with
    a non-empty would_ship; on the running unit alone, nothing recorded."""
    unit = started(harness, "running", routes)
    unit.keep = False
    seen: dict[str, list] = {}  # per project, the tries and a digest of their answers, for the failure
    try:
        for p in unit.projects():
            units = decode(unit.ok("get_units", {"project": p}))
            live = units.get("live") if isinstance(units, dict) else None
            members = live.get("units") if isinstance(live, dict) else None
            requests = message_ids(decode(unit.ok("list_requests", {"project": p})))[:REQUESTS]
            for member in members if isinstance(members, list) else []:
                s0 = next((e for e in member.get("entries", []) if isinstance(e, str) and S_ID.match(e)), None)
                if s0 is None:
                    continue
                for req in requests:
                    answer = Project(unit, p, req).a(s0)
                    if shipped_list(answer):
                        return p, s0, req
                    doc = decode(answer[1])
                    tries = seen.setdefault(p, [])
                    tries.append((s0, req, answer[0], {k: doc.get(k) for k in ("admitted", "reason", "error",
                                                                                "would_ship") if k in doc}
                                  if isinstance(doc, dict) else answer[1][:200]))
                    if len(tries) <= 3:
                        print(f"contracts diff try on {p}: {tries[-1]!r}"[:600], flush=True)
            seen.setdefault(p, []).insert(0, f"{len(members or [])} live unit(s), {len(requests)} request(s)")
    finally:
        harness.stop()
    digest = {p: tries[:4] for p, tries in seen.items()}
    raise AssertionError("precondition: no acceptance project, live unit and request give an admitted (a) "
                         f"with a non-empty would_ship on the running unit; the first tries {digest!r}")


def run_unit(harness: Harness, label: str, routes, source: str, s0: str, req: str) -> dict:
    out: dict = {}
    unit = started(harness, label, routes)
    w0 = harness.restored_at
    try:
        rid = take(decode(unit.ok("post_request", {"type": "initiate", "title": "contracts diff", "project": NONE})),
                   ("message_id", "msg-"))
        unit.ok("fork_project", {"project": source, "name": NONE, "in_response_to": rid})
        unit.ok("submit_amendment", {"project": NONE, "in_response_to": rid, **SEED})
        none = Project(unit, NONE, rid)
        out["none_b"] = none.b()
        out["none_c"] = none.c()
        n0 = len(harness.standin.log())
        p = Project(unit, source, req)
        out["p_a"] = p.a(s0)
        out["p_b"] = p.b()
        out["p_c"] = p.c()
        out["counts"] = (n0, len(harness.standin.log()))
    finally:
        harness.stop()
    out["window"] = (w0, time.time())
    out["answers"] = unit.answers
    return out


def test_would_ship_matches_running_unit(acceptance_inputs, tmp_path, record_property):
    routes = action_routes(acceptance_inputs.rebuilt_install)
    root = Path(tmp_path) / "check"
    root.mkdir()
    harness = Harness(acceptance_inputs, root)
    runs = {}
    try:
        source, s0, req = choose(harness, routes)
        record_property("source", f"{source} {s0} {req}")
        print(f"contracts diff source: {source}, S0 {s0}, req {req}")
        for label in ("running", "rebuilt"):
            runs[label] = run_unit(harness, label, routes, source, s0, req)
    finally:
        harness.stop()
    run, reb = runs["running"], runs["rebuilt"]

    # 3. preconditions on the running unit
    for name in ("none_b", "none_c", "p_a", "p_b", "p_c"):
        assert run[name][0] == 200, f"running unit: preview {name} answered {run[name][0]}: {run[name][1]!r}"
    for name in ("none_b", "none_c"):
        doc = decode(run[name][1])
        assert isinstance(doc, dict) and "would_ship" in doc and doc["would_ship"] == [], \
            f"{NONE}: {name}'s would_ship is not []: {doc!r}"
    p_a = decode(run["p_a"][1])["would_ship"]
    assert isinstance(p_a, list) and p_a, f"{source}: (a)'s would_ship is not a non-empty list: {p_a!r}"
    for item in p_a:
        assert isinstance(item, dict) and list(item) == WOULD_SHIP_FIELDS, item
        assert item["ship"] in SHIP_KINDS, item
    p_b = decode(run["p_b"][1])
    assert "would_ship" in p_b and p_b["would_ship"] == [], run["p_b"]
    p_c = decode(run["p_c"][1])
    assert "would_ship" in p_c and p_c["would_ship"] is None, run["p_c"]

    # 4. reported: (a)'s 'ship' values on the running unit
    ships = [item["ship"] for item in p_a]
    record_property("would_ship_kinds", ships)
    print(f"running unit, (a) on {source}: ship {ships!r}")

    # 1. every answer agrees, call for call, under the clock rule
    wr, wb = run["window"], reb["window"]
    for i, (a, b) in enumerate(zip(run["answers"], reb["answers"])):
        assert a[0] == b[0], f"call {i}: the running unit made {a[0]}, the rebuilt {b[0]}"
        assert a[1] == b[1], f"call {i} ({a[0]}): status {a[1]} (running) vs {b[1]} (rebuilt): {a[2]!r} {b[2]!r}"
        found = text_differs(a[2], b[2], wr, wb)
        assert found is None, f"call {i} ({a[0]}): first difference at {found}: {a[2]!r} vs {b[2]!r}"
    assert len(reb["answers"]) == len(run["answers"]), (len(run["answers"]), len(reb["answers"]))

    # 2. no preview reaches GitHub
    for label, r in runs.items():
        n0, n1 = r["counts"]
        assert n1 == n0, f"{label}: the previews on {source} sent {n1 - n0} request(s) to the stand-in"
