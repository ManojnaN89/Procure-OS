"""Test-only people for the Apex company.

Apex as the product ships it has five people (operations, buyer, finance, admin, manager). Many scenarios need a duty
held by a different person from the one who did the step before (the store confirms what the requester raised, a planner
runs MRP, a second approver is refused, a deputy stands in). These people are added to the dataset the test company is
built from, so the real import and the user service create them, audit rows included. The demo company itself is not
changed, and nobody here approves by the company's rules: those name the Manager and the Buyer.
"""

import csv
import dataclasses
import shutil
import tempfile
from collections.abc import Callable
from pathlib import Path

from p2p.platform import demo

# code, name, designation, department, manager, approval limit, login, jobs held
PEOPLE = (
    ("U02", "Sunil Pawar", "Storekeeper", "STR", "U07", "0.00", "store", ("requester", "store")),
    ("U04", "Priya Shah", "AP Executive", "FIN", "U05", "0.00", "ap", ("requester", "ap")),
    ("U08", "Sanjay Rao", "Purchase Manager", "PUR", "U07", "500000.00", "purchasemanager", ("requester", "approver")),
    ("U09", "Meera Iyer", "Director", "MGT", "", "99999999.00", "director", ("requester", "approver")),
    ("U10", "Kavita Bhosale", "Accounts Assistant", "FIN", "U05", "0.00", "admin2", ("requester",)),
    ("U11", "Prasad Kale", "Planner", "PRD", "U07", "0.00", "planner", ("requester", "planner")),
    ("U12", "Swati Patil", "Quality Inspector", "PRD", "U07", "0.00", "quality", ("requester", "quality")),
    ("U13", "Rohit Kulkarni", "Finance Executive", "FIN", "U05", "0.00", "finance2", ("requester", "payment_preparer")),
    ("U14", "Dilip Naik", "Production Manager", "PRD", "U07", "0.00", "production", ("requester",)),
    ("U15", "Mohan Rane", "Plant Head", "MGT", "U09", "100000.00", "planthead", ("requester", "approver")),
)


def add_people(dataset: Path) -> None:
    """Append the people to the master files of a dataset copy, on the domain its logins already use."""
    users = dataset / "master" / "user.csv"
    roles = dataset / "master" / "user_role.csv"
    with users.open(encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        head = list(reader.fieldnames or [])
        rows = list(reader)
    domain = rows[0]["email"].split("@", 1)[1]
    for number, (code, name, designation, dept, manager, limit, login, _jobs) in enumerate(PEOPLE, start=20):
        rows.append(
            {
                "code": code, "employee_no": f"EMP{code[1:].zfill(4)}", "name": name, "designation": designation,
                "email": f"{login}@{domain}", "phone": f"+91 00000 000{number}", "department_code": dept,
                "location_code": "PLT-CKN", "manager_code": manager, "approval_limit": limit, "notify_by": "both",
                "active": "true",
            }
        )  # fmt: skip
    with users.open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=head)
        writer.writeheader()
        writer.writerows(rows)
    with roles.open("a", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        for code, *_rest, jobs in PEOPLE:
            for job in jobs:
                writer.writerow([code, job, "ANY", "ANY"])


_shipped = False  # a test marked `shipped_demo` builds the company as `demo reset` leaves it


def shipped_demo(on: bool) -> None:
    global _shipped
    _shipped = on


def install(module: object = demo) -> None:
    """Make every Apex company a test builds carry these people and work by hand (no Autopilot policy), as the
    scenarios were written. The company's own files stay as they are; tests marked `shipped_demo` get it as shipped."""
    original: Callable[..., object] = module.reset_company  # type: ignore[attr-defined]

    def reset_company(profile: demo.DemoCompany, dataset: Path | None = None, **kwargs: object) -> object:
        if profile.slug != "apex" or _shipped:
            return original(profile, dataset, **kwargs)
        profile = dataclasses.replace(profile, data={k: v for k, v in profile.data.items() if k != "autopilot_policy"})
        folder = demo.ensure_dataset(dataset or profile.dataset, profile)
        users = folder / "master" / "user.csv"
        if not users.is_file() or "U02" in users.read_text(encoding="utf-8-sig"):
            return original(profile, folder, **kwargs)
        copy = Path(tempfile.mkdtemp(prefix="apex-legacy-")) / "dataset"
        try:
            shutil.copytree(folder, copy)
            add_people(copy)
            return original(profile, copy, **kwargs)
        finally:
            shutil.rmtree(copy.parent, ignore_errors=True)

    module.reset_company = reset_company  # type: ignore[attr-defined]
