"""Idempotency keys as the running unit keeps them: one line per recorded key in the project's key log (S-775).

The key log is KEY_LOG_NAME (today's idempotency.jsonl) in the project's directory, held by the store
with the project's record as ProjectRecord.keys; the manifest holds no key and nothing here reads or
changes it. Only submit_amendment and raise_issue take a key. The digest, the line's fields and the
last-line-wins lookup are copied from the running unit's service._idempotent and its ProjectStore's
recall and remember. Every function here only reads; the writer alone appends a line.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from mu_spec.codec import ProjectRecord, thaw_value
from mu_spec.refusals import IDEMPOTENCY_WRITE, refuse

KEYED_TOOLS: tuple[str, ...] = tuple(IDEMPOTENCY_WRITE)
DIGEST_DROPPED: tuple[str, ...] = ("idempotency_key", "actor", "full")
# the running unit's ProjectStore.remember writes {"key": key, **{"kind", "digest", "result"}}
KEY_LINE_FIELDS: tuple[str, ...] = ("key", "kind", "digest", "result")
# a replay keeps its route's status, the status of that tool's admitted answer
REPLAY_STATUS: Mapping[str, int] = MappingProxyType({"submit_amendment": 200, "raise_issue": 201})


@dataclass(frozen=True)
class KeyRecord:
    key: str
    kind: str | None
    digest: str
    result: Mapping[str, object]


class CallArgs(dict):
    """A call's merged inputs; .sent is the JSON body as sent, its path parameters not merged in."""

    sent: Mapping[str, object]

    def __init__(self, inputs: Mapping[str, object] = MappingProxyType({}), /, *,
                 sent: Mapping[str, object]) -> None:
        super().__init__(inputs)
        self.sent = sent


def sent_body(args: Mapping[str, object]) -> Mapping[str, object]:
    return args.sent if isinstance(args, CallArgs) else args


def digest(tool: str, args: Mapping[str, object]) -> str:
    kind = IDEMPOTENCY_WRITE[tool]
    # the body as sent: a path parameter is hashed only when the body itself carries it, as on the running
    # unit; thawed so a frozen body serialises as the plain body the running unit hashes
    body = {k: thaw_value(v) for k, v in sent_body(args).items() if k not in DIGEST_DROPPED}
    return hashlib.sha256(json.dumps({"kind": kind, "body": body}, sort_keys=True, default=str)
                          .encode("utf-8")).hexdigest()


def key_line(key: str, tool: str, args: Mapping[str, object], result: Mapping[str, object]) -> dict:
    return dict(zip(KEY_LINE_FIELDS, (key, IDEMPOTENCY_WRITE[tool], digest(tool, args), thaw_value(result))))


def find(state: ProjectRecord, key: str) -> KeyRecord | None:
    if state.keys is None:
        return None
    found: Mapping[str, object] | None = None
    for line in state.keys.lines:
        doc = line.doc
        if doc is None:
            # the running unit's recall parses every kept line and fails on the first it cannot;
            # parsing the stored bytes again raises the same error with the same detail
            json.loads(line.raw)
        if not isinstance(doc, Mapping):
            # recall calls row.get on every parsed line
            raise AttributeError(f"{type(thaw_value(doc)).__name__!r} object has no attribute 'get'")  # noqa: TRY004
        if doc.get("key") == key:
            found = doc
    if found is None:
        return None
    # a line lacking a field holds None there, as recall's seen.get would read it
    return KeyRecord(found.get("key"), found.get("kind"), found.get("digest"), found.get("result"))  # type: ignore[arg-type]


def conflict_write(record: KeyRecord, tool: str) -> str:
    # the running unit words the conflict with the stored line's kind, falling back to the call's own
    return record.kind if record.kind is not None else IDEMPOTENCY_WRITE[tool]


def lookup(state: ProjectRecord, tool: str, key: str, args: Mapping[str, object]) -> KeyRecord | None:
    record = find(state, key)
    if record is None:
        return None
    if record.digest != digest(tool, args):
        refuse("IDEMPOTENCY_CONFLICT", key=key, project=state.name, write=conflict_write(record, tool))
    return record


def replay_body(record: KeyRecord) -> dict:
    if record.result is None:
        # the running unit reads seen["result"]
        raise KeyError("result")
    # {**seen["result"], "replayed": True}: last, or in place where the result already holds it
    return {**thaw_value(record.result), "replayed": True}  # type: ignore[dict-item]
