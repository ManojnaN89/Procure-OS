"""The priority read from a request's words: only a situation (a stopped line, a broken machine, an emergency need) is an
emergency, never a good with the word in its name ("emergency stop buttons", "cost breakdown sheet")."""

import pytest

from p2p.agents import intake


@pytest.mark.parametrize(
    "words",
    [
        "need 10 emergency stop buttons for the new press",
        "please send the cost breakdown sheet and 5 gloves",
        "need 20 emergency exit signs",
        "need 4 emergency lights for the stores",
        "buy an emergency shower kit for the lab",
        "need 2 emergency eyewash showers",
        "price breakdown of the pump order is attached, need 10 gloves",
        "need 6 emergency lamps",
        "order 3 first aid kits, emergency kit refill",
        "need a breakdown report template printed",
        "Please send the breakdown of cost for line 3",
        "send the price breakdown for line 3 and the pump",
        "cost breakdown for pump P2",
        "please press down the lever, need 5 springs",
        "need a spare motor for line 2",
        "the line stoppage report is attached, need 10 gloves",
    ],
)
def test_a_good_with_the_word_emergency_or_breakdown_in_it_is_not_an_emergency(words: str) -> None:
    assert intake.priority_of(words) != "emergency"


@pytest.mark.parametrize(
    "words",
    [
        "the line stopped, need 5 bearings",
        "production is halted without a seal",
        "plant is down, need a motor today",
        "the coolant pump is down, need a seal",
        "machine has broken down, need a gearbox",
        "breakdown of the coolant pump, need a seal",
        "the main compressor broke down last night, need a valve",
        "Emergency: need 3 bearings",
        "this is an emergency, need a fuse",
        "emergency requirement of 10 gaskets",
        "need gloves on emergency basis",
        "Emergency purchase of gloves",
        "breakdown of compressor C-3, need a valve",
        "breakdown at line 2, need a belt",
        "breakdown in the packing line, need a sensor",
        "Line 2 stopped, need bearings by tomorrow",
        "Line A is down, need a belt",
        "line no. 3 stopped, need a sensor",
        "production line 2 halted, need a relay",
        "assembly line stopped, need a motor",
        "packing line has stopped, need a belt",
        "plant 1 is down, need a fuse",
        "machine M-12 broke down, need a spindle",
        "pump P3 is down, need a seal",
        "the CNC is down, need a chuck",
        "the boiler has stopped, need a valve",
    ],
)
def test_a_stopped_line_or_a_broken_machine_or_an_emergency_need_is_an_emergency(words: str) -> None:
    assert intake.priority_of(words) == "emergency"
