from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from threading import Barrier
from types import SimpleNamespace
from uuid import uuid4

import psycopg
import pytest

from backend.core import Stores, boundary
from backend.payments import deliver_one, dispatch_one, settle_one
from demo.gate1 import snapshot
from demo.http import headers, local_http
from demo.setup import provision


@pytest.fixture
def env():
    stores = Stores("test_" + uuid4().hex[:12])
    provision(stores)
    ctx = SimpleNamespace(stores=stores, now=datetime.fromisoformat("2027-04-30T23:59:00+00:00"))
    ctx.clock = lambda: ctx.now
    with local_http(stores, ctx.clock) as client:
        ctx.api = client
        yield ctx


def post(e, path, body, key, actor="alice"):
    return e.api.post(path, headers=headers(actor, key), json=body)


def preview(e, ws="alpha", actor="alice", offer="starter-v1"):
    r = post(e, "checkout-previews", {"workspace_id": ws, "offer_version": offer}, "preview", actor)
    assert r.status_code == 201
    return r.json()


def consent(p, ws="alpha"):
    return {"workspace_id": ws, "checkout_id": p["checkout_id"], "consent": True}


def purchase(e):
    r = post(e, "subscriptions", consent(preview(e)), "buy")
    assert r.status_code == 202
    return r.json()


def race(functions):
    start = Barrier(len(functions))

    def call(fn):
        start.wait(timeout=5)
        return fn()

    with ThreadPoolExecutor(max_workers=len(functions)) as pool:
        return list(pool.map(call, functions))


def decision(e, who="alice", capability="export_csv"):
    return e.api.get("workspaces/alpha/access", headers=headers(who), params={"capability": capability})


def test_t01_purchase_calendar_anchor_and_delayed_grant(env):
    e = env
    plans = e.api.get("plans", headers=headers()).json()
    assert [(p["monthly_cents"], p["cap"], p["scheduling"]) for p in plans] == [
        (1900, 3, False),
        (4900, 10, False),
        (14900, 50, True),
    ]
    e.now -= timedelta(seconds=30)
    p = preview(e)
    e.now += timedelta(seconds=30)
    assert post(e, "subscriptions", dict(consent(p), consent=False), "no").status_code == 422
    buy = post(e, "subscriptions", consent(p), "yes").json()
    assert datetime.fromisoformat(buy["accepted_at"]) == e.now
    assert datetime.fromisoformat(buy["term_end"]) == datetime.fromisoformat("2027-05-30T23:59:00+00:00")
    assert not decision(e).json()["allowed"]
    assert dispatch_one(e.stores, e.clock) and deliver_one(e.stores)
    before = snapshot(e.stores)
    assert not before["journal"] and not before["licenses"] and before["invoices"][0]["state"] == "open"
    assert not decision(e).json()["allowed"]
    e.now += timedelta(minutes=2)
    assert settle_one(e.stores, e.clock)
    paid = snapshot(e.stores)
    assert paid["licenses"][0]["starts"] == e.now
    assert paid["licenses"][0]["ends"] == datetime.fromisoformat(buy["term_end"])
    assert (
        decision(e).json()["allowed"]
        and not decision(e, capability="schedule_reports").json()["allowed"]
    )
    e.now = paid["licenses"][0]["ends"]
    assert not decision(e).json()["allowed"]


def test_t02_competing_commands_and_event_identities(env):
    e = env
    body = consent(preview(e))
    keys = ("a", "b")
    results = race([lambda k=k: post(e, "subscriptions", body, k) for k in keys])
    assert sorted(r.status_code for r in results) == [202, 409]
    winner = next(i for i, r in enumerate(results) if r.status_code == 202)
    key = keys[winner]
    assert post(e, "subscriptions", body, key).json() == results[winner].json()
    assert post(e, "subscriptions", dict(body, consent=False), key).json()["detail"] == "key_conflict"
    assert dispatch_one(e.stores, e.clock)
    cap = snapshot(e.stores)["provider_register"][0]
    event = {
        "event_id": str(cap["event_id"]),
        "operation_id": str(cap["operation"]),
        "movement_id": str(cap["movement"]),
    }

    def send(payload):
        return e.api.post("simulator/events", json=payload, headers=headers("simulator"))

    assert sorted(r.status_code for r in race([lambda: send(event), lambda: send(event)])) == [200, 202]
    assert send(dict(event, event_id=str(uuid4()))).status_code == 202
    assert send(dict(event, movement_id=str(uuid4()))).status_code == 409
    race([lambda: settle_one(e.stores, e.clock), lambda: settle_one(e.stores, e.clock)])
    while settle_one(e.stores, e.clock):
        pass
    out = snapshot(e.stores)
    for t in ("subscriptions", "invoices", "operations", "provider_register", "journal", "licenses"):
        assert len(out[t]) == 1
    assert out["journal"][0]["cents"] == 1900 and out["journal"][0]["movement"] == cap["movement"]
    assert len(out["inbox"]) == 2 and all(r["processed"] for r in out["inbox"])


def test_t13_authorization_and_competing_last_seat(env):
    e = env
    buy = purchase(e)
    dispatch_one(e.stores, e.clock)
    deliver_one(e.stores)
    settle_one(e.stores, e.clock)
    path = "subscriptions/" + buy["subscription_id"]
    assert e.api.get(path).status_code == 401
    assert e.api.get(path, headers=headers("bob")).status_code == 404
    assert e.api.get(buy["status_url"].removeprefix("/v1/"), headers=headers("bob")).status_code == 404
    assert e.api.get(path, headers=headers("amy")).status_code == 403
    assert decision(e, "bob").status_code == 404

    def roster(actors, rev, who="alice"):
        return e.api.put(
            "workspaces/alpha/active-seats",
            headers=headers(who, str(uuid4()), rev),
            json={"active_member_ids": actors},
        )

    rev = e.api.get(path, headers=headers()).json()["revision"]
    assert roster(["alice", "bob"], rev).status_code == 422
    assert roster(["alice", "amy"], rev, "amy").status_code == 403
    assert roster(["alice", "amy"], rev, "bob").status_code == 404
    assert roster(["alice", "amy"], rev).status_code == 200
    outcomes = race([lambda a=a: roster(["alice", "amy", a], rev + 1) for a in ("ada", "ann")])
    assert sorted(r.status_code for r in outcomes) == [200, 412]
    assert roster(["alice", "amy", "ada", "ann"], rev + 2).status_code == 409
    assert sum(decision(e, a).json()["allowed"] for a in ("alice", "amy", "ada", "ann")) == 3
    with pytest.raises(psycopg.errors.CheckViolation), e.stores.connect() as db:
        db.execute("INSERT INTO seats VALUES ('alpha','unused',4,3)")


def test_settlement_transaction_rollback_and_replay(env):
    e = env
    purchase(e)
    dispatch_one(e.stores, e.clock)
    deliver_one(e.stores)

    def abort(db):
        db.execute("SELECT 1/0")

    with pytest.raises(psycopg.errors.DivisionByZero):
        settle_one(e.stores, e.clock, before_commit=abort)
    state = snapshot(e.stores)
    assert len(state["provider_register"]) == 1
    assert not state["journal"] and not state["licenses"] and not state["seats"]
    assert state["subscriptions"][0]["state"] == "pending" and state["invoices"][0]["state"] == "open"
    assert not state["inbox"][0]["processed"]
    assert not any(row["action"] == "cash_posted" for row in state["audit"])
    assert settle_one(e.stores, e.clock) and not settle_one(e.stores, e.clock)
    state = snapshot(e.stores)
    assert (
        state["invoices"][0]["state"] == "paid" and len(state["licenses"]) == len(state["journal"]) == 1
    )


def test_t17_preview_across_midnight_and_original_anchor(env):
    e = env
    e.now = datetime.fromisoformat("2027-01-30T23:58:00.654321+00:00")
    p = preview(e)
    e.now += timedelta(minutes=3)
    r = post(e, "subscriptions", consent(p), "new-day")
    assert r.status_code == 202
    assert datetime.fromisoformat(r.json()["accepted_at"]) == e.now
    assert datetime.fromisoformat(r.json()["term_end"]) == datetime.fromisoformat(
        "2027-02-28T00:01:00.654321+00:00"
    )
    anchor = snapshot(e.stores)["subscriptions"][0]["accepted"]
    assert boundary(anchor, 2) == datetime.fromisoformat("2027-03-31T00:01:00.654321+00:00")
    assert boundary(anchor.replace(year=2028), 1).day == 29
    p = preview(e, "beta", "bob")
    e.now = datetime.fromisoformat(p["expires_at"])
    assert post(e, "subscriptions", consent(p, "beta"), "expired", "bob").status_code == 410


def test_elapsed_term_posts_cash_without_license(env):
    e = env
    buy = purchase(e)
    dispatch_one(e.stores, e.clock)
    e.now = datetime.fromisoformat(buy["term_end"]) + timedelta(seconds=1)
    deliver_one(e.stores)
    settle_one(e.stores, e.clock)
    out = snapshot(e.stores)
    assert out["subscriptions"][0]["state"] == "expired" and out["invoices"][0]["state"] == "paid"
    assert (
        len(out["journal"]) == len(out["exceptions"]) == 1 and not out["licenses"] and not out["seats"]
    )
    assert out["exceptions"][0]["movement"] == out["provider_register"][0]["movement"]
    assert not decision(e).json()["allowed"]
