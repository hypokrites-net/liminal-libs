"""How every part of Liminal is told to end, and how what it started ends with it (1.86.0, Monday list item 38).

The user, 2026-11-24: "there needs to be a way to pass the object, that inherits the login-app/platform/... a way to
send a KILL signal, like in linux"; "a reliable way to disconnect from all plugins"; "all plugins either have daemon
mode (on going service), or on demand ... for now lets just do on demand only"; "a reliable way to terminate all
apps/plugins and related processes safely". Seen the same day: `schtasks /End` on the four apps' tasks left what they
had started (the integrator's `liminal_charts sync --extras-only`, `liminal_charts host mongo` and its mongod) running
10-20 minutes, since ending a process on Windows ends that process alone.

So:
- `Signal`: TERM (finish what is under way, secure data, release claims, detach, end the children) and KILL (no
  waiting: every child tree ended now). Every object that can be stopped answers `signal(sig, deadline, sender)`
  (`Stoppable`); `deliver` passes one to an object and says what came of it.
- The plugin modes: ON_DEMAND, the only one allowed for now; SERVICE is named and refused (SERVICE_REFUSED).
- The process ledger: every process the library starts for an app or a plugin (`spawn`) is written down with its
  owner, its id and its start time (a reused id is never taken for it), its kind and its command, in a small file per
  machine under the data folder. Windows helpers normally share their owner's kill-on-close job.
  Linux tied children use PR_SET_PDEATHSIG where available.
- `end_trees`: processes ended with everything they started, found by parent in a process table and checked by start
  time before each signal: TERM, and what has not ended in its time reported, not killed; KILL only when asked for
  outright (liminal-stop --kill, an explicit Signal.KILL), and never to a process that holds data.
The machine-wide command is liminal_libs.stop (`liminal-signal`, `liminal-stop`).

1.88.4 (the user, 2026-11-24: "all shutdowns need to be clean"): nothing is forced by default. A TERM that is not heeded
in its time is reported ("left"), never followed by a KILL; a KILL is sent only on the explicit paths, and never to a
data holder (`holds_data`: mongod, the MongoDB host, a ledger row written with `holds_data=True`), which is asked to
end in its own clean way instead (mongod: MongoDB's `shutdown` command) and reported when it has not ended.
"""
from __future__ import annotations

import ctypes
import enum
import json
import logging
import os
import re
import signal as _signals
import subprocess
import sys
import threading
import time
from contextlib import contextmanager, nullcontext
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Protocol, runtime_checkable

from . import proc as _proc
from .child_env import command_env, inherited

ON_DEMAND = "on_demand"  # a plugin that runs while a client holds it, and ends what it started when let go
SERVICE = "service"  # a plugin that goes on by itself (a daemon): named, not yet allowed
MODES = (ON_DEMAND, SERVICE)
SERVICE_REFUSED = "service mode is not yet allowed: on demand only"
TERM_TIMEOUT_S = 10.0  # grace before reporting a survivor
START_DEADLINE_S = 10.0  # a plugin's start is given this long (its START_DEADLINE_S), then its tree is ended
STOP_DEADLINE_S = 15.0  # how long a plugin has before it is reported late
PROOF_HEADER = "X-Liminal-Proof"  # a signal's or an ask's proof of this user's key, to an app that is no node yet
PROOF_WORDS = b"liminal-signal 1"
STEP_S = 0.1  # between two looks at processes that are ending
LEDGER_VAR = "LIMINAL_PROCESS_LEDGER"  # the ledger's file, named outright (a test's)
# Retained for compatibility. A live writer never loses ownership on a timer.
LOCK_WAIT_S = 2.0
LOCK_HELD_MOST_S = 120.0
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
JOB_KILL_ON_CLOSE = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
JOB_BREAKAWAY_OK = 0x0800  # JOB_OBJECT_LIMIT_BREAKAWAY_OK: a child started detached (a host) may leave the job
EXTENDED_LIMITS = 9  # JobObjectExtendedLimitInformation
PR_SET_PDEATHSIG = 1
CREATE_BREAKAWAY_FROM_JOB = 0x01000000  # a data holder leaves its starter's jobs (one that ends them with it) (1.88.4)
IN_STARTERS_JOB = "in its starter's job: it allows no breakaway"  # a data holder's tie, when it could not leave them
DATA_KINDS = ("mongod", "audit", "extras")  # these children may write before any later registration
DATA_OWNERS = ("host:mongo", "charts")  # can open stores after launch
DATA_EXES = ("mongod", "mongod.exe")  # a process running these holds data, written in the ledger or not
KILL_HINT = "run again with --kill to force what holds no data"


class Signal(str, enum.Enum):
    """What an object is told: TERM, end in good order; KILL, end now."""

    TERM = "TERM"
    KILL = "KILL"

    @classmethod
    def of(cls, value) -> "Signal":
        """A signal from its name, Linux's (SIGTERM, SIGKILL), its number (15, 9) or itself; ValueError otherwise."""
        if isinstance(value, Signal):
            return value
        text = str(value).strip().upper()
        text = text[3:] if text.startswith("SIG") else text
        named = {"TERM": cls.TERM, "15": cls.TERM, "KILL": cls.KILL, "9": cls.KILL}.get(text)
        if named is None:
            raise ValueError(f"no such signal {value!r}: TERM or KILL")
        return named


class HolderForceRefused(RuntimeError):
    """A data holder must be allowed to stop gracefully."""


class SignalRefused(PermissionError):
    """A signal from someone it may not come from (a plugin hears one only from its own app or that app's login)."""


@runtime_checkable
class Stoppable(Protocol):
    """Every object that can be told to end: an app, the login it includes, a platform part, a plugin, a host."""

    def signal(self, sig: Signal, deadline: float, sender=None) -> dict | None: ...


# What this module uses of the machine when it is not given one: the real table, killer, ledger and clock, or a
# test's (and the conformance's) stand-ins while `standins` holds them
_STANDINS: dict = {}
_STANDINS_LOCK = threading.Lock()


class standins:
    """Stand-ins for the machine (table, killer, ledger, clock, sleep) used by everything here that is given none, for
    the time of a `with`: what the conformance's node check and the tests serve a plugin with, so nothing real is
    looked up, signalled or written."""

    def __init__(self, **given):
        unknown = set(given) - {"table", "killer", "ledger", "clock", "sleep"}
        if unknown:
            raise TypeError(f"no stand-in for {sorted(unknown)}")
        self.given = given

    def __enter__(self):
        with _STANDINS_LOCK:
            self.old = dict(_STANDINS)
            _STANDINS.update(self.given)
        return self

    def __exit__(self, *exc):
        with _STANDINS_LOCK:
            _STANDINS.clear()
            _STANDINS.update(self.old)
        return False


def _table(table=None):
    return table or _STANDINS.get("table") or OsTable()


def _killer(killer=None):
    return killer or _STANDINS.get("killer") or OsKiller()


def _ledger(ledger=None):
    return ledger or _STANDINS.get("ledger") or Ledger()


def _clock(clock=None) -> Callable[[], float]:
    return clock or _STANDINS.get("clock") or time.monotonic


def _sleep(sleep=None) -> Callable[[float], None]:
    return sleep or _STANDINS.get("sleep") or time.sleep


def deadline_in(timeout: float, clock: Callable[[], float] | None = None) -> float:
    return _clock(clock)() + max(float(timeout), 0.0)


def left(deadline: float, clock: Callable[[], float] | None = None) -> float:
    return max(deadline - _clock(clock)(), 0.0)


def stop_deadline(obj) -> float:
    """How long to wait for an object before reporting it late: its STOP_DEADLINE_S (a plugin's, the contract's 15 s by default)."""
    try:
        value = float(getattr(obj, "STOP_DEADLINE_S", STOP_DEADLINE_S))
    except (TypeError, ValueError):
        value = STOP_DEADLINE_S
    return value if value > 0 else STOP_DEADLINE_S


def start_deadline(obj) -> float:
    """What a start is given before it is taken as failed and its tree ended: its START_DEADLINE_S (10 s)."""
    try:
        value = float(getattr(obj, "START_DEADLINE_S", START_DEADLINE_S))
    except (TypeError, ValueError):
        value = START_DEADLINE_S
    return value if value > 0 else START_DEADLINE_S


def _told(obj, sig: Signal, deadline: float, sender) -> str:
    told = getattr(obj, "signal", None)
    if callable(told):
        told(sig, deadline, sender=sender)
        return "signalled"
    for how, attr in (("stopped", "app_stopping"), ("closed", "close")):
        fn = getattr(obj, attr, None)
        if callable(fn):
            fn()
            return how
    return "nothing"


GRACE_S = 2.5  # ... and this much more before one still at it is taken for late


class _CloseWorker(threading.Thread):
    """Exit waits indefinitely for holders and plugins declaring holds_data.
    Only a nonholder without a writer or a database claim may detach a late close.
    Plugins writing outside libs must declare holds_data before delivery.
    """

    def __init__(self, name, target, obj):
        writer = _holder_pid == os.getpid() or getattr(obj, "holds_data", False) or claims_held()
        super().__init__(target=target, name=f"liminal-signal-{name}", daemon=not writer)


def _wait_for_closes(timeout=GRACE_S):
    """The deadline is for reporting names only. Python then waits for writers without a time limit."""
    deadline = time.monotonic() + timeout
    survivors = []
    for worker in threading.enumerate():
        if isinstance(worker, _CloseWorker) and worker is not threading.current_thread():
            worker.join(max(0, deadline - time.monotonic()))
            if worker.is_alive():
                survivors.append(worker.name)
    if survivors:
        logging.getLogger(__name__).error("late close workers still running at exit: %s", ", ".join(survivors))
    return survivors


_detach_closes = False


def _shutdown_closes():
    """Also wait for a worker that first opened a store during its close."""
    global _detach_closes
    _wait_for_closes()
    claimed = claims_held()
    with _registration_lock:
        _detach_closes = _holder_pid != os.getpid() and not claimed
    if not _detach_closes:
        for worker in threading.enumerate():
            if isinstance(worker, _CloseWorker) and worker.daemon and worker is not threading.current_thread():
                worker.join()


# Ordinary atexit callbacks run too late to diagnose a blocked join. Use
# CPython's pre-join hook when present, without modifying its join set.
if hasattr(threading, "_register_atexit"):
    threading._register_atexit(_shutdown_closes)


def deliver(obj, sig: Signal, deadline: float, sender=None, name: str = "", within: bool = False,
            clock: Callable[[], float] | None = None) -> dict:
    """`sig` passed to `obj`: its own `signal` when it has one; else its `app_stopping` or its `close`. What
    came of it: {"name", "how": signalled | stopped | closed | nothing | refused | failed | late, "why"}. Nothing
    raised. `within`: the object is given until `deadline` and no longer (its answer waited for on a thread of its
    own): one that has not answered by then is "late", and what it started (spawn, owned by `name`) is asked again,
    TERM, and left as it is: never killed (1.88.4, "all shutdowns need to be clean"), its ledger rows kept for
    liminal-stop."""
    sig = Signal.of(sig)
    name = name or str(getattr(obj, "name", "") or getattr(obj, "NAME", "") or type(obj).__name__)
    box: dict = {}

    def run() -> None:
        try:
            box["how"] = _told(obj, sig, deadline, sender)
        except SignalRefused as e:
            box["refused"] = str(e)
        except Exception as e:  # noqa: BLE001 - one object failing never keeps the signal from the others
            box["failed"] = f"{type(e).__name__}: {e}"

    if within:
        # what it is given, read before it starts: a stand-in clock its own end moves would otherwise leave it none
        given = left(deadline, clock)
        worker = _CloseWorker(name, run, obj)
        worker.start()
        worker.join(given)
        if worker.is_alive():
            asked = end_owned(name, Signal.TERM, deadline_in(0))
            return {"name": name, "how": "late", "why": _late_why(name, asked, "its deadline"), "processes": asked}
    else:
        run()
    if "refused" in box:
        return {"name": name, "how": "refused", "why": box["refused"]}
    if "failed" in box:
        return {"name": name, "how": "failed", "why": box["failed"]}
    how = box.get("how", "nothing")
    return {"name": name, "how": how, "why": "it has nothing to end" if how == "nothing" else ""}


def _late_why(name, asked: list[dict], within: str) -> str:
    """What a late object is told it came to (1.88.4): what it started asked again, and how much of it still runs."""
    logging.getLogger(__name__).warning("late close worker %s still running after %s", name, within)
    still = sum(1 for r in asked if r.get("how") == "left")
    return (f"it did not end within {within}: what it started was asked again (TERM) and left as it is, not killed "
            f"({len(asked)} processes, {still} still running)")


PLUGINS_DEADLINE_S = 10.0  # an app's plugins told TERM together are given this long in all (1.87.0)


def deliver_all(items, sig: Signal, deadline: float, sender=None, grace: float = GRACE_S,
                clock: Callable[[], float] | None = None) -> list[dict]:
    """`sig` passed to each of `items` ((name, object)) at once, each on a thread of its own, under one `deadline`
    and `grace` seconds more (1.87.0; the shutdown audit of 2026-11-24: the platform told its plugins one after
    another, about 54 s and more): what each came to, in their order (deliver's); one still at it then is "late", and
    what was started for it is asked again (TERM) and left, never killed (1.88.4)."""
    sig = Signal.of(sig)
    box: dict[str, dict] = {}
    threads = []
    given = left(deadline, clock)  # read before they start (deliver's): their ends may move a stand-in clock
    began = time.monotonic()
    for name, obj in items:
        def run(name=name, obj=obj) -> None:
            box[name] = deliver(obj, sig, deadline, sender=sender, name=name)

        t = _CloseWorker(name, run, obj)
        t.start()
        threads.append((name, t))
    for _, t in threads:
        t.join(max(given - (time.monotonic() - began), 0.0))
    end = time.monotonic() + max(grace, 0.0)
    for _, t in threads:
        t.join(max(end - time.monotonic(), 0.0))
    out = []
    for name, t in threads:
        if t.is_alive():
            asked = end_owned(name, Signal.TERM, deadline_in(0))
            out.append({"name": name, "how": "late", "processes": asked,
                        "why": _late_why(name, asked, "the deadline and its grace")})
        else:
            out.append(box.get(name) or {"name": name, "how": "failed", "why": "it said nothing"})
    return out


def check_sender(plugin, sender) -> None:
    """A plugin hears a signal only from its own app, or the login that app attached it with; SignalRefused else."""
    app, login = getattr(plugin, "app", None), getattr(plugin, "login", None)
    who = getattr(plugin, "name", "") or type(plugin).__name__
    if app is None:
        raise SignalRefused(f"{who} is attached to no app: a signal reaches a plugin only through its app")
    if sender is None or not (sender is app or (login is not None and sender is login)):
        raise SignalRefused(f"{who} takes a signal only from its own app ({getattr(app, 'NAME', '') or 'its app'}) "
                            "or its login")


# -- the process table: what runs on this machine --------------------------------------------------------------------
@dataclass(frozen=True)
class Proc:
    """One process as a table lists it: its id, its parent's, its executable, its command line, when it started (a
    number that stays the same for its life: proc.started's)."""

    pid: int
    ppid: int
    exe: str
    cmdline: str
    started: int | None


class OsTable:
    """This machine's processes: Windows' own table (CIM, every process), else /proc. Asked only by the stop command
    and by an owner ending its children; a test gives a table of its own."""

    def list(self) -> list[Proc]:
        if os.name == "nt":
            return self._windows()
        return self._linux()

    def alive(self, pid: int) -> bool:
        return _proc.pid_alive(pid)

    def started(self, pid: int) -> int | None:
        return _proc.started(pid)

    def _windows(self) -> list[Proc]:
        script = ("Get-CimInstance Win32_Process | ForEach-Object { \"$($_.ProcessId)`t$($_.ParentProcessId)`t"
                  "$($_.ExecutablePath)`t$($_.CommandLine)\" }")
        try:
            out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                                 capture_output=True, text=True, timeout=60, env=inherited(), creationflags=NO_WINDOW).stdout
        except (OSError, subprocess.SubprocessError):
            return []
        rows = []
        for line in out.splitlines():
            parts = line.split("\t", 3)
            if len(parts) == 4 and parts[0].isdigit() and parts[1].isdigit():
                pid = int(parts[0])
                rows.append(Proc(pid, int(parts[1]), parts[2], parts[3], _proc.started(pid)))
        return rows

    def _linux(self) -> list[Proc]:
        rows = []
        for d in Path("/proc").glob("[0-9]*"):
            try:
                cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace").strip()
                stat = (d / "stat").read_text().rsplit(")", 1)[1].split()
                ppid, started = int(stat[1]), int(stat[19])
                try:
                    exe = os.readlink(d / "exe")
                except OSError:
                    exe = ""
            except (OSError, ValueError, IndexError):
                continue
            rows.append(Proc(int(d.name), ppid, exe, cmd, started))
        return rows


def job_of(tie: str) -> str | None:
    """The name of a ledger row's job (its tie "job:<name>..."), or None."""
    head = str(tie or "").split(";", 1)[0].strip()
    return head[4:] if head.startswith("job:") and len(head) > 4 else None


class OsKiller:
    """How a signal reaches one process: Linux's os.kill (or its group's, os.killpg, when it leads one); on Windows
    TERM is taskkill without /F (a polite close: what has a window or a console may hear it) and KILL is
    TerminateProcess (os.kill). A data holder is never sent KILL by end_trees: it is asked by `shutdown` instead."""

    def shutdown(self, p: "Proc") -> bool:
        """A data holder asked to end in its own clean way (1.88.4): mongod, MongoDB's `shutdown` command on the port
        its command line names, sent only when the server answering there says it is that process. Whether it was
        asked; anything else is sent TERM."""
        if is_mongod(p):
            from . import mongo

            return mongo.ask_shutdown(mongo.port_of(p.cmdline), pid=p.pid)
        return self.send(p.pid, Signal.TERM, group=False)

    def end_job(self, name: str) -> bool:
        """A job name alone cannot prove every member is safe to force."""
        return False

    def send(self, pid: int, sig: Signal, group: bool = False) -> bool:
        if os.name == "nt":
            if sig is Signal.TERM:
                try:
                    done = subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True, timeout=30,
                                          env=inherited(), creationflags=NO_WINDOW)
                    return done.returncode == 0
                except (OSError, subprocess.SubprocessError):
                    return False
            try:
                os.kill(pid, _signals.SIGTERM)  # TerminateProcess on Windows: the end at once
                return True
            except OSError:
                return False
        number = _signals.SIGTERM if sig is Signal.TERM else getattr(_signals, "SIGKILL", _signals.SIGTERM)
        try:
            if sig is Signal.TERM and group and getattr(os, "getpgid", None) is not None and os.getpgid(pid) == pid:
                os.killpg(pid, number)
            else:
                os.kill(pid, number)
            return True
        except OSError:
            return False


def descendants(root: Proc, rows: Iterable[Proc]) -> list[Proc]:
    """What `root` started and what they started, deepest first, from a table's parents. A row is taken for a child
    only when it started after its parent did (a parent id the system gave again later names another process)."""
    children: dict[int, list[Proc]] = {}
    for r in rows:
        children.setdefault(r.ppid, []).append(r)
    out: list[Proc] = []
    seen = {root.pid}

    def walk(p: Proc) -> None:
        for c in children.get(p.pid, ()):
            if c.pid in seen:
                continue
            if p.started is not None and c.started is not None and c.started < p.started:
                continue  # started before its "parent": that parent id is a later process's
            seen.add(c.pid)
            walk(c)
            out.append(c)

    walk(root)
    return out


def _same(table, p: Proc) -> bool:
    """Whether `p` is still the process it was when listed: alive, and started when it started (never a reused id)."""
    if p.started is None:
        return False  # its start cannot be told: never signalled
    return table.alive(p.pid) and table.started(p.pid) == p.started


def _base(path: str) -> str:
    return re.split(r"[\\/]", str(path or "").strip().strip('"'))[-1].lower()


def is_mongod(p: Proc) -> bool:
    """Whether a process runs mongod (by its executable, or its command line's first word)."""
    words = (p.cmdline or "").split()
    return _base(p.exe) in DATA_EXES or (bool(words) and _base(words[0]) in DATA_EXES)


def inside_jobs(rows: Iterable, alive: Iterable["Proc"]) -> set[tuple[int, int | None]]:
    """1.110.0 (item 14): the processes (pid, started) whose jobs hold a data holder: each running ledger row that holds
    data and could not leave its starter's jobs (IN_STARTERS_JOB in its tie) is in the job of its starter, and of that
    one's starter, up the rows: ending any of those jobs would force it."""
    rows = list(rows)
    running = {(p.pid, p.started) for p in alive}
    by_key = {(r.pid, r.started): r for r in rows}
    out: set[tuple[int, int | None]] = set()
    for r in rows:
        if not (row_holds_data(r) and IN_STARTERS_JOB in str(r.tie or "") and (r.pid, r.started) in running):
            continue
        key = (r.owner_pid, r.owner_started)
        while key in by_key and key not in out:
            out.add(key)
            up = by_key[key]
            key = (up.owner_pid, up.owner_started)
    return out


def _known_writer(owner, kind, command):
    """Recognize pre-declaration writers both at launch and in older ledger rows."""
    return (owner in DATA_OWNERS or kind in DATA_KINDS or
            (owner == "integrator" and any(arg in ("audit", "--extras-only", "sync") for arg in command)))


def row_holds_data(row) -> bool:
    """A declared holder or a writer recognized by its launch identity."""
    return bool(getattr(row, "holds_data", False)) or _known_writer(
        getattr(row, "owner", ""), getattr(row, "kind", ""), getattr(row, "command", ()) or ())


def holds_data(p: Proc, rows: Iterable = ()) -> bool:
    """Whether a process holds data (1.88.4): mongod by what it runs, or one whose ledger row (of `rows`, by its id and
    start time) says it does. Such a process is never forced by end_trees."""
    if is_mongod(p):
        return True
    return any(r.pid == p.pid and r.started == p.started and row_holds_data(r) for r in rows or ())


def _rows_known(rows) -> list:
    """The ledger rows a data holder is told by: those given, else this process's own (mine) and a stand-in ledger's.
    The real ledger's file is never read here: a test's table would have its rows dropped from it."""
    if rows is not None:
        return list(rows)
    out = mine()
    given = _STANDINS.get("ledger")
    if given is not None:
        try:
            out += given.rows()
        except OSError:
            pass
    return out


def end_trees(roots: Iterable[Proc], sig: Signal, timeout: float = TERM_TIMEOUT_S, *, table=None, killer=None,
              clock: Callable[[], float] | None = None, sleep: Callable[[float], None] | None = None,
              protect: Iterable[int] = (), rows: Iterable | None = None, escalate: bool = False,
              force: Iterable[int] = (), ledger: Ledger | None = None) -> list[dict]:
    """Each of `roots` ended with everything it started (its descendants in `table`), deepest first. Before each
    signal the process is looked at again: one gone, or whose start time is another's (its id given again), is left.
    `protect`: ids never signalled (the caller and its parents).

    1.88.4 (the user, 2026-11-24: "all shutdowns need to be clean"): TERM is sent to each and `timeout` given; what
    is still running then is reported "left", never killed. KILL (asked for outright) ends at once what holds no data;
    `escalate` (liminal-stop --kill) sends TERM first and KILL once `timeout` is up to what holds no data. A data holder
    (holds_data, by `rows`: the ledger's, else this process's own) is never sent KILL: it is asked to end in its own
    clean way (the killer's `shutdown`: mongod's shutdown command), given `timeout`, and reported when it has not
    ended, even when explicitly named. Returns, for each process: {"pid", "how":
    terminated | killed | gone | left, "why", "holdsData", "asked" (the seconds it was given)}."""
    table, killer, clock, sleep = _table(table), _killer(killer), _clock(clock), _sleep(sleep)
    sig = Signal.of(sig)
    protect = set(protect)
    known = _rows_known(rows)
    registry = ledger or (_ledger() if isinstance(table, OsTable) else _STANDINS.get("ledger"))
    if registry is not None:
        known.extend(registry.rows())
    listed = table.list()
    targets: dict[int, Proc] = {}
    for root in roots:
        for p in [*descendants(root, listed), root]:
            if p.pid not in protect and p.pid not in targets:
                targets[p.pid] = p
    holders = {pid for pid, p in targets.items() if holds_data(p, known)}
    shutdown = getattr(killer, "shutdown", None)
    out: dict[int, dict] = {}
    began = clock()

    def said(p: Proc, how: str, why: str = "") -> None:
        out[p.pid] = {"pid": p.pid, "how": how, "why": why, "holdsData": p.pid in holders,
                      "asked": round(max(clock() - began, 0.0), 1)}

    def kill(p: Proc) -> None:
        try:
            force_one(p)
        except (OSError, ValueError, TypeError) as exc:
            said(p, "left", f"process ledger unreadable: {exc}")

    def force_one(p: Proc) -> None:
        # Serialize the last identity check and force request with first-open registration.
        with registry._held() if registry is not None else nullcontext():
            if not _same(table, p):
                said(p, "gone", "it had ended (or its id is another's now)")
                return
            if registry is not None and registry.error:
                said(p, "left", registry.error)
                return
            # Explicit rows can omit a running child whose ledger and marker writes both failed.
            if holds_data(p, mine()) or (registry is not None and
                                        (registry.unrecorded(p.pid) or holds_data(p, registry._read()))):
                holders.add(p.pid)
                said(p, "left", "registered as holding data during shutdown")
                return
            sent = killer.send(p.pid, Signal.KILL, group=False)
        said(p, "killed" if sent else "left", "" if sent else "the system refused to end it (another user's, or elevated)")

    if sig is Signal.KILL:  # what holds no data ended at once, before the holders are asked and waited for
        for p in targets.values():
            if p.pid not in holders:
                kill(p)
    asked: list[Proc] = []
    for p in targets.values():
        if p.pid in out:
            continue
        if not _same(table, p):
            said(p, "gone", "it had ended (or its id is another's now)")
            continue
        if p.pid in holders and callable(shutdown):
            shutdown(p)  # its own clean end (mongod: its shutdown command)
        else:
            killer.send(p.pid, Signal.TERM, group=False)
        asked.append(p)
    end = clock() + max(timeout, 0.0)
    while clock() < end and any(p.pid not in out and _same(table, p) for p in asked):
        sleep(STEP_S)
    for p in asked:
        if p.pid not in out and not _same(table, p):
            said(p, "terminated")
    for p in asked:
        if p.pid in out:
            continue
        if (sig is Signal.KILL or escalate) and p.pid not in holders:
            kill(p)
        elif p.pid in holders:
            said(p, "left", "it holds data: asked to end cleanly (its own shutdown), never forced; still running")
        else:
            said(p, "left", f"still running {max(timeout, 0.0):g} s after TERM: left, not killed ({KILL_HINT})")
    return list(out.values())


# -- the ledger: every process the library started for an app or a plugin ------------------------------------------
@dataclass
class Row:
    """One process the library started: its id and start time, its owner (an app or a plugin, by name) and the owner's
    process (its id and start time), its kind (host, mongod, model server, sync ...), its command, when it was started
    (the wall clock), and what became of its tie to its owner (a job object on Windows, PR_SET_PDEATHSIG on Linux)."""

    pid: int
    started: int | None
    owner: str
    owner_pid: int
    owner_started: int | None
    kind: str
    command: list = field(default_factory=list)
    at: float = 0.0
    tie: str = ""
    holds_data: bool = False  # 1.88.4: it keeps data (mongod, the MongoDB host, a host): never forced, never tied to die

    def as_proc(self) -> Proc:
        return Proc(self.pid, self.owner_pid, "", " ".join(str(c) for c in self.command), self.started)


def ledger_path() -> Path:
    """The ledger's file: LIMINAL_PROCESS_LEDGER, else processes/<this installation>.json in the data folder (one a
    machine: Windows' and each WSL distribution's apart, as claims name them)."""
    named = (os.environ.get(LEDGER_VAR) or "").strip()
    if named:
        return Path(named)
    from . import layout
    from .claims import instance

    safe = re.sub(r"[^A-Za-z0-9_.-]+", "-", instance()).strip("-") or "here"
    return layout.data_dir() / "processes" / f"{safe}.json"


def _said(lock: Path) -> str | None:
    """A ledger's lock file's words (its holder), None when it cannot be read (gone meanwhile)."""
    try:
        return lock.read_text(encoding="utf-8", errors="replace")[:200]
    except OSError:
        return None


def _unlink_if(lock: Path, said: str | None) -> None:
    """Remove only the exact marker we observed."""
    if said is not None and _said(lock) == said:
        lock.unlink(missing_ok=True)


def _same_file(lock: Path, created: os.stat_result) -> bool:
    """The lock path still names the file a hold made (its fstat), so removing it removes no one else's."""
    try:
        now = os.stat(lock)
    except OSError:
        return False
    return (now.st_dev, now.st_ino) == (created.st_dev, created.st_ino)


# Across Ledger instances, remember only completed holds whose cleanup failed.
_left_markers = {}


class Ledger:
    """The ledger's file: read, written whole (a temporary file put in place), one process at a time (a lock file
    beside it). A row whose process is gone, or whose id is another process's now, is dropped when read."""

    def __init__(self, path: Path | None = None, table=None, clock: Callable[[], float] | None = None,
                 sleep: Callable[[float], None] | None = None):
        self.error = ""
        self._path = Path(path) if path is not None else None
        self.table = table or OsTable()
        self._lock = threading.Lock()
        self._clock = clock or time.monotonic  # 1.109.0: the lock file's wait, a test's own clock
        self._sleep = sleep or time.sleep

    @property
    def path(self) -> Path:
        return self._path if self._path is not None else ledger_path()

    def _read(self) -> list[Row]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except RecursionError as exc:
            raise ValueError("invalid process ledger nesting") from exc
        except FileNotFoundError:
            return []
        rows = []
        if not isinstance(data, dict) or not isinstance(data.get("rows"), list):
            raise ValueError("invalid process ledger")
        for d in data["rows"]:
            if not isinstance(d, dict):
                raise ValueError("invalid process row")
            row = Row(**{k: d[k] for k in Row.__dataclass_fields__ if k in d})
            if (type(row.pid) is not int or type(row.started) is not int or not isinstance(row.owner, str)
                    or type(row.owner_pid) is not int or not isinstance(row.at, (float, int))
                    or not isinstance(row.kind, str) or not isinstance(row.command, list)
                    or not isinstance(row.tie, str) or any(not isinstance(word, str) for word in row.command)
                    or type(row.holds_data) is not bool):
                raise ValueError("invalid process identity")
            rows.append(row)
        return rows

    def _write(self, rows: list[Row]) -> None:
        path = self.path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.new")
        with tmp.open("w", encoding="utf-8") as stream:
            json.dump({"rows": [asdict(r) for r in rows]}, stream, indent=1)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)

    @contextmanager
    def _held(self):
        """Hold the OS lock through read, modify and replace. Respect older writers' markers."""
        with self._lock, _proc.exclusive(self.path, self._sleep):
            lock = self.path.with_name(self.path.name + ".lock")
            me = os.getpid()
            mark = f"{me} {self.table.started(me)} {threading.get_ident()}-{time.time_ns()}"
            deadline = self._clock() + 5
            while True:
                try:
                    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    break
                except FileExistsError:
                    if self._clock() >= deadline:
                        raise TimeoutError("process ledger marker busy")
                    said = _said(lock)
                    # Main writes the same token without taking the OS lock.
                    if _left_markers.get(lock) == (me, said) or self._holder_gone(lock, said):
                        _unlink_if(lock, said)
                    else:
                        self._sleep(0.02)
            published = completed = False
            full = mark
            ours = False  # T82g: the lock path still names the file this hold made, checked before its close
            try:
                try:
                    created = os.fstat(fd)
                except BaseException:
                    os.close(fd)
                    raise
                try:
                    marker = os.fdopen(fd, "w")
                except BaseException:
                    ours = _same_file(lock, created)
                    os.close(fd)
                    raise
                checked = False
                try:
                    with marker:
                        try:
                            marker.write(mark)
                            marker.flush()
                            os.fsync(marker.fileno())
                        except BaseException:
                            ours, checked = _same_file(lock, created), True
                            raise
                except BaseException:
                    if not checked:  # the close itself failed: the descriptor is gone, the identity still holds
                        ours = _same_file(lock, created)
                    raise
                published = True
                yield
                completed = True
            finally:
                for attempt in range(5):
                    try:
                        if published:
                            _unlink_if(lock, mark)
                        elif ours:
                            lock.unlink(missing_ok=True)
                    except OSError:
                        if attempt < 4:
                            self._sleep(0.02)
                            continue
                        # T82g: only a full mark is ours to reclaim later; a partial one falls to the age rule.
                        if _said(lock) == full:
                            _left_markers[lock] = (me, full)
                        if completed:
                            raise
                    else:
                        _left_markers.pop(lock, None)
                    break

    def _holder_gone(self, lock: Path, said: str | None) -> bool:
        """An incomplete marker may belong to a writer still publishing its identity."""
        if said is None:
            return False
        parts = said.split()
        try:
            pid = int(parts[0])
            started = None if parts[1] == "None" else int(parts[1])
        except (IndexError, ValueError):
            try:
                # A clock set back leaves an mtime ahead of now: as stale as an old one (T82g).
                return abs(time.time() - lock.stat().st_mtime) >= LOCK_WAIT_S
            except OSError:
                return False
        if not self.table.alive(pid):
            return True
        return started is not None and self.table.started(pid) not in (None, started)

    def _live(self, rows: list[Row]) -> list[Row]:
        # A temporarily unreadable start time is insufficient evidence of PID reuse.
        return [r for r in rows if r.started is not None and self.table.alive(r.pid)
                and self.table.started(r.pid) in (None, r.started)]

    def rows(self) -> list[Row]:
        """Best effort discovery only. Force always re-reads under the writer lock."""
        try:
            with self._held():
                rows = self._read()
                live = self._live(rows)
                if len(live) != len(rows):
                    self._write(live)
                self.error = ""
                return live
        except (OSError, ValueError, TypeError) as exc:
            self.report_error(exc)
            return []

    def report_error(self, exc, pid=None, born=None):
        self.error = f"process ledger unreadable: {exc}"
        logging.getLogger(__name__).warning(self.error)
        if pid is not None:
            # Preserve a veto even after a transient write failure or ledger repair.
            try:
                marker = self._veto(pid)
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.write_text(str(born) if born is not None else "", encoding="ascii")
            except OSError as error:
                raise OSError(f"cannot mark holder {pid}: {error}") from error

    def _veto(self, pid):
        return self.path.with_name(f"{self.path.name}.{pid}.holder")

    def unrecorded(self, pid):
        """A failed registration protects this identity even if the ledger is repaired."""
        try:
            birth = self._veto(pid).read_text(encoding="ascii")
        except FileNotFoundError:
            return False
        current = self.table.started(pid)
        return not birth.isdecimal() or current is None or int(birth) == current

    def add(self, row: Row) -> None:
        with self._held():
            live = self._live(self._read())
            if any(r.pid == row.pid and r.started == row.started and row_holds_data(r) for r in live):
                row.holds_data = True
            rows = [r for r in live if r.pid != row.pid]
            self._write([*rows, row])

    def register_holder(self, pid: int, started: int) -> None:
        with self._held():
            rows = self._live(self._read())
            for row in rows:
                if (row.pid, row.started) == (pid, started):
                    row.holds_data = True
                    break
            else:
                parent = os.getppid()
                rows.append(Row(pid, started, "database", parent, self.table.started(parent),
                                "database", at=time.time(), holds_data=True))
            self._write(rows)

    def forget(self, pid: int, started: int | None = None) -> None:
        with self._held():
            rows = self._read()
            kept = [r for r in rows if r.pid != pid or (started is not None and r.started != started)]
            if len(kept) != len(rows):
                self._write(kept)


_registration_lock = threading.Lock()
_registered = None
_holder_pid = None


def register_data_holder() -> None:
    """Protect this process before its first database open, including after fork."""
    global _registered, _holder_pid
    ledger = _ledger()
    identity = (os.getpid(), ledger.path, _STANDINS.get("ledger"))
    with _registration_lock:
        current = threading.current_thread()
        if _detach_closes and isinstance(current, _CloseWorker) and current.daemon:
            raise RuntimeError("cannot start a database write after the exit join decision")
        _holder_pid = os.getpid()
        if identity == _registered:
            return
        born = None
        try:
            born = ledger.table.started(identity[0])
            if born is None:
                raise OSError("cannot identify the database owner")
            ledger.register_holder(identity[0], born)
        except (OSError, ValueError, TypeError) as exc:
            ledger.report_error(exc, identity[0], born)
            return
        _registered = identity


# -- the ties: a child ends with its owner ---------------------------------------------------------------------------
class _BasicLimits(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32), ("SchedulingClass", ctypes.c_uint32)]


class _IoCounters(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                                               "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _BasicLimits), ("IoInfo", _IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


def _kernel32():
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        k32.SetInformationJobObject.restype = ctypes.c_int
        k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        k32.AssignProcessToJobObject.restype = ctypes.c_int
        k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.CloseHandle.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        return k32
    except (AttributeError, OSError):
        return None


def _ntdll():
    try:
        nt = ctypes.WinDLL("ntdll")
        nt.NtResumeProcess.restype = ctypes.c_long
        nt.NtResumeProcess.argtypes = [ctypes.c_void_p]
        return nt
    except (AttributeError, OSError):
        return None


CREATE_SUSPENDED = 0x00000004


class JobTie:
    """A job object on Windows. The process's own (one, made when first needed, its handle held for this process's
    life, `kill_on_close`): every child put in it is ended by Windows when this process ends, however it ends (its last
    handle closed). Or one for a child meant to outlive its starter (`name`: Local\\liminal-job-..., written in its
    ledger row): nothing ends it with its starter. liminal-stop signals verified processes individually. 1.87.0 (the shutdown audit of 2026-11-24): a child is started suspended and resumed once it is in
    the job (`can_resume`, NtResumeProcess), so what it starts at once is in it too: the venv's pythonw.exe is a
    redirector that starts the base interpreter as its child, and that child was left out. `k32`, `ntdll`: a test's."""

    def __init__(self, k32=None, ntdll=None, name: str | None = None, kill_on_close: bool = True):
        self._k32 = k32
        self._nt = ntdll
        self._job = None
        self._lock = threading.Lock()
        self.problem = ""
        self.name = name
        self.kill_on_close = kill_on_close

    def can_resume(self) -> bool:
        """Whether a child can be started suspended and resumed here (ntdll's NtResumeProcess)."""
        if self._nt is None:
            self._nt = _ntdll() or False
        return bool(self._nt) and self._job_handle() is not None

    def resume(self, popen) -> bool:
        """A child started suspended let run (NtResumeProcess on its handle). Whether it was."""
        nt = self._nt
        handle = getattr(popen, "_handle", None)
        if not nt or not handle:
            return False
        try:
            return nt.NtResumeProcess(int(handle)) == 0
        except (OSError, ValueError, TypeError):
            return False

    def _job_handle(self):
        with self._lock:
            if self._job is not None or self.problem:
                return self._job
            k32 = self._k32 if self._k32 is not None else _kernel32()
            self._k32 = k32
            if k32 is None:
                self.problem = "no kernel32 here"
                return None
            job = k32.CreateJobObjectW(None, self.name)
            if not job:
                self.problem = f"CreateJobObjectW failed ({ctypes.get_last_error() if os.name == 'nt' else 0})"
                return None
            info = _ExtendedLimits()
            info.BasicLimitInformation.LimitFlags = (JOB_KILL_ON_CLOSE if self.kill_on_close else 0) | JOB_BREAKAWAY_OK
            if not k32.SetInformationJobObject(job, EXTENDED_LIMITS, ctypes.byref(info), ctypes.sizeof(info)):
                self.problem = "SetInformationJobObject failed"
                k32.CloseHandle(job)
                return None
            self._job = job
            return job

    def close(self):
        """Release the creator handle. A non-killing job lives on with its members."""
        with self._lock:
            if self._job is not None:
                self._k32.CloseHandle(self._job)
                self._job = None

    def tie(self, popen) -> str:
        """`popen`'s process put in the job: "job" when it is, else why not (noted, never raised)."""
        job = self._job_handle()
        if job is None:
            return f"no job: {self.problem}"
        k32 = self._k32
        handle = getattr(popen, "_handle", None)
        opened = None
        if not handle:
            opened = handle = k32.OpenProcess(0x0100 | 0x0001, 0, int(popen.pid))  # SET_QUOTA | TERMINATE
        try:
            if handle and k32.AssignProcessToJobObject(job, int(handle)):
                return f"job:{self.name}" if self.name else "job"
            return "no job: AssignProcessToJobObject failed (a job that allows no nesting, or the child had ended)"
        finally:
            if opened:
                k32.CloseHandle(opened)


def _outside_jobs(child):
    kernel = _kernel32()
    inside = ctypes.c_int()
    return bool(kernel and kernel.IsProcessInJob(ctypes.c_void_p(int(child._handle)), None,
                                                ctypes.byref(inside)) and not inside.value)


_JOB = JobTie()
_REAL_POPEN = subprocess.Popen


def pdeathsig_preexec(libc=None, sig: int | None = None, main_thread: bool | None = None):
    """The preexec function a Linux child is started with: PR_SET_PDEATHSIG, so it is sent SIGTERM when its owner ends.
    None where it cannot be had (no libc's prctl), or when the start is not on the main thread: the signal comes when
    the thread that started the child ends, not its process, and a request's thread ends at once."""
    if main_thread is None:
        main_thread = threading.current_thread() is threading.main_thread()
    if not main_thread:
        return None
    if libc is None:
        try:
            libc = ctypes.CDLL(None, use_errno=True)
            libc.prctl  # noqa: B018 - looked up here, before the fork
        except (OSError, AttributeError):
            return None
    number = int(sig if sig is not None else _signals.SIGTERM)

    def preexec() -> None:
        libc.prctl(PR_SET_PDEATHSIG, number, 0, 0, 0)

    return preexec


_MINE: dict[int, Row] = {}  # what this process started (spawn), by id: ended by end_owned without reading the file
_MINE_LOCK = threading.Lock()


def spawn(args, owner: str, kind: str, *, tied: bool = True, ledger: Ledger | None = None, popen: Callable | None = None,
          job: JobTie | None = None, libc=None, holds_data: bool | None = None, **kwargs) -> subprocess.Popen:
    """A process started for `owner` (an app's or a plugin's name), of `kind`, written in the ledger. `tied` (the
    default): Windows ties helpers to the owner. Declare future writers with holds_data=True before launch.
    Linux uses PR_SET_PDEATHSIG
    and a session of its own so its tree can be signalled as one. Not tied: a process meant to outlive its starter (a host started by
    a client, mongod), written down all the same so the stop command finds it. Popen's own arguments are passed as
    given (creationflags, start_new_session ...); windowless on Windows unless said otherwise.

    `holds_data` (1.88.4; mongod, the MongoDB host, a server that keeps data): written so in its row (never forced by
    end_trees), and never in a job that ends it with its owner (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE): tied or not, it
    gets a named job of its own without that limit, leaves its starter's jobs (CREATE_BREAKAWAY_FROM_JOB, where they
    allow it or the suspended retry is verified outside all jobs), and on Linux no PR_SET_PDEATHSIG.
    A returned holder raises HolderForceRefused on kill() and Windows terminate().
    Use end_child for a checked shutdown report."""
    supplied = kwargs.get("env")
    kwargs["env"] = command_env(supplied)
    if kind == "host" and supplied is not None and "LIMINAL_DB" in supplied:
        # host.start gives its database path explicitly. Never inherit one from the service.
        kwargs["env"]["LIMINAL_DB"] = supplied["LIMINAL_DB"]
    popen = popen or subprocess.Popen
    nt = os.name == "nt"
    tie = ""
    # First open is too late to undo job membership.
    holds_data = holds_data or _known_writer(owner, kind, args)
    if holds_data:
        tied = False  # never ended with its owner: what it holds is secured by its own clean shutdown alone
    if nt and not tied and job is not None and job.kill_on_close:
        raise ValueError("a database owner requires a job without kill-on-close")
    if nt:
        kwargs["creationflags"] = kwargs.get("creationflags", 0) | NO_WINDOW
    else:
        kwargs.setdefault("start_new_session", True)
        if tied and "preexec_fn" not in kwargs:
            pre = pdeathsig_preexec(libc)
            if pre is not None:
                kwargs["preexec_fn"] = pre
                tie = "pdeathsig"
            else:
                tie = "no pdeathsig (no prctl here, or started from a thread that ends)"
    holder = None
    # a job is made only for a real start, or one given (a test's stand-in Popen gets no kernel object of this machine)
    if nt and (popen is _REAL_POPEN or job is not None):
        if tied:
            holder = job or _JOB
        else:
            import uuid

            holder = job or JobTie(name=f"Local\\liminal-job-{uuid.uuid4().hex[:16]}", kill_on_close=False)
    try:
        suspended = bool(holder is not None and holder.can_resume())
        if suspended:
            kwargs["creationflags"] = kwargs.get("creationflags", 0) | CREATE_SUSPENDED
        if nt and not tied:
            # Refuse an inherited job that may kill the child when the parent exits.
            kwargs["creationflags"] |= CREATE_BREAKAWAY_FROM_JOB
        if nt and holds_data and holder is not None and not suspended:
            raise OSError("cannot safely register holder before resume")
        retry = False
        try:
            child = popen(args, **kwargs)
        except PermissionError:
            if not nt or tied or not suspended:
                raise
            # Silent breakaway can release children without the flag. Verify
            # actual membership before assigning our own non-killing job.
            kwargs["creationflags"] &= ~CREATE_BREAKAWAY_FROM_JOB
            child = popen(args, **kwargs)
            retry = True
        try:
            if retry and not _outside_jobs(child):
                raise PermissionError("unsafe inherited job: launch refused before resume")
            if holder is not None:
                tie = holder.tie(child)
            if not tied:
                tie = (f"{tie}; " if tie else "") + "untied: it outlives its starter by design"
            pid = getattr(child, "pid", None)
            started = _proc.started(pid) if type(pid) is int else None
            if started is None and type(pid) is int and holds_data:
                for delay in (0.025, 0.1):
                    time.sleep(delay)
                    started = _proc.started(pid)
                    if started is not None:
                        break
            if started is None and suspended and holds_data:
                raise OSError(f"{owner}'s {kind} pid {pid}: start time unknown")
            if started is not None:
                row = Row(pid, started, owner, os.getpid(), _proc.started(os.getpid()), kind,
                          command=[str(a) for a in args], at=time.time(), tie=tie, holds_data=bool(holds_data))
                registry = _ledger(ledger)
                try:
                    registry.add(row)
                except (OSError, TypeError, ValueError) as exc:
                    try:
                        registry.report_error(exc, pid if holds_data else None, started)
                    except OSError as error:
                        if suspended:
                            raise
                        # The child is already running. Keep its identity for TERM.
                        logging.getLogger(__name__).error("%s, tracking locally", error)
        except BaseException:
            if suspended:
                child.kill()  # CREATE_SUSPENDED, never resumed, no application code ran
            raise
        if suspended and not holder.resume(child):
            child.kill()  # the OS refused resume, so this child has never run
            raise OSError(f"{owner}'s {kind} pid {pid} could not be resumed")
    finally:
        if holder is not None and not tied and job is None:
            holder.close()
    if started is not None:
        with _MINE_LOCK:
            _MINE[row.pid] = row
    if holds_data or (started is not None and row.holds_data):
        # Popen.kill (and Windows terminate) would bypass the holder veto.
        # Install only after resume, so a failed suspended launch can be discarded.
        def refuse_force():
            message = f"refusing to force data holder {pid}"
            logging.getLogger(__name__).warning(message)
            raise HolderForceRefused(message)

        child.kill = refuse_force
        if nt:
            child.terminate = refuse_force
    return child


def mine(owner: str | None = None) -> list[Row]:
    """What this process started (spawn) for `owner` (None: for anyone)."""
    with _MINE_LOCK:
        return [r for r in _MINE.values() if owner is None or r.owner == owner]


def end_child(child, *, table=None, ledger=None, killer=None):
    """Replacement for child.kill() with launch identity and the locked holder veto."""
    with _MINE_LOCK:
        row = _MINE.get(child.pid)
    if row is None or child.poll() is not None or not _same(_table(table), row.as_proc()):
        return []
    return end_trees([row.as_proc()], Signal.KILL, 0, table=table, ledger=ledger,
                     killer=killer, rows=[row], protect={os.getpid()})


def end_owned(owner: str | None, sig: Signal, deadline: float, *, table=None, killer=None, ledger: Ledger | None = None,
              clock: Callable[[], float] | None = None, sleep: Callable[[float], None] | None = None,
              escalate: bool = False) -> list[dict]:
    """What this process started for `owner` (None: for anyone) ended, each with its tree (end_trees): TERM, and what
    has not ended by `deadline` reported, not killed (1.88.4); KILL (asked for outright) at once, never to a data
    holder. Taken from memory: nothing is read when nothing was started. A process still running ("left") keeps its
    ledger row, so liminal-stop finds it; a surviving holder also stays in memory in case its registration failed. Returns end_trees'."""
    rows = mine(owner)
    if not rows:
        return []
    out = end_trees([r.as_proc() for r in rows], sig, left(deadline, clock), table=table, killer=killer,
                    clock=clock, sleep=sleep, protect={os.getpid()}, rows=rows, escalate=escalate, ledger=ledger)
    still = {r["pid"] for r in out if r.get("how") == "left"}
    with _MINE_LOCK:
        for r in rows:
            if r.pid not in still or not row_holds_data(r):
                _MINE.pop(r.pid, None)
    for r in [r for r in rows if r.pid not in still]:
        try:
            _ledger(ledger).forget(r.pid, r.started)
        except (OSError, ValueError, TypeError) as exc:
            _ledger(ledger).report_error(exc)
    return out


def scrub_command(command) -> list[str]:
    """A command as it may be shown: the value after a word naming a key, a token, a password or a secret (`--api-key
    X`, `--token=X`) replaced."""
    out: list[str] = []
    hide = False
    for word in [str(w) for w in command or ()]:
        if hide:
            out.append("<hidden>")
            hide = False
            continue
        name, eq, _ = word.partition("=")
        if re.search(r"(key|token|password|secret|passwd)", name, re.I) and name.startswith("-"):
            if eq:
                out.append(f"{name}=<hidden>")
            else:
                out.append(word)
                hide = True
            continue
        out.append(word)
    return out


def stop_event_name(app: str) -> str:
    """The named event an app waits on for a graceful stop on Windows (1.87.0): Local\\liminal-stop-<app>.

    While a test runs (pytest sets PYTEST_CURRENT_TEST for each test) the name carries the test process's own suffix
    (1.88.2): a test that made, opened or set an app's event by its real name reached the real app on this machine,
    and a library suite run at 21:36 on 2026-11-24 stopped all four running apps that way. Outside a test the name is
    as before."""
    name = f"Local\\liminal-stop-{app}"
    if os.environ.get("PYTEST_CURRENT_TEST"):
        name += f"-test{os.getpid()}"
    return name


class StopEvent:
    """An app's stop event on Windows (1.87.0; the shutdown audit of 2026-11-24): a console-less pythonw hears no
    Ctrl+C and no SIGTERM, and `schtasks /End` kills outright, so liminal-signal sets this event before it ends
    anything and App.serve, which looks at it, stops in good order. Elsewhere it is never set (SIGTERM is). `k32`: a
    test's stand-in."""

    def __init__(self, name: str, k32=None):
        self.name = name
        self._k32 = k32
        self._handle = None
        if os.name == "nt" or k32 is not None:
            try:
                k = self._kernel32()
                self._handle = k.CreateEventW(None, 1, 0, name) or None  # manual reset, not set
            except (AttributeError, OSError):
                self._handle = None

    def _kernel32(self):
        if self._k32 is None:
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.CreateEventW.restype = ctypes.c_void_p
            k.CreateEventW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p]
            k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            k.WaitForSingleObject.restype = ctypes.c_uint32
            k.CloseHandle.argtypes = [ctypes.c_void_p]
            self._k32 = k
        return self._k32

    def is_set(self) -> bool:
        if self._handle is None:
            return False
        try:
            return self._kernel32().WaitForSingleObject(self._handle, 0) == 0  # WAIT_OBJECT_0
        except (AttributeError, OSError):
            return False

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle is not None:
            try:
                self._kernel32().CloseHandle(handle)
            except (AttributeError, OSError):
                pass


def set_stop_event(name: str, k32=None) -> bool:
    """The stop event `name` set, when an app holds it (OpenEventW, SetEvent). Whether one was."""
    if os.name != "nt" and k32 is None:
        return False
    try:
        if k32 is None:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenEventW.restype = ctypes.c_void_p
            k32.OpenEventW.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_wchar_p]
            k32.SetEvent.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = k32.OpenEventW(0x0002, 0, name)  # EVENT_MODIFY_STATE
        if not handle:
            return False
        try:
            return bool(k32.SetEvent(handle))
        finally:
            k32.CloseHandle(handle)
    except (AttributeError, OSError):
        return False


def install_handlers(target, signals_=None) -> Callable[[], None]:
    """This process's SIGTERM (and SIGBREAK on Windows, SIGHUP elsewhere) passed to `target.signal(TERM)`, on the main
    thread only. Returns what puts the old handlers back."""
    if threading.current_thread() is not threading.main_thread():
        return lambda: None
    names = signals_ or ("SIGTERM", "SIGBREAK" if os.name == "nt" else "SIGHUP")
    old: dict = {}

    def handler(signum, frame):  # noqa: ARG001 - the signal module's signature
        threading.Thread(target=target.signal, args=(Signal.TERM, deadline_in(TERM_TIMEOUT_S)),
                         name="liminal-signal", daemon=True).start()

    for name in names:
        number = getattr(_signals, name, None)
        if number is None:
            continue
        try:
            old[number] = _signals.signal(number, handler)
        except (OSError, ValueError):
            continue

    def restore() -> None:
        for number, was in old.items():
            try:
                _signals.signal(number, was)
            except (OSError, ValueError, TypeError):
                pass

    return restore


def _python_exe(path: str) -> bool:
    return Path(path or "").name.lower() in ("python", "python.exe", "pythonw.exe", "python3") or \
        re.fullmatch(r"python3(\.\d+)?", Path(path or "").name.lower()) is not None


LIMINAL_MODULE = re.compile(r"(?:^|\s)-m\s+liminal[_a-z0-9.]*\b", re.I)
LIMINAL_SCRIPT = re.compile(r"liminal-[a-z0-9-]+(?:\.exe)?$", re.I)


def is_liminal(p: Proc, venvs: Iterable[str | Path]) -> bool:
    """Whether a process is Liminal's by what it runs: a python of one of `venvs` (or a liminal-* script there) running
    a `-m liminal_...` module. Nothing else (a model server, mongod) is taken by its name: those only by the ledger."""
    folders = {os.path.normcase(str(Path(v))) for v in venvs if v}
    exe = os.path.normcase(str(Path(p.exe).parent)) if p.exe else ""
    if not exe or exe not in folders:
        return False
    if _python_exe(p.exe):
        return bool(LIMINAL_MODULE.search(p.cmdline or ""))
    return bool(LIMINAL_SCRIPT.search(Path(p.exe).name))


def venv_folders() -> list[str]:
    """Where Liminal's interpreters are: this one's folder and its base's (a venv's launcher runs the base's python as
    its child on Windows), and LIMINAL_VENVS (folders, os.pathsep apart)."""
    out = [str(Path(sys.executable).parent)]
    base = getattr(sys, "_base_executable", "") or ""
    if base:
        out.append(str(Path(base).parent))
    out += [v for v in (os.environ.get("LIMINAL_VENVS") or "").split(os.pathsep) if v.strip()]
    return out


# -- the proof of this user's key, for an app that is no liminal-net node yet ----------------------------------------
def proof(key: bytes) -> str:
    """What a signal or an ask carries to an app's route (PROOF_HEADER): an HMAC of PROOF_WORDS under this user's key
    (host.key(), the file liminal-net's handshake and host.py's pipes use), never the key."""
    import hashlib
    import hmac

    return hmac.new(bytes(key), PROOF_WORDS, hashlib.sha256).hexdigest()


def proof_ok(key: bytes, given: str) -> bool:
    import hmac

    return hmac.compare_digest(proof(key), str(given or ""))


# -- what an object is, asked: a read alone --------------------------------------------------------------------------
def shown_rows(rows: Iterable[Row]) -> list[dict]:
    """Ledger rows as they may be shown: each command's secrets hidden (scrub_command)."""
    return [{**asdict(r), "command": scrub_command(r.command)} for r in rows]


def mode_of(obj) -> dict:
    """An object's mode and deadlines, as `ask` answers them."""
    return {"mode": getattr(obj, "MODE", ON_DEMAND), "startDeadline": start_deadline(obj),
            "stopDeadline": stop_deadline(obj)}


def processes_of(name: str, ledger: Ledger | None = None) -> list[dict]:
    """What was started for `name`: this process's own rows, and the ledger's (other processes' spawns for it)."""
    rows = {r.pid: r for r in mine(name)}
    try:
        for r in _ledger(ledger).rows():
            if r.owner == name or r.owner == f"node:{name}":
                rows.setdefault(r.pid, r)
    except OSError:
        pass
    return shown_rows(rows.values())


def ask_of(plugin, what: str, ask: Callable[[str], object] | None = None, apis: Callable[[], dict] | None = None,
           ledger: Ledger | None = None):
    """A plugin asked what it is (`what`: status, interface, apis, needs, mode, processes), reading only. Its status only
    when it answers one that only reads (its READ_HOOKS: liminal_libs.internal.reads_of), asked through `ask` (its
    app's). Its own answer is passed as it is, as its page shows it."""
    name = getattr(plugin, "name", "") or type(plugin).__name__
    if what == "interface":
        return plugin.interface()
    if what == "mode":
        return {"name": name, **mode_of(plugin)}
    if what == "processes":
        return {"name": name, "processes": processes_of(name, ledger)}
    if what == "apis":
        if apis is not None:
            return apis()
        from .apis import as_dicts

        return {"apis": as_dicts(getattr(plugin, "apis", ()))}
    if what == "needs":
        needs = getattr(plugin, "needs", None)
        if callable(needs):
            return {"name": name, "needs": needs()}
        declared = getattr(plugin, "NEEDS", None)
        if declared is not None:
            return {"name": name, "needs": declared}
        return {"name": name, "needs": None, "why": "it declares no needs"}
    if what == "status":
        from .internal import reads_of

        gives = getattr(plugin, "gives", None)
        if not (callable(gives) and gives("status")):
            return {"name": name, "status": None, "why": "it answers no status"}
        if "status" not in reads_of(plugin):
            return {"name": name, "status": None, "why": "its status is not one that only reads: not asked"}
        try:
            return {"name": name, "status": (ask or plugin.ask)("status")}
        except Exception as e:  # noqa: BLE001 - what it could not say is said
            return {"name": name, "status": None, "why": f"{type(e).__name__}: {e}"}
    raise LookupError(f"nothing {what!r} to ask: status, interface, apis, needs, mode or processes")


def claims_held() -> list[str]:
    """The databases this process holds a claim on now (liminal_libs.claims; none when it was never imported)."""
    claims = sys.modules.get("liminal_libs.claims")
    if claims is None:
        return []
    with claims._process_lock:
        return [k for k, m in claims._process.items() if m.claims.held]


def give_back_claims() -> None:
    """Every claim this process holds given back (its end: what claims' atexit does, at once)."""
    claims = sys.modules.get("liminal_libs.claims")
    if claims is not None:
        claims._give_back()


def note(row: Row, ledger: Ledger | None = None) -> Row:
    """A process this process started, written down as spawn writes it (a launcher of its own, a test's stand-in)."""
    with _MINE_LOCK:
        _MINE[row.pid] = row
    registry = _ledger(ledger)
    try:
        registry.add(row)
    except (OSError, ValueError, TypeError) as exc:
        registry.report_error(exc, row.pid if row_holds_data(row) else None, row.started)
    return row


class FakeTable:
    """A process table of stand-ins (the conformance's node check, the tests): rows by id, each alive until a signal it
    heeds ends it. `ignores`: ids that do not heed TERM (only KILL ends them). Nothing real is looked up."""

    def __init__(self, rows: Iterable[Proc] = (), ignores: Iterable[int] = ()):
        self.rows = {p.pid: p for p in rows}
        self.ignores = set(ignores)
        self.sent: list[tuple[int, str]] = []

    def list(self) -> list[Proc]:
        return list(self.rows.values())

    def alive(self, pid: int) -> bool:
        return pid in self.rows

    def started(self, pid: int) -> int | None:
        p = self.rows.get(pid)
        return p.started if p is not None else None

    def send(self, pid: int, sig: Signal, group: bool = False) -> bool:  # the table is its own killer
        self.sent.append((pid, Signal.of(sig).value))
        if pid in self.rows and (Signal.of(sig) is Signal.KILL or pid not in self.ignores):
            del self.rows[pid]
        return True

    def shutdown(self, p: Proc) -> bool:  # a data holder's own clean end (OsKiller.shutdown's), heeded as TERM is
        self.sent.append((p.pid, "SHUTDOWN"))
        if p.pid in self.rows and p.pid not in self.ignores:
            del self.rows[p.pid]
        return True


class FakeClock:
    """A clock that moves only when slept on: a deadline is reached by its order, never by waiting."""

    def __init__(self, now: float = 1000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += max(seconds, 0.0)


class MemoryLedger(Ledger):
    """A ledger kept in memory (nothing written): the conformance's and the tests'."""

    def __init__(self, table=None):
        super().__init__(Path("<memory>"), table)
        self.kept: list[Row] = []
        self.vetoes = {}

    def report_error(self, exc, pid=None, born=None):
        super().report_error(exc)
        if pid is not None:
            self.vetoes[pid] = born

    def unrecorded(self, pid):
        return pid in self.vetoes and self.vetoes[pid] in (None, self.table.started(pid))

    def _read(self) -> list[Row]:
        return list(self.kept)

    def _write(self, rows: list[Row]) -> None:
        self.kept = list(rows)

    def _held(self):
        lock = self._lock

        class Held:
            def __enter__(self):
                lock.acquire()

            def __exit__(self, *exc):
                lock.release()
                return False

        return Held()


def open_database(connect, *args, **kwargs):
    """Register before handing control to a database driver."""
    path = args[0] if args else kwargs.get("database")
    memory = path in (":memory:", b":memory:")
    if kwargs.get("uri") and isinstance(path, str) and path.startswith("file:"):
        from urllib.parse import parse_qs, urlsplit

        uri = urlsplit(path)
        memory = uri.path == ":memory:" or parse_qs(uri.query).get("mode") == ["memory"]
    if not memory:
        register_data_holder()
    return connect(*args, **kwargs)
