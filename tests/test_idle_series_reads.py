"""What the hourly pass read for nothing (2026-12-19, the disk read at 90-275 MB/s):

- a series nothing changed in kept its build and scan marks; once they were older than the change log's
  reach every pass read all of its bars for their stored_at, and left the marks where they were;
- a calendar frame (a year bar, stamped 1 January) written while a month was copied to DuckDB had the
  copy thrown away, though the copy holds no calendar frame.
"""
from __future__ import annotations

import time
from datetime import datetime, timezone

import pytest

pytestmark = pytest.mark.usefixtures("stand_in_environment")  # its code reads this process's environment

from liminal_libs import baddata, derive  # noqa: E402
from liminal_libs.storage import Store, history  # noqa: E402
from liminal_libs.storage.feeds import CHANGES_KEEP_MS  # noqa: E402

DAY = 86_400_000


def _ms(y, m, d):
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)


def _idle_series(store, now: int) -> None:
    """A series built and scanned long ago and not written since, its change log pruned to its reach
    (as prune_changes leaves it): every row stored 30 days ago, every mark 8 days old."""
    minute = _ms(2026, 3, 2) + 14 * 3_600_000
    store.upsert_bars("fake", "AAA", "minute", 1, [
        {"t": minute + i * 60_000, "o": 10.0, "h": 11.0, "l": 9.0, "c": 10.5, "v": 100.0 + i} for i in range(120)])
    assert derive.build_symbol(store, "fake", "AAA", "crypto") > 0
    conn = store._bars("fake")
    with conn:
        for table in ("bars", "built_bars"):
            conn.execute(f"UPDATE {table} SET stored_at=?", (now - 30 * DAY,))
        conn.execute("DELETE FROM changes")
        conn.execute("UPDATE changes_since SET ms=?", (now - CHANGES_KEEP_MS,))
    for key in _marks(store):
        store.kv_set(key, str(now - 8 * DAY))


def _marks(store) -> list[str]:
    keys = [derive.chain_key("fake", "AAA", base) for base, _ in derive.CHAINS]
    keys += [baddata.SCAN_KEY.format("fake", "AAA", span) for span in baddata.BASES]
    return [k for k in keys if store.kv_get(k) is not None]


def test_an_idle_series_is_read_whole_once_and_then_answered_by_the_change_log(tmp_path):
    now = int(time.time() * 1000)
    with Store(tmp_path / "data" / "liminal.db") as store:
        _idle_series(store, now)
        marks = _marks(store)
        assert len(marks) >= 3  # minutes and days built, minutes scanned at least
        conn = store._bars("fake")
        since = conn.execute("SELECT MAX(ms) FROM changes_since").fetchone()[0]

        assert derive.build_symbol(store, "fake", "AAA", "crypto") == 0  # nothing changed: nothing built
        behind = [k for k in marks if int(store.kv_get(k)) < since]
        assert not behind, f"marks left behind the change log, read whole again next pass: {behind}"

        asked: list[str] = []
        conn.set_trace_callback(asked.append)
        try:
            assert derive.build_symbol(store, "fake", "AAA", "crypto") == 0
        finally:
            conn.set_trace_callback(None)
        whole = [q for q in asked if "stored_at >" in q]
        assert not whole, f"the series' bars read for their stored_at again: {whole[:2]}"


def test_a_fresh_mark_is_not_written_again_each_pass(tmp_path):
    """The mark moves only when old (REMARK_MS): an hourly pass over 20,000 idle series writes nothing."""
    with Store(tmp_path / "data" / "liminal.db") as store:
        _idle_series(store, int(time.time() * 1000))
        derive.build_symbol(store, "fake", "AAA", "crypto")
        before = {k: store.kv_get(k) for k in _marks(store)}
        time.sleep(0.01)
        derive.build_symbol(store, "fake", "AAA", "crypto")
        assert {k: store.kv_get(k) for k in before} == before


def test_a_change_after_the_mark_moved_is_still_built(tmp_path):
    with Store(tmp_path / "data" / "liminal.db") as store:
        _idle_series(store, int(time.time() * 1000))
        derive.build_symbol(store, "fake", "AAA", "crypto")  # the marks move up
        late = _ms(2026, 3, 2) + 20 * 3_600_000
        store.upsert_bars("fake", "AAA", "minute", 1, [{"t": late, "o": 10.0, "h": 50.0, "l": 9.0, "c": 10.5, "v": 5.0}])
        assert derive.build_symbol(store, "fake", "AAA", "crypto") > 0
        hour = store._bars("fake").execute("SELECT high FROM built_bars WHERE ticker='AAA' AND timespan='hour' "
                                           "AND multiplier=1 AND ts=?", (late,)).fetchone()
        assert hour == (50.0,)


def _month_and_log(tmp_path, timespan: str):
    """A month of days copied while one `timespan` entry of that month is written to the change log."""
    pytest.importorskip("duckdb")
    with Store(tmp_path / "data" / "liminal.db") as store:
        store.upsert_bars("fake", "AAA", "day", 1, [
            {"t": _ms(2026, 1, d), "o": 10.0, "h": 11.0, "l": 9.0, "c": 10.5, "v": 100.0 + d} for d in range(1, 29)])
        conn = store._bars("fake")
        started = int(time.time() * 1000) + 120_000  # the copy begins after the days' own entries
        with conn:  # as the log's triggers enter a write made while the month is copied
            conn.execute("INSERT INTO changes VALUES ('AAA', ?, 1, ?, ?, ?, 1)",
                         (timespan, started // 60_000 + 1, _ms(2026, 1, 1), _ms(2026, 1, 1)))
        folder = tmp_path / "history"
        folder.mkdir()
        return history.archive_month(conn, folder, "fake", "2026-01", now_ms=started)


def test_a_year_bar_written_during_the_copy_does_not_throw_the_month_away(tmp_path):
    got = _month_and_log(tmp_path, "year")
    assert got.kept and got.bars == 28


def test_a_day_bar_written_during_the_copy_still_does(tmp_path):
    assert not _month_and_log(tmp_path, "day").kept
