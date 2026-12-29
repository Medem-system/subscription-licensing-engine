import json
import os
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest

from backend.core import Stores, boundary, utc_now
from backend.payments import deliver_one, dispatch_one, settle_one
from backend.upgrades import pricing
from demo.decline import decline_next
from demo.gate2 import records, run
from demo.http import headers
from tests.test_gate1 import env as env  # noqa: PLC0414 -- expose the original PostgreSQL fixture
from tests.test_gate1 import purchase, race
from tests.test_worker_recovery import at, drain, kill, probe


def evidence(name, **states):
    if directory := os.environ.get("GATE2_EVIDENCE_DIR"):
        folder = Path(directory)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f"{name}.json").open("x") as file:
            json.dump(states, file, default=str, indent=2)
            file.write("\n")


def paid(e):
    buy = purchase(e)
    assert dispatch_one(e.stores, e.clock) and deliver_one(e.stores) and settle_one(e.stores, e.clock)
    return "subscriptions/" + buy["subscription_id"]


def quote(e, path, target="professional-v1", actor="alice", key=None):
    return e.api.post(
        path + "/quotes", headers=headers(actor, key or str(uuid4())), json={"target_offer": target}
    )


def accept(e, path, q, actor="alice", key=None):
    return e.api.post(
        path + "/plan-changes",
        headers=headers(actor, key or str(uuid4())),
        json={"quote_id": q["id"], "consent": True},
    )


def test_http_walkthrough_boundary_pinned_price_and_fourth_seat():
    trace = run(Stores("up_test_" + uuid4().hex[:12]))
    a, b, c = (
        trace[k]
        for k in (
            "before_adjustment_capture",
            "provider_captured_before_settlement",
            "after_settlement_before_roster_edit",
        )
    )
    assert [len(x["provider_register"]) for x in (a, b, c)] == [1, 2, 2]
    assert [len(x["journal"]) for x in (a, b, c)] == [1, 1, 2]
    assert [x["licenses"][0]["cap"] for x in (a, b, c)] == [3, 3, 10]
    assert [(s["actor"], s["slot"]) for s in a["seats"]] == [(s["actor"], s["slot"]) for s in c["seats"]]
    (history,) = c["license_history"]
    assert history["superseded_at"] == c["licenses"][0]["starts"]
    assert (
        history["movement"] == a["licenses"][0]["movement"]
        and history["replaced_by"] == c["licenses"][0]["movement"]
    )


def test_short_months_fractional_anchor_and_half_up():
    for year, days in ((2027, 28), (2028, 29)):
        start = datetime.fromisoformat(f"{year}-01-31T23:59:00.654321+00:00")
        end = boundary(start, 1)
        assert (end - start).days == days and end.day == days
        u = end - timedelta(days=1, microseconds=1)
        total, remaining, cents, deadline = pricing(start, end, u, 3000)
        assert (total, remaining, deadline) == (days, 2, end - timedelta(days=1))
        assert cents == (214 if days == 28 else 207)
        assert pricing(start, end, deadline, 3000)[1] == 1
        assert pricing(start, end, end - timedelta(microseconds=1), 3000)[3] == end
    start = datetime.fromisoformat("2027-04-30T23:59:00+00:00")
    end = boundary(start, 1)
    # Independent cent vectors: 15.5 cents → 16, 14.5 → 15, one third of a cent → 0.
    assert pricing(start, end, start + timedelta(days=15), 31)[2] == 16
    assert pricing(start, end, start + timedelta(days=15), 29)[2] == 15
    assert pricing(start, end, start + timedelta(days=20), 1)[2] == 0


def test_stale_concurrent_and_scoped_commands(env):
    e = env
    path = paid(e)
    assert quote(e, path, actor="bob").status_code == 404
    assert quote(e, path, actor="amy").status_code == 403
    assert quote(e, path, target="starter-v1").status_code == 422
    stale = quote(e, path).json()
    assert accept(e, path, stale, actor="bob").status_code == 404
    assert accept(e, path, stale, actor="amy").status_code == 403
    rev = e.api.get(path, headers=headers()).json()["revision"]
    assert (
        e.api.put(
            "workspaces/alpha/active-seats",
            headers=headers("alice", "roster", rev),
            json={"active_member_ids": ["alice", "amy"]},
        ).status_code
        == 200
    )
    assert accept(e, path, stale).status_code == 412
    qs = [quote(e, path, key="q1").json(), quote(e, path, "enterprise-v1").json()]
    assert quote(e, path, key="q1").json() == qs[0]
    assert quote(e, path, "enterprise-v1", key="q1").status_code == 409
    outcomes = race([lambda i=i: accept(e, path, qs[i], key=f"a{i}") for i in range(2)])
    assert sorted(r.status_code for r in outcomes) == [202, 409]
    winner = next(i for i, r in enumerate(outcomes) if r.status_code == 202)
    assert accept(e, path, qs[winner], key=f"a{winner}").json() == outcomes[winner].json()
    assert accept(e, path, qs[1 - winner], key=f"a{winner}").json()["detail"] == "key_conflict"
    assert accept(e, path, qs[winner]).json()["detail"] == "quote_consumed"
    assert quote(e, path).json()["detail"] == "upgrade_pending"
    state = records(e.stores)
    assert (
        len(state["invoices"]) == len(state["operations"]) == 2 and len(state["provider_register"]) == 1
    )


def test_true_decline_then_sequential_confirmed_price_deltas(env):
    e = env
    path = paid(e)
    e.now += timedelta(days=15)
    original = records(e.stores)
    first = accept(e, path, quote(e, path).json()).json()
    decline_next(e.stores, UUID(first["operation_id"]))
    assert dispatch_one(e.stores, e.clock) and not deliver_one(e.stores)
    failed = records(e.stores)
    assert (
        failed["provider_register"] == original["provider_register"]
        and failed["journal"] == original["journal"]
    )
    assert failed["licenses"] == original["licenses"] and not failed["license_history"]
    assert str(failed["provider_declines"][0]["operation"]) == first["operation_id"]
    evidence("decline", receipt=first, before=original, after=failed)
    failed_op = e.api.get(first["status_url"].removeprefix("/v1/"), headers=headers()).json()
    assert (failed_op["state"], failed_op["invoice_state"]) == ("declined", "declined")
    for source, target, cents in (
        ("starter-v1", "professional-v1", 1500),
        ("professional-v1", "enterprise-v1", 5000),
    ):
        q = quote(e, path, target).json()
        assert (q["source_plan"], q["target_plan"], q["amount_cents"]) == (source, target, cents)
        assert accept(e, path, q).status_code == 202
        assert (
            dispatch_one(e.stores, e.clock) and deliver_one(e.stores) and settle_one(e.stores, e.clock)
        )
        e.now += timedelta(seconds=1)
    final = records(e.stores)
    assert sorted(r["cents"] for r in final["journal"]) == [1500, 1900, 5000]
    evidence("sequential", final=final)
    assert [r["plan"] for r in final["license_history"]] == ["starter-v1", "professional-v1"]
    assert (
        final["licenses"][0]["cap"] == 50
        and final["licenses"][0]["ends"] == original["licenses"][0]["ends"]
    )
    assert final["subscriptions"][0]["accepted"] == original["subscriptions"][0]["accepted"]
    assert e.api.get("workspaces/alpha/access?capability=schedule_reports", headers=headers()).json()[
        "allowed"
    ]


def test_confirmation_at_exclusive_end_records_cash_exception(env):
    e = env
    path = paid(e)
    initial = records(e.stores)
    end = initial["licenses"][0]["ends"]
    e.now = end - timedelta(microseconds=1)
    q = quote(e, path).json()
    assert datetime.fromisoformat(q["expires_at"]) == end and q["amount_cents"] == 100
    assert accept(e, path, q).status_code == 202
    e.now = end
    assert dispatch_one(e.stores, e.clock) and deliver_one(e.stores) and settle_one(e.stores, e.clock)
    final = records(e.stores)
    assert final["subscriptions"][0]["state"] == "expired" and final["licenses"] == initial["licenses"]
    evidence("elapsed_term", final=final)
    assert not final["license_history"] and sorted(r["cents"] for r in final["journal"]) == [100, 1900]
    (exception,) = final["exceptions"]
    assert exception["movement"] == next(r["movement"] for r in final["journal"] if r["cents"] == 100)
    assert not e.api.get("workspaces/alpha/access?capability=edit_report", headers=headers()).json()[
        "allowed"
    ]


def test_upgrade_capture_sigkill_and_settlement_rollback(env):
    e = env
    e.now = utc_now() - timedelta(days=2)
    path = paid(e)
    e.now = utc_now()
    change = accept(e, path, quote(e, path).json()).json()
    with probe(e.stores, "capture_committed") as child:
        at(child, "capture_committed")
        exit_record = kill(child)
    split = records(e.stores)
    assert len(split["provider_register"]) == 2 and len(split["journal"]) == 1
    assert (
        e.api.get(change["status_url"].removeprefix("/v1/"), headers=headers()).json()["state"]
        == "queued"
    )
    assert deliver_one(e.stores)

    def abort(db):
        db.execute("SELECT 1/0")

    with pytest.raises(psycopg.errors.DivisionByZero):
        settle_one(e.stores, utc_now, before_commit=abort)
    rollback = records(e.stores)
    for table in ("journal", "licenses", "license_history", "audit", "invoices", "seats"):
        assert rollback[table] == split[table]
    assert any(not item["processed"] for item in rollback["inbox"])
    drain(e.stores)
    recovered = records(e.stores)
    evidence(
        "recovery",
        process=exit_record,
        after_capture=split,
        after_rollback=rollback,
        after_restart=recovered,
    )
    assert (
        recovered["provider_register"] == split["provider_register"] and len(recovered["journal"]) == 2
    )
    assert recovered["licenses"][0]["cap"] == 10 and len(recovered["license_history"]) == 1
    assert recovered["licenses"][0]["movement"] == next(
        r["movement"]
        for r in recovered["provider_register"]
        if str(r["operation"]) == change["operation_id"]
    )
