"""The Linux probe's environment keeps the WSL distribution's name, so Liminal's own distribution is known (R44)."""
from __future__ import annotations

from liminal_libs import child_env
from liminal_libs.linuxsys import kernel


def test_the_distributions_name_reaches_the_probe(monkeypatch):
    monkeypatch.setattr("liminal_libs.deployment.hosted", lambda: False)
    env = child_env.inherited({"WSL_DISTRO_NAME": "Liminal-Ubuntu", "container": "podman", "MY_TOKEN": "x"})
    assert env == {"WSL_DISTRO_NAME": "Liminal-Ubuntu", "container": "podman"}
    assert kernel.read({}, env).wsl == "Liminal-Ubuntu"
