"""S-1039 items 1 to 14: constants, the record follower over the lifecycle log, the fault modes and
the control stream, each over a fresh child interpreter under install unless it says 'in process'."""

import base64
import errno
import json
import os

import s263_harness as h

ENOSPC = errno.ENOSPC


def _writes_body(chunks: list[bytes], step_after: dict | None = None) -> str:
    """Append chunks to args.log_path through one unbuffered handle, one call each; a step named
    step_after[i] is made right after chunk i."""
    enc = [base64.b64encode(c).decode("ascii") for c in chunks]
    steps = step_after or {}
    return f"""
CHUNKS = [base64.b64decode(x) for x in {enc!r}]
STEPS = {steps!r}
RES = []
f = open(ARGS.log_path, "ab", buffering=0)
for i, chunk in enumerate(CHUNKS):
    try:
        RES.append(["ok", f.write(chunk)])
    except OSError as e:
        RES.append(["err", e.errno])
    if i in STEPS:
        step(STEPS[i])
f.close()
RESULT["res"] = RES
"""


def _file(path: str) -> bytes:
    if not os.path.exists(path):
        return b""
    with open(path, "rb") as f:
        return f.read()


def test_constants():
    """S-1039#1: MUTATION_KIND, TERMINATOR and INJECTED_ERRNO are the contract's literals."""
    from unitcheck import interposer

    assert interposer.MUTATION_KIND == "mutation"
    assert interposer.TERMINATOR == b"\n"
    assert interposer.INJECTED_ERRNO == 424242


def test_every_from_install_fails_each_open(ctrl, log):
    """S-1039#2: under 'every' from install, a held-open writer's open and each open of three
    open/write/close rounds raise DISK_FULL; the log stays absent or empty (this run's privileges,
    whatever they are: the rule does not depend on them)."""
    body = """
ERRS = []
try:
    held = open(ARGS.log_path, "ab", buffering=0)
    ERRS.append(None)
    held.close()
except OSError as e:
    ERRS.append(e.errno)
for n in (1, 2, 3):
    try:
        f = open(ARGS.log_path, "ab", buffering=0)
    except OSError as e:
        ERRS.append(e.errno)
        continue
    ERRS.append(None)
    try:
        f.write(E(n))
    except OSError:
        pass
    f.close()
RESULT["errs"] = ERRS
"""
    res = h.run_child(ctrl, h.document(ctrl.address, log_path=log, mode="every"), body)
    assert res["errs"] == [ENOSPC] * 4
    assert _file(log) == b""


def test_every_set_after_open_fails_each_write(ctrl, log):
    """S-1039#3: a handle opened under 'off', then mode 'every' set: E(1..3) each raise DISK_FULL,
    ordinals 1 to 3 'failed', the file empty."""
    body = """
f = open(ARGS.log_path, "ab", buffering=0)
step("opened")
RES = []
for n in (1, 2, 3):
    try:
        RES.append(["ok", f.write(E(n))])
    except OSError as e:
        RES.append(["err", e.errno])
f.close()
RESULT["res"] = RES
"""

    def on_step(name):
        assert name == "opened"
        ctrl.mode("every")

    res = h.run_child(ctrl, h.document(ctrl.address, log_path=log), body, on_step=on_step)
    assert res["res"] == [["err", ENOSPC]] * 3
    assert ctrl.outcomes() == {1: ["failed"], 2: ["failed"], 3: ["failed"]}
    assert _file(log) == b""


def test_mutation_mode_fails_mutation_records(ctrl, log):
    """S-1039#4: under 'mutation', M(1), E(2), M(3), E(4), M(5), E(6): 1, 3, 5 'failed', 2, 4, 6
    'passed'; the file holds E(2)+E(4)+E(6) (E's note 'mutation' does not make it a mutation)."""
    chunks = [h.M(1), h.E(2), h.M(3), h.E(4), h.M(5), h.E(6)]
    res = h.run_child(ctrl, h.document(ctrl.address, log_path=log, mode="mutation"), _writes_body(chunks))
    assert ctrl.outcomes() == {1: ["failed"], 2: ["passed"], 3: ["failed"], 4: ["passed"], 5: ["failed"], 6: ["passed"]}
    assert [r[0] for r in res["res"]] == ["err", "ok", "err", "ok", "err", "ok"]
    assert all(r[1] == ENOSPC for r in res["res"] if r[0] == "err")
    assert _file(log) == h.E(2) + h.E(4) + h.E(6)


def test_event_mode_fails_event_records(ctrl, log):
    """S-1039#5: under 'event', the same writes: 2, 4, 6 'failed', 1, 3, 5 'passed'; the file holds
    M(1)+M(3)+M(5)."""
    chunks = [h.M(1), h.E(2), h.M(3), h.E(4), h.M(5), h.E(6)]
    h.run_child(ctrl, h.document(ctrl.address, log_path=log, mode="event"), _writes_body(chunks))
    assert ctrl.outcomes() == {1: ["passed"], 2: ["failed"], 3: ["passed"], 4: ["failed"], 5: ["passed"], 6: ["failed"]}
    assert _file(log) == h.M(1) + h.M(3) + h.M(5)


def test_off_records_held_to_terminator(ctrl, log):
    """S-1039#6: under 'off', R(1) in one call, R(2) in three calls split at bytes 3 and 10, R(3)+R(4)
    in one call: ordinals 1 to 4 each 'passed' once; the file is R(1)+R(2)+R(3)+R(4)."""
    r2 = h.R(2)
    chunks = [h.R(1), r2[:3], r2[3:10], r2[10:], h.R(3) + h.R(4)]
    res = h.run_child(ctrl, h.document(ctrl.address, log_path=log), _writes_body(chunks))
    assert ctrl.outcomes() == {1: ["passed"], 2: ["passed"], 3: ["passed"], 4: ["passed"]}
    assert res["res"] == [["ok", len(c)] for c in chunks]
    recs = {r["ordinal"]: h.b64(r) for r in ctrl.records()}
    assert recs == {1: h.R(1), 2: r2, 3: h.R(3), 4: h.R(4)}
    assert _file(log) == h.R(1) + r2 + h.R(3) + h.R(4)


def test_kth_2_from_start_fails_split_record(ctrl, log):
    """S-1039#7: ('kth', 2) before any write; R(1), R(2) split as in item 6, R(3): 2 'failed', 1 and 3
    'passed'; the file is R(1)+R(3); R(2)'s first two calls return their lengths, the third ENOSPC."""
    r2 = h.R(2)
    chunks = [h.R(1), r2[:3], r2[3:10], r2[10:], h.R(3)]
    res = h.run_child(ctrl, h.document(ctrl.address, log_path=log, mode="kth", k=2), _writes_body(chunks))
    assert res["res"] == [["ok", len(h.R(1))], ["ok", 3], ["ok", 7], ["err", ENOSPC], ["ok", len(h.R(3))]]
    assert ctrl.outcomes() == {1: ["passed"], 2: ["failed"], 3: ["passed"]}
    assert _file(log) == h.R(1) + h.R(3)


def _kth_after_four(ctrl, log, k: int, tail: list[int]):
    chunks = [h.R(n) for n in range(1, 5)] + [h.R(n) for n in tail]

    def on_step(name):
        assert name == "four"
        ctrl.sync(1)
        ctrl.mode("kth", k)

    res = h.run_child(ctrl, h.document(ctrl.address, log_path=log), _writes_body(chunks, {3: "four"}), on_step=on_step)
    return res


def test_kth_1_counts_from_next(ctrl, log):
    """S-1039#8: R(1) to R(4), sync, mode ('kth', 1), R(5), R(6): 5 'failed', 6 'passed'."""
    _kth_after_four(ctrl, log, 1, [5, 6])
    assert ctrl.outcomes() == {1: ["passed"], 2: ["passed"], 3: ["passed"], 4: ["passed"], 5: ["failed"], 6: ["passed"]}
    assert _file(log) == b"".join(h.R(n) for n in (1, 2, 3, 4, 6))


def test_kth_3_counts_from_next(ctrl, log):
    """S-1039#9: R(1) to R(4), sync, mode ('kth', 3), R(5) to R(8): 7 'failed', every other 'passed'."""
    _kth_after_four(ctrl, log, 3, [5, 6, 7, 8])
    expected = {n: ["passed"] for n in range(1, 9)}
    expected[7] = ["failed"]
    assert ctrl.outcomes() == expected


def test_kth_joined_record_lost(ctrl, log):
    """S-1039#10: ('kth', 1), R(1)+R(2) in one call: it raises ENOSPC; 1 'failed', 2 'lost'; file empty."""
    res = h.run_child(ctrl, h.document(ctrl.address, log_path=log, mode="kth", k=1), _writes_body([h.R(1) + h.R(2)]))
    assert res["res"] == [["err", ENOSPC]]
    assert ctrl.outcomes() == {1: ["failed"], 2: ["lost"]}
    assert _file(log) == b""


def test_only_lf_terminates(ctrl, log):
    """S-1039#11: a CR LF record and a record holding raw U+0085, U+2028, U+2029 each count as one
    record: two reports, ordinals 1 and 2, kinds 'a' and 'b', no 'unparsed', the first ending b'\\r\\n'."""
    first = b'{"kind":"a"}\r\n'
    second = json.dumps({"kind": "b", "t": "x\u0085y z w"}, ensure_ascii=False).encode("utf-8") + b"\n"
    assert " ".encode("utf-8") in second and "\u0085".encode("utf-8") in second
    h.run_child(ctrl, h.document(ctrl.address, log_path=log), _writes_body([first, second]))
    recs = ctrl.records()
    assert [r["ordinal"] for r in recs] == [1, 2]
    assert [r["kind"] for r in recs] == ["a", "b"]
    assert [r["outcome"] for r in recs] == ["passed", "passed"]
    assert not [b for b in ctrl.breaks() if b.get("why") == "unparsed"]
    assert h.b64(recs[0]).endswith(b"\r\n") and h.b64(recs[0]) == first
    assert h.b64(recs[1]) == second


def _two_hundred_then_every(ctrl, log):
    chunks = [h.R(n) for n in range(1, 202)]

    def on_step(name):
        assert name == "200"
        ctrl.sync(1)
        ctrl.mode("every")

    res = h.run_child(ctrl, h.document(ctrl.address, log_path=log), _writes_body(chunks, {199: "200"}), on_step=on_step)
    return res


def test_two_hundred_records_precede_synced(ctrl, log):
    """S-1039#12: under 'off', 200 writes then sync 1: exactly 200 record messages, ordinals 1 to 200
    in order, precede synced 1; the first message is hello with the child's pid; all carry process 0."""
    res = _two_hundred_then_every(ctrl, log)
    before = ctrl.before_sync(1)
    recs = [m for m in before if m.get("t") == "record"]
    assert [r["ordinal"] for r in recs] == list(range(1, 201))
    assert all(r["outcome"] == "passed" for r in recs)
    first = ctrl.messages[0]
    assert first["t"] == "hello" and first["pid"] == res["pid"]
    assert all(m.get("process") == 0 for m in ctrl.messages)


def test_mode_every_after_sync_fails_next(ctrl, log):
    """S-1039#13: then mode 'every' is sent: after moded, the next write raises ENOSPC and ordinal 201
    is 'failed'."""
    res = _two_hundred_then_every(ctrl, log)
    assert res["res"][200] == ["err", ENOSPC]
    assert ctrl.outcomes()[201] == ["failed"]
    moded_at = next(i for i, m in enumerate(ctrl.messages) if m.get("t") == "moded")
    r201 = next(i for i, m in enumerate(ctrl.messages) if m.get("t") == "record" and m["ordinal"] == 201)
    assert moded_at < r201


def test_child_process_passes_and_reports_break(ctrl, log):
    """S-1039#14: a child (process 1) sent mode 'every' answers moded; its next log write passes,
    reported as break 'child'."""
    body = """
step("go")
f = open(ARGS.log_path, "ab", buffering=0)
try:
    RESULT["w"] = ["ok", f.write(E(1))]
except OSError as e:
    RESULT["w"] = ["err", e.errno]
f.close()
"""

    def on_step(name):
        ctrl.mode("every")

    doc = h.document(ctrl.address, log_path=log, process=1)
    res = h.run_child(ctrl, doc, body, on_step=on_step, final_sync=False)
    assert any(m.get("t") == "moded" for m in ctrl.messages)
    assert res["w"] == ["ok", len(h.E(1))]
    assert _file(log) == h.E(1)
    child = [b for b in ctrl.breaks() if b.get("why") == "child"]
    assert child and b"".join(h.b64(b) for b in child) == h.E(1)
    assert not [r for r in ctrl.records() if r.get("outcome") == "failed"]
