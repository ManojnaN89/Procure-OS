"""The operating profiles (WP2): every profile answers for every setup area, and the words are the three the checklist
understands. No database: these are the catalogue's own promises."""

import pytest

from p2p.platform import profiles, readiness


def test_every_profile_says_what_it_does_about_every_area() -> None:
    areas = {a.code for a in profiles.AREAS}
    for profile in profiles.PROFILES:
        assert set(profiles.MATRIX[profile.code]) == areas, profile.code
        for area, applicability in profiles.MATRIX[profile.code].items():
            assert applicability in profiles.APPLICABILITY, (
                profile.code,
                area,
                applicability,
            )


def test_the_four_profiles_are_the_ones_the_company_can_choose() -> None:
    assert [p.code for p in profiles.PROFILES] == [
        profiles.MANUFACTURING_ERP_ORDERS,
        profiles.MANUFACTURING_ERP,
        profiles.MANUFACTURING_STANDALONE,
        profiles.SERVICES_TRADING,
    ]
    assert profiles.DEFAULT == profiles.MANUFACTURING_STANDALONE


def test_an_erp_profile_makes_the_items_the_erps_and_only_one_of_them_leaves_mrp_to_the_erp() -> None:
    """A1: the ERP sends production orders and MRP nets them here. A2: the ERP sends its own MRP results. B: neither."""
    assert [profiles.has_erp(p.code) for p in profiles.PROFILES] == [True, True, False, False]
    assert profiles.mrp_mode(profiles.MANUFACTURING_ERP_ORDERS) == "local"
    assert profiles.mrp_mode(profiles.MANUFACTURING_ERP) == "erp"
    assert profiles.mrp_mode(profiles.MANUFACTURING_STANDALONE) == "local"
    assert profiles.mrp_mode(None) == "local"
    assert not profiles.manufactures(profiles.SERVICES_TRADING)
    assert profiles.manufactures(profiles.MANUFACTURING_ERP_ORDERS) and profiles.manufactures(None)
    shown = {p["code"]: p["has_erp"] for p in profiles.view(None)["profiles"]}
    assert shown == {p.code: profiles.has_erp(p.code) for p in profiles.PROFILES}


def test_an_unknown_or_empty_profile_answers_as_the_default() -> None:
    assert profiles.of(None).code == profiles.DEFAULT
    assert profiles.of("").code == profiles.DEFAULT
    assert profiles.of("food_and_beverage").code == profiles.DEFAULT
    assert profiles.of(profiles.SERVICES_TRADING).code == profiles.SERVICES_TRADING


def test_only_a_company_that_must_prove_its_stock_keeps_stock() -> None:
    assert profiles.keeps_stock(profiles.MANUFACTURING_ERP)
    assert profiles.keeps_stock(profiles.MANUFACTURING_STANDALONE)
    assert not profiles.keeps_stock(profiles.SERVICES_TRADING)
    assert profiles.applies(profiles.SERVICES_TRADING, "stock_position") == profiles.OPTIONAL
    assert profiles.applies(profiles.MANUFACTURING_ERP, "stock_position") == profiles.MANDATORY


def test_a_services_company_is_held_to_the_same_controls_as_a_manufacturer() -> None:
    """Two administrators, approvals, separation, duties, the bank account: the profile narrows the work, not the controls."""
    for area in (
        "admins",
        "approval_bands",
        "approvers",
        "separation",
        "duties",
        "pending_changes",
        "company_bank",
    ):
        assert profiles.applies(profiles.SERVICES_TRADING, area) == profiles.MANDATORY, area


def test_the_view_names_every_area_and_every_profile() -> None:
    seen = profiles.view(profiles.SERVICES_TRADING)
    assert seen["profile"]["code"] == profiles.SERVICES_TRADING
    assert {p["code"] for p in seen["profiles"]} == {p.code for p in profiles.PROFILES}
    assert {a["code"] for a in seen["areas"]} == {a.code for a in profiles.AREAS}
    assert next(a for a in seen["areas"] if a["code"] == "stock_position")["applicability"] == profiles.OPTIONAL


def test_an_area_is_named_after_the_readiness_check_that_proves_it() -> None:
    """One name for one thing: the checklist adds words and an order, never a check of its own."""
    assert {a.code for a in profiles.AREAS} == set(readiness.CODES)
    assert all(a.help and a.title for a in profiles.AREAS)


@pytest.mark.parametrize(
    "profile", [profiles.MANUFACTURING_ERP_ORDERS, profiles.MANUFACTURING_ERP, profiles.SERVICES_TRADING]
)
def test_the_areas_are_ordered_the_way_a_company_sets_itself_up(profile: str) -> None:
    order = [a["code"] for a in profiles.view(profile)["areas"]]
    assert order.index("masters") < order.index("admins") < order.index("approval_bands")
    assert order.index("company_bank") < order.index("cutover_import") < order.index("stock_position")
