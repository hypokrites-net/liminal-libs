"""The auditors (1.64.0): what was fetched is held against what was stored, and every symbol is gone over in turn.

The user, 2026-11-15: "leave the data in cache until an auditor goes over the symbol and checks the data bit by bit to
ensure it was copied successfully, auditors should run if a symbol is updated, or periodically"; "make sure that
auditing goes over all symbols to look for consistency issues or broken connections that fragmented data"; and
2026-11-18: "an auditor plugin, for auditing sources and maintaining the integrity of the feeds".

Two auditors, and what they are held to (`Policy`: the auditor plugin's options, plugin-integrator-auditor; the same
defaults with no plugin installed, so auditing is never off by accident):

**The copy audit** (`audit_pull`). A pull's rows files (storage/pulls.py) are what its writes handed to the database.
Each is read back, its text held against the sha256 kept when it was written, and its rows compared with the feed's
`bars` inside SQLite, every key and every value, by the comparison the write itself uses (`IS`, the rule of
storage/feeds.py's _UPSERT_BAR): the stored form is judged, with the column's own conversions on both sides. A bar
that is stored as the file has it passes. One that a later write replaced passes when the version the file holds is
the one kept as replaced (bar_revisions, replaced at or after this file was stored). A bar of the file that is not
stored at all is put in from the file (`repair`; never one that was moved out as another instrument's:
archived_bars). A bar stored with other values is a finding, nothing stored is overwritten, and the feed is asked
for it again a few at a time (the collector's re-pulls). A pull that passes has its files removed, or kept the days
the policy says; one with a finding keeps them as its evidence. What this proves is that the load from the cache into
the database was exact: not that the feed's data is right (the second-feed audit of audit.py and the sweep look at
that).

**The sweep** (`Sweep`, below): every watched series of every feed in turn, a time budget a run, each under its
symbol's claim.

A bar's values are compared as numbers in their stored form: a float against the float the file's text reads back
to, which is the same float bit for bit but for a negative zero.

**A rows file loaded late** (its run ended between the file and the database: `_load`) is the answer of its own
moment. It puts in what is not stored and replaces only what was stored before it was written; a bar stored since
(the live recorder's, a later run's) is the newer word and stays, and one moved out as another instrument's stays
out. Its audit then takes a bar stored since for what it is, not for a difference.

**One process at a time** audits or recovers a feed's cache (the claim `cache:<feed>`): a feed's run auditing the
pull it just closed, the auditors' process and a run at the cap never read and remove the same files at once. A
pull whose feed is being audited elsewhere is left to that process, or to the next pass.

What "a later write" is rests on the moment each write was stored under, which is this machine's clock. A clock set
back between a write and the one that rightly replaced it can make the replacement look like a difference: the
cost is a finding and one more ask of the feed, never a change to what is stored."""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Callable, Iterator, Mapping

from . import spool
from .sources.plugin import IntegratorPlugin
from .storage import pulls
from .storage.common import busy, own_files, read_only

Log = Callable[[str], None]

# -- the policy: the auditor plugin's options ---------------------------------------------------------------------------
ON_UPDATE, SWEEP_EVERY, SWEEP_MINUTES = "AUDITOR_ON_UPDATE", "AUDITOR_SWEEP_EVERY", "AUDITOR_SWEEP_MINUTES"
ON_MISMATCH, KEEP_DAYS, CACHE_GB, REPULLS = "AUDITOR_ON_MISMATCH", "AUDITOR_KEEP_DAYS", "AUDITOR_CACHE_GB", "AUDITOR_REPULLS"
# Each option's choices, the default first (the Plugins view draws them; the plugin declares them as its own).
CHOICES: dict[str, tuple[str, ...]] = {
    ON_UPDATE: ("on", "off"),
    SWEEP_EVERY: ("24h", "6h", "7d", "off"),
    SWEEP_MINUTES: ("10", "5", "30", "60"),
    ON_MISMATCH: ("repair", "flag"),
    KEEP_DAYS: ("0", "1", "7", "30"),
    CACHE_GB: ("20", "5", "50", "100"),
    REPULLS: ("5", "0", "20"),
}
ABOUT: dict[str, str] = {
    ON_UPDATE: "Audit when a symbol is updated",
    SWEEP_EVERY: "Sweep every",
    SWEEP_MINUTES: "Minutes per sweep run",
    ON_MISMATCH: "On a mismatch",
    KEEP_DAYS: "Keep verified payloads (days)",
    CACHE_GB: "Cache cap (GB)",
    REPULLS: "Re-pulls per sweep",
}
_HOURS = {"24h": 24.0, "6h": 6.0, "7d": 168.0, "off": None}
FORGET_DAYS = 7  # a pull kept past its audit for the sweep (one that was cut off) is forgotten this long after it
TIDY_PULLS = 2000  # pulls whose files `tidy` removes in one call
SHOWN = 5  # of a finding's bars, the first few are kept with it


@dataclass(frozen=True)
class Policy:
    """What the auditors are held to. The defaults are the ones that apply when nothing is set."""

    on_update: bool = True  # the copy audit runs as each pull closes, and after a symbol's fetch
    sweep_hours: float | None = 24.0  # the sweep's interval (None: no periodic sweep)
    sweep_minutes: int = 10  # one sweep run's time
    repair: bool = True  # a bar the cache has and the database has not is put in from the cache
    keep_days: int = 0  # a verified pull's files are kept this long (0: removed at once)
    cap_gb: int = 20  # unverified cache: at the cap, fetching waits for the auditors
    repulls: int = 5  # bars asked of a feed again, a run

    @classmethod
    def of(cls, variables: Mapping[str, str] | None) -> "Policy":
        """The policy the variables say (each one of its CHOICES; unset: its default). ValueError, naming the
        variable and its choices, for a value that is none of them."""
        got: dict[str, str] = {}
        for name, choices in CHOICES.items():
            value = str((variables or {}).get(name) or "").strip().lower() or choices[0]
            if value not in choices:
                raise ValueError(f"{name}={value!r}: one of {', '.join(choices)}")
            got[name] = value
        return cls(on_update=got[ON_UPDATE] == "on", sweep_hours=_HOURS[got[SWEEP_EVERY]],
                   sweep_minutes=int(got[SWEEP_MINUTES]), repair=got[ON_MISMATCH] == "repair",
                   keep_days=int(got[KEEP_DAYS]), cap_gb=int(got[CACHE_GB]), repulls=int(got[REPULLS]))

    def as_dict(self) -> dict:
        return {"onUpdate": self.on_update, "sweepHours": self.sweep_hours, "sweepMinutes": self.sweep_minutes,
                "repair": self.repair, "keepDays": self.keep_days, "capGb": self.cap_gb, "repulls": self.repulls}


_policy = [Policy()]


def set_policy(policy: Policy | None) -> None:
    """This process's policy from here on (a command sets it once it knows its settings, as it sets read-only).
    None: the defaults."""
    _policy[0] = policy if isinstance(policy, Policy) else Policy()


def policy() -> Policy:
    return _policy[0]


def policy_of(settings) -> Policy:
    """The policy of an app's settings: the auditor plugin's own (Settings.plugin), the defaults without it."""
    own = settings.plugin("auditor") if settings is not None and hasattr(settings, "plugin") else None
    return own if isinstance(own, Policy) else Policy()


class AuditorPlugin(IntegratorPlugin):
    """The auditors' plugin (plugin API 2.4): the integrator's, one an app. It holds the auditors' options and
    nothing else (the user, 2026-11-15: "there needs to be a plugin called auditor and it will manage the
    configuration of auditing data"). `options` are the variables and `plan_choices` each one's choices, its default
    first: a page draws them as it draws any plugin's. Its `settings` hook answers the Policy they make (`policy`
    is the contract's reading of them; a value that is none of the choices is a ConfigError, as any setting's is).

    The auditors themselves are the library's (this module) and run whether or not such a plugin is installed:
    without one they keep to the defaults, so auditing is never off because a package is missing."""

    CONTRACT = True
    KIND = "auditor"
    HOOKS = ("scan", "settings")
    ICON = "scales"  # its icon on a page (icons.js)
    NEEDS = ()  # it needs nothing of the machine: it holds the auditors' options alone (liminal_libs.needs, 1.103.0)
    options = tuple(CHOICES)
    plan_choices = CHOICES

    def policy(self, variables: Mapping[str, str]) -> Policy:
        """The Policy the variables make (what a plugin's `settings` answers)."""
        from .config import ConfigError

        try:
            return Policy.of(variables)
        except ValueError as e:
            raise ConfigError(str(e)) from e


CacheFull = spool.CacheFull  # the cache at its cap (the policy's `Cache cap`): fetching waits for the auditors


# -- the copy audit ----------------------------------------------------------------------------------------------------
_KEY = ("ticker", "timespan", "multiplier", "ts")
_VALUES = ("open", "high", "low", "close", "volume", "vwap", "transactions")
_BAR_COLS = ", ".join((*_KEY, *_VALUES))
_TEMP = ("CREATE TEMP TABLE IF NOT EXISTS pull_rows (ticker TEXT NOT NULL, timespan TEXT NOT NULL, multiplier INTEGER "
         "NOT NULL, ts INTEGER NOT NULL, open REAL, high REAL, low REAL, close REAL, volume REAL, vwap REAL, "
         "transactions INTEGER, PRIMARY KEY (ticker, timespan, multiplier, ts)) WITHOUT ROWID")
_ON = " AND ".join(f"{{o}}.{c}=t.{c}" for c in _KEY)
_ON_B = _ON.format(o="b")
_IS = " AND ".join(f"{{o}}.{c} IS t.{c}" for c in _VALUES)
_IS_NOT = " OR ".join(f"b.{c} IS NOT t.{c}" for c in _VALUES)
_T = ", ".join(f"t.{c}" for c in (*_KEY, *_VALUES))
_B = ", ".join(f"b.{c}" for c in _VALUES)
_STEP = {"second": 1_000, "minute": 60_000, "hour": 3_600_000, "day": 86_400_000}
_FILL = "INSERT OR REPLACE INTO temp.pull_rows VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
_BAR_SUMMARY = (f"SELECT COUNT(*), SUM(CASE WHEN b.ts IS NULL THEN 1 ELSE 0 END), "
                f"SUM(CASE WHEN b.ts IS NOT NULL AND ({_IS_NOT}) THEN 1 ELSE 0 END) "
                f"FROM temp.pull_rows t LEFT JOIN bars b ON {_ON_B}")
_BAR_DIFFERS = f"FROM temp.pull_rows t JOIN bars b ON {_ON_B} WHERE ({_IS_NOT})"
_BAR_KEPT = f"EXISTS (SELECT 1 FROM bar_revisions r WHERE {_ON.format(o='r')} AND r.derivation IS NULL AND {_IS.format(o='r')}{{when}})"
_BAR_LATE_AT = " AND NOT (COALESCE(b.stored_at, 0) > ?)"
_BAR_REVISED_AT = f" AND NOT (COALESCE(b.stored_at, 0) > ? AND {_BAR_KEPT.format(when=' AND r.replaced_at >= ?')})"
_BAR_REVISED = f" AND NOT {_BAR_KEPT.format(when='')}"
_BAR_ABSENT = f"FROM temp.pull_rows t WHERE NOT EXISTS (SELECT 1 FROM bars b WHERE {_ON_B})"
_MOVED = f" AND EXISTS (SELECT 1 FROM archived_bars a WHERE {_ON.format(o='a')})"
_NOT_MOVED = f" AND NOT EXISTS (SELECT 1 FROM archived_bars a WHERE {_ON.format(o='a')})"
# A rows file loaded late: what is not stored is put in, what was stored before the file was written is replaced
# (as its run would have), what was stored since stays. `{moved}`: nor is a bar brought back that was moved out.
_LATE = (f"INSERT INTO bars ({_BAR_COLS}, stored_at) SELECT {_T}, ? FROM temp.pull_rows t "
         "WHERE true{moved} ON CONFLICT (ticker, timespan, multiplier, ts) DO UPDATE SET "
         + ", ".join(f"{c}=excluded.{c}" for c in (*_VALUES, "stored_at"))
         + " WHERE (" + " OR ".join(f"bars.{c} IS NOT excluded.{c}" for c in _VALUES)
         + ") AND COALESCE(bars.stored_at, 0) <= excluded.stored_at")
# A trades file (1.82.0: the live recorder's, storage/pulls.py TRADE_COLUMNS) is held against the feed's
# ticks.trades the same way: every key and every value by `IS`, in a table of the same columns and types. A trade
# the file has and the database has not is put in from it, unless the exchange withdrew it since (it is then in
# ticks.archived_trades, where it should be). A trade has no moment of its own write: one stored with other values
# is a difference, except in a file loaded late, where what was stored since is the newer word.
_TKEY = ("ticker", "ts_ns", "seq")
_TVALUES = ("price", "size", "exchange", "conditions", "trade_id", "tape")
_TTEMP = ("CREATE TEMP TABLE IF NOT EXISTS pull_trades (ticker TEXT NOT NULL, ts_ns INTEGER NOT NULL, seq INTEGER "
          "NOT NULL, price REAL NOT NULL, size REAL NOT NULL, exchange INTEGER, conditions TEXT, trade_id TEXT, tape "
          "INTEGER, PRIMARY KEY (ticker, ts_ns, seq)) WITHOUT ROWID")
_TON = " AND ".join(f"{{o}}.{c}=t.{c}" for c in _TKEY)
_TON_B = _TON.format(o="b")
_TIS_NOT = " OR ".join(f"b.{c} IS NOT t.{c}" for c in _TVALUES)
_TT = ", ".join(f"t.{c}" for c in (*_TKEY, *_TVALUES))
_TB = ", ".join(f"b.{c}" for c in _TVALUES)
_TFILL = "INSERT OR REPLACE INTO temp.pull_trades VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
_TRADE_SUMMARY = (f"SELECT COUNT(*), SUM(CASE WHEN b.ts_ns IS NULL THEN 1 ELSE 0 END), "
                  f"SUM(CASE WHEN b.ts_ns IS NOT NULL AND ({_TIS_NOT}) THEN 1 ELSE 0 END) "
                  f"FROM temp.pull_trades t LEFT JOIN ticks.trades b ON {_TON_B}")
_TRADE_DIFFERS = f"FROM temp.pull_trades t JOIN ticks.trades b ON {_TON_B} WHERE ({_TIS_NOT})"
_TRADE_ABSENT = f"FROM temp.pull_trades t WHERE NOT EXISTS (SELECT 1 FROM ticks.trades b WHERE {_TON_B})"
_TWITHDRAWN = f" AND EXISTS (SELECT 1 FROM ticks.archived_trades a WHERE {_TON.format(o='a')})"
_TNOT_WITHDRAWN = f" AND NOT EXISTS (SELECT 1 FROM ticks.archived_trades a WHERE {_TON.format(o='a')})"
_HAS_BAR_SQL = "SELECT 1 FROM bars WHERE ticker=? AND timespan=? AND multiplier=1 AND ts >= ? AND ts < ? LIMIT 1"
_HAS_BAR_TRADED_SQL = ("SELECT 1 FROM bars WHERE ticker=? AND timespan=? AND multiplier=1 "
                       "AND ts >= ? AND ts < ? AND volume > 0 LIMIT 1")
_DAYS_CHUNK = 400
FAILURES = 3  # so many pulls whose audit raised are said one by one in a pass; the rest are counted


def cache_on() -> bool:
    """Whether this process keeps a fetch cache at all: not one that reads only, nor with LIMINAL_FETCH_CACHE=off.
    Where it does not, a feed's run neither settles nor audits what an earlier one left: it writes as before 1.64.0,
    and the auditors' own process takes what waits."""
    return pulls.enabled() and not read_only()


# A feed's cache is one thread's at a time, in one process at a time. The claim (claims.py) keeps processes apart
# and is the same claim to every thread of the process that holds it, so the threads of one process are kept apart
# here: the keys this process's threads hold now, and the claims a release could not give back (a database busy
# just then), which are given back at the next chance instead of staying held for as long as the process lives.
_held_here: set[tuple[str, str]] = set()
_owed: set[tuple[str, str]] = set()
_here = threading.Lock()


def _hold(store, feed: str):
    """Hold `cache:<feed>` for this thread and process; None if unclaimable, False if held elsewhere."""
    from . import claims, collector

    path = collector._claimable(store)
    if path is None:
        return None
    key = (os.path.normcase(os.path.abspath(str(path))), f"cache:{feed}")
    with _here:
        if key in _held_here:
            return False
        _held_here.add(key)
    claim = None
    try:
        _settle_owed(path)
        conn = getattr(store, "conn", None)
        if conn is not None and conn.in_transaction:
            conn.commit()  # claims use their own connection: leave nothing open under it
        claim = claims.take(path, key[1], what="auditing its fetch cache")
    finally:
        if claim is None:
            with _here:
                _held_here.discard(key)
    return (key, claim) if claim is not None else False


def _let_go(store, held) -> None:
    """Release a feed's cache hold; never raises (a failed release is queued in `_owed`)."""
    if not held:
        return
    from . import claims

    key, claim = held
    try:
        claims.release(store.path, claim)
    except (sqlite3.Error, OSError):
        with _here:
            _owed.add(key)
    else:
        with _here:
            _owed.discard(key)
    finally:
        with _here:
            _held_here.discard(key)


def _settle_owed(path) -> None:
    """Release any previously failed cache claim releases on `path` not currently held by a thread."""
    from . import claims

    where = os.path.normcase(os.path.abspath(str(path)))
    with _here:
        owed = [k for k in _owed if k[0] == where]
    for key in owed:
        with _here:
            if key in _held_here:
                continue
            _held_here.add(key)
        try:
            claim = claims.take(path, key[1], what="auditing its fetch cache")
            if claim is not None:
                claims.release(path, claim)
            with _here:
                _owed.discard(key)
        except (sqlite3.Error, OSError):
            pass  # still owed
        finally:
            with _here:
                _held_here.discard(key)


@dataclass
class FileAudit:
    """One rows file held against the database."""

    seq: int
    rows: int = 0
    result: str = "ok"  # ok | repaired | mismatch | damaged
    missing: int = 0  # bars the file has and the database had not
    repaired: int = 0  # of them, put in from the file
    moved: int = 0  # of them, moved out as another instrument's (left alone)
    differing: int = 0  # bars stored with other values, and not as a later write's
    replaced: int = 0  # bars a later write replaced, the file's version kept as replaced
    shown: list = field(default_factory=list)  # the first few differing or missing, as evidence
    why: str = ""


@dataclass
class PullAudit:
    """A pull's audit: what each rows file showed, and what became of its files."""

    pull: str
    feed: str
    ticker: str | None
    result: str = "ok"  # ok | repaired | mismatch
    files: list[FileAudit] = field(default_factory=list)
    loaded_late: int = 0  # rows files loaded by the audit: written, and not in the database when their run ended
    damaged_payloads: int = 0
    removed: int = 0  # files removed

    @property
    def rows(self) -> int:
        return sum(f.rows for f in self.files)

    @property
    def missing(self) -> int:
        return sum(f.missing for f in self.files)

    @property
    def differing(self) -> int:
        return sum(f.differing for f in self.files)

    @property
    def repaired(self) -> int:
        return sum(f.repaired for f in self.files)

    def words(self) -> str:
        """The audit in a line, for a log."""
        who = _who(self.feed, self.ticker)
        if self.result == "ok":
            return f"audit {who}: {self.rows:,} bars of {len(self.files)} cache files match what is stored"
        parts = [f"{self.rows:,} bars of {len(self.files)} cache files"]
        if self.missing:
            repaired = self.repaired
            parts.append(f"{self.missing:,} were not stored" + (
                f" ({repaired:,} put in from the cache)" if self.result != "mismatch" or repaired else ""))
        if self.differing:
            parts.append(f"{self.differing:,} are stored with other values (kept as stored; asked of the feed again)")
        if any(f.result == "damaged" for f in self.files) or self.damaged_payloads:
            parts.append("a cache file is not what was written")
        return f"audit {who}: " + ", ".join(parts)


def _who(feed: str, ticker: str | None) -> str:
    return f"{feed}:{ticker}" if ticker else feed


def _has(conn, table: str, schema: str = "") -> bool:
    master = f"{schema}.sqlite_master" if schema else "sqlite_master"
    return conn.execute(f"SELECT 1 FROM {master} WHERE type='table' AND name=?", (table,)).fetchone() is not None


def _fill_temp(conn, ddl: str, table: str, fill_sql: str, rows: list) -> None:
    conn.execute(ddl)
    with conn:
        conn.execute(f"DELETE FROM temp.{table}")
        # (a key twice in one file: the later row is the one a write stored, and the one kept here)
        conn.executemany(fill_sql, rows)


def _apply_temp(conn, ddl: str, table: str, fill_sql: str, rows: list, sql: str, args: tuple = ()) -> None:
    conn.execute(ddl)
    with conn:
        conn.execute(f"DELETE FROM temp.{table}")
        conn.executemany(fill_sql, rows)
        conn.execute(sql, args)
        conn.execute(f"DELETE FROM temp.{table}")


def _audit_missing(conn, out: FileAudit, absent: str, archive: tuple[str, str], moved_sql: str, not_moved_sql: str,
                   cols: str, order_col: str, fmt, repair_sql: str, repair_args: tuple, repair: bool) -> None:
    has_archive = _has(conn, *archive)
    if has_archive:
        out.moved = conn.execute(f"SELECT COUNT(*) {absent}{moved_sql}").fetchone()[0]
    left = absent + (not_moved_sql if has_archive else "")
    if out.missing > out.moved:
        out.shown.extend(fmt(r) for r in conn.execute(f"SELECT {cols} {left} ORDER BY t.{order_col} LIMIT {SHOWN}"))
        if repair:
            with conn:
                out.repaired = conn.execute(f"{repair_sql} {left}", repair_args).rowcount


def _finish_audit(out: FileAudit) -> FileAudit:
    out.missing -= out.moved
    if out.differing or out.missing > out.repaired:
        out.result = "mismatch"
    elif out.repaired:
        out.result = "repaired"
    return out


def compare(conn, rows: list, stored_at: int | None = None, repair: bool = True, now_ms: int | None = None,
            late: bool = False) -> FileAudit:
    """Bar rows (as a rows file holds them: the key, then the values) held against `bars` on `conn`, a feed's own
    connection: what is missing, what differs, what a later write replaced. With `repair`, the missing are put in.
    `late`: the file was loaded after its run had ended, and left alone whatever was stored since it was written."""
    out = FileAudit(seq=0, rows=len(rows))
    if not rows:
        return out
    _fill_temp(conn, _TEMP, "pull_rows", _FILL, rows)
    count, missing, total_diff = conn.execute(_BAR_SUMMARY).fetchone()
    out.rows, out.missing, total_diff = count, missing or 0, total_diff or 0
    if total_diff:
        if late and stored_at is not None:
            later, args = _BAR_LATE_AT, (int(stored_at),)
        elif _has(conn, "bar_revisions"):
            later, args = (_BAR_REVISED_AT, (int(stored_at), int(stored_at))) if stored_at is not None else (_BAR_REVISED, ())
        else:
            later, args = "", ()
        if later:
            out.differing = conn.execute(f"SELECT COUNT(*) {_BAR_DIFFERS}{later}", args).fetchone()[0]
            out.replaced = total_diff - out.differing
        else:
            out.differing = total_diff
        if out.differing:
            out.shown.extend(
                {"ticker": r[0], "timespan": r[1], "ts": r[3], "cached": list(r[4:11]),
                 "stored": list(r[11:18]), "stored_at": r[18]}
                for r in conn.execute(f"SELECT {_T}, {_B}, b.stored_at {_BAR_DIFFERS}{later} ORDER BY t.ts LIMIT {SHOWN}", args))
    if out.missing:
        at = int(time.time() * 1000) if now_ms is None else int(now_ms)
        _audit_missing(
            conn, out, _BAR_ABSENT, ("archived_bars", ""), _MOVED, _NOT_MOVED, _T, "ts",
            lambda r: {"ticker": r[0], "timespan": r[1], "ts": r[3], "cached": list(r[4:11]), "stored": None},
            f"INSERT INTO bars ({_BAR_COLS}, stored_at) SELECT {_T}, ?", (at,), repair)
    with conn:
        conn.execute("DELETE FROM temp.pull_rows")
    return _finish_audit(out)


def compare_trades(conn, rows: list, repair: bool = True, late: bool = False) -> FileAudit:
    """Trades (as a trades file holds them: TRADE_COLUMNS) held against ticks.trades on `conn`, a feed's own
    connection with its tick file attached (1.82.0): what is missing, what differs. With `repair`, the missing are
    put in, never one the exchange withdrew since. `late`: the file was loaded after its run had ended, and a trade
    stored since with other values is the newer word (counted as replaced, not as a difference)."""
    out = FileAudit(seq=0, rows=len(rows))
    if not rows:
        return out
    _fill_temp(conn, _TTEMP, "pull_trades", _TFILL, rows)
    count, missing, n = conn.execute(_TRADE_SUMMARY).fetchone()
    out.rows, out.missing, n = count, missing or 0, n or 0
    if n:
        if late:
            out.replaced = n
        else:
            out.differing = n
            out.shown.extend(
                {"ticker": r[0], "timespan": "trades", "ts": r[1] // 1_000_000, "ts_ns": r[1], "seq": r[2],
                 "cached": list(r[3:9]), "stored": list(r[9:15])}
                for r in conn.execute(f"SELECT {_TT}, {_TB} {_TRADE_DIFFERS} ORDER BY t.ts_ns LIMIT {SHOWN}"))
    if out.missing:
        _audit_missing(
            conn, out, _TRADE_ABSENT, ("archived_trades", "ticks"), _TWITHDRAWN, _TNOT_WITHDRAWN, _TT, "ts_ns",
            lambda r: {"ticker": r[0], "timespan": "trades", "ts": r[1] // 1_000_000, "ts_ns": r[1], "seq": r[2],
                       "cached": list(r[3:9]), "stored": None},
            f"INSERT OR IGNORE INTO ticks.trades SELECT {_TT}", (), repair)
    with conn:
        conn.execute("DELETE FROM temp.pull_trades")
    return _finish_audit(out)


def _trades_here(store) -> dict:
    """1.109.0 (item 14): {"trades": False} in bars-only mode so trade pulls are skipped by this process."""
    return {} if getattr(store, "ticks_allowed", True) else {"trades": False}


def _ticks_here(store, feed: str) -> bool:
    """Whether this process may open `feed`'s tick file (not in bars-only mode)."""
    fd = store._feed(feed)
    return fd is not None and bool(getattr(fd, "ticks_allowed", False))


def _load(store, pull: dict, files: list[dict], folder) -> int:
    """Load rows files written but never loaded; record series coverage for bars pulls. Returns count loaded."""
    done = 0
    for f in files:
        if f["kind"] not in pulls.ROWS_KINDS or f["loaded_at"] or f["removed_at"]:
            continue
        try:
            header, rows, digest = spool.read_rows(folder / f["name"])
        except (OSError, EOFError, ValueError):
            continue  # not readable: its audit says so
        if digest != f["sha256"] or not rows:
            continue
        feed = f["feed"] or header.get("feed") or pull["feed"]
        if f["kind"] == "trades":  # (1.82.0: the live recorder's; left for a process that opens tick files)
            fd = store._feed(feed, create=True)
            if not getattr(fd, "ticks_allowed", False):
                continue
            fd.attach_ticks()
            withdrawn = _TNOT_WITHDRAWN if _has(fd.conn, "archived_trades", "ticks") else ""
            _apply_temp(fd.conn, _TTEMP, "pull_trades", _TFILL, rows,
                        f"INSERT OR IGNORE INTO ticks.trades SELECT {_TT} FROM temp.pull_trades t WHERE true{withdrawn}")
        else:
            stored = int(f["stored_at"] or header.get("stored_at") or time.time() * 1000)
            conn = store._feed(feed, create=True).conn
            _apply_temp(conn, _TEMP, "pull_rows", _FILL, rows,
                        _LATE.format(moved=_NOT_MOVED if _has(conn, "archived_bars") else ""), (stored,))
            step = _STEP.get(pull.get("timespan") or "")
            if pull["kind"] in ("bars", "download", "recheck") and pull.get("ticker") and step and f["lo_ms"] is not None:
                store.add_coverage(feed, pull["ticker"], pull["timespan"], int(f["lo_ms"]), int(f["hi_ms"]) + step)
        store.pull_file_loaded(pull["id"], f["seq"], late=True)
        store._wrote()
        done += 1
    return done


def _remove(store, pull: dict, files: list[dict], folder) -> int:
    """Remove a pull's remaining files and its folder when empty. Returns files removed."""
    there = [f for f in files if not f["removed_at"]]
    gone: list[int] = []
    for f in there:
        try:
            os.unlink(folder / f["name"])
        except FileNotFoundError:
            pass
        except OSError:
            continue
        gone.append(f["seq"])
    if gone:
        store.pull_files_removed(pull["id"], gone)
    if len(gone) == len(there):
        shutil.rmtree(folder, ignore_errors=True)
    return len(gone)


def audit_pull(store, pull, policy_: Policy | None = None, log: Log | None = None) -> PullAudit | None:
    """One pull audited (see the module's words): a closed pull not audited yet, by its id or its row. None for one
    that is not there, still open, audited already, in a process that reads only, or while another process audits
    its feed's cache (it is that process's to take, or the next pass's)."""
    with_ = policy_ or policy()
    row = store.pull(pull) if isinstance(pull, str) else pull
    if row is None or row["state"] == "open" or row["audit"] is not None or read_only():
        return None
    held = _hold(store, row["feed"])
    if held is False:
        return None
    try:
        row = store.pull(row["id"])  # as it stands now: the process that just let go may have audited it
        if row is None or row["state"] == "open" or row["audit"] is not None:
            return None
        return _audit(store, row, with_, log)
    finally:
        _let_go(store, held)


def _audit_rows_file(store, row: dict, f: dict, folder, with_: Policy, preloaded: dict, last_seq: dict,
                     max_trade_seq: int) -> FileAudit:
    """Audit one rows or trades file against its feed's database."""
    seq = f["seq"]
    cached = preloaded.pop(seq, None)
    if isinstance(cached, BaseException):
        return FileAudit(seq=seq, result="damaged", why=f"{type(cached).__name__}: {cached}"[:200])
    try:
        header, rows, digest = spool.read_rows(folder / f["name"]) if cached is None else cached
    except (OSError, EOFError, ValueError) as e:
        return FileAudit(seq=seq, result="damaged", why=f"{type(e).__name__}: {e}"[:200])
    if digest != f["sha256"]:
        return FileAudit(seq=seq, result="damaged", why="its text is not the one written (sha256)")
    if not f["loaded_at"]:
        return FileAudit(seq=seq, result="damaged", why="its rows were never loaded")
    feed = f["feed"] or header.get("feed") or row["feed"]
    is_trades = f["kind"] == "trades"
    conn = store._ticks(feed) if is_trades else store._bars(feed)
    if conn is None:
        return FileAudit(seq=seq, rows=len(rows), result="mismatch", missing=len(rows),
                         why="its feed has no tick file" if is_trades else "its feed has no file")
    if is_trades:
        held = [r for r in rows if last_seq.get((r[0], r[1], r[2])) == seq] if last_seq and seq != max_trade_seq else rows
        got = compare_trades(conn, held, repair=with_.repair, late=bool(f["late"]))
    else:
        got = compare(conn, rows, stored_at=f["stored_at"], repair=with_.repair, late=bool(f["late"]))
    got.seq = seq
    if got.repaired:
        store._wrote()
    return got


def _audit(store, row: dict, with_: Policy, log: Log | None) -> PullAudit | None:
    """audit_pull's work, the feed's cache held."""
    folder = store.pull_folder(row)
    if folder is None:
        return None
    out = PullAudit(row["id"], row["feed"], row["ticker"])
    files = store.pull_files(row["id"])
    trades = [f for f in files if f["kind"] == "trades" and not f["removed_at"]]
    if any(not _ticks_here(store, f["feed"] or row["feed"]) for f in trades):
        return None  # bars-only mode: left for the live recorder
    out.loaded_late = _load(store, row, files, folder)
    if out.loaded_late:
        files = store.pull_files(row["id"])
        trades = [f for f in files if f["kind"] == "trades" and not f["removed_at"]]
    # Each trades file is held only to keys no later file of the same pull holds (single pass, no double read).
    last_seq: dict[tuple, int] = {}
    preloaded: dict[int, object] = {}
    max_trade_seq = -1
    if len(trades) > 1:
        for f in sorted(trades, key=lambda f: f["seq"]):
            seq = max_trade_seq = f["seq"]
            try:
                loaded = spool.read_rows(folder / f["name"])
            except (OSError, EOFError, ValueError) as e:
                preloaded[seq] = e
                continue
            preloaded[seq] = loaded
            try:
                keys = {(r[0], r[1], r[2]) for r in loaded[1]}
            except (IndexError, TypeError):
                pass
            else:
                for k in keys:
                    last_seq[k] = seq
    active = [f for f in files if not f["removed_at"]]
    for f in active:
        if f["kind"] == "payload":
            try:
                sound = spool.payload_sha256(folder / f["name"]) == f["sha256"]
            except (OSError, EOFError, ValueError):
                sound = False
            out.damaged_payloads += not sound
            store.pull_file_audited(row["id"], f["seq"], "ok" if sound else "damaged")
            continue
        one = _audit_rows_file(store, row, f, folder, with_, preloaded, last_seq, max_trade_seq)
        out.files.append(one)
        store.pull_file_audited(row["id"], f["seq"], one.result, one.missing, one.differing)
    bad = any(f.result in ("mismatch", "damaged") for f in out.files)
    out.result = "mismatch" if bad or out.damaged_payloads else "repaired" if out.repaired else "ok"
    _find(store, row, out)
    store.pull_audited(row["id"], out.result, "" if out.result == "ok" else out.words()[:400])
    if out.result != "mismatch":
        store.cache_verified(pulls=1, files=len(active), rows=out.rows,
                             size=sum(int(f["bytes"] or 0) for f in active), repaired=out.repaired)
        if with_.keep_days <= 0:
            out.removed = _remove(store, row, files, folder)
            _forget(store, row)
    if log is not None and (out.result != "ok" or out.loaded_late):
        warn = getattr(log, "warn", None) if out.result == "mismatch" else None
        (warn if callable(warn) else log)(
            out.words() + (f"; {out.loaded_late} cache files were loaded late" if out.loaded_late else ""))
    return out


def _forget(store, row: dict) -> bool:
    """Forget a complete pull once all its files are removed (cut pulls stay for Sweep._cut_pulls)."""
    if row["state"] != "complete" or any(not f["removed_at"] for f in store.pull_files(row["id"])):
        return False
    return bool(store.pull_drop(row["id"]))


def _find(store, row: dict, out: PullAudit) -> None:
    """Record a pull's missing, differing, or damaged-file findings."""
    where = (row["feed"], row["ticker"], row["timespan"], row.get("start_ms"), row.get("end_ms"))
    missing, differing, repaired = out.missing, out.differing, out.repaired
    shown = [s for f in out.files for s in f.shown]
    if missing:
        store.finding_put("copy-missing", *where, pull=row["id"], count=missing,
                          state="repaired" if repaired >= missing else "open",
                          detail={"repaired": repaired, "first": [s for s in shown if s["stored"] is None][:SHOWN]})
    if differing:
        store.finding_put("copy-differs", *where, pull=row["id"], count=differing,
                          detail={"first": [s for s in shown if s["stored"] is not None][:SHOWN]})
    damaged = [f for f in out.files if f.result == "damaged"]
    if damaged or out.damaged_payloads:
        store.finding_put("cache-file", *where, pull=row["id"], count=len(damaged) + out.damaged_payloads,
                          detail={"rows files": [{"seq": f.seq, "why": f.why} for f in damaged][:SHOWN],
                                  "payloads": out.damaged_payloads})


def audit_pulls(store, feed: str | None = None, ticker: str | None = None, policy_: Policy | None = None,
                log: Log | None = None, budget_s: float | None = None, kind: str | None = None) -> list[PullAudit]:
    """Every closed pull not audited yet (of a feed, of a symbol, of a kind), the oldest first, for at most
    `budget_s`. A pull whose audit raises (a feed's file that cannot be read, rows that will not be taken) is said
    and left for a later pass, and the ones after it are audited all the same, however many fail: no pull holds up
    the rest, which would fill the cache to its cap behind it. A database that is busy fails them all, each after
    its wait: that ends the pass. The first FAILURES are said one by one, the rest counted. 1.109.0: in a process
    that may not open tick files, the pulls with trades files (the live recorder's to audit) are not asked for, so
    a pile of them never hides the pulls it can audit (_trades_here)."""
    began = time.monotonic()
    out: list[PullAudit] = []
    if read_only() or pulls.cache_dir(store) is None or not hasattr(store, "pulls"):
        return out  # (a store in memory, or a stand-in for one, keeps no pulls)
    asked = {**({"kind": kind} if kind else {}), **_trades_here(store)}
    waiting = [p for p in reversed(store.pulls(feed=feed, ticker=ticker, audited=False, limit=5000, **asked))
               if p["state"] != "open"]
    failed = 0
    for row in waiting:
        if budget_s is not None and time.monotonic() - began >= budget_s:
            break
        try:
            got = audit_pull(store, row, policy_, log)
        except (sqlite3.Error, OSError, ValueError, TypeError) as e:
            failed += 1
            if log is not None and failed <= FAILURES:
                log(f"audit {_who(row['feed'], row['ticker'])}: a pull's audit is left for later ({type(e).__name__}: {e})"[:300])
            if busy(e):
                break  # not this pull's trouble: the next would wait as long, and fail the same
            continue
        if got is not None:
            out.append(got)
    if log is not None and failed > FAILURES:
        log(f"audit: {failed - FAILURES} more pulls' audits are left for later")
    return out


def recover(store, feed: str | None = None, log: Log | None = None) -> int:
    """The pulls left open by a run that is gone (a crash, a machine switched off): each rows file in its folder is
    entered in the ledger if it is not, its rows loaded if they were not (without asking the feed again: `_load`),
    and the pull closed as cut. One whose process is still at work is left to it, and so is every pull open in this
    process, on whatever thread (pulls.live): only what an earlier pass of this process left is its own to close.
    A feed whose cache another process is on is left to that process. Returns the pulls closed."""
    from . import claims

    if read_only() or pulls.cache_dir(store) is None or not hasattr(store, "pulls"):
        return 0
    held = store.pulls(feed=feed, state="open", limit=5000)
    if not held:
        return 0
    live = pulls.live()
    gone = claims.gone(store.conn, {(p["instance"], p["pid"]) for p in held}, own_files=own_files(store.path))
    closed = 0
    holds: dict[str, object] = {}
    try:
        for row in held:
            if (row["instance"], row["pid"]) not in gone or row["id"] in live:
                continue
            if row["feed"] not in holds:
                holds[row["feed"]] = _hold(store, row["feed"])
            if holds[row["feed"]] is False:
                continue
            row = store.pull(row["id"])  # as it stands now
            if row is None or row["state"] != "open":
                continue
            closed += _recover(store, row, log)
    finally:
        for one in holds.values():
            _let_go(store, one)
    return closed


def _recover(store, row: dict, log: Log | None) -> int:
    """recover's work on one pull, its feed's cache held. Returns 1."""
    folder = store.pull_folder(row)
    entered = store.pull_files(row["id"])
    known = {f["name"] for f in entered}
    last = max([f["seq"] for f in entered] or [0])
    for path in sorted(folder.glob("*" + spool.ROWS_SUFFIX)) if folder.is_dir() else ():
        if path.name in known:
            continue
        try:
            header, rows, digest = spool.read_rows(path)
        except (OSError, EOFError, ValueError):
            continue
        if not rows:
            continue
        number = int(header.get("seq") or 0)  # (a rows file says which of its pull's files it is)
        if not number:
            last += 1
            number = last
        times = pulls.row_times(header.get("table") or "bars", rows)  # (a trades file's: its trades' times)
        store.pull_file_known(row["id"], number, spool.Written(path.name, path.stat().st_size, digest, len(rows)),
                              header, (min(times), max(times)))
    loaded = _load(store, row, store.pull_files(row["id"]), folder)
    since = f"; {loaded} cache files loaded since" if loaded else ""
    store.pull_cut(row["id"], "its run ended without closing it" + since)
    if log is not None:
        log(f"cache {_who(row['feed'], row['ticker'])}: a pull left open by a run that is gone was closed" + (
            f", {loaded} of its cache files loaded without asking the feed again" if loaded else ""))
    return 1


def room(store, policy_: Policy | None = None, log: Log | None = None) -> None:
    """Before a new pull: the unverified cache is under its cap. At the cap, what waits is audited at once; still at
    the cap after that (pulls open elsewhere, or findings that are not files' to settle): CacheFull. A process that
    caches nothing (LIMINAL_FETCH_CACHE=off, a copy that reads only, a store in memory) keeps no cap: what an
    earlier run left on disk never stops its fetching."""
    with_ = policy_ or policy()
    if not cache_on() or pulls.cache_dir(store) is None or not _over(store, with_):
        return
    try:
        audit_pulls(store, policy_=with_, log=log)
    except (sqlite3.Error, OSError):
        pass  # (what could not be audited just now is counted below all the same)
    why = _over(store, with_)
    if why:
        raise CacheFull(why)


def _over(store, with_: Policy) -> str:
    """Reason the cache is at its cap, or "" while under cap (or unreadable). Bars-only excludes trades (1.109.0)."""
    counted = getattr(store, "cache_bytes", None)
    if not callable(counted):
        return ""
    try:
        held = counted(**_trades_here(store))
    except sqlite3.Error:
        return ""
    if held < with_.cap_gb * 2**30:
        return ""
    return (f"the fetch cache holds {held / 2**30:.1f} GB not audited yet (its cap: {with_.cap_gb} GB): "
            "fetching waits for the auditors")


def _audit_closed(store, one: pulls.Pull, feed: str, with_: Policy, log: Log | None, errors: tuple) -> PullAudit | None:
    if not one.made or not with_.on_update:
        return None
    try:
        return audit_pull(store, one.id, with_, log)
    except errors as e:
        if log is not None:
            log(f"cache {feed}: a pull's audit is left for later ({type(e).__name__}: {e})")
        return None


@contextmanager
def pull(store, feed: str, kind: str, log: Log | None = None, **facts) -> Iterator[pulls.Pull]:
    """A pull open for the block (storage/pulls.py: pulling), audited as it closes when the policy says so (`Audit
    when a symbol is updated`). An audit that cannot run then (a database busy) is left to the next one. The cap is
    looked at before it opens and again as it grows (Pull.room): at the cap it ends there, cut, and what it loaded
    is audited like any pull's."""
    with_ = policy()
    room(store, with_, log)
    one = None
    try:
        with pulls.pulling(store, feed, kind, **facts) as one:
            if getattr(one, "spools", False):
                one.limit = lambda: _over(store, with_)
            yield one
    finally:
        if one is not None:
            _audit_closed(store, one, feed, with_, log, (sqlite3.Error, OSError))


def held_open(store, feed: str, kind: str, log: Log | None = None, **facts) -> pulls.Pull | None:
    """A pull its caller holds open across many calls (1.82.0: the live recorder's minute of a stream's trades,
    written flush by flush): entered for each write with spool.opened, ended with `end`. The cap is looked at
    before it opens (spool.CacheFull at it) and as it grows, as for `pull`. None where nothing is cached
    (LIMINAL_FETCH_CACHE=off, a process that reads only, a store in memory or a stand-in for one): the caller
    writes as before."""
    if not cache_on() or pulls.cache_dir(store) is None or not callable(getattr(store, "pull_open", None)):
        return None
    with_ = policy()
    room(store, with_, log)
    one = store.pull_open(feed, kind, **facts)
    if one.spools:
        one.limit = lambda: _over(store, with_)
    return one


def end(store, one: pulls.Pull, state: str = "complete", note: str = "", log: Log | None = None) -> PullAudit | None:
    """A pull held open (held_open) ended, and audited as it closes when the policy says so, as `pull` does. An
    audit that cannot run then (a database busy) is left to the next pass."""
    pulls._close(one, state, note)
    return _audit_closed(store, one, one.feed, policy(), log, (sqlite3.Error, OSError, ValueError, TypeError))


def tidy(store, policy_: Policy | None = None, now: datetime | None = None) -> dict:
    """The cache kept in order: the files of verified pulls whose keeping time is over removed (and those a
    removal could not take the first time), the pulls then forgotten, and the ones kept for the sweep forgotten
    FORGET_DAYS after their audit. At most TIDY_PULLS pulls a call, the oldest first. Returns {"removed",
    "forgotten"}."""
    with_ = policy_ or policy()
    at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    removed = forgotten = 0
    for row in store.pulls_kept_before(at - timedelta(days=with_.keep_days), TIDY_PULLS):
        files = [f for f in store.pull_files(row["id"]) if not f["removed_at"]]
        removed += _remove(store, row, files, store.pull_folder(row))
        forgotten += _forget(store, row)
    return {"removed": removed, "forgotten": forgotten + store.pulls_forget(at - timedelta(days=FORGET_DAYS))}


# -- the sweep -----------------------------------------------------------------------------------------------------------
CURSOR_KEY = "audit:sweep:cursor"  # where the round stands: the series gone over last ("feed\tTICKER")
ROUND_KEY = "audit:sweep:round"  # how many times every series has been gone over
LAST_KEY = "audit:sweep:last"  # the last run, as JSON, for the auditor's page
DAY_MS = 86_400_000
SETTLE_MS = 3 * DAY_MS  # a day this recent is not judged: its bars may still be on their way
MONTH_MS = 31 * DAY_MS
MONTH_ROWS = 60_000  # a month is read whole for its rules only below this many bars (a month of seconds is not)
BASES = ("second", "minute", "day")  # the frames a feed sends; the others are built here
STORAGE_RULES = ("duplicate", "malformed", "missing", "out_of_session")  # of data.py's rules, those kept as findings
HOLE_KINDS = ("hole", "empty-span")
# What 1.64.0 took for an empty span's evidence. It is none: the ledger holds the time before a ticker existed, and
# rightly nothing is there (1.64.1; the first sweep of the user's data found 56 such spans and nothing else).
LEDGER_ONLY = "the ledger says it is held"


def _mismatches(audited) -> int:
    """Count audited pulls whose result is 'mismatch' (1.118.2)."""
    return sum(1 for a in audited if getattr(a, "result", "") == "mismatch")


@dataclass
class Visit:
    """One series gone over by the sweep."""

    feed: str
    ticker: str
    pulls: int = 0  # of its pulls, audited now
    days: int = 0  # session days looked at
    holes: int = 0  # holes found now (with evidence that bars should be there)
    absent: int = 0  # holes the feed was asked for again and has nothing for: remembered, not asked again
    closed: int = 0  # findings that are no longer so
    rules: int = 0  # bars a storage rule caught in the month read
    skipped: str = ""
    mismatch: int = 0  # 1.118.2: of its pulls audited now, those that did not match (the T41 verify's not-blocking 5)


class Sweep:
    """Every watched series of every feed in turn, a time budget a run, each under its symbol's claim (the user:
    "make sure that auditing goes over all symbols to look for consistency issues or broken connections that
    fragmented data").

    A series' visit: its pulls not audited yet are audited; a pull that was cut off is kept as a finding until the
    span it asked is held; for each frame the feed sends (second, minute, day), every session day inside a span the
    coverage ledger says the feed holds is looked for in its bars, and the month the round has come to is read whole
    and put to data.py's rules (assess, integrity).

    A day without a single bar is a **hole** only with evidence that bars should be there that very day (1.77.0: a
    run of missing days is never judged by evidence elsewhere in it): the feed's own daily bar of that day shows it
    traded (or its own finer bars do, for a missing daily bar), another feed of the same market
    holds bars that day, the feed's ticks do, or a pull that was cut off covers it. A thin stock's quiet days and a
    market's closed hours are no holes. A span said to be held that holds no bar at all is an **empty span**, and a
    finding by the same rule: only with evidence that bars should be there. The ledger's word is no such evidence:
    it holds the time before a company took its ticker too, and nothing is there to be had (1.64.1). Both are
    asked of the feed again by its next run, a few a run (the collector's re-pulls: `repulls`); one asked again
    and still empty is **absent**, remembered and not asked a third time. Nothing is ever deleted or overwritten
    here, and coverage is never withdrawn."""

    def __init__(self, store, feeds: Mapping | None = None, policy_: Policy | None = None, log: Log | None = None,
                 now_ms: int | None = None, data_for: Callable | None = None, clock: Callable[[], float] = time.monotonic):
        self.store, self.feeds, self.policy = store, dict(feeds or {}), policy_ or policy()
        self.log = log or (lambda _line: None)
        self.now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
        self._data_for = data_for or _data_for
        self.clock = clock

    # -- a run ---------------------------------------------------------------------------------------------------
    def run(self, budget_s: float | None = None, only: set | None = None, stop=None) -> dict:
        """One run: what waits in the cache first, then the series in turn from where the last run stopped, for
        `budget_s` (the policy's minutes). `only`: these (feed, ticker) alone, out of turn (an audit asked for a
        symbol). Returns the run in numbers, kept for the page too (LAST_KEY)."""
        store, began = self.store, self.clock()
        budget = self.policy.sweep_minutes * 60.0 if budget_s is None else float(budget_s)
        now_dt = datetime.fromtimestamp(self.now_ms / 1000, timezone.utc)
        out = {"at": now_dt.isoformat(timespec="seconds"),
               "series": 0, "pulls": 0, "mismatch": 0, "days": 0, "holes": 0, "absent": 0, "closed": 0, "rules": 0,
               "skipped": 0,
               "complete": False, "only": sorted(f"{f}:{t}" for f, t in only) if only else None}
        if read_only():
            out["note"] = "this copy reads only: nothing is audited from here"
            return out
        recover(store, None, self.log)
        audited = audit_pulls(store, policy_=self.policy, log=self.log, budget_s=budget / 4)
        out["pulls"] += len(audited)
        out["mismatch"] += _mismatches(audited)
        out["closed"] += self._ledger_only()
        rows = [r for r in store.watchlist() if only is None or (r["source"], r["ticker"]) in only]
        last = (rows[-1]["source"], rows[-1]["ticker"]) if rows else None  # the end of the line, in its order
        if only is None and rows:
            cursor = tuple((store.kv_get(CURSOR_KEY) or "\t").split("\t", 1))
            start = next((i for i, r in enumerate(rows) if (r["source"], r["ticker"]) > cursor), 0)
            rows = rows[start:] + rows[:start]
        done = 0
        for row in rows:
            if self.clock() - began >= budget:
                break
            if stop is not None and stop():  # 1.87.0: the cursor keeps its place; the rest at the next run
                out["stopped"] = True
                break
            visit = self.series(row)
            done += 1
            for name in ("pulls", "mismatch", "days", "holes", "absent", "closed", "rules"):
                out[name] += getattr(visit, name, 0)  # (1.118.2: a visit of before, without `mismatch`, counts none)
            out["skipped"] += 1 if visit.skipped else 0
            if only is None:
                store.kv_set(CURSOR_KEY, f"{row['source']}\t{row['ticker']}")
                if (row["source"], row["ticker"]) == last:  # every series has had its turn: the round is whole,
                    store.kv_set(ROUND_KEY, str(self.round() + 1))  # however many runs it took
        out["series"] = done
        out["complete"] = done == len(rows)  # this run went over everything it was to
        kept = tidy(store, self.policy, now_dt)
        out.update(seconds=round(self.clock() - began, 1), round=self.round(), removed=kept["removed"],
                   forgotten=kept["forgotten"], watched=len(rows) if only is None else None)
        if only is None:
            store.kv_set(LAST_KEY, json.dumps(out))
        return out

    def round(self) -> int:
        try:
            return int(self.store.kv_get(ROUND_KEY) or 0)
        except ValueError:
            return 0

    def _ledger_only(self) -> int:
        """Re-judge 1.64.0 empty-span findings kept on the ledger's word alone; close those with no evidence."""
        store, closed = self.store, 0
        for f in store.findings(kind="empty-span", limit=5000):
            if f["state"] not in ("open", "asked") or (f.get("detail") or {}).get("evidence") != LEDGER_ONLY:
                continue
            why = ""
            try:
                watched = store.watchlist(f["feed"], f["ticker"])
                conn = store._bars(f["feed"])
                if watched and conn is not None and f["timespan"] and f["start_ms"] is not None:
                    cut = [p for p in store.pulls(feed=f["feed"], ticker=f["ticker"], state="cut", limit=500)
                           if p["start_ms"] is not None and p["end_ms"] is not None and p["timespan"]]
                    why = self._evidence(conn, watched[0], f["timespan"], f["start_ms"], f["end_ms"], cut)
            except (sqlite3.Error, OSError, ValueError) as e:
                self.log(f"audit {f['feed']}:{f['ticker']}: an empty span is judged again next run ({type(e).__name__}: {e})"[:300])
                continue
            if why:
                store.finding_set(f["id"], f["state"], detail={**f["detail"], "evidence": why})
            else:
                store.finding_set(f["id"], "closed", detail={**f["detail"], "evidence": "",
                                                             "settled": "nothing says bars should be there"})
                closed += 1
        if closed:
            self.log(f"audit: {closed} empty spans kept on the ledger's word alone are closed: nothing says bars should "
                     "be there (the time before a ticker existed)")
        return closed

    # -- a series ------------------------------------------------------------------------------------------------
    def series(self, row: dict) -> Visit:
        """One series gone over, its symbol claimed meanwhile (held by another installation: left for the next run)."""
        from . import collector

        store, feed, ticker, asset = self.store, row["source"], row["ticker"], row.get("asset") or "stock"
        visit = Visit(feed, ticker)
        claim = collector.take_symbol(store, asset, ticker, "the auditors")
        if claim is collector.ELSEWHERE:
            visit.skipped = "another installation is working on it"
            return visit
        try:
            audited = audit_pulls(store, feed=feed, ticker=ticker, policy_=self.policy, log=self.log)
            visit.pulls, visit.mismatch = len(audited), _mismatches(audited)
            cut = self._cut_pulls(feed, ticker, visit)
            data = self._data_for(feed, asset)
            conn = store._bars(feed)
            if data is None or conn is None or asset == "future":  # (a future's days are its contracts': not judged here)
                return visit
            exchange = row.get("exchange") if asset == "stock" else None
            for timespan in BASES:
                spans = store.coverage(ticker, timespan, source=feed, received_only=True).get(feed, [])
                if not spans:
                    continue
                self._days(conn, row, timespan, spans, data, exchange, cut, visit)
                self._month(conn, row, timespan, spans, data, exchange, visit)
        except (sqlite3.Error, OSError, ValueError) as e:  # this series' own trouble: said, and the round goes on
            visit.skipped = f"{type(e).__name__}: {e}"[:200]
            self.log(f"audit {feed}:{ticker}: left for the next round ({visit.skipped})")
        finally:
            collector.give_symbol(store, claim)
        return visit

    def _cut_pulls(self, feed: str, ticker: str, visit: Visit) -> list[dict]:
        """Reconcile cut-pull findings against coverage (closing held ones) and return those still uncovered."""
        store, still = self.store, []
        cut = store.pulls(feed=feed, ticker=ticker, state="cut", limit=500)
        known = {p["id"] for p in cut}
        held_by_ts: dict[str, list[tuple[int, int]]] = {}

        def is_whole(ts: str, start: int, end: int) -> bool:
            if ts not in held_by_ts:
                held_by_ts[ts] = _joined(store.coverage(ticker, ts, source=feed, include_none=True).get(feed, []))
            return any(a <= start and b >= end for a, b in held_by_ts[ts])

        by_pull: dict[str | None, list[dict]] = {}
        for f in store.findings(feed=feed, ticker=ticker, kind="cut-pull"):
            by_pull.setdefault(f["pull"], []).append(f)
            if f["state"] == "closed" or f["pull"] in known or f["start_ms"] is None or f["end_ms"] is None or not f["timespan"]:
                continue
            if is_whole(f["timespan"], f["start_ms"], f["end_ms"]):
                store.finding_set(f["id"], "closed")
                visit.closed += 1
            else:
                still.append({"id": f["pull"], "timespan": f["timespan"], "start_ms": f["start_ms"], "end_ms": f["end_ms"]})
        for p in cut:
            if p["start_ms"] is None or p["end_ms"] is None or not p["timespan"]:
                continue
            was = by_pull.get(p["id"], ())
            if is_whole(p["timespan"], p["start_ms"], p["end_ms"]):
                for f in was:
                    if f["state"] != "closed":
                        store.finding_set(f["id"], "closed")
                        visit.closed += 1
                if p["audit"] in ("ok", "repaired") and not any(not f["removed_at"] for f in store.pull_files(p["id"])):
                    store.pull_drop(p["id"])
            else:
                still.append(p)
                if not was:
                    store.finding_put("cut-pull", feed, ticker, p["timespan"], p["start_ms"], p["end_ms"], pull=p["id"],
                                      detail={"why": p["note"], "kind": p["kind"]})
        return still

    @staticmethod
    def _has_bar(conn, ticker: str, timespan: str, lo: int, hi: int, traded: bool = False) -> bool:
        return conn.execute(_HAS_BAR_TRADED_SQL if traded else _HAS_BAR_SQL,
                            (ticker, timespan, int(lo), int(hi))).fetchone() is not None

    @staticmethod
    def _missing_days(conn, ticker: str, timespan: str, days: list[int]) -> list[int]:
        """Days in `days` without any bar in [d, d + DAY_MS), batched to avoid one SQLite call per day."""
        if len(days) <= 1:
            return [d for d in days if not Sweep._has_bar(conn, ticker, timespan, d, d + DAY_MS)]
        out: list[int] = []
        for i in range(0, len(days), _DAYS_CHUNK):
            chunk = days[i:i + _DAYS_CHUNK]
            sql = (f"WITH want(d) AS (VALUES {','.join(['(?)'] * len(chunk))}) SELECT d FROM want WHERE NOT EXISTS "
                   f"(SELECT 1 FROM bars WHERE ticker=? AND timespan=? AND multiplier=1 AND ts >= d AND ts < d + {DAY_MS})")
            out.extend(r[0] for r in conn.execute(sql, (*chunk, ticker, timespan)))
        return out

    def _evidence_ctx(self, row: dict, timespan: str, cut: list[dict]) -> tuple[list[dict], list[tuple[str, object]], bool]:
        from .coverage import same_market

        feed, asset = row["source"], row.get("asset") or "stock"
        cut_ts = [p for p in cut if p["timespan"] == timespan]
        peers = [(other, theirs) for other in self.feeds
                 if other != feed and same_market(self.feeds, other, feed, asset)
                 and (theirs := self.store._bars(other)) is not None]
        held = self.store._feed(feed)
        return cut_ts, peers, bool(held is not None and held.has_ticks())

    def _evidence(self, conn, row: dict, timespan: str, lo: int, hi: int, cut: list[dict], *, _ctx=None) -> str:
        """Why bars should be in [lo, hi) of the series, in a few words; "" when nothing says so."""
        ticker = row["ticker"]
        if timespan == "day":
            if self._has_bar(conn, ticker, "minute", lo, hi) or self._has_bar(conn, ticker, "second", lo, hi):
                return "its own finer bars are there"
        elif self._has_bar(conn, ticker, "day", lo, hi, traded=True):
            return "its own daily bar shows it traded"
        cut_ts, peers, has_ticks = self._evidence_ctx(row, timespan, cut) if _ctx is None else _ctx
        if any(p["start_ms"] < hi and p["end_ms"] > lo for p in cut_ts):
            return "a pull that was cut off"
        for other, theirs in peers:
            if theirs.execute("SELECT 1 FROM bars WHERE ticker=? AND ts >= ? AND ts < ? LIMIT 1",
                              (ticker, lo, hi)).fetchone():
                return f"{other} holds bars there"
        if has_ticks and conn.execute(
                "SELECT 1 FROM ticks.trades WHERE ticker=? AND ts_ns >= ? AND ts_ns < ? LIMIT 1",
                (ticker, lo * 1_000_000, hi * 1_000_000)).fetchone():
            return "its own ticks are there"
        return ""

    @staticmethod
    def _runs(missing: list[int], days: list[int]) -> list[list[int]]:
        """The missing days in runs of session days next to each other (`days`: every session day, in order)."""
        place = {d: i for i, d in enumerate(days)}
        out: list[list[int]] = []
        prev = -2
        for d in missing:
            pos = place[d]
            if pos == prev + 1:
                out[-1].append(d)
            else:
                out.append([d])
            prev = pos
        return out

    def _witnessed(self, conn, row: dict, timespan: str, days: list[int], cut: list[dict]) -> list[tuple[list[int], str]]:
        """Split a run of missing session days into sub-runs where each day has its own witness (1.77.0)."""
        if not days:
            return []
        ctx = self._evidence_ctx(row, timespan, cut)
        whole = self._evidence(conn, row, timespan, days[0], days[-1] + DAY_MS, cut, _ctx=ctx)
        if not whole:
            return []
        if len(days) == 1:
            return [(days, whole)]
        out: list[tuple[list[int], str]] = []
        run: list[int] = []
        whys: list[str] = []
        for d in (*days, None):
            why = self._evidence(conn, row, timespan, d, d + DAY_MS, cut, _ctx=ctx) if d is not None else ""
            if why:
                run.append(d)
                if why not in whys:
                    whys.append(why)
            elif run:
                out.append((run, "; ".join(whys)))
                run, whys = [], []
        return out

    def _days(self, conn, row: dict, timespan: str, spans: list, data, exchange, cut: list[dict], visit: Visit) -> None:
        """Check session days in covered spans for missing bars, update existing findings, and record witnessed holes."""
        store, feed, ticker = self.store, row["source"], row["ticker"]
        horizon = self.now_ms - SETTLE_MS
        runs: list[tuple[list[int], str]] = []  # (the days, kind)
        for a, b in spans:
            b = min(b, horizon)
            days = [int(d) for d in data.slots("day", a, b, exchange=exchange) if a <= d and d + DAY_MS <= b]
            if not days:
                continue
            visit.days += len(days)
            missing = self._missing_days(conn, ticker, timespan, days)
            if len(missing) == len(days):
                runs.append((days, "empty-span"))
            elif missing:
                runs.extend((run, "hole") for run in self._runs(missing, days))
        known: list[dict] = []
        for kind in HOLE_KINDS:
            for f in store.findings(feed=feed, ticker=ticker, kind=kind):
                if f["timespan"] == timespan and f["state"] != "closed":
                    known.extend(self._judged_again(conn, row, timespan, f, data, exchange, cut, visit))
        for f in known:  # asked again and still empty
            if f["state"] == "asked":
                store.finding_set(f["id"], "absent")
                visit.absent += 1
        for days, kind in runs:
            lo, hi = days[0], days[-1] + DAY_MS
            if any(f["start_ms"] < hi and f["end_ms"] > lo for f in known):
                continue  # known already: open, asked or absent
            for some, why in self._witnessed(conn, row, timespan, days, cut):
                # (nothing witnessing a day: a quiet day, the time before a ticker existed)
                n = len(some)
                store.finding_put(kind if some == days else "hole", feed, ticker, timespan, some[0], some[-1] + DAY_MS,
                                  count=n, detail={"days": n, "evidence": why})
                visit.holes += 1

    def _judged_again(self, conn, row: dict, timespan: str, f: dict, data, exchange, cut: list[dict],
                      visit: Visit) -> list[dict]:
        """Re-judge an existing hole/empty-span finding day by day; close if filled or split to witnessed sub-runs."""
        store, feed, ticker = self.store, row["source"], row["ticker"]
        days = [int(d) for d in data.slots("day", f["start_ms"], f["end_ms"], exchange=exchange)]
        empty = self._missing_days(conn, ticker, timespan, days)
        if not empty:
            store.finding_set(f["id"], "closed")
            visit.closed += 1
            return []
        found = [w for run in self._runs(empty, days) for w in self._witnessed(conn, row, timespan, run, cut)]
        if len(found) == 1 and found[0][0][0] == f["start_ms"] and found[0][0][-1] + DAY_MS == f["end_ms"]:
            return [f]
        had = (f.get("detail") or {}).get("days") or len(days)
        witnessed = sum(len(some) for some, _ in found)
        store.finding_set(f["id"], "closed", detail={**(f.get("detail") or {}), "settled": (
            f"judged day by day: {witnessed:,} of its {had:,} days have a witness of their own" if found
            else "judged day by day: no day of it has a witness of its own")})
        visit.closed += 1
        out = []
        for some, why in found:
            n = len(some)
            kind = "empty-span" if f["kind"] == "empty-span" and n == len(days) else "hole"
            new = store.finding_put(kind, feed, ticker, timespan, some[0], some[-1] + DAY_MS, pull=f.get("pull"),
                                    count=n, state=f["state"], detail={"days": n, "evidence": why, "from": f["id"]})
            out.append({**f, "id": new, "kind": kind, "start_ms": some[0], "end_ms": some[-1] + DAY_MS, "count": n})
        return out

    def _month(self, conn, row: dict, timespan: str, spans: list, data, exchange, visit: Visit) -> None:
        """Run data.py integrity rules on the round's target month and update integrity findings."""
        store, feed, ticker = self.store, row["source"], row["ticker"]
        newest = min(max(b for _, b in spans), self.now_ms - SETTLE_MS)
        oldest = min(a for a, _ in spans)
        months = max(1, int((newest - oldest) // MONTH_MS) + 1)
        hi = newest - (self.round() % months) * MONTH_MS
        lo = max(oldest, hi - MONTH_MS)
        if hi <= lo:
            return
        n = conn.execute("SELECT COUNT(*) FROM bars WHERE ticker=? AND timespan=? AND multiplier=1 AND ts >= ? AND ts < ?",
                         (ticker, timespan, lo, hi)).fetchone()[0]
        if not n or n > MONTH_ROWS:
            return
        import pandas as pd

        frame = pd.DataFrame(store.bar_rows(feed, ticker, timespan, lo, hi),
                             columns=["ts", "open", "high", "low", "close", "volume", "vwap", "transactions"])
        found = data.integrity(frame, timespan=timespan, exchange=exchange)
        caught = {rule: count for rule, count in found.by_rule().items() if rule in STORAGE_RULES}
        if caught:
            state = data.assess(frame, lo, hi, timespan=timespan, exchange=exchange)
            store.finding_put("integrity", feed, ticker, timespan, lo, hi, count=sum(caught.values()), detail={
                "rules": caught, "first": [f.as_dict() for f in found.findings if f.rule in STORAGE_RULES][:SHOWN],
                "completeness": state.completeness, "rows": int(n)})
            visit.rules += sum(caught.values())
        else:
            for f in store.findings(feed=feed, ticker=ticker, kind="integrity"):
                if f["timespan"] == timespan and f["start_ms"] == lo and f["end_ms"] == hi and f["state"] != "closed":
                    store.finding_set(f["id"], "closed")
                    visit.closed += 1


def _joined(spans) -> list[tuple[int, int]]:
    """Spans [start, end) joined where they touch or overlap, in order."""
    out: list[tuple[int, int]] = []
    for a, b in sorted(spans):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def _data_for(feed: str, asset: str):
    """A feed's data class for an asset class (its plugin's own, else the contract's for the class); None for a
    class the library has none for."""
    from .sources.data import default_series
    from .sources.registry import providers

    plugin = providers().get(feed)
    try:
        if plugin is not None:
            return plugin.data_for(asset)
        cls = default_series(asset)
        return cls(feed=feed) if cls is not None else None
    except ValueError:
        return None


def repulls(store, feed: str, ticker: str, limit: int) -> list[dict]:
    """What a feed's run is to ask it again for a symbol, the oldest finding first, at most `limit` spans: each
    {"finding", "timespan", "start_ms", "end_ms"}. A hole or an empty span as it was found; a bar stored with other
    values than its cache file's, by the bars kept with the finding. (The collector asks, stores what comes as any
    answer is stored, and marks the findings asked: mark_asked.) An empty span 1.64.0 kept on the ledger's word
    alone is not asked: a feed is asked again only with evidence, and the next sweep judges it by that."""
    out: list[dict] = []
    if limit <= 0 or not hasattr(store, "findings"):
        return out
    for f in reversed(store.findings(state="open", feed=feed, ticker=ticker, limit=200)):
        if len(out) >= limit:
            break
        if (f.get("detail") or {}).get("evidence") == LEDGER_ONLY:
            continue
        if f["kind"] in HOLE_KINDS and f["timespan"] and f["start_ms"] is not None:
            out.append({"finding": f["id"], "timespan": f["timespan"], "start_ms": f["start_ms"], "end_ms": f["end_ms"]})
        elif f["kind"] == "copy-differs" and f["timespan"] in _STEP:
            for bar in ((f.get("detail") or {}).get("first") or [])[:max(0, limit - len(out))]:
                out.append({"finding": f["id"], "timespan": f["timespan"], "start_ms": int(bar["ts"]),
                            "end_ms": int(bar["ts"]) + _STEP[f["timespan"]]})
    return out


def mark_asked(store, finding_ids) -> None:
    """Findings whose spans a feed was asked for again: `asked` (the next sweep says what became of them)."""
    for finding_id in dict.fromkeys(finding_ids):
        store.finding_set(finding_id, "asked")


def overview(store, policy_: Policy | None = None, findings: int = 100) -> dict:
    """The auditors for their page: the policy, the cache by state and size (what is on disk and what is still to
    be judged), the pulls verified so far (counted, not kept), the last sweep, where the round stands, and the
    latest findings."""
    with_ = policy_ or policy()
    try:
        last = json.loads(store.kv_get(LAST_KEY) or "null")
    except ValueError:
        last = None
    cursor = (store.kv_get(CURSOR_KEY) or "").replace("\t", ":")
    counts = store.finding_counts()
    return {"policy": with_.as_dict(),
            "cache": {"folder": str(pulls.cache_dir(store) or ""), "on": pulls.enabled(), "states": store.cache_summary(),
                      "unverifiedBytes": store.cache_bytes(), "keptBytes": store.cache_bytes(unverified_only=False),
                      "capBytes": with_.cap_gb * 2**30, "verified": store.cache_verified()},
            "sweep": {"last": last, "cursor": cursor, "round": Sweep(store, policy_=with_).round()},
            "findings": {"counts": counts, "open": counts.get("open", 0), "latest": store.findings(limit=findings)}}
