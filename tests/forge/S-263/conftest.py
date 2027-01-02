import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import s263_harness as h  # noqa: E402


@pytest.fixture
def ctrl():
    c = h.Control()
    try:
        yield c
    finally:
        c.close()


@pytest.fixture
def nb():
    from unitcheck.neighbour import Neighbour

    n = Neighbour()
    try:
        yield n
    finally:
        n.close()


@pytest.fixture
def sl():
    s = h.StandIn()
    try:
        yield s
    finally:
        s.close()


@pytest.fixture
def log(tmp_path):
    return h.log_path_in(tmp_path)
