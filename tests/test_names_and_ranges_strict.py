"""Names checked whole, a line break included (R134, R226); private means RFC 1918 or ULA (R133);
a mail scope's rule is named from any domain (R136)."""
from __future__ import annotations

import pytest

from liminal_libs.apps import Scope
from liminal_libs.instances import Refusal
from liminal_libs.machines import children, containers, netguard, rulegroups
from liminal_libs.machines.firewall import Rule, service_rules

pytestmark = pytest.mark.usefixtures("stand_in_environment")


def test_a_name_ending_in_a_line_break_is_refused():
    with pytest.raises(ValueError):
        Rule("web\n", owned=True)
    with pytest.raises(Refusal):
        containers.split_sid("jenkins/ci\n")
    assert not children.PLAIN.match("FOO\n") and children.PLAIN.match("FOO")
    assert not rulegroups.KEY.match("0123456789\n") and not containers.DIGEST.match("sha256:" + "0" * 64 + "\n")


def test_only_rfc1918_and_ula_are_private_for_routing():
    for p in ("127.0.0.0/16", "240.1.0.0/16", "198.18.0.0/16", "0.1.0.0/16", "192.0.2.0/24"):
        assert netguard.routable_found(p), p
    for p in ("10.20.0.0/16", "172.16.5.0/24", "192.168.1.0/24", "fd00:1::/64"):
        assert netguard.routable_found(p) == "", p


def test_a_mail_rule_is_named_from_a_domain_with_an_underscore(tmp_path):
    text = ("[login]\nscope = https://my_scope.example.test\nadmin = admin@liminal.my_scope.example.test\n\n[server]\n"
            "image = foxcpp/maddy:0.8\nports = 25:25\n")
    (rule,) = service_rules(Scope.parse(text))
    assert rule.name == "mail-my-scope-example-test"
