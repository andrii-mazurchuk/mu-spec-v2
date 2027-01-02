"""S-106 (S-1026): render.ts's values, colour functions, side mark and text-only element path.

Items 1-2 read the exported constants; items 12-13 hand darkSide and markSide fake windows; items
14-16 run el and mount against a fake document (no DOM library is installed)."""

DARK_QUERY = "(prefers-color-scheme: dark)"


def test_constants(consts):
    """S-1026#1: PALETTE 13 distinct '--' names; SLICE_VARS --slice-1..10; NO_SLICE_VAR; SIDES;
    SIDE_CONDITION ':root'/'.dark' = '.' + DARK_MARK; PALETTE_DECLARATIONS 48 = 2 x (13 + 11)."""
    p = consts["PALETTE"]
    assert len(p) == 13 and len(set(p)) == 13
    assert all(isinstance(t, str) and t.startswith("--") and len(t) > 2 for t in p)
    assert consts["SLICE_VARS"] == [f"--slice-{i}" for i in range(1, 11)]
    assert consts["NO_SLICE_VAR"] == "--slice-none"
    assert consts["SIDES"] == ["light", "dark"]
    assert consts["DARK_MARK"] == "dark"
    assert consts["SIDE_CONDITION"] == {"light": ":root", "dark": ".dark"}
    assert consts["SIDE_CONDITION"]["dark"] == "." + consts["DARK_MARK"]
    slice_count = len(consts["SLICE_VARS"]) + 1
    assert consts["PALETTE_DECLARATIONS"] == 48 == 2 * (len(p) + slice_count)


def test_colour_and_slice_colour(consts):
    """S-1026#2: colour(t) is 'var(t, var(fallbackName(t)))' for every t; sliceColour 0/3/null."""
    assert consts["FALLBACK_PREFIX"] == "--fallback-"
    for t in consts["PALETTE"]:
        fb = consts["fallbacks"][t]
        assert fb == "--fallback-" + t[2:]
        assert consts["colours"][t] == f"var({t}, var({fb}))"
    assert "--ink" in consts["PALETTE"]
    assert consts["colours"]["--ink"] == "var(--ink, var(--fallback-ink))"
    assert consts["sliceColours"] == {"0": "var(--slice-1)", "3": "var(--slice-4)", "null": "var(--slice-none)"}


_WIN = r"""
function fakeWin(top: boolean, matches: boolean) {
  const asked: string[] = [];
  const calls: string[] = [];
  const classes = new Set<string>();
  const classList = {
    add(...c: string[]) { calls.push("add:" + c.join(",")); c.forEach((x) => classes.add(x)); },
    remove(...c: string[]) { calls.push("remove:" + c.join(",")); c.forEach((x) => classes.delete(x)); },
    toggle(c: string, f?: boolean) { calls.push("toggle:" + c); const on = f ?? !classes.has(c); on ? classes.add(c) : classes.delete(c); return on; },
    contains(c: string) { return classes.has(c); },
  };
  const w: any = {
    matchMedia(q: string) { asked.push(q); return { matches, media: q, addEventListener() { calls.push("listen"); }, addListener() { calls.push("listen"); } }; },
    document: { documentElement: { classList } },
  };
  w.self = w;
  w.top = top ? w : { other: true };
  return { w, asked, calls, classes };
}
const cases: [string, boolean, boolean][] = [["top-dark", true, true], ["framed-dark", false, true], ["top-light", true, false]];
"""


def test_dark_side(tmp_path, ts):
    """S-1026#12: darkSide true top-level + matching, false framed, false not matching; it asks only
    '(prefers-color-scheme: dark)'."""
    got = ts(tmp_path, _WIN + r"""
out(cases.map(([n, top, m]) => { const f = fakeWin(top, m); const r = R.darkSide(f.w); return [n, r, f.asked]; }));
""")
    res = {n: (r, asked) for n, r, asked in got}
    assert res["top-dark"][0] is True
    assert res["framed-dark"][0] is False   # a missing self/top check answers true here
    assert res["top-light"][0] is False
    assert DARK_QUERY in res["top-dark"][1]
    for n, (_, asked) in res.items():
        assert all(q == DARK_QUERY for q in asked), (n, asked)


def test_mark_side(tmp_path, ts):
    """S-1026#13: markSide adds exactly 'dark' to the top-level-dark window's root, nothing to the others'."""
    got = ts(tmp_path, _WIN + r"""
out(cases.map(([n, top, m]) => { const f = fakeWin(top, m); R.markSide(f.w); return [n, [...f.classes].sort(), f.calls]; }));
""")
    res = {n: (cls, calls) for n, cls, calls in got}
    assert res["top-dark"][0] == ["dark"]
    assert all(c.startswith("add:") for c in res["top-dark"][1] if c != "listen")
    for n in ("framed-dark", "top-light"):
        assert res[n][0] == [], n
        assert [c for c in res[n][1] if c != "listen"] == [], n


def test_el_slice(tmp_path, ts):
    """S-1026#14: el('span', {slice: 3}) dataset.slice '3', every SLICE_PROPERTIES member (at least one)
    'var(--slice-4)'; null gives 'none' and 'var(--slice-none)'; 0 gives '0' and 'var(--slice-1)'."""
    got = ts(tmp_path, r"""
const mk = (s: any) => { const e: any = R.el("span", { slice: s }); return [e.tagName, e.dataset, e.style.props]; };
out({ props: R.SLICE_PROPERTIES, three: mk(3), none: mk(null), zero: mk(0) });
""", dom=True)
    props = got["props"]
    assert isinstance(props, list) and len(props) >= 1
    for key, data, value in (("three", "3", "var(--slice-4)"), ("none", "none", "var(--slice-none)"),
                             ("zero", "0", "var(--slice-1)")):
        tag, dataset, style = got[key]
        assert tag == "span"
        assert dataset.get("slice") == data, (key, dataset)
        for p in props:
            assert style.get(p) == value, (key, p, style)


def test_el_text_children_and_mount(tmp_path, ts):
    """S-1026#15: el('div', {cls: 'x'}, '<b>x</b>', null, el('em', {})) has className x and two children,
    a text node of those characters and the em; mount(it, 'y') leaves one text node."""
    got = ts(tmp_path, r"""
const em: any = R.el("em", {});
const d: any = R.el("div", { cls: "x" }, "<b>x</b>", null, em);
const before = d.childNodes.map((c: any) => isText(c) ? ["text", c.data] : ["el", c.tagName, c === em]);
R.mount(d, "y");
const after = d.childNodes.map((c: any) => isText(c) ? ["text", c.data] : ["el", c.tagName]);
out({ tag: d.tagName, cls: d.className, before, after });
""", dom=True)
    assert got["tag"] == "div"
    assert got["cls"] == "x"
    assert got["before"] == [["text", "<b>x</b>"], ["el", "em", True]]
    assert got["after"] == [["text", "y"]]


def test_el_click_listener(tmp_path, ts):
    """S-1026#16: el('button', {onClick: h}) registers one click listener, which calls h."""
    got = ts(tmp_path, r"""
let n = 0;
const b: any = R.el("button", { onClick: () => { n += 1; } });
const clicks = b.listeners.filter(([t]: any) => t === "click");
const before = n;
for (const [, f] of clicks) f({ type: "click", target: b, currentTarget: b, preventDefault() {} });
out({ count: clicks.length, before, after: n });
""", dom=True)
    assert got["count"] == 1
    assert got["before"] == 0
    assert got["after"] == 1
