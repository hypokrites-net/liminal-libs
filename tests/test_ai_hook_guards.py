"""D61 on the AI bases. Real dispatch, with a fake login, version runner, SDK and HTTP peers."""
from __future__ import annotations

import contextvars
import io
import socket
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from liminal_libs import deployment, egress, internal
from liminal_libs.apps import App, Refused, asking, authorization
from liminal_libs.assistants.assistant import Assistant, Model, Plan
from liminal_libs.assistants.plugin import AssistantPlugin
from liminal_libs.errors import Unauthorized
from liminal_libs.machines import ai, children, endpoint
from liminal_libs.machines.harness import Harness, Use
from liminal_libs.machines.modelserver import Instance, Kept, ModelServer, Seen

pytestmark = pytest.mark.usefixtures("no_outside")
PROGRAM, URL = asking.SPAWNS_USER_PROGRAM, asking.FETCHES_URL


class Frame(App):
    def session(self, handler):
        return handler

    def is_admin(self, session):
        return session == "admin"

    def page(self, plugin, hook, *args):
        with self.authorize_hook("admin", plugin, hook), asking.asking(asking.PAGE):
            return self.ask(plugin.name, hook, *args)


class Tool(Harness):
    name = "tool"

    def installed(self):
        return ai.Installed("", "tool", "found")

    def read_version(self, installed):
        return self.short([installed.path, "--version"])[1]

    def launch(self, folder, use, at, key=""):
        return children.Launch(("tool", use.model), cwd=folder)


class Server(ModelServer):
    name = "server"
    DEFAULT_PORT = 8777


class WebAssistant(AssistantPlugin):
    name = "vendor"
    assistant = Assistant
    plans = (Plan("free", "Free"),)
    models = (Model("tiny", "Tiny", 0, 0),)


class Runtime(Assistant):
    def connect(self, light=False):
        return self.open_runtime(light)


class SdkAssistant(WebAssistant):
    assistant = Runtime


@pytest.fixture
def frame():
    return Frame(log=lambda line: None)


@pytest.mark.parametrize("base,programs,urls", [
    (ai.AiPlugin, "setup run status refresh", ""),
    (Tool, "setup run status refresh use open install uninstall command", "install ask_models"),
    (Server, "setup run status refresh install uninstall start stop boot add_instance change_instance remove_instance "
             "set_key forget_key share log_of serving models", "install try_it models models_of add_instance change_instance"),
    (WebAssistant, "", "scan"),
    (SdkAssistant, "scan", "scan"),
])
def test_inherited_requirements_and_admin_proof(frame, base, programs, urls):
    class Plugin(base):
        SPAWNS_USER_PROGRAM_HOOKS = FETCHES_URL_HOOKS = ()  # a subclass cannot undo a base requirement

    plugin = Plugin()
    for hook in plugin.HOOKS:
        expected = {flag for flag, names in ((PROGRAM, programs), (URL, urls)) if hook in names.split()}
        assert internal.hook_flags(plugin, hook) == expected, hook
        if expected:
            assert frame.present("admin", plugin, hook)
            with pytest.raises(Refused), frame.authorize_hook("member", plugin, hook):
                pytest.fail("accepted a member")
            if hook in plugin.interface()["hooks"]:
                with asking.asking(asking.PAGE), pytest.raises(asking.AskRefused):
                    plugin.ask(hook)
    deployment.front_seen()
    for hook in programs.split():
        assert not frame.present("admin", plugin, hook)
    for hook in set(urls.split()) - set(programs.split()):
        assert frame.present("admin", plugin, hook)


@pytest.mark.parametrize("base", [ai.AiPlugin, Tool, Server])
def test_contract_stubs_and_present_need_no_host_access(base, monkeypatch):
    plugin = base()
    monkeypatch.setattr(plugin, "installed", lambda: pytest.fail("looked for the program"))
    deployment.front_seen()
    assert plugin.ask("present") is True
    assert plugin.instances() == ()
    for hook in ("instances", "settings", "scan"):
        assert hook not in plugin.interface()["hooks"]
        with pytest.raises(LookupError):
            plugin.ask(hook)


def test_desktop_admin_prepares_lines_and_runs_only_the_refresh_probe(frame, tmp_path):
    runner = Mock(return_value=(0, "1.2.3", ""))
    tool = Tool(ai.Outside(env={}, system="linux", wsl="", home=tmp_path, runner=runner, variables=lambda: ()))
    server = Server(ai.Outside(env={}, home=tmp_path))
    frame.attach(tool)
    frame.attach(server)
    frame.page(server, "add_instance", "box", "remote", "https://model.example")
    tool.out.env[tool.variable("use")] = Use("server/box", "tiny", str(tmp_path)).text()
    assert frame.page(tool, "status")["opensIn"] == str(tmp_path)
    assert "tiny" in frame.page(tool, "command")["lines"][-1]
    runner.assert_not_called()
    assert "1.2.3" in frame.page(tool, "refresh")["said"]
    runner.assert_called_once_with(["tool", "--version"], ai.SHORT_S)


def test_hosted_direct_reads_stop_before_discovery_and_launch(monkeypatch):
    class ProbingTool(Tool):
        def installed(self):
            pytest.fail("inspected installation")

        def status(self):
            pytest.fail("ran a subclass status probe")

    tool = ProbingTool()
    check = Mock(wraps=deployment.check_setting)
    monkeypatch.setattr(deployment, "check_setting", check)
    deployment.front_seen()
    assert tool.status()["applies"] is False
    with pytest.raises(PermissionError, match="hosted"):
        tool.refresh()
    check.assert_called_once()
    for choice in ("private-folder", "", None):
        check.reset_mock()
        with pytest.raises(PermissionError, match="hosted") as error:
            tool.command(choice)
        assert "private-folder" not in str(error.value)
        check.assert_called_once_with("harness folder", choice)


def test_front_during_login_read_refuses_the_kept_folder(monkeypatch):
    tool = Tool()

    def kept():
        deployment.front_seen()
        return Use("server/box", "tiny", "private-folder"), ""

    monkeypatch.setattr(tool, "_kept", kept)
    with pytest.raises(PermissionError, match="hosted"):
        tool.command()


def test_settings_and_build_are_lazy_but_an_sdk_scan_opens_a_program(frame):
    plugin = SdkAssistant()
    frame.attach(plugin)
    settings = plugin.ask("settings", {"VENDOR_MODEL": "tiny"})
    client = plugin.ask("build", SimpleNamespace(plugin=lambda name: settings))
    assert client.settings is settings
    client.open_runtime = Mock(return_value="connected")
    assert frame.page(plugin, "scan", client) == "connected"
    deployment.front_seen()
    with pytest.raises(Refused):
        frame.page(plugin, "scan", client)
    with pytest.raises(PermissionError):
        plugin.run_scan(client)
    client.open_runtime.assert_called_once_with(False)
    assert plugin.ask("build", SimpleNamespace(variables={})).settings == plugin.ask("settings", {})
    web = WebAssistant()
    with pytest.raises(Unauthorized, match="no key"):  # reaches the HTTP client's ordinary preflight
        web.run_scan(web.build(SimpleNamespace(variables={})))


@pytest.mark.parametrize("method", ["models", "answer"])
def test_custom_steps_of_the_standard_scan_also_need_desktop(method):
    class Plugin(WebAssistant):
        assistant = type("Custom", (Assistant,), {method: lambda *a: pytest.fail("ran SDK")})

    plugin = Plugin()
    assert internal.hook_flags(plugin, "scan") == {PROGRAM, URL}
    deployment.front_seen()
    with pytest.raises(PermissionError, match="hosted"):
        plugin.run_scan(plugin.build(SimpleNamespace(variables={})))


@pytest.fixture
def servers(frame):
    tool, server = Tool(), Server(ai.Outside(env={}))
    frame.attach(tool)
    frame.attach(server)
    return tool, server


def vault(server, instance):
    pairs = {server.variable("instances"): Kept({instance.name: instance}).text()}
    return SimpleNamespace(signed_in=True, keeps_settings=True, variables=lambda names: pairs)


def test_desktop_admin_asks_loopback_through_both_plugins(frame, servers):
    tool, server = servers
    server.login = vault(server, Instance("box", "found"))
    server.out.transport = Mock(return_value=endpoint.Reply(200, chunks=[b'{"data":[{"id":"tiny"}]}']))
    with pytest.raises(asking.AskRefused):
        frame.ask(tool.name, "ask_models", "server/box")
    server.out.transport.assert_not_called()
    assert frame.page(tool, "ask_models", "server/box")["models"] == ["tiny"]
    assert server.out.transport.call_args.args[:2] == ("GET", "http://127.0.0.1:8777/v1/models")


@pytest.mark.parametrize("where", ["local", "found"])
def test_hosted_refuses_local_servers_before_any_probe(servers, where, monkeypatch):
    _, server = servers
    deployment.front_seen()
    monkeypatch.setattr(server, "_live", lambda *a: pytest.fail("looked for a child"))
    monkeypatch.setattr(server, "_table", lambda: pytest.fail("inspected sockets"))
    monkeypatch.setattr(server, "look", lambda *a: pytest.fail("asked local server"))
    with authorization.as_user(vault(server, Instance("box", where))):
        for call in (lambda: server.add_instance("new", where), lambda: server.change_instance("box"),
                     lambda: server.models_of("box"), lambda: server.try_it("box", "tiny", "hello"), server.serving):
            with pytest.raises(PermissionError, match="hosted"):
                call()
        assert "hosted" in server.models()["note"]


def test_hosted_model_lookup_uses_request_vault_and_one_pinned_fetch(frame, servers, monkeypatch):
    tool, server = servers
    server.login = vault(server, Instance("box", "remote", "other.example", 443, tls=True))
    desktop = Seen(True, "desktop only")
    server._rt.seen["box"] = desktop
    remote = Instance("box", "remote", "model.example", 80, prefix="/api", plain=True)
    resolve = Mock(return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 80))])
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    sock = Mock()
    body = b'{"data":[{"id":"tiny"}]}'
    sock.makefile.return_value = io.BytesIO(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
    monkeypatch.setattr(endpoint, "_socket", Mock(return_value=sock))
    send = egress.safe_fetch
    closed = Mock()

    def watched(*args, **kwargs):
        assert endpoint._WATCH.get() is not None
        response = send(*args, **kwargs)
        closed.side_effect = response.close
        response.close = closed
        return response

    fetch = Mock(wraps=watched)
    monkeypatch.setattr(egress, "safe_fetch", fetch)
    deployment.front_seen()
    assert server.seen("box") is None and server.seen_facts() == {}
    with pytest.raises(LookupError):
        server.instance("box")
    with authorization.as_user(vault(server, remote)):
        assert frame.page(tool, "ask_models", "server/box")["models"] == ["tiny"]
        # Ollama and llama.cpp consult seen() immediately after super().models_of to filter the list.
        assert server.seen("box").models[0]["id"] == "tiny"
        with authorization.as_user(vault(server, remote)):
            assert server.seen("box") is None
        server.forget_seen("box")
        assert server.seen("box") is None
    assert server._rt.seen["box"] is desktop
    fetch.assert_called_once()
    closed.assert_called_once()
    assert fetch.call_args.args == ("http://model.example/api/v1/models",)
    assert fetch.call_args.kwargs["stream"] and fetch.call_args.kwargs["timeout"] == endpoint.LOOK_S
    resolve.assert_called_once()
    sock.connect.assert_called_once_with(("8.8.8.8", 80))
    assert b"Host: model.example\r\n" in b"".join(call.args[0] for call in sock.sendall.call_args_list)


def test_hosted_masking_is_scoped_to_one_request_and_thread():
    server = Server()
    deployment.front_seen()
    login = vault(server, Instance("box", "found"))
    with authorization.as_user(login):
        server._keep_secret("mask-me")
        assert server._scrubbed("mask-me") == ai.HIDDEN and not server._rt.secrets
        copied = contextvars.copy_context()
        results = []
        thread = threading.Thread(target=lambda: results.append(copied.run(server._scrubbed, "mask-me")))
        thread.start()
        thread.join(5)
        assert results == ["mask-me"]
    assert copied.run(server._scrubbed, "mask-me") == "mask-me"
    with authorization.as_user(login):
        assert server._scrubbed("mask-me") == "mask-me"


def test_model_endpoint_rechecks_mode_and_rejects_private_answers_and_custom_transport(monkeypatch):
    client = endpoint.Endpoint("https://model.example")
    transport = Mock()
    custom = endpoint.Endpoint("https://model.example", transport=transport)
    deployment.front_seen()
    monkeypatch.setattr(socket, "getaddrinfo", Mock(return_value=[
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443)) for ip in ("8.8.8.8", "127.0.0.1")]))
    monkeypatch.setattr(endpoint, "_socket", lambda *args: pytest.fail("opened a socket"))
    for at in (client, custom):
        with pytest.raises(endpoint.EndpointError):
            at.models()
    transport.assert_not_called()
