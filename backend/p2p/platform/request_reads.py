"""Which purchase requests a caller can read from the request pages."""

from typing import Any

from sqlalchemy.orm import Session

from p2p.approvals.workflow import org_code_of
from p2p.platform import permissions
from p2p.requests.combining import PERSONAL_SHORTFALL

MINE = (
    "(cast(:me as text) is not null and (r.requester = :me or (r.requester is null and r.owner_code = :me) "
    f"or ({PERSONAL_SHORTFALL})))"
)


class RequestReader:
    def __init__(self, db: Session, user_id: int, *, mine: bool = False) -> None:
        self.db = db
        self.user_id = user_id
        self.me = org_code_of(db, user_id)
        self.only_mine = mine or not permissions.can_any(db, user_id, "request.view", "audit.view")
        self._scopes: dict[tuple[str, str | None], bool] = {}

    def allows(self, row: dict[str, Any]) -> bool:
        if not self.only_mine:
            return True
        if not row["mine"]:
            return False
        key = row["ship_to_location"], row["department_code"]
        if key not in self._scopes:
            self._scopes[key] = any(
                permissions.can(self.db, self.user_id, action, location=key[0], department=key[1])
                for action in permissions.SCREENS["requests"]
            )
        return self._scopes[key]

    def may_view_allocations(self, row: dict[str, Any]) -> bool:
        scope = {"location": row["ship_to_location"], "department": row["department_code"]}
        if permissions.can(self.db, self.user_id, "request.view", **scope):
            return True
        return bool(
            self.me
            and self.me == (row["requester"] or row["owner_code"])
            and permissions.can(self.db, self.user_id, "request.view_own", **scope)
        )


def decision_reason(row: dict[str, Any], show_allocations: bool) -> str | None:
    # The decision summary can repeat the cost-centre breakdown in the approval snapshot.
    if not show_allocations and any(check.get("allocations") for check in row["budget_check"] or []):
        return None
    reason: str | None = row["decision_reason"]
    return reason
