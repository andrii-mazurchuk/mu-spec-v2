"""The slicing proposal part's one SlicingFacts over a committed record (S-664).

StoreSlicingFacts answers the read-only questions ratify and reject are judged by (S-647): the
proposal state as stored, every stored entry id in its canonical spelling, the slice-structure
findings of the existing slicing with the proposed slices laid over it, and the behaviour held
unassigned and filed into each slice, as their stored files list them. It reads only the record it
is given and writes nothing; what each action leaves stored is the handlers'. Which slice an entry
belongs to comes from the slicing record, never from the file it sits in.

bind_slicing is called once, by mu_spec.main; nothing else builds a StoreSlicingFacts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from mu_spec.codec import PROPOSAL_NAME, ProjectRecord
from mu_spec.rules.graph import GraphView, view_of
from mu_spec.rules.graph import slice_findings as _graph_findings
from mu_spec.writes.actions import SlicingFacts, canonical_id

# the running unit's storage layout for the behaviour layer
BEHAVIOUR_DIR = "behaviour"
HELD_FILE = "behaviour/_unassigned.jsonl"  # behaviour written with no slice named
SLICE_FILE = "behaviour/{name}.jsonl"  # behaviour written into slice {name}
# what an absent or unparsable proposal state reads as: status 'none', no proposal waiting
EMPTY_STATE: Mapping[str, object] = {}
# the engine's slice-structure kinds, in report order
FINDING_KINDS = ("dependency_cycle", "overlapping_membership")


def _docs(state: ProjectRecord, relpath: str) -> tuple[Mapping, ...]:
    """The docs of a held line file's lines in stored order; () when the file is not held."""
    stored = state.files.get(relpath)
    if stored is None:
        return ()
    return tuple(line.doc for line in stored.lines if isinstance(line.doc, Mapping))


class StoreSlicingFacts:
    """S-647's SlicingFacts over committed state; holds nothing between calls."""

    def proposal_state(self, state: ProjectRecord) -> Mapping:
        stored = state.files.get(PROPOSAL_NAME)
        if stored is not None and isinstance(stored.doc, Mapping):
            return stored.doc
        return EMPTY_STATE

    def entry_ids(self, state: ProjectRecord) -> frozenset[str]:
        ids = (canonical_id(entry.get("id")) for entry in view_of(state).entries)
        return frozenset(i for i in ids if i is not None)

    def slice_findings(self, state: ProjectRecord,
                       slices: Mapping[str, Sequence[str]]) -> tuple[tuple[str, str, str], ...]:
        view = view_of(state)
        laid = dict(view.slices)
        for name, members in slices.items():
            laid[name] = tuple(members)
        rows = _graph_findings(GraphView(view.entries, laid, view.modules))
        return tuple((str(row["kind"]), str(row["slice"]), str(row["detail"])) for row in rows)

    def held_behaviour(self, state: ProjectRecord) -> tuple[Mapping, ...]:
        return _docs(state, HELD_FILE)

    def slice_behaviour(self, state: ProjectRecord, name: str) -> tuple[Mapping, ...]:
        return _docs(state, SLICE_FILE.format(name=name))


def bind_slicing(runtime: object) -> StoreSlicingFacts:
    """The unit's one StoreSlicingFacts; called once, by the unit's start."""
    facts = StoreSlicingFacts()
    _checked: SlicingFacts = facts  # the protocol ratify and reject are judged through
    return facts
