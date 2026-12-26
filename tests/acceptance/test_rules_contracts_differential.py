"""submit_amendment dry runs carry would_ship as the running unit's preview does (T-889).

A differential test: neither unit is imported by this process. The harness is the acceptance convention
of tests/acceptance/test_refusal_catalogue.py: the inputs from S-782's acceptance_inputs fixture, failing
and never skipping; each unit started alone by S-692's start through the shared launch, the same healthy
variant and the build G on both, over its own copy restored from the staged store, stopped on every path;
tool calls only, at the method and path GET /tools lists; the GitHub stand-in a fresh instance per unit
run, recording every request. No person-only action is pressed: forks have no Ship log, so the shipped
state is the acceptance copy's own and the shipped previews run on an acceptance project itself. The
source P, its spec entry S0, the cited request and every slice a supersession names are chosen on the
running unit alone and reused on the rebuilt one; then the whole sequence runs on the running unit and,
the copy restored, on the rebuilt unit, every answer compared call for call under the clock rule of
test_replayed_store_equals_running_unit. The 'cd-none' fork is seeded with an intent amendment citing its
own initiate request, so no preview citing that request originates.
"""

import re
import time
from pathlib import Path

from tests.acceptance.test_refusal_catalogue import (
    Harness,
    Precondition,
    Unit,
    conftest_of,
    decode,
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
REQUESTS = 10  # how many of P's listed requests the choice tries as the cited one


class Recorder(Unit):
    """A started unit whose answers are kept in order, (tool, status, body bytes), and whose actor is this
    test's wherever a tool declares one. The tool name is positional-only, so no tool argument (fork_project's
    'name') can collide with it. Answers are kept only while keep is set."""

    def __init__(self, call, fill, port: int):
        super().__init__(call, fill, port, {})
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


def started(harness: Harness, label: str) -> Recorder:
    unit = harness.start(label)
    conftest = conftest_of(harness.inputs)
    return Recorder(conftest.call, conftest.fill, unit.port)


def admitted(answer: tuple[int, bytes]) -> bool:
    doc = decode(answer[1])
    return answer[0] == 200 and isinstance(doc, dict) and doc.get("admitted") is True


def shipping(answer: tuple[int, bytes]) -> bool:
    """Admitted, with a non-empty would_ship list."""
    doc = decode(answer[1])
    return admitted(answer) and isinstance(doc.get("would_ship"), list) and bool(doc["would_ship"])


def request_ids(doc: object) -> list[str]:
    """The 'id' of each item list_requests answers, in listed order (only post_request answers 'message_id')."""
    items = next((v for v in doc.values() if isinstance(v, list)), []) if isinstance(doc, dict) else []
    return [i["id"] for i in items if isinstance(i, dict) and isinstance(i.get("id"), str)]


class Project:
    """One project F as its own answers give it: E(x), its get_spine slices, and the previews citing req.
    chosen maps a supersession to the slice the running unit chose for it, filled on the running unit and
    reused on the rebuilt one."""

    def __init__(self, unit: Recorder, name: str, req: str, chosen: dict):
        self.unit, self.name, self.req, self.chosen = unit, name, req, chosen
        self.spine = decode(unit.ok("get_spine", {"project": name}))
        self.slices = list(dict.fromkeys(v for v in under(self.spine, "slice") if isinstance(v, str)))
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
        """The preview of entry superseding x under Sl: no slice when get_spine names none; the slice chosen
        before for this supersession; otherwise the first get_spine slice, in first-appearance order, whose
        dry run is admitted, searched with nothing recorded and its answer then recorded once."""
        key = (self.name, x, self.req)
        if not self.slices:
            self.chosen[key] = None
        if key in self.chosen:
            sl = self.chosen[key]
            return self.preview({"entries": [entry]} if sl is None else {"entries": [entry], "slice": sl})
        keep, self.unit.keep = self.unit.keep, False
        try:
            for sl in self.slices:
                answer = self.preview({"entries": [entry], "slice": sl})
                if admitted(answer):
                    self.chosen[key] = sl
                    break
            else:
                raise Precondition(f"{self.name}: no get_spine slice admits the preview superseding {x}")
        finally:
            self.unit.keep = keep
        if keep:
            self.unit.answers.append(("submit_amendment", *answer))
        return answer

    def a(self, s0: str) -> tuple[int, bytes]:
        e = self.E(s0)
        return self.superseding(s0, {"layer": "S", "title": e["title"] + " (moved)", "derives_from": e["derives_from"],
                                     "body": "A changed contract for this unit.", "supersedes": s0})

    def b(self) -> tuple[int, bytes]:
        return self.preview({"entries": [{"layer": "I", "title": "contracts untouched"}]})

    def c(self) -> tuple[int, bytes]:
        a0 = next((s for s in strings(self.spine) if A_ID.match(s)), None)
        if a0 is None:
            raise Precondition(f"{self.name}: get_spine names no architecture entry")
        parents = self.E(a0).get("derives_from")
        if not isinstance(parents, list) or not parents:
            raise Precondition(f"{self.name}: {a0} derives from nothing")
        b0 = parents[0]
        return self.superseding(b0, {"layer": "B", "title": "contracts unsound",
                                     "derives_from": self.E(b0)["derives_from"], "supersedes": b0})


def choose(harness: Harness, chosen: dict) -> tuple[str, str, str]:
    """(P, S0, req), with Sl left in chosen: over the acceptance projects in sorted() order, each live unit of
    get_units(P) carrying a spec entry (S0 its first), each of the first REQUESTS ids P's list_requests items
    carry as req, the first whose preview (a) answers 200, admitted, with a non-empty would_ship; on the
    running unit alone, nothing recorded."""
    unit = started(harness, "running")
    unit.keep = False
    tried: dict[str, str] = {}  # per project, what was tried, for the failure
    try:
        for p in unit.projects():
            units = decode(unit.ok("get_units", {"project": p}))
            live = units.get("live") if isinstance(units, dict) else None
            members = live.get("units") if isinstance(live, dict) else None
            members = members if isinstance(members, list) else []
            requests = request_ids(decode(unit.ok("list_requests", {"project": p})))[:REQUESTS]
            spec_units = 0
            project = Project(unit, p, "", chosen)
            for member in members:
                s0 = next((e for e in member.get("entries", []) if isinstance(e, str) and S_ID.match(e)), None)
                if s0 is None:
                    continue
                spec_units += 1
                for req in requests:
                    project.req = req
                    try:
                        answer = project.a(s0)
                    except Precondition:
                        continue
                    if shipping(answer):
                        return p, s0, req
                    chosen.pop((p, s0, req), None)
            tried[p] = f"{len(members)} live unit(s), {spec_units} with a spec entry, {len(requests)} request(s)"
    finally:
        harness.stop()
    raise AssertionError("precondition: no acceptance project, live unit, request and slice give an admitted (a) "
                         f"with a non-empty would_ship on the running unit; tried {tried!r}")


def run_unit(harness: Harness, label: str, source: str, s0: str, req: str, chosen: dict) -> dict:
    out: dict = {}
    unit = started(harness, label)
    w0 = harness.restored_at
    try:
        rid = take(decode(unit.ok("post_request", {"type": "initiate", "title": "contracts diff", "project": NONE})),
                   ("message_id", "msg-"))
        unit.ok("fork_project", {"project": source, "name": NONE, "in_response_to": rid})
        unit.ok("submit_amendment", {"project": NONE, "in_response_to": rid, **SEED})
        none = Project(unit, NONE, rid, chosen)
        out["none_b"] = none.b()
        out["none_c"] = none.c()
        n0 = len(harness.standin.log())
        p = Project(unit, source, req, chosen)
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
    root = Path(tmp_path) / "check"
    root.mkdir()
    harness = Harness(acceptance_inputs, root)
    chosen: dict = {}
    runs = {}
    try:
        source, s0, req = choose(harness, chosen)
        record_property("source", f"{source} {s0} {req} {chosen.get((source, s0, req))}")
        print(f"contracts diff source: {source}, S0 {s0}, req {req}, slice {chosen.get((source, s0, req))!r}")
        for label in ("running", "rebuilt"):
            runs[label] = run_unit(harness, label, source, s0, req, chosen)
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
    p_a = decode(run["p_a"][1]).get("would_ship")
    assert isinstance(p_a, list) and p_a, f"{source}: (a)'s would_ship is not a non-empty list: {p_a!r}"
    for item in p_a:
        assert isinstance(item, dict) and list(item) == WOULD_SHIP_FIELDS, item
        assert item["ship"] in SHIP_KINDS, item
    p_b = decode(run["p_b"][1])
    assert isinstance(p_b, dict) and "would_ship" in p_b and p_b["would_ship"] == [], run["p_b"]
    p_c = decode(run["p_c"][1])
    assert isinstance(p_c, dict) and "would_ship" in p_c and p_c["would_ship"] is None, run["p_c"]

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
