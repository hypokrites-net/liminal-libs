"""A closed month before 1970 is copied to DuckDB and its check agrees (1.88.3)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

pytestmark = pytest.mark.usefixtures("stand_in_environment")  # its code reads this process's environment

duckdb = pytest.importorskip("duckdb")

from liminal_libs.storage import Store, history  # noqa: E402


def _ms(y, m, d):
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)


def test_a_month_of_bars_before_1970_is_archived_and_its_check_agrees(tmp_path):
    with Store(tmp_path / "data" / "liminal.db") as store:
        bars = [{"t": _ms(1969, 12, d), "o": 10.0, "h": 11.0, "l": 9.0, "c": 10.5, "v": 100.0 + d} for d in range(1, 29)]
        store.upsert_bars("fake", "AAA", "day", 1, bars)
        conn = store._bars("fake")
        folder = tmp_path / "history"
        folder.mkdir()
        got = history.archive_month(conn, folder, "fake", "1969-12")
        assert got  # archived, not refused with a checksum that disagrees


class _WindowsDatetime(datetime):
    """datetime as Windows before Python 3.15 has it: fromtimestamp refuses a negative time."""
    @classmethod
    def fromtimestamp(cls, t, tz=None):
        if t < 0:
            raise OSError(22, "Invalid argument")
        return super().fromtimestamp(t, tz)


def test_months_before_1970_are_named_without_fromtimestamp(monkeypatch):
    from liminal_libs.sources import data
    monkeypatch.setattr(history, "datetime", _WindowsDatetime)
    monkeypatch.setattr(data, "datetime", _WindowsDatetime)
    assert history.month_of(_ms(1969, 12, 5)) == "1969-12"
    assert history._months(_ms(1969, 11, 2), _ms(1970, 2, 1))[:2] == ["1969-11", "1969-12"]
    assert data._dt(_ms(1969, 12, 5)).date().isoformat() == "1969-12-05"


def test_series_moves_reads_a_close_before_1970(tmp_path, monkeypatch):
    from liminal_libs.storage import feeds
    monkeypatch.setattr(feeds, "datetime", _WindowsDatetime)
    with Store(tmp_path / "data" / "liminal.db") as store:
        bars = [{"t": _ms(1969, 12, d), "o": 10.0, "h": 11.0, "l": 9.0, "c": 10.0 + d, "v": 100.0} for d in (1, 2)]
        store.upsert_bars("fake", "AAA", "day", 1, bars)
        assert store.series_moves("fake", ["AAA"])["AAA"]["day"] == "1969-12-02"
