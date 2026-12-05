"""The two docs tools, list_docs and get_doc, answering from the install alone (S-639).

The running unit serves the Markdown documents its install ships from outside its package; the
rebuilt unit ships the same six files byte for byte under DOCS_DIR inside its own package and reads
them only through the runtime's InstallAssets, in the declared DOC_PAGES order, which is the running
unit's order (it sorts its pages by name). Nothing here reads the store, the clock, the environment
or the working directory, so the same call answers the same for every project. Kept outside
mu_spec.reads because these handlers read the install, not the store.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from urllib.parse import unquote

from mu_spec.refusals import Refused, refusal_body, refuse
from mu_spec.registry import Runtime
from mu_spec.writer import Outcome

DOCS_DIR = "docs_pages"  # the shipped docs pages' folder, relative to the mu_spec package directory
# (name as list_docs gives it, the page's path relative to the running unit's install root); each name
# is its file's name lowercased without the extension, sorted by name as the running unit's index is
DOC_PAGES: tuple[tuple[str, str], ...] = (
    ("claude", "CLAUDE.md"),
    ("context", "CONTEXT.md"),
    ("design", "docs/DESIGN.md"),
    ("readme", "README.md"),
    ("tickets", "docs/TICKETS.md"),
    ("unit_contract", "UNIT_CONTRACT.md"),
)
DOC_ORDER: tuple[str, ...] = tuple(name for name, _ in DOC_PAGES)  # a declared list, never a directory listing
DOC_TYPE = "text/markdown; charset=utf-8"  # the Content-Type of get_doc's 200 answer, as the running unit sends it
DOC_TOOLS: Mapping[str, str] = MappingProxyType({"list_docs": "list_docs", "get_doc": "get_doc"})
DOCS_ATTRIBUTES_LINE = "mu_spec/docs_pages/** binary"  # the one line this entry adds to .gitattributes

# the running unit's server.UNIT_NAME and docs.MAX_SUMMARY_CHARS
_UNIT_NAME = "mu-spec"
_MAX_SUMMARY_CHARS = 240
_RELPATHS: Mapping[str, str] = MappingProxyType(dict(DOC_PAGES))


def page_path(relpath: str) -> str:
    """The path InstallAssets.read takes for the page at relpath."""
    return DOCS_DIR + "/" + relpath


def _text(runtime: Runtime, name: str) -> str | None:
    """The page's text as the running unit reads it (Path.read_text, UTF-8, universal newlines), or
    None when the install lacks its file."""
    data = runtime.assets.read(page_path(_RELPATHS[name]))
    if data is None:
        return None
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def _title_and_summary(text: str) -> tuple[str | None, str | None]:
    """The running unit's docs._title_and_summary: the first '# Heading' is the title, the first
    ordinary paragraph after it is the summary."""
    title: str | None = None
    summary_lines: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if title is None:
            if stripped.startswith("#"):
                title = stripped.lstrip("#").strip() or None
            continue
        if not stripped:
            if summary_lines:
                break
            continue
        if stripped.startswith(("#", "|", "```", "---", ">")):
            if summary_lines:
                break
            continue
        summary_lines.append(stripped)

    summary = " ".join(summary_lines) or None
    if summary and len(summary) > _MAX_SUMMARY_CHARS:
        summary = summary[: _MAX_SUMMARY_CHARS - 1].rstrip() + "…"
    return title, summary


def list_docs(runtime: Runtime, args: Mapping[str, object]) -> Outcome:
    index: list[dict[str, object]] = []
    for name in DOC_ORDER:
        text = _text(runtime, name)
        if text is None:
            continue
        title, summary = _title_and_summary(text)
        index.append({"name": name, "title": title or name, "summary": summary,
                      "bytes": len(text.encode("utf-8"))})
    return Outcome(200, {"unit": _UNIT_NAME, "docs": index})


def get_doc(runtime: Runtime, args: Mapping[str, object]) -> Outcome:
    # the running unit percent-decodes the name, looks it up lowercased and names it in its refusal
    # as received
    name = args.get("name")
    text = None
    if isinstance(name, str):
        key = unquote(name).lower()
        if key in _RELPATHS:
            text = _text(runtime, key)
    if text is None:
        try:
            refuse("NO_DOCUMENT", name=name)
        except Refused as r:
            return Outcome(r.status, refusal_body(r))
    return Outcome(200, {}, raw=text.encode("utf-8"), content_type=DOC_TYPE)
