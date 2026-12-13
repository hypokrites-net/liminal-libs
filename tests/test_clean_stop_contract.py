"""Shutdown boundary tests. All engines, drivers, sockets and processes are stand-ins."""
import os
import threading
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from liminal_libs import lifecycle as life, live, mongo, proc
from liminal_libs.machines import containerhost as host, dockerruntime as docker
from liminal_libs.storage import history, link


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
def test_registered_before_driver(monkeypatch, driver):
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
    assert opened == [True]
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
    rt = Mock()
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
    rt = Mock()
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
    rt.run = Mock()
    rt.state = lambda name: {"state": "running"}
    with pytest.raises(docker.DockerFailed):
        rt.stop("db", 81)
    rt.run.assert_called_once_with("stop", "--signal", "TERM", "-t", "-1", "db", timeout=81.0)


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

    monkeypatch.setattr(proc, "started", lambda pid: 4 if replacement == "birth" else 3)
    monkeypatch.setattr(life, "register_data_holder", lambda: None)
    monkeypatch.setattr(pymongo, "MongoClient", lambda *a, **kw: NS(admin=NS(command=command), close=lambda: None))
    mongo._asked_down(8765, 42, (exe, folder, 3))
    assert commands.count("shutdown") == int(replacement is None)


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
