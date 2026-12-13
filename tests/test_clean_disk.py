import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1] / "scripts"))  # after everything: no script shadows a module

import clean_disk  # noqa: E402
from clean_disk import Database, decide, plan  # noqa: E402

NOW = datetime(2026, 12, 13, 12, 0, tzinfo=UTC)


def _mark(hours_ago: int) -> str:
    return f"p2p test run 123-abcdef012345 at {NOW - timedelta(hours=hours_ago):%Y-%m-%dT%H:%M:%SZ}"


def test_a_marked_old_idle_database_goes() -> None:
    assert decide(Database("p2p_t_dh_t1a2b3c4d", _mark(13), 0, 1), set(), NOW) == "marked"


def test_a_marked_database_younger_than_12_hours_stays() -> None:
    assert decide(Database("p2p_t_dh_t1a2b3c4d", _mark(11), 0, 1), set(), NOW) is None


def test_a_database_someone_is_connected_to_stays() -> None:
    assert decide(Database("p2p_t_dh_t1a2b3c4d", _mark(13), 2, 1), set(), NOW) is None
    assert decide(Database("p2p_tfull_t1a2b3c4d", None, 1, 1), set(), NOW) is None


def test_a_registered_company_stays_even_with_a_test_name() -> None:
    assert decide(Database("p2p_t_apex", None, 0, 1), {"p2p_t_apex"}, NOW) is None
    assert decide(Database("p2p_t_apex", None, 0, 1), set(), NOW) == "legacy"  # unregistered: a legacy leftover


def test_an_unknown_prefix_stays_without_a_mark() -> None:
    for name in (
        "p2p_control",
        "p2p_rv_apex",
        "p2p_bk_apex",
        "p2p_d_apex",
        "p2p_dm_x",
        "p2p_rh_x",
        "onm_apex",
        "p2p_ctl_dh",
        "postgres",
    ):
        assert decide(Database(name, None, 0, 1), set(), NOW) is None, name


def test_a_comment_that_is_not_a_mark_keeps_a_test_named_database() -> None:
    assert decide(Database("p2p_t_keep", "kept for the demo", 0, 1), set(), NOW) is None
    # the old mark (no time) counts only on a test name: kept review and lane controls carry it too
    assert decide(Database("p2p_control_test", "p2p scratch run 99-abcdef012345", 0, 1), set(), NOW) == "legacy"
    assert decide(Database("p2p_review_control", "p2p scratch run 99-abcdef012345", 0, 1), set(), NOW) is None
    assert decide(Database("p2p_lane_r2fin_control", "p2p scratch run 9-abcdef012345", 0, 1), set(), NOW) is None


def test_a_company_listed_by_a_kept_control_database_stays() -> None:
    # given a lane's own control database (kept: not a test name) listing a company with a test-like name,
    # and a leftover test control database listing another
    dbs = [
        Database("p2p_ctl_lane", None, 0, 1),
        Database("p2p_t_lane_apex", None, 0, 1),
        Database("p2p_test_ctl_old", None, 0, 1),
        Database("p2p_t_old_ab12cd34", None, 0, 1),
    ]
    registries = {"p2p_ctl_lane": {"p2p_t_lane_apex"}}

    chosen = plan(dbs, lambda name: registries.get(name, set()), NOW)

    # then the lane's company stays, the leftover control and its company go
    assert chosen == {"p2p_test_ctl_old": "legacy", "p2p_t_old_ab12cd34": "legacy"}


def test_an_unreadable_registry_keeps_every_legacy_database() -> None:
    dbs = [Database("p2p_ctl_lane", None, 0, 1), Database("p2p_t_x", None, 0, 1), Database("p2p_t_y", _mark(20), 0, 1)]

    chosen = plan(dbs, lambda name: None, NOW)

    assert chosen == {"p2p_t_y": "marked"}


def test_eval_temp_folders_match_the_eval_names_only() -> None:
    assert clean_disk._eval_temp("e100_apex_5w3sx5ts")
    assert not clean_disk._eval_temp("e10.py")
    assert not clean_disk._eval_temp("claude")
