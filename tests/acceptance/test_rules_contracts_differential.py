"""submit_amendment dry runs carry would_ship as the running unit's preview does (T-837).

A differential test: neither unit is imported by this process. The harness is that of
test_corrupt_store_refusals_differential, imported from tests/acceptance/test_refusal_catalogue.py: the
inputs from S-655's acceptance_inputs fixture; each unit started alone by S-692's start through the
shared launch, the same healthy variant and the build G on both, over its own copy restored from the
staged store; tools at the method and path GET /tools lists, person-only actions at the route the
dashboard's route table declares (rollback_tickets at the running unit's declared route); the GitHub
stand-in a fresh instance per unit run, answering both units alike for 'o/r' and recording every
request. The whole sequence runs on the running unit, then, the copy restored, on the rebuilt unit;
every answer is compared call for call under the clock rule of test_replayed_store_equals_running_unit.
Each fork is seeded with an intent amendment citing its own initiate request, so no preview citing that
request originates. Values (the first spec and architecture entries, the cited request) come from each
unit's own answers; a slice the running unit had to search for is reused on the rebuilt unit. Modules
under test are imported inside the test, so a module not yet written fails only the tests that need it.
"""

import re
import time
from pathlib import Path

from tests.acceptance.test_refusal_catalogue import (
    CALL_TABLE,
    G,
    Harness,
    Precondition,
    Unit,
    action_routes,
    conftest_of,
    decode,
    message,
    pattern,
    strings,
    take,
    under,
)
from tests.acceptance.test_replay_identical import text_differs

ACTOR = "contracts-diff"
PROBE = "cd-probe"
PROBE_MODULE = "cd/probe.py"
NONE = "cd-none"
SHIP = "cd-ship"
MODULE = "cd/m.py"
REPO = "o/r"
SEED = {"entries": [{"layer": "I", "title": "cd seed"}]}
WOULD_SHIP_FIELDS = ["key", "number", "ship"]  # S-753's, mirrored: this process imports no mu_spec module
SHIP_KINDS = ("edit", "follow_up")
S_ID = re.compile(r"^S-\d+$")
A_ID = re.compile(r"^A-\d+$")
PER_UNIT_S = 5.0  # the Ship wait's allowance per cut unit, over the paced writes of its issue


class Recorder(Unit):
    """A started unit whose answers are kept in order, (label, status, body bytes), and whose actor is
    this test's wherever a tool declares one."""

    def __init__(self, call, fill, port: int, routes: dict):
        super().__init__(call, fill, port, routes)
        self.answers: list[tuple[str, int, bytes]] = []

    def send(self, name: str, args: dict, keep: bool = True) -> tuple[int, bytes]:
        args = dict(args)
        spec = self.tools.get(name)
        if spec is not None and "actor" in spec.get("input_schema", {}).get("properties", {}):
            args.setdefault("actor", ACTOR)
        status, raw = super().send(name, args)
        if keep:
            self.answers.append((name, status, raw))
        return status, raw


def files_under(d: Path) -> dict[str, bytes]:
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


def lines_of(data: bytes) -> list[bytes]:
    return [piece for piece in data.split(b"\n") if piece]


def admitted(answer: tuple[int, bytes]) -> bool:
    doc = decode(answer[1])
    return answer[0] == 200 and isinstance(doc, dict) and doc.get("admitted") is True


def first_id(raw: bytes, id_pattern: re.Pattern) -> str | None:
    return next((s for s in strings(decode(raw)) if id_pattern.match(s)), None)


def started(harness: Harness, label: str, routes) -> Recorder:
    unit = harness.start(label)
    conftest = conftest_of(harness.inputs)
    return Recorder(conftest.call, conftest.fill, unit.port, routes)


def fork(unit: Recorder, source: str, name: str) -> str:
    """Fork name of source citing a new initiate request, then the seed citing that request, committed;
    req(F), the request's id."""
    rid = take(decode(unit.ok("post_request", {"type": "initiate", "title": "contracts diff", "project": name})),
               ("message_id", "msg-"))
    unit.ok("fork_project", {"project": source, "name": name, "in_response_to": rid})
    unit.ok("submit_amendment", {"project": name, "in_response_to": rid, **SEED})
    return rid


def choose_source(harness: Harness, routes) -> str:
    """P: the first acceptance project, in sorted() order, whose fork, after its seed, admits declare_module
    of PROBE_MODULE implementing its first spec entry followed by the cut, on the running unit over a
    restored copy per try. The candidates are the acceptance store's project folders, so no unit is started
    only to list them; a folder that is no project fails its fork and is passed over."""
    projects = sorted(p.name for p in Path(harness.inputs.pristine_projects).iterdir() if p.is_dir())
    for candidate in projects:
        unit = started(harness, "running", routes)
        try:
            fork(unit, candidate, PROBE)
            s0 = first_id(unit.ok("get_spine", {"project": PROBE}), S_ID)
            if s0 is None:
                continue
            unit.ok("declare_module", {"project": PROBE, "path": PROBE_MODULE, "implements": [s0]})
            unit.ok("cut_units", {"project": PROBE})
            return candidate
        except Precondition:
            continue
        finally:
            harness.stop()
    raise AssertionError(f"no acceptance project's seeded fork admits declare_module of {PROBE_MODULE!r} and a cut")


class Fork:
    """The values one fork's own answers give: S0, A0, E(x), the slices and req(F)."""

    def __init__(self, unit: Recorder, name: str, req: str):
        self.unit, self.name, self.req = unit, name, req
        spine_raw = unit.ok("get_spine", {"project": name})
        spine = decode(spine_raw)
        self.S0 = first_id(spine_raw, S_ID)
        self.A0 = first_id(spine_raw, A_ID)
        if self.S0 is None or self.A0 is None:
            raise Precondition(f"{name}: get_spine names no spec or no architecture entry")
        self.slices = list(dict.fromkeys(v for v in under(spine, "slice") if isinstance(v, str)))
        self._entries: dict[str, dict] = {}

    def E(self, x: str) -> dict:
        if x not in self._entries:
            doc = decode(self.unit.ok("get_entry", {"project": self.name, "id": x}))
            if not isinstance(doc, dict):
                raise Precondition(f"{self.name}: get_entry {x} is no object")
            self._entries[x] = doc
        return self._entries[x]

    def preview(self, amendment: dict, keep: bool = True) -> tuple[int, bytes]:
        body = {"project": self.name, "in_response_to": self.req, "dry_run": True, **amendment}
        return self.unit.send("submit_amendment", body, keep=keep)

    def sliced(self, x: str, entry: dict, chosen: dict, key: str) -> tuple[int, bytes]:
        """The preview of entry superseding x, under x's own slice when E(x) names one; otherwise the first
        slice the running unit admits (chosen, filled on the running unit and reused on the rebuilt one)."""
        own = self.E(x).get("slice")
        if own is not None:
            return self.preview({"entries": [entry], "slice": own})
        if key in chosen:
            return self.preview({"entries": [entry], "slice": chosen[key]})
        for sl in self.slices:
            answer = self.preview({"entries": [entry], "slice": sl}, keep=False)
            if admitted(answer):
                chosen[key] = sl
                self.unit.answers.append(("submit_amendment", *answer))
                return answer
        raise Precondition(f"{self.name}: no slice admits the preview superseding {x}")

    @staticmethod
    def b() -> dict:
        return {"entries": [{"layer": "I", "title": "contracts untouched"}]}

    def a(self, chosen: dict) -> tuple[int, bytes]:
        e = self.E(self.S0)
        entry = {"layer": "S", "title": e["title"] + " (moved)", "derives_from": e["derives_from"],
                 "body": "A changed contract for this unit.", "supersedes": self.S0}
        return self.sliced(self.S0, entry, chosen, f"{self.name}:a")

    def c(self, chosen: dict) -> tuple[int, bytes]:
        derives = self.E(self.A0).get("derives_from")
        if not isinstance(derives, list) or not derives:
            raise Precondition(f"{self.name}: {self.A0} derives from nothing")
        b0 = derives[0]
        entry = {"layer": "B", "title": "contracts unsound", "derives_from": self.E(b0)["derives_from"],
                 "supersedes": b0}
        return self.sliced(b0, entry, chosen, f"{self.name}:c")


def run_unit(harness: Harness, label: str, routes, root: Path, source: str, chosen: dict) -> dict:
    from startcheck.runner import STORE

    PL = root / STORE / "projects"
    out: dict = {}
    unit = started(harness, label, routes)
    w0 = harness.restored_at
    try:
        # 1. a fork with no Ship log
        none = Fork(unit, NONE, fork(unit, source, NONE))
        out["none_b"] = none.preview(none.b())
        out["none_c"] = none.c(chosen)

        # 2. a fork with a shipped unit
        ship = Fork(unit, SHIP, fork(unit, source, SHIP))
        unit.ok("declare_module", {"project": SHIP, "path": MODULE, "implements": [ship.S0]})
        cut = decode(unit.ok("cut_units", {"project": SHIP}))
        units = cut.get("units") if isinstance(cut, dict) else None
        # the running unit paces every GitHub write by a second (mu_spec/github.py DEFAULT_PACE), so a press
        # or a rollback over a large cut runs for minutes: the wait's bound grows with the cut
        within = 60.0 + PER_UNIT_S * (len(units) if isinstance(units, list) else 0)
        plain = set(files_under(PL / NONE))
        new = [rel for rel in files_under(PL / SHIP) if rel not in plain]
        if len(new) != 1:
            raise Precondition(f"{SHIP}: the cut left {new!r} beside the plain fork's files")
        cut_log = new[0]
        unit.ok("set_repo", {"project": SHIP, "repo": REPO})
        unit.ok("emit_tickets", {"project": SHIP, "build": G})

        def wait(count: int, only: str | None = None) -> str:
            deadline = time.monotonic() + within
            while time.monotonic() < deadline:
                for rel, data in files_under(PL / SHIP).items():
                    if rel in plain or rel == cut_log or (only is not None and rel != only):
                        continue
                    if data.endswith(b"\n") and len(lines_of(data)) == count:
                        return rel
                time.sleep(0.2)
            seen = {rel: len(lines_of(data)) for rel, data in files_under(PL / SHIP).items() if rel not in plain}
            raise Precondition(f"{SHIP}: no Ship log with {count} line(s) appeared within {within:.0f} s"
                               + (f" at {only}" if only else "")
                               + f"; new files and their lines {seen!r}, {len(harness.standin.log())} stand-in"
                               f" request(s), the last answers {[a[:2] for a in unit.answers[-3:]]!r}")

        emitted = wait(1)
        n0 = len(harness.standin.log())
        out["ship_a"] = ship.a(chosen)
        out["ship_b"] = ship.preview(ship.b())
        out["ship_c"] = ship.c(chosen)
        n1 = len(harness.standin.log())

        # 3. a rollback, then (a) again
        running = pattern(CALL_TABLE["EMISSION_RUNNING"][1], {"project": SHIP})
        for _ in range(20):
            status, raw = unit.send("rollback_tickets", {"project": SHIP}, keep=False)
            if not (status == CALL_TABLE["EMISSION_RUNNING"][0] and running.match(message(raw) or "")):
                break
            time.sleep(0.5)
        unit.answers.append(("rollback_tickets", status, raw))
        if not 200 <= status < 300:
            raise Precondition(f"{SHIP}: rollback_tickets answered {status}: {raw!r}")
        wait(2, emitted)
        n2 = len(harness.standin.log())
        out["rolled_a"] = ship.a(chosen)
        n3 = len(harness.standin.log())

        log = harness.standin.log()
        out["created"] = [r for r in log if r.method == "POST" and re.fullmatch(r"/repos/o/r/issues", r.path)]
        out["closed"] = [r for r in log if r.method == "PATCH" and b"closed" in (r.body or b"")]
        out["counts"] = (n0, n1, n2, n3)
    finally:
        harness.stop()
    out["window"] = (w0, time.time())
    out["answers"] = unit.answers
    return out


def test_would_ship_matches_running_unit(acceptance_inputs, tmp_path, record_property):
    routes = action_routes(acceptance_inputs.rebuilt_install)
    root = tmp_path / "check"
    root.mkdir()
    harness = Harness(acceptance_inputs, root)
    chosen: dict = {}
    runs = {}
    try:
        source = choose_source(harness, routes)
        record_property("source", source)
        print(f"contracts diff source: {source}")
        for label in ("running", "rebuilt"):
            runs[label] = run_unit(harness, label, routes, root, source, chosen)
    finally:
        harness.stop()
    run, reb = runs["running"], runs["rebuilt"]

    # 3. preconditions on the running unit
    for name in ("none_b", "none_c", "ship_a", "ship_b", "ship_c", "rolled_a"):
        assert run[name][0] == 200, f"running unit: preview {name} answered {run[name][0]}: {run[name][1]!r}"
    for name in ("none_b", "none_c"):
        doc = decode(run[name][1])
        assert isinstance(doc, dict) and "would_ship" in doc and doc["would_ship"] == [], \
            f"{NONE}: {name}'s would_ship is not []: {doc!r}"
    ship_a = decode(run["ship_a"][1])["would_ship"]
    assert isinstance(ship_a, list) and ship_a, f"{SHIP}: (a)'s would_ship is not a non-empty list: {ship_a!r}"
    for item in ship_a:
        assert isinstance(item, dict) and list(item) == WOULD_SHIP_FIELDS, item
        assert item["ship"] in SHIP_KINDS, item
    assert decode(run["ship_b"][1])["would_ship"] == [], run["ship_b"]
    ship_c = decode(run["ship_c"][1])
    assert "would_ship" in ship_c and ship_c["would_ship"] is None, run["ship_c"]
    assert run["created"], "the running unit's press created no issue at the stand-in"
    assert run["closed"], "the running unit's rollback closed no issue at the stand-in"

    # 4. reported: the running unit's (a) after the rollback
    rolled = decode(run["rolled_a"][1]).get("would_ship")
    report = "empty" if not rolled else [i.get("ship") for i in rolled]
    record_property("rolled_back_would_ship", report)
    print(f"running unit, (a) after the rollback: would_ship {report!r}")

    # 1. every recorded answer agrees, call for call, under the clock rule
    wr, wb = run["window"], reb["window"]
    for i, (a, b) in enumerate(zip(run["answers"], reb["answers"])):
        assert a[0] == b[0], f"call {i}: the running unit made {a[0]}, the rebuilt {b[0]}"
        assert a[1] == b[1], f"call {i} ({a[0]}): status {a[1]} (running) vs {b[1]} (rebuilt): {a[2]!r} {b[2]!r}"
        found = text_differs(a[2], b[2], wr, wb)
        assert found is None, f"call {i} ({a[0]}): first difference at {found}: {a[2]!r} vs {b[2]!r}"
    assert len(reb["answers"]) == len(run["answers"]), (len(run["answers"]), len(reb["answers"]))

    # 2. no preview reaches GitHub
    for label, r in runs.items():
        n0, n1, n2, n3 = r["counts"]
        assert n1 == n0, f"{label}: the step-2 previews sent {n1 - n0} request(s) to the stand-in"
        assert n3 == n2, f"{label}: the step-3 preview sent {n3 - n2} request(s) to the stand-in"
