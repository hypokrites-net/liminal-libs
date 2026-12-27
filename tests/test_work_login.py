"""An approved plan's work asks other plugins as the person who approved it (GitLab's install, 2026-12-26)."""
import threading
from types import SimpleNamespace

import pytest

from liminal_libs import internal
from liminal_libs.apps import as_user, asking, asking_login
from liminal_libs.machines import plans, standins


def seen_by_work():
    """What the work's own thread knows of who asks."""
    seen = []
    plan = SimpleNamespace(plan="p", work="", owner="o", action="a", subject="s", title="t")
    work = plans.Works("w-").begin(plan, "test", lambda _: seen.append(
        (asking.asker(), asking_login(), threading.current_thread() is not threading.main_thread())), str)
    work.thread.join(10)
    assert work.done
    return seen[0]


def test_a_work_carries_the_login_of_who_started_it():
    """Why: a protected ask from the work is checked against that login's live session. Without it every such ask was
    refused, so no service whose network needs the firewall could be installed."""
    login = SimpleNamespace(app=None)
    with as_user(login), asking.asking("docker"):
        assert seen_by_work() == ("docker", login, True)
    assert asking_login() is None


def test_a_work_that_nobody_started_carries_nobody():
    """Why: the change must not lend a login to work that has none."""
    assert seen_by_work() == (None, None, True)


@pytest.mark.parametrize("hook", ["apply_network", "network_work", "network_cancel", "network_plan", "decline_plan"])
def test_every_step_of_a_network_change_needs_the_admin(hook):
    """Why: `network_work` was not flagged. Its ask then dropped the admin's proof, and the install failed after the
    route was made."""
    assert internal.ROOT in internal.hook_flags(standins.StandInNetworkHost(), hook)
