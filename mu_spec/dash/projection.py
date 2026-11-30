"""The published projection shapes, the project list and Published, the holder of both (S-419).

The projector serialises every stored text into an item's data or a part's fields as a JSON string;
a read only picks items and joins bytes. Published is built once by the dispatcher, its only
publisher: each publish is one replace of the held reference under the condition's lock, then
notify_all. Reads return the held reference and copy nothing; only the action wait blocks.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from mu_spec.dash.runpart import RUN_NONE

VIEWS = ("spine", "order", "read", "waves", "modules", "queues", "ship")
SHIP_VIEW = "ship"


@dataclass(frozen=True)
class Item:
    keys: frozenset[str]
    data: bytes


@dataclass(frozen=True)
class Part:
    fields: bytes
    items: tuple[Item, ...]


def part_json(part: Part, pick: str | None) -> bytes:
    items = b",".join(i.data for i in part.items if pick is None or pick in i.keys)
    return b'{"fields":' + part.fields + b',"items":[' + items + b"]}"


@dataclass(frozen=True)
class ViewProjection:
    token: str
    head: Part
    rest: Part | None
    picks: frozenset[str]
    selections: Mapping[str, tuple[Part, Part | None]]


@dataclass(frozen=True)
class Projection:
    project: str
    generation: int
    marker: tuple[str, int, str | None]
    views: Mapping[str, ViewProjection]
    run: bytes = RUN_NONE


@dataclass(frozen=True)
class ProjectList:
    names: tuple[str, ...]
    token: str
    data: bytes


def _reached(p: Projection | None, generation: int, counter: tuple[str, int] | None) -> bool:
    if p is None or p.generation < generation:
        return False
    return counter is None or (p.marker[0] == counter[0] and p.marker[1] >= counter[1])


class Published:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._projections: dict[str, Projection] = {}
        self._list: ProjectList | None = None

    def projection(self, project: str) -> Projection | None:
        return self._projections.get(project)

    def project_list(self) -> ProjectList | None:
        return self._list

    def publish(self, p: Projection) -> None:
        with self._cond:
            held = self._projections.get(p.project)
            if held is not None:
                if p.generation < held.generation:
                    raise ValueError(
                        f"projection of {p.project} at generation {p.generation} is older than "
                        f"the held one at {held.generation}")
                if p.marker[0] == held.marker[0] and p.marker[1] < held.marker[1]:
                    raise ValueError(
                        f"projection of {p.project} at counter {p.marker[1]} is older than "
                        f"the held one at {held.marker[1]}")
            self._projections[p.project] = p
            self._cond.notify_all()

    def publish_list(self, l: ProjectList) -> None:
        with self._cond:
            self._list = l
            self._cond.notify_all()

    def wait_until(self, project: str, generation: int, counter: tuple[str, int] | None,
                   deadline: float, monotonic: Callable[[], float]) -> bool:
        with self._cond:
            while True:
                if _reached(self._projections.get(project), generation, counter):
                    return True
                left = deadline - monotonic()
                if left <= 0:
                    return False
                self._cond.wait(left)
