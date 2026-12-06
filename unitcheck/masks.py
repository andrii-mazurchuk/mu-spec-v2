"""The one mask the events, recording-failure and independence checks apply, the varying-path walk of
the two-run declaration check, and the content key the recording-failure check's drop count compares.

mask is the Ship check's mask plus every other time field the unit stamps: every answer, event read,
log line and state file those checks compare is compared as mask(bytes) on both sides. varying and
declared serve the two-run declaration check only: a path in varying(first, second) for which
declared is False is an undeclared varying field. content_key masks what mask masks, time fields and
run ids wherever they appear, so one record made in two unit runs has one key in both.
"""

import json
import re
from collections.abc import Mapping

from mu_spec.contract import TIME_FIELDS as S322_TIME_FIELDS
from shipcheck.judge import RUN_ID, RUN_ID_MARK, TIME_MARK
from shipcheck.judge import TIME_FIELDS as S305_TIME_FIELDS
from shipcheck.judge import mask as ship_mask

# Every time the running unit stamps on a request, an issue, a delegation grant or a Ship record is
# stored and answered under 'at', which S-589's fields already hold, so nothing is added here. A
# stamped key left out fails the two-run declaration check rather than passing.
STAMPED_FIELDS: tuple[str, ...] = ()
MASK_FIELDS: tuple[str, ...] = S305_TIME_FIELDS + S322_TIME_FIELDS + STAMPED_FIELDS
EXTRA_FIELDS: tuple[str, ...] = tuple(f for f in MASK_FIELDS if f not in S305_TIME_FIELDS)
RUN_ID_KEY = "run_id"

_SCALAR = rb'(?:"(?:[^"\\]|\\.)*"|-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?|null)'
_EXTRA_VALUE = re.compile(rb'("(?:' + b"|".join(re.escape(f.encode("utf-8")) for f in EXTRA_FIELDS)
                          + rb')"\s*:\s*)' + _SCALAR)
_TIME_BYTES = b'"' + TIME_MARK.encode("utf-8") + b'"'


def mask(data: bytes) -> bytes:
    """S-589's mask, then each scalar value of an EXTRA_FIELDS key, at any depth, as TIME_MARK."""
    return _EXTRA_VALUE.sub(lambda m: m.group(1) + _TIME_BYTES, ship_mask(data))


def varying(a: object, b: object) -> list[tuple]:
    """Every path where two decoded JSON values differ, object keys in key order (a's, then b's)."""
    out: list[tuple] = []
    _walk((), a, b, out)
    return out


def _walk(path: tuple, a: object, b: object, out: list[tuple]) -> None:
    if isinstance(a, dict) and isinstance(b, dict):
        for key in list(a) + [k for k in b if k not in a]:
            if key not in a or key not in b:
                out.append(path + (key,))
            else:
                _walk(path + (key,), a[key], b[key], out)
    elif isinstance(a, list) and isinstance(b, list):
        shorter = min(len(a), len(b))
        for i in range(shorter):
            _walk(path + (i,), a[i], b[i], out)
        if len(a) != len(b):
            out.append(path + (shorter,))
    elif a != b:
        out.append(path)


def _is_run_id(value: object) -> bool:
    return isinstance(value, str) and RUN_ID.fullmatch(value) is not None


def declared(path: tuple, a: object, b: object) -> bool:
    """True iff the path's last str element is a MASK_FIELDS key or RUN_ID_KEY, or a and b are run ids."""
    last = next((p for p in reversed(path) if isinstance(p, str)), None)
    if last is not None and (last in MASK_FIELDS or last == RUN_ID_KEY):
        return True
    return _is_run_id(a) and _is_run_id(b)


def _masked(value: object) -> object:
    if isinstance(value, Mapping):
        out: dict = {}
        for key, item in value.items():
            if key in MASK_FIELDS:
                out[key] = TIME_MARK
            elif key == RUN_ID_KEY:
                out[key] = RUN_ID_MARK
            else:
                out[key] = _masked(item)
        return out
    if isinstance(value, (list, tuple)):
        return [_masked(item) for item in value]
    if _is_run_id(value):
        return RUN_ID_MARK
    return value


def content_key(doc: Mapping) -> bytes:
    """doc less its top-level 'seq', time fields and run ids masked at any depth, as compact UTF-8 JSON."""
    body = _masked({k: v for k, v in doc.items() if k != "seq"})
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
