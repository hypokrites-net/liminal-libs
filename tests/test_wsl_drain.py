"""Execute the drain's small POSIX shell subset with in-memory commands only."""
import fnmatch
import re
import shlex

import pytest

from liminal_libs.machines.wsl import DRAIN_SCRIPT


class Failed(Exception):
    pass


class Break(Exception):
    pass


class Guest:
    def __init__(self, states=("activating", "deactivating", "inactive"), versions=("28.1", "28.0"),
                 mount="/sys/fs/cgroup"):
        self.states = iter(states)
        self.state = "activating"
        self.versions = iter(versions)
        self.container = "db"
        self.docker = []
        self.jobs = set()
        self.unit_props = {}
        self.props = {"KillMode": "control-group", "KillSignal": "15"}
        self.cgroups = {"docker.service": "/system.slice/docker.service"}
        self.mount = mount
        self.procs = {f"{mount}/system.slice/docker.service/cgroup.procs": "42\n43"} if mount else {}
        self.survivors = ""
        self.files = {}
        self.writes = []
        self.functions = {}
        self.at_stop = {}
        self.errexit = False
        self.partial_stop = False
        self.loaded = {}
        self.waited = 0
        self.fail = None
        self.env = {}
        self.trap = ""
        self.output = []

    def systemctl(self, command, *args):
        if command == self.fail:
            raise Failed
        if command == "list-units":
            selected = next(a.split("=")[1].split(",") for a in args if a.startswith("--state="))
            state = "running" if self.state == "active" else self.state
            return f"docker.service loaded {state}" if state in selected else ""
        if command == "daemon-reload":
            self.loaded = self.files.copy()
        elif command == "show":
            _, prop, _, unit = args
            if prop == "Job" and self.partial_stop and unit in self.jobs:
                return "42"
            if prop == "ControlGroup":
                return self.cgroups.get(unit, "")
            if prop == "TriggeredBy":
                return "docker.socket"
            if prop == "ActiveState":
                if unit == "docker.socket":
                    return "inactive" if unit in self.jobs else "active"
                if unit in self.jobs:
                    self.state = next(self.states, self.state)
                    if "docker.socket" not in self.jobs:
                        self.state = "activating"
                    if self.state in ("inactive", "failed") and unit in self.cgroups and self.mount:
                        path = f"{self.mount}{self.cgroups[unit]}/cgroup.procs"
                        self.procs[path] = self.survivors
                return self.state
            value = self.props.get(prop, "yes" if prop == "SendSIGKILL" else "")
            value = self.unit_props.get(unit, {}).get(prop, value)
            for path, content in sorted(self.loaded.items()):
                if f"/{unit}.d/" in path:
                    for line in content.splitlines():
                        key, _, setting = line.partition("=")
                        if key == prop:
                            value = setting
            if prop == "KillSignal":
                return {"SIGTERM": "15", "SIGKILL": "9", "SIGINT": "2"}.get(value, value)
            return value
        elif command == "stop":
            assert args[0] == "--no-block"
            for unit in args[1:]:
                self.at_stop[unit] = self.systemctl("show", "-p", "KillSignal", "--value", unit)
            if self.partial_stop:
                self.jobs.add(args[1])
                raise Failed
            self.jobs.update(args[1:])
        elif command == "kill":
            self.state = "activating"  # Restart=always
        else:
            raise AssertionError(command)
        return ""

    def command(self, line):
        args = shlex.split(line)
        if args[0] == "timeout":
            args = args[2:]
        cmd, *args = args
        if cmd in self.functions:
            self.execute(self.functions[cmd])
        elif cmd == "set":
            self.errexit = "e" in args[0]
        elif cmd == "systemctl":
            return self.systemctl(*args)
        elif cmd == "docker":
            op = args[2]
            if op == "version":
                return next(self.versions)
            if op == "ps":
                return self.container
            self.docker.append(args[2:-1])
            self.container = ""
        elif cmd == "seq":
            return " ".join(map(str, range(1, int(args[0]) + 1)))
        elif cmd == "stat":
            assert args == ["-fc", "%T", "/sys/fs/cgroup"]
            return "cgroup2fs" if self.mount == "/sys/fs/cgroup" else "tmpfs"
        elif cmd == "cat":
            if args == ["/proc/1/comm"]:
                return "systemd"
            if args[0] not in self.procs:
                raise Failed
            return self.procs[args[0]]
        elif cmd == "printf":
            if "|" in args:
                return " ".join(row.split()[0] for row in args[1].splitlines() if row.strip())
            fmt, *values, redirect, path = args
            content = fmt.replace(r"\n", "\n") % tuple(values)
            self.writes.append(path)
            self.files[path] = (self.files.get(path, "") if redirect == ">>" else "") + content
        elif cmd == "rm":
            self.files.pop(args[-1], None)
        elif cmd == "sleep":
            self.waited += int(args[0])
        elif cmd == "echo":
            self.output.append(args[0])
        elif cmd == "exit":
            raise Failed
        elif cmd == "break":
            raise Break
        elif cmd not in ("mkdir", "set", "sync"):
            raise AssertionError(line)
        return ""

    def expand(self, text):
        text = re.sub(r"\$\{(\w+)%%\.\*\}", lambda m: self.env[m[1]].split(".")[0], text)
        text = re.sub(r"\$([A-Za-z_]\w*)", lambda m: self.env[m[1]], text.replace("$$", "1"))
        return re.sub(r"\$\(([^()]*)\)", lambda m: self.command(m[1]), text)

    def condition(self, expr):
        if " || " in expr:
            return any(self.condition(e) for e in expr.split(" || "))
        if " && " in expr:
            return all(self.condition(e) for e in expr.split(" && "))
        if expr.startswith("! "):
            try:
                if re.match(r"\w+=", expr[2:]):
                    key, value = expr[2:].split("=", 1)
                    self.env[key] = self.expand(value)
                else:
                    self.command(self.expand(expr[2:]))
            except Failed:
                return True
            return False
        args = shlex.split(self.expand(expr))[1:-1]
        if args[:2] == ["!", "-d"]:
            return args[2] not in ("/sys/fs/cgroup", self.mount)
        if len(args) == 2:
            op, value = args
            return {"-S": True, "-z": not value, "-n": bool(value)}[op]
        a, op, b = args
        if op == "-ge":
            return int(a) >= int(b)
        return {"=": a == b, "!=": a != b}[op]

    def execute(self, lines):
        lines = iter(lines)
        for line in lines:
            if line.endswith("() {"):
                body = []
                for inner in lines:
                    if inner == "}":
                        break
                    body.append(inner)
                self.functions[line.split("(")[0]] = body
            elif line.startswith(("for ", "if ")):
                yes, no = [], []
                block, depth = yes, 0
                for inner in lines:
                    if inner in ("fi", "done"):
                        if not depth:
                            break
                        depth -= 1
                    if inner == "else" and not depth:
                        block = no
                        continue
                    if inner.startswith(("if ", "for ")):
                        depth += 1
                    block.append(inner)
                else:
                    raise AssertionError("unterminated block")
                if line.startswith("if "):
                    self.execute(yes if self.condition(line[3:].removesuffix("; then")) else no)
                else:
                    _, key, _, expr = line.removesuffix("; do").split(" ", 3)
                    for item in self.expand(expr).split():
                        self.env[key] = item
                        try:
                            self.execute(yes)
                        except Break:
                            break
            elif line.startswith("case "):
                _, value, _, patterns, action = line.split(" ", 4)
                if any(fnmatch.fnmatchcase(self.expand(value).strip('"'), pat)
                       for pat in patterns[:-1].replace('""', "").split("|")):
                    if action.startswith("continue"):
                        return
                    self.execute([action.split(";;")[0]])
            elif line.startswith("trap "):
                self.trap = shlex.split(line)[1]
            elif re.match(r"\w+=", line):
                key, value = line.split("=", 1)
                try:
                    self.env[key] = self.expand(value.strip('"'))
                except Failed:
                    if self.errexit:
                        raise
                    self.env[key] = ""
            else:
                try:
                    self.command(self.expand(line))
                except Failed:
                    if self.errexit or line.startswith("exit "):
                        raise

    def run(self):
        success = True
        try:
            self.execute([s.strip() for s in DRAIN_SCRIPT.splitlines() if s.strip()])
        except Failed:
            success = False
        finally:
            if self.trap and self.trap != "-":
                try:
                    self.execute([self.trap])
                except Failed:
                    success = False
        return success


def test_failed_exit_trap_does_not_hide_script_error(monkeypatch):
    guest = Guest()
    guest.trap = "exit 1"

    def execute(lines):
        if lines == [guest.trap]:
            raise Failed
        raise AssertionError("script error")

    monkeypatch.setattr(guest, "execute", execute)
    with pytest.raises(AssertionError, match="script error"):
        guest.run()


@pytest.mark.parametrize("final", ["inactive", "failed"])
def test_drain_restart_always(final):
    guest = Guest(("activating", "deactivating", final))
    assert guest.run() and guest.output == ["drained"]
    assert guest.jobs == {"docker.service", "docker.socket"}
    assert guest.waited == 2 and guest.state == final
    assert not guest.files and not guest.loaded
    assert guest.docker == [["stop", "--signal", "TERM", "-t", "-1", "db"]]


@pytest.mark.parametrize("versions", [("20.10", "28"), ("28", "22.1")])
def test_legacy_guest(versions):
    guest = Guest(versions=versions)
    assert guest.run()
    assert guest.docker == [["kill", "--signal", "TERM", "db"]]


@pytest.mark.parametrize("prop,value", [("ExecStop", "podman rm -f"), ("ExecStopPost", "/bin/kill -9 $MAINPID"),
                                        ("ExecStop", "stop --retry TERM/10/KILL/5"),
                                        ("ExecStop", "kill -SIGKILL 123"), ("KillSignal", "9")])
def test_unsafe_stop(prop, value):
    guest = Guest()
    guest.props[prop] = value
    assert not guest.run() and not guest.jobs
    assert "unsafe stop" in guest.output[0] and not guest.writes


@pytest.mark.parametrize("prop", ["ExecStopPre", "ExecStop", "ExecStopPost"])
def test_any_stop_hook_refused_before_drop_ins(prop):
    guest = Guest()
    guest.unit_props["docker.socket"] = {prop: "rm -f /run/example.pid"}
    assert not guest.run() and not guest.jobs and not guest.writes
    assert "docker.socket" in guest.output[0] and "stop it inside the guest first" in guest.output[0]


@pytest.mark.parametrize("mode", ["process", "mixed", "none", ""])
def test_only_control_group_before_drop_ins(mode):
    guest = Guest()
    guest.props["KillMode"] = mode
    assert not guest.run() and not guest.jobs and not guest.writes
    assert "docker.service left" in guest.output[0]


@pytest.mark.parametrize("state", ["inactive", "failed"])
def test_terminal_unit_with_survivors_is_left(state):
    guest = Guest((state,))
    guest.survivors = "43"
    assert not guest.run() and "drained" not in guest.output
    assert "left" in guest.output[0] and "docker.service" in guest.output[0]


def test_hybrid_cgroup_mount():
    guest = Guest(mount="/sys/fs/cgroup/unified")
    assert guest.run() and guest.output == ["drained"]


def test_legacy_cgroup_layout_stops_polling():
    guest = Guest(states=("inactive",), mount=None)
    assert not guest.run() and guest.waited == 0
    assert "docker.service left (cgroup v1 layout not supported)" in guest.output


def test_unreadable_cgroup_is_left():
    guest = Guest(("inactive",))
    guest.cgroups["docker.socket"] = "/system.slice/docker.socket"
    assert not guest.run() and "drained" not in guest.output
    assert "docker.socket (cannot read cgroup)" in guest.output[0]


def test_custom_signal_survives_reload():
    guest = Guest()
    guest.props.update(KillSignal="2", SendSIGKILL="yes")
    assert guest.run() and guest.at_stop["docker.service"] == "2"


def test_later_override_blocks_stop_and_drain_removes_only_its_files():
    guest = Guest()
    later = "/run/systemd/system/docker.socket.d/zzz-local.conf"
    guest.files[later] = "[Socket]\nSendSIGKILL=yes"
    assert not guest.run() and not guest.jobs and guest.writes
    assert guest.loaded == guest.files == {later: "[Socket]\nSendSIGKILL=yes"}


@pytest.mark.parametrize("fail", ["daemon-reload", "stop"])
def test_unsubmitted_drain_cleans_up(fail):
    guest = Guest()
    guest.fail = fail
    assert not guest.run() and guest.writes and not guest.files and not guest.loaded


def test_drain_reports_retained_overrides():
    guest = Guest(("activating",))
    assert not guest.run() and guest.files and "retained" in guest.output[-1]
    assert guest.waited == 60 and "activating" in guest.output[0]


def test_failed_with_outstanding_job_is_not_done():
    guest = Guest(("failed",))
    guest.props["Job"] = "55"
    assert not guest.run() and guest.waited == 60 and guest.files

def test_partial_submission_keeps_protection_for_live_job():
    guest = Guest()
    guest.partial_stop = True
    assert not guest.run() and guest.jobs == {"docker.service"}
    assert guest.files == guest.loaded and guest.files and "retained" in guest.output[-1]
