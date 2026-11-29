"""The request inbox as a line file in mu_spec.codec, and the time of a call as a number (S-524).

A plain unit test over literal message states: it reads no environment variable, starts no unit and
uses no acceptance copy. The same line checks over the staged acceptance store and over
written_store are held in process by tests/acceptance/inprocess/test_codec_roundtrip.py. The module
under test is imported inside the test, so its absence fails only this test.
"""

import datetime
import json

# U+0085, U+2028 and U+2029: line boundaries to str.splitlines, never to the inbox's framing
TITLE = "café\u0085  x"


def test_inbox_line_file():
    from mu_spec.codec import (
        MUTATION_KIND,
        decode_inbox,
        encode_inbox_line,
        encode_log_line,
        format_time,
        new_log_record,
        thaw_value,
        with_inbox_lines,
        with_seq,
    )

    a = {"id": "msg-0001", "title": TITLE}
    s = {"id": "msg-0001", "status": "accepted"}

    # the json module's default form, one line per message state
    b = encode_inbox_line(a) + encode_inbox_line(s)
    assert b == (json.dumps(a) + "\n" + json.dumps(s) + "\n").encode("ascii")

    # decode keeps the bytes and gives one line per state, each re-encoding from both forms
    ib = decode_inbox(b)
    assert ib.data == b
    assert len(ib.lines) == 2
    for line in ib.lines:
        assert line.doc is not None, line
        assert encode_inbox_line(line.doc) == line.raw + b"\n", line
        assert encode_inbox_line(thaw_value(line.doc)) == line.raw + b"\n", line
    try:
        ib.lines[0].doc["new"] = 1
    except TypeError:
        pass
    else:
        raise AssertionError("a decoded inbox line's doc accepted a new key")

    # an unparseable line is held, never raised
    torn = decode_inbox(b + b"{\n")
    assert torn.data == b + b"{\n"
    held = [line for line in torn.lines if line.raw == b"{"]
    assert held, "the unparseable line is not held"
    assert held[0].doc is None
    assert held[0].detail

    # appending equals decoding the appended bytes
    m = {"id": "msg-0002"}
    assert with_inbox_lines(ib, [m]) == decode_inbox(b + encode_inbox_line(m))
    assert with_inbox_lines(None, [m]) == decode_inbox(encode_inbox_line(m))

    # a CR before the LF is removed from raw
    crlf = b + encode_inbox_line(m)[:-1] + b"\r\n"
    q = decode_inbox(crlf)
    assert q.data == crlf
    assert q.lines[-1].raw == encode_inbox_line(m)[:-1]

    # the time of a call is a float, written as an unquoted number
    at = datetime.datetime(2026, 9, 15, tzinfo=datetime.timezone.utc)  # noqa: UP017 -- the arrange T-515 writes
    assert type(format_time(at)) is float
    line = encode_log_line(with_seq(new_log_record(MUTATION_KIND, None, [], {}, at), 1))
    assert type(json.loads(line)["at"]) is float
