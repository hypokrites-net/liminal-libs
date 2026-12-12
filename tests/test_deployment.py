"""D61 server policy. No sockets, system probes or child processes."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from liminal_libs import config, deployment, peers, web
from liminal_libs.apps import App, authorization as auth
from liminal_libs.sources import registry
from liminal_libs.sources.plugin import Plugin

pytestmark = pytest.mark.usefixtures("no_outside")
LOCAL = "127.0.0.1"


@pytest.mark.parametrize("value", [None, "desktop"])
def test_desktop_unless_the_setting_names_another_mode(value, monkeypatch):
    # The user's rule (D61, 2026-12-12): opt-in + inferred, as Xiu's Rust side reads it.
    if value is None:
        monkeypatch.delenv("LIMINAL_DEPLOYMENT", raising=False)
    else:
        monkeypatch.setenv("LIMINAL_DEPLOYMENT", value)
    assert deployment.start_serving(address=LOCAL) == "desktop"


@pytest.mark.parametrize("value", ["", "unknown", "HOSTED", "desktop ", "Desktop", "hosted"])
def test_any_other_setting_is_hosted_and_read_once(value, monkeypatch):
    monkeypatch.setenv("LIMINAL_DEPLOYMENT", value)
    assert deployment.start_serving(address=LOCAL) == "hosted"
    monkeypatch.setenv("LIMINAL_DEPLOYMENT", "desktop")
    assert deployment.start_serving(address=LOCAL) == "hosted"


def test_tunnels_and_remote_shells_are_not_hosting_evidence(monkeypatch):
    # The user's answer: a remote path such as Tailscale or SSH does not by itself make a server hosted.
    for name in ("SSH_CONNECTION", "TUNNEL_TOKEN", "HTTPS_PROXY"):
        monkeypatch.setenv(name, "present")
    assert deployment.start_serving(address=LOCAL) == "desktop"


def test_native_root_is_unaffected_but_never_serves(monkeypatch):
    monkeypatch.setattr(deployment, "_euid", lambda: 0)
    monkeypatch.setenv("LIMINAL_DEPLOYMENT", "hosted")
    assert not deployment.hosted() and not deployment.serving()
    app = App(log=lambda message: None)
    app.LOGIN = True
    app.make_login = lambda: pytest.fail("root already initialized Login")
    with pytest.raises(PermissionError, match="root"):
        app.start(8765)
    assert not deployment.serving()


@pytest.mark.parametrize("address", ["0.0.0.0", "::", "192.168.1.2", "localhost", "", "bad"])
def test_each_listener_must_be_loopback(address):
    assert deployment.start_serving(address="::1") == "desktop"
    assert deployment.start_serving(address=address) == "hosted"


def test_domain_login_overrides_desktop_before_binding(monkeypatch):
    app = App(log=lambda message: None)
    app.LOGIN = True
    app._login_object = SimpleNamespace(scope=SimpleNamespace(kind="domain"))
    server = Mock(side_effect=RuntimeError("stand-in"))
    monkeypatch.setattr(web, "Server", server)
    with pytest.raises(RuntimeError, match="stand-in"):
        app.start(0)
    assert deployment.hosted()


@pytest.mark.parametrize("mark", ["X-Forwarded-For", "Forwarded", "x-forwarded-host", "Via"])
def test_front_latches_over_a_cached_owner_until_restart(mark, monkeypatch):
    log = []
    assert deployment.start_serving(address=LOCAL, log=log.append) == "desktop"
    monkeypatch.setenv("LIMINAL_DEPLOYMENT", "hosted")
    assert deployment.start_serving(address=LOCAL) == "desktop"  # environment read once
    conn = Mock()
    conn.getsockname.return_value = conn.getpeername.return_value = (LOCAL, 8765)
    peer = Mock(return_value=True)
    monkeypatch.setattr(peers, "same_account", peer)
    handler = SimpleNamespace(headers={"Host": LOCAL}, client_address=(LOCAL, 8765), connection=conn)
    assert web.local_only(handler) and web.from_this_machine(handler)
    refused = Mock()
    monkeypatch.setattr(web, "refuse", refused)
    handler.headers[mark] = ""
    assert not web.local_only(handler)
    del handler.headers[mark]
    assert not web.local_only(handler) and not web.this_account(handler)
    monkeypatch.setattr(web, "this_account", lambda h: True)
    assert not web.from_this_machine(handler)
    assert refused.call_count == 2 and peer.call_count == 1
    assert "desktop" in log[0] and "hosted" in log[-1]
    assert deployment.start_serving(address=LOCAL) == "hosted"


def test_a_linked_apps_own_mark_keeps_desktop_but_never_names_the_account(monkeypatch):
    # apps.binding.forward marks every linked-app request (T124a). The receiver stays desktop and
    # serves it, but the socket names the forwarding app, never the browser's account.
    assert deployment.start_serving(address=LOCAL) == "desktop"
    conn = Mock()
    conn.getsockname.return_value = conn.getpeername.return_value = (LOCAL, 8765)
    monkeypatch.setattr(peers, "same_account", Mock(return_value=True))
    monkeypatch.setattr(web, "refuse", Mock())
    handler = SimpleNamespace(headers={"Host": LOCAL, web.FRONT_HEADER: "1"},
                              client_address=(LOCAL, 8765), connection=conn)
    assert web.local_only(handler) and web.handed_on(handler)
    assert not web.this_account(handler) and not web.from_this_machine(handler)
    assert not deployment.hosted()
    del handler.headers[web.FRONT_HEADER]
    assert web.this_account(handler) and web.from_this_machine(handler)


def test_hosted_without_a_mark_never_probes_and_mode_is_reported(monkeypatch):
    deployment.start_serving(address=LOCAL, scope_kind="domain")
    handler = SimpleNamespace(headers={"Host": LOCAL}, client_address=(LOCAL, 8765), connection=Mock())
    monkeypatch.setattr(web, "refuse", Mock())
    monkeypatch.setattr(peers, "same_account", lambda *args: pytest.fail("account probe"))
    assert not web.this_account(handler) and not web.local_only(handler)
    app = App(log=lambda message: None, login=auth.EnvironmentLogin())
    assert app.user_login(handler) is None
    for path in ("/api/app", "/api/ui"):
        assert app.api(handler, "GET", path, {}, None)[1]["deployment"] == "hosted"
    from liminal_libs.ui import STATIC

    theme = (STATIC / "theme.js").read_text(encoding="utf-8")
    assert "dataset.deployment = ui.deployment" in theme and "ui.deployment === 'hosted'" in theme


@pytest.mark.parametrize("name", ["DOCKER_CONTEXT", "DOCKER_HOST", "KUBECONFIG", "users.exec", "ssh target",
                                 "program", "URL", "VCS remote", "SQL", "libvirt", "custom"])
def test_setting_consumer_rejects_even_a_default_context(name):
    assert deployment.check_setting(name, "choice") == "choice"
    deployment.front_seen()
    for value in ("private-choice", "", None):
        with pytest.raises(PermissionError) as refusal:
            deployment.check_setting(name, value)
        assert "private-choice" not in str(refusal.value)


def test_environment_cannot_change_mode_and_old_logins_are_revoked(monkeypatch):
    login = auth.EnvironmentLogin(env={"CHOICE": "ambient"})
    assert login.vector("choice") == "ambient"
    with pytest.raises(auth.Unauthorized):
        login.save("liminal_deployment", "desktop")
    with pytest.raises(config.ConfigError):
        config.UserEnvironment(registry=Mock()).save("LIMINAL_DEPLOYMENT", "desktop")
    assert auth.lent_login().signed_in
    deployment.front_seen()
    monkeypatch.setattr(auth.getpass, "getuser", lambda: pytest.fail("asked for OS account"))
    for operation in (login.user, login.names, lambda: login.vector("choice"), lambda: login.save("CHOICE", "x"),
                      auth.lent_login, lambda: auth.accept_licence(None, "data", title="Data"), lambda: auth._who(None)):
        with pytest.raises(auth.Unauthorized):
            operation()
    assert not login.signed_in and not login.variables(["CHOICE"])
    assert not auth.saved_variables() and not config.saved_user_keys()
    assert login.env == {"CHOICE": "ambient"}


class Vault(auth.Login):
    keeps_settings = True

    def __init__(self, user):
        self.name = user

    def user(self):
        return {"name": self.name}

    def vector(self, name):
        if name == "choice":
            return self.name
        raise auth.Unauthorized("missing")

    def setting(self, name):
        return None


def test_only_the_current_vault_no_environment_file_or_shared_login(monkeypatch):
    monkeypatch.setenv("UNSET", "ambient")
    monkeypatch.setattr(config, "read_env_file", lambda path: pytest.fail("file"))
    monkeypatch.setattr(registry, "variables", lambda: ("CHOICE", "UNSET"))
    plugin = Plugin()
    plugin.login = Vault("other")
    deployment.front_seen()
    assert not config.Settings.load(login=plugin.login).variables
    with pytest.raises(auth.Unauthorized):
        plugin.held_login()
    for name in ("one", "two"):
        with auth.as_user(Vault(name)) as own:
            assert plugin.held_login() is own
            assert config.Settings.load(env={"UNSET": "base"}).variables == {"CHOICE": name}
            assert auth.recall(own, "unset", lambda: pytest.fail("shared file")) is None
            assert auth._who(own) == name
    with pytest.raises(auth.Unauthorized):
        auth.keep(None, "choice", "x", lambda value: pytest.fail("shared file"))
