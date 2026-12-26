"""The whole manifest each save writes, as the running unit's save writes it (S-800).

Every manifest save of the running unit loads the manifest into its model (storage.Manifest.from_json)
and writes it whole again (Manifest.to_json), so its rules apply at every save, to slices and modules
the save never touched. canonical_manifest is that load then that write, on a decoded document: ids
padded, members and implements as sets, repo, labels, pickup and delegation normalised. The default
slice type, the default allocation and the identifier parse are copied from the running unit at
5556b7f. Nothing here imports mu_spec; the writer alone calls it, at a save.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType

MANIFEST_KEYS: tuple[str, ...] = (
    "project", "slices", "allocation", "modules", "repo", "labels", "pickup", "delegation")
MANIFEST_DEFAULTS: Mapping[str, object] = MappingProxyType(
    {"repo": None, "labels": [], "pickup": [], "delegation": None})
ID_PAD: int = 2

# the running unit's storage.SLICE, written for a slice that lacks its type
_SLICE_TYPE = "slice"
# the running unit's identifiers: ALL_LAYERS, and _PATTERN over SEPARATOR and LEGACY_SEPARATOR
_LAYERS = ("I", "B", "A", "S", "T")
_ID = re.compile(r"^([A-Z])[\-·]([0-9]+)$")


class ManifestUnloadable(ValueError):
    """Raised where the running unit's load of the manifest fails."""

    def __init__(self, field: str, value: object) -> None:
        super().__init__(f"manifest {field} does not load: {value!r}")
        self.field = field
        self.value = value


def _thaw(value: object) -> object:
    if isinstance(value, Mapping):
        return {k: _thaw(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_thaw(v) for v in value]
    return value


def _id(text: object, field: str) -> str:
    # identifiers.parse: stripped text, a known layer, a number from 1
    match = _ID.match(text.strip() if isinstance(text, str) else "")
    if match is None or match.group(1) not in _LAYERS or int(match.group(2)) < 1:
        raise ManifestUnloadable(field, text)
    return f"{match.group(1)}-{int(match.group(2)):0{ID_PAD}d}"


def canonical_id(text: str) -> str:
    return _id(text, "slices")


def _id_set(ids: object, field: str) -> list[str]:
    # from_json builds a set of parsed ids; to_json writes them sorted as text
    if not isinstance(ids, (list, tuple)):
        raise ManifestUnloadable(field, ids)
    return sorted({_id(i, field) for i in ids})


def _named(value: object, field: str) -> Mapping:
    # from_json reads raw.get(field, {}).items()
    if not isinstance(value, Mapping):
        raise ManifestUnloadable(field, value)
    return value


def _label_list(value: object, field: str) -> list:
    # from_json keeps tuple(raw.get(field) or ())
    if not value:
        return []
    if isinstance(value, Mapping):
        return list(value)
    if isinstance(value, (str, list, tuple)):
        return [_thaw(v) for v in value]
    raise ManifestUnloadable(field, value)


def canonical_manifest(doc: Mapping[str, object]) -> dict:
    slices = {}
    stored_slices = _named(doc.get("slices", {}), "slices")
    for name in sorted(stored_slices):
        body = _named(stored_slices[name], "slices")
        slices[name] = {"members": _id_set(body.get("members", []), "slices"),
                        "type": _thaw(body.get("type", _SLICE_TYPE))}
    stored_modules = _named(doc.get("modules", {}), "modules")
    modules = {path: _id_set(stored_modules[path], "modules") for path in sorted(stored_modules)}
    delegation = doc.get("delegation")
    return {
        "project": _thaw(doc.get("project")),
        "slices": slices,
        "allocation": _thaw(doc.get("allocation", {})),
        "modules": modules,
        "repo": _thaw(doc.get("repo")) or None,
        "labels": _label_list(doc.get("labels"), "labels"),
        "pickup": _label_list(doc.get("pickup"), "pickup"),
        "delegation": _thaw(delegation) if isinstance(delegation, Mapping) else None,
    }
