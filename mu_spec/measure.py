"""Measurement: read-only functions over committed ProjectRecord values, never reached by admission.

Every measure function is pure: it takes one or more ProjectRecord values (from Store.read, via its
caller) and plain call arguments, and returns plain data (slicing scores, insights, counts, audit
yields and the like). It never receives a Store, a ProjectWriter, a Registry or a GitHubClient, never
calls with_key, write_record or append_log, and never raises Refused.

The dependency points one way: only the read handlers under mu_spec.reads import this module, and no
module that admits or refuses a write or a ratification reaches it through any chain of imports, so
two projects differing only in a measured value get the same admission or refusal. The source sweep
holds both from the AST; this module imports none of mu_spec.writer, mu_spec.registry, mu_spec.store.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from mu_spec.codec import ProjectRecord

# every module that admits or refuses a write or a ratification; '.*' is every module under that package
ADMISSION_MODULES: tuple[str, ...] = (
    "mu_spec.refusals", "mu_spec.keys", "mu_spec.writer", "mu_spec.registry", "mu_spec.rules.*", "mu_spec.writes.*",
)

# the only modules that import mu_spec.measure directly
MEASURE_IMPORTERS: tuple[str, ...] = ("mu_spec.reads.*",)


class MeasureFn(Protocol):
    """The shape every measure function follows."""

    def __call__(self, record: ProjectRecord, /, **inputs: object) -> Mapping[str, object]: ...
