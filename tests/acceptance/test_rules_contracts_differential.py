"""submit_amendment dry runs carry would_ship as the running unit's preview does (T-1050).

A differential test: neither unit is imported by this process. The harness is the acceptance convention
of tests/acceptance/test_refusal_catalogue.py: the inputs from S-782's acceptance_inputs fixture, failing
and never skipping; each unit started alone by S-692's start through the shared launch, the same healthy
variant and the build G on both, over its own copy restored from the staged store, stopped on every path;
tool calls at the method and path GET /tools lists; the GitHub stand-in a fresh instance per unit run,
recording every request. No person-only action is pressed and there is no 'cd-ship' fork: P's Ship log is
the acceptance copy's own, so the shipped previews run on an acceptance project itself. The source P, its
spec entry S0, the cited request and the slices each supersession tries are chosen on the running unit
alone, within 40 dry runs per project, and reused on the rebuilt one; then the whole sequence runs on the running unit
and, the copy restored, on the rebuilt unit, every answer compared call for call under the clock rule of
test_replayed_store_equals_running_unit. The 'cd-none' fork is seeded with an intent amendment citing its
own initiate request, so no preview citing that request originates.

(a) restates S0 preserving its interface: title and edges unchanged, ' (moved)' appended to its body, so
the graph stays sound and only S0's contract text moves.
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
    take,
    under,
)
from tests.acceptance.test_replay_identical import text_differs

ACTOR = "contracts-diff"
NONE = "cd-none"
SEED = {"entries": [{"layer": "I", "title": "cd seed"}]}
WOULD_SHIP_FIELDS = ["key", "number", "ship"]  # S-954's, mirrored: this process imports no mu_spec module
SHIP_KINDS = ("edit", "follow_up")
S_ID = re.compile(r"^S-\d+$")
A_ID = re.compile(r"^A-\d+$")
TRIES = 40  # the choice's dry runs per project, at most
SLICES = 3  # how many of get_spine's distinct slices a supersession tries
EXHAUSTED = f"{TRIES} dry runs spent"


class Exhausted(Precondition):
    """A project's dry runs are spent, or the choice found nothing: a store precondition failure, never a
    rebuild verdict."""


class Recorder(Unit):
    """A started unit whose answers are kept in order, (tool, status, body bytes), and whose actor is this
    test's wherever a tool declares one. The tool name is positional-only, so no tool argument (fork_project's
    'name') can collide with it. Answers are kept only while keep is set; with limit set, a dry run past
    limit raises Exhausted instead of being sent."""

    def __init__(self, call, fill, port: int):
        super().__init__(call, fill, port, {})
        self.answers: list[tuple[str, int, bytes]] = []
        self.keep = True
        self.limit: int | None = None
        self.dry_runs = 0

    def send(self, name: str, /, args: dict) -> tuple[int, bytes]:
        args = dict(args)
        spec = self.tools.get(name)
        if spec is not None and "actor" in spec.get("input_schema", {}).get("properties", {}):
            args.setdefault("actor", ACTOR)
        if name == "submit_amendment" and args.get("dry_run") is True:
            if self.limit is not None and self.dry_runs >= self.limit:
                raise Exhausted(EXHAUSTED)
            self.dry_runs += 1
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


def would_ship(answer: tuple[int, bytes]) -> object:
    doc = decode(answer[1])
    return doc.get("would_ship", "absent") if isinstance(doc, dict) else "absent"


def request_ids(doc: object) -> list[str]:
    """The 'id' of each item list_requests answers, in listed order (only post_request answers 'message_id')."""
    items = next((v for v in doc.values() if isinstance(v, list)), []) if isinstance(doc, dict) else []
    return [i["id"] for i in items if isinstance(i, dict) and isinstance(i.get("id"), str)]


class Project:
    """One project F as its own answers give it: E(x), its get_spine rows and slices, and the previews citing
    req. tried maps a supersession to the slices the running unit tried for it, in order, the last the one
    admitted (or the last tried); filled on the running unit and replayed on the rebuilt one. key names req in
    that map, for a request whose id each run makes afresh."""

    def __init__(self, unit: Recorder, name: str, req: str, tried: dict, key: str | None = None):
        self.unit, self.name, self.req, self.tried, self.key = unit, name, req, tried, key
        self.spine = decode(unit.ok("get_spine", {"project": name}))
        self.ids = [v for v in under(self.spine, "id") if isinstance(v, str)]
        slices = dict.fromkeys(v for v in under(self.spine, "slice") if isinstance(v, str))
        self.slices = list(slices)[:SLICES]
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
        """The preview of entry superseding x under Sl: no slice when get_spine names none; otherwise, of its
        first SLICES distinct slices in order, the first whose dry run is admitted. Each dry run is sent and
        kept; a supersession tried before replays the same slices, so both units see the same dry runs."""
        key = (self.name, x, self.key or self.req)
        if key not in self.tried:
            order: list = []
            for sl in self.slices or [None]:
                order.append(sl)
                answer = self.preview({"entries": [entry]} if sl is None else {"entries": [entry], "slice": sl})
                if admitted(answer):
                    break
            self.tried[key] = order
            return answer
        for sl in self.tried[key]:
            answer = self.preview({"entries": [entry]} if sl is None else {"entries": [entry], "slice": sl})
        return answer

    def a(self, s0: str) -> tuple[int, bytes]:
        e = self.E(s0)
        return self.superseding(s0, {"layer": "S", "supersedes": s0, "preserves_interface": True,
                                     "title": e["title"], "derives_from": e["derives_from"],
                                     "depends_on": e["depends_on"], "body": e["body"] + " (moved)"})

    def b(self) -> tuple[int, bytes]:
        return self.preview({"entries": [{"layer": "I", "title": "contracts untouched"}]})

    def c(self) -> tuple[int, bytes]:
        """B0 the first parent of F's first live 'A-' id: get_spine lists live entries only."""
        a0 = next((s for s in self.ids if A_ID.match(s)), None)
        if a0 is None:
            raise Precondition(f"{self.name}: get_spine names no live architecture entry")
        parents = self.E(a0).get("derives_from")
        if not isinstance(parents, list) or not parents:
            raise Precondition(f"{self.name}: {a0} derives from nothing")
        b0 = parents[0]
        return self.superseding(b0, {"layer": "B", "title": "contracts unsound",
                                     "derives_from": self.E(b0)["derives_from"], "supersedes": b0})


def choose(harness: Harness, tried: dict) -> tuple[str, str, str]:
    """(P, S0, req), with the slices tried left in tried: over the acceptance projects in sorted() order, each
    live unit of get_units(P) and each 'S-' entry S0 of it in order, req the first id of P's list_requests
    whose (a) is admitted; the first where (a)'s would_ship is non-empty and (c) is admitted with would_ship
    null. On the running unit alone, nothing kept, each dry run a try, at most TRIES per P; a P whose tries
    are spent is left for the next. None found fails naming the (P, S0) pairs tried."""
    unit = started(harness, "running")
    unit.keep = False
    unit.limit = TRIES
    pairs: list[tuple[str, str]] = []  # the (P, S0) pairs tried, in order
    seen: list[str] = []  # per candidate, what its dry runs answered, for the failure

    def outcome(answer: tuple[int, bytes]) -> str:
        shipped = would_ship(answer)
        return f"{answer[0]} admitted={admitted(answer)} would_ship=" + (
            f"[{len(shipped)}]" if isinstance(shipped, list) else repr(shipped))

    try:
        for p in unit.projects():
            unit.dry_runs = 0  # the budget is per project
            try:
                found = choose_in(unit, p, tried, pairs, seen, outcome)
            except Exhausted:
                seen.append(f"{p}: {EXHAUSTED}")
                continue
            if found is not None:
                return p, found[0], found[1]
    finally:
        harness.stop()
    raise Exhausted(f"store precondition: no movable shipped contract on the running unit; "
                    f"(P, S0) pairs tried {pairs!r}; answers {seen!r}")


def choose_in(unit: Recorder, p: str, tried: dict, pairs: list, seen: list[str], outcome) -> tuple[str, str] | None:
    """(S0, req) in one project P, or None when it has none; raises Exhausted once P's dry runs are spent."""
    units = decode(unit.ok("get_units", {"project": p}))
    live = units.get("live") if isinstance(units, dict) else None
    members = live.get("units") if isinstance(live, dict) else None
    members = members if isinstance(members, list) else []
    requests = request_ids(decode(unit.ok("list_requests", {"project": p})))
    project = Project(unit, p, "", tried)
    specs = [e for member in members if isinstance(member, dict)
             for e in member.get("entries", []) if isinstance(e, str) and S_ID.match(e)]
    for s0 in specs:
        pairs.append((p, s0))
        answer = None
        for req in requests:
            project.req = req
            try:
                answer = project.a(s0)
            except Exhausted:
                raise
            except Precondition:
                answer = None
                break
            if admitted(answer):
                break
            seen.append(f"{p} {s0} {req} (a) {outcome(answer)}")
            answer = None
        if answer is None:
            continue
        seen.append(f"{p} {s0} {project.req} (a) {outcome(answer)}")
        shipped = would_ship(answer)
        if not isinstance(shipped, list) or not shipped:
            continue
        try:
            unsound = project.c()
        except Exhausted:
            raise
        except Precondition as e:
            seen.append(f"{p} {s0} {project.req} (c) {e}")
            continue
        seen.append(f"{p} {s0} {project.req} (c) {outcome(unsound)}")
        if admitted(unsound) and would_ship(unsound) is None:
            return s0, project.req
    return None


def run_unit(harness: Harness, label: str, source: str, s0: str, req: str, tried: dict) -> dict:
    out: dict = {}
    unit = started(harness, label)
    w0 = harness.restored_at
    try:
        rid = take(decode(unit.ok("post_request", {"type": "initiate", "title": "contracts diff", "project": NONE})),
                   ("message_id", "msg-"))
        unit.ok("fork_project", {"project": source, "name": NONE, "in_response_to": rid})
        unit.ok("submit_amendment", {"project": NONE, "in_response_to": rid, **SEED})
        none = Project(unit, NONE, rid, tried, key="initiate")
        out["none_b"] = none.b()
        out["none_c"] = none.c()
        n0 = len(harness.standin.log())
        p = Project(unit, source, req, tried)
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
    tried: dict = {}
    runs = {}
    try:
        source, s0, req = choose(harness, tried)
        record_property("source", f"{source} {s0} {req} {tried.get((source, s0, req))}")
        print(f"contracts diff source: {source}, S0 {s0}, req {req}, slices {tried.get((source, s0, req))!r}")
        for label in ("running", "rebuilt"):
            runs[label] = run_unit(harness, label, source, s0, req, tried)
    finally:
        harness.stop()
    run, reb = runs["running"], runs["rebuilt"]

    # 3. preconditions on the running unit
    for name in ("none_b", "none_c", "p_a", "p_b", "p_c"):
        assert run[name][0] == 200, f"running unit: preview {name} answered {run[name][0]}: {run[name][1]!r}"
    for name in ("none_b", "none_c"):
        doc = decode(run[name][1])
        assert isinstance(doc, dict) and "would_ship" in doc and doc["would_ship"] == [], \
            f"{NONE}: ({name[-1]})'s would_ship is not []: {doc!r}"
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
