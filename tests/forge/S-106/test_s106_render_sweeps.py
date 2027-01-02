"""S-106 (S-1026): the page source sweeps, over a scratch root the test fills (items 3-11).

The scratch root holds a copy of dashboard/src/render.ts, a probe file, a file at ADDRESS_MODULE and a
template built from render.ts's constants: the palette block with distinct hex values, then one rule in
each colour form. The sweep below is written from the contract's text (its removals, its two naming
rules and its six assertions); it imports no check module. Sinks and regexes are render.ts's own
exports; NETWORK_SINKS is net.ts's (S-1000)."""

import re
from collections import Counter

import pytest

from pathlib import Path

RENDER = Path(__file__).resolve().parents[3] / "dashboard" / "src" / "render.ts"

IDENT = "A-Za-z0-9_$"
SRC = "dashboard/src"
RENDER_REL = "dashboard/src/render.ts"
PROBE_REL = "dashboard/src/probe.ts"
TEMPLATE_REL = "dashboard/index.html"


# ---------- the contract's rules ----------

def names_bounded(text: str, s: str) -> int:
    """Occurrences of s in text under the bounded rule (markup and address sinks)."""
    pat = re.escape(s)
    if re.match(f"[{IDENT}]", s[0]):
        pat = f"(?<![{IDENT}])" + pat
    if re.match(f"[{IDENT}]", s[-1]):
        pat = pat + f"(?![{IDENT}])"
    return len(re.findall(pat, text))


def names_plain(text: str, s: str) -> int:
    return text.count(s)


def remove_swept(text: str, names) -> str:
    """Remove each swept declaration: from a column-0 'export const <name>' line (next char not an
    identifier char) through following lines starting with space, tab, ')', ']' or '}'."""
    lines = text.replace("\r\n", "\n").split("\n")
    starts = [re.compile("export const " + re.escape(n) + f"(?![{IDENT}])") for n in names]
    out, i = [], 0
    while i < len(lines):
        if any(p.match(lines[i]) for p in starts):
            i += 1
            while i < len(lines) and lines[i] != "" and lines[i][0] in " \t)]}":
                i += 1
            continue
        out.append(lines[i])
        i += 1
    return "\n".join(out)


def remove_block(text: str, begin: str, end: str) -> str:
    b = text.find(begin)
    if b < 0:
        return text
    e = text.find(end, b + len(begin))
    if e < 0:
        return text
    return text[:b] + text[e + len(end):]


def expected_names(k) -> list:
    return [k["fallbacks"][t] for t in k["PALETTE"]] + list(k["SLICE_VARS"]) + [k["NO_SLICE_VAR"]]


def parse_block(template: str, k):
    """(faults, rules): the block's faults, and its rules as (selector, [names])."""
    begin, end = k["PALETTE_BEGIN"], k["PALETTE_END"]
    faults = []
    if template.count(begin) != 1:
        faults.append(f"{template.count(begin)} PALETTE_BEGIN")
    if template.count(end) != 1:
        faults.append(f"{template.count(end)} PALETTE_END")
    b = template.find(begin)
    e = template.find(end, b + len(begin)) if b >= 0 else -1
    if b < 0 or e < 0:
        return faults + ["no block"], []
    inner = template[b + len(begin):e]
    m = re.fullmatch(r"\s*([^{}]+?)\s*\{([^{}]*)\}\s*([^{}]+?)\s*\{([^{}]*)\}\s*", inner)
    if not m:
        return faults + ["block is not two plain rules"], []
    want = expected_names(k)
    rules = []
    for sel, body, side in ((m.group(1), m.group(2), "light"), (m.group(3), m.group(4), "dark")):
        if sel.strip() != k["SIDE_CONDITION"][side]:
            faults.append(f"{side} rule under {sel.strip()!r}")
        names = []
        for decl in (d.strip() for d in body.split(";")):
            if not decl:
                continue
            dm = re.fullmatch(r"(--[A-Za-z0-9-]+)\s*:\s*(\S.*)", decl, re.S)
            if not dm:
                faults.append(f"{side}: not a custom property declaration: {decl!r}")
                continue
            names.append(dm.group(1))
        if len(names) != len(set(names)):
            faults.append(f"{side}: a name declared twice")
        if sorted(set(names)) != sorted(want) or len(names) != len(want):
            faults.append(f"{side}: declarations {len(names)}, names differ from the 24")
        rules.append((sel.strip(), names))
    return faults, rules


def sweep(root, k, removals=True) -> Counter:
    """Every hit of the six assertions over the scratch root, as (kind, file, what)."""
    hits = Counter()
    files = {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
             for p in (root / SRC).rglob("*") if p.is_file()}
    template = (root / TEMPLATE_REL).read_text(encoding="utf-8")
    lit = re.compile(k["COLOUR_LITERAL"])
    var = re.compile(k["COLOUR_VAR"])
    fb = k["fallbacks"]
    slice_names = set(k["SLICE_VARS"]) | {k["NO_SLICE_VAR"]}

    def colour(rel, text):
        for m in lit.finditer(text):
            hits[("colour", rel, m.group(0))] += 1
        for m in var.finditer(text):
            name, fall = m.group(1), m.group(2)
            ok = (name in fb and fall == fb[name]) or (name in slice_names and fall is None)
            if not ok:
                hits[("colour", rel, m.group(0))] += 1

    for rel, raw in files.items():
        swept = remove_swept(raw, k["SWEPT_DECLARATIONS"]) if (removals and rel == RENDER_REL) else raw
        for s in k["MARKUP_SINKS"]:
            if names_bounded(swept, s):
                hits[("markup", rel, s)] += names_bounded(swept, s)
        if rel != k["ADDRESS_MODULE"]:
            for s in k["ADDRESS_SINKS"]:
                if names_bounded(swept, s):
                    hits[("address", rel, s)] += names_bounded(swept, s)
        if rel != "dashboard/src/net.ts":
            for s in k["NETWORK_SINKS"]:
                if names_plain(raw, s):
                    hits[("network", rel, s)] += names_plain(raw, s)
        colour(rel, swept)

    for s in k["MARKUP_SINKS"]:
        if names_bounded(template, s):
            hits[("markup", TEMPLATE_REL, s)] += names_bounded(template, s)
    for s in k["ADDRESS_SINKS"]:
        if names_bounded(template, s):
            hits[("address", TEMPLATE_REL, s)] += names_bounded(template, s)
    t = remove_block(template, k["PALETTE_BEGIN"], k["PALETTE_END"]) if removals else template
    colour(TEMPLATE_REL, t)
    faults, _ = parse_block(template, k)
    for f in faults:
        hits[("block", TEMPLATE_REL, f)] += 1
    return hits


# ---------- the scratch root ----------

def block_rules(k):
    names = expected_names(k)
    light = [(n, f"#{i + 1:06x}") for i, n in enumerate(names)]
    dark = [(n, f"#{i + 101:06x}") for i, n in enumerate(names)]
    return light, dark


def rule(sel, decls):
    return sel + " {\n" + "".join(f"  {n}: {v};\n" for n, v in decls) + "}\n"


def build_template(k, light=None, dark=None, block_inner=None, after=""):
    if light is None or dark is None:
        light, dark = block_rules(k)
    inner = block_inner if block_inner is not None else (
        rule(k["SIDE_CONDITION"]["light"], light) + rule(k["SIDE_CONDITION"]["dark"], dark))
    forms = ("p { color: " + k["colours"]["--ink"] + "; }\n"
             ".s { background: var(" + k["SLICE_VARS"][0] + "); }\n"
             ".n { background: var(" + k["NO_SLICE_VAR"] + "); }\n")
    return ("<!doctype html>\n<html>\n<head>\n<style>\n" + k["PALETTE_BEGIN"] + "\n" + inner
            + k["PALETTE_END"] + "\n" + forms + after + "</style>\n</head>\n<body></body>\n</html>\n")


def fill(root, k, probe="", address="const here = location.search;\n", template=None, render=None):
    (root / SRC).mkdir(parents=True, exist_ok=True)
    (root / RENDER_REL).write_text(render if render is not None else RENDER.read_text(encoding="utf-8"),
                                   encoding="utf-8")
    (root / PROBE_REL).write_text(probe, encoding="utf-8")
    addr = root / k["ADDRESS_MODULE"]
    addr.parent.mkdir(parents=True, exist_ok=True)
    addr.write_text(address, encoding="utf-8")
    (root / TEMPLATE_REL).write_text(template if template is not None else build_template(k), encoding="utf-8")
    return root


def delta(root_a, root_b, k) -> Counter:
    return sweep(root_b, k) - sweep(root_a, k)


@pytest.fixture
def base(tmp_path, consts):
    return fill(tmp_path / "base", consts)


# ---------- the tests ----------

def test_sweep_as_filled_is_clean(base, consts):
    """S-1026#3: the sweep as filled finds no hit and no block fault: two rules of 24."""
    assert consts["ADDRESS_MODULE"] == "dashboard/src/address.ts"
    assert consts["SWEPT_DECLARATIONS"] == ["MARKUP_SINKS", "ADDRESS_SINKS", "COLOUR_LITERAL", "COLOUR_VAR"]
    assert sweep(base, consts) == Counter()
    faults, rules = parse_block((base / TEMPLATE_REL).read_text(encoding="utf-8"), consts)
    assert faults == []
    assert [len(n) for _, n in rules] == [24, 24]
    assert sum(len(n) for _, n in rules) == consts["PALETTE_DECLARATIONS"]


def test_removals(tmp_path, consts):
    """S-1026#4: removing ADDRESS_SINKS leaves `const x = location`, which the address sweep flags; a
    one-line declaration goes, the empty line after stays; the block removal leaves 'a  b', and with no
    end marker nothing goes."""
    swept = consts["SWEPT_DECLARATIONS"]
    assert "ADDRESS_SINKS" in swept
    text = 'export const ADDRESS_SINKS = [\n  "location",\n  "history.",\n]\nconst x = location'
    left = remove_swept(text, swept)
    assert left == "const x = location"
    assert names_bounded(left, "location") == 1 and "location" in consts["ADDRESS_SINKS"]
    assert remove_swept('export const MARKUP_SINKS = ["innerHTML"]\n\nconst y = 1', swept) == "\nconst y = 1"
    assert remove_swept("export const ADDRESS_SINKSX = 1\n", swept) == "export const ADDRESS_SINKSX = 1\n"
    begin, end = consts["PALETTE_BEGIN"], consts["PALETTE_END"]
    assert (begin, end) == ("/*palette*/", "/*end palette*/")
    assert remove_block("a /*palette*/ x; /*end palette*/ b", begin, end) == "a  b"
    assert remove_block("a /*palette*/ x; b", begin, end) == "a /*palette*/ x; b"
    # the render.ts copy, filled with this declaration appended, is flagged by the address sweep
    src = RENDER.read_text(encoding="utf-8").replace("\r\n", "\n").rstrip("\n")
    root = fill(tmp_path / "r", consts, render=src + "\n\n" + text + "\n")
    d = delta(fill(tmp_path / "b", consts), root, consts)
    assert d == Counter({("address", RENDER_REL, "location"): 1})


BOUNDED_CASES = [
    ("Array<any>", "<a", False), ("<a href=", "<a", True), ("<a>", "<a", True), ("<abbr>", "<a", False),
    ("allocation", "location", False), ("locationText", "location", False),
    ("window.location", "location", True), ("const location =", "location", True),
    ("myhistory.x", "history.", False), ("x.history.push", "history.", True),
    ("_innerHTML", "innerHTML", False), ("innerHTMLx", "innerHTML", False), ("el.innerHTML =", "innerHTML", True),
]


def test_bounded_rule_and_quiet_probe(tmp_path, base, consts):
    """S-1026#5: the bounded rule answers every worked case as stated; a probe holding
    `const a: Array<any> = []`, `const allocation = 1` and the bodies of darkSide and markSide is no hit."""
    sinks = set(consts["MARKUP_SINKS"]) | set(consts["ADDRESS_SINKS"])
    for text, s, named in BOUNDED_CASES:
        assert s in sinks
        assert (names_bounded(text, s) > 0) is named, (text, s)
    probe = ("const a: Array<any> = []\n"
             "const allocation = 1\n"
             "function d(win: any) { return win.self === win.top && win.matchMedia(\"(prefers-color-scheme: dark)\").matches; }\n"
             "function m(win: any) { win.document.documentElement.classList.add(DARK_MARK); }\n")
    root = fill(tmp_path / "p", consts, probe=probe)
    assert sweep(root, consts) == Counter()


def _in_el(src: str, line: str) -> str:
    lines = src.replace("\r\n", "\n").split("\n")
    start = next(i for i, ln in enumerate(lines) if re.match(r"export function el\b", ln))
    body = next(i for i in range(start, len(lines)) if lines[i].rstrip().endswith("{"))
    return "\n".join(lines[:body + 1] + [line] + lines[body + 1:])


def test_markup_and_address_hits(tmp_path, base, consts):
    """S-1026#6: `x.innerHTML = s` added in el is one markup hit; `const k = localStorage` is one address
    hit in the probe, none in ADDRESS_MODULE."""
    src = RENDER.read_text(encoding="utf-8")
    r1 = fill(tmp_path / "el", consts, render=_in_el(src, "  x.innerHTML = s"))
    assert delta(base, r1, consts) == Counter({("markup", RENDER_REL, "innerHTML"): 1})
    r2 = fill(tmp_path / "probe", consts, probe="const k = localStorage\n")
    assert delta(base, r2, consts) == Counter({("address", PROBE_REL, "localStorage"): 1})
    r3 = fill(tmp_path / "addr", consts, address="const here = location.search;\nconst k = localStorage\n")
    assert delta(base, r3, consts) == Counter()


HIT_FORMS = ['"#1a2b3c"', '"rgb(1, 2, 3)"', '"var(--ink)"', '"var(--ink, var(--fallback-rule))"',
             '"var(--slice-0)"', '"var(--slice-3, var(--fallback-ink))"']
QUIET_FORMS = ["colour('--ink')", '"var(--slice-3)"', '"var(--slice-none)"']


def test_colour_forms_in_probe(tmp_path, base, consts):
    """S-1026#7: in the probe, each alone, "#1a2b3c", "rgb(1, 2, 3)", var(--ink),
    var(--ink, var(--fallback-rule)), var(--slice-0), var(--slice-3, var(--fallback-ink)) are one colour
    hit; colour('--ink'), var(--slice-3) and var(--slice-none) none."""
    for i, form in enumerate(HIT_FORMS):
        root = fill(tmp_path / f"h{i}", consts, probe=f"const s = {form}\n")
        d = delta(base, root, consts)
        assert sum(d.values()) == 1, (form, d)
        ((kind, rel, _),) = d.keys()
        assert (kind, rel) == ("colour", PROBE_REL), (form, d)
    for i, form in enumerate(QUIET_FORMS):
        root = fill(tmp_path / f"q{i}", consts, probe=f"const s = {form}\n")
        assert delta(base, root, consts) == Counter(), form


def test_without_removals(base, consts):
    """S-1026#8: without the removals render.ts gives markup and address hits, the template colour hits."""
    hits = sweep(base, consts, removals=False)
    kinds = Counter((kind, rel) for kind, rel, _ in hits.elements())
    assert kinds[("markup", RENDER_REL)] > 0
    assert kinds[("address", RENDER_REL)] > 0
    assert kinds[("colour", TEMPLATE_REL)] > 0


def test_template_after_block(tmp_path, base, consts):
    """S-1026#9: after the block `p { color: #fff; }` is one colour hit, a `.dark p` rule in a token form
    none; a second PALETTE_BEGIN is a hit."""
    r1 = fill(tmp_path / "lit", consts, template=build_template(consts, after="p { color: #fff; }\n"))
    d = delta(base, r1, consts)
    assert d == Counter({("colour", TEMPLATE_REL, "#fff"): 1})
    r2 = fill(tmp_path / "tok", consts,
              template=build_template(consts, after=".dark p { color: " + consts["colours"]["--ink"] + "; }\n"))
    assert delta(base, r2, consts) == Counter()
    r3 = fill(tmp_path / "two", consts, template=build_template(consts, after=consts["PALETTE_BEGIN"] + "\n"))
    d3 = delta(base, r3, consts)
    assert sum(d3.values()) >= 1 and all(kind == "block" for kind, _, _ in d3)


def test_block_faults(tmp_path, base, consts):
    """S-1026#10: each alone is a block fault: --slice-none missing from the dark rule (47); moved from
    it into the light rule (48); the rules swapped; the dark rule as :root in a colour-scheme media rule;
    --slice-11 added; `color: #fff;` added in the dark rule."""
    k = consts
    light, dark = block_rules(k)
    none = k["NO_SLICE_VAR"]
    L, D = k["SIDE_CONDITION"]["light"], k["SIDE_CONDITION"]["dark"]
    dark_missing = [d for d in dark if d[0] != none]
    moved = [d for d in dark if d[0] == none][0]
    variants = {
        "missing": build_template(k, light, dark_missing),
        "moved": build_template(k, light + [moved], dark_missing),
        "swapped": build_template(k, block_inner=rule(D, dark) + rule(L, light)),
        "media": build_template(k, block_inner=rule(L, light)
                                + "@media (prefers-color-scheme: dark) {\n" + rule(L, dark) + "}\n"),
        "slice-11": build_template(k, light, dark + [("--slice-11", "#0000ff")]),
        "color": build_template(k, light, dark + [("color", "#fff")]),
    }
    assert sum(len(r) for r in (light, dark_missing)) == 47
    assert sum(len(r) for r in (light + [moved], dark_missing)) == 48
    for name, template in variants.items():
        root = fill(tmp_path / name, k, template=template)
        d = delta(base, root, k)
        assert any(kind == "block" for kind, _, _ in d), (name, d)


NETWORK_FORMS = ["new SharedWorker(u)", "new Worker(u)", "prefetch(x)", "new WebSocketStream(u)"]


def test_network_hits(tmp_path, base, consts):
    """S-1026#11: in a file other than net.ts each of `new SharedWorker(u)`, `new Worker(u)`, `prefetch(x)`
    and `new WebSocketStream(u)` is a network hit (net.ts is the exemption)."""
    for i, form in enumerate(NETWORK_FORMS):
        root = fill(tmp_path / f"n{i}", consts, probe=f"const w = {form}\n")
        d = delta(base, root, consts)
        assert d and all((kind, rel) == ("network", PROBE_REL) for kind, rel, _ in d), (form, d)
        (root / "dashboard/src/net.ts").write_text(f"const w = {form}\n", encoding="utf-8")
        (root / PROBE_REL).write_text("", encoding="utf-8")
        assert delta(base, root, consts) == Counter(), form
