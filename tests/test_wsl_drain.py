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
    def __init__(self, states=("activating", "deactivating", "inactive"), versions=("28.1", "28.0")):
        self.states = iter(states)
        self.state = "activating"
        self.versions = iter(versions)
        self.container = "db"
        self.docker = []
        self.jobs = set()
        self.props = {"KillMode": "control-group", "KillSignal": "15"}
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
            if prop == "TriggeredBy":
                return "docker.socket"
            if prop == "ActiveState":
                if unit == "docker.socket":
                    return "inactive" if unit in self.jobs else "active"
                if unit in self.jobs:
                    self.state = next(self.states, self.state)
                    if "docker.socket" not in self.jobs:
                        self.state = "activating"
                return self.state
            value = self.props.get(prop, "yes" if prop == "SendSIGKILL" else "")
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
        elif cmd == "cat":
            return "systemd"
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
        if " | grep " in expr:
            args = shlex.split(self.expand(expr))
            return bool(re.search(args[args.index("-Ei") + 1], args[2], re.I))
        if " || " in expr:
            return any(self.condition(e) for e in expr.split(" || "))
        if " && " in expr:
            return all(self.condition(e) for e in expr.split(" && "))
        if expr.startswith("! "):
            try:
                self.command(self.expand(expr[2:]))
            except Failed:
                return True
            return False
        args = shlex.split(self.expand(expr))[1:-1]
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
        try:
            self.execute([s.strip() for s in DRAIN_SCRIPT.splitlines() if s.strip()])
            return True
        except Failed:
            return False
        finally:
            if self.trap and self.trap != "-":
                try:
                    self.execute([self.trap])
                except Failed:
                    return False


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


def test_graceful_hooks_and_custom_signal_survive_reload():
    guest = Guest()
    guest.props.update(KillSignal="2", ExecStop="apachectl graceful-stop", ExecStopPost="rm -f /run/example.pid",
                       KillMode="mixed", SendSIGKILL="yes")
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
