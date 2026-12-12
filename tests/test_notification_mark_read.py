"""Marking a notice read goes through the notifications service: someone else's notice, or none, is a 404."""

from sqlalchemy import text
from test_ui_api import Env, client, env  # noqa: F401 - the fixture

from p2p.platform import notifications


def test_marking_a_notice_read_is_404_when_the_person_has_no_such_notice(env: Env) -> None:  # noqa: F811
    # Given a notice for the admin and one for the whole company
    mine = env.alert("Only for the admin", user=env.admin)
    everyone = env.alert("For the whole company", user=None)
    env.db.commit()
    admin, other = env.h(env.admin, "Admin"), env.h(env.other, "Requester")

    # When the admin marks theirs read (twice), then it is read and the second time changes nothing
    assert client.post(f"/api/notifications/{mine}/read", headers=admin).json() == {"id": mine, "read": True}
    first = env.db.execute(text("select read_at from notification where id = :i"), {"i": mine}).scalar_one()
    again = client.post(f"/api/notifications/{mine}/read", headers=admin)
    assert again.status_code == 200 and again.json() == {"id": mine, "read": True}
    env.db.expire_all()
    assert env.db.execute(text("select read_at from notification where id = :i"), {"i": mine}).scalar_one() == first

    # Then another person, or a notice that does not exist, gets a 404 that still says why (the screens read `error`)
    for notice, headers in ((mine, other), (999_999, admin)):
        refused = client.post(f"/api/notifications/{notice}/read", headers=headers)
        assert refused.status_code == 404 and refused.json() == {"error": "Notification not found"}
    # And a notice for the whole company can be marked read by anyone in it
    assert client.post(f"/api/notifications/{everyone}/read", headers=other).status_code == 200


def test_the_service_says_whether_the_person_had_the_notice(env: Env) -> None:  # noqa: F811
    mine = env.alert("Only for the admin", user=env.admin)
    env.db.commit()
    assert notifications.mark_read(env.db, env.other, mine) is False
    assert notifications.mark_read(env.db, env.admin, mine) is True
    assert notifications.unread(env.db, env.admin) == []
