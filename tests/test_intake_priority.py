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
    ],
)
def test_a_stopped_line_or_a_broken_machine_or_an_emergency_need_is_an_emergency(words: str) -> None:
    assert intake.priority_of(words) == "emergency"
