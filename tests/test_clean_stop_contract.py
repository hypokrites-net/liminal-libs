"""Shutdown boundary tests. All engines, drivers, sockets and processes are stand-ins."""
import os
import threading
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from liminal_libs import lifecycle as life, live, mongo, proc
from liminal_libs.machines import containerhost as host, dockerruntime as docker
from liminal_libs.storage import history, link


@pytest.fixture(autouse=True)
def _msvcrt_stand_in(monkeypatch):
    """Tests that set os.name to "nt" reach proc.exclusive's Windows lock. Off Windows, msvcrt does not exist, so a
    stand-in maps its byte-range lock onto the same flock the POSIX branch uses. On Windows the real module is used."""
    try:
        import msvcrt  # noqa: F401
        return
    except ModuleNotFoundError:
        pass
    import fcntl
    import sys

    def locking(fd, mode, nbytes):
        fcntl.flock(fd, fcntl.LOCK_UN if mode == 0 else fcntl.LOCK_EX | fcntl.LOCK_NB)

    monkeypatch.setitem(sys.modules, "msvcrt", NS(LK_UNLCK=0, LK_LOCK=1, LK_NBLCK=2, LK_RLCK=3, LK_NBRLCK=4, locking=locking))


@pytest.mark.parametrize("signal", [life.Signal.TERM, life.Signal.KILL])
def test_mixed_group_never_forces_child(signal):
    leader = life.Proc(11, 1, "worker", "worker", 1)
    child = life.Proc(12, 11, "db", "db", 2)
    table = life.FakeTable([leader, child], ignores={11, 12})
    clock = life.FakeClock()
    sent = []

    def send(pid, sig, group=False):
        sent.append((pid, sig, group))
        return table.send(pid, sig, group)

    row = life.Row(12, 2, "service", 11, 1, "db", holds_data=True)
    out = life.end_trees([leader], signal, 2, table=table, killer=NS(send=send),
                         rows=[row], escalate=True, force={12}, clock=clock, sleep=clock.sleep)
    assert {r["pid"]: r["how"] for r in out} == {11: "killed", 12: "left"}
    assert [s for s in sent if s[0] == 12] == [(12, life.Signal.TERM, False)]
    assert not any(group for _, _, group in sent)


@pytest.mark.parametrize("driver", ["sqlite", "duckdb", "mongo"])
def test_registered_before_driver(monkeypatch, tmp_path, driver):
    import duckdb
    import pymongo

    pid = os.getpid()
    ledger = life.MemoryLedger(life.FakeTable([life.Proc(pid, 1, "app", "app", 9)]))
    ledger.add(life.Row(pid, 9, "owner", 1, 1, "worker"))
    opened = []

    def connect(*args, **kwargs):
        opened.append(ledger.rows()[0].holds_data)
        return Mock()

    monkeypatch.setattr(link.sqlite3, "connect", connect)
    monkeypatch.setattr(duckdb, "connect", connect)
    monkeypatch.setattr(pymongo, "MongoClient", connect)
    monkeypatch.setattr(mongo, "_clients", {})
    monkeypatch.setattr(life, "_registered", None)
    with life.standins(ledger=ledger):
        {"sqlite": lambda: link.connect(":memory:"), "duckdb": history.Reader(None)._connect,
         "mongo": mongo.client}[driver]()
    assert opened == [False]
    if driver == "mongo":
        return
    with life.standins(ledger=ledger):
        if driver == "sqlite":
            link.connect(tmp_path / "persistent.db")
        else:
            def intercept(*args, **kwargs):
                connect()
                raise OSError("driver reached")

            monkeypatch.setattr(duckdb, "connect", intercept)
            monkeypatch.setattr(history, "ensure", Mock())
            with pytest.raises(OSError, match="driver reached"):
                history.archive_month(Mock(), tmp_path, "feed", "2026-01", spans=[])
    assert opened == [False, True]
    ledger.add(life.Row(pid, 9, "launcher", 1, 1, "worker"))
    assert ledger.rows()[0].holds_data


def test_lock_error_preserves_rows(tmp_path, monkeypatch):
    ledger = life.Ledger(tmp_path / "ledger", life.FakeTable([life.Proc(42, 1, "a", "a", 1)]))
    ledger.add(life.Row(42, 1, "db", 1, 1, "db", holds_data=True))
    before = ledger.path.read_bytes()
    monkeypatch.setattr(os, "open", Mock(side_effect=PermissionError("no lock")))
    with pytest.raises(PermissionError):
        ledger.forget(42)
    assert ledger.path.read_bytes() == before


def test_stale_process_lock_has_one_winner(tmp_path, monkeypatch):
    path = tmp_path / "writer.lock"
    path.write_text("7777 1")
    monkeypatch.setattr(proc, "pid_alive", lambda pid: pid == os.getpid())
    monkeypatch.setattr(proc, "started", lambda pid: 1)
    gate = threading.Barrier(2)
    results = []

    def contend():
        gate.wait()
        results.append(proc.acquire(path))

    writers = [threading.Thread(target=contend) for _ in range(2)]
    for t in writers:
        t.start()
    for t in writers:
        t.join(3)
    assert sorted(results) == [False, True]
    assert proc.owns(path)


def test_page_grace_and_hold_on_timeout():
    rt = Mock(graceful_stop=True)
    rt.hosted.return_value = [{"sid": "app/db", "platform": "", "spec": {"parts": [{"name": "db", "stop_s": 83}]},
                               "parts": [{"name": "db", "container": "instance", "state": "running"}]}]
    rt.stop.side_effect = TimeoutError("busy")
    page = Mock()
    page.targets.return_value = [NS(ready=True)]
    page.runtime_of.return_value = rt
    with pytest.raises(host.StopFailed, match="busy"):
        host.ContainerHost._stop_page_services(page)
    rt.stop.assert_called_once_with("instance", 83)
    page._let_go.assert_not_called()


def test_restart_rechecks_silent_stop(monkeypatch):
    rt = Mock(graceful_stop=True)
    rt.state.return_value = {"state": "running"}
    rt.stop.return_value = None
    page = Mock()
    page._do_stop = host.ContainerHost._do_stop.__get__(page)
    plan = NS(extra={"spec": {"id": "db"}}, title="restart", action="restart", subject="app/db")
    monkeypatch.setattr(host.ServiceSpec, "of", lambda spec: NS(parts=[NS(name="db", stop_s=44)]))
    with pytest.raises(host.StopFailed):
        host.ContainerHost._carry_out(page, Mock(), plan, NS(id="guest"), rt)
    page._let_go.assert_not_called()
    page._do_start.assert_not_called()
    rt.rename.assert_not_called()
    rt.start.assert_not_called()


def test_docker_never_arms_a_force_timeout():
    rt = docker.DockerRuntime(["docker"], Mock())
    rt.run = Mock(return_value=(0, '{"Client":{"Version":"28.1"},"Server":{"Version":"28.1"}}', ""))
    rt.state = lambda name: {"state": "running"}
    with pytest.raises(docker.DockerFailed):
        rt.stop("db", 81)
    rt.run.assert_called_with("stop", "--signal", "TERM", "-t", "-1", "db", timeout=81.0)


def test_keeper_rechecks_original_process(tmp_path):
    born = iter([12, 13])
    end = Mock()
    mongo.keep(tmp_path, NS(wait=lambda delay: True), lambda msg: None, starter=lambda path: 42,
               started_of=lambda pid: next(born), alive=lambda pid: True, ender=end)
    end.assert_not_called()


@pytest.mark.parametrize("replacement", ["pid", "birth", "exe", "folder", None])
def test_shutdown_checks_port_ownership(tmp_path, monkeypatch, replacement):
    import pymongo

    commands = []
    exe = tmp_path / "mongod"
    folder = tmp_path / "mongo"

    def command(name):
        commands.append(name)
        if name == "serverStatus":
            return {"pid": 51 if replacement == "pid" else 42}
        if name == "getCmdLineOpts":
            return {"argv": [str(tmp_path if replacement == "exe" else exe)],
                    "parsed": {"storage": {"dbPath": str(tmp_path if replacement == "folder" else folder)}}}
        return {}

    waited = []
    monkeypatch.setattr(mongo.time, "sleep", waited.append)
    monkeypatch.setattr(proc, "started", lambda pid: (4 if replacement == "birth" else 3)
                        if sum(waited) >= 0.01 else None)
    monkeypatch.setattr(life, "register_data_holder", lambda: None)
    monkeypatch.setattr(pymongo, "MongoClient", lambda *a, **kw: NS(admin=NS(command=command), close=lambda: None))
    mongo._asked_down(8765, 42, (exe, folder, 3))
    assert commands.count("shutdown") == int(replacement is None)
    if replacement != "pid":
        assert sum(waited) >= 0.01


def test_recorder_joins_and_retries_final_write(monkeypatch, tmp_path):
    recorder = live.Recorder(tmp_path / "fake", coins=(), sources=(), log=lambda msg: None)
    monkeypatch.setattr(live, "MAX_BUFFERED_BYTES", live.TRADE_BYTES)
    monkeypatch.setattr(live, "FLUSH_SECONDS", 0)
    recorder._pulls["feed"] = (object(), 0)
    events = []
    received = threading.Event()
    recorder._sockets["feed"] = NS(close=received.set)
    assert recorder._accept("feed", "A", {"id": 1})

    def producer():
        received.wait(2)
        events.append(recorder._accept("feed", "A", {"id": 2}))

    def write(store, batch, *args):
        assert not thread.is_alive()
        assert batch["feed", "A"] == [{"id": 1}]
        if "retry" not in events:
            events.append("retry")
            raise OSError("disk busy")
        events.append("saved")
        return 1

    def cut(store, source, state, note):
        recorder._pulls.pop(source)
        events.append(state)

    recorder._store = write
    recorder._end_pull = cut
    recorder.end_pulls = lambda store: events.append("complete")
    thread = threading.Thread(target=producer)
    thread.start()
    recorder._finish(object(), [thread])
    assert events == [False, "retry", "cut", "saved", "complete"]
    assert not recorder._buffer and recorder._pending == 0


def test_recorder_budget_includes_pending_write(monkeypatch, tmp_path):
    recorder = live.Recorder(tmp_path / "fake", coins=(), sources=())
    monkeypatch.setattr(live, "MAX_BUFFERED_BYTES", live.TRADE_BYTES)
    assert recorder._accept("feed", "A", {"id": 1})
    waiting = threading.Event()
    original = recorder._capacity.wait

    def wait():
        waiting.set()
        return original(timeout=2)

    monkeypatch.setattr(recorder._capacity, "wait", wait)
    thread = threading.Thread(target=recorder._accept, args=("feed", "A", {"id": 2}))

    def write(store, batch, *args):
        thread.start()
        assert waiting.wait(1) and not recorder._buffer
        return 1

    recorder._store = write
    recorder.flush(object())
    thread.join(2)
    assert not thread.is_alive() and recorder._buffer["feed", "A"] == [{"id": 2}]


def test_holder_registering_during_grace_is_left():
    table = life.FakeTable([life.Proc(30, 1, "app", "app", 3)], ignores={30})
    ledger = life.MemoryLedger(table)
    clock = life.FakeClock()

    def sleep(seconds):
        ledger.register_holder(30, 3)
        clock.sleep(seconds)

    with life.standins(table=table, ledger=ledger, killer=table, clock=clock, sleep=sleep):
        result = life.end_trees([table.rows[30]], life.Signal.TERM, 0.1, escalate=True)
    assert result[0]["how"] == "left" and result[0]["holdsData"]
    assert table.sent == [(30, "TERM")]


def test_stale_cleanup_does_not_erase_reused_pid():
    table = life.FakeTable([life.Proc(88, 1, "app", "app", 11)])
    ledger = life.MemoryLedger(table)
    ledger.register_holder(88, 11)
    ledger.forget(88, 10)
    assert ledger.rows()[0].holds_data

@pytest.mark.parametrize("contents", ["", "{", '{"rows":[{}]}', '{"rows":[null]}'])
def test_bad_ledger_allows_open_and_resume_but_vetoes_force(tmp_path, monkeypatch, contents):
    child = Mock(pid=73)
    raw_kill = child.kill
    job = Mock(kill_on_close=False)
    table = life.FakeTable([life.Proc(73, 1, "app", "", 4), life.Proc(os.getpid(), 1, "app", "", 5)])
    ledger = life.Ledger(tmp_path / "bad", table)
    ledger.path.write_text(contents)
    monkeypatch.setattr(life, "_MINE", {})
    monkeypatch.setattr(life, "_registered", None)
    monkeypatch.setattr(proc, "started", table.started)
    monkeypatch.setattr(os, "name", "nt")
    with life.standins(ledger=ledger):
        assert life.open_database(lambda path: path, "file.db") == "file.db"
        life.spawn(["derive"], "charts", "derive", tied=True, job=job, popen=Mock(return_value=child))
    job.resume.assert_called_once_with(child)
    assert life.mine("charts")[0].holds_data and not raw_kill.called
    assert ledger.rows() == [] and "unreadable" in ledger.error
    for pid in (73, os.getpid(), 74):
        table.rows[pid] = life.Proc(pid, 1, "app", "", 4)
        out = life.end_trees([table.rows[pid]], life.Signal.KILL, 0, table=table, killer=table, ledger=ledger, rows=[])
        assert out[0]["how"] == "left"
    assert not table.sent and ledger.path.read_text() == contents


@pytest.mark.parametrize("cause", ["tie", "birth"])
def test_unstarted_holder_cleanup(monkeypatch, cause):
    child = Mock(pid=72)
    job = Mock(kill_on_close=False)
    if cause == "tie":
        job.tie.side_effect = OSError("tie failed")
    monkeypatch.setattr(proc, "started", lambda pid: None)
    monkeypatch.setattr(os, "name", "nt")
    with pytest.raises(OSError):
        life.spawn(["db"], "charts", "scan", job=job, popen=Mock(return_value=child))
    child.kill.assert_called_once()
    job.resume.assert_not_called()


def test_live_marker_times_out_without_stealing(tmp_path):
    clock = life.FakeClock()
    table = life.FakeTable([life.Proc(74, 1, "a", "", 4)])
    ledger = life.Ledger(tmp_path / "ledger", table, clock, clock.sleep)
    marker = tmp_path / "ledger.lock"
    marker.write_text("74 4 live")
    assert ledger.rows() == [] and "busy" in ledger.error
    assert clock() < 1006 and marker.read_text() == "74 4 live"


def test_guard_unavailable_returns_false(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "open", Mock(side_effect=OSError("no locks")))
    assert proc.acquire(tmp_path / "guarded") is False


def test_database_registration_does_not_make_foreign_process_a_target():
    from liminal_libs.stop import SignalCommand

    table = life.FakeTable([life.Proc(74, 1, "other", "other", 4)])
    ledger = life.MemoryLedger(table)
    ledger.register_holder(74, 4)
    cmd = SignalCommand(table=table, ledger=ledger, venvs=[])
    assert not cmd.liminal_processes()


def test_external_runtime_requires_clean_stop():
    rt = Mock(spec=host.Runtime)
    with pytest.raises(host.StopFailed, match="graceful_stop"):
        host._stop_checked(rt, "db", 1)
    rt.stop.assert_not_called()


def test_parent_still_stops_after_page_failure(monkeypatch):
    parent = Mock()
    monkeypatch.setattr(host.MachinePlugin, "app_stopping", parent, raising=False)
    page = object.__new__(host.ContainerHost)
    page.services_stopping = Mock(side_effect=host.StopFailed("unreachable"))
    with pytest.raises(host.StopFailed):
        page.app_stopping()
    parent.assert_called_once()


def test_legacy_docker_uses_only_term():
    from liminal_libs.docker import stop_container

    run = Mock(return_value='{"Client":{"Version":"23.0"},"Server":{"Version":"20.10"}}')
    stop_container(run, "db", 4)
    assert [c.args for c in run.call_args_list[1:]] == [("kill", "--signal", "TERM", "db"), ("wait", "db")]


def test_verified_orphan_and_transient_birth(tmp_path, monkeypatch):
    row = life.Row(74, 4, "host:mongo", 9, 1, "mongod",
                   ["mongod", "--port", str(mongo.port()), "--dbpath", str(tmp_path / mongo.MONGO)])
    monkeypatch.setattr(life, "Ledger", lambda: NS(rows=lambda: [row]))
    shutdown = Mock(return_value=(True, 74))
    monkeypatch.setattr(mongo, "_asked_down", shutdown)
    monkeypatch.setattr(mongo, "stop", lambda **kw: kw["shutdown"]())
    waits = []
    monkeypatch.setattr(mongo.time, "sleep", waits.append)
    born = iter([None, 4, None, 4])
    mongo.keep(tmp_path, NS(wait=lambda delay: True), lambda msg: None, starter=lambda path: None,
               alive=lambda pid: pid == 74, started_of=lambda pid: next(born))
    assert len(waits) == 2 and min(waits) >= 0.01
    assert shutdown.call_args.args[1] == 74 and shutdown.call_args.args[2][-1] == 4


def test_secure_retries_failed_close_after_listener_returns():
    from liminal_libs import nodes

    event = threading.Event()
    hillock = NS(secured=event, ended={"stage": "failed"}, shutdown=Mock(side_effect=event.set))
    nodes._secure(hillock, Mock())
    hillock.shutdown.assert_called_once()


@pytest.mark.parametrize("registered,writer", [(False, False), (False, True), (True, False)])
def test_timed_close_protects_writes_and_reports_survivors(monkeypatch, registered, writer, caplog):
    monkeypatch.setattr(life, "claims_held", lambda: [])
    monkeypatch.setattr(life, "_registered", None)
    monkeypatch.setattr(life, "_holder_pid", None)
    if registered:
        ledger = life.MemoryLedger(life.FakeTable([life.Proc(os.getpid(), 1, "app", "", 5)]))
        with life.standins(ledger=ledger):
            life.open_database(Mock(), "store.db")
        assert ledger.rows()[0].holds_data
    monkeypatch.setattr(life, "end_owned", Mock(return_value=[]))
    gate = threading.Event()
    workers = []
    entered = threading.Event()

    def close():
        workers.append(threading.current_thread())
        if len(workers) == 2:
            entered.set()
        gate.wait(3)

    obj = NS(close=close, holds_data=writer)
    try:
        one = life.deliver(obj, life.Signal.TERM, life.deadline_in(0), within=True)
        many = life.deliver_all([("a", obj)], life.Signal.TERM, life.deadline_in(0), grace=0)
        assert one["how"] == many[0]["how"] == "late"
        assert entered.wait(1)
        assert "late close worker a" in caplog.text
        assert "liminal-signal-a" in life._wait_for_closes(0)
        assert "still running at exit" in caplog.text
    finally:
        gate.set()
        for thread in workers:
            thread.join(1)
    assert len(workers) == 2 and all(t.daemon == (not registered and not writer) for t in workers)


def test_failed_final_flush_keeps_recovery_copy(tmp_path, monkeypatch):
    import json

    recorder = live.Recorder(tmp_path / "fake", coins=(), sources=(), log=lambda msg: None)
    monkeypatch.setattr(live, "FLUSH_SECONDS", 0)
    recorder._store = Mock(side_effect=OSError("locked"))
    recorder._accept("feed", "A", {"id": 1})
    with pytest.raises(RuntimeError, match="recovery"):
        recorder._finish(object(), [])
    assert json.loads(next(tmp_path.glob("pending-*.json")).read_text()) == [["feed", "A", [{"id": 1}]]]
    assert recorder._store.call_count == 3 and recorder._pending == 1


def test_late_producer_reported(tmp_path):
    recorder = live.Recorder(tmp_path / "fake", coins=(), sources=())
    recorder.flush = Mock()
    thread = Mock()
    thread.name = "feed"
    with pytest.raises(TimeoutError, match="feed"):
        recorder._finish(object(), [thread])
    assert thread.join.call_args.args[0] <= 30

def test_repaired_ledger_protects_unrecorded_holder_but_not_reused_pid(tmp_path):
    table = life.FakeTable([life.Proc(73, 1, "feed", "", 4)])
    ledger = life.Ledger(tmp_path / "ledger", table)
    ledger.report_error(OSError("busy"), 73, 4)
    for birth, expected in [(4, "left"), (5, "killed")]:
        table.rows[73] = life.Proc(73, 1, "feed", "", birth)
        out = life.end_trees([table.rows[73]], life.Signal.KILL, 0, table=table, killer=table,
                             ledger=ledger, rows=[])
        assert out[0]["how"] == expected


def test_memory_uri_is_not_a_holder(monkeypatch):
    register = Mock()
    monkeypatch.setattr(life, "register_data_holder", register)
    life.open_database(Mock(), "file:shared?mode=memory&cache=shared", uri=True)
    register.assert_not_called()

def test_failed_close_retried_while_listening(monkeypatch):
    from liminal_libs import nodes

    failed = {"stage": "failed"}
    hill = NS(ended=failed, term=Mock())
    timers = []
    monkeypatch.setattr(threading, "Timer", lambda seconds, target: timers.append(target) or Mock())
    nodes._retry_close(hill, failed)
    timers[0]()
    hill.term.assert_called_once()
    hill.ended = {"stage": "late"}
    timers[0]()
    hill.term.assert_called_once()


def test_unknown_birth_allows_open_and_vetoes_force(tmp_path, monkeypatch):
    table = life.FakeTable()
    ledger = life.Ledger(tmp_path / "unknown", table)
    monkeypatch.setattr(life, "_registered", None)
    with life.standins(ledger=ledger):
        assert life.open_database(lambda path: path, "db") == "db"
    assert ledger.unrecorded(os.getpid())

def test_recorder_retains_only_copy_if_recovery_disk_full(tmp_path, monkeypatch):
    recorder = live.Recorder(tmp_path / "fake", coins=(), sources=(), log=lambda msg: None)
    monkeypatch.setattr(live, "FLUSH_SECONDS", 0)
    recorder._store = Mock(side_effect=[OSError("busy")] * 3 + [1])
    recorder._save_pending = Mock(side_effect=OSError("full"))
    recorder._accept("feed", "A", {"id": 1})
    recorder._finish(object(), [])
    recorder._save_pending.assert_called_once()
    assert recorder._store.call_args.args[1]["feed", "A"] == [{"id": 1}]
    assert recorder._pending == 0

def test_charts_cannot_supply_kill_on_close(monkeypatch):
    monkeypatch.setattr(os, "name", "nt")
    launch = Mock()
    with pytest.raises(ValueError, match="kill-on-close"):
        life.spawn(["scan", "--fetch"], "charts", "scan", tied=True,
                   job=Mock(kill_on_close=True), popen=launch)
    launch.assert_not_called()


def test_unreadable_force_guard_reports_left(monkeypatch, tmp_path):
    table = life.FakeTable([life.Proc(74, 1, "app", "", 4)])
    ledger = life.Ledger(tmp_path / "ledger", table)
    monkeypatch.setattr(os, "open", Mock(side_effect=PermissionError("blocked")))
    result = life.end_trees([table.rows[74]], life.Signal.KILL, 0, table=table, killer=table, ledger=ledger)
    assert result[0]["how"] == "left" and "unreadable" in result[0]["why"] and not table.sent

def test_double_failure_refuses_only_unprotected_holder(tmp_path, monkeypatch):
    table = life.FakeTable([life.Proc(72, 1, "agent", "", 9)])
    ledger = life.Ledger(tmp_path / "ledger", table)
    ledger.path.write_text("{")
    monkeypatch.setattr(ledger, "_veto", lambda pid: tmp_path)
    monkeypatch.setattr(life, "_registered", None)
    monkeypatch.setattr(proc, "started", table.started)
    monkeypatch.setattr(os, "name", "nt")
    job = Mock(kill_on_close=False)
    driver = Mock()
    child = Mock(pid=72)
    with life.standins(ledger=ledger):
        with pytest.raises(OSError, match="cannot mark holder"):
            life.open_database(driver, "file.db")
        driver.assert_not_called()
        life.open_database(driver, ":memory:")
        driver.assert_called_once()
        with pytest.raises(OSError, match="cannot mark holder"):
            life.spawn(["worker"], "service", "host", holds_data=True, job=job, popen=Mock(return_value=child))
    job.resume.assert_not_called()
    child.kill.assert_called_once()


def test_exact_abandoned_marker_reclaimed_by_next_ledger(tmp_path, monkeypatch):
    clock = life.FakeClock()
    table = life.FakeTable([life.Proc(os.getpid(), 1, "app", "", 5)])
    path = tmp_path / "ledger"
    with monkeypatch.context() as patch:
        patch.setattr(life, "_unlink_if", Mock(side_effect=PermissionError("busy")))
        with pytest.raises(PermissionError):
            life.Ledger(path, table, clock, clock.sleep).register_holder(os.getpid(), 5)
    assert clock() == pytest.approx(1000.08)
    clock = life.FakeClock()
    ledger = life.Ledger(path, table, clock, clock.sleep)
    assert ledger.rows()[0].holds_data and clock() == 1000


@pytest.mark.parametrize("owner", ["integrator", "third-party"])
def test_future_writers_never_tied(monkeypatch, owner):
    monkeypatch.setattr(os, "name", "nt")
    with pytest.raises(ValueError, match="kill-on-close"):
        life.spawn(["audit"], owner, "audit", job=Mock(kill_on_close=True), popen=Mock())


@pytest.mark.parametrize("safe", [True, False])
def test_breakaway_retry_checks_suspended_membership(monkeypatch, safe):
    monkeypatch.setattr(os, "name", "nt")
    def membership(handle, job, inside):
        inside._obj.value = int(not safe)
        return 1

    monkeypatch.setattr(life, "_kernel32", lambda: NS(IsProcessInJob=membership))
    monkeypatch.setattr(life, "_MINE", {})
    monkeypatch.setattr(proc, "started", lambda pid: 4)
    job, child = Mock(kill_on_close=False), Mock(pid=77, _handle=55)
    launch = Mock(side_effect=[PermissionError(), child])

    def start():
        return life.spawn(["audit"], "integrator", "audit", job=job, popen=launch, ledger=life.MemoryLedger())

    if safe:
        assert start() is child
        job.resume.assert_called_once()
    else:
        with pytest.raises(PermissionError, match="unsafe inherited"):
            start()
        job.resume.assert_not_called()
        child.kill.assert_called_once()
    assert launch.call_args.kwargs["creationflags"] & life.CREATE_SUSPENDED
    assert not launch.call_args.kwargs["creationflags"] & life.CREATE_BREAKAWAY_FROM_JOB


def test_child_helper_obeys_late_holder_registration(monkeypatch):
    table = life.FakeTable([life.Proc(42, 1, "feed", "", 7)], ignores={42})
    ledger = life.MemoryLedger(table)
    monkeypatch.setattr(life, "_MINE", {42: life.Row(42, 7, "app", 1, 2, "feed")})
    ledger.register_holder(42, 7)
    child = Mock(pid=42)
    child.poll.return_value = None
    assert life.end_child(child, table=table, ledger=ledger, killer=table)[0]["how"] == "left"
    child.kill.assert_not_called()
    assert table.sent == [(42, "SHUTDOWN")]


@pytest.mark.parametrize("state", ["created", "exited", "running"])
def test_legacy_term_race_requires_confirmed_exit(state):
    from liminal_libs.docker import DockerError, stop_container

    run = Mock(side_effect=["{}", DockerError("TERM failed"), state])
    if state == "running":
        with pytest.raises(DockerError):
            stop_container(run, "db", 2)
    else:
        stop_container(run, "db", 2)
    assert run.call_args.args == ("inspect", "--format", "{{.State.Status}}", "db")


def test_pending_replay_keeps_failed_copy_and_skips_other_store(tmp_path):
    recorder = live.Recorder(tmp_path / "db", coins=(), sources=(), log=lambda msg: None)
    trade = {"sip_timestamp": 1, "price": 2, "size": 1, "id": 1}
    recorder._accept("feed", "A", trade)
    pending = recorder._save_pending()
    other = tmp_path / "pending-trades-db-other-123.json"
    other.write_text("invalid")
    messages = []
    new = live.Recorder(tmp_path / "db", coins=(), sources=(), log=messages.append)
    new._store = Mock(side_effect=[OSError("busy"), 1])
    new._recover_pending(None)
    assert pending.exists() and "busy" in messages[-1]
    new._recover_pending(None)
    assert new._store.call_args.args[1:4] == ({("feed", "A"): [trade]}, {}, {})
    assert not pending.exists() and other.exists()


def test_rowless_mongo_launch_has_only_one_adopter(tmp_path, monkeypatch):
    from liminal_libs import mounts

    row = life.Row(74, 4, "host:mongo", 9, 1, "mongod",
                   ["mongod", "--port", str(mongo.port()), "--dbpath", str(tmp_path / mongo.MONGO)])
    monkeypatch.setattr(mongo, "running", lambda: False)
    monkeypatch.setattr(mongo, "startable", Mock())
    monkeypatch.setattr(mounts, "owner_only", Mock())
    monkeypatch.setattr(mongo, "_answers", lambda wait: True)
    monkeypatch.setattr(mongo, "_spawn", lambda args: 74)
    monkeypatch.setattr(mongo, "args", lambda data: row.command)
    monkeypatch.setattr(life, "mine", lambda owner: [row])
    monkeypatch.setattr(life, "ledger_path", lambda: tmp_path / "empty")
    monkeypatch.setattr(life.OsTable, "alive", lambda self, pid: pid == 74)
    monkeypatch.setattr(life.OsTable, "started", lambda self, pid: 4)
    assert mongo.start(tmp_path) == 74
    shutdown = Mock(return_value=(True, 74))
    monkeypatch.setattr(mongo, "_asked_down", shutdown)
    monkeypatch.setattr(mongo, "stop", lambda **kw: kw["shutdown"]())

    def adopt(wait):
        mongo.keep(tmp_path, NS(wait=wait), lambda msg: None, starter=lambda path: None,
                   alive=lambda pid: pid == 74, started_of=lambda pid: 4)

    def overlap(delay):
        adopt(lambda delay: True)
        shutdown.assert_not_called()
        return True

    adopt(overlap)
    shutdown.assert_called_once()

def test_refused_flush_preserves_admitted_trades_and_coverage(tmp_path, monkeypatch):
    rec = live.Recorder(tmp_path / "db", coins=(), sources=())
    rec._since["feed"] = 10
    trades = [{"id": i} for i in range(18)]
    for trade in trades:
        assert rec._accept("feed", "A", trade)
    monkeypatch.setattr(live, "MAX_BUFFERED_BYTES", 10 * live.TRADE_BYTES)
    rec._store = Mock(side_effect=OSError("busy"))
    with pytest.raises(OSError):
        rec.flush(None)
    assert rec._buffer["feed", "A"] == trades and rec._pending == len(trades)
    assert rec._since == {"feed": 10}


def test_linux_double_failure_keeps_running_holder(monkeypatch, tmp_path, caplog):
    table = life.FakeTable([life.Proc(72, 1, "agent", "", 9)], ignores={72})
    ledger = life.Ledger(tmp_path / "ledger", table)
    monkeypatch.setattr(ledger, "add", Mock(side_effect=OSError("full")))
    monkeypatch.setattr(ledger, "_veto", lambda pid: tmp_path)
    monkeypatch.setattr(life, "_MINE", {})
    monkeypatch.setattr(proc, "started", table.started)
    child = Mock(pid=72)
    raw = child.kill
    with monkeypatch.context() as patch:
        patch.setattr(os, "name", "posix")
        launched = life.spawn(["worker"], "app", "host", holds_data=True, ledger=ledger,
                              popen=Mock(return_value=child))
    assert launched is child and "cannot mark holder" in caplog.text
    assert life.mine("app")[0].holds_data
    life.end_owned("app", life.Signal.TERM, 0, table=table, killer=table, ledger=ledger)
    assert table.sent == [(72, "SHUTDOWN")] and life.mine("app")
    life.end_trees([table.rows[72]], life.Signal.KILL, 0, rows=[], table=table, killer=table,
                   ledger=life.MemoryLedger(table))
    assert table.sent == [(72, "SHUTDOWN")]
    raw.assert_not_called()


@pytest.mark.parametrize("token", ["", "74", "74 invalid", "bad None"])
def test_incomplete_marker_expires_by_mtime(tmp_path, monkeypatch, token):
    marker = tmp_path / "ledger.lock"
    marker.write_text(token)
    os.utime(marker, (1000, 1000))
    clock = life.FakeClock()
    wall = Mock(side_effect=[1001.99, 1002.0])
    monkeypatch.setattr(life.time, "time", wall)
    ledger = life.Ledger(tmp_path / "ledger", life.FakeTable([]), clock, clock.sleep)
    with ledger._held():
        assert clock() == pytest.approx(1000.02)
    assert not marker.exists()


@pytest.mark.parametrize("failure", ["write", "flush", "close", "fsync"])
def test_failed_marker_publication_removes_prefix(tmp_path, monkeypatch, failure):
    original = os.fdopen

    class Marker:
        def __init__(self, fd, mode):
            self.file = original(fd, mode)

        def __enter__(self):
            return self

        def write(self, mark):
            if failure == "write":
                raise OSError(failure)
            self.file.write(mark[:2] if failure in ("flush", "close") else mark)

        def flush(self):
            if failure == "flush":
                raise OSError(failure)
            self.file.flush()

        def fileno(self):
            return self.file.fileno()

        def __exit__(self, *args):
            self.file.close()
            if failure == "close":
                raise OSError(failure)

    monkeypatch.setattr(os, "fdopen", Marker)
    if failure == "fsync":
        monkeypatch.setattr(os, "fsync", Mock(side_effect=OSError(failure)))
    with pytest.raises(OSError, match=failure):
        with life.Ledger(tmp_path / "ledger", life.FakeTable([]))._held():
            pytest.fail("entered before publication succeeded")
    assert not (tmp_path / "ledger.lock").exists()


@pytest.mark.parametrize("body_error", [False, True])
def test_marker_cleanup_retries_preserve_body_error(tmp_path, monkeypatch, body_error):
    clock = life.FakeClock()
    ledger = life.Ledger(tmp_path / "ledger", life.FakeTable([]), clock, clock.sleep)
    unlink = life._unlink_if
    attempts = []

    def busy(lock, mark):
        attempts.append(clock())
        if body_error or len(attempts) < 5:
            raise PermissionError("busy")
        unlink(lock, mark)

    with monkeypatch.context() as patch:
        patch.setattr(life, "_unlink_if", busy)
        if body_error:
            with pytest.raises(ValueError, match="body"):
                with ledger._held():
                    raise ValueError("body")
        else:
            with ledger._held():
                pass
    assert attempts == pytest.approx([1000, 1000.02, 1000.04, 1000.06, 1000.08])
    marker = tmp_path / "ledger.lock"
    assert marker.exists() == body_error
    if body_error:
        assert life._left_markers[marker] == (os.getpid(), marker.read_text())
        with ledger._held():
            pass


def test_live_main_marker_blocks_until_release(tmp_path):
    clock = life.FakeClock()
    table = life.FakeTable([life.Proc(74, 1, "app", "", 4)])
    marker = tmp_path / "ledger.lock"
    token = "74 4 888-12345678"
    marker.write_text(token)
    os.utime(marker, (1000, 1000))

    def release(seconds):
        assert marker.read_text() == token
        clock.sleep(seconds)
        marker.unlink()

    ledger = life.Ledger(tmp_path / "ledger", table, clock, release)
    ledger.register_holder(74, 4)
    assert clock() > 1000 and ledger.rows()[0].holds_data and not marker.exists()


@pytest.mark.parametrize("owner", ["platform", "integrator"])
def test_confined_helper_stays_tied(monkeypatch, owner):
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(life, "_MINE", {})
    monkeypatch.setattr(proc, "started", lambda pid: 4)
    child = Mock(pid=71)
    job = Mock(kill_on_close=True)
    job.tie.return_value = "job"

    def launch(args, creationflags, **kwargs):
        if creationflags & life.CREATE_BREAKAWAY_FROM_JOB:
            raise PermissionError("confining job")
        assert creationflags & life.CREATE_SUSPENDED
        return child

    assert life.spawn(["tool"], owner, "helper", job=job, popen=launch, ledger=life.MemoryLedger()) is child
    job.tie.assert_called_once_with(child)
    job.resume.assert_called_once_with(child)
    assert not life.mine(owner)[0].holds_data


def test_holder_refusal_escapes_oserror_guard():
    assert issubclass(life.HolderForceRefused, RuntimeError)
    assert not issubclass(life.HolderForceRefused, OSError)


@pytest.mark.parametrize("command", [["audit", "run"], ["sync", "--extras-only"]])
def test_integrator_writer_handle_refuses_force(monkeypatch, command, caplog):
    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(life, "_MINE", {})
    monkeypatch.setattr(proc, "started", lambda pid: 4)
    child = Mock(pid=71)
    kill, terminate = child.kill, child.terminate
    launch = Mock(return_value=child)
    handle = life.spawn(command, "integrator", "fetch", job=Mock(kill_on_close=False),
                        popen=launch, ledger=life.MemoryLedger())
    assert launch.call_args.kwargs["creationflags"] & life.CREATE_BREAKAWAY_FROM_JOB
    assert life.mine()[0].holds_data
    assert life.row_holds_data(life.Row(71, 4, "integrator", 1, 1, "fetch", command=command))
    for force in (handle.kill, handle.terminate):
        with pytest.raises(life.HolderForceRefused, match="data holder 71"):
            try:
                force()
            except OSError:
                pass
    kill.assert_not_called()
    terminate.assert_not_called()
    assert "refusing to force" in caplog.text

def test_exit_joins_initial_nonwriter_after_first_open(monkeypatch):
    monkeypatch.setattr(life, "_detach_closes", False)
    monkeypatch.setattr(life, "_holder_pid", None)
    monkeypatch.setattr(life, "_registered", None)
    monkeypatch.setattr(life, "claims_held", lambda: [])
    worker = life._CloseWorker("late-open", lambda: None, NS())
    assert worker.daemon
    worker.join = Mock()
    monkeypatch.setattr(threading, "enumerate", lambda: [worker])
    ledger = life.MemoryLedger(life.FakeTable([life.Proc(os.getpid(), 1, "app", "", 5)]))
    with life.standins(ledger=ledger):
        life.register_data_holder()
    life._shutdown_closes()
    worker.join.assert_called_with()

def test_first_open_cannot_race_past_exit_join(monkeypatch):
    monkeypatch.setattr(life, "_detach_closes", False)
    monkeypatch.setattr(life, "_holder_pid", None)
    monkeypatch.setattr(life, "claims_held", lambda: [])
    worker = life._CloseWorker("late", lambda: None, NS())
    life._shutdown_closes()
    driver = Mock()
    with life.standins(ledger=life.MemoryLedger()):
        monkeypatch.setattr(threading, "current_thread", lambda: worker)
        with pytest.raises(RuntimeError, match="exit join"):
            life.open_database(driver, "store.db")
    driver.assert_not_called()
