"""S-211: dashboard/src/effects.ts (S-949), judged through bun and tsc.

Each test writes one small TypeScript script into its tmp_path that imports dashboard/src/effects.ts
(and the action port beside it) by file URL, runs it with bun, and reads one JSON line back. The
module is imported inside the script, so a missing module fails each test on its own.

A read in StateParts is keyed by read name (S-812 fields_of); its value is given in both forms the
contract and its scenarios use: the read's answer envelope {status, body} as fields_of carries it and
the page reads it, and the bare body as the effect scenarios (T-454..T-475) hand it. Bodies are shaped
the way today's page reads them: a spine row's slice is its 'slice', a unit is cut when its key is in
the units read's cut.units, a stored repo is the repo read's 'repo', a rejection is the proposal read's
last_rejection {note, proposal}.
"""

import json
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SRC = ROOT / "dashboard" / "src"
EFFECTS = SRC / "effects.ts"
PORT = SRC / "actionport.ts"
BUN_TIMEOUT_S = 120
TSC_TIMEOUT_S = 300

ACTIONS = ["ratify", "reject", "cut_units", "set_repo", "set_labels", "emit_tickets", "set_delegation"]
EFFECT_READS = {
    "ratify": ["proposal", "spine"], "reject": ["proposal"], "cut_units": ["units"],
    "set_repo": ["repo"], "set_labels": ["labels"], "set_delegation": ["delegation"],
    "emit_tickets": ["units", "emission"],
}
CONTROL_VIEWS = {
    "ratify": ["queues"], "reject": ["queues"], "cut_units": ["order", "ship"],
    "set_repo": ["ship"], "set_labels": ["ship"], "set_delegation": ["ship"], "emit_tickets": ["ship"],
}
FORMS = ["envelope", "body"]


def _url(path: Path) -> str:
    return path.resolve().as_uri()


def run_ts(tmp_path: Path, body: str, data: object = None) -> object:
    """Run body in a bun script with E (effects), P (the action port) and DATA bound; it must
    call out(x) once. Returns x."""
    script = tmp_path / "probe.ts"
    script.write_text(
        "const E: any = await import(" + json.dumps(_url(EFFECTS)) + ");\n"
        "const P: any = await import(" + json.dumps(_url(PORT)) + ");\n"
        "const DATA: any = " + json.dumps(data) + ";\n"
        "function out(x: unknown) { console.log('@@' + JSON.stringify(x)); }\n"
        + body + "\n",
        encoding="utf-8",
    )
    r = subprocess.run(["bun", "run", str(script)], cwd=str(ROOT), capture_output=True,
                       text=True, encoding="utf-8", timeout=BUN_TIMEOUT_S)
    assert r.returncode == 0, f"bun exited {r.returncode}:\n{r.stdout}\n{r.stderr}"
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith("@@")]
    assert len(lines) == 1, r.stdout
    return json.loads(lines[0][2:])


def head_and_bundle():
    from mu_spec.dash.views import BUNDLE, HEAD

    return {k: list(v) for k, v in HEAD.items()}, list(BUNDLE)


def nulls(names) -> dict:
    return {n: None for n in names}


def parts(head=None, rest=None, run=None) -> dict:
    return {"head": head, "rest": rest, "run": run}


def read(form: str, body: object) -> object:
    """One read's value in StateParts: its answer envelope, or its bare body."""
    return {"status": 200, "body": body} if form == "envelope" else body


def carries(tmp_path, cases):
    """carriesEffect over each (action, parts) case."""
    return run_ts(tmp_path, "out(DATA.map(([a, p]: any) => E.carriesEffect(a, p)));", cases)


def shows(tmp_path, cases):
    """shows over each (action, target, parts) case."""
    return run_ts(tmp_path, "out(DATA.map(([a, t, p]: any) => E.shows(a, t, p)));", cases)


def ratify_target(tmp_path, mapping):
    return run_ts(tmp_path, "out({kind: 'proposal', proposal: P.proposalTarget(DATA, null)});", mapping)


def reject_target(tmp_path, mapping, note):
    return run_ts(tmp_path, "out({kind: 'proposal', proposal: P.proposalTarget(DATA[0], DATA[1])});",
                  [mapping, note])


# ---------- the proposal target ----------

def test_proposal_target_is_the_ports_function(tmp_path):
    """S-949#1: effects' proposalTarget is the very function object the action port exports."""
    got = run_ts(tmp_path, "out([typeof E.proposalTarget, E.proposalTarget === P.proposalTarget]);")
    # a second maker, or a wrapper around the port's, is a different object
    assert got == ["function", True]


def test_source_declares_no_maker_and_no_stringify():
    """S-949#2: the module's source declares no proposalTarget function and holds no JSON.stringify."""
    source = EFFECTS.read_text(encoding="utf-8")
    assert re.search(r"\bfunction\s*\*?\s*proposalTarget\b", source) is None
    assert re.search(r"\b(const|let|var)\s+proposalTarget\b", source) is None
    assert "JSON.stringify" not in source


def test_proposal_target_text(tmp_path):
    """S-949#3: member order, repeats and slice order never change the text; the note is part of it."""
    got = run_ts(tmp_path, """
      out([
        E.proposalTarget({b: ['S-2', 'S-1', 'S-1'], a: []}, null),
        E.proposalTarget({a: [], b: ['S-1', 'S-2']}, null),
        E.proposalTarget({a: [], b: ['S-1', 'S-2']}, 'why'),
      ]);""")
    assert got[0] == '[[["a",[]],["b",["S-1","S-2"]]],null]'
    assert got[1] == got[0]
    assert got[2] == '[[["a",[]],["b",["S-1","S-2"]]],"why"]'


# ---------- carriesEffect ----------

def test_carries_set_repo_not_on_spine_head(tmp_path):
    """S-949#4: carriesEffect('set_repo', parts of a spine head) is false; with repo in the rest it is true."""
    HEAD, _ = head_and_bundle()
    assert "repo" not in HEAD["spine"]
    got = carries(tmp_path, [
        ["set_repo", parts(nulls(HEAD["spine"]))],
        ["set_repo", parts(nulls(HEAD["spine"]), nulls(["repo"]))],
    ])
    assert got == [False, True]


def test_carries_ratify_needs_spine(tmp_path):
    """S-949#5: carriesEffect('ratify', parts holding proposal only) is false; reject on the same parts is true."""
    got = carries(tmp_path, [
        ["ratify", parts(nulls(["proposal"]))],
        ["ratify", parts(None, nulls(["proposal"]), {"id": "n:1"})],
        ["reject", parts(nulls(["proposal"]))],
        ["ratify", parts(nulls(["proposal"]), nulls(["spine"]))],
    ])
    assert got == [False, False, True, True]


def test_carries_ratify_on_queues_head(tmp_path):
    """S-949#6: carriesEffect('ratify', parts of a queues head from S-810 HEAD['queues']) is true."""
    HEAD, _ = head_and_bundle()
    got = carries(tmp_path, [
        ["ratify", parts(nulls(HEAD["queues"]))],
        ["reject", parts(nulls(HEAD["queues"]))],
        ["ratify", parts(nulls([n for n in HEAD["queues"] if n != "spine"]))],
    ])
    assert got == [True, True, False]


def test_carries_cut_units_on_order_head(tmp_path):
    """S-949#7: carriesEffect('cut_units', parts of an order head) is true; with no part, false."""
    HEAD, _ = head_and_bundle()
    got = carries(tmp_path, [
        ["cut_units", parts(nulls(HEAD["order"]))],
        ["cut_units", parts(None, None, None)],
    ])
    assert got == [True, False]


def test_carries_emit_tickets_on_ship_head(tmp_path):
    """S-949#8: carriesEffect('emit_tickets', parts of a ship head) is true; units and a run without emission, false."""
    HEAD, _ = head_and_bundle()
    got = carries(tmp_path, [
        ["emit_tickets", parts(nulls(HEAD["ship"]))],
        ["emit_tickets", parts(nulls(["units"]), None, {"id": "n:1"})],
        ["emit_tickets", parts(nulls(["units"]), nulls(["emission"]))],
    ])
    assert got == [True, False, True]


# ---------- shows: ratify ----------

def _row(entry, slice_):
    return {"id": entry, "title": entry, "derives_from": [], "depends_on": [], "slice": slice_}


def _spine(rows_in_s):
    """A spine read whose rows in s are rows_in_s, plus a row in another slice and one in none."""
    rows = [_row(e, "s") for e in rows_in_s] + [_row("S-9", "t"), _row("S-8", None)]
    return {"spine": rows}


def _proposal(status="none", last_rejection=None, proposal=None):
    return {"status": status, "proposal": {} if proposal is None else proposal, "note": "",
            "last_rejection": last_rejection}


def _ratify_parts(form, proposal_body, spine_body):
    return parts({"requests": None, "issues": None,
                  "proposal": read(form, proposal_body), "spine": read(form, spine_body)})


@pytest.mark.parametrize("form", FORMS)
def test_ratify_shows_on_spine_membership(tmp_path, form):
    """S-949#9: ratify of {s: [S-1, S-2]} shows on proposal status 'none', no rejection, and s holding exactly S-1, S-2."""
    target = ratify_target(tmp_path, {"s": ["S-1", "S-2"]})
    got = shows(tmp_path, [
        ["ratify", target, _ratify_parts(form, _proposal(), _spine(["S-1", "S-2"]))],
        # the rows' order in the spine read is no part of the slice's membership
        ["ratify", target, _ratify_parts(form, _proposal(), _spine(["S-2", "S-1"]))],
    ])
    assert got == [True, True]


@pytest.mark.parametrize("form", FORMS)
def test_ratify_false_with_third_row(tmp_path, form):
    """S-949#10: the same with a third row in s is false; with a member of s missing, also false."""
    target = ratify_target(tmp_path, {"s": ["S-1", "S-2"]})
    got = shows(tmp_path, [
        ["ratify", target, _ratify_parts(form, _proposal(), _spine(["S-1", "S-2", "S-3"]))],
        ["ratify", target, _ratify_parts(form, _proposal(), _spine(["S-1"]))],
    ])
    assert got == [False, False]


@pytest.mark.parametrize("form", FORMS)
def test_ratify_false_while_pending(tmp_path, form):
    """S-949#11: the same with status 'pending' is false."""
    target = ratify_target(tmp_path, {"s": ["S-1", "S-2"]})
    got = shows(tmp_path, [
        ["ratify", target, _ratify_parts(form, _proposal("pending", None, {"s": ["S-1", "S-2"]}),
                                         _spine(["S-1", "S-2"]))],
        ["ratify", target, _ratify_parts(form, _proposal("pending"), _spine(["S-1", "S-2"]))],
    ])
    assert got == [False, False]


@pytest.mark.parametrize("form", FORMS)
def test_ratify_false_with_rejection(tmp_path, form):
    """S-949#12: the same with last_rejection set is false."""
    target = ratify_target(tmp_path, {"s": ["S-1", "S-2"]})
    rejection = {"note": "why", "proposal": {"s": ["S-1", "S-2"]}}
    got = shows(tmp_path, [
        ["ratify", target, _ratify_parts(form, _proposal("none", rejection), _spine(["S-1", "S-2"]))],
    ])
    assert got == [False]


# ---------- shows: reject, set_repo, emit_tickets, cut_units ----------

@pytest.mark.parametrize("form", FORMS)
def test_reject_shows_pressed_mapping_and_note(tmp_path, form):
    """S-949#13: reject target proposalTarget(m, 'why') shows on last_rejection {m, 'why'}; note 'other' does not."""
    m = {"s": ["S-2", "S-1"], "t": []}
    why = reject_target(tmp_path, m, "why")
    other = reject_target(tmp_path, m, "other")
    ratify_form = ratify_target(tmp_path, m)

    def J(note):
        rejected = _proposal("none", {"note": note, "proposal": m})
        return parts({"requests": None, "issues": None, "proposal": read(form, rejected), "spine": None})

    got = shows(tmp_path, [
        ["reject", why, J("why")],
        ["reject", why, J("other")],      # the read's rejection carries another note
        ["reject", other, J("why")],      # the press carried another note
        ["reject", ratify_form, J("why")],  # a ratify-form target names no note
        ["reject", why, parts({"proposal": read(form, _proposal())})],  # no rejection
    ])
    assert got == [True, False, False, False, False]


@pytest.mark.parametrize("form", FORMS)
def test_set_repo_shows_stored_value(tmp_path, form):
    """S-949#14: set_repo {value 'o/n'} shows on a repo read holding 'o/n'; a read holding 'o/m' does not."""
    target = {"kind": "value", "value": "o/n"}
    got = shows(tmp_path, [
        ["set_repo", target, parts({"repo": read(form, {"repo": "o/n"})})],
        ["set_repo", target, parts({"repo": read(form, {"repo": "o/m"})})],
    ])
    assert got == [True, False]


@pytest.mark.parametrize("form", FORMS)
def test_emit_tickets_shows_on_run(tmp_path, form):
    """S-949#15: emit_tickets keys ['a'] shows when the answer's run is {id: 'n:1'}; with no run and nothing out, false."""
    target = {"kind": "units", "keys": ["a"]}
    units = {"cut": {"seq": 1, "at": 0, "units": [{"key": "a"}], "edges": {}, "waves": []},
             "drift": None, "live": None}
    head = {"units": read(form, units), "emission": read(form, {"already": {}})}
    got = shows(tmp_path, [
        ["emit_tickets", target, parts(head, None, {"id": "n:1"})],
        ["emit_tickets", target, parts(head, None, None)],
    ])
    assert got == [True, False]


@pytest.mark.parametrize("form", FORMS)
def test_cut_units_needs_every_key_cut(tmp_path, form):
    """S-949#16: cut_units keys ['a', 'b'] on units showing only 'a' cut is false; keys ['a'] is true."""
    def unit(k):
        return {"key": k, "anchor": k, "entries": [], "modules": [], "slices": [], "tests": False}

    # 'b' is in the live projection, never in the cut: live is no cut
    units = {"cut": {"seq": 1, "at": 0, "units": [unit("a")], "edges": {}, "waves": []},
             "drift": None, "live": {"units": [unit("a"), unit("b")], "edges": {}, "waves": []}}
    p = parts({"units": read(form, units), "modules": None, "spine": None})
    got = shows(tmp_path, [
        ["cut_units", {"kind": "units", "keys": ["a", "b"]}, p],
        ["cut_units", {"kind": "units", "keys": ["a"]}, p],
    ])
    assert got == [False, True]


# ---------- the static rules ----------

def _constants(tmp_path):
    return run_ts(tmp_path, "out({ER: E.EFFECT_READS, CV: E.CONTROL_VIEWS, DC: P.DRAWN_CONTROLS});")


def test_every_control_view_head_carries_effect_reads(tmp_path):
    """S-949#17: for every action a and view v in CONTROL_VIEWS[a], every EFFECT_READS[a] name is in HEAD[v]."""
    HEAD, BUNDLE = head_and_bundle()
    c = _constants(tmp_path)
    # the constants are the contract's, so the rule is checked over the real lists, not empty ones
    assert {a: sorted(v) for a, v in c["ER"].items()} == {a: sorted(v) for a, v in EFFECT_READS.items()}
    assert {a: sorted(v) for a, v in c["CV"].items()} == {a: sorted(v) for a, v in CONTROL_VIEWS.items()}
    missing = [(a, v, n) for a in ACTIONS for v in c["CV"][a] for n in c["ER"][a] if n not in HEAD.get(v, [])]
    assert missing == []
    assert sorted(n for a in ACTIONS for n in c["ER"][a] if n not in BUNDLE) == []


def test_control_views_inverted_equal_drawn_controls(tmp_path):
    """S-949#18: CONTROL_VIEWS inverted equals S-515 DRAWN_CONTROLS as sets per view."""
    c = _constants(tmp_path)
    inverted: dict[str, set] = {}
    for a, views in c["CV"].items():
        for v in views:
            inverted.setdefault(v, set()).add(a)
    assert inverted == {v: set(a) for v, a in c["DC"].items()}
    assert inverted == {"queues": {"ratify", "reject"}, "order": {"cut_units"},
                        "ship": {"cut_units", "set_repo", "set_labels", "set_delegation", "emit_tickets"}}


# ---------- tsc --strict ----------

def tsc(*files: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["bunx", "tsc", "--noEmit", "--strict", *[str(f) for f in files]], cwd=str(ROOT),
                          capture_output=True, text=True, encoding="utf-8", timeout=TSC_TIMEOUT_S)


def test_effects_compiles_strict_and_never_writes_a_mapping(tmp_path):
    """S-949#19: tsc --noEmit --strict over effects.ts reports no error; a ProposalMapping index-assigned fails (TS2542), a Record passed whole passes."""
    port = PORT.resolve().as_posix()[: -len(".ts")]

    bad = tmp_path / "bad.ts"
    bad.write_text(
        f'import type {{ ProposalMapping }} from "{port}";\n'
        'export function f(s: string): ProposalMapping {\n'
        '  const m: ProposalMapping = {};\n'
        '  m[s] = [];\n'
        '  return m;\n'
        '}\n', encoding="utf-8")
    r = tsc(bad)
    assert r.returncode != 0 and "TS2542" in r.stdout + r.stderr, r.stdout + r.stderr

    good = tmp_path / "good.ts"
    good.write_text(
        f'import {{ proposalTarget }} from "{port}";\n'
        'export function f(s: string): string {\n'
        '  const m: Record<string, string[]> = {};\n'
        '  m[s] = [];\n'
        '  m[s].push("S-1");\n'
        '  return proposalTarget(m, null);\n'
        '}\n', encoding="utf-8")
    r = tsc(good)
    assert r.returncode == 0 and r.stdout + r.stderr == "", r.stdout + r.stderr

    # the module itself: no error, so no index assignment, push or splice into a readonly mapping
    assert EFFECTS.exists(), f"{EFFECTS} is not written"
    r = tsc(EFFECTS)
    assert r.returncode == 0 and r.stdout + r.stderr == "", r.stdout + r.stderr
