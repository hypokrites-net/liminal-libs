"""D61. Process policy for servers. A native application never calls start_serving.

The user's rule (2026-12-12, "opt-in + inferred", matching Xiu's Rust side): a
server is desktop when LIMINAL_DEPLOYMENT is unset or exactly "desktop" and
nothing infers hosted: a listener off loopback, a Login scope that is not local,
or an outside front's forwarding headers (web._observe_front). Any other value
of the setting is hosted. See docs/hosted.md.
"""
from __future__ import annotations

import logging
import os
import threading
from typing import Literal

Mode = Literal["desktop", "hosted"]
_mode: Mode | None = None
_lock = threading.Lock()
_log = logging.getLogger(__name__).info


def mode() -> Mode:
    """The current policy. No deployment setting is read on a native desktop."""
    return _mode or "desktop"


def hosted() -> bool:
    return mode() == "hosted"


def serving() -> bool:
    return _mode is not None


def plugin_enabled(name: str) -> bool:
    """Reserved for operator grants to individual broker-backed plugins. No grants yet."""
    return False


def check_setting(name: str, value):
    """Call at the consumer of a program, context, path, SQL, URL or SSH target.

    The caller identifies a sensitive field by its semantics. There is no list of
    spellings to bypass. Even an empty value could select the service's defaults.
    Never put the supplied value into a refusal.
    """
    if hosted():
        raise PermissionError(f"{name} cannot select a host resource in hosted mode")
    return value


def _euid() -> int | None:
    return os.geteuid() if hasattr(os, "geteuid") else None


def start_serving(*, address: str, scope_kind: str = "local", log=None) -> Mode:
    """Call before initializing a server's plugins and again for any further listener.

    The first call reads the environment and probes the host once. Later calls
    can only add evidence for hosted. No request or plugin can restore desktop.
    """
    global _mode, _log
    from .web import loopback

    if _euid() == 0:
        raise PermissionError("refusing to serve clients as root")
    with _lock:
        if log is not None:
            _log = log
        previous = _mode
        if scope_kind != "local" or not loopback(address):
            _mode = "hosted"
        elif previous is None:
            setting = os.environ.get("LIMINAL_DEPLOYMENT")
            _mode = "desktop" if setting is None or setting == "desktop" else "hosted"
        current = _mode
    if previous != current or log is not None:
        _log(f"serving clients in {current} mode")
    return current


def front_seen() -> None:
    """A front can first appear after startup. Revoke trust before dispatch."""
    global _mode
    with _lock:
        if _mode == "hosted":
            return
        _mode = "hosted"
    _log("front detected, serving clients in hosted mode until restart")
