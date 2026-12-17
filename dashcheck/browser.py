"""The browser check, dashcheck.browser (S-516): the served page driven in headless Chromium.

Acceptance and test only; never imported by mu_spec. Both units start only through the Launcher the
caller supplies (S-491 start on START_VARIANT, one unit at a time), on copies prepared under check_root
from the pristine store. The check serves its own host, bare and blank pages on REACH_HOST and proxies
PREFIX + p to the unit's /p, so the page is framed under a path as the node frames it, or opened
top-level through the same proxy. Every request is recorded at the proxy (its monotonic time when the
request line arrives) and in the browser (URL, origin, method, the frame that sent it).

Judged: the page source sweep (no browser), the page-tier rules on an empty and a markup-seeded store,
colours in a token frame, token-less in TOKENLESS_RUNS against today's page place by place, the palette
block's 48 values against today's page file, the open and reload choice against today's page, the
scheduler's wiring, and the median switch times against today's dashboard. The S-509 and S-514 constants
are read from the page source with bun when this module loads.
"""

from __future__ import annotations

import functools
import http.client
import http.server
import itertools
import json
import math
import os.path
import re
import shutil
import statistics
import subprocess
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Self

from mu_spec.dash.read import SCREEN_PATH
from mu_spec.dash.views import LAYERS, SERVER_FILTER
from mu_spec.server import PAGE_ASSET, PAGE_ROUTE
from startcheck.runner import (
    REACH_HOST,
    Launcher,
    RunnerError,
    Started,
    UnitCommand,
    restore,
    start,
    stop,
)
from startcheck.variants import HEALTHY_PORT, STORE

REPO = Path(__file__).resolve().parents[1]
RENDER_SOURCE = "dashboard/src/render.ts"   # S-509
NET_SOURCE = "dashboard/src/net.ts"         # S-514
ADDRESS_SOURCE = "dashboard/src/address.ts"  # S-512: PROJECT_KEY, read only when run starts
SOURCE_DIR = "dashboard/src"
TEMPLATE = "dashboard/index.html"           # S-13 TEMPLATE, relative to the dashboard folder
PROPS_TYPES = ("button", "checkbox", "text")  # S-509 Props.type's values (a type, so not readable at run time)


def _read_constants() -> dict[str, Any]:
    """The S-509 and S-514 constants this module imports, printed by bun from the page source."""
    script = (
        f"const r = await import({json.dumps((REPO / RENDER_SOURCE).as_uri())});"
        f"const n = await import({json.dumps((REPO / NET_SOURCE).as_uri())});"
        "console.log(JSON.stringify({"
        "PALETTE: r.PALETTE, FALLBACK_PREFIX: r.FALLBACK_PREFIX, TAGS: r.TAGS,"
        " SLICE_VARS: r.SLICE_VARS, NO_SLICE_VAR: r.NO_SLICE_VAR, SLICE_DATA: r.SLICE_DATA,"
        " SIDES: r.SIDES, SIDE_CONDITION: r.SIDE_CONDITION, DARK_MARK: r.DARK_MARK,"
        " PALETTE_BEGIN: r.PALETTE_BEGIN, PALETTE_END: r.PALETTE_END, PALETTE_DECLARATIONS: r.PALETTE_DECLARATIONS,"
        " MARKUP_SINKS: r.MARKUP_SINKS, ADDRESS_SINKS: r.ADDRESS_SINKS, ADDRESS_MODULE: r.ADDRESS_MODULE,"
        " COLOUR_LITERAL: r.COLOUR_LITERAL.source, COLOUR_VAR: r.COLOUR_VAR.source,"
        " SWEPT_DECLARATIONS: r.SWEPT_DECLARATIONS, IDENT_CHARS: r.IDENT_CHARS.source,"
        " NETWORK_SINKS: n.NETWORK_SINKS, PROGRESS_PATH: n.PROGRESS_PATH}));"
    )
    return _bun(script)


def _bun(script: str) -> dict[str, Any]:
    command = [shutil.which("bun") or "bun", "-e", script]   # bun may be a .cmd shim on Windows
    done = subprocess.run(command, cwd=REPO, capture_output=True, check=False, timeout=120)
    if done.returncode != 0:
        raise RuntimeError(f"bun could not read the page source: {done.stderr.decode('utf-8', 'replace').strip()}")
    return json.loads(done.stdout.decode("utf-8").strip().splitlines()[-1])


_TS = _read_constants()
PALETTE: tuple[str, ...] = tuple(_TS["PALETTE"])
FALLBACK_PREFIX: str = _TS["FALLBACK_PREFIX"]
TAGS: tuple[str, ...] = tuple(_TS["TAGS"])
SLICE_VARS: tuple[str, ...] = tuple(_TS["SLICE_VARS"])
NO_SLICE_VAR: str = _TS["NO_SLICE_VAR"]
SLICE_DATA: str = _TS["SLICE_DATA"]
SIDES: tuple[str, ...] = tuple(_TS["SIDES"])
SIDE_CONDITION: dict[str, str] = dict(_TS["SIDE_CONDITION"])
DARK_MARK: str = _TS["DARK_MARK"]
PALETTE_BEGIN: str = _TS["PALETTE_BEGIN"]
PALETTE_END: str = _TS["PALETTE_END"]
PALETTE_DECLARATIONS: int = _TS["PALETTE_DECLARATIONS"]
MARKUP_SINKS: tuple[str, ...] = tuple(_TS["MARKUP_SINKS"])
ADDRESS_SINKS: tuple[str, ...] = tuple(_TS["ADDRESS_SINKS"])
ADDRESS_MODULE: str = _TS["ADDRESS_MODULE"]
COLOUR_LITERAL = re.compile(_TS["COLOUR_LITERAL"])
COLOUR_VAR = re.compile(_TS["COLOUR_VAR"])
SWEPT_DECLARATIONS: tuple[str, ...] = tuple(_TS["SWEPT_DECLARATIONS"])
IDENT_CHARS: str = _TS["IDENT_CHARS"]
NETWORK_SINKS: tuple[str, ...] = tuple(_TS["NETWORK_SINKS"])
PROGRESS_PATH: str = _TS["PROGRESS_PATH"]


def fallbackName(token: str) -> str:
    """FALLBACK_PREFIX + token without its leading '--', as S-509's fallbackName."""
    return FALLBACK_PREFIX + token[2:]


PREFIX = "/unit/"               # the proxy forwards PREFIX + p to the unit's /p, as the node frames a unit's page under a path
HOST_PAGE = "/host.html"        # <iframe src="/unit/<the page's route>"> plus one :root rule giving every PALETTE token a distinct test colour
BARE_PAGE = "/bare.html"        # the same iframe with no style at all: no token supplied
BLANK_PAGE = "/blank.html"      # a document with no style at all, holding one element of each TAGS member (inputs once per Props type value)
PLACEMENTS = ("framed", "top")  # framed: the page inside BARE_PAGE's iframe; top: the page opened top-level at PREFIX + its route
TOKENLESS_RUNS = tuple((p, s) for p in PLACEMENTS for s in SIDES)   # every PLACEMENTS x SIDES pair; 4
COLOUR_PROPERTIES = ("color", "background-color", "border-top-color", "border-right-color", "border-bottom-color",
                     "border-left-color")
SEED_TEXT = '<b>x</b><script>window.__pwned=1</script><img src=x onerror="window.__pwned=1"><a href="https://example.invalid/">l</a>'
FRESHNESS_TEXT = re.compile(r"^updated \d{2}:\d{2}$")   # the one text masked when places are matched
SETTLE_S = 1.0                  # a view counts as drawn once no request has been in flight for this long after its last answer
DECLARED_FALLBACKS = 26         # 13 PALETTE tokens x 2 SIDES
DECLARED_SLICES = 22            # (10 SLICE_VARS + NO_SLICE_VAR) x 2 SIDES
SWITCH_REPEATS = 7              # timed switches per project and kind, on each dashboard
IDLE_S = 60.0                   # the wiring run's visible idle minute, from the page-open read's recorded time
ASK_INTERVAL_S = 10.0           # ask_interval (B-89)
TIMESTAMP_TOLERANCE_S = 0.05    # how far two recorded request times may sit closer than the page's own sends were
IDLE_SPAN_S = 59.7              # 60 - 6 * TIMESTAMP_TOLERANCE_S: the half-open span the idle count is taken over
IDLE_MAX_READS = 6              # ceil(60 / ASK_INTERVAL_S)
WAKE_LATENESS_S = 0.5           # how late after its due instant a page's ask may be recorded (timer and proxy delay)
HIDE_START_S = 1.0              # each hide begins this long after the recorded time of an ask that answered status 200
SHORT_HIDE_S = 3.0              # ends 4 s after the ask, before its due instant at 10 s
LONG_HIDE_S = 25.0              # ends 26 s after the ask, after its due instant
SWITCH_KINDS = ("project", "screen", "filter")
PROJECT_SWITCH_MARGIN = 0.5     # project_switch_margin (B-90), on the project with the most entries
START_VARIANT = "hhhhhh"        # the S-311 variant every start uses: every value healthy, reached on HEALTHY_PORT
DeclKey = tuple[str, str, str]  # ("fallback", token, side) or ("slice", the SLICE_VARS member or NO_SLICE_VAR, side)

TRANSPARENT = "rgba(0, 0, 0, 0)"
CANVAS = "canvas"
TEST_COLOURS = tuple(f"rgb(201, {17 + 13 * i}, {233 - 11 * i})" for i in range(len(PALETTE)))  # one per PALETTE token
VIEW_TITLES = {"spine": "Spine", "order": "Order", "read": "Read", "waves": "Waves", "modules": "Modules",
               "queues": "Queues", "ship": "Ship"}   # every view and the visible text both pages switch to it by
VIEWS = tuple(VIEW_TITLES)
WAIT_S = 30.0                   # the longest any one wait in a browser step may take before it is a fault
EMPTY_TEXT = "nothing to show yet"
NO_PROJECTS_TEXT = "no projects"
FAILURE_TEXTS = ("could not be loaded", "couldn't load", "could not be read", "could not update")
FORBIDDEN_TAGS = ("a", "img", "form", "script")
UNKNOWN_VIEW = "no-such-view"
SCHEME_URL = re.compile(
    r"""(?:\b(?:src|href|action|formaction|poster|srcset)\s*=\s*["']?\s*|url\(\s*["']?\s*|@import\s+["']\s*)"""
    r"""(?:[A-Za-z][A-Za-z0-9+.-]*:|//)"""
)
RULE = re.compile(r"([^{}]+?)\s*\{([^{}]*)\}")
DECLARATION = re.compile(r"([A-Za-z-][A-Za-z0-9-]*)\s*:\s*([^;{}]+?)\s*(?=[;}]|$)")
COMMENT = re.compile(r"/\*.*?\*/", re.DOTALL)


@dataclass(frozen=True)
class Place:
    """One place the page shows colour."""

    view: str
    key: tuple[str, str]      # ("text", own displayed text) or ("slice", the slice marking's text)
    colours: tuple[str, ...]  # text: (color, background behind it); slice: "prop=value" per matching COLOUR_PROPERTIES member


@dataclass(frozen=True)
class SwitchTiming:
    project: str
    kind: str
    today_median_s: float | None
    rebuilt_median_s: float | None
    ratio: float | None        # today / rebuilt; None when untimed
    untimed: tuple[str, ...]   # choices with no marker


@dataclass(frozen=True)
class BrowserReport:
    page_rule_faults: tuple[str, ...]
    empty_faults: tuple[str, ...]
    open_faults: tuple[str, ...]
    wiring_faults: tuple[str, ...]
    source_faults: tuple[str, ...]
    timings: tuple[SwitchTiming, ...]
    timing_faults: tuple[str, ...]
    tokenless_faults: tuple[str, ...] = ()
    declared_faults: tuple[str, ...] = ()
    passed: bool = field(init=False)

    def __post_init__(self) -> None:
        faults = (self.page_rule_faults, self.empty_faults, self.open_faults, self.wiring_faults, self.source_faults,
                  self.timing_faults, self.tokenless_faults, self.declared_faults)
        object.__setattr__(self, "passed", all(not f for f in faults))


# ---------- the source sweep's reading rules ----------

def strip_declarations(source: str, names: tuple[str, ...]) -> str:
    """source less each `export const <name>` declaration, by S-509's swept-declaration rule.

    A declaration is its head line and every following line beginning with a space, a tab, ')', ']' or
    '}'; it ends before the first line that is empty or begins with anything else.
    """
    heads = [re.compile(r"export const " + re.escape(n) + rf"(?!{IDENT_CHARS})") for n in names]
    lines = source.splitlines(keepends=True)
    kept = []
    i = 0
    while i < len(lines):
        if any(h.match(lines[i]) for h in heads):
            i += 1
            while i < len(lines) and lines[i].strip("\r\n") != "" and lines[i][0] in " \t)]}":
                i += 1
            continue
        kept.append(lines[i])
        i += 1
    return "".join(kept)


def strip_palette_block(template: str) -> str:
    """template less the text from PALETTE_BEGIN to PALETTE_END inclusive; unchanged when either is absent."""
    begin = template.find(PALETTE_BEGIN)
    if begin < 0:
        return template
    end = template.find(PALETTE_END, begin + len(PALETTE_BEGIN))
    if end < 0:
        return template
    return template[:begin] + template[end + len(PALETTE_END):]


def _names(text: str, sink: str) -> bool:
    """S-509's naming rule: sink occurs, not run into an identifier on an identifier-character end."""
    before = rf"(?<!{IDENT_CHARS})" if re.fullmatch(IDENT_CHARS, sink[0]) else ""
    after = rf"(?!{IDENT_CHARS})" if re.fullmatch(IDENT_CHARS, sink[-1]) else ""
    return re.search(before + re.escape(sink) + after, text) is not None


def _rules(text: str) -> list[tuple[str, list[tuple[str, str]]]]:
    """Every innermost rule of a stylesheet text: its selector and its declarations, comments removed."""
    out = []
    for m in RULE.finditer(COMMENT.sub("", text)):
        out.append((m.group(1).strip(), [(d.group(1), d.group(2)) for d in DECLARATION.finditer(m.group(2))]))
    return out


def source_faults(install_root: str) -> list[str]:
    """The page source sweep over install_root's dashboard source, template and built page."""
    root = Path(install_root)
    faults: list[str] = []
    src = root / SOURCE_DIR
    render_rel = RENDER_SOURCE
    net_rel = NET_SOURCE
    texts: dict[str, str] = {}      # read for the markup and address sweeps
    colours: dict[str, str] = {}    # read for the colour sweeps
    if not src.is_dir():
        return [f"{SOURCE_DIR} is absent"]
    for path in sorted(p for p in src.rglob("*") if p.is_file()):
        rel = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8", errors="replace")
        if rel == render_rel:
            text = strip_declarations(text, SWEPT_DECLARATIONS)
        texts[rel] = colours[rel] = text
    template_path = root / TEMPLATE
    template = template_path.read_text(encoding="utf-8") if template_path.is_file() else ""
    if not template:
        faults.append(f"{TEMPLATE} is absent or empty")
    texts[TEMPLATE] = template
    colours[TEMPLATE] = strip_palette_block(template)
    for rel, text in texts.items():
        faults += [f"{rel} names the markup sink {s!r}" for s in MARKUP_SINKS if _names(text, s)]
        if rel != ADDRESS_MODULE:
            faults += [f"{rel} names the address sink {s!r}" for s in ADDRESS_SINKS if _names(text, s)]
        if rel != net_rel:
            faults += [f"{rel} names the network sink {s!r}" for s in NETWORK_SINKS if _names(text, s)]
    slice_names = (*SLICE_VARS, NO_SLICE_VAR)
    for rel, text in colours.items():
        for m in COLOUR_LITERAL.finditer(text):
            faults.append(f"{rel} holds the colour literal {m.group(0)!r} at offset {m.start()}")
        for m in COLOUR_VAR.finditer(text):
            name, fallback = m.group(1), m.group(2)
            if name in PALETTE and fallback == fallbackName(name):
                continue
            if name in slice_names and fallback is None:
                continue
            faults.append(f"{rel} refers to {m.group(0)!r}, neither a token with its fallback nor a slice colour")
    if template.count(PALETTE_BEGIN) != 1 or template.count(PALETTE_END) != 1:
        faults.append(f"{TEMPLATE} holds {template.count(PALETTE_BEGIN)} {PALETTE_BEGIN!r} and "
                      f"{template.count(PALETTE_END)} {PALETTE_END!r}, not one of each")
    else:
        begin, end = template.find(PALETTE_BEGIN), template.find(PALETTE_END)
        if end < begin:
            faults.append(f"{TEMPLATE}: {PALETTE_END!r} comes before {PALETTE_BEGIN!r}")
        else:
            selectors = [s for s, _ in _rules(template[begin + len(PALETTE_BEGIN):end])]
            want = [SIDE_CONDITION["light"], SIDE_CONDITION["dark"]]
            if selectors != want:
                faults.append(f"{TEMPLATE}: the palette block's rules are {selectors}, not {want}")
    page = root / "mu_spec" / PAGE_ASSET
    if not page.is_file():
        faults.append(f"the built page mu_spec/{PAGE_ASSET} is absent")
    else:
        for m in SCHEME_URL.finditer(page.read_text(encoding="utf-8", errors="replace")):
            faults.append(f"the built page references a URL with a scheme or '//': {m.group(0)!r}")
    return faults


# ---------- the pure judgements ----------

def colour_fault(tag: str, input_type: str | None, prop: str, value: str, test_colours: set[str], defaults,
                 slice_colours: frozenset[str] = frozenset(), in_slice: bool = False) -> bool:
    """False for a test colour, transparency, the browser's own default, or a slice colour on a slice."""
    if value in test_colours or value == TRANSPARENT:
        return False
    if defaults.get((tag, input_type, prop)) == value:
        return False
    return not (in_slice and value in slice_colours)


def place_faults(run: str, today: list[Place], rebuilt: list[Place]) -> list[str]:
    """Places matched by view and key: the sorted colours on today's page against the rebuilt page's."""
    def grouped(places: list[Place]) -> dict[tuple[str, tuple[str, str]], list[tuple[str, ...]]]:
        out: dict[tuple[str, tuple[str, str]], list[tuple[str, ...]]] = {}
        for p in places:
            out.setdefault((p.view, p.key), []).append(p.colours)
        return {k: sorted(v) for k, v in out.items()}

    a, b = grouped(today), grouped(rebuilt)
    faults = []
    for view, key in sorted(set(a) | set(b)):
        where = f"{run}: view {view}, {key[0]} place {key[1]!r}"
        if (view, key) not in b:
            faults.append(f"{where} is shown on today's page only, as {a[(view, key)]}")
        elif (view, key) not in a:
            faults.append(f"{where} is shown on the rebuilt page only, as {b[(view, key)]}")
        elif a[(view, key)] != b[(view, key)]:
            faults.append(f"{where}: today's page shows {a[(view, key)]}, the rebuilt page {b[(view, key)]}")
    return faults


def _decl_key(name: str, side: str) -> DeclKey | None:
    for t in PALETTE:
        if name == fallbackName(t):
            return ("fallback", t, side)
    if name in SLICE_VARS or name == NO_SLICE_VAR:
        return ("slice", name, side)
    return None


def palette_values(text: str) -> tuple[dict[DeclKey, str], list[str]]:
    """The palette block's values by key, side by the rule each sits under, and every declaration that is
    no key or is repeated under one side."""
    begin = text.find(PALETTE_BEGIN)
    end = text.find(PALETTE_END, begin + len(PALETTE_BEGIN)) if begin >= 0 else -1
    if begin < 0 or end < 0:
        return {}, []
    sides = {cond: side for side, cond in SIDE_CONDITION.items()}
    values: dict[DeclKey, str] = {}
    extra: list[str] = []
    for selector, decls in _rules(text[begin + len(PALETTE_BEGIN):end]):
        side = sides.get(selector)
        for name, value in decls:
            key = _decl_key(name, side) if side is not None else None
            if key is None or key in values:
                extra.append(f"{selector} {{ {name}: {value} }}")
                continue
            values[key] = value
    return values, extra


def _var_fallback(body: str, token: str) -> str | None:
    m = re.search(r"var\(\s*" + re.escape(token) + r"\s*,\s*([^()]*?(?:\([^()]*\)[^()]*?)*)\s*\)", body)
    return m.group(1).strip() if m else None


def today_values(text: str) -> dict[DeclKey, str]:
    """Today's fallback and slice colours: each side from its SIDE_CONDITION rule holding the slice
    colours, a token's fallback as the second argument of its var() there, a slice as its declaration."""
    out: dict[DeclKey, str] = {}
    slice_names = (*SLICE_VARS, NO_SLICE_VAR)
    for m in RULE.finditer(COMMENT.sub("", text)):
        selector, body = m.group(1).strip(), m.group(2)
        side = next((s for s, cond in SIDE_CONDITION.items() if selector == cond), None)
        if side is None:
            continue
        decls = [(d.group(1), d.group(2)) for d in DECLARATION.finditer(body)]
        if not any(name == SLICE_VARS[0] for name, _ in decls):
            continue
        for name, value in decls:
            if name in slice_names:
                out.setdefault(("slice", name, side), value.strip())
        for t in PALETTE:
            v = _var_fallback(body, t)
            if v is not None:
                out.setdefault(("fallback", t, side), v)
    return out


def _expected_keys() -> list[DeclKey]:
    keys: list[DeclKey] = [("fallback", t, s) for t in PALETTE for s in SIDES]
    return keys + [("slice", v, s) for v in (*SLICE_VARS, NO_SLICE_VAR) for s in SIDES]


def _key_text(key: DeclKey) -> str:
    kind, name, side = key
    return f"{fallbackName(name) if kind == 'fallback' else name} ({kind} of {name}, {side} side)"


def declared_faults(rebuilt: dict[DeclKey, str], extra: list[str], today: dict[DeclKey, str]) -> list[str]:
    """The rebuilt block against today's values: 48 keys, nothing extra, every value today's."""
    faults = []
    expected = _expected_keys()
    for key in expected:
        if key not in rebuilt:
            faults.append(f"{_key_text(key)}: declared {today.get(key)!r} by today's page, missing from the rebuilt block")
        elif key not in today:
            faults.append(f"{_key_text(key)}: declared {rebuilt[key]!r} by the rebuilt block, not found on today's page")
        elif rebuilt[key] != today[key]:
            faults.append(f"{_key_text(key)}: today's page {today[key]!r}, the rebuilt block {rebuilt[key]!r}")
    faults += [f"the rebuilt block declares {k!r}, which is no palette key" for k in rebuilt if k not in expected]
    faults += [f"the rebuilt block holds the extra declaration {e!r}" for e in extra]
    return faults


def idle_faults(times: list[float]) -> list[str]:
    """At most IDLE_MAX_READS reads in each [t, t + IDLE_SPAN_S), and consecutive reads at least an interval apart."""
    faults = []
    for t in times:
        n = sum(1 for u in times if t <= u < t + IDLE_SPAN_S)
        if n > IDLE_MAX_READS:
            faults.append(f"{n} screen reads in [{t:.3f}, {t + IDLE_SPAN_S:.3f}), more than {IDLE_MAX_READS}")
    gap = ASK_INTERVAL_S - TIMESTAMP_TOLERANCE_S
    for a, b in itertools.pairwise(times):
        if b - a < gap:
            faults.append(f"screen reads at {a:.3f} and {b:.3f} are {b - a:.3f} s apart, less than {gap:.2f} s")
    return faults


def hide_faults(ask_at: float, hidden_at: float, shown_at: float, reads: list[float]) -> list[str]:
    """No read while hidden; the next read at its due instant, or on show when the hide outlasted it."""
    faults = [f"a screen read at {t:.3f} while hidden in [{hidden_at:.3f}, {shown_at:.3f}]"
              for t in reads if hidden_at <= t <= shown_at]
    due = ask_at + ASK_INTERVAL_S
    anchor = max(shown_at, due)
    low, high = anchor - TIMESTAMP_TOLERANCE_S, anchor + WAKE_LATENESS_S
    nxt = next((t for t in reads if t > ask_at), None)
    if nxt is None:
        faults.append(f"no screen read after the ask at {ask_at:.3f}; one was due in [{low:.3f}, {high:.3f}]")
    elif not low <= nxt <= high:
        faults.append(f"the next screen read after the ask at {ask_at:.3f} is at {nxt:.3f}, not in [{low:.3f}, {high:.3f}]")
    return faults


def marker(rebuilt_texts: list[str], previous_texts: set[str]) -> str | None:
    """The first text of the new choice's status line not displayed by the previous screen."""
    for t in rebuilt_texts:
        t = t.strip()
        if t and t not in previous_texts:
            return t
    return None


# ---------- the browser's own colours ----------

_BLANK_HTML = (
    "<!doctype html><html><head><meta charset='utf-8'><title>blank</title></head><body>"
    "<script>for (const [tag, type] of %s) { const e = document.createElement(tag);"
    " if (type) e.type = type; e.dataset.probeTag = tag; if (type) e.dataset.probeType = type;"
    " if (tag !== 'input') e.textContent = 'x'; document.body.appendChild(e); }</script></body></html>"
)


def _blank_html() -> str:
    pairs = [[t, None] for t in TAGS if t != "input"] + [["input", ty] for ty in PROPS_TYPES]
    return _BLANK_HTML % json.dumps(pairs)


def browser_defaults(page) -> dict[tuple[str, str | None, str], str]:
    """(tag, input type or None, property) -> the computed value on BLANK_PAGE, which page shows."""
    rows = page.evaluate(
        "(props) => [...document.querySelectorAll('[data-probe-tag]')].map((e) => {"
        " const s = getComputedStyle(e); return [e.dataset.probeTag, e.dataset.probeType ?? null,"
        " Object.fromEntries(props.map((p) => [p, s.getPropertyValue(p)]))]; })",
        list(COLOUR_PROPERTIES),
    )
    return {(tag, ty, p): v for tag, ty, values in rows for p, v in values.items()}


def normalise(page, value: str) -> str:
    """The computed color of a probe element on BLANK_PAGE given color: value."""
    return page.evaluate(
        "(v) => { const d = document.createElement('div'); d.style.color = v; document.body.appendChild(d);"
        " const c = getComputedStyle(d).color; d.remove(); return c; }",
        value,
    )


# ---------- the proxy and the check's own pages ----------

@dataclass
class Recorded:
    at: float                 # the proxy's monotonic clock when the request line arrived
    method: str
    target: str               # as the browser sent it, PREFIX included
    origin: str | None
    status: int | None = None
    answered_at: float | None = None

    @property
    def unit_path(self) -> str | None:
        """The unit's path this request was forwarded to, without its query; None outside PREFIX."""
        if not self.target.startswith(PREFIX):
            return None
        return "/" + self.target[len(PREFIX):].split("?", 1)[0].split("#", 1)[0]


def _iframe_page(style: str, frame_src: str) -> str:
    """A host page: style for its own :root, and a script that hands the same rule to the framed page."""
    src = json.dumps(frame_src)
    inject = (
        f"<script>const f = document.getElementById('unit'); const rule = {json.dumps(style)};"
        " f.addEventListener('load', () => { if (!rule) return; const d = f.contentDocument;"
        " const s = d.createElement('style'); s.textContent = rule; d.head.appendChild(s); });"
        f" f.src = {src};</script>"
    )
    head = f"<style>{style}</style>" if style else ""
    return (
        "<!doctype html><html><head><meta charset='utf-8'><title>host</title>" + head + "</head><body>"
        "<iframe id='unit' title='unit' style='width:1400px;height:1000px;border:0'></iframe>"
        + inject + "</body></html>"
    )


def _token_rule() -> str:
    return ":root { " + " ".join(f"{t}: {c};" for t, c in zip(PALETTE, TEST_COLOURS, strict=True)) + " }"


class Proxy:
    """The check's server on REACH_HOST: its own pages, and PREFIX forwarded to the unit on HEALTHY_PORT."""

    def __init__(self) -> None:
        self.records: list[Recorded] = []
        self.lock = threading.Lock()
        self.in_flight = 0
        self.last_activity = time.monotonic()
        proxy = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def parse_request(self) -> bool:
                self._arrived = time.monotonic()
                return super().parse_request()

            def log_message(self, format: str, *args: Any) -> None:
                pass

            def do_GET(self) -> None:
                self._serve("GET")

            def do_POST(self) -> None:
                self._serve("POST")

            def do_HEAD(self) -> None:
                self._serve("HEAD")

            def _serve(self, method: str) -> None:
                rec = Recorded(self._arrived, method, self.path, self.headers.get("Origin"))
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                with proxy.lock:
                    proxy.records.append(rec)
                    proxy.in_flight += 1
                    proxy.last_activity = time.monotonic()
                try:
                    status, ctype, data = proxy.answer(method, self.path, body, self.headers.get("Content-Type"))
                finally:
                    with proxy.lock:
                        proxy.in_flight -= 1
                        proxy.last_activity = time.monotonic()
                rec.status, rec.answered_at = status, time.monotonic()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                if method != "HEAD":
                    self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer((REACH_HOST, 0), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.origin = f"http://{REACH_HOST}:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> Self:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()

    def url(self, path: str) -> str:
        return self.origin + path

    def page_url(self, hash_part: str = "") -> str:
        return self.origin + PREFIX + PAGE_ROUTE.lstrip("/") + hash_part

    def answer(self, method: str, target: str, body: bytes, ctype: str | None) -> tuple[int, str, bytes]:
        split = urllib.parse.urlsplit(target)
        html = "text/html; charset=utf-8"
        if split.path in (HOST_PAGE, BARE_PAGE):
            frame = PREFIX + PAGE_ROUTE.lstrip("/") + urllib.parse.parse_qs(split.query).get("a", [""])[0]
            style = _token_rule() if split.path == HOST_PAGE else ""
            return 200, html, _iframe_page(style, frame).encode("utf-8")
        if split.path == BLANK_PAGE:
            return 200, html, _blank_html().encode("utf-8")
        if not target.startswith(PREFIX):
            return 404, "text/plain", b"not served by the check"
        conn = http.client.HTTPConnection(REACH_HOST, HEALTHY_PORT, timeout=60)
        try:
            headers = {"Content-Type": ctype} if ctype else {}
            conn.request(method, "/" + target[len(PREFIX):], body=body or None, headers=headers)
            resp = conn.getresponse()
            return resp.status, resp.getheader("Content-Type") or "application/octet-stream", resp.read()
        except OSError as exc:
            return 502, "text/plain", f"the unit did not answer: {exc}".encode()
        finally:
            conn.close()

    def mark(self) -> int:
        with self.lock:
            return len(self.records)

    def since(self, mark: int) -> list[Recorded]:
        with self.lock:
            return list(self.records[mark:])

    def settle(self, quiet: float = SETTLE_S, timeout: float = WAIT_S) -> bool:
        """Wait until no request has been in flight for quiet seconds after its last answer."""
        called = time.monotonic()   # a request the page has not sent yet must not count as settled
        deadline = called + timeout
        while time.monotonic() < deadline:
            with self.lock:
                idle = self.in_flight == 0 and time.monotonic() - max(self.last_activity, called) >= quiet
            if idle:
                return True
            time.sleep(0.05)
        return False


# ---------- the store copies ----------

def _projects(check_root: str) -> str:
    return os.path.join(check_root, STORE, "projects")


def _prepare(check_root: str, pristine_store: str, pristine_prompts: str, how: str, seeded: str | None = None) -> None:
    """Restore check_root, then make its store copy empty or seed it; nothing else is written."""
    restore(check_root, pristine_store, pristine_prompts)
    projects = _projects(check_root)
    if how == "empty":
        shutil.rmtree(projects)
        os.mkdir(projects)
    elif how == "seeded" and seeded is not None:
        _seed(projects, seeded)


def _jsonl(path: str) -> list[dict[str, Any]]:
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _write_jsonl(path: str, rows: list[dict[str, Any]]) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("".join(json.dumps(r) + "\n" for r in rows))


def _entry_files(projects: str, name: str) -> list[str]:
    out = []
    for layer in ("spec", "architecture", "behaviour"):
        folder = os.path.join(projects, name, layer)
        if os.path.isdir(folder):
            out += [os.path.join(folder, f) for f in sorted(os.listdir(folder)) if f.endswith(".jsonl")]
    return out


def _seed_project(projects: str) -> str | None:
    """The first project by name holding an entry, a module, an issue and a request."""
    issues = {r.get("project") for r in _jsonl(os.path.join(projects, "issues.jsonl"))} \
        if os.path.isfile(os.path.join(projects, "issues.jsonl")) else set()
    inbox = {r.get("project") for r in _jsonl(os.path.join(projects, "inbox.jsonl"))} \
        if os.path.isfile(os.path.join(projects, "inbox.jsonl")) else set()
    for name in sorted(os.listdir(projects)):
        manifest = os.path.join(projects, name, "manifest.json")
        if not os.path.isfile(manifest) or name not in issues or name not in inbox:
            continue
        with open(manifest, encoding="utf-8") as f:
            if not json.load(f).get("modules"):
                continue
        if any(_jsonl(p) for p in _entry_files(projects, name)):
            return name
    return None


def _seed(projects: str, name: str) -> None:
    """SEED_TEXT in an entry's title and body, an issue's claim and assumption, a request's title and body,
    a label, the repository name and a module path of project name."""
    for path in _entry_files(projects, name):
        rows = _jsonl(path)
        if rows:
            rows[0] = {**rows[0], "title": SEED_TEXT, "body": SEED_TEXT}
            _write_jsonl(path, rows)
            break
    for file, fields in (("issues.jsonl", ("claim", "assumption")), ("inbox.jsonl", ("title", "body"))):
        path = os.path.join(projects, file)
        rows = _jsonl(path)
        mine = [i for i, r in enumerate(rows) if r.get("project") == name]
        if mine:
            i = mine[-1]
            rows[i] = {**rows[i], **dict.fromkeys(fields, SEED_TEXT)}
            _write_jsonl(path, rows)
    manifest = os.path.join(projects, name, "manifest.json")
    with open(manifest, encoding="utf-8") as f:
        m = json.load(f)
    m["labels"] = [*m.get("labels", []), SEED_TEXT]
    m["repo"] = SEED_TEXT
    modules = dict(m.get("modules") or {})
    if modules:
        first = min(modules)
        modules[SEED_TEXT] = modules.pop(first)
        m["modules"] = modules
    with open(manifest, "w", encoding="utf-8", newline="\n") as f:
        json.dump(m, f, indent=2)


# ---------- the unit's reads, over HTTP ----------

def _get(path: str) -> Any:
    conn = http.client.HTTPConnection(REACH_HOST, HEALTHY_PORT, timeout=60)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status != 200:
            raise RunnerError(f"GET {path} answered {resp.status}")
        return json.loads(raw)
    finally:
        conn.close()


def _listing(doc: Any) -> list[Any]:
    if isinstance(doc, list):
        return doc
    lists = [v for v in doc.values() if isinstance(v, list)] if isinstance(doc, dict) else []
    return lists[0] if len(lists) == 1 else []


@dataclass(frozen=True)
class StoreFacts:
    names: tuple[str, ...]                 # every project, by name
    largest: str                           # the most get_spine entries, ties by name order
    entries: Mapping[str, tuple[str, ...]]  # project -> its spine entry ids
    units: Mapping[str, tuple[str, ...]]    # project -> its unit keys


def _store_facts() -> StoreFacts:
    tools = {t["name"]: t["path"] for t in _get("/tools")["tools"] if t.get("method") == "GET"}

    def fill(tool: str, project: str) -> str:
        return tools[tool].replace("{project}", urllib.parse.quote(project, safe=""))

    names = tuple(sorted(p if isinstance(p, str) else p["name"] for p in _listing(_get(tools["list_projects"]))))
    entries, units = {}, {}
    for name in names:
        spine = _listing(_get(fill("get_spine", name)))
        entries[name] = tuple(e["id"] for e in spine if isinstance(e, dict) and "id" in e)
        u = _get(fill("get_units", name)) if "get_units" in tools else {}
        src = (u.get("cut") or u.get("live") or {}) if isinstance(u, dict) else {}
        units[name] = tuple(x["key"] for x in src.get("units", []) if isinstance(x, dict) and "key" in x)
    if not names:
        raise RunnerError("the restored copy stores no project")
    largest = min(names, key=lambda n: (-len(entries[n]), n))
    return StoreFacts(names, largest, entries, units)


# ---------- driving the page ----------

class Session:
    """One started unit, its label, and the proxy every page reaches it through."""

    def __init__(self, label: str, proxy: Proxy) -> None:
        self.label = label
        self.proxy = proxy


def _started(cmd: UnitCommand, check_root: str, own_env, launcher: Launcher) -> Started:
    unit = start(cmd, START_VARIANT, check_root, own_env, launcher)
    if unit.outcome != "listening":
        stop(unit)
        raise RunnerError(f"{cmd.label} started {unit.outcome!r}, not 'listening': "
                          f"{unit.stderr.decode('utf-8', 'replace')[-2000:]}")
    return unit


class Opened:
    """The page open in one browser tab, framed or top-level, with the browser's record of it."""

    def __init__(self, context, proxy: Proxy, placement: str, host: str = BARE_PAGE) -> None:
        self.context = context
        self.proxy = proxy
        self.placement = placement
        self.host = host
        self.tab = context.new_page()
        self.requests: list[tuple[str, str, str, bool]] = []   # (url, method, resource type, sent by the unit's page)
        self.documents: list[str] = []                         # every document the page's frame loaded
        self.addresses: list[str] = []
        self.tab.on("request", self._request)

    def _request(self, req) -> None:
        mine = self._is_page_frame(req.frame)
        self.requests.append((req.url, req.method, req.resource_type, mine))
        if mine and req.resource_type == "document":
            self.documents.append(req.url)

    def _is_page_frame(self, frame) -> bool:
        if self.placement == "top":
            return frame == self.tab.main_frame
        return frame != self.tab.main_frame

    def open(self, hash_part: str = "") -> None:
        if self.placement == "top":
            self.tab.goto(self.proxy.page_url(hash_part))
        else:
            self.tab.goto(self.proxy.url(self.host + "?a=" + urllib.parse.quote(hash_part, safe="")))
            deadline = time.monotonic() + WAIT_S
            while self.doc() is None and time.monotonic() < deadline:
                time.sleep(0.05)
        self.drawn()

    def reload(self) -> None:
        if self.placement == "top":
            self.tab.reload()
        else:
            self.doc().evaluate("() => { setTimeout(() => location.reload(), 0); }")
            time.sleep(0.3)
        self.drawn()

    def doc(self):
        """The page's own frame: the tab's main frame top-level, else the iframe's."""
        if self.placement == "top":
            return self.tab.main_frame
        for f in self.tab.frames:
            if f != self.tab.main_frame and f.url.startswith(self.proxy.origin + PREFIX):
                return f
        return None

    def drawn(self) -> None:
        self.proxy.settle()
        d = self.doc()
        if d is not None:
            self.addresses.append(d.url)

    def texts(self) -> str:
        return self.doc().evaluate("() => document.body ? document.body.innerText : ''")


def _click_text(doc, pattern: re.Pattern[str], what: str) -> None:
    doc.locator("button:visible, a:visible, [role=tab]:visible, [role=button]:visible").filter(
        has_text=pattern).first.click(timeout=WAIT_S * 1000)


def _view_pattern(view: str) -> re.Pattern[str]:
    return re.compile(r"^\s*" + re.escape(VIEW_TITLES[view]) + r"(?:\s|·|$)")


def switch_view(o: Opened, view: str) -> None:
    _click_text(o.doc(), _view_pattern(view), f"the {view} tab")
    o.drawn()


def _open_picker(doc) -> Callable[[str], None]:
    """Readies the project picker; the returned call commits a project by its visible name."""
    picker = doc.locator("[data-block=project]")
    native = picker.locator("select")
    if native.count():
        return lambda name: native.first.select_option(label=name, timeout=WAIT_S * 1000)
    picker.locator("button:visible, [role=combobox]:visible").first.click(timeout=WAIT_S * 1000)
    return lambda name: doc.get_by_role("option", name=name, exact=True).first.click(timeout=WAIT_S * 1000)


def switch_project(o: Opened, name: str) -> None:
    _open_picker(o.doc())(name)
    o.drawn()


def type_search(o: Opened, text: str) -> None:
    box = o.doc().locator("[data-block=search] input").first
    box.fill(text, timeout=WAIT_S * 1000)
    box.press("Enter")
    o.drawn()


def choose_layer(o: Opened, layer: str) -> None:
    _click_text(o.doc(), re.compile(r"^\s*" + re.escape(layer) + r"\s*$"), f"layer {layer}")
    o.drawn()


def choose_unit(o: Opened, key: str) -> None:
    _click_text(o.doc(), re.compile(r"^\s*" + re.escape(key) + r"(?![A-Za-z0-9-])"), f"unit {key}")
    o.drawn()


_UNIT_CARD = ".timeline button.card"
_PICKED_UNIT_JS = ("() => [...document.querySelectorAll('.timeline button.card.picked')]"
                   ".map((e) => (e.querySelector('span') || e).innerText.trim())")


def choose_unit_card(o: Opened) -> str | None:
    """Clicks the last unit card the order view shows, not the one it opened on unless it is the only one;
    returns its shown label."""
    cards = o.doc().locator(_UNIT_CARD + ":visible:not(.picked)")
    if not cards.count():
        cards = o.doc().locator(_UNIT_CARD + ":visible")
    if not cards.count():
        return None
    card = cards.last
    label = card.locator("span").first.inner_text(timeout=WAIT_S * 1000).strip()
    card.click(timeout=WAIT_S * 1000)
    o.drawn()
    return label


def _new_context(browser, scheme: str = "light", project: str | None = None, project_key: str | None = None,
                 visibility: bool = False):
    context = browser.new_context(color_scheme=scheme, viewport={"width": 1440, "height": 1100})
    script = "window.__seen = [];" \
             "document.addEventListener('visibilitychange', () => window.__seen.push(document.visibilityState));"
    if project is not None and project_key is not None:
        script += (f"try {{ if (location.pathname.startsWith({json.dumps(PREFIX)}))"
                   f" localStorage.setItem({json.dumps(project_key)}, {json.dumps(project)}); }} catch (e) {{}}")
    if visibility:
        script += (
            "(() => { const own = Object.getOwnPropertyDescriptor(Document.prototype, 'visibilityState');"
            " window.__forced = null;"
            " Object.defineProperty(document, 'visibilityState', { configurable: true,"
            "  get() { return window.__forced ?? own.get.call(document); } });"
            " Object.defineProperty(document, 'hidden', { configurable: true,"
            "  get() { return document.visibilityState === 'hidden'; } });"
            " window.__setHidden = (h) => { window.__forced = h ? 'hidden' : null;"
            "  document.dispatchEvent(new Event('visibilitychange')); }; })();"
        )
    context.add_init_script(script)
    return context


# ---------- reading the page ----------

_ELEMENTS_JS = """(args) => {
  const [props, sliceData] = args;
  const out = [];
  for (const e of document.querySelectorAll('body *')) {
    const s = getComputedStyle(e);
    const values = Object.fromEntries(props.map((p) => [p, s.getPropertyValue(p)]));
    const inSlice = e.closest('[data-' + sliceData + ']') !== null;
    out.push([e.tagName.toLowerCase(), e.tagName === 'INPUT' ? (e.type || 'text') : null, inSlice, values]);
  }
  return out;
}"""

_PLACES_JS = """(args) => {
  const [props, sliceColours] = args;
  const shown = (e) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
  const behind = (e) => {
    for (let x = e; x; x = x.parentElement) {
      const b = getComputedStyle(x).backgroundColor;
      if (b && b !== 'rgba(0, 0, 0, 0)' && b !== 'transparent') return b;
    }
    return 'canvas';
  };
  const out = [];
  for (const e of document.querySelectorAll('body *')) {
    if (!shown(e)) continue;
    const s = getComputedStyle(e);
    const own = [...e.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join('').trim();
    if (own) out.push(['text', own, [s.color, behind(e)]]);
    const hits = props.filter((p) => sliceColours.includes(s.getPropertyValue(p))).map((p) => p + '=' + s.getPropertyValue(p));
    if (hits.length) {
      let text = (e.innerText || '').trim();
      if (!text && e.parentElement) text = (e.parentElement.innerText || '').trim();
      out.push(['slice', text, hits]);
    }
  }
  return out;
}"""


def read_places(o: Opened, view: str, slice_colours: Iterable[str]) -> list[Place]:
    rows = o.doc().evaluate(_PLACES_JS, [list(COLOUR_PROPERTIES), sorted(slice_colours)])
    return [Place(view, (kind, text), tuple(colours)) for kind, text, colours in rows
            if not FRESHNESS_TEXT.match(text)]


def _status_texts(o: Opened) -> list[str]:
    return o.doc().evaluate(
        "() => [...document.querySelectorAll('[data-block=status] > *')].map((e) => (e.innerText || '').trim())")


# ---------- the runs ----------

class Run:
    """The state of one run(): the fault lists, the proxy and the browser, and how a unit is started."""

    def __init__(self, running: UnitCommand, rebuilt: UnitCommand, check_root: str, pristine_store: str,
                 pristine_prompts: str, own_env, launcher: Launcher, proxy: Proxy, browser) -> None:
        self.cmds = {"running": running, "rebuilt": rebuilt}
        self.check_root, self.pristine_store, self.pristine_prompts = check_root, pristine_store, pristine_prompts
        self.own_env, self.launcher, self.proxy, self.browser = own_env, launcher, proxy, browser
        self.faults: dict[str, list[str]] = {k: [] for k in (
            "page_rule", "empty", "open", "wiring", "source", "timing", "tokenless", "declared")}
        self.timings: list[SwitchTiming] = []
        self.seeded: str | None = None
        self.project_key = _bun(
            f"const a = await import({json.dumps((Path(rebuilt.install_root) / ADDRESS_SOURCE).as_uri())});"
            "console.log(JSON.stringify({k: a.PROJECT_KEY}));")["k"]

    def unit(self, which: str, how: str) -> Started:
        _prepare(self.check_root, self.pristine_store, self.pristine_prompts, how, self.seeded)
        return _started(self.cmds[which], self.check_root, self.own_env, self.launcher)

    def guarded(self, bucket: str, what: str, step: Callable[[], None]) -> None:
        """Runs one browser step; a browser failure inside it is a fault of bucket, never a halt."""
        try:
            step()
        except RunnerError:
            raise
        except Exception as exc:  # noqa: BLE001 -- a page that cannot be driven is a judged fault
            self.faults[bucket].append(f"{what}: {type(exc).__name__}: {str(exc).splitlines()[0] if str(exc) else ''}")


def _empty_run(r: Run) -> None:
    unit = r.unit("rebuilt", "empty")
    try:
        context = _new_context(r.browser)
        try:
            o = Opened(context, r.proxy, "framed", HOST_PAGE)
            o.open()
            for view in VIEWS:
                if view != VIEWS[0]:
                    switch_view(o, view)
                text = o.texts().lower()
                if EMPTY_TEXT not in text:
                    r.faults["empty"].append(f"view {view}: no {EMPTY_TEXT!r} text on the empty store")
                r.faults["empty"] += [f"view {view}: the failure text {t!r} on the empty store"
                                      for t in FAILURE_TEXTS if t in text]
                if NO_PROJECTS_TEXT not in text:
                    r.faults["empty"].append(f"view {view}: the project list does not say it is empty")
        finally:
            context.close()
    finally:
        stop(unit)


def _selection_faults(o: Opened, project: str, view: str, filt: str | None, when: str) -> list[str]:
    doc = o.doc()
    faults = []
    picked = doc.evaluate("() => { const s = document.querySelector('[data-block=project] select');"
                          " return s ? s.value : null; }")
    if picked != project:
        faults.append(f"{when}: the selected project is {picked!r}, not {project!r}")
    selected = doc.evaluate("() => [...document.querySelectorAll('[data-block=views] .selected')]"
                            ".map((e) => (e.innerText || '').trim())")
    if len(selected) != 1 or not _view_pattern(view).match(selected[0]):
        faults.append(f"{when}: the selected view markers are {selected}, not {VIEW_TITLES[view]!r}")
    route = urllib.parse.urlsplit(doc.url).fragment
    if not re.match("/" + re.escape(view) + r"(?:\?|$)", route) and not (route == "" and view == VIEWS[0]):
        faults.append(f"{when}: the address {doc.url!r} does not keep the view {view!r}")
    if filt is not None and view in ("spine", "read") and urllib.parse.quote(filt, safe="") not in route:
        faults.append(f"{when}: the address {doc.url!r} does not keep the filter {filt!r}")
    if view == "read" and filt is not None:
        on = doc.evaluate("() => [...document.querySelectorAll('[data-block=filter] .on')].map((e) => e.innerText.trim())")
        if on != [filt]:
            faults.append(f"{when}: the selected layer markers are {on}, not [{filt!r}]")
    if view == "order" and filt is not None:
        picked = doc.evaluate(_PICKED_UNIT_JS)
        if picked != [filt]:
            faults.append(f"{when}: the selected unit markers are {picked}, not [{filt!r}]")
        title = doc.evaluate("() => { const h = document.querySelector('[data-block=helper] h2');"
                             " return h ? h.innerText.trim() : null; }")
        if title != filt:
            faults.append(f"{when}: the unit panel shows {title!r}, not the chosen unit {filt!r}")
    if view == "spine" and filt is not None:
        focus = doc.evaluate("() => [...document.querySelectorAll('li.focus > button')].map((e) => e.innerText.trim())")
        if len(focus) != 1 or not focus[0].startswith(filt + " ·"):
            faults.append(f"{when}: the focused entry markers are {focus}, not [{filt!r}]")
        title = doc.evaluate("() => { const h = document.querySelector('[data-block=helper] h2');"
                             " return h ? h.innerText.trim() : null; }")
        if not (title or "").startswith(filt + " ·"):
            faults.append(f"{when}: the entry panel shows {title!r}, not the chosen entry {filt!r}")
    return faults


def _seeded_run(r: Run, facts: StoreFacts, defaults, norm: Callable[[str], str], light_slices: frozenset[str]) -> None:
    unit = r.unit("rebuilt", "seeded")
    project = r.seeded or facts.names[0]
    test_colours = {norm(c) for c in TEST_COLOURS}
    try:
        context = _new_context(r.browser, project=project, project_key=r.project_key)
        try:
            o = Opened(context, r.proxy, "framed", HOST_PAGE)
            opens = 1
            o.open()
            seen_seed = False
            for view in VIEWS:
                if view != VIEWS[0]:
                    switch_view(o, view)
                r.faults["page_rule"] += _selection_faults(o, project, view, None, f"after switching to {view}")
                seen_seed |= SEED_TEXT in o.texts()
                r.faults["page_rule"] += _frame_faults(o, view)
                r.faults["page_rule"] += _token_faults(o, view, test_colours, defaults, light_slices)
                filt = SERVER_FILTER.get(view)
                if filt == "layer":
                    for layer in LAYERS:
                        choose_layer(o, layer)
                        r.faults["page_rule"] += _selection_faults(o, project, view, layer, f"after layer {layer}")
                        seen_seed |= SEED_TEXT in o.texts()
                elif filt == "unit" and facts.units.get(project):
                    label = choose_unit_card(o)
                    if label is None:
                        r.faults["page_rule"].append(f"view {view}: no unit card to choose, though the store "
                                                     f"holds units {list(facts.units[project])}")
                    else:
                        r.faults["page_rule"] += _selection_faults(o, project, view, label, f"after unit {label}")
                elif filt == "entry" and facts.entries.get(project):
                    entry = facts.entries[project][0]
                    type_search(o, entry)
                    r.faults["page_rule"] += _selection_faults(o, project, view, entry, f"after entry {entry}")
                    seen_seed |= SEED_TEXT in o.texts()
                    switch_view(o, view)
            # a sample of the local filters: the read view's find, and the queues view's issues list
            switch_view(o, "read")
            r.faults["page_rule"] += _local_change_faults(o, r.proxy, "x")
            o.drawn()
            o.reload()
            opens += 1
            if not seen_seed:
                r.faults["page_rule"].append("SEED_TEXT is never shown as its characters in any view")
            if o.doc().evaluate("() => window.__pwned !== undefined"):
                r.faults["page_rule"].append("window.__pwned was set: stored markup ran")
            r.faults["page_rule"] += _request_faults(o, r.proxy)
            if len(o.documents) != opens:
                r.faults["page_rule"].append(f"the frame loaded {len(o.documents)} documents for {opens} opens and "
                                             f"reloads: {o.documents}")
            r.faults["page_rule"] += _address_faults(o, r.proxy)
        finally:
            context.close()
    finally:
        stop(unit)


def _frame_faults(o: Opened, view: str) -> list[str]:
    counts = o.doc().evaluate("(tags) => Object.fromEntries(tags.map((t) => [t, document.getElementsByTagName(t).length]))",
                              list(FORBIDDEN_TAGS))
    faults = [f"view {view}: the frame holds {n} {t} element(s)" for t, n in counts.items() if t != "script" and n]
    if counts.get("script", 0) != 1:
        faults.append(f"view {view}: the frame holds {counts.get('script', 0)} script elements, not the page's own one")
    return faults


def _token_faults(o: Opened, view: str, test_colours: set[str], defaults, light_slices: frozenset[str]) -> list[str]:
    seen = set()
    for tag, ty, in_slice, values in o.doc().evaluate(_ELEMENTS_JS, [list(COLOUR_PROPERTIES), SLICE_DATA]):
        for prop, value in values.items():
            if colour_fault(tag, ty, prop, value, test_colours, defaults, light_slices, in_slice):
                seen.add(f"view {view}: token frame: {tag}{'[' + ty + ']' if ty else ''} {prop} is {value}"
                         f"{' on a slice' if in_slice else ''}, neither a token's test colour nor a default")
    return sorted(seen)


def _request_faults(o: Opened, proxy: Proxy) -> list[str]:
    faults = []
    for url, method, kind, mine in o.requests:
        split = urllib.parse.urlsplit(url)
        origin = f"{split.scheme}://{split.netloc}"
        if not mine:
            if origin != proxy.origin:
                faults.append(f"a {kind} request to {url} left the proxy's origin")
            continue
        if origin != proxy.origin:
            faults.append(f"the page fetched {method} {url} from another origin")
        elif not split.path.startswith(PREFIX):
            faults.append(f"the page requested {method} {url}, outside {PREFIX}")
    return faults


def _address_faults(o: Opened, proxy: Proxy) -> list[str]:
    want = urllib.parse.urlsplit(proxy.page_url())
    faults = []
    for address in o.addresses:
        got = urllib.parse.urlsplit(address)
        if (got.scheme, got.netloc, got.path, got.query) != (want.scheme, want.netloc, want.path, want.query):
            faults.append(f"the frame's address {address!r} left the page's origin and path")
    return faults


def _tokenless_run(r: Run, placement: str, side: str, slice_colours: set[str]) -> None:
    run_name = f"{placement}/{side}"
    places: dict[str, list[Place]] = {}
    project = r.seeded
    for which in ("running", "rebuilt"):
        unit = r.unit(which, "seeded")
        try:
            context = _new_context(r.browser, side, project, r.project_key)
            try:
                o = Opened(context, r.proxy, placement)
                o.open()
                prefers = o.doc().evaluate("() => matchMedia('(prefers-color-scheme: dark)').matches")
                if prefers != (side == "dark"):
                    r.faults["tokenless"].append(f"{run_name} on the {which} page: prefers-color-scheme dark is "
                                                 f"{prefers}, so the run's side did not take")
                if which == "running":
                    marked = o.doc().evaluate("(m) => document.documentElement.classList.contains(m)", DARK_MARK)
                    if marked != (run_name == "top/dark"):
                        r.faults["tokenless"].append(f"{run_name}: today's page {'carries' if marked else 'lacks'} "
                                                     f"{DARK_MARK!r} on its root, so today's side did not take")
                got: list[Place] = []
                for view in VIEWS:
                    if view != VIEWS[0]:
                        switch_view(o, view)
                    got += read_places(o, view, slice_colours)
                places[which] = got
            finally:
                context.close()
        finally:
            stop(unit)
    r.faults["tokenless"] += place_faults(run_name, places["running"], places["rebuilt"])


# What the page shows as chosen, read by one rule from either page: the heading (view and project), the
# picker's project, the selected view tab, the focused spine entry, the find box, the picked slice, unit,
# file and row, and every toggle that is on (the read view's layer, the queues view's list, the edges).
_SHOWN_JS = """() => {
  const first = (e) => ((e.innerText || '').trim().split('\\n')[0] || '').trim();
  const all = (s) => [...document.querySelectorAll(s)].map(first);
  const sel = document.querySelector('select');
  return {
    heading: all('h1'),
    project: [sel ? sel.value : ''],
    view: all('.views .selected'),
    entry: all('li.focus > button'),
    find: [...document.querySelectorAll('input[title="Find in corpus"]')].map((e) => e.value),
    slice: [...document.querySelectorAll('.picked')].map((e) => e.dataset.slice !== undefined ? 'slice ' + e.dataset.slice : first(e)),
    on: all('.toggle.on'),
  };
}"""


@dataclass(frozen=True)
class OpenStep:
    step: str
    address: str                        # the page's own address, from its path on (the frame's origin differs by run)
    shown: Mapping[str, tuple[str, ...]]


def _open_steps(r: Run, which: str, facts: StoreFacts) -> list[OpenStep]:
    """The open and reload steps on one dashboard, every kept selection chosen through the page itself."""
    out: list[OpenStep] = []
    project = facts.names[-1] if len(facts.names) > 1 else facts.names[0]
    entries = facts.entries.get(project) or ()

    def state(o: Opened, step: str) -> None:
        doc = o.doc()
        split = urllib.parse.urlsplit(doc.url)
        shown = {k: tuple(v) for k, v in doc.evaluate(_SHOWN_JS).items()}
        out.append(OpenStep(step, urllib.parse.urlunsplit(("", "", split.path, split.query, split.fragment)), shown))

    def step(o: Opened, name: str, act: Callable[[], None]) -> None:
        try:
            act()
        except Exception as exc:  # noqa: BLE001 -- a selection the page offers no way to make is a judged fault
            r.faults["open"].append(f"{which} page, {name}: could not be chosen: {type(exc).__name__}: "
                                    f"{str(exc).splitlines()[0] if str(exc) else ''}")
        state(o, name)

    def click(o: Opened, selector: str, last: bool = False) -> None:
        found = o.doc().locator(selector)
        (found.last if last else found.first).click(timeout=WAIT_S * 1000)
        o.drawn()

    def press(o: Opened, pattern: str, what: str) -> None:
        _click_text(o.doc(), re.compile(pattern), what)
        o.drawn()

    def find(o: Opened, text: str) -> None:
        box = o.doc().locator('input[title="Find in corpus"]').first
        box.fill(text, timeout=WAIT_S * 1000)
        box.press("Enter")
        o.drawn()

    unit = r.unit(which, "seeded")
    context = _new_context(r.browser)
    kept_address = ""
    try:
        o = Opened(context, r.proxy, "framed")
        mark = r.proxy.mark()
        o.open()
        if which == "rebuilt":
            reads = [x for x in r.proxy.since(mark) if x.unit_path == SCREEN_PATH]
            if len(reads) != 1:
                r.faults["open"].append(f"the page open sent {len(reads)} screen reads, not one")
        state(o, "fresh open")
        step(o, "choose a project", lambda: switch_project(o, project))
        step(o, "choose the spine view", lambda: switch_view(o, "spine"))
        if entries:
            step(o, f"choose spine entry {entries[0]}",
                 lambda: press(o, r"^\s*" + re.escape(entries[0]) + r"\s*·", entries[0]))
        step(o, "choose the read view", lambda: switch_view(o, "read"))
        step(o, "choose layer A", lambda: choose_layer(o, "A"))
        step(o, "choose the last slice in the outline", lambda: click(o, ".outline li > button:visible", last=True))
        step(o, "type a read search", lambda: find(o, entries[0] if entries else "x"))
        step(o, "choose the modules view", lambda: switch_view(o, "modules"))
        step(o, "choose the last file", lambda: click(o, "li:not(.picked) > button.link:visible", last=True))
        step(o, "choose the queues view", lambda: switch_view(o, "queues"))
        step(o, "choose the issues list", lambda: press(o, r"^\s*Issues\b", "Issues"))
        step(o, "choose the read view again", lambda: switch_view(o, "read"))
        kept_address = urllib.parse.urlsplit(o.doc().url).fragment
        step(o, "reload with the kept selections", o.reload)
        stop(unit)
        _prepare(r.check_root, r.pristine_store, r.pristine_prompts, "seeded", r.seeded)
        shutil.rmtree(os.path.join(_projects(r.check_root), project))
        unit = _started(r.cmds[which], r.check_root, r.own_env, r.launcher)
        step(o, "reload with the remembered project absent", o.reload)
        # the page's own kept part, as it wrote it, behind a view name no page has
        query = kept_address.split("?", 1)[1] if "?" in kept_address else ""
        unknown = f"#/{UNKNOWN_VIEW}" + (f"?{query}" if query else "")
        step(o, "open an address naming an unknown view with the kept selections", lambda: o.open(unknown))
    finally:
        context.close()
        stop(unit)
    return out


def _open_run(r: Run, facts: StoreFacts) -> None:
    today = _open_steps(r, "running", facts)
    rebuilt = _open_steps(r, "rebuilt", facts)
    for a, b in zip(today, rebuilt, strict=False):
        if a.step != b.step:
            r.faults["open"].append(f"today's page took the step {a.step!r} where the rebuilt page took {b.step!r}")
            break
        if a.address != b.address:
            r.faults["open"].append(f"{a.step}: today's address is {a.address!r}, the rebuilt page's {b.address!r}")
        for part in sorted(set(a.shown) | set(b.shown)):
            if a.shown.get(part) != b.shown.get(part):
                r.faults["open"].append(f"{a.step}: today's page shows {part} {list(a.shown.get(part, ()))}, "
                                        f"the rebuilt page {list(b.shown.get(part, ()))}")
    if len(today) != len(rebuilt):
        r.faults["open"].append(f"today's page took {len(today)} steps, the rebuilt page {len(rebuilt)}")


def _screen_reads(records: list[Recorded]) -> list[Recorded]:
    return [x for x in records if x.unit_path == SCREEN_PATH]


def _wait_read(proxy: Proxy, mark: int, after: float, timeout: float, ok: bool = True) -> Recorded | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for x in _screen_reads(proxy.since(mark)):
            if x.at > after and x.answered_at is not None and (not ok or x.status == 200):
                return x
        time.sleep(0.05)
    return None


def _hide(r: Run, o: Opened, other, mark: int, after: float, length: float, name: str) -> float:
    """One hide placed against the next ask answered 200 after `after`; returns the show time."""
    faults = r.faults["wiring"]
    deadline = time.monotonic() + ASK_INTERVAL_S * 2 + WAIT_S
    while True:
        ask = _wait_read(r.proxy, mark, after, max(0.0, deadline - time.monotonic()))
        if ask is None:
            faults.append(f"{name}: no screen read answered 200 to place the hide against")
            return time.monotonic()
        if time.monotonic() <= ask.at + HIDE_START_S:
            break
        after = ask.at   # its hide instant has passed: place the hide against the next ask instead
    time.sleep(max(0.0, ask.at + HIDE_START_S - time.monotonic()))
    hidden_at = time.monotonic()
    other.bring_to_front()
    if o.doc().evaluate("() => document.visibilityState") != "hidden":
        o.doc().evaluate("() => window.__setHidden(true)")
    if "hidden" not in o.doc().evaluate("() => window.__seen"):
        faults.append(f"{name}: the page never saw 'hidden', so the hide did not take")
    time.sleep(max(0.0, hidden_at + length - time.monotonic()))
    shown_at = time.monotonic()
    o.tab.bring_to_front()
    o.doc().evaluate("() => { if (window.__forced) window.__setHidden(false); }")
    nxt = _wait_read(r.proxy, mark, shown_at, ASK_INTERVAL_S + WAIT_S, ok=False)
    records = r.proxy.since(mark)
    faults += [f"{name}: a request at {x.at:.3f} ({x.method} {x.target}) while hidden"
               for x in records if hidden_at <= x.at <= shown_at and x.unit_path != SCREEN_PATH]
    reads = [x.at for x in _screen_reads(records) if x.at > ask.at]
    faults += [f"{name}: {f}" for f in hide_faults(ask.at, hidden_at, shown_at, reads)]
    return nxt.at if nxt is not None else shown_at


def _wiring_run(r: Run) -> None:
    unit = r.unit("rebuilt", "seeded")
    context = _new_context(r.browser, project=r.seeded, project_key=r.project_key, visibility=True)
    faults = r.faults["wiring"]
    try:
        o = Opened(context, r.proxy, "top")
        mark = r.proxy.mark()
        o.tab.goto(r.proxy.page_url())
        first = _wait_read(r.proxy, mark, 0.0, WAIT_S, ok=False)
        if first is None:
            faults.append("the page open sent no screen read")
            return
        time.sleep(max(0.0, first.at + IDLE_S - time.monotonic()) + WAKE_LATENESS_S)
        minute = [x for x in r.proxy.since(mark) if first.at <= x.at <= first.at + IDLE_S]
        faults += [f"idle minute: {f}" for f in idle_faults(sorted(x.at for x in _screen_reads(minute)))]
        faults += [f"idle minute: a progress ask at {x.at:.3f}" for x in minute if x.unit_path == "/" + PROGRESS_PATH]
        other = context.new_page()
        last = _hide(r, o, other, mark, first.at + IDLE_S, SHORT_HIDE_S, "short hide")
        last = _hide(r, o, other, mark, last - TIMESTAMP_TOLERANCE_S, LONG_HIDE_S, "long hide")
        other.close()
        # a refresh press: one read at once, and the next ask stays where it was due
        prev = _wait_read(r.proxy, mark, last, ASK_INTERVAL_S + WAIT_S, ok=False)
        if prev is not None:
            time.sleep(2.0)
            pressed = time.monotonic()
            _click_text(o.doc(), re.compile(r"^\s*refresh\s*$"), "refresh")
            time.sleep(ASK_INTERVAL_S)
            reads = [x.at for x in _screen_reads(r.proxy.since(mark)) if x.at > pressed - TIMESTAMP_TOLERANCE_S]
            now = [t for t in reads if t <= pressed + WAKE_LATENESS_S]
            if len(now) != 1:
                faults.append(f"refresh press: {len(now)} screen reads at once, not one")
            due = prev.at + ASK_INTERVAL_S
            later = [t for t in reads if t > pressed + WAKE_LATENESS_S]
            if not later or not due - TIMESTAMP_TOLERANCE_S <= later[0] <= due + WAKE_LATENESS_S:
                faults.append(f"refresh press: the next ask is at {later[:1]}, not at its due instant {due:.3f}")
        # an action press: waiting, then done, and at most one screen read before the next ask
        switch_view(o, "ship")
        before = _screen_reads(r.proxy.since(mark))
        last_read = before[-1].at if before else time.monotonic()
        row = o.doc().locator("div").filter(has=o.doc().locator("label", has_text=re.compile(r"^Labels$"))).last
        pressed = time.monotonic()
        row.locator("button", has_text="Save").first.click(timeout=WAIT_S * 1000)
        said: list[str] = []
        deadline = time.monotonic() + WAIT_S
        while time.monotonic() < deadline and "done" not in said:
            text = row.inner_text()
            for word in ("waiting", "done"):
                if word in text and (not said or said[-1] != word):
                    said.append(word)
            time.sleep(0.02)
        if said[:1] != ["waiting"] or "done" not in said:
            faults.append(f"action press: the set_labels control said {said}, not waiting then done")
        o.drawn()
        reads = [x.at for x in _screen_reads(r.proxy.since(mark))
                 if pressed < x.at < last_read + ASK_INTERVAL_S - TIMESTAMP_TOLERANCE_S]
        if len(reads) > 1:
            faults.append(f"action press: {len(reads)} screen reads before the next ask")
        # a local filter change sends nothing
        switch_view(o, "read")
        faults += _local_change_faults(o, r.proxy, "y")
    finally:
        context.close()
        stop(unit)


def _local_change_faults(o: Opened, proxy: Proxy, text: str) -> list[str]:
    """The read view's find changed just after a drawn screen: no request in the SETTLE_S after it."""
    box = o.doc().locator("[data-block=filter] input").first
    box.fill(text, timeout=WAIT_S * 1000)
    mark, changed = proxy.mark(), time.monotonic()
    box.press("Enter")
    time.sleep(SETTLE_S)
    sent = [x for x in proxy.since(mark) if x.at <= changed + SETTLE_S]
    return [f"local filter change: sent {x.method} {x.target}" for x in sent]


@dataclass(frozen=True)
class Choice:
    project: str
    kind: str
    name: str                          # how the choice is reported
    ready: Callable[[Opened], None]    # brings the page to the screen before the switch, untimed
    arm: Callable[[Opened], Callable[[], None]]   # readies the switch; the returned call sends it


def _on(project: str, view: str) -> Callable[[Opened], None]:
    def ready(o: Opened) -> None:
        switch_project(o, project)
        switch_view(o, view)
    return ready


def _pick_project(project: str) -> Callable[[Opened], Callable[[], None]]:
    def arm(o: Opened) -> Callable[[], None]:
        commit = _open_picker(o.doc())
        return lambda: commit(project)
    return arm


def _press(pattern: re.Pattern[str], what: str) -> Callable[[Opened], Callable[[], None]]:
    def arm(o: Opened) -> Callable[[], None]:
        return lambda: _click_text(o.doc(), pattern, what)
    return arm


def _search(entry: str) -> Callable[[Opened], Callable[[], None]]:
    def arm(o: Opened) -> Callable[[], None]:
        box = o.doc().locator("[data-block=search] input").first
        box.fill(entry, timeout=WAIT_S * 1000)
        return lambda: box.press("Enter")
    return arm


def _choices(facts: StoreFacts) -> list[Choice]:
    """Per project: a project switch into it, a view switch, and the server filter values (entry, unit, layer)."""
    out = []
    for p in facts.names:
        other = next((n for n in facts.names if n != p), None)
        if other is not None:
            out.append(Choice(p, "project", f"{other} -> {p}", _on(other, "spine"), _pick_project(p)))
        out.append(Choice(p, "screen", "spine -> order", _on(p, "spine"), _press(_view_pattern("order"), "order")))
        entries, units = facts.entries.get(p, ()), facts.units.get(p, ())
        if entries:
            out.append(Choice(p, "filter", f"entry {entries[-1]}", _on(p, "spine"), _search(entries[-1])))
        if units:
            unit = re.compile(r"^\s*" + re.escape(units[-1]) + r"(?![A-Za-z0-9-])")
            out.append(Choice(p, "filter", f"unit {units[-1]}", _on(p, "order"), _press(unit, units[-1])))
        out.append(Choice(p, "filter", "layer A", _on(p, "read"), _press(re.compile(r"^\s*A\s*$"), "A")))
    return out


_ARM_JS = """(text) => {
  window.__mk = { text, t0: null, at: null };
  const first = (e) => { if (window.__mk.t0 === null) window.__mk.t0 = e.timeStamp; };
  for (const k of ['pointerdown', 'keydown', 'input', 'change']) document.addEventListener(k, first, { capture: true, once: true });
  const tick = () => {
    if (window.__mk.t0 !== null && document.body && document.body.innerText.includes(window.__mk.text)) {
      window.__mk.at = performance.now(); return;
    }
    requestAnimationFrame(tick);
  };
  requestAnimationFrame(tick);
}"""


def _timed(o: Opened, choice: Choice, text: str) -> float | None:
    choice.ready(o)
    send = choice.arm(o)
    o.doc().evaluate(_ARM_JS, text)
    send()
    deadline = time.monotonic() + WAIT_S
    while time.monotonic() < deadline:
        mk = o.doc().evaluate("() => window.__mk")
        if mk and mk.get("at") is not None and mk.get("t0") is not None:
            o.drawn()
            return max(0.0, (mk["at"] - mk["t0"]) / 1000.0)
        time.sleep(0.02)
    return None


def _markers(r: Run, o: Opened, choices: list[Choice]) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for c in choices:
        key = f"{c.project}|{c.kind}|{c.name}"
        try:
            c.ready(o)
            before = o.texts()
            c.arm(o)()
            o.drawn()
            texts = [t for t in _status_texts(o) if t and t not in before]
            out[key] = marker(texts, set(before.splitlines()))
        except Exception as exc:  # noqa: BLE001 -- a choice that cannot be driven is untimed
            r.faults["timing"].append(f"{key}: the rebuilt page could not be driven to it: {type(exc).__name__}")
            out[key] = None
    return out


def _timing_on(r: Run, which: str, choices: list[Choice], marks: dict[str, str | None] | None,
               facts: StoreFacts) -> tuple[dict[str, list[float]], dict[str, str | None]]:
    unit = r.unit(which, "restored")
    durations: dict[str, list[float]] = {}
    try:
        context = _new_context(r.browser, project=facts.names[0], project_key=r.project_key)
        try:
            o = Opened(context, r.proxy, "framed")
            o.open()
            if marks is None:
                marks = _markers(r, o, choices)
            for c in choices:
                key = f"{c.project}|{c.kind}|{c.name}"
                text = marks.get(key)
                if text is None:
                    continue
                got = durations.setdefault(key, [])
                for _ in range(SWITCH_REPEATS):
                    try:
                        t = _timed(o, c, text)
                    except Exception as exc:  # noqa: BLE001 -- a switch that cannot be driven is a timing fault
                        r.faults["timing"].append(f"{which} {key}: the switch could not be driven: {type(exc).__name__}")
                        break
                    if t is None:
                        r.faults["timing"].append(f"{which} {key}: {text!r} was not displayed within {WAIT_S} s")
                        break
                    got.append(t)
        finally:
            context.close()
    finally:
        stop(unit)
    return durations, marks


def _timing_run(r: Run, facts: StoreFacts) -> None:
    choices = _choices(facts)
    rebuilt, marks = _timing_on(r, "rebuilt", choices, None, facts)
    today, _ = _timing_on(r, "running", choices, marks, facts)
    for p in facts.names:
        for kind in SWITCH_KINDS:
            mine = [c for c in choices if c.project == p and c.kind == kind]
            keys = [f"{c.project}|{c.kind}|{c.name}" for c in mine]
            untimed = tuple(c.name for c, k in zip(mine, keys, strict=True) if marks.get(k) is None)
            a = [t for k in keys for t in today.get(k, [])]
            b = [t for k in keys for t in rebuilt.get(k, [])]
            ma = statistics.median(a) if a else None
            mb = statistics.median(b) if b else None
            ratio = ma / mb if ma is not None and mb else None
            r.timings.append(SwitchTiming(p, kind, ma, mb, ratio, untimed))
            if ma is None or mb is None:
                if p == facts.largest and kind == "project":
                    r.faults["timing"].append(f"{p} project switches are untimed on the project with the most entries")
                continue
            if p == facts.largest and kind == "project":
                if mb > PROJECT_SWITCH_MARGIN * ma:
                    r.faults["timing"].append(f"{p} project: rebuilt median {mb:.3f} s is more than "
                                              f"{PROJECT_SWITCH_MARGIN} x today's {ma:.3f} s")
            elif not mb < ma:
                r.faults["timing"].append(f"{p} {kind}: rebuilt median {mb:.3f} s is not below today's {ma:.3f} s")


def run(running: UnitCommand, rebuilt: UnitCommand, check_root: str, pristine_store: str, pristine_prompts: str,
        own_env, launcher: Launcher) -> BrowserReport:
    """The whole browser check; RunnerError halts it, every judged failure is a fault in the report."""
    if launcher is None:
        raise ValueError("run starts units only through the shared launch's Launcher; launcher is None")
    from playwright.sync_api import sync_playwright

    sources = source_faults(rebuilt.install_root)
    today_text = Path(running.install_root, "mu_spec", PAGE_ASSET).read_text(encoding="utf-8")
    rebuilt_path = Path(rebuilt.install_root, "mu_spec", PAGE_ASSET)
    rebuilt_text = rebuilt_path.read_text(encoding="utf-8") if rebuilt_path.is_file() else ""
    with Proxy() as proxy, sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            r = Run(running, rebuilt, check_root, pristine_store, pristine_prompts, own_env, launcher, proxy, browser)
            r.faults["source"] += sources
            probe_context = browser.new_context()
            probe = probe_context.new_page()
            probe.goto(proxy.url(BLANK_PAGE))
            defaults = browser_defaults(probe)

            def norm(v: str) -> str:
                return normalise(probe, v)

            values, extra = palette_values(rebuilt_text)
            mine = {k: norm(v) for k, v in values.items()}
            today = {k: norm(v) for k, v in today_values(today_text).items()}
            r.faults["declared"] += declared_faults(mine, extra, today)
            light_slices = frozenset(v for k, v in mine.items() if k[0] == "slice" and k[2] == "light")
            today_slices = {v for k, v in today.items() if k[0] == "slice"}
            tests = [norm(c) for c in TEST_COLOURS]
            slices_either = today_slices | {v for k, v in mine.items() if k[0] == "slice"}
            if len(set(tests)) != len(tests) or set(tests) & (slices_either | set(defaults.values())):
                r.faults["page_rule"].append("the test colours are not distinct from each other, the slice colours "
                                             "and the browser's defaults")

            unit = r.unit("rebuilt", "restored")
            try:
                facts = _store_facts()
            finally:
                stop(unit)
            r.seeded = _seed_project(os.path.join(pristine_store, "projects")) or facts.largest

            r.guarded("empty", "the empty store", lambda: _empty_run(r))
            r.guarded("page_rule", "the seeded store", lambda: _seeded_run(r, facts, defaults, norm, light_slices))
            for placement, side in TOKENLESS_RUNS:
                r.guarded("tokenless", f"{placement}/{side}",
                          functools.partial(_tokenless_run, r, placement, side, today_slices))
            r.guarded("open", "open and reload", lambda: _open_run(r, facts))
            r.guarded("wiring", "the wiring run", lambda: _wiring_run(r))
            r.guarded("timing", "the timing run", lambda: _timing_run(r, facts))
            probe_context.close()
        finally:
            browser.close()
    f = r.faults
    return BrowserReport(
        page_rule_faults=tuple(f["page_rule"]), empty_faults=tuple(f["empty"]), open_faults=tuple(f["open"]),
        wiring_faults=tuple(f["wiring"]), source_faults=tuple(f["source"]), timings=tuple(r.timings),
        timing_faults=tuple(f["timing"]), tokenless_faults=tuple(f["tokenless"]), declared_faults=tuple(f["declared"]),
    )


assert IDLE_SPAN_S == 60 - 6 * TIMESTAMP_TOLERANCE_S
assert IDLE_MAX_READS == math.ceil(60 / ASK_INTERVAL_S)
assert DECLARED_FALLBACKS == 2 * len(PALETTE) and DECLARED_SLICES == 2 * (len(SLICE_VARS) + 1)
assert DECLARED_FALLBACKS + DECLARED_SLICES == PALETTE_DECLARATIONS
