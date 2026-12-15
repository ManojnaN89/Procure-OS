"""E52: a supplier's new bank account is a pending candidate; the verified account in force is paid until a second
person verifies the candidate (D61, DF-03 / F1), on the main demo company, against an oracle from planted data.

The dataset's suppliers each get one approved invoice due in the run window. Run 1 pays every supplier into the
account the dataset gives it. Three suppliers in use then have a new account entered (two by a buyer, one by a finance
person): each is a pending candidate, the account in force stays the dataset's verified one, and while the candidate
waits the supplier is held (11 Dec: "Bank account change waiting for its check"): left out of new runs and out of a
regenerated file. No run and no bank file ever carries a candidate's number. Verifying a candidate: the person who entered it is
refused, so are a buyer, an approver and another company's finance person; a method outside
`bank_verification_methods` (the plan's default list when the dataset has no row), no proof and a wrong file type are
refused; Finance verifies with an allowed method and a proof, and the candidate becomes the live, verified account.
Making an account live takes that supplier's payment out of a run waiting for its file (the total becomes the sum of
the payments left and a made file is void); a candidate still pending leaves its supplier's payment alone. The next run
pays the new accounts, and the bank cooling-off holds it until Finance has checked each new account with the supplier
(the person who entered it may not). Lists and profiles show the last four digits only; no audit row ever holds a whole
account number. Three rules are broken on purpose and the eval must notice each.
"""

import csv
import io
from contextlib import ExitStack
from datetime import UTC, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import env
import lib
from fastapi.testclient import TestClient
from lib import D, Outcome, rows
from replay import insert
from sqlalchemy import text

ID = "E52"
TITLE = "Bank accounts: a candidate is paid into only after a second person verified it against a proof"
REQUIREMENT = (
    "D61 / DF-03 / F1: a new account for a supplier in use is a pending candidate; the supplier is held (left out of new "
    "runs and of a regenerated file, with its reason) until a person other than the one who entered it verifies the "
    "candidate (Finance, an allowed method from `bank_verification_methods`, a proof file); making it live takes the supplier's payment out "
    "of a run still waiting, recomputes the total and voids a file already made; the next run pays the new account once "
    "Finance has checked it with the supplier (bank cooling-off); lists show the last four digits; the audit never holds "
    "the whole number; another company sees nothing"
)
PLAN_METHODS = ["cancelled_cheque", "bank_letter"]  # the default when the company sets none (D61: a document is the proof)
PDF = ("proof.pdf", b"%PDF-1.4 bank letter for the eval", "application/pdf")


def allowed_methods() -> list[str]:
    found = next((r["value"] for r in rows("master", "setting") if r["key"] == "bank_verification_methods"), None)
    return [w.strip() for w in found.split(",") if w.strip()] if found else PLAN_METHODS


def new_account(code: str, n: int) -> tuple[str, str]:
    """A fresh, well-formed account and IFSC for a supplier (12 digits; generated data stays synthetic)."""
    return f"0009{n:02d}{code[-3:]}{n:03d}", f"HDFC000{n:04d}"


def masked(number: str) -> str:
    return "****" + number[-4:]


def run(ctx: lib.Ctx) -> Outcome:
    from p2p.platform import mail

    env.forget_tenants("e52")
    with ExitStack() as cleanup:
        cleanup.callback(env.forget_tenants, "e52")
        cleanup.callback(setattr, mail, "send_email", mail.send_email)
        return _run(ctx, cleanup)


def _run(ctx: lib.Ctx, cleanup: ExitStack) -> Outcome:  # noqa: C901 - one scenario, step by step
    from p2p.invoices import bank_cooling, runs
    from p2p.main import app
    from p2p.masters import suppliers
    from p2p.platform import sod, tenants, users
    from p2p.platform.tokens import create_access_token

    out = Outcome(True)
    lib.capture_mail()
    world = lib.build_world("e52", with_stock=False)
    db, slug, client = world.db, world.slug, TestClient(app)
    cleanup.callback(db.close)
    cleanup.callback(client.close)
    buyer, finance = world.logins["Buyer"], world.logins["Finance"]
    # a second finance person who also enters bank details (a small team: role data), to be the asker Finance may not be
    db.execute(text("insert into role_permission (role, action) values ('Finance', 'supplier.propose') on conflict do nothing"))
    db.commit()
    finance2 = users.create_user(slug, f"finance2.{slug}@eval.example", lib.PASSWORD, "Second Finance", "Finance")
    hdr = {r: world.headers(r) for r in ("Buyer", "Finance", "Approver")}
    hdr["Finance2"] = {"Authorization": f"Bearer {create_access_token(finance2, slug, 'Finance')}"}

    # ---- the oracle's inputs: the dataset's accounts and one invoice per supplier --------------------------------
    dataset_bank = {r["supplier_code"]: r for r in rows("master", "supplier_bank_account")}
    every_number = {r["account_no"] for r in dataset_bank.values()}
    first_invoice = {}
    for r in rows("history", "invoice"):
        if r["type"] == "invoice":
            first_invoice.setdefault(r["supplier_code"], r)
    planted: dict[str, tuple[str, Decimal]] = {}  # supplier -> (invoice no, total)
    for code, r in sorted(first_invoice.items()):
        no = f"E52-{code}"
        insert(db, "invoice", r, {
            "no": no, "status": "approved", "payment_block": "none", "due_date": lib.TODAY + timedelta(days=2),
            "invoice_date": lib.TODAY - timedelta(days=40), "received_on": lib.TODAY - timedelta(days=30),
            "booked_at": datetime.combine(lib.TODAY - timedelta(days=29), time(10, 0), tzinfo=UTC),  # AP booked it (a run pays only booked invoices)
            "supplier_invoice_no": f"E52/{code}", "irn": None, "ack_no": None, "fy": "2026-27", "dedupe_key": f"E52{code}",
        })  # fmt: skip
        planted[code] = (no, D(r["total"]))
    db.commit()
    stored = {
        r[0]: (r[1], bool(r[2]))
        for r in db.execute(
            text("select supplier_code, account_no, coalesce(verified, false) from supplier_bank_account")
        )
    }
    want_stored = {c: (r["account_no"], r["verified"] == "true") for c, r in dataset_bank.items()}
    if stored != want_stored:
        out.find("high", f"the imported bank accounts are not the dataset's: {stored} vs {want_stored}")

    def account_of(code: str) -> dict[str, Any]:
        db.rollback()
        return dict(
            db.execute(
                text(
                    "select id, account_no, coalesce(verified, false) as verified, submitted_by, verified_by, "
                    "verification_method, evidence_document_id from supplier_bank_account where supplier_code = :c"
                ),
                {"c": code},
            )
            .mappings()
            .one()
        )

    def candidate_of(cid: int) -> dict[str, Any]:
        db.rollback()
        return dict(
            db.execute(
                text("select id, status, account_no, submitted_by from supplier_bank_candidate where id = :i"),
                {"i": cid},
            )
            .mappings()
            .one()
        )

    def enter(code: str, n: int, asker: int, *, by_screen: bool) -> tuple[int, str]:
        """Someone enters a new account for a supplier in use. Returns the candidate and the account number."""
        number, ifsc = new_account(code, n)
        every_number.add(number)
        if by_screen:  # the buyer's screen
            got = client.post(
                f"/api/suppliers/{code}/bank-candidates",
                data={"account_no": number, "ifsc": ifsc, "reason": "moved bank"}, headers=hdr["Buyer"],
            )  # fmt: skip
            cid = int(got.json()["candidate_id"])
        else:
            cid = int(
                suppliers.submit_bank(
                    db, slug, code, sod.user(asker), number, ifsc, "moved bank", channel="staff"
                )["candidate_id"]
            )
        return cid, number

    suppliers_all = sorted(planted)
    verified_now = {c for c in suppliers_all if dataset_bank[c]["verified"] == "true"}
    by_buyer, by_finance2, still_pending = "SUP-003", "SUP-005", "SUP-001"
    spare = sorted(verified_now - {by_buyer, by_finance2, still_pending})
    if not {by_buyer, by_finance2, still_pending} <= verified_now or len(spare) < 2:
        out.find("high", f"the dataset has no verified account and invoice for every supplier the eval needs: {suppliers_all}")
        return out

    # 1. run 1 pays every supplier into the verified account the dataset gives it
    due = {d["supplier_code"] for d in runs.due_invoices(db, lib.TODAY)}
    if due != verified_now:
        out.find("high", f"planned for payment: {sorted(due)}, the oracle {sorted(verified_now)}")
    run1 = str(runs.propose_run(db, lib.TODAY, finance, include_advances=False)["run"])
    paid = dict(db.execute(text("select supplier_code, amount from payment where run_no = :r"), {"r": run1}).all())
    want_paid = {c: planted[c][1] for c in verified_now}
    run_total = D(db.execute(text("select total from payment_run where no = :r"), {"r": run1}).scalar_one())
    out.metrics["run 1: suppliers paid / oracle, total / oracle"] = (
        f"{len(paid)} / {len(want_paid)}, {run_total} / {sum(want_paid.values())}"
    )
    if paid != want_paid or run_total != sum(want_paid.values()):
        out.find("high", f"run {run1}: paid {paid}, total {run_total}; the oracle {want_paid}")
    lib.approve_run(world, run1)  # each step by the person PAY-01 names (block 12)
    file1 = runs.generate_file(db, run1, finance)
    in_file = {ln["account_no"] for ln in csv.DictReader(io.StringIO(file1))}
    if in_file != {dataset_bank[c]["account_no"] for c in verified_now}:
        out.find("high", f"bank file of {run1}: accounts {sorted(in_file)}, the oracle the dataset's")

    # 2. a new account for a supplier in use is a pending candidate, entered by the one who asked; the account in force
    # is the dataset's, still verified; run 1 (approved, its file made) is left alone
    cand = {
        by_buyer: (*enter(by_buyer, 1, buyer, by_screen=True), buyer),
        by_finance2: (*enter(by_finance2, 2, finance2, by_screen=False), finance2),
        still_pending: (*enter(still_pending, 3, buyer, by_screen=True), buyer),
    }  # supplier -> (candidate, number, who entered it)
    for code, (cid, number, asker) in cand.items():
        row, acc = candidate_of(cid), account_of(code)
        if (row["status"], row["account_no"], row["submitted_by"]) != ("pending", number, str(asker)):
            out.find("high", f"{code}: candidate {row}, the oracle: pending, {number}, entered by {asker}")
        if (acc["account_no"], acc["verified"]) != (dataset_bank[code]["account_no"], True):
            out.find("high", f"{code}: a pending candidate changed the account in force: {acc}")
    out.metrics["candidates pending, accounts in force unchanged"] = sum(
        candidate_of(c[0])["status"] == "pending" and account_of(s)["account_no"] == dataset_bank[s]["account_no"]
        for s, c in cand.items()
    )
    db.rollback()
    kept = dict(db.execute(text("select supplier_code, amount from payment where run_no = :r"), {"r": run1}).all())
    file_kept = db.execute(text("select file_text is not null from payment_run where no = :r"), {"r": run1}).scalar_one()
    if kept != want_paid or not file_kept:
        out.find("high", f"entering candidates changed run {run1}: {kept}, file kept {file_kept}; the oracle {want_paid}")
    # a second invoice of the supplier whose candidate stays pending: due for the next run, and held
    first = first_invoice[still_pending]
    insert(db, "invoice", first, {
        "no": "E52-2-SUP-001", "status": "approved", "payment_block": "none", "due_date": lib.TODAY + timedelta(days=2),
        "invoice_date": lib.TODAY - timedelta(days=5), "received_on": lib.TODAY - timedelta(days=4),
        "booked_at": datetime.combine(lib.TODAY - timedelta(days=3), time(10, 0), tzinfo=UTC),
        "supplier_invoice_no": "E52/SUP-001/2", "irn": None, "ack_no": None, "fy": "2026-27", "dedupe_key": "E52SUP0012",
    })  # fmt: skip
    db.commit()

    # 4. verifying a candidate: who may, how, against what
    def url(code: str) -> str:
        return f"/api/suppliers/{code}/bank-candidates/{cand[code][0]}/verify"

    methods = allowed_methods()
    form = {"method": methods[0]}
    pdf = {"evidence": PDF}
    other = env.slug("e52x")
    assert tenants.create_tenant(other, load_reference=False).ok
    stranger = users.create_user(other, f"stranger.{other}@eval.example", lib.PASSWORD, "Elsewhere", "Finance")
    h_other = {"Authorization": f"Bearer {create_access_token(stranger, other, 'Finance')}"}
    refusals = {
        "the buyer who asked": (client.post(url(by_buyer), data=form, files=pdf, headers=hdr["Buyer"]).status_code, 403),
        "an approver": (client.post(url(by_buyer), data=form, files=pdf, headers=hdr["Approver"]).status_code, 403),
        "the finance person who asked": (
            client.post(url(by_finance2), data=form, files=pdf, headers=hdr["Finance2"]).status_code,
            403,
        ),
        "a method not allowed": (
            client.post(url(by_finance2), data={"method": "phone_call"}, files=pdf, headers=hdr["Finance"]).status_code,
            422,
        ),
        "no proof at all": (client.post(url(by_finance2), data=form, headers=hdr["Finance"]).status_code, 422),
        "no proof (empty file)": (
            client.post(
                url(by_finance2), data=form, files={"evidence": ("p.pdf", b"", "application/pdf")}, headers=hdr["Finance"]
            ).status_code,
            422,
        ),  # fmt: skip
        "a proof that is not a PDF or picture": (
            client.post(
                url(by_finance2), data=form, files={"evidence": ("p.exe", b"MZ", "application/x-msdownload")},
                headers=hdr["Finance"],
            ).status_code,
            422,
        ),  # fmt: skip
        "another company's finance person": (
            client.post(url(by_finance2), data=form, files=pdf, headers=h_other).status_code,
            404,
        ),
        "another company reading the profile": (
            client.get(f"/api/vendors/{by_finance2}/profile", headers=h_other).status_code,
            404,
        ),
    }
    try:  # the service refuses the asker too, not only the screen
        suppliers.verify_candidate(
            db, slug, by_finance2, cand[by_finance2][0], finance2, methods[0],
            evidence=suppliers.Evidence(slug, PDF[1], PDF[0], PDF[2]),
        )  # fmt: skip
        refusals["the asker, at the service"] = (200, 403)
    except suppliers.SupplierError as exc:
        db.rollback()
        refusals["the asker, at the service"] = (403 if str(exc).startswith("segregation") else 422, 403)
    out.metrics["verification attempts refused as the oracle says"] = (
        f"{sum(g == w for g, w in refusals.values())} of {len(refusals)}"
    )
    for name, (got, want) in refusals.items():
        if got != want:
            out.find("high", f"verifying by {name}: answered {got}, expected {want}")
    if any(candidate_of(c[0])["status"] != "pending" for c in cand.values()):
        out.find("high", "a refused verification made a candidate live")

    # Finance verifies two of them, with an allowed method and a proof; the third stays pending
    done = {}
    for code, method in ((by_buyer, methods[0]), (by_finance2, methods[-1])):
        got = client.post(url(code), data={"method": method}, files=pdf, headers=hdr["Finance"])
        acc, row = account_of(code), candidate_of(cand[code][0])
        evidence = db.execute(
            text("select linked_type, linked_id from document where id = :d"), {"d": acc["evidence_document_id"]}
        ).first()
        done[code] = got.status_code == 200 and (
            row["status"], acc["account_no"], acc["verified"], acc["verified_by"], acc["verification_method"],
            tuple(evidence or ()),
        ) == ("live", cand[code][1], True, str(finance), method, ("supplier_bank_candidate", str(cand[code][0])))  # fmt: skip
        if not done[code]:
            out.find("high", f"Finance verifying {code} with {method}: {got.status_code} {got.text[:200]}, {acc}, {row}")
    again = client.post(url(by_buyer), data=form, files=pdf, headers=hdr["Finance"]).status_code
    if again != 409:
        out.find("high", f"verifying a candidate already live answered {again}, expected 409")
    out.metrics["verified by Finance with method and proof"] = f"{sum(done.values())} of {len(done)}"
    pend = candidate_of(cand[still_pending][0])["status"], account_of(still_pending)["account_no"]
    if pend != ("pending", dataset_bank[still_pending]["account_no"]):
        out.find("high", f"{still_pending}'s candidate, never verified, is now {pend}")

    # making an account live took its supplier out of run 1 (approved, its file made); the pending one stayed
    db.rollback()
    status, total, file_text = db.execute(
        text("select status, total, file_text from payment_run where no = :r"), {"r": run1}
    ).one()
    left = dict(db.execute(text("select supplier_code, amount from payment where run_no = :r"), {"r": run1}).all())
    want_left = {c: v for c, v in want_paid.items() if c not in (by_buyer, by_finance2)}
    voided = {
        s: db.execute(
            text("select after from audit_event where action = 'payment_run.supplier_removed' and entity_id = :s"),
            {"s": s},  # the audit names the supplier and the runs it left; the void file is file_text null
        ).scalar()
        for s in (by_buyer, by_finance2)
    }
    out.metrics["run 1 after the two went live: status / total / oracle / file void"] = (
        f"{status} / {total} / {sum(want_left.values())} / {file_text is None}"
    )
    if (
        status != "approved" or left != want_left or D(total) != sum(want_left.values()) or file_text is not None
        or any(not v or run1 not in v.get("runs", []) for v in voided.values())
    ):  # fmt: skip
        out.find("high", f"run {run1} after {by_buyer} and {by_finance2} went live: {status}, {total}, {left}, file "
                         f"{'kept' if file_text else 'void'}, audit {voided}; the oracle {want_left}")  # fmt: skip
    file1b = runs.generate_file(db, run1, finance)
    accounts_b = {ln["account_no"] for ln in csv.DictReader(io.StringIO(file1b))}
    want_b = {dataset_bank[c]["account_no"] for c in want_left if c != still_pending}  # its candidate still waits: held
    if accounts_b != want_b:
        out.find("high", f"the new file of {run1} pays {sorted(accounts_b)}; the oracle the dataset's accounts of "
                         f"{sorted(c for c in want_left if c != still_pending)}, not {still_pending}'s (held while its "
                         "candidate is pending)")  # fmt: skip

    # 5. run 2 pays the new accounts, once Finance has checked each with the supplier (the cooling-off); a supplier
    # whose candidate is still pending is paid into the account in force, never the candidate
    proposed2 = runs.propose_run(db, lib.TODAY, finance, include_advances=False)
    run2 = str(proposed2["run"])
    paid2 = dict(db.execute(text("select supplier_code, amount from payment where run_no = :r"), {"r": run2}).all())
    want2 = {c: planted[c][1] for c in (by_buyer, by_finance2)}  # not still_pending: its candidate waits
    out.metrics["run 2: suppliers paid / oracle"] = f"{sorted(paid2)} / {sorted(want2)}"
    if paid2 != want2:
        out.find("high", f"after verification, run {run2} pays {paid2}; the oracle pays {want2} into the new accounts and "
                         f"holds {still_pending} while its candidate waits")  # fmt: skip
    held = {x["item"]: x["reason"] for x in proposed2.get("left_out", [])}
    out.metrics["run 2: held with reason"] = held
    if held.get("E52-2-SUP-001") != "Bank account change waiting for its check":
        out.find("high", f"run {run2} left out {held}; the oracle: {still_pending}'s second invoice, held for 'Bank "
                         "account change waiting for its check'")  # fmt: skip
    pay_of = {s: p for p, s in db.execute(text("select no, supplier_code from payment where run_no = :r"), {"r": run2})}
    wait_days = int(next(iter(db.execute(text(
        "select value from org_setting where key = 'bank_cooling_off_days'")).scalars()), 3))  # the module's default
    flagged = {f["supplier"] for f in bank_cooling.flags(db, run2)}
    if wait_days > 0 and flagged != {by_buyer, by_finance2}:
        out.find("high", f"the cooling-off flags {sorted(flagged)} on {run2}, the oracle {[by_buyer, by_finance2]} "
                         f"(accounts changed today, {wait_days} working days)")  # fmt: skip
    if wait_days > 0:
        import blocks913

        step = runs.run_page(db, run2)["current"]
        blocks913.org_login(world, str(step["approver"]))  # the person the run's rule names
        try:
            runs.approve_step(db, run2, world.org_logins[str(step["approver"])], None)
            out.find("high", f"run {run2} was approved before Finance checked the new accounts with the suppliers")
        except Exception as exc:  # noqa: BLE001 - this refusal is the point
            db.rollback()
            if "bank account" not in str(exc):
                out.find("high", f"run {run2} was refused for another reason than the cooling-off: {exc}")
        try:
            bank_cooling.mark_verified(db, run2, pay_of[by_finance2], finance2, "called the number on file")
            out.find("high", "the person who entered the new account checked it with the supplier")
        except Exception:  # noqa: BLE001 - separation of duties
            db.rollback()
        for supplier in (by_buyer, by_finance2):
            bank_cooling.mark_verified(db, run2, pay_of[supplier], finance, "called the number on file")
    lib.approve_run(world, run2)
    file2 = runs.generate_file(db, run2, finance)
    accounts2 = {ln["account_no"] for ln in csv.DictReader(io.StringIO(file2))}
    new_accounts = {cand[c][1] for c in (by_buyer, by_finance2)}
    old_accounts = {dataset_bank[c]["account_no"] for c in (by_buyer, by_finance2)}
    out.metrics["bank file of run 2 into the new accounts"] = f"{len(accounts2 & new_accounts)} of {len(new_accounts)}"
    if not new_accounts <= accounts2 or accounts2 & old_accounts:
        out.find("high", f"the bank file of {run2} pays {sorted(accounts2)}; the oracle: the new accounts "
                         f"{sorted(new_accounts)}, not the old {sorted(old_accounts)}")  # fmt: skip
    if cand[still_pending][1] in accounts2 or dataset_bank[still_pending]["account_no"] in accounts2:
        out.find("high", f"the bank file of {run2} pays {still_pending}, whose candidate is still pending")

    # 6. lists and profiles show four digits; the audit never holds a whole number
    shown = _shown(client, hdr, by_buyer, account_of(by_buyer)["account_no"])
    out.metrics["profiles and lists with a whole account number"] = shown or "none"
    if shown:
        out.find("high", f"a whole account number is shown: {shown}")
    listed = " ".join(
        client.get(f"/api/suppliers/{c}/bank-candidates", headers=hdr[r]).text
        for c in cand for r in ("Buyer", "Finance")
    )  # fmt: skip
    leaked = sorted(n for n in every_number if n in listed)
    out.metrics["whole account numbers in the candidate lists"] = len(leaked)
    if leaked:
        out.find("medium", f"the candidate lists show whole account numbers: {', '.join(masked(n) for n in leaked)}")
    db.rollback()
    trail = " ".join(
        str(r)
        for r in db.execute(text("select before::text, after::text, reason, rule_version from audit_event")).all()
    )
    in_audit = sorted(n for n in every_number if n in trail)
    out.metrics["whole account numbers in the audit log"] = len(in_audit)
    if in_audit:
        out.find("high", f"the audit log holds whole account numbers: {[masked(n) for n in in_audit]}")
    trail_rows = {
        a: db.execute(text("select count(*) from audit_event where action = :a"), {"a": a}).scalar_one()
        for a in ("supplier.bank_candidate", "supplier.bank_live", "payment_run.supplier_removed", "payment.bank_verified")
    }
    out.metrics["audit rows"] = trail_rows
    if not all(trail_rows.values()):
        out.find("high", f"missing audit rows: {trail_rows}")

    out.metrics["mutation checks (rule broken on purpose: caught?)"] = _mutations(
        db, slug, client, hdr, run1, enter, spare, (finance, finance2), out
    )
    return out


def _shown(client: Any, hdr: dict, code: str, number: str) -> list[str]:
    """Where a whole account number shows to someone who is not verifying it right now."""
    found = []
    for role in ("Buyer", "Approver", "Finance"):
        profile = client.get(f"/api/vendors/{code}/profile", headers=hdr[role])
        bank = profile.json().get("bank") or {}
        if number in profile.text or bank.get("account") != masked(number):
            found.append(f"profile as {role}: {bank}")
        if number in client.get("/api/vendors", headers=hdr[role]).text:
            found.append(f"vendor list as {role}")
    return found

def _mutations(
    db: Any, slug: str, client: Any, hdr: dict, run1: str, enter: Any, spare: list[str], people: tuple, out: Outcome
) -> dict[str, str]:  # fmt: skip
    from p2p.invoices import runs
    from p2p.masters import suppliers

    _, finance2 = people
    results: dict[str, str] = {}

    # the lists show the whole number
    saved_mask = suppliers.mask
    suppliers.mask = lambda account_no: str(account_no)
    try:
        number = db.execute(text("select account_no from supplier_bank_account where supplier_code = 'SUP-003'")).scalar_one()
        results["the profile shows the whole number"] = (
            "caught" if _shown(client, hdr, "SUP-003", number) else "NOT caught"
        )
    finally:
        suppliers.mask = saved_mask

    # the one who asked for the account can verify it (the candidate forgets who asked)
    first, second = spare[0], spare[1]
    cid, _ = enter(first, 4, finance2, by_screen=False)
    db.execute(text("update supplier_bank_candidate set submitted_by = 'nobody' where id = :i"), {"i": cid})
    db.commit()
    got = client.post(
        f"/api/suppliers/{first}/bank-candidates/{cid}/verify",
        data={"method": allowed_methods()[0]}, files={"evidence": PDF}, headers=hdr["Finance2"],
    )  # fmt: skip
    results["the asker verifies their own account"] = "caught" if got.status_code != 403 else "NOT caught"

    # making an account live leaves its supplier in the run and the file as it was
    cid, _ = enter(second, 5, finance2, by_screen=False)
    saved_take = runs.take_out_supplier
    runs.take_out_supplier = lambda *a, **k: []
    try:
        client.post(
            f"/api/suppliers/{second}/bank-candidates/{cid}/verify",
            data={"method": allowed_methods()[0]}, files={"evidence": PDF}, headers=hdr["Finance"],
        )  # fmt: skip
    finally:
        runs.take_out_supplier = saved_take
    db.rollback()
    still = db.execute(
        text("select count(*) from payment where run_no = :r and supplier_code = :s"), {"r": run1, "s": second}
    ).scalar_one()
    results["making an account live leaves the run alone"] = "caught" if still else "NOT caught"
    for name, verdict in results.items():
        if verdict != "caught":
            out.find("high", f"mutation '{name}' was not caught: {verdict}")
    return results
