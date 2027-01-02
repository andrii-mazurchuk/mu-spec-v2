"""S-976: startcheck.bindline, the bind line's fixed reading and masked comparison. No unit is started."""

import pytest

FIRST = b"mu-spec cannot bind not a host!:19406: [Errno 11001] getaddrinfo failed\r\n"


def _parts(line):
    return (line.host, line.port, line.reason, line.ending)


def test_reads_first_sample_keeping_crlf_ending():
    """S-976#1"""
    from startcheck.bindline import BindLine, read_bind_line

    line = read_bind_line(FIRST)
    assert isinstance(line, BindLine)
    # A reading that drops the ending leaves ending empty, or b"\n", or keeps b"\r" in the reason.
    assert _parts(line) == (b"not a host!", b"19406", b"[Errno 11001] getaddrinfo failed", b"\r\n")


def test_host_with_colons_is_split_at_last_colon():
    """S-976#2"""
    from startcheck.bindline import read_bind_line

    line = read_bind_line(b"mu-spec cannot bind ::1:9006: [Errno 98] Address already in use\n")
    assert line is not None
    # A split at the first ':' gives host b"".
    assert line.host == b"::1"
    assert _parts(line) == (b"::1", b"9006", b"[Errno 98] Address already in use", b"\n")


def test_reason_holding_colon_space_is_kept_whole():
    """S-976#3"""
    from startcheck.bindline import read_bind_line

    line = read_bind_line(b"mu-spec cannot bind h:1: a: b\n")
    assert line is not None
    # A split at the last ': ' gives reason b"b".
    assert line.reason == b"a: b"
    assert _parts(line) == (b"h", b"1", b"a: b", b"\n")


def test_empty_host_is_read_not_refused():
    """S-976#4"""
    from startcheck.bindline import read_bind_line

    line = read_bind_line(b"mu-spec cannot bind :9006: x\n")
    # A reading that refuses an empty host gives None.
    assert line is not None
    assert _parts(line) == (b"", b"9006", b"x", b"\n")


@pytest.mark.parametrize(
    "err",
    [
        b"mu-spec cannot bind h:1: a\nsecond\n",   # a reading of the first line alone accepts this
        b"mu-spec cannot bind h:1: a",             # no ending
        b"Traceback (most recent call last):\n",   # no prefix
        b"mu-spec cannot bind h1: x\n",            # no ':' in host:port
        b"",
    ],
)
def test_not_one_bind_line_reads_as_none(err):
    """S-976#5"""
    from startcheck.bindline import read_bind_line

    assert read_bind_line(err) is None


def test_masked_keeps_the_ending_as_written():
    """S-976#6"""
    from startcheck.bindline import masked, read_bind_line

    line = read_bind_line(FIRST)
    assert line is not None
    # A mask that normalises the ending gives b"...<reason>\n".
    assert masked(line) == b"mu-spec cannot bind <host>:<port>: <reason>\r\n"


def test_masked_uses_only_the_line_parts_ending():
    """S-976#6"""
    from startcheck.bindline import BindLine, masked

    assert masked(BindLine(host=b"a", port=b"1", reason=b"r", ending=b"\n")) == (
        b"mu-spec cannot bind <host>:<port>: <reason>\n"
    )


def test_differing_values_match_under_masks():
    """S-976#7"""
    from startcheck.bindline import bind_match

    rebuilt = b"mu-spec cannot bind not a host!:19406: [Errno -2] Name or service not known\r\n"
    # An unmasked comparison gives False: the reasons differ.
    assert bind_match(FIRST, rebuilt) is True


def test_differing_ending_does_not_match():
    """S-976#8"""
    from startcheck.bindline import bind_match

    # A reading that strips any ending gives True.
    assert bind_match(FIRST, FIRST[:-2] + b"\n") is False


def test_rebuilt_not_a_bind_line_is_false_not_none():
    """S-976#9"""
    from startcheck.bindline import bind_match

    result = bind_match(FIRST, b"")
    assert result is False
    assert result is not None


def test_empty_host_on_both_sides_is_false():
    """S-976#10"""
    from startcheck.bindline import bind_match

    same = b"mu-spec cannot bind :9006: x\n"
    # A mask that excuses an empty host gives True (the texts are identical).
    assert bind_match(same, same) is False


def test_running_not_a_bind_line_is_none_not_false():
    """S-976#11"""
    from startcheck.bindline import bind_match

    result = bind_match(b"Traceback (most recent call last):\n", b"")
    assert result is None
    assert result is not False
