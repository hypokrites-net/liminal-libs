"""T1021: one MongoDB client per process (no client made for each ping), closed when the process goes quiet; mongod's
log rotated on each start and past ROTATE_BYTES, three compressed old logs kept. No mongod, no process, no network: a
fake MongoClient and temp files."""
from __future__ import annotations

import gzip
import os
from pathlib import Path

import pytest

pymongo = pytest.importorskip("pymongo")
from liminal_libs import mongo  # noqa: E402


class FakeClient:
    made: list["FakeClient"] = []

    def __init__(self, *a, **kw):
        self.kw, self.asked, self.closed = kw, [], False
        FakeClient.made.append(self)
        self.admin = self

    def command(self, name, *a, **kw):
        if self.closed:
            raise pymongo.errors.InvalidOperation("Cannot use MongoClient after close")
        self.asked.append(name)
        return {"ok": 1}

    def close(self):
        self.closed = True

    def __getitem__(self, name):
        return (self, name)


@pytest.fixture
def fake(monkeypatch):
    FakeClient.made = []
    monkeypatch.setattr(pymongo, "MongoClient", FakeClient)
    monkeypatch.setattr(mongo, "_clients", {})
    yield FakeClient
    mongo.close_clients()


# -- the churn ---------------------------------------------------------------------------------------------------------
def test_pings_share_the_processes_one_client(fake):
    assert all(mongo.running() for _ in range(20))
    assert len(fake.made) == 1 and fake.made[0].asked == ["ping"] * 20
    mongo.database()  # the documents' reads use the same client
    assert len(fake.made) == 1


def test_the_one_client_has_a_bounded_pool(fake):
    mongo.running()
    kw = fake.made[0].kw
    assert kw["maxPoolSize"] == mongo.POOL <= 16 and kw["maxIdleTimeMS"] == mongo.POOL_IDLE_MS and kw["minPoolSize"] == 0


def test_detach_closes_the_client_and_the_next_use_makes_a_new_one(fake):
    mongo.running()
    mongo.detach()
    assert fake.made[0].closed
    assert mongo.running() and len(fake.made) == 2 and not fake.made[1].closed


def test_the_keepers_end_closes_its_clients(fake):
    class Stop:
        n = 2

        def wait(self, timeout=None):
            Stop.n -= 1
            return Stop.n < 0  # one look, then its clients are gone

    mongo.keep(Path("nowhere"), Stop(), lambda m: None, starter=lambda d: None, answers=mongo.running,
               ender=lambda: None, alive=lambda pid: False, started_of=lambda p: 7)
    assert fake.made and all(c.closed for c in fake.made)


def test_a_failed_ping_is_false(fake, monkeypatch):
    def down(self, name, *a, **kw):
        raise pymongo.errors.ServerSelectionTimeoutError("nothing there")
    monkeypatch.setattr(FakeClient, "command", down)
    assert mongo.running() is False and len(fake.made) == 1


# -- the log -----------------------------------------------------------------------------------------------------------
def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode())
    return path


def test_mongod_is_told_to_rename_its_log_when_rotated(tmp_path):
    argv = mongo.args(tmp_path)
    assert argv[argv.index("--logRotate") + 1] == "rename" and "--logappend" in argv
    assert argv[argv.index("--logpath") + 1] == str(tmp_path / "logs" / "mongod.log")


def test_a_start_rotates_the_last_runs_log_and_keeps_three(tmp_path):
    logs = tmp_path / "logs"
    other = write(logs / "mongod.log.2026-12-20T04-10-17.gz", "another tool's")  # never touched
    for i in range(4):
        write(logs / "mongod.log", f"run {i}\n")
        kept = mongo.rotate_at_start(tmp_path, clock=lambda: 1_800_000_000 + i * 60)
    assert not (logs / "mongod.log").exists()
    assert [k.name for k in kept] == [p.name for p in sorted(logs.glob("mongod-rotated-*.log.gz"))]
    assert len(kept) == 3
    assert [gzip.decompress(k.read_bytes()).decode() for k in kept] == ["run 1\n", "run 2\n", "run 3\n"]
    assert other.exists() and not list(logs.glob("mongod.log.*[0-9]"))  # no plain renamed log left


def test_a_start_with_an_empty_log_rotates_nothing(tmp_path):
    write(tmp_path / "logs" / "mongod.log", "")
    assert mongo.rotate_at_start(tmp_path) == [] and (tmp_path / "logs" / "mongod.log").exists()


def test_two_starts_in_one_second_keep_both(tmp_path):
    for i in range(2):
        write(tmp_path / "logs" / "mongod.log", f"run {i}\n")
        mongo.rotate_at_start(tmp_path, clock=lambda: 1_800_000_000)
    assert len(list((tmp_path / "logs").glob("mongod-rotated-*.log.gz"))) == 2


def test_a_big_log_is_rotated_by_mongod_then_compressed(tmp_path):
    logs = tmp_path / "logs"
    write(logs / "mongod.log", "x" * 100)
    asked = []

    def ask():  # what mongod does on logRotate with --logRotate rename
        asked.append("logRotate")
        os.replace(logs / "mongod.log", logs / "mongod.log.2026-12-21T00-00-00")
        write(logs / "mongod.log", "")

    assert mongo.rotate_if_big(tmp_path, limit=1000, ask=ask) is False and not asked  # small: left
    assert mongo.rotate_if_big(tmp_path, limit=100, ask=ask) is True and asked == ["logRotate"]
    gz = logs / "mongod-rotated-2026-12-21T00-00-00.log.gz"
    assert gzip.decompress(gz.read_bytes()) == b"x" * 100 and not (logs / "mongod.log.2026-12-21T00-00-00").exists()


def test_rotate_if_big_asks_the_processes_client(fake, tmp_path):
    write(tmp_path / "logs" / "mongod.log", "x" * 10)
    assert mongo.rotate_if_big(tmp_path, limit=5)
    assert fake.made[0].asked == ["logRotate"]


def test_the_keeper_looks_at_the_log_every_check_while_the_server_answers(monkeypatch):
    now = [0.0]
    looked = []

    class Looks:
        n = 6

        def wait(self, timeout=None):
            now[0] += timeout
            Looks.n -= 1
            return Looks.n < 0

    def no_clock():
        raise AssertionError("a server that answers is never timed")

    said = []
    mongo.keep(Path("nowhere"), Looks(), said.append, starter=lambda d: None, answers=lambda: True,
               ender=lambda: None, alive=lambda pid: False, started_of=lambda p: 7, clock=no_clock, every=30.0,
               rotate=lambda: looked.append(now[0]) or True)
    assert looked == [60.0, 120.0, 180.0]  # 6 looks 30 s apart, ROTATE_CHECK_S 60
    assert sum("rotated and compressed" in s for s in said) == 3


def test_the_start_rotates_before_spawning(monkeypatch, tmp_path):
    from liminal_libs import mounts, proc

    order = []
    monkeypatch.setattr(mongo, "running", lambda *a, **k: False)
    monkeypatch.setattr(mongo, "startable", lambda: None)
    monkeypatch.setattr(mounts, "owner_only", lambda *a, **k: None)
    monkeypatch.setattr(proc, "acquire", lambda lock: True)
    monkeypatch.setattr(proc, "release", lambda lock: None)
    monkeypatch.setattr(mongo, "rotate_at_start", lambda d: order.append("rotate"))
    monkeypatch.setattr(mongo, "_spawn", lambda argv: order.append("spawn") or 99)
    monkeypatch.setattr(mongo, "_answers", lambda wait_s: True)
    assert mongo.start(tmp_path) == 99 and order == ["rotate", "spawn"]
