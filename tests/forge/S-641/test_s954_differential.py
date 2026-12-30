"""S-954 differentially: submit_amendment dry runs carry would_ship as the running unit's preview does.

Neither unit is imported by this process. Through the acceptance harness of test_refusal_catalogue
(S-782's acceptance_inputs, S-692's start, the shared launch, the healthy variant and the build G on both,
a fresh GitHub stand-in per unit run, each unit alone over its own copy restored from the staged store,
stopped on every path). No person-only action is pressed.

P is chosen on the running unit alone: over the acceptance copy's shipped projects (a Ship log with at
least one line in the staged store) in names_sorted order, and over each one's live units in key order
(the order keyed_by_lineage and the running unit's would_ship list them in), every live spec entry S0 of
the unit in turn; (a) supersedes S0 with preserves_interface true, its title and edges unchanged and
' (moved)' appended to its body, so the graph stays sound. P is the first project where (a) is admitted
with a non-empty would_ship; none found fails naming the pairs tried, never skips. Then the same call
sequence runs on the running unit and, the copy restored, on the rebuilt one, compared call for call
under the clock rule of test_replayed_store_equals_running_unit.
"""

import re
import time
from pathlib import Path

import pytest

ACTOR = "s954"
FORK = "s954-none"
SHIP_LOG = "emissions.jsonl"  # the Ship log's file name in a project directory, the running unit's layout
S_ID = re.compile(r"^S-\d+$")
A_ID = re.compile(r"^A-\d+$")
SLICES = 3  # how many of get_spine's distinct slices a new entry tries
WOULD_SHIP_FIELDS = ["key", "number", "ship"]
SHIP_KINDS = ("edit", "follow_up")


def _cat():
    import tests.acceptance.test_refusal_catalogue as cat

    return cat


def started(harness, label: str):
    """A started unit recording (tool, status, bytes) of every call, this test's actor on each tool that
    declares one."""
    cat = _cat()
    unit = harness.start(label)
    conftest = cat.conftest_of(harness.inputs)

    class Recorder(cat.Unit):
        def __init__(self):
            super().__init__(conftest.call, conftest.fill, unit.port, {})
            self.answers = []

        def send(self, name, /, args):
            args = dict(args)
            spec = self.tools.get(name, {})
            if "actor" in spec.get("input_schema", {}).get("properties", {}):
                args.setdefault("actor", ACTOR)
            status, raw = super().send(name, args)
            self.answers.append((name, status, raw))
            return status, raw

    return Recorder()


def doc_of(answer) -> object:
    return _cat().decode(answer[1])


def admitted(answer) -> bool:
    d = doc_of(answer)
    return answer[0] == 200 and isinstance(d, dict) and d.get("admitted") is True


def would_ship(answer) -> object:
    d = doc_of(answer)
    return d.get("would_ship", "absent") if isinstance(d, dict) else "absent"


def shipped_projects(acceptance_inputs) -> list[str]:
    """The staged store's projects holding a Ship log with at least one line, in names_sorted order."""
    root = Path(acceptance_inputs.staged_store) / "projects"
    return sorted(d.name for d in root.iterdir() if (d / SHIP_LOG).is_file() and (d / SHIP_LOG).read_bytes().strip())


class Project:
    """Dry runs on one project citing req. tried: (tag, what, req) -> the slices tried, in order, the last
    admitted; filled on the first run and replayed on later ones, so both units see the same calls."""

    def __init__(self, unit, name: str, req: str, tried: dict, tag: str):
        cat = _cat()
        self.unit, self.name, self.req, self.tried, self.tag = unit, name, req, tried, tag
        spine = cat.decode(unit.ok("get_spine", {"project": name}))
        self.ids = [v for v in cat.under(spine, "id") if isinstance(v, str)]
        self.slices = list(dict.fromkeys(v for v in cat.under(spine, "slice") if isinstance(v, str)))[:SLICES]
        self._e: dict = {}

    def E(self, x: str) -> dict:
        if x not in self._e:
            d = _cat().decode(self.unit.ok("get_entry", {"project": self.name, "id": x}))
            assert isinstance(d, dict), (self.name, x, d)
            self._e[x] = d
        return self._e[x]

    def dry(self, amendment: dict):
        return self.unit.send("submit_amendment",
                              {"project": self.name, "in_response_to": self.req, "dry_run": True, **amendment})

    def placed(self, what: str, entry: dict):
        key = (self.tag, what, self.req)
        if key not in self.tried:
            order = []
            for sl in self.slices or [None]:
                order.append(sl)
                answer = self.dry({"entries": [entry]} if sl is None else {"entries": [entry], "slice": sl})
                if admitted(answer):
                    break
            self.tried[key] = order
            return answer
        for sl in self.tried[key]:
            answer = self.dry({"entries": [entry]} if sl is None else {"entries": [entry], "slice": sl})
        return answer

    def a(self, s0: str):
        """(a): S0 superseded preserving its interface, title and edges unchanged, ' (moved)' appended."""
        e = self.E(s0)
        entry = {"layer": "S", "supersedes": s0, "preserves_interface": True, "title": e["title"],
                 "derives_from": e.get("derives_from", []), "body": str(e.get("body", "")) + " (moved)"}
        if "depends_on" in e:
            entry["depends_on"] = e["depends_on"]
        return self.placed(f"a {s0}", entry)

    def b(self):
        """(b): an I entry touching no unit."""
        return self.dry({"entries": [{"layer": "I", "title": "contracts untouched"}]})

    def c(self):
        """(c): B0, the first parent of the first live A entry, superseded without preserves_interface."""
        a0 = next((x for x in self.ids if A_ID.match(x)), None)
        assert a0 is not None, f"{self.name}: no live architecture entry"
        parents = self.E(a0).get("derives_from")
        assert isinstance(parents, list) and parents, f"{self.name}: {a0} derives from nothing"
        b0 = parents[0]
        return self.placed(f"c {b0}", {"layer": "B", "title": "contracts unsound",
                                       "derives_from": self.E(b0)["derives_from"], "supersedes": b0})


def choose_in(unit, p: str, tried: dict, pairs: list):
    """(S0, req) in shipped project p, or None."""
    cat = _cat()
    units = cat.decode(unit.ok("get_units", {"project": p}))
    live = units.get("live") if isinstance(units, dict) else None
    members = live.get("units") if isinstance(live, dict) else None
    members = sorted((m for m in members if isinstance(m, dict) and isinstance(m.get("key"), str)),
                     key=lambda m: m["key"]) if isinstance(members, list) else []
    reqs_doc = cat.decode(unit.ok("list_requests", {"project": p}))
    items = next((v for v in reqs_doc.values() if isinstance(v, list)), []) if isinstance(reqs_doc, dict) else []
    reqs = [i["id"] for i in items if isinstance(i, dict) and isinstance(i.get("id"), str)]
    project = Project(unit, p, "", tried, p)
    good: str | None = None  # the first request a dry run (a) was admitted citing, tried first after
    for m in members:
        for s0 in [e for e in m.get("entries", []) if isinstance(e, str) and S_ID.match(e)]:
            answer = None
            for req in ([good] if good else []) + [r for r in reqs if r != good]:
                project.req = req
                answer = project.a(s0)
                if admitted(answer):
                    good = req
                    break
            shipped = would_ship(answer) if answer is not None else "no request"
            pairs.append((p, s0, project.req, answer[0] if answer else None,
                          len(shipped) if isinstance(shipped, list) else shipped))
            if answer is not None and admitted(answer) and isinstance(shipped, list) and shipped:
                return s0, project.req
    return None


def choose(harness, acceptance_inputs, tried: dict):
    """(P, S0, req) on the running unit alone, or (None, pairs tried)."""
    unit = started(harness, "running")
    pairs: list = []
    try:
        for p in shipped_projects(acceptance_inputs):
            found = choose_in(unit, p, tried, pairs)
            if found is not None:
                return (p, found[0], found[1]), pairs
    finally:
        harness.stop()
    return None, pairs


def run(harness, label: str, source: str, chosen, tried: dict) -> dict:
    cat = _cat()
    out: dict = {}
    unit = started(harness, label)
    w0 = harness.restored_at
    try:
        rid = cat.take(cat.decode(unit.ok("post_request", {"type": "initiate", "title": "s954", "project": FORK})),
                       ("message_id", "msg-"))
        unit.ok("fork_project", {"project": source, "name": FORK, "in_response_to": rid})
        unit.ok("submit_amendment", {"project": FORK, "in_response_to": rid,
                                     "entries": [{"layer": "I", "title": "s954 seed"}]})
        n0 = len(harness.standin.log())
        fork = Project(unit, FORK, rid, tried, "fork")
        out["fork_b"] = fork.b()
        out["fork_c"] = fork.c()
        n1 = len(harness.standin.log())
        n2 = n1
        if chosen is not None:
            p, s0, req = chosen
            proj = Project(unit, p, req, tried, p)
            out["p_a"] = proj.a(s0)
            out["p_b"] = proj.b()
            out["p_c"] = proj.c()
            n2 = len(harness.standin.log())
        out["standin"] = (n0, n1, n2)
    finally:
        harness.stop()
    out["window"] = (w0, time.time())
    out["answers"] = unit.answers
    return out


@pytest.fixture(scope="module")
def runs(acceptance_inputs, tmp_path_factory):
    cat = _cat()
    root = Path(tmp_path_factory.mktemp("s954")) / "check"
    root.mkdir()
    harness = cat.Harness(acceptance_inputs, root)
    tried: dict = {}
    try:
        shipped = shipped_projects(acceptance_inputs)
        chosen, pairs = choose(harness, acceptance_inputs, tried)
        print(f"S-954 differential: P {chosen!r}, pairs tried {pairs!r}")
        # the fork's source: P when found, else the first acceptance project with a Ship log
        source = chosen[0] if chosen else (shipped[0] if shipped else sorted(
            d.name for d in (Path(acceptance_inputs.staged_store) / "projects").iterdir() if d.is_dir())[0])
        out = {label: run(harness, label, source, chosen, tried) for label in ("running", "rebuilt")}
        return out | {"chosen": chosen, "pairs": pairs, "shipped": shipped}
    finally:
        harness.stop()


def same(runs, names) -> None:
    """The named answers equal on both units in status and bytes under the clock rule, and every call of
    the sequence before them too."""
    from tests.acceptance.test_replay_identical import text_differs

    run_, reb = runs["running"], runs["rebuilt"]
    assert len(run_["answers"]) == len(reb["answers"]), (len(run_["answers"]), len(reb["answers"]))
    for i, (a, b) in enumerate(zip(run_["answers"], reb["answers"])):
        assert a[0] == b[0], (i, a[0], b[0])
        assert a[1] == b[1], f"call {i} ({a[0]}): status {a[1]} (running) vs {b[1]} (rebuilt): {a[2]!r} {b[2]!r}"
        found = text_differs(a[2], b[2], run_["window"], reb["window"])
        assert found is None, f"call {i} ({a[0]}): first difference at {found}: {a[2]!r} vs {b[2]!r}"
    for n in names:
        assert run_[n][0] == reb[n][0], (n, run_[n][0], reb[n][0])


def test_fork_without_ship_log(runs):
    """S-954#6: on a fork with no Ship log seeded with an I entry, dry runs touching nothing and leaving
    the graph unsound give equal bytes and 'would_ship': [], on each unit over its own copy."""
    same(runs, ("fork_b", "fork_c"))
    for label in ("running", "rebuilt"):
        for n in ("fork_b", "fork_c"):
            answer = runs[label][n]
            assert admitted(answer), (label, n, answer)
            assert would_ship(answer) == [], (label, n, answer)


def test_shipped_project(runs):
    """S-954#7: on the first shipped project P where the running unit admits (a), a preserves_interface
    supersession of a shipped unit's spec entry with ' (moved)' appended, with a non-empty would_ship:
    (a), (b) adding an untouched I entry and (c) superseding without preserves_interface a B entry an A
    derives from give equal status and bytes, would_ship a non-empty list, [] and null. No such P fails,
    naming the pairs tried."""
    if runs["chosen"] is None:
        pytest.fail(f"no shipped project P where the running unit admits (a) with a non-empty would_ship; "
                    f"shipped projects {runs['shipped']!r}; (project, S0, req, status, would_ship) tried "
                    f"{runs['pairs']!r}")
    same(runs, ("p_a", "p_b", "p_c"))
    for label in ("running", "rebuilt"):
        r = runs[label]
        for n in ("p_a", "p_b", "p_c"):
            assert admitted(r[n]), (label, n, r[n])
        shipped = would_ship(r["p_a"])
        assert isinstance(shipped, list) and shipped, (label, r["p_a"])
        for item in shipped:
            assert isinstance(item, dict) and list(item) == WOULD_SHIP_FIELDS, (label, item)
            assert item["ship"] in SHIP_KINDS, (label, item)
        assert would_ship(r["p_b"]) == [], (label, r["p_b"])
        assert would_ship(r["p_c"]) is None, (label, r["p_c"])


def test_no_standin_request(runs):
    """S-954#8: no GitHub stand-in request during the dry runs of S-954#6 or S-954#7, on either unit."""
    for label in ("running", "rebuilt"):
        n0, n1, n2 = runs[label]["standin"]
        assert n1 == n0, f"{label}: the fork's dry runs sent {n1 - n0} request(s) to the stand-in"
        assert n2 == n1, f"{label}: P's dry runs sent {n2 - n1} request(s) to the stand-in"
