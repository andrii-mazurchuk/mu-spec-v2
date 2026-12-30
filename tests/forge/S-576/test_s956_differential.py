"""S-956 differentially: every write tool answers, stores and records as the running unit's.

Neither unit is imported by this process. Through the acceptance harness of test_refusal_catalogue
(S-782's acceptance_inputs, S-692's start through the shared launch, the healthy variant and the build G on
both, a fresh GitHub stand-in per unit run, each unit alone over its own copy restored from the staged
store, stopped on every path), each unit runs, in turn:

1. the replay check's calls (unitcheck.replay: the pristine copy's mutation records as calls, in its order,
   over its start store), each answer and then the whole store kept;
2. over the staged store, the refusal catalogue's attempts whose last call is a write tool, the
   AMENDMENT_BROKEN_EDGE and AMENDMENT_BREAKS_SLICES attempts once more as dry runs, then this file's own
   sequence (amendments citing a message, an issue and closing one, raise_issue on two projects in turn,
   close_issue, dry runs on a fork, submit_proposal then reject on a fresh fork), and then the whole store
   kept;
3. over the staged store again, freshly restored, the three dry runs on the shipped project P itself (no
   fork) and nothing else, so no person-only action is pressed before or between them.

P is chosen on the running unit alone, before either run, as S-954 item 7 states: over the acceptance copy's
shipped projects (a Ship log with at least one line) in sorted order, over each one's live units in key
order and each live spec entry S0 of the unit, (a) supersedes S0 with preserves_interface true, title and
edges unchanged and ' (moved)' appended to its body; P is the first project where a dry run of (a) is
admitted with a non-empty would_ship. None found fails, never skips.

The clock rule: a number (or a run of digits inside a string) that falls within a unit's own run window is
the time of a call and is set equal; the lifecycle log's seq is set equal too. Nothing else is masked.
"""

import json
import os
import re
import time
from pathlib import Path

import pytest

ROOT_FILES = ("inbox.jsonl", "issues.jsonl")
LOG_NAME = "lifecycle.jsonl"  # the lifecycle log, beside the projects in the projects location
SHIP_LOG = "emissions.jsonl"  # the Ship log's file name in a project directory
PROPOSAL = "proposal.json"
MUTATION = "mutation"  # the change-log line's kind
WRITE_TOOLS = ("post_request", "resolve_request", "create_project", "fork_project", "submit_amendment",
               "split_slice", "submit_proposal", "raise_issue", "close_issue", "declare_module", "record_audit")
REFUSAL_EVENTS = {"AMENDMENT_BROKEN_EDGE": "broken edge", "AMENDMENT_BREAKS_SLICES": "slice structure"}
LABELS = ("running", "rebuilt")
S_ID = re.compile(r"^S-\d+$")
A_ID = re.compile(r"^A-\d+$")
ISS = re.compile(r"^iss-(\d+)$")
DIGITS = re.compile(r"\d+(?:\.\d+)?")
SLICES = 3
I_ENTRY = {"layer": "I", "title": "s956 i"}
ORPHAN = {"layer": "B", "title": "s956 orphan", "derives_from": ["I-99999"]}


def _cat():
    import tests.acceptance.test_refusal_catalogue as cat

    return cat


# --- the clock rule -----------------------------------------------------------------------------

def _clocked(value: object, window) -> object:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return "<T>" if window[0] <= value <= window[1] else value
    if isinstance(value, str):
        return DIGITS.sub(lambda m: "<T>" if window[0] <= float(m[0]) <= window[1] else m[0], value)
    if isinstance(value, list):
        return [_clocked(v, window) for v in value]
    if isinstance(value, dict):
        return {k: _clocked(v, window) for k, v in value.items()}
    return value


def clocked_text(data: bytes, window, log: bool = False) -> str:
    """One JSON text (or line) under the clock rule, keys in stored order; the bytes themselves when it does
    not decode. log: a lifecycle record, its seq and at set equal."""
    try:
        doc = json.loads(data)
    except ValueError:
        return repr(data)
    if log and isinstance(doc, dict):
        doc = {k: (0 if k in ("seq", "at") else v) for k, v in doc.items()}
    return json.dumps(_clocked(doc, window))


def clocked_file(name: str, data: bytes, window) -> list[str]:
    if name.endswith(".jsonl"):
        return [clocked_text(x, window, log=name.rsplit("/", 1)[-1] == LOG_NAME) for x in data.split(b"\n")]
    return [clocked_text(data, window)]


def store_differs(a: dict, b: dict, wa, wb) -> list[str]:
    """One line per stored file present on one side only or differing under the clock rule."""
    out = [f"{p}: only on the {'running' if p in a else 'rebuilt'} unit" for p in sorted(a.keys() ^ b.keys())]
    for p in sorted(a.keys() & b.keys()):
        if a[p] == b[p]:
            continue
        x, y = clocked_file(p, a[p], wa), clocked_file(p, b[p], wb)
        if x != y:
            i = next((i for i, (u, v) in enumerate(zip(x, y)) if u != v), min(len(x), len(y)))
            out.append(f"{p}: line {i + 1}: {x[i] if i < len(x) else None!r} vs {y[i] if i < len(y) else None!r}")
    return out


def answers_differ(a: list, b: list, wa, wb) -> list[str]:
    """One line per answer whose status differs or whose body differs under the clock rule."""
    cat = _cat()
    out = []
    if len(a) != len(b):
        out.append(f"{len(a)} answers (running) vs {len(b)} (rebuilt)")
    for i, (x, y) in enumerate(zip(a, b)):
        if x[0] != y[0] or not cat.agree(x[1], y[1], wa, wb):
            out.append(f"answer {i} ({x[2] if len(x) > 2 else ''}): {x[0]} {x[1][:300]!r} vs {y[0]} {y[1][:300]!r}")
    return out


# --- the units and the store --------------------------------------------------------------------

def projects_dir(root: Path) -> Path:
    from startcheck.variants import STORE

    return root / STORE / "projects"


def snap_store(root: Path) -> dict[str, bytes]:
    d = projects_dir(root)
    return {p.relative_to(d).as_posix(): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}


def lines_of(path: Path) -> list[bytes]:
    if not path.is_file():
        return []
    return [x for x in path.read_bytes().split(b"\n") if x.strip()]


def records(root: Path) -> list[dict]:
    return [json.loads(x) for x in lines_of(projects_dir(root) / LOG_NAME)]


def doc(raw: bytes) -> object:
    try:
        return json.loads(raw)
    except ValueError:
        return None


def send(unit, out: list, name: str, args: dict) -> tuple[int, bytes]:
    status, raw = unit.send(name, args)
    out.append((status, raw, name))
    return status, raw


def must(answer, what: str) -> dict:
    status, raw = answer[0], answer[1]
    d = doc(raw)
    if not (200 <= status < 300 and isinstance(d, dict)):
        raise _cat().Precondition(f"{what} answered {status}: {raw!r}")
    return d


# --- choosing P (S-954 item 7) ------------------------------------------------------------------

def shipped_projects(staged: str) -> list[str]:
    root = Path(staged) / "projects"
    return sorted(d.name for d in root.iterdir()
                  if (d / SHIP_LOG).is_file() and (d / SHIP_LOG).read_bytes().strip())


def admitted(answer) -> bool:
    d = doc(answer[1])
    return answer[0] == 200 and isinstance(d, dict) and d.get("admitted") is True


def would_ship(answer) -> object:
    d = doc(answer[1])
    return d.get("would_ship", "absent") if isinstance(d, dict) else "absent"


class Shipped:
    """The dry runs (a), (b), (c) on one shipped project, each placed in the first slice that admits it."""

    def __init__(self, unit, name: str):
        cat = _cat()
        self.unit, self.name = unit, name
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

    def placed(self, req: str, entry: dict) -> tuple[dict, tuple]:
        """The args of the first admitted dry run over the slices, or the last tried, and its answer."""
        args, answer = {}, (0, b"")
        for sl in self.slices or [None]:
            args = {"project": self.name, "in_response_to": req, "dry_run": True, "entries": [entry]}
            if sl is not None:
                args["slice"] = sl
            answer = self.unit.send("submit_amendment", args)
            if admitted(answer):
                break
        return args, answer

    def a(self, req: str, s0: str):
        e = self.E(s0)
        entry = {"layer": "S", "supersedes": s0, "preserves_interface": True, "title": e["title"],
                 "derives_from": e.get("derives_from", []), "body": str(e.get("body", "")) + " (moved)"}
        if "depends_on" in e:
            entry["depends_on"] = e["depends_on"]
        return self.placed(req, entry)

    def b(self, req: str) -> dict:
        return {"project": self.name, "in_response_to": req, "dry_run": True,
                "entries": [{"layer": "I", "title": "contracts untouched"}]}

    def c(self, req: str):
        a0 = next((x for x in self.ids if A_ID.match(x)), None)
        assert a0 is not None, f"{self.name}: no live architecture entry"
        parents = self.E(a0).get("derives_from")
        assert isinstance(parents, list) and parents, f"{self.name}: {a0} derives from nothing"
        b0 = parents[0]
        return self.placed(req, {"layer": "B", "title": "contracts unsound",
                                 "derives_from": self.E(b0)["derives_from"], "supersedes": b0})


def choose_in(unit, p: str, pairs: list):
    """The three dry runs' args on shipped project p, or None."""
    cat = _cat()
    units = cat.decode(unit.ok("get_units", {"project": p}))
    live = units.get("live") if isinstance(units, dict) else None
    members = live.get("units") if isinstance(live, dict) else None
    members = sorted((m for m in members if isinstance(m, dict) and isinstance(m.get("key"), str)),
                     key=lambda m: m["key"]) if isinstance(members, list) else []
    reqs_doc = cat.decode(unit.ok("list_requests", {"project": p}))
    items = next((v for v in reqs_doc.values() if isinstance(v, list)), []) if isinstance(reqs_doc, dict) else []
    reqs = [i["id"] for i in items if isinstance(i, dict) and isinstance(i.get("id"), str)]
    project = Shipped(unit, p)
    good = None
    for m in members:
        for s0 in [e for e in m.get("entries", []) if isinstance(e, str) and S_ID.match(e)]:
            answer = None
            for req in ([good] if good else []) + [r for r in reqs if r != good]:
                args, answer = project.a(req, s0)
                if admitted(answer):
                    good = req
                    break
            shipped = would_ship(answer) if answer is not None else "no request"
            pairs.append((p, s0, answer[0] if answer else None,
                          len(shipped) if isinstance(shipped, list) else shipped))
            if answer is not None and admitted(answer) and isinstance(shipped, list) and shipped:
                c_args, _ = project.c(good)
                return {"a": args, "b": project.b(good), "c": c_args}
    return None


def choose_p(harness, routes, staged: str):
    cat = _cat()
    unit = cat.new_unit(harness, "running", routes)
    pairs: list = []
    try:
        for p in shipped_projects(staged):
            found = choose_in(unit, p, pairs)
            if found is not None:
                return p, found, pairs
    finally:
        harness.stop()
    return None, None, pairs


# --- the runs -----------------------------------------------------------------------------------

def write_cases() -> list:
    """The catalogue's cases whose last call is a write tool, in its order."""
    cat = _cat()
    return [c for c in cat.cases() if c[2]["steps"] and str(c[2]["steps"][-1][0]).lstrip("!") in WRITE_TOOLS]


def split_attempt(unit, harness, root: Path, key: str, fork: str, source: str, dry: bool) -> dict:
    """The catalogue's attempt for key on its own fork: every step but the last, then the last (a dry run
    when dry), with the lifecycle records the last call left."""
    cat = _cat()
    attempt = cat.ATTEMPTS_DATA.ATTEMPTS[key]
    rec = cat.run_attempt(unit, harness, dict(attempt, steps=attempt["steps"][:-1]), fork, source)
    if rec["error"] is not None:
        raise cat.Precondition(f"{key} on {fork}: {rec['error']}")
    name, args = attempt["steps"][-1][0].lstrip("!"), cat.bind(attempt["steps"][-1][1], rec["env"])
    if dry:
        args = {**args, "dry_run": True}
    n = len(records(root))
    status, raw = unit.send(name, args)
    return {"answers": [(a[2], a[3], a[1]) for a in rec["answers"]] + [(status, raw, name)],
            "records": records(root)[n:], "fork": fork}


def dir_state(d: Path) -> dict:
    return {p.relative_to(d).as_posix(): (p.read_bytes(), os.stat(p).st_mtime_ns)
            for p in sorted(d.rglob("*")) if p.is_file()}


def sequence(unit, harness, root: Path, source: str, chosen) -> dict:
    """This file's own calls; named answers and what they left, by name."""
    cat = _cat()
    out: dict = {"answers": []}
    A = out["answers"]
    pd = projects_dir(root)
    inbox, issues = pd / ROOT_FILES[0], pd / ROOT_FILES[1]

    def counted(name, args):
        i0, s0 = lines_of(inbox), lines_of(issues)
        answer = send(unit, A, name, args)
        i1, s1 = lines_of(inbox), lines_of(issues)
        return answer, {"inbox": i1[len(i0):], "issues": s1[len(s0):], "inbox_kept": i1[:len(i0)] == i0,
                        "issues_kept": s1[:len(s0)] == s0}

    f1, f2 = "s956-a", "s956-b"
    rid1, rid2 = unit.fork(source, f1, "s956 a"), unit.fork(source, f2, "s956 b")
    # S-956#6, #11
    out["a_msg"], out["a_msg_lines"] = counted(
        "submit_amendment", {"project": f1, "in_response_to": rid1, "entries": [I_ENTRY]})
    i1 = must(out["a_msg"], "the seed amendment")["created"][0]
    must(send(unit, A, "submit_amendment", {"project": f2, "in_response_to": rid2, "entries": [I_ENTRY]}),
         "the second fork's seed amendment")
    i2 = cat.decode(A[-1][1])["created"][0]
    out["iss1"] = send(unit, A, "raise_issue", {"project": f1, "target": i1, "kind": "additive", "claim": "s956 one"})
    out["iss2"] = send(unit, A, "raise_issue", {"project": f2, "target": i2, "kind": "additive", "claim": "s956 two"})
    iid1 = must(out["iss1"], "raise_issue on the first fork")["id"]
    iid2 = must(out["iss2"], "raise_issue on the second fork")["id"]
    # S-956#12, before any later issue can resolve iid2 (the running unit may hand one identifier out twice)
    d2 = pd / f2
    if not d2.is_dir():
        raise cat.Precondition(f"no project directory {d2}")
    before = dir_state(d2)
    time.sleep(0.05)
    out["close"] = send(unit, A, "close_issue", {"project": f2, "iid": iid2, "status": "rejected", "note": "s956"})
    out["close_dir"] = (before, dir_state(d2))
    out["a_iss"], out["a_iss_lines"] = counted(
        "submit_amendment", {"project": f1, "in_response_to": iid1, "entries": [dict(I_ENTRY, title="s956 cites")]})
    iid3 = must(send(unit, A, "raise_issue", {"project": f1, "target": i1, "kind": "additive",
                                              "claim": "s956 three"}), "the third raise_issue")["id"]
    out["a_close"], out["a_close_lines"] = counted(
        "submit_amendment", {"project": f1, "in_response_to": iid3, "closes_issue": True,
                             "entries": [dict(I_ENTRY, title="s956 closes")]})
    # S-956#9
    out["dry_ok"] = send(unit, A, "submit_amendment", {"project": f1, "in_response_to": rid1, "dry_run": True,
                                                       "entries": [dict(I_ENTRY, title="s956 dry")]})
    out["dry_refused"] = send(unit, A, "submit_amendment", {"project": f1, "in_response_to": rid1,
                                                            "dry_run": True, "entries": [ORPHAN]})
    # S-956#13
    p13, f13 = "s956-fresh", "s956-fresh-f"
    m13 = must(send(unit, A, "post_request", {"type": "initiate", "title": "s956 fresh", "project": p13}),
               "post_request")["message_id"]
    must(send(unit, A, "create_project", {"project": p13, "in_response_to": m13}), "create_project")
    ones = must(send(unit, A, "submit_amendment", {"project": p13, "in_response_to": m13, "entries": [
        {"layer": "I", "title": "one"}, {"layer": "I", "title": "two"}]}), "the I entries")["created"]
    bs = must(send(unit, A, "submit_amendment", {"project": p13, "in_response_to": m13, "entries": [
        {"layer": "B", "title": "a", "derives_from": [ones[0]]},
        {"layer": "B", "title": "b", "derives_from": [ones[1]]}]}), "the B entries")["created"]
    m13f = must(send(unit, A, "post_request", {"type": "initiate", "title": "s956 fresh fork", "project": f13}),
                "post_request")["message_id"]
    must(send(unit, A, "fork_project", {"project": p13, "name": f13, "in_response_to": m13f}), "fork_project")
    out["proposal"] = send(unit, A, "submit_proposal", {"project": f13, "proposal": {"one": [bs[0]], "two": [bs[1]]}})
    out["proposal_file"] = (pd / f13 / PROPOSAL).read_bytes() if (pd / f13 / PROPOSAL).is_file() else None
    out["reject"] = send(unit, A, "reject", {"project": f13})
    out["rejected_file"] = (pd / f13 / PROPOSAL).read_bytes() if (pd / f13 / PROPOSAL).is_file() else None
    return out


def shipped_run(harness, label: str, routes, chosen) -> dict:
    """S-956#10: the dry runs (a), (b), (c) on P itself (no fork), first thing on a freshly restored copy, no
    person-only action pressed before or between them; their answers and the stand-in's request counts."""
    cat = _cat()
    out: dict = {}
    unit = cat.new_unit(harness, label, routes)
    w0 = harness.restored_at
    try:
        n0 = len(harness.standin.log())
        for k in ("a", "b", "c"):
            out[f"p_{k}"] = unit.send("submit_amendment", chosen[k])
        out["standin"] = (n0, len(harness.standin.log()))
    finally:
        harness.stop()
    out["window"] = (w0 - 1, time.time() + 1)
    return out


@pytest.fixture(scope="module")
def runs(acceptance_inputs, replay_calls, tmp_path_factory):
    cat = _cat()
    base = Path(tmp_path_factory.mktemp("s956"))
    root = base / "check"
    root.mkdir()
    calls, start = replay_calls
    routes = cat.action_routes(acceptance_inputs.rebuilt_install)
    harness = cat.Harness(acceptance_inputs, root)
    out: dict = {"calls": len(calls)}
    try:
        source = cat.choose_source(harness, routes, "s956-probe", "dead/probe.py")
        p, chosen, pairs = choose_p(harness, routes, acceptance_inputs.staged_store)
        print(f"S-956 differential: source {source!r}, P {p!r}, pairs tried {pairs!r}")
        out.update(source=source, P=p, chosen=chosen, pairs=pairs,
                   shipped=shipped_projects(acceptance_inputs.staged_store))
        for label in LABELS:
            r: dict = {"errors": []}
            # 1. the replay check's calls (none on an acceptance copy whose log reaches no project's creation)
            r["replay"] = {"answers": [], "store": {}, "window": (0, 0)}
            if calls:
                unit = cat.new_unit(harness, label, routes, store=str(start))
                w0 = harness.restored_at
                try:
                    answers = []
                    for c in calls:
                        try:
                            status, raw = cat.raw_call(unit.port, c.method, c.path, c.body)
                        except (ConnectionError, OSError):
                            status, raw = -1, b""
                        answers.append((status, raw, f"{c.name} {c.path}"))
                    r["replay"] = {"answers": answers, "store": snap_store(root)}
                finally:
                    harness.stop()
                r["replay"]["window"] = (w0 - 1, time.time() + 1)
            # 2. the attempts, the refusal records and the sequence
            unit = cat.new_unit(harness, label, routes)
            w0 = harness.restored_at
            try:
                r["attempts"] = {(key, field): cat.run_attempt(unit, harness, attempt, fork, source)
                                 for key, field, attempt, fork in write_cases()}
                r["refusals"] = {}
                for i, key in enumerate(REFUSAL_EVENTS):
                    for dry in (False, True):
                        try:
                            r["refusals"][(key, dry)] = split_attempt(
                                unit, harness, root, key, f"s956-{'d' if dry else 'r'}{i}", source, dry)
                        except Exception as e:  # noqa: BLE001 -- reported by S-956#7's own test
                            r["errors"].append(f"{key} dry={dry}: {type(e).__name__}: {e}")
                r["seq"] = {"answers": []}
                try:
                    r["seq"] = sequence(unit, harness, root, source, chosen)
                except Exception as e:  # noqa: BLE001 -- the tests needing the missing answers fail on them
                    r["errors"].append(f"sequence: {type(e).__name__}: {e}")
                r["store"] = snap_store(root)
            finally:
                harness.stop()
            r["window"] = (w0 - 1, time.time() + 1)
            # 3. the dry runs on the shipped project P, alone on a fresh copy
            r["shipped"] = shipped_run(harness, label, routes, chosen) if chosen is not None else None
            out[label] = r
    finally:
        harness.stop()
    return out


def windows(runs, part: str | None = None):
    if part is None:
        return runs["running"]["window"], runs["rebuilt"]["window"]
    return runs["running"][part]["window"], runs["rebuilt"][part]["window"]


class Seq(dict):
    """A label's sequence results; a missing one fails naming what stopped the sequence."""

    def __init__(self, held: dict, label: str, errors: list):
        super().__init__(held)
        self.label, self.errors = label, errors

    def __missing__(self, name):
        pytest.fail(f"{self.label}: no {name!r}: {self.errors!r}")


def seq_of(runs, label: str) -> Seq:
    return Seq(runs[label]["seq"], label, runs[label]["errors"])


def same_answer(runs, name: str) -> None:
    a, b = seq_of(runs, "running")[name], seq_of(runs, "rebuilt")[name]
    wa, wb = windows(runs)
    assert a[0] == b[0] and _cat().agree(a[1], b[1], wa, wb), f"{name}: {a[0]} {a[1]!r} vs {b[0]} {b[1]!r}"


# --- the tests ----------------------------------------------------------------------------------

def test_replay_calls_equal(runs):
    """S-956#5: the replay check's calls get equal status and body bytes on both units (under the clock rule),
    and leave byte-equal stored files, manifests, inboxes, issue logs and key logs once 'at' is set equal, and
    lifecycle logs equal in kinds, order and records once 'at' and seq are set equal.

    Fails on any write tool answering, storing or recording otherwise than the running unit over the
    history the acceptance copy records.
    """
    wa, wb = windows(runs, "replay")
    run_, reb = runs["running"]["replay"], runs["rebuilt"]["replay"]
    differing = answers_differ(run_["answers"], reb["answers"], wa, wb)
    assert not differing, "\n".join(differing[:20])
    differing = store_differs(run_["store"], reb["store"], wa, wb)
    assert not differing, "\n".join(differing[:20])


def test_refusal_attempts_equal(runs):
    """S-956#5: the refusal catalogue's attempts of every write tool, then this file's sequence, get equal
    status and bodies on both units and leave the same store under the clock rule.

    Fails on a refusal raised at another place in a tool's check order (another key, status or text), on a
    refused call that wrote anything the running unit does not, and on an admitted call that stores or
    records otherwise.
    """
    wa, wb = windows(runs)
    run_, reb = runs["running"], runs["rebuilt"]
    assert run_["attempts"], "no catalogue attempt ends in a write tool"
    lines = []
    for case, ra in run_["attempts"].items():
        rb = reb["attempts"][case]
        assert ra["error"] is None, f"{case}: running unit: {ra['error']}"
        assert rb["error"] is None, f"{case}: rebuilt unit: {rb['error']}"
        lines += [f"{case}: {x}" for x in answers_differ([(a[2], a[3], a[1]) for a in ra["answers"]],
                                                        [(a[2], a[3], a[1]) for a in rb["answers"]], wa, wb)]
    lines += [f"sequence: {x}" for x in answers_differ(run_["seq"]["answers"], reb["seq"]["answers"], wa, wb)]
    assert not lines, "\n".join(lines[:20])
    differing = store_differs(run_["store"], reb["store"], wa, wb)
    assert not differing, "\n".join(differing[:20])


def test_amendment_root_lines(runs):
    """S-956#6: citing a message appends one inbox line and no issue line; citing an issue, one issue line and
    no inbox line; with closes_issue, two issue lines, the second resolved; bytes equal to the running unit's.

    Fails on a produced state sent to the wrong store-root file, a missing or extra line, the closed state
    missing or first, and on a line whose bytes differ from the running unit's under the clock rule.
    """
    wa, wb = windows(runs)
    want = {"a_msg_lines": (1, 0), "a_iss_lines": (0, 1), "a_close_lines": (0, 2)}
    run_ = seq_of(runs, "running")
    for label in LABELS:
        seq = seq_of(runs, label)
        for name, (n_inbox, n_issues) in want.items():
            got, ref = seq[name], run_[name]
            assert got["inbox_kept"] and got["issues_kept"], (label, name, "a store-root file was rewritten")
            counts = (len(got["inbox"]), len(got["issues"]))
            # the stated counts where the running unit gives them (an issue identifier it handed out twice
            # on this store can change what citing it appends); the running unit's counts always
            if (len(ref["inbox"]), len(ref["issues"])) == (n_inbox, n_issues):
                assert counts == (n_inbox, n_issues), (label, name, got)
            assert counts == (len(ref["inbox"]), len(ref["issues"])), (label, name, got, ref)
        if len(run_["a_close_lines"]["issues"]) == 2:
            closed = json.loads(seq["a_close_lines"]["issues"][1])
            assert closed.get("status") == "resolved", (label, closed)
    assert (len(run_["a_msg_lines"]["inbox"]), len(run_["a_msg_lines"]["issues"])) == (1, 0), run_["a_msg_lines"]
    for name in want:
        same_answer(runs, name[: -len("_lines")])
        for f in ("inbox", "issues"):
            xa, xb = seq_of(runs, "running")[name][f], seq_of(runs, "rebuilt")[name][f]
            assert [clocked_text(x, wa) for x in xa] == [clocked_text(x, wb) for x in xb], (name, f, xa, xb)


@pytest.mark.parametrize("key", list(REFUSAL_EVENTS))
def test_amendment_refusal_records(runs, key):
    """S-956#7: refused AMENDMENT_BROKEN_EDGE (an orphan) and AMENDMENT_BREAKS_SLICES (the ruled sequence) each
    leave a refusal event with reason 'broken edge' or 'slice structure', then a 409 change-log line, equal on
    both units under the clock rule; as dry runs, no refusal event and one mutation record.

    Fails when the refusal event is missing, carries another reason, findings or refs than the running unit's,
    comes after the change-log line, or is recorded for a dry run, and when a dry run records other than one
    mutation record.
    """
    wa, wb = windows(runs)
    reason = REFUSAL_EVENTS[key]
    for dry in (False, True):
        for label in LABELS:
            assert (key, dry) in runs[label]["refusals"], (label, runs[label]["errors"])
        ra, rb = runs["running"]["refusals"][(key, dry)], runs["rebuilt"]["refusals"][(key, dry)]
        differing = answers_differ(ra["answers"], rb["answers"], wa, wb)
        assert not differing, (key, dry, differing)
        assert ra["answers"][-1][0] == (200 if dry else 409), (key, dry, ra["answers"][-1])
        for label, r in (("running", ra), ("rebuilt", rb)):
            recs = r["records"]
            reasons = [x for x in recs if isinstance(x.get("facts"), dict) and x["facts"].get("reason") == reason]
            if dry:
                assert not reasons, (label, key, "a dry run left a refusal event", recs)
                assert [x.get("kind") for x in recs] == [MUTATION], (label, key, recs)
            else:
                assert len(recs) >= 2, (label, key, recs)
                assert recs[-1].get("kind") == MUTATION and recs[-1]["facts"].get("status") == 409, (label, recs)
                assert recs[-2].get("kind") != MUTATION and recs[-2] in reasons, (label, recs)
        xa = [clocked_text(json.dumps(x).encode(), wa, log=True) for x in ra["records"]]
        xb = [clocked_text(json.dumps(x).encode(), wb, log=True) for x in rb["records"]]
        assert xa == xb, (key, dry, xa, xb)


def test_dry_run_on_fork(runs):
    """S-956#9: on a fork (no Ship log), an admitted dry run holds 'would_ship': [] and a refused one none,
    equal bytes on both units.

    Fails when would_ship is omitted, null or computed into a list for an admitted dry run with nothing
    shipped, and when a refused dry run carries it.
    """
    for name in ("dry_ok", "dry_refused"):
        a, b = seq_of(runs, "running")[name], seq_of(runs, "rebuilt")[name]
        assert (a[0], a[1]) == (b[0], b[1]), (name, a[:2], b[:2])
    for label in LABELS:
        ok, refused = seq_of(runs, label)["dry_ok"], seq_of(runs, label)["dry_refused"]
        assert admitted(ok) and would_ship(ok) == [], (label, ok)
        d = doc(refused[1])
        assert isinstance(d, dict) and d.get("admitted") is not True, (label, refused)
        assert "would_ship" not in d, (label, refused)


def test_shipped_project_dry_runs(runs):
    """S-956#10: on the shipped project P itself (no fork), on a fresh copy with no person-only action pressed,
    dry runs changing a shipped unit's entry, touching none, and leaving the graph unsound give equal status
    and bytes on both units, would_ship a list, [] and null; no GitHub stand-in request. No P fails, naming
    what was tried, never skips.

    Fails when would_ship is omitted, computed into [] for a moved shipped unit, into a list for an unsound
    after, or when the preview reaches GitHub.
    """
    if runs["chosen"] is None:
        pytest.fail(f"no shipped project P where the running unit admits (a) with a non-empty would_ship; "
                    f"shipped projects {runs['shipped']!r}; (project, S0, status, would_ship) tried "
                    f"{runs['pairs']!r}")
    run_, reb = runs["running"]["shipped"], runs["rebuilt"]["shipped"]
    for k in ("p_a", "p_b", "p_c"):
        a, b = run_[k], reb[k]
        assert a[0] == b[0] and _cat().agree(a[1], b[1], run_["window"], reb["window"]), \
            f"{k}: {a[0]} {a[1]!r} vs {b[0]} {b[1]!r}"
    for label in LABELS:
        seq = runs[label]["shipped"]
        for k in ("p_a", "p_b", "p_c"):
            assert admitted(seq[k]), (label, k, seq[k])
        shipped = would_ship(seq["p_a"])
        assert isinstance(shipped, list) and shipped, (label, seq["p_a"])
        assert would_ship(seq["p_b"]) == [], (label, seq["p_b"])
        assert would_ship(seq["p_c"]) is None, (label, seq["p_c"])
        n0, n1 = seq["standin"]
        assert n1 == n0, f"{label}: P's dry runs sent {n1 - n0} request(s) to the GitHub stand-in"


def test_raise_issue_consecutive_ids(runs):
    """S-956#11: raise_issue on two projects in turn gives the running unit's consecutive identifiers.

    Fails on a per-project counter, a skipped or repeated number, or another form than the running unit's.
    """
    ids = {}
    for label in LABELS:
        seq = seq_of(runs, label)
        ids[label] = (doc(seq["iss1"][1])["id"], doc(seq["iss2"][1])["id"])
    assert ids["rebuilt"] == ids["running"], ids
    x, y = ids["running"]
    mx, my = ISS.match(x), ISS.match(y)
    assert mx and my, ids
    # the running unit numbers len(distinct issues) + 1: on a store already holding that identifier it hands
    # it out again, and the rebuilt unit must too; otherwise the two are consecutive on both
    if x != y:
        assert int(my[1]) == int(mx[1]) + 1, ids
    same_answer(runs, "iss1")
    same_answer(runs, "iss2")


def test_close_issue_leaves_project_untouched(runs):
    """S-956#12: close_issue leaves the project directory byte- and time-unchanged.

    Fails when close_issue rewrites the manifest or any stored file of the project, even with the same bytes.
    """
    same_answer(runs, "close")
    seq = seq_of(runs, "rebuilt")
    assert 200 <= seq["close"][0] < 300, seq["close"]
    before, after = seq["close_dir"]
    assert sorted(before) == sorted(after), (sorted(before.keys() ^ after.keys()))
    changed = [p for p in before if before[p] != after[p]]
    assert not changed, changed


def test_proposal_then_reject(runs):
    """S-956#13: submit_proposal on a fresh fork, then reject, leave the proposal state byte-equal to the
    running unit's.

    Fails on a proposal state formed, placed or cleared otherwise than the running unit's after either step.
    """
    wa, wb = windows(runs)
    assert 200 <= seq_of(runs, "running")["proposal"][0] < 300, seq_of(runs, "running")["proposal"]
    same_answer(runs, "proposal")
    same_answer(runs, "reject")
    for k in ("proposal_file", "rejected_file"):
        a, b = seq_of(runs, "running")[k], seq_of(runs, "rebuilt")[k]
        assert (a is None) == (b is None), (k, a, b)
        if a is not None:
            assert a == b or clocked_text(a, wa) == clocked_text(b, wb), (k, a, b)
    assert seq_of(runs, "running")["proposal_file"] is not None, "the running unit stored no proposal state"
