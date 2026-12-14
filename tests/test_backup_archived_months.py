"""A backup opened where the DuckDB month files are not reads its archived months from SQLite (R27)."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

pytestmark = pytest.mark.usefixtures("stand_in_environment")

pytest.importorskip("duckdb")

from liminal_libs.storage import Store, history  # noqa: E402
from liminal_libs.storage.admin import feeds_backup_dir  # noqa: E402


def _ms(y, m, d):
    return int(datetime(y, m, d, tzinfo=timezone.utc).timestamp() * 1000)


def test_a_backups_archived_month_is_read_from_its_sqlite_rows(tmp_path):
    live = tmp_path / "data" / "liminal.db"
    bars = [{"t": _ms(2026, 9, d), "o": 10.0, "h": 11.0, "l": 9.0, "c": 10.5, "v": 100.0} for d in range(1, 29)]
    with Store(live) as store:
        store.upsert_bars("fake", "AAA", "day", 1, bars)
        store.history_dir.mkdir(parents=True, exist_ok=True)
        later = int(datetime.now(timezone.utc).timestamp() * 1000) + 300_000  # copied once quiet: kept
        assert history.archive_month(store._bars("fake"), store.history_dir, "fake", "2026-09", now_ms=later).kept
        assert store._archived("fake", store._bars("fake"), "day", None, None)  # read from DuckDB here
        dest = tmp_path / "bk" / "liminal.db"
        store.backup(dest)
    with Store(dest, feeds_dir=feeds_backup_dir(dest)) as copy:
        got = copy.bars_window(["fake"], "AAA", "day", _ms(2026, 9, 1), _ms(2026, 10, 1))
    assert len(got) == 28
