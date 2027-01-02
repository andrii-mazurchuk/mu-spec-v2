"""S-1127's CALL_KEYS differentially: each key's attempt, on the running and the rebuilt unit.

Neither unit is imported by this process. The attempts and the table are read by path from
tests/acceptance/refusal_attempts.py and refusal_table.py; the run is the merged harness's `recorded`
fixture (tests/acceptance/test_refusal_catalogue.py): the acceptance project chosen on the running unit,
then every attempt run on the running unit, then the same list on the rebuilt unit, each over its own
restored copy, a GET tool's further arguments in the query string. `judge` is S-1127's meeting rule: every
answer the same status on both units, the final body byte for byte and every earlier one once the time of a
call is set equal, and the final answer with the key's status and the running unit's message meeting the
template with the attempt's fixed fields.
"""

import json

import pytest

from tests.acceptance.test_refusal_catalogue import recorded  # noqa: F401 -- the merged harness's fixture


def _cat():
    import tests.acceptance.test_refusal_catalogue as cat

    return cat


def _call_keys() -> list[str]:
    return list(_cat().CALL_KEYS)


@pytest.mark.parametrize("key", _call_keys())
def test_call_key_meets_on_both_units(recorded, key):  # noqa: F811
    """S-1127#4: the attempt Coverage gives for this CALL_KEYS member meets it on both units, status and answer
    bytes agreeing, each key its own case."""
    cat = _cat()
    run, reb = recorded["running"][(key, None)], recorded["rebuilt"][(key, None)]
    cat.judge(key, None, run, reb, recorded["windows"]["running"], recorded["windows"]["rebuilt"])


def test_call_attempt_shapes():
    """S-1127#4: METHOD_NOT_ALLOWED is attempted by POST /health and REQUEST_PROJECT_REQUIRED by type 'feature'
    with no project; every CALL_KEYS member has its own attempt."""
    cat = _cat()
    attempts = cat.ATTEMPTS_DATA.ATTEMPTS
    assert set(attempts) == set(cat.CALL_KEYS)
    steps = attempts["METHOD_NOT_ALLOWED"]["steps"]
    assert steps[-1][0] == "http" and steps[-1][1]["method"] == "POST" and steps[-1][1]["path"] == "/health", steps
    last = attempts["REQUEST_PROJECT_REQUIRED"]["steps"][-1]
    assert last[0].lstrip("!") == "post_request" and last[1].get("type") == "feature", last
    assert "project" not in last[1], last
    assert cat.CALL_TABLE["METHOD_NOT_ALLOWED"][0] == 405


def _doc(raw: bytes):
    try:
        return json.loads(raw)
    except ValueError:
        return None


def test_ship_dead_end_sends_nothing_and_keeps_dry_run_id(recorded):  # noqa: F811
    """S-1127#5: the SHIP_DEAD_END attempt sends no request to either GitHub stand-in during its press, and its
    behaviour entry's created identifier is the one the dry run reported, the one the refusal cites."""
    cat = _cat()
    for label in ("running", "rebuilt"):
        rec = recorded[label][("SHIP_DEAD_END", None)]
        assert rec["error"] is None, f"{label}: {rec['error']}"
        assert rec["after_clear"] == [], f"{label}: the press sent {rec['after_clear']!r} to GitHub"
        amendments = [(s, _doc(raw)) for _, name, s, raw in rec["answers"] if name == "submit_amendment"]
        # the dry runs come first, one per listed request until one is admitted; the next amendment is the
        # behaviour entry itself, superseding the identifier that dry run reported
        i = next((i for i, (s, d) in enumerate(amendments) if isinstance(d, dict) and d.get("admitted") is True
                  and len(d.get("created") or []) == 1), None)
        assert i is not None and i + 1 < len(amendments), f"{label}: no admitted dry run: {amendments!r}"
        x = amendments[i][1]["created"][0]
        assert x.startswith("B-"), x
        s, real = amendments[i + 1]
        assert 200 <= s < 300 and isinstance(real, dict) and list(real.get("created") or []) == [x], (label, x, real)
        assert rec["env"].get("X") == x, (label, rec["env"].get("X"), x)
        msg = cat.message(rec["answers"][-1][3])
        assert msg is not None and f" cites {x} (in {rec['env']['S_new']})" in msg, (label, msg)


def _quoted_cases() -> list[tuple[str, str]]:
    return list(_cat().ATTEMPTS_DATA.QUOTED)


def test_quoted_cases_cover_every_quoted_field():
    """S-1127#9: every field a CALL_KEYS template renders quoted or as a repr, when its attempt fixes it, has a
    variant run with a value holding a single quote, a double quote, a backslash and a newline."""
    cat = _cat()
    q = cat.ATTEMPTS_DATA.Q
    assert all(c in q for c in ("'", '"', "\\", "\n")), repr(q)
    attempts, quoted = cat.ATTEMPTS_DATA.ATTEMPTS, cat.ATTEMPTS_DATA.QUOTED
    needed = {(k, f) for k in cat.CALL_KEYS for f in cat.quoted_fields(cat.CALL_TABLE[k][1])
              if f in attempts[k]["fixed"]}
    assert set(quoted) == needed, (needed - set(quoted), set(quoted) - needed)
    for (k, f), a in quoted.items():
        value = a["fixed"][f]
        assert value in (q, [q]) or q in str(value), ((k, f), value)


@pytest.mark.parametrize("case", _quoted_cases(), ids=lambda c: f"{c[0]}-{c[1]}")
def test_quoted_value_bytes_agree(recorded, case):  # noqa: F811
    """S-1127#9: with the quoted value, the attempt still meets its key and both units' bytes agree."""
    cat = _cat()
    key, field = case
    run, reb = recorded["running"][(key, field)], recorded["rebuilt"][(key, field)]
    cat.judge(key, field, run, reb, recorded["windows"]["running"], recorded["windows"]["rebuilt"])
    assert run["answers"][-1][3] == reb["answers"][-1][3], case
