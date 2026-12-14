"""A kind with fewer than 20 listings can still retire one delisting (R125); a mass vanishing stays suspect."""
from __future__ import annotations

from datetime import date

import pytest

from liminal_libs.storage import Store

pytestmark = pytest.mark.usefixtures("stand_in_environment")


def _rows(tickers):
    return [{"ticker": t, "name": t, "exchange": "XCME", "type": "FUT", "kind": "future"} for t in tickers]


def test_one_delisting_among_a_dozen_is_retired_and_many_are_suspect(tmp_path):
    with Store(tmp_path / "data" / "liminal.db") as store:
        names = [f"F{i:02d}" for i in range(12)]
        store.update_directory("feed", "future", _rows(names), date(2026, 12, 1))
        out = store.update_directory("feed", "future", _rows(names[1:]), date(2026, 12, 2))
        assert out["retired"] == ["F00"] and not out["suspect"]
        out = store.update_directory("feed", "future", _rows(names[4:]), date(2026, 12, 3))
        assert out["retired"] == [] and out["suspect"]
