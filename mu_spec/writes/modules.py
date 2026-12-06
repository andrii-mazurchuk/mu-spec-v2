"""declare_module: a manifest turn replacing one module's implemented entries (S-642).

Checked in the running unit's order (service.declare_module, then storage.set_module): each claimed
identifier must parse, sit at spec or test and be a live entry, which is read from the graph engine,
and one module claims one kind only. Declaring nothing removes the module. The manifest is stored in
the running unit's form and the change line keeps what the module claimed before.
"""

from __future__ import annotations

import datetime
from collections.abc import Mapping

from mu_spec.codec import ProjectRecord
from mu_spec.refusals import CheckContext, refuse
from mu_spec.registry import Runtime
from mu_spec.rules.graph import live_ids, view_of
from mu_spec.writer import Built, IdAllocator, WriteCall
from mu_spec.writes import (
    _LAYER_NAMES,
    _id_text,
    _manifest_doc,
    _parse_id,
    _ProjectHandler,
)

_IMPLEMENTED = ("S", "T")


def _path(args: Mapping[str, object]) -> str:
    return str(args.get("path")).strip()


def _claimed(state: ProjectRecord, args: Mapping[str, object]) -> list[str]:
    """The canonical identifiers claimed, each checked as storage.set_module checks it, in order."""
    live = {layer: set(live_ids(view_of(state), layer)) for layer in _IMPLEMENTED}
    out: list[str] = []
    for raw in args.get("implements") or []:  # type: ignore[attr-defined]
        try:
            ident = _parse_id(str(raw))
        except ValueError as exc:
            # the parse's own message, which the running unit answers unchanged
            text = str(raw)
            if str(exc).startswith("malformed"):
                refuse("ID_MALFORMED", text=text)
            if str(exc).startswith("unknown"):
                refuse("ID_UNKNOWN_LAYER", letter=text.strip()[0])
            refuse("ID_NUMBER_ZERO", n=int(text.strip()[2:]))
        name = _id_text(ident)
        if ident[0] not in _IMPLEMENTED:
            refuse("MODULE_LAYER_BAD", id=name, layer_name=_LAYER_NAMES[ident[0]])
        if name not in live[ident[0]]:
            refuse("ENTRY_ABSENT", id=name)
        if name not in out:
            out.append(name)
    return out


class DeclareModuleHandler(_ProjectHandler):
    def __init__(self, runtime: Runtime) -> None:
        super().__init__(runtime)
        self.check_order = (
            self._step("path", self._check_path),
            self._step("implements", self._check_implements),
            self._step("project", self._known),
            self._step("identifiers", lambda ctx: _claimed(ctx.state, ctx.args)),  # type: ignore[arg-type]
            self._step("one_kind", self._check_one_kind),
        )

    @staticmethod
    def _check_path(ctx: CheckContext) -> None:
        path = ctx.args.get("path")
        if not isinstance(path, str) or not path.strip():
            refuse("MODULE_PATH_REQUIRED")

    @staticmethod
    def _check_implements(ctx: CheckContext) -> None:
        implements = ctx.args.get("implements")
        if implements is not None and not isinstance(implements, (list, tuple)):
            refuse("MODULE_IMPLEMENTS_BAD")

    @staticmethod
    def _check_one_kind(ctx: CheckContext) -> None:
        claimed = _claimed(ctx.state, ctx.args)  # type: ignore[arg-type]
        if len({name[0] for name in claimed}) > 1:
            refuse("MODULE_MIXED", path=_path(ctx.args))

    def _was(self, state: object | None, args: Mapping[str, object]) -> object:
        if not isinstance(state, ProjectRecord):
            return None
        path = str(args.get("path") or "").strip()
        modules = _manifest_doc(state.doc)["modules"]
        return {"path": path, "implements": list(modules.get(path, []))}

    def build(self, state: ProjectRecord, call: WriteCall, doc: dict, ids: IdAllocator,
              at: datetime.datetime) -> Built:
        path = _path(call.args)
        claimed = _claimed(state, call.args)
        modules = dict(_manifest_doc(doc)["modules"])
        if claimed:
            modules[path] = claimed
        else:
            modules.pop(path, None)
        stored = _manifest_doc(doc, modules=modules)
        doc.clear()
        doc.update(stored)
        body = {"project": state.name, "path": path, "implements": list(stored["modules"].get(path, []))}
        return Built(body, 200)
