"""The PRINTED fixture for S-1028's tests, read once per session."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.fixture(scope="session")
def printed() -> dict:
    from s149_page import read_printed

    return read_printed()
