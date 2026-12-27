"""Retirement ends requests independently at each feed. All clocks, listings and replies here are made up."""
from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from liminal_libs import audit, collector, live
from liminal_libs.collector import ET, Collector
from liminal_libs.config import Tier
from liminal_libs.coverage import FeedProfile, day_start_ms, ms
from liminal_libs.errors import NotHeld, SourceError
from liminal_libs.models import Instrument
from liminal_libs.sources.base import DataSource
from liminal_libs.storage import Store

pytestmark = pytest.mark.usefixtures("no_outside")
LAST = date(2026, 10, 27)
NOW = datetime(2026, 11, 3, 12, tzinfo=ET)
PLAN = Tier("sample", requests_per_minute=10, history_years=1)


class Feed(DataSource):
    """Record every symbol request, including attempts outside the regular bars pass."""

    def __init__(self, name, missing=None):
        self.name, self.missing = name, missing
        self.calls = []
        self.listed = []
        self.lookups = []
        self.record = Instrument("ELME", figi="old", list_date=LAST - timedelta(days=10))

    @property
    def requests_made(self):
        return len(self.calls) + len(self.lookups)

    def exchanges(self):
        return []

    def listings(self, exchange):
        self.lookups.append(exchange)
        return [r for r in self.listed if r["exchange"] == exchange]

    def instrument(self, ticker, resolve_exchange=True):
        self.calls.append((ticker, "listing"))
        if self.missing:
            raise self.missing
        return self.record

    def is_entitled(self, resolution, ticker, asset="stock"):
        self.calls.append((ticker, "resolution"))
        return resolution == "minute"

    def icon(self, url):
        self.calls.append((url, "icon"))
        return b"icon", "image/png"

    def latest_bar(self, ticker, since, asset="stock", timespan="minute"):
        self.calls.append((ticker, "latest"))

    def bar_pages(self, ticker, start, end, timespan, multiplier=1, descending=False, asset="stock"):
        self.calls.append((ticker, timespan, start, end))
        yield [bar(LAST, timespan)]

    def trade_pages(self, *args, **kwargs):
        raise AssertionError("unexpected request for ticks")


def bar(day, timespan):
    return {"t": day_start_ms(day) + (0 if timespan == "day" else 36_000_000),
            "o": 10, "h": 11, "l": 9, "c": 10, "v": 100}


@pytest.fixture
def store():
    with Store(":memory:") as db:
        yield db


def run(store, feed, day=0, log=None, only=None, **kwargs):
    when = NOW + timedelta(days=day)
    return Collector(feed, store, PLAN, now=when, log=(log if log is not None else []).append, **kwargs).run(only=only)


def test_elme_costs_one_request_per_feed_in_thirty_days(store):
    """A retired stock's first 404 answers both passes and every later run, even with an open backfill."""
    feeds = [Feed("massive", SourceError(404, "Ticker not found")), Feed("alpaca", SourceError(404, "asset not found"))]
    for feed in feeds:
        store.watch(feed.name, ["ELME"])
        store.set_listing(feed.name, "ELME", LAST - timedelta(days=100), "old", LAST - timedelta(days=7))
    store.set_retired("ELME", LAST)
    log = []
    results = [run(store, feed, day, log) for day in range(30) for feed in feeds]
    assert [len(feed.calls) for feed in feeds] == [1, 1]
    for feed in feeds:
        assert feed.calls == [("ELME", "listing")]
        row = store.watchlist(feed.name)[0]
        assert row["finished"] and row["finished_on"] == row["checked_at"] == NOW.date()
        assert row["finished_reason"] == "not found" and row["backfilled_to"] is None
        assert not collector.feed_needs(row, PLAN, NOW + timedelta(days=60))
        assert not store.kv_json(f"refusals:{feed.name}", {})
        assert sum(f"ELME: finished at {feed.name}" in line for line in log) == 1
    assert all(r.stopped is None for r in results)
    assert all(r.requests_not_sent == 1 for r in results[2:])
    assert any("1 request not sent" in line for line in log)


def test_one_feed_loses_the_stock_but_the_other_can_finish_its_history(store):
    """A missing preferred feed must neither reserve the gaps nor inherit a peer's successful listing check."""
    missing, history = Feed("first", SourceError(404, "asset not found")), Feed("second")
    feeds = {f.name: FeedProfile(f.name, PLAN, frozenset({"stock"}), i) for i, f in enumerate((missing, history))}
    for feed in (missing, history):
        store.watch(feed.name, ["ELME"], "minute")
    store.set_retired("ELME", LAST)
    log = []
    run(store, missing, log=log, feeds=feeds)
    run(store, history, log=log, feeds=feeds)
    assert missing.calls == [("ELME", "listing")]
    assert [c[1] for c in history.calls] == ["listing", "day", "minute"]
    assert all(c[3] == datetime(2026, 10, 28, tzinfo=ET) for c in history.calls[1:])
    assert store.bar_range("second", "ELME", "minute") == (bar(LAST, "minute")["t"],) * 2
    assert [w["finished_reason"] for w in store.watchlist()] == ["not found", "history complete"]
    assert all(w["retired_on"] == LAST for w in store.watchlist())
    assert collector.needs_fetch(store, "ELME", dict.fromkeys(feeds, PLAN), NOW) == []
    for day in range(1, 31):
        for feed in (missing, history):
            assert run(store, feed, day, log, feeds=feeds).requests_not_sent == 1
    assert [len(f.calls) for f in (missing, history)] == [1, 3]
    assert sum("ELME: finished at second" in line for line in log) == 1


def test_existing_complete_history_needs_no_final_request_or_live_subscription(store):
    """A previously filled row is already done, including scan, icon, audit and chart watchlist paths."""
    feed = Feed("fake")
    store.watch("fake", ["ELME"], "minute")
    store.set_listing("fake", "ELME", LAST, "old", LAST)
    store.set_backfilled("fake", "ELME", LAST)
    store.set_synced("fake", "ELME", NOW)
    store.set_retired("ELME", LAST)
    store.upsert_bars("fake", "ELME", "minute", 1, [bar(LAST, "minute")])
    store.set_details("fake", "ELME", {"branding": {"icon_url": "logo"}})
    store.update_directory("fake", "stock", listings(), LAST)
    store.conn.execute("UPDATE instrument_details SET updated_at='2020-01-01'")
    store.kv_set(live.OPEN_KEY, '{"ELME": 1}')
    result = run(store, feed, 10)
    assert feed.calls == [] and result.requests_not_sent == 1
    assert store.watchlist("fake")[0]["finished_reason"] == "history complete"
    assert not store.watch_counts()
    assert not live.wanted_stocks(store, 1)
    assert not collector.scan(feed, store, PLAN, now=NOW, log=lambda _: None).new
    assert not collector.fetch_icon(feed, store, "ELME")
    assert "ELME" not in store.stale_details("fake", collector.COMPANY_TYPES, 90, 100)
    assert "ELME" not in store.directory_icon_queue("fake", collector.COMPANY_TYPES, 100)
    assert audit.audit_span(feed, store, "ELME", "minute", day_start_ms(LAST), ms(NOW), "peer", "random") is None
    assert feed.calls == []


def listings(figi="old"):
    # One disappearance stays within the directory's protection against a missing venue.
    return [{"ticker": "ELME", "exchange": "XNYS", "type": "CS", "figi": figi},
            *({"ticker": f"PEER{i}", "exchange": "XNYS"} for i in range(20))]


@pytest.mark.parametrize("figi", ["old", "new"])
def test_directory_return_rechecks_identity_and_preserves_old_bars(store, figi):
    """A return wakes every feed. Reuse must move the previous issuer's bars to the archive with a reason."""
    feed = Feed("fake", SourceError(404, "Ticker not found"))
    before = LAST - timedelta(days=3)
    for name in ("fake", "peer"):
        store.watch(name, ["ELME"], "day")
        store.set_listing(name, "ELME", before, "old", before)
        store.upsert_bars(name, "ELME", "day", 1, [bar(before, "day")])
    store.update_directory("fake", "stock", listings(), before)
    store.update_directory("fake", "stock", listings()[1:], LAST)
    run(store, feed)
    run(store, Feed("peer", feed.missing))
    assert all(w["finished"] for w in store.watchlist())
    store.update_directory("fake", "stock", listings(figi), NOW.date())
    assert all(not w["finished"] and not w["retired_on"] and not w["checked_at"] for w in store.watchlist())
    feed.missing = None
    feed.record = Instrument("ELME", figi=figi, list_date=before if figi == "old" else NOW.date())
    run(store, feed, 1)
    assert feed.calls.count(("ELME", "listing")) == 2
    assert all(w["figi"] == figi for w in store.watchlist())
    for name in ("fake", "peer"):
        assert store.archived_rows(name, "ELME") == int(figi == "new")
        if figi == "old":
            assert store.bar_range(name, "ELME", "day")[0] == day_start_ms(before)
        else:
            reason = store._feed(name).conn.execute("SELECT * FROM archived_bars").fetchone()[-1]
            assert "old" in reason and "new" in reason


def test_reassignment_without_a_gap_in_the_directory_reopens_the_watch(store):
    """A change of issuer can be the only event if the directory never observed the gap between listings."""
    feed = Feed("fake", SourceError(404, "not found"))
    store.update_directory("directory", "stock", listings(), LAST)
    store.watch("fake", ["ELME"])
    store.set_retired("ELME", LAST)
    run(store, feed)
    assert store.watchlist("fake")[0]["finished"]
    changes = store.update_directory("directory", "stock", listings("new"), NOW.date())
    assert changes["reassigned"] == ["ELME"] and not changes["relisted"]
    row = store.watchlist("fake")[0]
    assert not row["finished"] and not row["retired_on"] and collector.feed_needs(row, PLAN, NOW)
    store.kv_set(live.OPEN_KEY, '{"ELME": 1}')
    assert live.wanted_stocks(store, 1) == ("ELME",)


@pytest.mark.parametrize("priority", [False, True])
def test_explicit_request_wakes_only_once_without_lifting_retirement(store, priority):
    """A named sync or chart request can check again once, even when a priority entry survives several runs."""
    feed = Feed("fake", SourceError(404, "not found"))
    store.watch("fake", ["ELME"])
    store.set_retired("ELME", LAST)
    run(store, feed)
    if priority:
        collector.request_priority(store, "elme", NOW)
    run(store, feed, only=None if priority else {"ELME"})
    run(store, feed)
    assert feed.calls == [("ELME", "listing")] * 2
    row = store.watchlist("fake")[0]
    assert row["finished"] and row["retired_on"] == LAST


def test_a_listed_miss_checks_the_directory_and_backs_off_until_success(store):
    """A first 404 asks the directory once. Further checks wait one, seven and thirty days, including the sweep."""
    feed = Feed("fake", SourceError(404, "asset not found"))
    feed.listed = listings()
    store.watch("fake", ["ELME"], "day")
    asked = []
    for day in range(39):
        before = len(feed.calls)
        if day == 38:
            feed.missing = None
        run(store, feed, day)
        if len(feed.calls) != before:
            asked.append(day)
        row = store.watchlist("fake")[0]
        assert not row["finished"] and not row["retired_on"]
        if day < 38:
            assert not collector.feed_needs(row, PLAN, NOW + timedelta(days=day))
    assert asked == [0, 1, 8, 38]
    assert feed.calls.count(("ELME", "listing")) == 4
    assert feed.lookups == list(collector.DIRECTORY_EXCHANGES)
    assert not row["not_found_count"] and not row["retry_on"]
    assert store.bar_range("fake", "ELME", "day")


def test_directory_can_confirm_retirement_on_first_miss(store):
    """If the first refusal discovers a delisting, there must be no extra probe after the directory answers."""
    feed = Feed("fake", SourceError(404, "not found"))
    store.update_directory("fake", "stock", listings(), LAST)
    store.watch("fake", ["ELME"])
    feed.listed = listings()[1:]
    log = []
    run(store, feed, log=log)
    run(store, feed, 1, log)
    row = store.watchlist("fake")[0]
    assert row["finished_on"] == row["retired_on"] == NOW.date()
    assert feed.calls == [("ELME", "listing")]
    assert sum("ELME: finished at fake" in line for line in log) == 1


def test_a_missing_file_is_not_a_missing_stock(store):
    """NotHeld also uses 404. The user's file can still arrive and must leave the backfill open."""
    feed = Feed("fake", NotHeld("fake", "import"))
    store.watch("fake", ["ELME"])
    store.set_retired("ELME", LAST)
    run(store, feed)
    row = store.watchlist("fake")[0]
    assert not row["finished"] and not row["retry_on"] and collector.feed_needs(row, PLAN, NOW)
    feed.missing = SourceError(404, "asset not found")
    run(store, feed)
    assert store.watchlist("fake")[0]["finished_reason"] == "not found"


def test_an_inactive_record_cannot_extend_the_last_listed_day(store):
    """A later date in a feed's historical record must not allow bars beyond the directory's boundary."""
    feed = Feed("fake")
    feed.record = Instrument("ELME", active=False, details={"delisted_utc": "2026-10-29"})
    store.watch("fake", ["ELME"], "day")
    store.set_retired("ELME", LAST)
    run(store, feed)
    assert feed.calls[-1][1] == "day" and feed.calls[-1][3] == datetime(2026, 10, 28, tzinfo=ET)
    assert store.watchlist("fake")[0]["retired_on"] == LAST


@pytest.mark.parametrize("lost_at", ["day", "minute"])
def test_a_bar_refusal_also_finishes_a_retired_listing(store, lost_at):
    """Some feeds can name the old issuer but no longer serve bars. Preserve any pages already received."""
    class LostBars(Feed):
        def bar_pages(self, ticker, start, end, timespan, *args, **kwargs):
            yield from super().bar_pages(ticker, start, end, timespan)
            if timespan == lost_at:
                raise SourceError(404, "ticker not found")

    feed = LostBars("fake")
    store.watch("fake", ["ELME"], "minute")
    store.set_retired("ELME", LAST)
    run(store, feed)
    row = store.watchlist("fake")[0]
    assert row["finished_reason"] == "not found" and row["checked_at"] == NOW.date()
    assert store.bar_range("fake", "ELME", lost_at)
    before = list(feed.calls)
    run(store, feed, 30)
    assert feed.calls == before and not store.kv_json("refusals:fake", {})


def test_seconds_are_part_of_the_last_backfill(store):
    """The first pass fills minutes. Finishing then would strand the second pass forever."""
    feed = Feed("fake")
    store.watch("fake", ["ELME"], "second")
    store.set_retired("ELME", LAST)
    run(store, feed)
    row = store.watchlist("fake")[0]
    assert not row["finished"] and row["backfilled_to"] and collector.feed_needs(row, PLAN, NOW)
    run(store, feed, 8)
    assert store.watchlist("fake")[0]["finished_reason"] == "history complete"
    run(store, feed, 29)
    assert [c[1] for c in feed.calls] == ["listing", "day", "minute", "second"]


def test_adding_another_feed_after_delisting_inherits_the_boundary(store):
    """A new watch row must see a retirement that happened before it existed, without another directory event."""
    store.update_directory("directory", "stock", listings(), LAST - timedelta(days=1))
    store.update_directory("directory", "stock", listings()[1:], LAST)
    feed = Feed("other", SourceError(404, "asset not found"))
    store.watch(feed.name, ["ELME"])
    run(store, feed)
    row = store.watchlist(feed.name)[0]
    assert row["retired_on"] == LAST and row["finished"] and not feed.lookups


def test_a_finished_stock_is_not_the_entitlement_probe_for_a_different_stock(store):
    """The plan's usual sample ticker must not slip back in through a different symbol's resolution check."""
    feed = Feed("sample", SourceError(404, "not found"))
    store.watch("sample", ["AAPL", "MSFT"])
    store.set_retired("AAPL", LAST)
    run(store, feed, only={"AAPL"})
    assert store.watchlist("sample", "AAPL")[0]["finished"]
    feed.calls.clear()
    feed.missing = None
    run(store, feed, only={"MSFT"})
    assert not any(c[0] == "AAPL" for c in feed.calls)
    assert any(c[1] == "resolution" for c in feed.calls)


@pytest.mark.parametrize("missing", [False, True])
def test_an_expired_last_contract_finishes_even_if_the_product_has_not_rolled(store, monkeypatch, missing):
    """The last roll entry may itself be expired. Its final bounded request cannot stop the next contract."""
    class Futures(Feed):
        def bar_pages(self, ticker, start, end, timespan, *args, **kwargs):
            self.calls.append((ticker, timespan, start, end))
            if missing and ticker == "NQV6":
                raise SourceError(404, "contract not found")
            yield [bar(end, timespan)]

    feed = Futures("fake")
    month = date(2026, 10, 1)
    candidates = [(month, ["NQV6"])]
    monkeypatch.setattr(collector, "candidate_contracts", lambda *_: candidates)
    store.watch("fake", ["NQ1!"], "minute", asset="future", source_ticker="NQ")
    store.set_contract("fake", "NQ", "NQV6", month, "ended", LAST, NOW.date())
    store.upsert_bars("fake", "NQV6", "day", 1, [bar(LAST, "day")])
    log = []
    run(store, feed, log=log)
    assert feed.calls == [("NQV6", "minute", LAST - timedelta(days=1), LAST)]
    contract = store.contracts("fake", "NQ")[0]
    assert contract["finished"] and contract["finished_on"] == NOW.date()
    assert contract["finished_reason"] == ("not found" if missing else "history complete")
    collector.scan(feed, store, PLAN, now=NOW, log=log.append)
    candidates.append((date(2026, 12, 1), ["NQZ6"]))
    assert run(store, feed, 7, log).requests_not_sent == 1
    assert [call[0] for call in feed.calls] == ["NQV6", "NQZ6", "NQZ6"]
    assert not store.watchlist("fake")[0]["finished"]
    assert sum("NQV6: finished at fake" in line for line in log) == 1


def test_expired_history_includes_every_watched_rank_and_a_reused_code_starts_fresh(store, monkeypatch):
    """A contract held as second before becoming first needs both intervals. A later decade is another contract."""
    feed = Feed("fake")
    for rank in (1, 2):
        store.watch("fake", [f"NQ{rank}!"], "minute", asset="future", source_ticker="NQ", rank=rank)
    earlier = LAST - timedelta(days=1)
    month = date(2026, 10, 1)
    candidates = [(date(2026, 9, 1), ["NQU6"]), (month, ["NQV6"])]
    monkeypatch.setattr(collector, "candidate_contracts", lambda *_: candidates)
    store.set_contract("fake", "NQ", "NQU6", candidates[0][0], "ended", earlier, NOW.date())
    store.set_contract("fake", "NQ", "NQV6", month, "live", LAST, LAST)
    store.upsert_bars("fake", "NQU6", "day", 1, [{**bar(earlier, "day"), "v": 200}])
    store.upsert_bars("fake", "NQV6", "day", 1, [bar(earlier, "day"), bar(LAST, "day")])
    run(store, feed)
    assert [c for c in feed.calls if c[0] == "NQV6"] == [("NQV6", "minute", earlier - timedelta(days=1), LAST)]
    store.set_contract("fake", "NQ", "NQV6", month, "ended", LAST, NOW.date())
    assert store.contracts("fake", "NQ")[-1]["finished"]
    store.set_contract("fake", "NQ", "NQV6", date(2036, 10, 1), "live", None, date(2036, 9, 1))
    assert not store.contracts("fake", "NQ")[-1]["finished"]


@pytest.mark.parametrize("path", ["icon", "audit", "scan"])
def test_background_checks_observe_the_same_retry_date(store, path):
    """A symbol miss outside the bars pass must not be retried by the next scheduled run that day."""
    class Missing(Feed):
        def bar_pages(self, ticker, *args, **kwargs):
            self.calls.append((ticker, "audit"))
            raise self.missing

        def latest_bar(self, ticker, *args, **kwargs):
            self.calls.append((ticker, "latest"))
            raise self.missing

    feed = Missing("fake", SourceError(404, "not found"))
    feed.listed = listings()
    store.update_directory("fake", "stock", feed.listed, LAST)
    store.watch("fake", ["ELME"], "minute")
    store.upsert_bars("fake", "ELME", "minute", 1, [bar(LAST, "minute")])
    log = []
    if path == "icon":
        collector.fill_directory_icons(feed, store, 10, NOW.date(), log.append)
    elif path == "audit":
        me = FeedProfile("fake", PLAN, frozenset({"stock"}))
        audit.Auditor(feed, store, me, None, NOW, log.append).span(
            "ELME", "minute", day_start_ms(LAST), ms(NOW), "peer", "random")
    else:
        collector.scan(feed, store, PLAN, now=NOW, log=log.append)
    assert store.watchlist("fake")[0]["retry_on"] == NOW.date() + timedelta(days=1)
    run(store, feed)
    assert len(feed.calls) == 1
