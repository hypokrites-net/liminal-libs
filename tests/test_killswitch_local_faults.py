"""A local OS error is never taken for the server saying no (R45)."""
from __future__ import annotations

import errno

from liminal_libs import killswitch


def test_os_errors_of_this_machine_are_not_refusals():
    assert not killswitch.is_refusal(OSError(errno.EMFILE, "Too many open files"))
    assert not killswitch.is_refusal(PermissionError(errno.EACCES, "An attempt was made to access a socket in a way "
                                                     "forbidden by its access permissions"))
    assert killswitch.is_refusal(ConnectionError("WebSocket upgrade refused: HTTP/1.1 403 Forbidden"))
    assert killswitch.is_refusal("429 too many requests")
