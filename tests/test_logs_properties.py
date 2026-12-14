"""T158: property tests (seeded random; hypothesis is no dev dependency here) for logs.py's rotation and reads.
Random sequences of write / rotate / tail across two threads and two processes (multiprocessing, no apps): no line
lost or doubled, no file deleted, `rotated()` strictly newest-first with ties broken by `-n`; a move interrupted
halfway is finished by the next rotation."""
from __future__ import annotations

import multiprocessing
import os
import random
import re
import threading
from datetime import datetime, timedelta, timezone

import pytest

from liminal_libs import logs

SEEDS = [1, 7, 158]
MOST = 300  # bytes past which a writer moves the log aside
DATED = re.compile(r"\.(\d{8}T\d{6}\.\d{6}Z)(?:-(\d+))?\.log$")


def _worker(path: str, who: str, seed: int, count: int) -> None:
    """One writer: `count` lines, each appended in one step, with random rotations and tails between them."""
    rng = random.Random(f"{seed}-{who}")
    for i in range(count):
        with logs.append_only(path) as f:
            f.write(f"{who} {i}\n".encode())
        step = rng.random()
        if step < 0.3:
            logs.move_aside(path, most=MOST)
        elif step < 0.4:
            got = logs.tail(path, rng.randint(1, 20), follow=False)
            assert all(len(t.split()) == 2 for t in got)


def _all_lines(path):
    return [t for p in logs.files_of(path) for t in p.read_text(encoding="utf-8").splitlines()]


def _order_key(p):
    m = DATED.search(p.name)
    return (m.group(1), int(m.group(2) or 0))


def _assert_newest_first(path):
    keys = [_order_key(p) for p in logs.rotated(path)]
    assert keys == sorted(keys, reverse=True) and len(set(keys)) == len(keys)  # strictly newest first


@pytest.mark.parametrize("seed", SEEDS)
def test_two_threads_and_two_processes_lose_and_double_no_line(tmp_path, seed):
    path = tmp_path / "liminal.log"
    count = 150
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_worker, args=(str(path), f"p{k}", seed, count)) for k in range(2)]
    threads = [threading.Thread(target=_worker, args=(str(path), f"t{k}", seed, count)) for k in range(2)]
    for w in procs + threads:
        w.start()
    for w in threads:
        w.join(60)
    for w in procs:
        w.join(60)
        assert w.exitcode == 0
    seen = sorted(_all_lines(path))
    want = sorted(f"{who} {i}" for who in ("p0", "p1", "t0", "t1") for i in range(count))
    assert seen == want  # none lost, none doubled
    moved = logs.rotated(path)
    assert moved and all(p.stat().st_size > 0 for p in moved)  # every moved file kept, none emptied
    _assert_newest_first(path)
    for who in ("t0", "t1"):  # each writer's own lines, read newest file last, come in the order written
        mine = [int(t.split()[1]) for p in reversed(logs.files_of(path))
                for t in p.read_text(encoding="utf-8").splitlines() if t.startswith(who + " ")]
        assert mine == list(range(count))


@pytest.mark.parametrize("seed", SEEDS)
def test_random_clocks_keep_rotated_newest_first_and_tail_the_last_lines(tmp_path, seed):
    """Moves at random times, the clock stepping back and repeating microseconds: the order of `rotated()` is the
    order of the moves (`_after_newest`), ties broken by `-n`, and `tail` gives the last lines written."""
    rng = random.Random(seed)
    path = tmp_path / "x.log"
    base = datetime(2026, 12, 14, 12, 0, 0, tzinfo=timezone.utc)
    at, made, written = base, [], []
    for i in range(400):
        with logs.append_only(path) as f:
            f.write(f"line {i}\n".encode())
        written.append(f"line {i}")
        if rng.random() < 0.25:
            at = at + timedelta(microseconds=rng.choice([-5000, -1, 0, 0, 1, 2000]))
            got = logs.move_aside(path, at)
            assert got is not None and not path.exists()
            made.append(got)
        if rng.random() < 0.2:
            n = rng.randint(1, 50)
            assert logs.tail(path, n, follow=False) == written[-n:]
    assert logs.rotated(path) == list(reversed(made))  # newest first, as moved
    _assert_newest_first(path)
    assert sorted(_all_lines(path)) == sorted(written)


class _PosixOs:
    """`os` as logs' POSIX branch sees it (the stand-in of test_log_rotation), with `unlink` refusable."""

    name = "posix"

    def __init__(self, real, unlink):
        self._real, self._unlink = real, unlink

    def __getattr__(self, attr):
        return getattr(self._real, attr)

    def unlink(self, path):
        return self._unlink(path)

    def rename(self, src, dst):
        return self._real.replace(src, dst)


@pytest.mark.parametrize("seed", SEEDS)
def test_a_move_interrupted_halfway_is_finished_by_the_next_rotation(tmp_path, monkeypatch, seed):
    """The new name made, the old one's removal refused at random (a held file over drvfs): the next rotation
    finishes that move first; no name is made twice for one file, no line lost or doubled, none deleted."""
    rng = random.Random(seed)
    path = tmp_path / "liminal.log"
    refuse = [False]

    def unlink(p):
        if refuse[0] and os.path.normcase(str(p)) == os.path.normcase(str(path)):
            raise PermissionError(13, "refused (held)")
        return os.unlink(p)

    monkeypatch.setattr(logs, "os", _PosixOs(os, unlink))
    monkeypatch.setattr(logs, "_renameat2", lambda source, target: False)
    written, at = [], datetime(2026, 12, 14, tzinfo=timezone.utc)
    for i in range(200):
        with logs.append_only(path) as f:
            f.write(f"line {i}\n".encode())
        written.append(f"line {i}")
        if rng.random() < 0.3:
            was_half = path.exists() and os.stat(path).st_nlink > 1
            before = set(logs.rotated(path))
            refuse[0] = rng.random() < 0.5
            at += timedelta(seconds=1)
            got = logs.move_aside(path, at)
            after = set(logs.rotated(path))
            if was_half and not refuse[0]:
                assert after == before and got in before and not path.exists()  # finished, no new name
            assert before <= after  # nothing deleted
            _assert_newest_first(path)
            seen = [t for p in logs.files_of(path) for t in p.read_text(encoding="utf-8").splitlines()]
            assert sorted(seen) == sorted(written)  # each line once, the half-moved file read once
    refuse[0] = False
    logs.move_aside(path, at + timedelta(seconds=1))
    assert not path.exists() or os.stat(path).st_nlink == 1
    assert all(not os.path.samefile(a, b) for a in logs.rotated(path) for b in logs.rotated(path) if a != b)
