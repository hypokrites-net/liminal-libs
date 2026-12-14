"""A Store whose feed file cannot be opened leaves nothing open: its main connection and the feeds opened before (R127)."""
from __future__ import annotations

import sqlite3

import pytest

from liminal_libs.storage import Store, feeds, store as store_mod

pytestmark = pytest.mark.usefixtures("stand_in_environment")


def test_a_feed_that_fails_to_open_closes_what_was_opened(tmp_path, monkeypatch):
    path = tmp_path / "data" / "liminal.db"
    bar = [{"t": 1_700_000_000_000, "o": 1.0, "h": 1.0, "l": 1.0, "c": 1.0, "v": 1.0}]
    with Store(path) as s:
        s.upsert_bars("aaa", "X", "day", 1, bar)
        s.upsert_bars("zzz", "X", "day", 1, bar)
    opened = []

    def recording(real):
        def connect(*a, **k):
            conn = real(*a, **k)
            opened.append(conn)
            return conn
        return connect

    monkeypatch.setattr(store_mod, "connect", recording(store_mod.connect))
    monkeypatch.setattr(feeds, "connect", recording(feeds.connect))
    real_ticks = feeds._Feed.has_ticks

    def has_ticks(self):
        if self.path is not None and self.path.stem == "zzz":
            raise sqlite3.DatabaseError("file is not a database")
        return real_ticks(self)

    monkeypatch.setattr(feeds._Feed, "has_ticks", has_ticks)
    with pytest.raises(sqlite3.DatabaseError):
        Store(path)
    assert len(opened) >= 3
    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError):
            conn.execute("SELECT 1")
