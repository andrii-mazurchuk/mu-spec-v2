"""S-106 (S-1026): shared helpers. render.ts is judged through bun: each probe is a small TypeScript
script written into tmp_path that imports dashboard/src/render.ts by file URL inside the script, so a
missing or broken module fails each test on its own."""

import json
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
RENDER = ROOT / "dashboard" / "src" / "render.ts"
NET = ROOT / "dashboard" / "src" / "net.ts"
BUN_TIMEOUT_S = 120

# A fake document: elements record children, dataset, style properties and listeners; text nodes are
# marked. Installed as globalThis.document (and Node) before render.ts is imported.
FAKE_DOM = r"""
class FakeNode {}
class FakeText extends FakeNode {
  nodeType = 3; data: string;
  constructor(d: string) { super(); this.data = d; }
  get textContent() { return this.data; }
  get nodeValue() { return this.data; }
}
class FakeStyle {
  props: Record<string, string> = {};
  setProperty(p: string, v: string) { this.props[p] = v; }
  getPropertyValue(p: string) { return this.props[p] ?? ""; }
}
class FakeEl extends FakeNode {
  nodeType = 1; tagName: string; dataset: Record<string, string> = {}; style = new FakeStyle();
  childNodes: any[] = []; listeners: [string, any][] = []; className = "";
  constructor(t: string) { super(); this.tagName = t; }
  append(...c: any[]) { for (const x of c) this.childNodes.push(typeof x === "string" ? new FakeText(x) : x); }
  appendChild(c: any) { this.childNodes.push(c); return c; }
  replaceChildren(...c: any[]) { this.childNodes = []; this.append(...c); }
  addEventListener(t: string, f: any) { this.listeners.push([t, f]); }
  get children() { return this.childNodes.filter((x) => x instanceof FakeEl); }
  get firstChild() { return this.childNodes[0] ?? null; }
}
const fakeDocument: any = {
  createElement(t: string) { return new FakeEl(t); },
  createTextNode(s: string) { return new FakeText(s); },
};
(globalThis as any).Node = FakeNode;
(globalThis as any).HTMLElement = FakeEl;
(globalThis as any).Element = FakeEl;
(globalThis as any).Text = FakeText;
(globalThis as any).document = fakeDocument;
function isText(x: any) { return x instanceof FakeText; }
"""


def _url(path: Path) -> str:
    return path.resolve().as_uri()


def run_ts(tmp_path: Path, body: str, data: object = None, dom: bool = False) -> object:
    """Run body in a bun script with R (render.ts) and DATA bound; it must call out(x) once."""
    script = tmp_path / "probe_s106.ts"
    script.write_text(
        (FAKE_DOM if dom else "")
        + "const R: any = await import(" + json.dumps(_url(RENDER)) + ");\n"
        + "const DATA: any = " + json.dumps(data) + ";\n"
        + "function out(x: unknown) { console.log('@@' + JSON.stringify(x)); }\n"
        + body + "\n",
        encoding="utf-8",
    )
    r = subprocess.run(["bun", "run", str(script)], cwd=str(ROOT), capture_output=True,
                       text=True, encoding="utf-8", timeout=BUN_TIMEOUT_S)
    assert r.returncode == 0, f"bun exited {r.returncode}:\n{r.stdout}\n{r.stderr}"
    lines = [ln for ln in r.stdout.splitlines() if ln.startswith("@@")]
    assert len(lines) == 1, r.stdout
    return json.loads(lines[0][2:])


_CONSTS_BODY = r"""
const N: any = await import(DATA.net);
out({
  TAGS: R.TAGS, PALETTE: R.PALETTE, FALLBACK_PREFIX: R.FALLBACK_PREFIX,
  fallbacks: Object.fromEntries(R.PALETTE.map((t: string) => [t, R.fallbackName(t)])),
  colours: Object.fromEntries(R.PALETTE.map((t: string) => [t, R.colour(t)])),
  SLICE_VARS: R.SLICE_VARS, NO_SLICE_VAR: R.NO_SLICE_VAR,
  sliceColours: { "0": R.sliceColour(0), "3": R.sliceColour(3), "null": R.sliceColour(null) },
  SLICE_DATA: R.SLICE_DATA, SLICE_PROPERTIES: R.SLICE_PROPERTIES, SIDES: R.SIDES,
  DARK_MARK: R.DARK_MARK, SIDE_CONDITION: R.SIDE_CONDITION,
  PALETTE_BEGIN: R.PALETTE_BEGIN, PALETTE_END: R.PALETTE_END, PALETTE_DECLARATIONS: R.PALETTE_DECLARATIONS,
  MARKUP_SINKS: R.MARKUP_SINKS, ADDRESS_SINKS: R.ADDRESS_SINKS, ADDRESS_MODULE: R.ADDRESS_MODULE,
  COLOUR_LITERAL: R.COLOUR_LITERAL.source, COLOUR_VAR: R.COLOUR_VAR.source,
  SWEPT_DECLARATIONS: R.SWEPT_DECLARATIONS, IDENT_CHARS: R.IDENT_CHARS.source,
  NETWORK_SINKS: N.NETWORK_SINKS,
});
"""


@pytest.fixture
def ts():
    """run_ts, for the test files (which do not import conftest by name)."""
    return run_ts


@pytest.fixture(scope="session")
def consts(tmp_path_factory):
    """render.ts's exported constants (regexes as their source), and net.ts's NETWORK_SINKS (S-1000)."""
    d = tmp_path_factory.mktemp("s106consts")
    return run_ts(d, _CONSTS_BODY, {"net": _url(NET)})
