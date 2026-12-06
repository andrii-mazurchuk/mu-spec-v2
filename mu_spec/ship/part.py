"""The Ship part: the one holder of the GitHub client, its background runs, delegated Ship and its reads (S-646).

build_ship builds one ShipPart from the one GitHubClient; it keeps the client and the one RunRegistry,
and builds the one ShipFacts every admission asks of a committed state. A press is admitted against a
writer snapshot: its checks and its ShipInputs are read from that state alone, so every ticket renders
the state the checks passed. A run's outcome is stored once, at its end, as appended Ship-log lines
through the writer; a failed append ends the run 'failed' with ship_failed. A run with no lines records
its ending event through record_ending. No exception leaves a run's thread.

Each ShipFacts answer is computed at one site, named in FACT_SOURCES: the work-unit engine's and the
graph engine's functions answered unchanged, the rest computed here. ship_read is the one function a
read calls for Ship values; get_emission answers the running unit's emission read key for key. The two
write handlers and the reason-form answering are defined in mu_spec.writes and re-exported unchanged;
this module is the handlers' only constructor.
"""

from __future__ import annotations

import dataclasses
import datetime
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from mu_spec.codec import (
    CUT_LOG_NAME,
    SHIP_LOG_NAME,
    LogRecord,
    ProjectRecord,
    thaw_value,
)
from mu_spec.github import GitHubClient
from mu_spec.outside import SystemClock
from mu_spec.refusals import Refused, refusal_body, refuse
from mu_spec.registry import Runtime
from mu_spec.rules.graph import gate_report, live_ids, retired_map, view_of
from mu_spec.rules.units import (
    cut_line,
    dead_end_body,
    drift,
    resolved_cut,
    retired_citations,
    unit_cycle,
    unit_waves,
    work_unit_answer,
)
from mu_spec.ship.access import Identity, access_check, learn_login
from mu_spec.ship.emission import (
    emission_summaries,
    shipped_preview,
    test_uses,
    unassigned_tests,
    undeclared_test_paths,
)
from mu_spec.ship.plan import (
    SHIP_SEQ_START,
    PlanOutcome,
    RollbackInputs,
    ShipInputs,
    completed_keys,
    latest_wired,
    lineage_keyed,
    live_issues,
    next_seq,
    rollback_plan,
    ship_plan,
    ship_seqs,
)
from mu_spec.ship.runs import Busy, EndPoint, Run, RunMarker, RunRegistry, Stale
from mu_spec.ship.sender import Sender
from mu_spec.store import Store
from mu_spec.writer import Built, Outcome, WriteCall
from mu_spec.writes.reasonform import REASON_FORM, answer_body, reason_body  # noqa: F401 -- re-exported unchanged
from mu_spec.writes.ship import (  # noqa: F401 -- re-exported unchanged
    CONDITION_FIELDS,
    CONDITIONS,
    EVENT_KINDS,
    DelegatedCutHandler,
    OutcomeHandler,
    failed_records,
    outcome_records,
)

UNNAMED_BUILD = "a build it cannot name"
SHIP_READ_MEMBERS = ("marked_view", "identity")   # the only ship members ship_read reads on a ship that is not a ShipPart
DASH_MEMBERS = ("marker", "progress_view", "set_generation_source", "learn_identity")   # 4
DASH_READ_MEMBERS = ("identity",)   # the one SHIP_READ_MEMBERS member the dashboard's snapshot taking also reads; 1
SETTINGS_KEYS = ("repo", "labels", "pickup", "issues", "orders", "lineage_keyed", "next_seq", "completed",
                 "ship_seqs")   # ShipFacts.settings' answer, in this order; 9
SHIP_TOOL_NAMES = ("auto_ship", "check_ship_access", "get_emission")   # TOOL_HANDLERS' keys, in this order; 3
UNITS_MODULE = "mu_spec.rules.units"   # the work-unit engine, shared with the cut and the units reads
GATES_MODULE = "mu_spec.rules.graph"   # the graph and gate engine, shared with check_gates
PART = "part"                    # a FACT_SOURCES value: computed in this module
FACT_SOURCES: Mapping[str, str] = {   # ShipFacts member -> where its answer is computed; 18 keys
    "latest_cut": "mu_spec.rules.units.resolved_cut", "unit_waves": "mu_spec.rules.units.unit_waves",
    "drift_since": "mu_spec.rules.units.drift", "retired_citations": "mu_spec.rules.units.retired_citations",
    "ticket_payloads": "mu_spec.rules.units.work_unit_answer", "retired_map": "mu_spec.rules.graph.retired_map",
    "dead_end_body": "mu_spec.rules.units.dead_end_body", "unit_cycle": "mu_spec.rules.units.unit_cycle",
    "gate_report": "mu_spec.rules.graph.gate_report", "gate_conditions": PART,
    "spec_ids": "mu_spec.rules.graph.live_ids", "st_only": PART, "shipped": PART, "tests_assigned": PART,
    "delegation": PART, "settings": PART, "serving_commit": PART, "take_cut": "mu_spec.rules.units.cut_line"}
EMISSION_HEAD = ("project", "running")   # get_emission's first keys; the run view's fields follow, only while a run exists
EMISSION_TAIL = ("cut_seq", "already", "shipped", "unassigned_tests", "undeclared_test_paths", "token", "identity",
                 "emissions", "build")   # the keys after the run's fields, in this order, always present; 9

_PERSON_SHIP, _DELEGATED_SHIP, _ROLLBACK = "person_ship", "delegated_ship", "rollback"
_PRESS_TOOLS = {_PERSON_SHIP: "emit_tickets", _DELEGATED_SHIP: "auto_ship", _ROLLBACK: "rollback_tickets"}
_SPEC, _TEST = "S", "T"
_TEST_SUFFIX = "-T"
_PERSON_LAYERS = ("I", "B", "A")   # the layers a delegated Ship must leave unchanged since the shipped cut
_ROLLBACK_KIND = "rollback"
_WITHDRAWN = "not_planned"
_TEXT_FIELDS = ("title", "purpose", "body")
# the running unit's st_only reasons, verbatim
_NOTHING_SHIPPED = "nothing has been shipped, so there is no cut to compare with"
_NO_MARKS = ("cut {seq} predates the per-layer marks a delegated Ship compares against; a person's cut and "
             "Ship set one")


# -- the facts ------------------------------------------------------------------------------------

class ShipFacts(Protocol):
    def latest_cut(self, state: ProjectRecord) -> Mapping | None: ...
    def unit_waves(self, cut: Mapping) -> tuple[tuple[str, ...], ...]: ...
    def drift_since(self, state: ProjectRecord, cut: Mapping) -> Mapping | None: ...
    def retired_citations(self, state: ProjectRecord, cut: Mapping) -> tuple: ...
    def ticket_payloads(self, state: ProjectRecord, cut: Mapping) -> Mapping[str, Mapping]: ...
    def retired_map(self, state: ProjectRecord) -> Mapping[str, str]: ...
    def dead_end_body(self, state: ProjectRecord, cut: Mapping) -> dict | None: ...
    def unit_cycle(self, cut: Mapping) -> tuple[str, ...] | None: ...
    def gate_report(self, state: ProjectRecord) -> dict: ...
    def gate_conditions(self, state: ProjectRecord) -> dict: ...
    def spec_ids(self, state: ProjectRecord) -> tuple[str, ...]: ...
    def st_only(self, state: ProjectRecord) -> bool: ...
    def shipped(self, state: ProjectRecord) -> bool: ...
    def tests_assigned(self, state: ProjectRecord) -> bool: ...
    def delegation(self, state: ProjectRecord) -> Mapping | None: ...
    def settings(self, state: ProjectRecord) -> Mapping: ...
    def serving_commit(self, runtime: Runtime) -> str | None: ...
    def take_cut(self, state: ProjectRecord, at: datetime.datetime, note: object) -> Built: ...


def _ship_docs(state: ProjectRecord) -> list[Mapping]:
    """The Ship log's line docs, in stored order."""
    log = state.logs.get(SHIP_LOG_NAME)
    if log is None:
        return []
    return [line.doc for line in log.lines if isinstance(line.doc, Mapping)]


def _modules(state: ProjectRecord) -> Mapping:
    modules = state.doc.get("modules")
    return modules if isinstance(modules, Mapping) else {}


def _id_number(identifier: str) -> int:
    return int(identifier.rsplit("-", 1)[1])


def _entries_by_id(state: ProjectRecord) -> dict[str, Mapping]:
    return {str(e.get("id")): e for e in view_of(state).entries}


def _live_t_bodies(state: ProjectRecord) -> list[tuple[str, str]]:
    """(id, body) for each live T entry, in identifier order."""
    by_id = _entries_by_id(state)
    return [(i, str(by_id[i].get("body") or "")) for i in live_ids(view_of(state), _TEST) if i in by_id]


class _Facts:
    """The one ShipFacts: each FACT_SOURCES function called once and answered unchanged; PART computed here."""

    def latest_cut(self, state: ProjectRecord) -> Mapping | None:
        return resolved_cut(state)

    def unit_waves(self, cut: Mapping) -> tuple[tuple[str, ...], ...]:
        return unit_waves(cut)

    def drift_since(self, state: ProjectRecord, cut: Mapping) -> Mapping | None:
        return drift(state, cut)

    def retired_citations(self, state: ProjectRecord, cut: Mapping) -> tuple:
        return retired_citations(state, cut)

    def ticket_payloads(self, state: ProjectRecord, cut: Mapping) -> Mapping[str, Mapping]:
        members = cut.get("members")
        if members is None:
            members = [u["key"] for u in cut.get("units") or ()]
        return {key: work_unit_answer(state, cut, key) for key in members}

    def retired_map(self, state: ProjectRecord) -> Mapping[str, str]:
        return retired_map(view_of(state))

    def dead_end_body(self, state: ProjectRecord, cut: Mapping) -> dict | None:
        return dead_end_body(state, cut)

    def unit_cycle(self, cut: Mapping) -> tuple[str, ...] | None:
        return unit_cycle(cut)

    def gate_report(self, state: ProjectRecord) -> dict:
        return gate_report(view_of(state))  # type: ignore[return-value]

    def spec_ids(self, state: ProjectRecord) -> tuple[str, ...]:
        return live_ids(view_of(state), _SPEC)

    def take_cut(self, state: ProjectRecord, at: datetime.datetime, note: object) -> Built:
        line, body = cut_line(state, at, note)
        return Built(body, 200, appends={CUT_LOG_NAME: (line,)})

    def serving_commit(self, runtime: Runtime) -> str | None:
        return serving_commit_of(runtime)

    def delegation(self, state: ProjectRecord) -> Mapping | None:
        value = state.doc.get("delegation")
        return value if isinstance(value, Mapping) else None

    def settings(self, state: ProjectRecord) -> Mapping:
        doc: Mapping[str, Any] = state.doc
        repo = doc.get("repo")
        log = _ship_docs(state)
        return {"repo": repo, "labels": tuple(doc.get("labels") or ()), "pickup": tuple(doc.get("pickup") or ()),
                "issues": live_issues(log, repo), "orders": latest_wired(log),
                "lineage_keyed": lineage_keyed(log), "next_seq": next_seq(log),
                "completed": completed_keys(log, repo), "ship_seqs": ship_seqs(log, repo)}

    def gate_conditions(self, state: ProjectRecord) -> dict:
        # the running unit's auto_ship_conditions 'gates', over the latest cut
        sound = bool(self.gate_report(state)["sound"])
        modules = bool(_modules(state))
        cut = self.latest_cut(state)
        dead_ends: list = []
        cycle: list | None = None
        dead_blockers: list[dict] = []
        if cut is not None:
            if sound:
                body = self.dead_end_body(state, cut)
                dead_ends = list(body["refused"]) if body else []
            found = self.unit_cycle(cut)
            cycle = list(found) if found else None
            issues = self.settings(state)["issues"]
            edges = cut.get("edges") or {}
            dead_blockers = [
                {"key": key, "blocker": blocker}
                for key in sorted(edges) if key in issues and not issues[key].get("settled")
                for blocker in edges[key]
                if blocker not in issues
                or (issues[blocker].get("settled") or {}).get("state_reason") == _WITHDRAWN
            ]
        return {"ok": sound and modules and not dead_ends and not cycle and not dead_blockers,
                "sound": sound, "modules": modules, "dead_ends": dead_ends, "cycle": cycle,
                "dead_blockers": dead_blockers}

    def _base(self, state: ProjectRecord) -> tuple[Mapping | None, object]:
        """The cut the latest Ship line on the manifest repo shipped, resolved, and the marks its line stored."""
        repo = state.doc.get("repo")
        history = [d for d in _ship_docs(state) if d.get("kind") != _ROLLBACK_KIND and d.get("repo") == repo]
        log = state.logs.get(CUT_LOG_NAME)
        if not history or log is None:
            return None, None
        wanted = history[-1].get("cut_seq")
        at = None
        for i, line in enumerate(log.lines):
            if isinstance(line.doc, Mapping) and line.doc.get("seq", line.n) == wanted:
                at = i
        if at is None:
            return None, None
        upto = ProjectRecord.from_doc(state.name, state.doc, logs={
            **state.logs, CUT_LOG_NAME: dataclasses.replace(log, lines=log.lines[:at + 1])})
        return resolved_cut(upto), log.lines[at].doc.get("marks")  # type: ignore[union-attr]

    def st_only(self, state: ProjectRecord) -> dict:  # type: ignore[override]
        # the running unit's form: an object holding its own 'ok', read by the delegated handler
        base, marks = self._base(state)
        if base is None:
            return {"ok": False, "base_cut": None, "reason": _NOTHING_SHIPPED}
        seq = base.get("seq")
        if not isinstance(marks, Mapping):
            return {"ok": False, "base_cut": seq, "reason": _NO_MARKS.format(seq=seq)}
        view = view_of(state)
        changed = {layer: [i for i in live_ids(view, layer) if _id_number(i) > int(marks.get(layer, 0))]
                   for layer in _PERSON_LAYERS}
        changed = {k: v for k, v in changed.items() if v}
        return {"ok": not changed, "base_cut": seq, "changed": changed}

    def shipped(self, state: ProjectRecord) -> dict:  # type: ignore[override]
        base, _ = self._base(state)
        issues = self.settings(state)["issues"]
        touched: set[str] = set()
        if base is not None:
            moved: Mapping[str, Any] = drift(state, base) or {}
            touched = {k for group in moved.get("changed") or () for k in [*group["was"], *group["now"]]}
            if moved.get("edges_changed"):
                groups = moved.get("changed") or ()
                live_keys = [*(moved.get("unchanged") or ()), *(k for g in groups for k in g["now"])]
                # the live edges are each live unit's get_work_unit 'follows'
                live_edges: dict[str, tuple] = {
                    k: tuple(work_unit_answer(state, base, k).get("follows") or ())  # type: ignore[arg-type]
                    for k in live_keys}
                base_edges = {str(k): tuple(v or ()) for k, v in (base.get("edges") or {}).items()}  # type: ignore[attr-defined]
                touched |= {k for k in set(base_edges) | set(live_edges)
                            if base_edges.get(k, ()) != live_edges.get(k, ())}
        unshipped = sorted(k for k in touched if k not in issues)
        return {"ok": base is not None and not unshipped, "touched": sorted(touched), "unshipped": unshipped}

    def tests_assigned(self, state: ProjectRecord) -> dict:  # type: ignore[override]
        modules = _modules(state)
        unassigned = unassigned_tests(live_ids(view_of(state), _TEST), modules)
        undeclared = undeclared_test_paths(_live_t_bodies(state), modules)
        return {"ok": not unassigned and not undeclared, "unassigned_tests": unassigned,
                "undeclared_test_paths": undeclared}


# -- reads ----------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ShipRead:
    marker: tuple[str, int, str | None]   # marked_view(project)[0]: (nonce, counter, login)
    run: dict | None                       # marked_view(project)[1]: the run view, None when no run in this process
    login: str | None                      # identity().login; None when no login is known
    type: str | None                       # identity().type; None when no login is known


def serving_commit_of(runtime: Runtime) -> str | None:
    """runtime.config.git_sha: the injected sha, else the install's commit, else None."""
    return runtime.config.git_sha


def record_ending(store: Store, records: Sequence[LogRecord]) -> None:
    """store.append_log per record, in order, each failure dropping that record alone."""
    for record in records:
        try:
            store.append_log(record)
        except Exception:  # noqa: BLE001, S112 -- a lifecycle record that cannot be written is dropped
            continue


def _refused(name: str, /, **kwargs: object) -> Outcome:
    try:
        refuse(name, **kwargs)  # type: ignore[arg-type]
    except Refused as r:
        return Outcome(r.status, answer_body(r))


# -- the part -------------------------------------------------------------------------------------

class ShipPart:
    def __init__(self, client: GitHubClient) -> None:
        self._client = client
        self._runs = RunRegistry(SystemClock())
        self.marker: RunMarker = self._runs.marker
        # its st_only, shipped and tests_assigned answer the running unit's condition objects, each holding its own 'ok'
        self.facts: ShipFacts = _Facts()  # type: ignore[assignment]
        self._lock = threading.Lock()
        self._identity: Identity | None = None
        self._learning = False

    def _sender(self, runtime: Runtime) -> Sender:
        return Sender(self._client, time.sleep, runtime.clock.monotonic)

    # -- the registry, for reads and the dashboard

    def run_view(self, project: str) -> dict | None:
        return self._runs.view(project)

    def marked_view(self, project: str) -> tuple[tuple[str, int, str | None], dict | None]:
        return self._runs.marked_view(project)

    def progress_view(self, project: str) -> tuple[dict | None, EndPoint | None]:
        return self._runs.progress_view(project)

    def set_generation_source(self, fn: Callable[[str], int | None]) -> None:
        self._runs.set_generation_source(fn)

    # -- the login

    def identity(self) -> Identity | None:
        with self._lock:
            return self._identity

    def _learned(self, identity: Identity) -> None:
        with self._lock:
            self._identity = identity
        self.marker.learn(identity.login)

    def learn_identity(self, runtime: Runtime) -> None:
        with self._lock:
            if self._identity is not None or runtime.config.github_token is None or self._learning:
                return
            self._learning = True
        sender = self._sender(runtime)
        threading.Thread(target=self._learn, args=(sender,), name="ship:login", daemon=True).start()

    def _learn(self, sender: Sender) -> None:
        try:
            identity = learn_login(sender)
            if identity is not None:
                self._learned(identity)
        finally:
            with self._lock:
                self._learning = False

    def check_access(self, runtime: Runtime, args: Mapping) -> Outcome:
        project = args.get("project")
        w = runtime.registry.writer(project)  # type: ignore[arg-type]
        state = w.snapshot() if w is not None else None
        if state is None:
            return _refused("UNKNOWN_PROJECT", project=project)
        token = runtime.config.github_token
        repo = self.facts.settings(state)["repo"]
        body, identity = access_check(project, repo, token,  # type: ignore[arg-type]
                                      self._sender(runtime) if token is not None else None)
        if identity is not None:
            self._learned(identity)
        return Outcome(200, body)

    # -- presses

    def press_ship(self, runtime: Runtime, project: str, args: Mapping) -> Outcome:
        build = args.get("build")
        if isinstance(build, str) and build.strip():
            given = build.strip()
            serving = self.facts.serving_commit(runtime)
            if serving is None or not serving.startswith(given):
                return _refused("SHIP_BUILD_MISMATCH",
                                extra={"emitted": False, "project": project, "build": serving, "reason": None},
                                given=given, serving=serving or UNNAMED_BUILD)
        admitted = self._admit(runtime, project, _PERSON_SHIP, args)
        if isinstance(admitted, Outcome):
            return admitted
        return Outcome(202, {"project": project, "run_id": admitted.run_id, "started": True})

    def press_rollback(self, runtime: Runtime, project: str, args: Mapping) -> Outcome:
        while True:
            gen = self._runs.generation(project)
            w = runtime.registry.writer(project)
            state = w.snapshot() if w is not None else None
            try:
                if state is not None:
                    settings = self.facts.settings(state)
                    cut = self.facts.latest_cut(state)
                    repo, issues, pickup = settings["repo"], settings["issues"], settings["pickup"]
                    seq, seqs, latest = settings["next_seq"], settings["ship_seqs"], cut.get("seq") if cut else None
                else:
                    repo, issues, pickup, seq, seqs, latest = None, {}, (), SHIP_SEQ_START, (), None
            except Refused as r:
                return Outcome(r.status, answer_body(r))
            inputs = RollbackInputs(project=project, known=state is not None, repo=repo,
                                    token=runtime.config.github_token, latest_cut_seq=latest,
                                    cut_seq=args.get("cut_seq"), issues=issues, pickup=pickup, next_seq=seq,
                                    ship_seqs=seqs)
            try:
                run = self._runs.admit(project, _ROLLBACK, inputs, gen)
            except Stale:
                continue
            except Busy as b:
                return _refused("EMISSION_RUNNING", project=project, run_id=b.run_id)
            self._start(runtime, run, args)
            return Outcome(202, {"project": project, "run_id": run.run_id, "started": True})

    def auto_ship(self, runtime: Runtime, args: Mapping) -> Outcome:
        project = args.get("project")
        w = runtime.registry.writer(project)  # type: ignore[arg-type]
        if w is None:
            return _refused("UNKNOWN_PROJECT", project=project)
        h = DelegatedCutHandler(self.facts, self._runs, runtime.config.github_token is not None)
        cut = w.submit(WriteCall("auto_ship", args, args.get("actor"), None, False), h)  # type: ignore[arg-type]
        if h.refused is not None:
            return Outcome(h.refused.status, answer_body(h.refused))
        if not 200 <= cut.status < 300:
            return cut
        check = h._check or {}
        admitted = self._admit(runtime, project, _DELEGATED_SHIP, args)  # type: ignore[arg-type]
        if isinstance(admitted, Outcome):
            return admitted
        return Outcome(202, {"project": project, "run_id": admitted.run_id, "started": True,
                             "cut_seq": cut.body.get("seq"), "base_cut": check.get("base_cut"),
                             "conditions": check.get("conditions")})

    def _admit(self, runtime: Runtime, project: str, kind: str, args: Mapping) -> Run | Outcome:
        facts = self.facts
        while True:
            gen = self._runs.generation(project)
            w = runtime.registry.writer(project)
            state = w.snapshot() if w is not None else None
            if state is None:
                return _refused("UNKNOWN_PROJECT", project=project)
            try:
                cut = facts.latest_cut(state)
                settings = facts.settings(state)
                if cut is not None:
                    dead = facts.dead_end_body(state, cut)
                    if dead is not None:
                        return Outcome(400, dead)
                    found = facts.unit_cycle(cut)
                    if found:
                        cycle = list(found)
                        return _refused("SHIP_UNIT_CYCLE", extra={
                            "emitted": False, "refused": [{"cycle": cycle}], "cycle": cycle, "reason": None,
                            "project": project, "repo": settings["repo"], "cut_seq": cut.get("seq")},
                            path=" -> ".join(cycle))
                inputs = ShipInputs(
                    project=project, kind=kind, repo=settings["repo"], token=runtime.config.github_token, cut=cut,
                    cut_waves=facts.unit_waves(cut) if cut is not None else (),
                    drift=facts.drift_since(state, cut) if cut is not None else None,
                    retired_citations=facts.retired_citations(state, cut) if cut is not None else (),
                    labels=settings["labels"], pickup=settings["pickup"], issues=settings["issues"],
                    orders=settings["orders"], lineage_keyed=settings["lineage_keyed"],
                    next_seq=settings["next_seq"], waves=args.get("waves"), unit=args.get("unit"),
                    payloads=facts.ticket_payloads(state, cut) if cut is not None else {},
                    retired=facts.retired_map(state), completed=settings["completed"])
            except Refused as r:
                return Outcome(r.status, answer_body(r))
            try:
                run = self._runs.admit(project, kind, inputs, gen)
            except Stale:
                continue
            except Busy as b:
                return _refused("EMISSION_RUNNING", project=project, run_id=b.run_id)
            self._start(runtime, run, args)
            return run

    # -- a run

    def _start(self, runtime: Runtime, run: Run, args: Mapping) -> None:
        threading.Thread(target=self._run, args=(runtime, run, args), name=f"ship:{run.project}",
                         daemon=True).start()

    def _run(self, runtime: Runtime, run: Run, args: Mapping) -> None:
        runs = self._runs
        outcome: PlanOutcome | None = None
        error: str | None = None
        # 1. plan
        try:
            plan = rollback_plan if run.kind == _ROLLBACK else ship_plan
            outcome = plan(run.inputs, self._sender(runtime), run, runs)  # type: ignore[arg-type]
        except Exception as e:  # noqa: BLE001 -- the run ends 'failed', nothing leaves its thread
            outcome, error = None, f"{type(e).__name__}: {e}"
        # 2. store
        submitted = append_failed = False
        if outcome is not None and outcome.lines:
            try:
                w = runtime.registry.writer(run.project)
                if w is not None:
                    submitted = True
                    w.submit(WriteCall(_PRESS_TOOLS[run.kind], args, args.get("actor"), None, False),  # type: ignore[arg-type]
                             OutcomeHandler(run, runs, outcome.result, outcome.lines))  # type: ignore[arg-type]
            except Exception as e:  # noqa: BLE001
                append_failed, error = True, f"{type(e).__name__}: {e}"
        # 3. records through the part's own path, when the writer did not record them
        try:
            if append_failed:
                record_ending(runtime.store, failed_records(run, error, runtime.clock.now()))  # type: ignore[arg-type]
            elif not submitted:
                result = outcome.result if outcome is not None else None
                record_ending(runtime.store, outcome_records(run, result, runtime.clock.now()))
        except Exception:  # noqa: BLE001, S110 -- an ending record that cannot be formed is dropped
            pass
        # 4. finish, 5. end
        if error is not None:
            runs.finish(run, "failed", None, error)
        else:
            runs.finish(run, "done", outcome.result if outcome is not None else None, None)
        runs.end(run)


def build_ship(client: GitHubClient) -> ShipPart:
    """The ShipBuilder passed to build_runtime; called once."""
    return ShipPart(client)


def ship_read(runtime: Runtime, project: str) -> ShipRead:
    """The one function a read handler calls for Ship values; never waits on GitHub."""
    ship = runtime.ship
    marker, run = ship.marked_view(project)  # type: ignore[attr-defined]
    ident = ship.identity()  # type: ignore[attr-defined]
    read = ShipRead(marker=marker, run=run, login=ident.login if ident is not None else None,
                    type=ident.type if ident is not None else None)
    if ident is None and isinstance(ship, ShipPart):
        ship.learn_identity(runtime)
    return read


# -- the tools ------------------------------------------------------------------------------------

def auto_ship_tool(runtime: Runtime, args: Mapping) -> Outcome:
    return runtime.ship.auto_ship(runtime, args)  # type: ignore[attr-defined,no-any-return]


def check_ship_access_tool(runtime: Runtime, args: Mapping) -> Outcome:
    return runtime.ship.check_access(runtime, args)  # type: ignore[attr-defined,no-any-return]


def _texts(state: ProjectRecord, units: Mapping[str, Mapping]) -> dict[str, list[str]]:
    """Each test unit's entries' title, purpose and body, as the stored entries hold them."""
    by_id = _entries_by_id(state)
    return {key: [str(by_id[i].get(f) or "") for i in unit.get("entries") or () if i in by_id for f in _TEXT_FIELDS]
            for key, unit in units.items() if key.endswith(_TEST_SUFFIX)}


def get_emission(runtime: Runtime, args: Mapping) -> Outcome:
    """How far an emission has got and what earlier ones created; writes and sends nothing."""
    project = args.get("project")
    state = runtime.store.read(project)  # type: ignore[arg-type]
    if state is None:
        return _refused("UNKNOWN_PROJECT", project=project)
    sr = ship_read(runtime, project)  # type: ignore[arg-type]
    try:
        emissions = emission_summaries(state.logs.get(SHIP_LOG_NAME))
    except Refused as r:
        return Outcome(r.status, refusal_body(r))
    running = sr.run is not None and sr.run["phase"] == "running"
    cut = resolved_cut(state)
    repo = state.doc.get("repo")
    already: dict = {}
    if cut is not None and repo is not None:
        already = thaw_value(live_issues(_ship_docs(state), repo))  # type: ignore[arg-type,assignment]
    shipped = None
    if cut is not None and not running:
        units = {str(u["key"]): u for u in cut.get("units") or ()}  # type: ignore[attr-defined]
        uses = test_uses(units, _texts(state, units))
        shipped = shipped_preview({"members": list(units), "edges": cut.get("edges") or {}}, already, uses)
    modules = _modules(state)
    token = runtime.config.github_token
    body: dict = {"project": project, "running": running}
    if sr.run is not None:
        body.update((k, v) for k, v in sr.run.items() if k != "running")
    body.update({
        "cut_seq": cut.get("seq") if cut is not None else None,
        "already": already,
        "shipped": shipped,
        "unassigned_tests": unassigned_tests(live_ids(view_of(state), _TEST), modules),
        "undeclared_test_paths": undeclared_test_paths(_live_t_bodies(state), modules),
        "token": token is not None and bool(token.strip()),
        "identity": {"login": sr.login, "type": sr.type} if sr.login is not None else None,
        "emissions": emissions,
        "build": serving_commit_of(runtime),
    })
    return Outcome(200, body)


TOOL_HANDLERS: Mapping[str, Callable[[Runtime, Mapping], Outcome]] = {
    "auto_ship": auto_ship_tool, "check_ship_access": check_ship_access_tool, "get_emission": get_emission}
