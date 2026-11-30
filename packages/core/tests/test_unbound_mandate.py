# SPDX-License-Identifier: Apache-2.0
"""Silence on a mandate rail that binds no amount needs an adapter that honours the ceiling (04 §1.2)."""

from dataclasses import replace

from gap_core.authority import RailProfile
from gap_core.evaluate import evaluate
from gap_core.facts import Fact
from gap_core.testing import RAILS, repeat_spoke, scenario

VRP = RailProfile("xx:vrp", "human_at_setup", "not_bound", ("explicit_tap", "silent_with_notice"))


def silent_on(rail_id, *facts):
    spoke = repeat_spoke()
    spoke = replace(spoke, instruction=replace(spoke.instruction, rail_id=rail_id))
    base = scenario()
    inp = scenario(spoke=spoke, spoke_id=spoke.spoke_id, caller_id="clr_scheduler", rails={**RAILS, "xx:vrp": VRP},
                   caller=replace(base.caller, caller_id="clr_scheduler", assurance="key_bound"))
    fs = inp.facts
    for f in facts:
        fs = fs.with_fact(f)
    return evaluate(replace(inp, facts=fs))


def ceiling(value, verified=True):
    return Fact("merchant.honours_amount_ceiling", value, "host", verified, "capturer_signed")


def test_without_the_guarantee_a_silent_repeat_on_vrp_falls_back_to_a_tap():
    det = silent_on("xx:vrp")
    assert det.outcome == "allow" and det.approval_mode == "explicit_tap"
    assert det.approval_mode_set_by == "rail:xx:vrp:unbound_mandate"


def test_a_verified_ceiling_guarantee_allows_silence():
    assert silent_on("xx:vrp", ceiling(True)).approval_mode == "silent_with_notice"


def test_an_unverified_or_false_guarantee_does_not():
    assert silent_on("xx:vrp", ceiling(True, verified=False)).approval_mode == "explicit_tap"
    assert silent_on("xx:vrp", ceiling(False)).approval_mode == "explicit_tap"


def test_rails_that_are_not_unbound_mandates_are_untouched():
    assert silent_on("xx:wallet").approval_mode == "silent_with_notice"  # no authentication, but not a mandate rail
