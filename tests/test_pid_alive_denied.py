"""On Windows a process that cannot be opened for lack of rights is alive, as on POSIX (R144)."""
from __future__ import annotations

from liminal_libs import proc


class _Kernel32:
    def __init__(self):
        self.error = 0

    def OpenProcess(self, access, inherit, pid):  # noqa: N802 - the Windows name
        self.error = proc.ERROR_ACCESS_DENIED if pid == 4242 else 87  # denied, or ERROR_INVALID_PARAMETER: no such
        return 0


def test_a_denied_process_is_alive_and_a_missing_one_is_not(monkeypatch):
    k = _Kernel32()
    monkeypatch.setattr(proc.sys, "platform", "win32")
    monkeypatch.setattr(proc, "_kernel32", lambda: (k, lambda: k.error))
    assert proc.pid_alive(4242) is True
    assert proc.pid_alive(4243) is False
