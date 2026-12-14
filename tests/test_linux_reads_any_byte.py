"""A byte that is not UTF-8 in the probe's answer is replaced, not a UnicodeDecodeError (R143). No process started:
the runs are stand-ins that decode as subprocess does with the arguments they are given."""
from __future__ import annotations

import subprocess

import pytest

import liminal_libs.linuxsys as linuxsys
from liminal_libs import proctree
from liminal_libs.machines import linuxadmin

pytestmark = pytest.mark.usefixtures("stand_in_environment")

RAW = b"liminal:x:990:caf\xe9\n"


def _decoded(text, encoding, errors):
    if not text:
        return RAW
    return RAW.decode(encoding or "utf-8", errors or "strict")


def test_the_root_commands_probe_reads_a_latin1_byte(monkeypatch):
    def run(argv, **kw):
        out = _decoded(kw.get("text"), kw.get("encoding"), kw.get("errors"))
        return subprocess.CompletedProcess(argv, 0, out, out[:0])
    monkeypatch.setattr(linuxsys.subprocess, "run", run)
    assert linuxsys._run(["sh", "-c", "true"]).stdout == "liminal:x:990:caf�\n"


def test_the_pages_probe_reads_a_latin1_byte(monkeypatch):
    def run(argv, timeout, input=None, text=False, env=None, **_):
        out = _decoded(text, None, None)
        return subprocess.CompletedProcess(argv, 0, out, out[:0])
    monkeypatch.setattr(proctree, "run", run)
    assert linuxadmin.LinuxAdmin.linux_run(None, ["sh"], 5).stdout == "liminal:x:990:caf�\n"
