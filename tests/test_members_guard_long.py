"""A group of many members still gets its guard written (R46); a member's name with a quote is still refused."""
from __future__ import annotations

import pytest

from liminal_libs.linuxsys import plan
from liminal_libs.linuxsys.shared import Refused


def test_a_member_list_over_120_characters_is_guarded():
    names = [f"member{i:02d}abcde" for i in range(10)]  # 13 characters each: 139 joined
    line = plan.members_guard("liminal", names).sh(1)
    assert "'" + ",".join(sorted(names)) + "'" in line
    with pytest.raises(Refused):
        plan.members_guard("liminal", ["a'b"]).sh(1)
