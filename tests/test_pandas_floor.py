"""The declared pandas floor covers the frequency aliases the code uses: ``resample('YE')`` and ``'ME'`` exist from
pandas 2.2.0 (its release notes: "Deprecate aliases M, Q, Y ... in favour of ME, QE, YE"); on 2.1 they raise, which
would fail every dividend history (lead L25). Both ``pyproject.toml`` and ``requirements.txt`` must say 2.2 or later.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize("name", ["pyproject.toml", "requirements.txt"])
def test_the_pandas_floor_is_2_2_or_later(name):
    text = (ROOT / name).read_text(encoding="utf-8")
    floors = re.findall(r"pandas>=(\d+)\.(\d+)", text)
    assert floors, f"{name} declares no pandas floor"
    assert all((int(major), int(minor)) >= (2, 2) for major, minor in floors), floors


def test_the_code_still_uses_the_2_2_aliases():
    # If the code stops using them, the floor may be lowered again; this keeps the reason for it visible.
    source = (ROOT / "src" / "fetchers" / "yahoo_handler.py").read_text(encoding="utf-8")
    assert "resample('YE')" in source
