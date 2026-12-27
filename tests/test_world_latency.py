"""A slow source holds its own worker until the test advances its clock. Event timeouts are deadlock guards."""

import threading

import pytest
from test_netstat import Placing
from test_world import NOW, SERVERS, Clock, Feed, _nothing_real, traffic_of  # noqa: F401
from test_worldweb import Wall, framed

from liminal_libs import geo
from liminal_libs.machines import world, worldweb

pytestmark = pytest.mark.usefixtures("no_outside")


class Slow:
    """Run with a virtual clock. On the old synchronous path charge the caller the entire delay."""

    def __init__(self, clock, seconds):
        self.clock, self.seconds = clock, seconds
        self.entered, self.release = threading.Event(), threading.Event()
        self.workers = []
        self.calls = 0

    def __call__(self):
        self.calls += 1
        if threading.current_thread() is threading.main_thread():
            self.clock.t += self.seconds
            return
        self.workers.append(threading.current_thread())
        self.entered.set()
        assert self.release.wait(5)

    def finish(self):
        self.release.set()
        for worker in self.workers:
            worker.join(5)
            assert not worker.is_alive()


@pytest.fixture
def slow_web(monkeypatch, tmp_path):
    wall = Wall()
    _, web = framed(wall, folder=tmp_path)
    view = web.world_view()
    clock = view.clock
    view.wall = lambda: NOW + clock() - 1000
    traffic_of(view.book)
    held = {}

    def wait(read, seconds):
        slow = held.get(read.part)
        if read.part == "rules" and read.key[1] != 8765:
            slow = None
        if slow and not slow.release.is_set():
            assert slow.entered.wait(5)
            clock.t += seconds
        else:
            assert read.done.wait(5)

    monkeypatch.setattr(worldweb, "_wait", wait, raising=False)
    monkeypatch.setattr(geo, "available", lambda: (True, ""))
    yield web, wall, view, held
    for slow in held.values():
        slow.finish()
    web.detach()


def ports(page):
    return next(t for t in page["tables"] if t["title"] == "Busiest ports here")


@pytest.mark.parametrize("part", ["connections", "capture", "geoip", "hosts", "routes", "layers"])
def test_each_slow_read_leaves_the_counts_and_the_other_sections_usable(slow_web, monkeypatch, part):
    web, wall, view, held = slow_web
    delay = 30 if part == "capture" else 60
    slow = held[part] = Slow(view.clock, delay)
    net, feed = web.netstat_view(), Feed()
    view.capture_factory = lambda: feed
    obj, method, words = {
        "connections": (wall, "netstat_seen", "connections"),
        "capture": (feed, "open", "capture"),
        "geoip": (geo.GeoIP, "find", "GeoIP"),
        "hosts": (wall, "hosts_found", "hosts"),
        "routes": (web.world_routes(), "want", "routes"),
        "layers": (net.index, "layers", "layers"),
    }[part]
    original = getattr(obj, method)

    def delayed(*args, **kwargs):
        slow()
        return original(*args, **kwargs)

    monkeypatch.setattr(obj, method, delayed)
    start = view.clock()
    page = web.world()
    assert view.clock() - start < 2
    assert ports(page)["rows"][0][0] == "8765/tcp"
    assert words in str(page) and "still" in str(page)
    assert page["watching"]["running"] == (part != "capture")
    if part == "geoip":
        assert "GeoIP" in page["globe"]["note"] and "No GeoIP file" not in str(page)
    if part == "connections":
        assert worldweb.NO_FIREWALL not in str(page)
    if part == "capture":
        view.clock.t = start + 15  # the tab is still shown while the adapter opens
    web.world()
    assert slow.calls == 1
    view.clock.t = start + delay
    slow.finish()
    again = web.world()
    assert again["watching"]["running"] and "still being" not in str(again)
    if part == "connections":
        assert web.firewall() == wall.name
    if part == "geoip":
        assert "No GeoIP file" in again["globe"]["note"]


@pytest.mark.parametrize("part", ["capture", "geoip"])
def test_status_and_detach_do_not_join_an_open_and_late_resources_are_closed(tmp_path, monkeypatch, part):
    # The Windows status reads view.describe() twice. Neither call may take the opener's lock.
    feed = Feed()
    slow = Slow(Clock(), 30)
    view = world.WorldView("www", geo_folder=tmp_path, capture_factory=lambda: feed, clock=slow.clock)
    closed = []

    class File(Placing):
        def close(self):
            closed.append(True)

    if part == "capture":
        monkeypatch.setattr(feed, "open", slow)
    else:
        monkeypatch.setattr(geo.GeoIP, "find", lambda *a: (slow(), File())[1])
    opening = threading.Thread(target=view.touch if part == "capture" else view.geoip)
    opening.start()
    try:
        assert slow.entered.wait(5)
        for lock in (view._lock, view.watcher._lock):
            assert lock.acquire(blocking=False), "the open still holds a status lock"
            lock.release()
        assert not view.describe()["watching"]["running"]
        assert not view.describe()["geoip"]
        view.close()
        assert opening.is_alive()
    finally:
        slow.finish()
    assert view.closed and not view.running
    assert feed.closed == 1 if part == "capture" else closed == [True]


def test_status_never_asks_the_firewall_or_opens_the_layers_database(slow_web, monkeypatch):
    web, wall, view, _ = slow_web
    net = web.netstat_view()
    reader = Placing()
    reader.close = lambda: None
    monkeypatch.setattr(geo.GeoIP, "find", lambda folder: reader)
    web.world()
    asked = []
    monkeypatch.setattr(wall, "hosts_found", lambda *args: asked.append(args))
    monkeypatch.setattr(net.index, "sets", lambda: asked.append("sets"))
    monkeypatch.setattr(reader, "describe", lambda: asked.append("stat"))
    monkeypatch.setattr(wall.netstat_view().book, "describe", lambda: asked.append("database"))
    assert view.describe()["geoip"]["date"] == reader.date
    net.describe()
    wall.netstat_view().describe()
    assert asked == []


def test_one_slow_port_cannot_queue_the_other_ports_and_old_rules_are_dated(slow_web, monkeypatch):
    web, wall, view, held = slow_web
    slow = held["rules"] = Slow(view.clock, 60)
    asked = []

    def query(port, proto):
        asked.append(port)
        if port == 8765:
            slow()
        return [{"name": f"on {port}"}]

    monkeypatch.setattr(wall, "rules_covering", query)
    start = view.clock()
    page = web.world()
    assert view.clock() - start < 2
    first, second = ports(page)["details"][:2]
    assert "The firewall's rules are still being read." in first["note"]
    assert "on 22" in str(second)
    view.clock.t += 4
    again = ports(web.world())["details"]
    assert asked.count(8765) == 1
    assert world._iso(NOW) in str(again[1])
    assert "No rule" not in str(again[0])
    view.clock.t = start + 60
    slow.finish()
    assert "on 8765" in str(ports(web.world())["details"][0])
    assert "on 8765" not in str(first)


def test_a_name_server_that_never_answers_is_named_once_and_never_restarted(slow_web, monkeypatch):
    web, _, view, held = slow_web
    slow = held["dns"] = Slow(view.clock, 1000)
    web.PUBLIC_DNS = SERVERS
    monkeypatch.setattr(view, "geoip", lambda: Placing())
    view._resolve = lambda *args: (slow(), ("8.8.8.8", ""))[1]
    web.world()
    assert slow.entered.wait(5)
    view.clock.t += 12
    page = web.world()
    assert "The name server is still being asked for this network's public address." in page["globe"]["note"]
    assert slow.calls == 1 and ports(page)["rows"]
    web.detach()
    slow.finish()
    assert not view._public["address"]


def test_a_new_reply_can_describe_an_old_snapshot_or_none_yet(slow_web, monkeypatch):
    web, wall, _, _ = slow_web
    answer = {"rules": None, "at": None}

    def query(port, proto, dated=False):
        return answer if dated else []

    monkeypatch.setattr(wall, "rules_covering", query)
    first = ports(web.world())["details"][0]
    assert "still being read" in first["note"] and "No rule" not in str(first)
    answer.update(rules=[], at=NOW - 60)
    second = ports(web.world())["details"][0]
    assert "No rule" in second["note"] and world._iso(NOW - 60) in second["note"]


def test_the_cached_public_address_keeps_its_own_reading_time(slow_web, monkeypatch):
    web, _, view, held = slow_web
    slow = held["dns"] = Slow(view.clock, 60)
    web.PUBLIC_DNS = SERVERS
    monkeypatch.setattr(view, "geoip", lambda: Placing())
    view._resolve = lambda *args: (slow(), ("81.2.69.142", ""))[1]
    web.world()
    assert slow.entered.wait(5)
    view.clock.t += 60
    slow.finish()
    view.clock.t += 5
    assert f"Public address read at {world._iso(NOW + 60)}." in web.world()["globe"]["note"]


def test_reusing_hosts_and_connections_does_not_reset_their_time(slow_web, monkeypatch):
    web, wall, view, _ = slow_web
    net = web.netstat_view()
    net.clock, net.wall = view.clock, view.wall
    monkeypatch.setattr(wall, "netstat_seen", lambda: {"reading": {"at": NOW - 15}, "rows": []})
    web.world_show("hosts")
    first = web.world()
    assert f"Connections read at {world._iso(NOW - 15)}." in first["note"]
    view.clock.t += 4
    again = web.world()
    assert f"Hosts read at {world._iso(NOW)}." in again["note"]
    assert again["globe"]["updated"] == first["globe"]["updated"]


def test_waiting_for_hosts_does_not_hide_the_map_or_switch_the_choice(slow_web, monkeypatch):
    web, wall, view, held = slow_web
    slow = held["hosts"] = Slow(view.clock, 60)
    original = wall.hosts_found

    def query(what, query):
        if what == "places":
            slow()
        return original(what, query)

    monkeypatch.setattr(wall, "hosts_found", query)
    web.world_show("hosts")
    page = web.world()
    assert "recorded hosts are still being read" in page["note"]
    assert page["globe"]["showing"].startswith("Hosts recorded") and "layers" in page["globe"]
    assert not view.running and "watching" not in page
    view.clock.t += 60
    slow.finish()
    assert "Hosts" in [t["title"] for t in web.world()["tables"]]


def test_a_busy_firewall_and_adapter_and_file_share_one_page_budget(slow_web, monkeypatch):
    # A series of per-source timeouts must never add up to a missed two-second poll.
    web, wall, view, held = slow_web
    clock, feed = view.clock, Feed()
    for part in ("connections", "capture", "geoip", "layers"):
        held[part] = Slow(clock, 30 if part == "capture" else 60)
    view.capture_factory = lambda: feed
    monkeypatch.setattr(feed, "open", held["capture"])
    monkeypatch.setattr(wall, "netstat_seen", lambda: (held["connections"](), {"rows": []})[1])
    monkeypatch.setattr(geo.GeoIP, "find", lambda *args: held["geoip"]())
    monkeypatch.setattr(web.netstat_view().index, "layers", lambda: (held["layers"](), [])[1])
    before = clock()
    for _ in range(2):
        page = web.world()
        assert clock() - before < 2
        assert ports(page)["rows"] and "GeoIP file is still" in page["globe"]["note"]
        assert "capture is still" in page["note"] and "connections are still" in page["note"]
        layers = next(t for t in page["tables"] if t["title"] == "Internet infrastructure")
        assert "layers are still" in layers["note"]
        assert not view.describe()["watching"]["running"]
    assert all(s.calls == 1 for s in held.values())


def test_simultaneous_asks_join_before_any_second_read_starts(slow_web, monkeypatch):
    # Hold the first poll in its short wait. The second must use the result of that same poll.
    web, wall, view, held = slow_web
    slow = held["connections"] = Slow(view.clock, 60)
    monkeypatch.setattr(wall, "netstat_seen", lambda: (slow(), {"rows": []})[1])
    original = worldweb._wait
    joined = threading.Event()
    entered = threading.Event()

    def wait(read, seconds):
        if read.part == "connections":
            entered.set()
            assert joined.wait(5)
        original(read, seconds)

    monkeypatch.setattr(worldweb, "_wait", wait)
    pages = []
    first = threading.Thread(target=lambda: pages.append(web.world()))
    first.start()
    try:
        assert entered.wait(5)
        done = view._asking.done
        join = done.wait
        monkeypatch.setattr(done, "wait", lambda seconds: (joined.set(), join(seconds))[1])
        second = web.world()
    finally:
        joined.set()
        first.join(5)
    assert not first.is_alive() and pages == [second] and pages[0] is not second
    assert slow.calls == 1


def test_a_late_firewall_cannot_reselect_itself_or_recreate_views_after_detach(slow_web, monkeypatch):
    # Detach while the first poll is waiting, then let the old firewall finish after a new view exists.
    web, wall, view, held = slow_web
    slow = held["connections"] = Slow(view.clock, 60)
    monkeypatch.setattr(wall, "netstat_seen", lambda: (slow(), {"rows": []})[1])
    original = worldweb._wait

    def detach(read, seconds):
        original(read, seconds)
        if read.part == "connections":
            web.detach()

    monkeypatch.setattr(worldweb, "_wait", detach)
    assert "detached" in web.world()["note"]
    assert web.netstat_view(make=False) is None and web.world_view(make=False) is None
    assert view.closed and not view.running and "_routes" not in web.__dict__
    fresh = web.netstat_view()
    slow.finish()
    assert not web.firewall() and not fresh.describe()["reading"]
    assert web.world_view(make=False) is None and "_routes" not in web.__dict__


def test_the_wait_for_a_read_ends_after_the_seconds_it_was_given():
    """The other tests put a virtual clock in this place. Without a limit here the real page would stand still."""
    given = []

    class Done:
        def wait(self, seconds=None):
            given.append(seconds)

    class Read:
        done = Done()

    worldweb._wait(Read, 0.4)
    assert given == [0.4]


def test_a_page_that_is_made_for_one_person_is_never_handed_to_another(slow_web):
    """The page holds which keys the asking person has. Whoever asks meanwhile gets the page without them."""
    web, _wall, view, _held = slow_web

    class Active:
        person, answer = object(), {"tables": ["of somebody else"]}
        done = threading.Event()

    Active.done.set()
    view._asking = Active
    said = web.world()
    assert "of somebody else" not in str(said)
    assert "still being read" in str(said)
    # The same person who asks twice shares the one answer.
    Active.person = None
    assert web.world() == Active.answer
    view._asking = None
