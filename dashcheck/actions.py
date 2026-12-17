"""The action page check, dashcheck.actions (S-678).

Acceptance and test only; never imported by mu_spec. The served page runs in the browser check's host
page, framed through the forwarding stand-in (S-374) in front of the rebuilt unit, and every scenario
presses the one project its preparation raised: after restore and S-680's prepare, prepared_project
finds the project whose stored files differ from the pristine copy's. Each of the seven actions is
pressed in each of the four modes at today's press point with its 'ok' case's values; what the page
shows is read from the page itself after every change it draws and judged against the forwarding
stand-in's log, presses are counted at the stand-in, the page's forms are held to the catalogue and to
both units' recorded answers, and action answer times are reported for every project of the copy,
quiet and under the check's own issue writes. A failed judgement is a fault in the ActionPageReport,
never raised.
"""

from __future__ import annotations

import http.client
import itertools
import json
import os
import re
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from actioncheck import ActionVerdict, cases, stored_files
from dashcheck.answers import answer_faults, from_forward, from_verdicts
from dashcheck.browser import (
    ASK_INTERVAL_S,
    HOST_PAGE,
    PREFIX,
    WAIT_S,
    _iframe_page,
    _token_rule,
)
from dashcheck.cost import (
    LOADED_PROJECTS,
    RUN_HOLD_S,
    SHIP_PROGRESS_INTERVAL_S,
    WRITE_PERIOD_S,
)
from dashcheck.forms import read_tables, table_faults
from dashcheck.forward import MODES, NODE_GIVE_UP, Forwarded, ForwardingStandIn
from dashcheck.slowship import Releaser, slow_script
from mu_spec.dash.settle import NODE_TIMEOUT_S
from mu_spec.declarations import ACTIONS, TOOLS, find_action
from mu_spec.outside import PROJECTS_SUBDIR
from mu_spec.server import PAGE_ROUTE
from shipcheck.judge import scenario
from shipcheck.launch import launch
from shipcheck.standin import Script, StandIn
from startcheck.runner import REACH_HOST, UnitCommand, restore, stop
from startcheck.variants import STORE

__all__ = [
    "LOADED_KIND", "LOADED_RAISED_BY", "LOADED_WRITE_TOOL", "REPEAT_PRESSES", "TIMED_CONDITIONS",
    "ActionPageReport", "Prepare", "Scenario", "prepared_project", "ranked_projects", "run", "scenarios",
]

REPEAT_PRESSES = 3                # presses per scenario on a held control, from each screen in control_views[action]
TIMED_CONDITIONS = ("quiet", "loaded")   # the answer-time passes; 2
LOADED_WRITE_TOOL = "raise_issue"        # the one tool the loaded pass writes with
LOADED_KIND = "additive"
LOADED_RAISED_BY = "actionpage"   # the loaded writes' kind and raised_by; claim 'loaded write <n>', n from 1
Prepare = Callable[[str, str], None]   # (store_prep, check_root) -> None: S-680 prepare

SKIPPED_ACTION = "rollback_tickets"      # its presses are left wholly to the Ship check
SHIP_ACTION = "emit_tickets"
SHIP_PREP_SCENARIO = "empty_repo"        # the Ship check scenario whose preparation and script Ship presses use
PROPOSAL_ACTIONS = ("ratify", "reject")  # a settled press removes the waiting proposal, and its controls with it
FOLLOW_WINDOW_S = 0.5     # a read sent this soon after an outcome, and not as a background ask, was sent because of it
BACKGROUND_GAP_S = ASK_INTERVAL_S - 1.0  # a screen read this long after the one before it is the page's background ask
SWITCH_QUIET_S = 1.5      # reads this soon after the check's own view switch are the switch's
COUNT_WAIT_S = 1.0        # how long a press's action request is waited for at the stand-in
RESEND_S = 1.0            # the browser's own resend of a request closed unanswered arrives within this
DRAW_WAIT_S = 300.0       # the longest the first draw of the control may take; the unit prepares a fresh store first
POLL_S = 0.1              # how often the page's drawn record and the stand-in's log are read
REFRESH_WAIT_S = 3.0      # after a Ship run's 'ended' answer, how long its one end-of-run refresh is waited for
SCENARIO_WAIT_S = NODE_TIMEOUT_S + 4 * ASK_INTERVAL_S + 15.0   # the longest a scenario waits for its last state
SHIP_WAIT_S = SCENARIO_WAIT_S + RUN_HOLD_S + 60.0
CALL_TIMEOUT_S = 60.0     # one request of the check's own; the unit closes an action it will not answer by node_timeout
PROGRESS_GAP_S = 2 * SHIP_PROGRESS_INTERVAL_S + 0.5   # 'about once a second', a timer's lateness allowed

_GIVE_UP_MODES = ("commit_give_up", "give_up_commit_late")
_TOOL = {t.name: t for t in TOOLS}
_ACTION = {a.name: a for a in ACTIONS}


@dataclass(frozen=True)
class Scenario:
    action: str
    mode: str
    store_prep: str    # the action's S-680 'ok' case store_prep; for emit_tickets, S-679 scenario('empty_repo').store_prep
    values: Mapping[str, object]   # the action's 'ok' case body (S-680 ActionCase.body); {} for emit_tickets


@dataclass(frozen=True)
class ActionPageReport:
    scenario_faults: tuple[str, ...]    # each names action, mode, the pressed project and what was shown when
    count_faults: tuple[str, ...]       # a press whose received() increase is not 1 on an available control or not 0 on an unavailable one
    forms_faults: tuple[str, ...]       # S-473 table_faults, then S-227 answer_faults
    answer_times: tuple[tuple[str, str, str, float], ...]   # (project, action, 'quiet' | 'loaded', relay-to-answer seconds); reported, never gated
    unknown_by_wait: tuple[tuple[str, str, int], ...]       # (project, action, presses whose unit answer came after NODE_TIMEOUT_S from the relay); reported
    passed: bool                        # scenario_faults, count_faults and forms_faults all empty


# -- the scenarios and the pressed project ----------------------------------------------------------

def scenarios() -> tuple[Scenario, ...]:
    """Every ACTIONS member but rollback_tickets, in ACTIONS order, each in every MODES member in MODES order."""
    ok = {c.action: c for c in cases() if c.case == "ok"}
    out: list[Scenario] = []
    for spec in ACTIONS:
        if spec.name == SKIPPED_ACTION:
            continue
        if spec.name == SHIP_ACTION:
            prep, values = scenario(SHIP_PREP_SCENARIO).store_prep, {}
        else:
            prep, values = ok[spec.name].store_prep, dict(ok[spec.name].body)
        out.extend(Scenario(spec.name, mode, prep, values) for mode in MODES)
    return tuple(out)


def _files(folder: str) -> dict[str, bytes]:
    """Relative '/'-separated path -> bytes of every regular file under folder, as S-680 stored_files reads them."""
    out: dict[str, bytes] = {}
    for where, _, names in os.walk(folder):
        for name in names:
            path = os.path.join(where, name)
            if os.path.isfile(path):
                with open(path, "rb") as f:
                    out[os.path.relpath(path, folder).replace(os.sep, "/")] = f.read()
    return out


def prepared_project(check_root: str, pristine_store: str) -> str:
    """The one project whose directory under check_root's store is absent from the pristine store or holds
    other files or bytes; ValueError when none or more than one."""
    projects = os.path.join(check_root, STORE, PROJECTS_SUBDIR)
    pristine = os.path.join(pristine_store, PROJECTS_SUBDIR)
    changed = []
    for name in sorted(os.listdir(projects)):
        if not os.path.isdir(os.path.join(projects, name)):
            continue
        before = os.path.join(pristine, name)
        if not os.path.isdir(before) or stored_files(check_root, name) != _files(before):
            changed.append(name)
    if len(changed) != 1:
        raise ValueError(f"the preparation changed {len(changed)} projects, not one: {changed}")
    return changed[0]


# -- the unit's tools over HTTP ---------------------------------------------------------------------

def _tool_path(name: str, project: str | None = None) -> tuple[str, str]:
    spec = _TOOL[name]
    path = "/" + spec.path.lstrip("/")
    if project is not None:
        path = path.replace("{project}", urllib.parse.quote(project, safe=""))
    return spec.method, path


def _call(port: int, method: str, path: str, body: Mapping[str, object]) -> tuple[int, bytes] | None:
    """One request with a JSON body; (status, body bytes), or None when closed with no answer."""
    conn = http.client.HTTPConnection(REACH_HOST, port, timeout=CALL_TIMEOUT_S)
    try:
        conn.request(method, path, body=json.dumps(dict(body)).encode("utf-8"),
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        return resp.status, resp.read()
    except (OSError, http.client.HTTPException):
        return None
    finally:
        conn.close()


def _listing(port: int, name: str, project: str | None = None) -> list[Any]:
    """The one list-valued field of a read tool's answer; ValueError when it answers otherwise."""
    got = _call(port, *_tool_path(name, project), {})
    if got is None or got[0] != 200:
        raise ValueError(f"{name} {project or ''} answered {got and got[0]}: {got and got[1][:300]!r}")
    doc = json.loads(got[1])
    if isinstance(doc, list):
        return doc
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else []
    if len(lists) != 1:
        raise ValueError(f"{name} {project or ''} holds no single listing: {got[1][:300]!r}")
    return lists[0]


def _spine_ids(port: int, project: str) -> list[str]:
    return [e["id"] for e in _listing(port, "get_spine", project) if isinstance(e, dict) and isinstance(e.get("id"), str)]


def ranked_projects(port: int) -> tuple[str, ...]:
    """Every project list_projects lists, by descending count of the entries its get_spine read lists, ties by name."""
    names = [p if isinstance(p, str) else p["name"] for p in _listing(port, "list_projects")]
    if not names:
        raise ValueError("the unit lists no project")
    counts = {p: len(_listing(port, "get_spine", p)) for p in names}
    return tuple(sorted(names, key=lambda p: (-counts[p], p)))


# -- the page in the browser ------------------------------------------------------------------------

# What the drawn page says of one action's control: whether the control is drawn, its record's words and
# whether it is disabled; 'gone' when the queues view draws its proposal block with no controls in it.
_TRACE_JS = r"""(() => {
  window.__trace = []; window.__watch = null; let last = null;
  const button = (re) => [...document.querySelectorAll('button')].find((b) => re.test(b.innerText.trim()));
  const row = (label) => [...document.querySelectorAll('.settings > div')].find((d) => {
    const l = d.querySelector('label'); return l !== null && l.innerText.trim() === label; });
  const of = (box, ctl) => box === null || box === undefined || ctl === null || ctl === undefined ? null
    : { marks: (box.querySelector('.marks') || { innerText: '' }).innerText, disabled: !!ctl.disabled };
  const find = {
    ratify: () => { const b = button(/^Ratify/); return b ? of(b.parentElement, b) : null; },
    reject: () => { const b = button(/^Reject with note$/); return b ? of(b.parentElement, b) : null; },
    cut_units: () => { const b = button(/^(Re-cut|Cut) work units$/); return b ? of(b.parentElement, b) : null; },
    set_repo: () => { const r = row('Repo'); return r ? of(r, r.querySelector('button')) : null; },
    set_labels: () => { const r = row('Labels'); return r ? of(r, r.querySelector('button')) : null; },
    set_delegation: () => { const r = [...document.querySelectorAll('.settings > div')].find((d) =>
      d.querySelector('input[type=checkbox]')); return r ? of(r, r.querySelector('input[type=checkbox]')) : null; },
    emit_tickets: () => { const c = document.querySelector('.confirm');
      if (c) return { marks: ([...c.children].find((e) => e.classList.contains('marks')) || { innerText: '' }).innerText,
                      disabled: !!c.querySelector('button').disabled };
      const r = document.querySelector('.run-button .control'); return r ? of(r, r.querySelector('button')) : null; },
  };
  const state = () => {
    const a = window.__watch; if (a === null) return null;
    const got = find[a]();
    if (got !== null) return { drawn: true, gone: false, marks: got.marks.trim(), disabled: got.disabled };
    const block = document.querySelector('[data-block=proposal]');
    const gone = (a === 'ratify' || a === 'reject') && block !== null && block.querySelector('button') === null;
    return { drawn: false, gone, marks: '', disabled: true };
  };
  const look = () => {
    const s = state(); if (s === null) return;
    const k = JSON.stringify(s); if (k === last) return; last = k;
    window.__trace.push({ t: performance.timeOrigin + performance.now(), ...s });
  };
  window.__look = look;
  new MutationObserver(look).observe(document, { subtree: true, childList: true, attributes: true, characterData: true });
})();"""


@dataclass(frozen=True)
class _Shown:
    at: float        # time.monotonic() of the draw
    word: str        # 'absent' | 'gone' | 'waiting' | 'done' | 'nc_off' | 'nc_on' | 'failed'
    marks: str
    disabled: bool


def _word(s: Mapping[str, Any]) -> str:
    if not s["drawn"]:
        return "gone" if s["gone"] else "absent"
    marks = s["marks"]
    if marks == "":
        return "none"
    if marks.startswith("waiting"):
        return "waiting"
    if marks.startswith("done"):
        return "done"
    if marks.startswith("not confirmed"):
        return "nc_off" if s["disabled"] else "nc_on"
    return "failed"


class _Page:
    """The page framed in the host page through the forwarding stand-in, in one fresh browser context."""

    def __init__(self, browser: Any, fwd: ForwardingStandIn, action: str) -> None:
        self.origin = f"http://{REACH_HOST}:{fwd.port}"
        self.context = browser.new_context(viewport={"width": 1440, "height": 1100})
        self.context.add_init_script(_TRACE_JS)
        host = _iframe_page(_token_rule(), PREFIX + PAGE_ROUTE.lstrip("/")).encode("utf-8")
        self.context.route(self.origin + HOST_PAGE + "*", lambda route: route.fulfill(
            status=200, content_type="text/html; charset=utf-8", body=host))
        self.tab = self.context.new_page()
        self.action = action
        self.trace: list[_Shown] = []
        self.switches: list[float] = []
        self._skew = time.time() - time.monotonic()

    def open(self) -> None:
        self.tab.goto(self.origin + HOST_PAGE)
        deadline = time.monotonic() + WAIT_S
        while self.doc() is None:
            if time.monotonic() > deadline:
                raise TimeoutError("the framed page never loaded")
            time.sleep(POLL_S)
        self.doc().wait_for_load_state()
        self.doc().evaluate(f"() => {{ window.__watch = {json.dumps(self.action)}; window.__look(); }}")

    def close(self) -> None:
        self.context.close()

    def doc(self) -> Any:
        for f in self.tab.frames:
            if f != self.tab.main_frame and f.url.startswith(self.origin + PREFIX):
                return f
        return None

    def read(self) -> list[_Shown]:
        """The draws recorded since the last read, added to the trace."""
        got = self.doc().evaluate("() => window.__trace.splice(0)")
        new = [_Shown(g["t"] / 1000.0 - self._skew, _word(g), g["marks"], g["disabled"]) for g in got]
        self.trace.extend(new)
        return new

    def now(self) -> _Shown | None:
        self.read()
        return self.trace[-1] if self.trace else None

    def choose_project(self, project: str) -> None:
        picker = self.doc().locator("[data-block=project] select").first
        deadline = time.monotonic() + WAIT_S
        while picker.is_disabled(timeout=WAIT_S * 1000):
            if time.monotonic() > deadline:
                raise TimeoutError("the project list never loaded")
            time.sleep(POLL_S)
        picker.select_option(label=project, timeout=WAIT_S * 1000)

    def choose_view(self, view: str) -> None:
        title = {"queues": "Queues", "order": "Order", "ship": "Ship"}.get(view, view.title())
        self.switches.append(time.monotonic())
        self.doc().locator("[data-block=views] button").filter(
            has_text=_starts(title)).first.click(timeout=WAIT_S * 1000)

    def wait_drawn(self, project: str) -> bool:
        """Until the watched control is drawn on the chosen project, the unit's preparation of it included."""
        deadline = time.monotonic() + DRAW_WAIT_S
        while time.monotonic() < deadline:
            s = self.now()
            title = self.doc().evaluate("() => (document.querySelector('h1') || { innerText: '' }).innerText")
            if s is not None and s.word not in ("absent", "gone") and title.endswith(f"· {project}"):
                return True
            time.sleep(POLL_S)
        return False

    def wait_shown(self) -> bool:
        """Until the watched control is drawn again after a view switch."""
        deadline = time.monotonic() + WAIT_S
        while time.monotonic() < deadline:
            s = self.now()
            if s is not None and s.word not in ("absent", "gone"):
                return True
            time.sleep(POLL_S)
        return False

    def click(self, text_re: str, scope: str = "button", force: bool = False) -> None:
        self.doc().locator(scope).filter(has_text=_matching(text_re)).first.click(
            timeout=WAIT_S * 1000, force=force)

    def fill(self, row_label: str, text: str) -> None:
        """Types text into the settings row's field and commits it as a person does, by Enter."""
        for _ in range(3):
            box = self.doc().locator(".settings > div").filter(
                has=self.doc().locator("label", has_text=_matching("^" + _escape(row_label) + "$"))
            ).locator("input[type=text]").first
            box.fill(text, timeout=WAIT_S * 1000)
            box.press("Enter")
            again = self.doc().locator(".settings > div").filter(
                has=self.doc().locator("label", has_text=_matching("^" + _escape(row_label) + "$"))
            ).locator("input[type=text]").first
            if again.input_value(timeout=WAIT_S * 1000) == text:
                return
        raise TimeoutError(f"the {row_label} field did not keep {text!r}")


def _escape(text: str) -> str:
    return re.escape(text)


def _matching(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)


def _starts(title: str) -> re.Pattern[str]:
    return re.compile(r"^\s*" + re.escape(title) + r"(?:\s|·|$)")


# -- pressing ------------------------------------------------------------------------------------------

def _actions(log: Sequence[Forwarded], action: str) -> list[Forwarded]:
    return [e for e in log if e.kind == "action" and e.action == action]


def _sends(entries: Sequence[Forwarded]) -> list[list[Forwarded]]:
    """The page's own sends among action requests, each with the browser's resends of it: the browser
    resends a request once on its own when a kept-alive connection closes with no answer, so a request
    arriving within RESEND_S of the close of one answered nothing is that same send. The close is the
    arrival when the stand-in dropped it, else node_timeout after its relay, when the unit closes it."""
    out: list[list[Forwarded]] = []
    for e in entries:
        if out:
            last = out[-1][-1]
            closed = last.at if last.relayed_at is None else last.relayed_at + NODE_TIMEOUT_S
            if last.answered is None and -RESEND_S <= e.at - closed <= RESEND_S:
                out[-1].append(e)
                continue
        out.append([e])
    return out


def _held_control(page: _Page, action: str) -> Any:
    """The control a repeat press clicks: the one the judged press's record is drawn beside."""
    doc = page.doc()
    if action == "ratify":
        return doc.locator("button").filter(has_text=_matching("^Ratify")).first
    if action == "reject":
        return doc.locator("button").filter(has_text=_matching("^Reject with note$")).first
    if action == "cut_units":
        return doc.locator("button").filter(has_text=_matching("^(Re-cut|Cut) work units$")).first
    if action == "set_delegation":
        return doc.locator(".settings input[type=checkbox]").first
    if action == SHIP_ACTION:
        return doc.locator(".run-button .control button").first
    label = "Repo" if action == "set_repo" else "Labels"
    return doc.locator(".settings > div").filter(
        has=doc.locator("label", has_text=_matching(f"^{label}$"))).locator("button").first


def _press(page: _Page, sc: Scenario, faults: list[str], where: str,
           rebase: Callable[[], None]) -> float | None:
    """The scenario's judged press at today's press point; the monotonic time just before it, or None
    when the press could not be made (a fault names why). rebase is called once an unjudged press made
    first has settled, so the count baseline is taken just before the judged press."""
    values = sc.values
    if sc.action == "ratify":
        at = time.monotonic()
        page.click("^Ratify")
        return at
    if sc.action == "reject":
        page.click("^Reject with note$")
        box = page.doc().locator(".reject input[type=text]").first
        box.fill(str(values["note"]), timeout=WAIT_S * 1000)
        box.press("Enter")
        at = time.monotonic()
        page.click("^Confirm rejection$")
        return at
    if sc.action == "cut_units":
        at = time.monotonic()
        page.click("^(Re-cut|Cut) work units$")
        return at
    if sc.action == "set_repo":
        page.fill("Repo", str(values["repo"]))
        at = time.monotonic()
        _held_control(page, "set_repo").click(timeout=WAIT_S * 1000)
        return at
    if sc.action == "set_labels":
        page.fill("Labels", ", ".join(str(x) for x in values["labels"]))   # type: ignore[attr-defined]
        page.fill("Pickup labels", ", ".join(str(x) for x in values["pickup"]))   # type: ignore[attr-defined]
        at = time.monotonic()
        _held_control(page, "set_labels").click(timeout=WAIT_S * 1000)
        return at
    if sc.action == "set_delegation":
        want = values["enabled"] is True
        box = _held_control(page, "set_delegation")
        if box.is_checked(timeout=WAIT_S * 1000) == want:
            box.click(timeout=WAIT_S * 1000)   # the first toggle; the second, judged, sends the wanted value
            deadline = time.monotonic() + SCENARIO_WAIT_S
            while not (page.now() or _Shown(0, "", "", True)).word in ("done", "failed", "nc_on", "none"):
                if time.monotonic() > deadline:
                    faults.append(f"{where}: the first toggle's record never left 'waiting'")
                    return None
                time.sleep(POLL_S)
            rebase()
            box = _held_control(page, "set_delegation")
        at = time.monotonic()
        box.click(timeout=WAIT_S * 1000)
        return at
    # emit_tickets: the token check first, allowed to answer, then the confirming press
    page.click("^Ship to GitHub$", ".run-button button")
    deadline = time.monotonic() + WAIT_S
    doc = page.doc()
    while time.monotonic() < deadline:
        if doc.locator(".confirm button").count():
            at = time.monotonic()
            doc.locator(".confirm button").first.click(timeout=WAIT_S * 1000)
            return at
        flash = doc.locator("[data-flash=refused]")
        if flash.count():
            faults.append(f"{where}: the token check did not pass: {flash.first.inner_text()!r}")
            return None
        time.sleep(POLL_S)
    faults.append(f"{where}: the token check drew neither a confirmation nor a refusal in {WAIT_S} s")
    return None


def _repeats(page: _Page, fwd: ForwardingStandIn, sc: Scenario, views: Sequence[str], counts: list[str],
             where: str, first: int) -> None:
    """REPEAT_PRESSES clicks from each control view while the press's record holds the control; each must
    raise the page's sends at the stand-in by none."""
    def sends() -> int:
        return len(_sends(_actions(fwd.log(), sc.action)[first:]))

    for i, view in enumerate(views):
        if i:
            page.choose_view(view)
            if not page.wait_shown():
                continue
        for n in range(REPEAT_PRESSES):
            shown = page.now()
            if shown is None or not shown.disabled or shown.word not in ("waiting", "nc_off"):
                return   # the answer is no longer held: a press now is a new press, not a repeat
            before = sends()
            _held_control(page, sc.action).click(timeout=WAIT_S * 1000, force=True)
            time.sleep(COUNT_WAIT_S / 2)
            raised = sends() - before
            if raised != 0:
                counts.append(f"{where}: repeat press {n + 1} from {view} on an unavailable control raised "
                              f"received({sc.action!r}) by {raised}, not 0")


# -- judging -----------------------------------------------------------------------------------------

def _text(answer: tuple[int, bytes] | None) -> str:
    if answer is None:
        return "no answer"
    try:
        doc = json.loads(answer[1])
    except ValueError:
        doc = None
    if isinstance(doc, dict):
        for name in ("error", "reason"):
            if isinstance(doc.get(name), str):
                return doc[name]
    return answer[1][:300].decode("utf-8", "replace")


def _ok(answer: tuple[int, bytes] | None) -> bool:
    return answer is not None and 200 <= answer[0] <= 299


def _judged_reads(log: Sequence[Forwarded], views: Sequence[str], after: float) -> list[Forwarded]:
    """Screen reads of a control view sent after the given time and answered, in arrival order."""
    return [e for e in log if e.kind == "screen" and e.view in views and e.at > after and e.answered_at is not None]


def _ended(log: Sequence[Forwarded], after: float) -> Forwarded | None:
    for e in log:
        if e.kind == "progress" and e.at > after and e.answered is not None:
            try:
                doc = json.loads(e.answered[1])
            except ValueError:
                continue
            if isinstance(doc, dict) and doc.get("state") == "ended":
                return e
    return None


def _caused_reads(log: Sequence[Forwarded], outcome_at: float, switches: Sequence[float]) -> list[Forwarded]:
    """Screen reads sent within FOLLOW_WINDOW_S of an outcome that are neither a background ask nor a switch's."""
    screens = [e for e in log if e.kind == "screen"]
    out = []
    for i, e in enumerate(screens):
        if not outcome_at < e.at <= outcome_at + FOLLOW_WINDOW_S:
            continue
        if i and e.at - screens[i - 1].at >= BACKGROUND_GAP_S:
            continue
        if any(0.0 <= e.at - s <= SWITCH_QUIET_S for s in switches):
            continue
        out.append(e)
    return out


def _settled(word: str, action: str) -> bool:
    return word == "done" or (word == "gone" and action in PROPOSAL_ACTIONS)


def _finished(sc: Scenario, entry: Forwarded | None, after: Sequence[_Shown], log: Sequence[Forwarded],
              pressed_at: float) -> bool:
    """Whether the scenario has reached its mode's last state, so the check may stop watching."""
    if entry is None:
        return False
    words = [s.word for s in after]
    if sc.mode == "answer":
        if entry.answered_at is None or not any(_settled(w, sc.action) or w == "failed" for w in words):
            return False
    elif sc.mode == "drop":
        return any(w == "nc_on" or _settled(w, sc.action) for w in words)
    elif sc.mode == "commit_give_up":
        if entry.unit_answer is not None and not _ok(entry.unit_answer):
            return True
        if not any(_settled(w, sc.action) for w in words):
            return False
    else:
        if entry.unit_answer is not None and not _ok(entry.unit_answer):
            return True
        if entry.unit_answer is None or not any(_settled(s.word, sc.action) for s in after
                                                if entry.relayed_at is not None and s.at > entry.relayed_at):
            return False
    if sc.action == SHIP_ACTION:
        ended = _ended(log, pressed_at)
        return ended is not None and ended.answered_at is not None \
            and time.monotonic() > ended.answered_at + REFRESH_WAIT_S
    return True


def _judge(sc: Scenario, where: str, views: Sequence[str], log: Sequence[Forwarded], trace: Sequence[_Shown],
           pressed_at: float, entry: Forwarded, switches: Sequence[float]) -> list[str]:
    faults: list[str] = []
    after = [s for s in trace if s.at >= pressed_at and s.word not in ("absent", "none")]

    def shown(states: Sequence[_Shown]) -> str:
        return "; ".join(f"{s.word} {s.marks!r} at +{s.at - pressed_at:.2f} s" for s in states) or "nothing"

    if any("not applied" in s.marks for s in after):
        faults.append(f"{where}: showed 'not applied': {shown(after)}")
    ua = entry.unit_answer
    if sc.mode in _GIVE_UP_MODES and not _ok(ua):
        return [f"{where}: unit refused the ok case: {_text(ua)}"]

    if sc.mode == "answer":
        if ua is None or entry.answered_at is None:
            return faults + [f"{where}: the unit gave the press no answer; shown {shown(after)}"]
        early = [s for s in after if s.at < entry.answered_at and s.word != "waiting"]
        if early:
            faults.append(f"{where}: before the unit's answer the page showed {shown(early)}")
        if _ok(ua):
            if not any(s.word == "done" for s in after):
                faults.append(f"{where}: the unit confirmed but the page never showed done: {shown(after)}")
            wrong = [s for s in after if s.word in ("failed", "nc_off", "nc_on")]
            if wrong:
                faults.append(f"{where}: the unit confirmed but the page showed {shown(wrong)}")
        else:
            text = _text(ua)
            said = [s for s in after if s.word == "failed"]
            if not any(s.marks == text or s.marks.startswith(text + " · ") for s in said):
                faults.append(f"{where}: the unit refused with {text!r} but the page showed {shown(after)}")
            for e in _caused_reads(log, entry.answered_at, switches):
                faults.append(f"{where}: a read sent at +{e.at - pressed_at:.2f} s because of the refusal")
        return faults + _ship_faults(sc, where, log, entry, pressed_at, after)

    if sc.mode == "drop":
        unknown_at = entry.at
        later = [s for s in after if s.word != "waiting"]
        if not later or later[0].word != "nc_off":
            faults.append(f"{where}: after the dropped connection the page showed {shown(later[:3])}, "
                          f"not 'not confirmed'")
        if any(s.word == "failed" for s in after):
            faults.append(f"{where}: a dropped connection shown as failed: {shown(after)}")
        reads = _judged_reads(log, views, unknown_at)
        released = [s for s in after if s.word == "nc_on" or _settled(s.word, sc.action)]
        if not reads:
            faults.append(f"{where}: no judged read was answered after the dropped connection")
        elif not released:
            faults.append(f"{where}: the control never became available again: {shown(after)}")
        elif released[0].at < reads[0].answered_at:   # type: ignore[operator]
            faults.append(f"{where}: the control was available again at +{released[0].at - pressed_at:.2f} s, "
                          f"before the first judged read's answer at +{reads[0].answered_at - pressed_at:.2f} s")  # type: ignore[operator]
        for e in _caused_reads(log, unknown_at, switches):
            faults.append(f"{where}: a read sent at +{e.at - pressed_at:.2f} s because of the unknown outcome")
        return faults + _ship_faults(sc, where, log, entry, pressed_at, after)

    # the two give-up modes
    gave_up = entry.answered_at
    if entry.answered != NODE_GIVE_UP or gave_up is None:
        return faults + [f"{where}: the node's give-up never reached the page; shown {shown(after)}"]
    early = [s for s in after if s.at < gave_up and s.word != "waiting"]
    if early:
        faults.append(f"{where}: before the node's give-up the page showed {shown(early)}")
    later = [s for s in after if s.at >= gave_up and s.word != "waiting"]
    if not later or later[0].word != "nc_off":
        faults.append(f"{where}: at the node's give-up the page showed {shown(later[:3])}, not 'not confirmed'")
    if any(s.word == "failed" for s in after):
        faults.append(f"{where}: the node's give-up shown as failed: {shown([s for s in after if s.word == 'failed'])}")
    done = [s for s in later if _settled(s.word, sc.action)]
    if sc.mode == "commit_give_up":
        reads = _judged_reads(log, views, pressed_at)
        if not done:
            faults.append(f"{where}: never showed done after the give-up: {shown(later)}")
        elif not any(r.answered_at <= done[0].at for r in reads):   # type: ignore[operator]
            faults.append(f"{where}: showed done at +{done[0].at - pressed_at:.2f} s before any judged screen answer")
    else:
        relayed = _judged_reads(log, views, gave_up)
        if not relayed:
            faults.append(f"{where}: no control-view read was relayed after the give-up")
        else:
            first = relayed[0]
            freed = [s for s in later if s.word in ("nc_on", "done") or (s.word == "gone")]
            if freed and freed[0].at < first.answered_at:   # type: ignore[operator]
                faults.append(f"{where}: the control was available again at +{freed[0].at - pressed_at:.2f} s, "
                              f"before the relayed answer at +{first.answered_at - pressed_at:.2f} s")  # type: ignore[operator]
            if not any(s.word == "nc_on" for s in later):
                faults.append(f"{where}: the control never became available again after the relayed answer: "
                              f"{shown(later)}")
            committed = entry.relayed_at
            if committed is None or not any(s.at > committed for s in done):
                faults.append(f"{where}: never showed done after the late commit: {shown(later)}")
    for e in _caused_reads(log, gave_up, switches):
        faults.append(f"{where}: a read sent at +{e.at - pressed_at:.2f} s because of the unknown outcome")
    return faults + _ship_faults(sc, where, log, entry, pressed_at, after)


def _ship_faults(sc: Scenario, where: str, log: Sequence[Forwarded], entry: Forwarded, pressed_at: float,
                 after: Sequence[_Shown]) -> list[str]:
    """A Ship press's progress asks and its one end-of-run refresh."""
    if sc.action != SHIP_ACTION or sc.mode not in ("answer", "commit_give_up"):
        return []
    faults: list[str] = []
    ended = _ended(log, pressed_at)
    asks = [e for e in log if e.kind == "progress" and e.at > pressed_at]
    if ended is None or ended.answered_at is None:
        return [f"{where}: no progress answer said the run ended ({len(asks)} progress asks)"]
    if sc.mode == "commit_give_up":
        gaps = [b.at - a.at for a, b in itertools.pairwise(asks) if b.at <= ended.at]
        if not asks or (gaps and max(gaps) > PROGRESS_GAP_S):
            faults.append(f"{where}: progress asks did not go about once a second until the run ended "
                          f"(largest gap {max(gaps, default=0.0):.2f} s)")
        hold = [s for s in after if entry.answered_at is not None and entry.answered_at <= s.at <= ended.at
                and s.word not in ("nc_off", "nc_on", "done")]
        if hold:
            faults.append(f"{where}: during the run the page showed {[(s.word, s.marks) for s in hold]}")
    screens = [e for e in log if e.kind == "screen"]
    refreshes = [e for i, e in enumerate(screens) if ended.answered_at < e.at <= ended.answered_at + REFRESH_WAIT_S
                 and not (i and e.at - screens[i - 1].at >= BACKGROUND_GAP_S)]
    if len(refreshes) != 1:
        faults.append(f"{where}: {len(refreshes)} end-of-run refreshes, not 1")
    return faults


# -- one scenario -------------------------------------------------------------------------------------

def _scenario(browser: Any, sc: Scenario, project: str, fwd: ForwardingStandIn, views: Sequence[str],
              standin: StandIn, faults: list[str], counts: list[str]) -> None:
    where = f"{sc.action} {sc.mode} on {project}"
    page = _Page(browser, fwd, sc.action)
    releaser = Releaser(standin) if sc.action == SHIP_ACTION else None
    try:
        page.open()
        page.choose_project(project)
        page.choose_view(views[0])
        if not page.wait_drawn(project):
            faults.append(f"{where}: the {sc.action} control was never drawn on {views[0]}: "
                          f"{[(s.word, s.marks) for s in page.trace]}")
            return
        if releaser is not None:
            releaser.start()
        base = [fwd.received(sc.action)]
        pressed_at = _press(page, sc, faults, where, lambda: base.__setitem__(0, fwd.received(sc.action)))
        if pressed_at is None:
            return
        before = base[0]
        deadline = time.monotonic() + COUNT_WAIT_S
        while fwd.received(sc.action) == before and time.monotonic() < deadline:
            time.sleep(POLL_S / 2)
        time.sleep(POLL_S)
        if fwd.received(sc.action) == before:
            faults.append(f"{where}: the press sent no action; shown {[(s.word, s.marks) for s in page.trace]}")
            counts.append(f"{where}: the press on an available control raised received({sc.action!r}) by 0, not 1")
            return
        _repeats(page, fwd, sc, views, counts, where, before)
        wait = SHIP_WAIT_S if sc.action == SHIP_ACTION else SCENARIO_WAIT_S
        deadline = pressed_at + wait
        while True:
            page.read()
            log = fwd.log()
            sent = _sends(_actions(log, sc.action)[before:])
            entry = sent[0][-1]   # the request whose answer, if any, the page's send received
            after = [s for s in page.trace if s.at >= pressed_at and s.word not in ("absent", "none")]
            if _finished(sc, entry, after, log, pressed_at) or time.monotonic() > deadline:
                break
            time.sleep(POLL_S)
        if len(sent) != 1:
            counts.append(f"{where}: the press and its repeats raised received({sc.action!r}) by {len(sent)} "
                          f"sends, not 1: {[[e.n for e in g] for g in sent]}")
        faults.extend(_judge(sc, where, views, log, page.trace, pressed_at, entry, page.switches))
    finally:
        if releaser is not None:
            releaser.stop()
        page.close()


# -- answer times ---------------------------------------------------------------------------------------

class _Writer:
    """One LOADED_WRITE_TOOL call every WRITE_PERIOD_S over the loaded projects in turn, straight to the unit."""

    def __init__(self, port: int, projects: Sequence[str], targets: Mapping[str, str]) -> None:
        self._port, self._projects, self._targets = port, list(projects), targets
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join()

    def _run(self) -> None:
        n = 0
        due = time.monotonic()
        while not self._stop.is_set():
            project = self._projects[n % len(self._projects)]
            n += 1
            _call(self._port, *_tool_path(LOADED_WRITE_TOOL, project),
                  {"project": project, "target": self._targets.get(project, ""), "kind": LOADED_KIND,
                   "claim": f"loaded write {n}", "raised_by": LOADED_RAISED_BY})
            due += WRITE_PERIOD_S
            self._stop.wait(max(0.0, due - time.monotonic()))


def _action_path(action: str, project: str) -> str:
    return PREFIX + _ACTION[action].path.lstrip("/").replace("{project}", project)


def _timing_pass(rebuilt: UnitCommand, condition: str, check_root: str, pristine_store: str,
                 pristine_prompts: str, own_env: Any, standin: StandIn, script: Script,
                 control_views: Mapping[str, Sequence[str]], bodies: Mapping[str, Mapping[str, object]],
                 times: list[tuple[str, str, str, float]], logs: list[Sequence[Forwarded]]) -> None:
    restore(check_root, pristine_store, pristine_prompts)
    standin.reset(script)
    started = launch(rebuilt, check_root, own_env, standin)
    try:
        assert started.port is not None
        fwd = ForwardingStandIn(started.port, control_views)
        try:
            ranked = ranked_projects(started.port)
            writer = None
            if condition == "loaded":
                loaded = ranked[:LOADED_PROJECTS]
                targets = {p: next(iter(_spine_ids(started.port, p)), "") for p in loaded}
                writer = _Writer(started.port, loaded, targets)
                writer.start()
            try:
                for project in ranked:
                    for action in bodies:
                        before = len(fwd.log())
                        _call(fwd.port, "POST", _action_path(action, project), bodies[action])
                        returned = time.monotonic()
                        sent = [e for e in fwd.log()[before:] if e.kind == "action" and e.action == action]
                        relayed = sent[0].relayed_at if sent else None
                        if relayed is None:
                            continue
                        answered = sent[0].answered_at
                        end = answered if answered is not None else returned
                        times.append((project, action, condition, max(0.0, end - relayed)))
            finally:
                if writer is not None:
                    writer.stop()
            logs.append(fwd.log())
        finally:
            fwd.close()
    finally:
        stop(started)


def _unknown_by_wait(logs: Sequence[Sequence[Forwarded]]) -> tuple[tuple[str, str, int], ...]:
    counts: dict[tuple[str, str], int] = {}
    for log in logs:
        for e in log:
            if e.kind != "action" or e.action is None:
                continue
            found = find_action(e.method, "/" + e.path.split("?", 1)[0].lstrip("/"))
            project = found[1].get("project", "") if found is not None else ""
            key = (urllib.parse.unquote(project), e.action)
            late = (e.relayed_at is not None and e.answered_at is not None and e.answered == e.unit_answer
                    and e.answered_at - e.relayed_at > NODE_TIMEOUT_S)
            counts[key] = counts.get(key, 0) + int(late)
    return tuple((p, a, n) for (p, a), n in counts.items())


# -- the check ------------------------------------------------------------------------------------------

def run(rebuilt: UnitCommand, page_root: str, check_root: str, pristine_store: str, pristine_prompts: str, own_env,
        action_verdicts: Sequence[ActionVerdict], prepare: Prepare) -> ActionPageReport:
    """Every scenarios() member pressed on its prepared project through the framed page, then the answer-time
    passes; page_root is the page source root, action_verdicts S-680 run's verdicts over both units."""
    from playwright.sync_api import sync_playwright

    tables = read_tables(page_root)
    control_views: Mapping[str, Sequence[str]] = tables["control_views"]
    base = scenario(SHIP_PREP_SCENARIO).script
    scenario_faults: list[str] = []
    count_faults: list[str] = []
    scenario_logs: list[Sequence[Forwarded]] = []
    timing_logs: list[Sequence[Forwarded]] = []
    times: list[tuple[str, str, str, float]] = []
    every = scenarios()
    standin = StandIn()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                for sc in every:
                    restore(check_root, pristine_store, pristine_prompts)
                    prepare(sc.store_prep, check_root)
                    project = prepared_project(check_root, pristine_store)
                    standin.reset(slow_script(base) if sc.action == SHIP_ACTION else base)
                    started = launch(rebuilt, check_root, own_env, standin)
                    try:
                        assert started.port is not None
                        fwd = ForwardingStandIn(started.port, control_views)
                        try:
                            fwd.set_mode(sc.action, sc.mode)
                            _scenario(browser, sc, project, fwd, tuple(control_views[sc.action]), standin,
                                      scenario_faults, count_faults)
                            scenario_logs.append(fwd.log())
                        finally:
                            fwd.close()
                    finally:
                        stop(started)
            finally:
                browser.close()
        bodies = {sc.action: sc.values for sc in every}
        for condition in TIMED_CONDITIONS:
            _timing_pass(rebuilt, condition, check_root, pristine_store, pristine_prompts, own_env, standin, base,
                         control_views, bodies, times, timing_logs)
    finally:
        standin.close()

    records = list(from_verdicts(action_verdicts))
    for log in scenario_logs:
        records.extend(from_forward(log))
    forms_faults = [*table_faults(tables), *answer_faults(tables, records)]
    return ActionPageReport(
        scenario_faults=tuple(scenario_faults),
        count_faults=tuple(count_faults),
        forms_faults=tuple(forms_faults),
        answer_times=tuple(times),
        unknown_by_wait=_unknown_by_wait([*scenario_logs, *timing_logs]),
        passed=not scenario_faults and not count_faults and not forms_faults,
    )
