"""Reason-form answering: the one answer of a refusal the catalogue marks R, wherever it is raised.

A reason-form refusal answers with its extra fields in their order, the full message text in the
'reason' slot where extra holds one, and no 'error' key; an extra with no 'reason' is answered as it
is. Every other refusal answers in the plain form. The R list is the catalogue's REASON_KEYS, never
listed here a second time. This module imports only mu_spec.refusals, so the write handlers reach it
without importing the Ship part.
"""

from __future__ import annotations

from mu_spec.refusals import REASON_KEYS, Refused, refusal_body

REASON_FORM = REASON_KEYS  # the catalogue's own list, the same object


def reason_body(r: Refused) -> dict:
    """r.extra in its order, its 'reason' value replaced by r.message; r.extra itself unchanged."""
    return {key: (r.message if key == "reason" else value) for key, value in r.extra.items()}


def answer_body(r: Refused) -> dict:
    """reason_body(r) for a REASON_FORM refusal, refusal_body(r) for every other."""
    if r.refusal.name in REASON_FORM:
        return reason_body(r)
    return refusal_body(r)
