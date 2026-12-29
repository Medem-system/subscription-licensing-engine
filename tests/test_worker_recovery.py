"""Controlled process loss between independent PostgreSQL commits."""

import json
import os
import selectors
import signal
import subprocess
import sys
import time
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

from backend.core import ROOT, Stores, utc_now
from demo.gate1 import snapshot
from demo.http import headers, local_http
from demo.setup import provision


@contextmanager
def probe(stores, *checkpoints):
    with subprocess.Popen(
        [sys.executable, "-m", "tests.worker_probe", stores.run, *checkpoints],
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        try:
            yield child
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)


def at(child, checkpoint):
    with selectors.DefaultSelector() as selector:
        selector.register(child.stdout, selectors.EVENT_READ)
        assert selector.select(15), f"Worker did not reach {checkpoint}"
        assert child.stdout.readline().strip() == checkpoint


def resume(child):
    child.stdin.write("continue\n")
    child.stdin.flush()


def kill(child):
    child.kill()
    assert child.wait(timeout=10) == -signal.SIGKILL
    return {"pid": child.pid, "returncode": child.returncode, "signal": "SIGKILL"}


def drain(stores):
    with subprocess.Popen([sys.executable, "-m", "backend.worker", stores.run], cwd=ROOT) as child:
        try:
            assert child.wait(timeout=15) == 0
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()
        return {"pid": child.pid, "returncode": child.returncode}


def read_state(stores):
    state = snapshot(stores)
    with stores.connect("provider") as db:
        state["deliveries"] = db.execute("SELECT * FROM deliveries ORDER BY event_id").fetchall()
    with stores.connect() as db:
        state["observed_at"] = db.execute("SELECT clock_timestamp() AS t").fetchone()["t"]
    return state


def start_purchase():
    stores = Stores("crash_" + uuid4().hex[:12])
    provision(stores)
    with local_http(stores, utc_now) as api:
        preview = api.post(
            "checkout-previews",
            headers=headers(key="preview"),
            json={"workspace_id": "alpha", "offer_version": "starter-v1"},
        )
        assert preview.status_code == 201
        purchase = api.post(
            "subscriptions",
            headers=headers(key="purchase"),
            json={
                "workspace_id": "alpha",
                "checkout_id": preview.json()["checkout_id"],
                "consent": True,
            },
        )
        assert purchase.status_code == 202
    return stores, {"run": stores.run, "purchase_receipt": purchase.json()}


def single(rows):
    (row,) = rows
    return row


def assert_pending(state, receipt):
    op = single(state["operations"])
    assert str(op["id"]) == receipt["operation_id"] and op["state"] == "queued"
    assert (
        single(state["subscriptions"])["state"] == "pending"
        and single(state["invoices"])["state"] == "open"
    )
    assert not state["journal"] and not state["licenses"] and not state["seats"]
    assert [a["action"] for a in state["audit"]] == [
        "checkout_preview",
        "terms_accepted",
        "purchase_queued",
    ]
    return op


def assert_unacked(state, receipt):
    op = assert_pending(state, receipt)
    cap = single(state["provider_register"])
    assert cap["operation"] == op["id"] and (cap["cents"], cap["currency"]) == (1900, "EUR")
    assert single(state["deliveries"]) == {"event_id": cap["event_id"], "acknowledged": False}
    return cap


def wait_for_lease(stores, until):
    with stores.connect() as db:
        remaining = db.execute(
            "SELECT extract(epoch FROM %s::timestamptz-clock_timestamp()) AS s", (until,)
        ).fetchone()["s"]
    if remaining > 0:
        time.sleep(float(remaining) + 0.02)


def finish(stores, case, trace, *, before_deadline=None):
    state = trace["settled"] = read_state(stores)
    if before_deadline is not None:
        assert state["observed_at"] < before_deadline
    cap = single(state["provider_register"])
    assert state["provider_register"] == trace["after_capture_kill"]["provider_register"]
    op = single(state["operations"])
    assert str(op["id"]) == trace["purchase_receipt"]["operation_id"]
    assert op["state"] == "settled" and op["lease_until"] is None
    journal = single(state["journal"])
    grant = single(state["licenses"])
    assert cap["operation"] == journal["operation"] == op["id"]
    assert cap["movement"] == journal["movement"] == grant["movement"]
    assert (journal["cents"], journal["currency"]) == (1900, "EUR")
    invoice = single(state["invoices"])
    subscription = single(state["subscriptions"])
    assert journal["invoice"] == invoice["id"] == op["invoice"] and invoice["state"] == "paid"
    assert invoice["subscription"] == grant["subscription"] == subscription["id"]
    assert subscription["state"] == "active" and grant["ends"] == subscription["term_end"]
    assert grant["cap"] == 3 and single(state["seats"])["actor"] == "alice"
    assert single(state["inbox"]) == {
        "event_id": cap["event_id"],
        "movement": cap["movement"],
        "operation": op["id"],
        "processed": True,
    }
    assert single(state["deliveries"]) == {"event_id": cap["event_id"], "acknowledged": True}
    assert not state["exceptions"]
    assert Counter(row["action"] for row in state["audit"]) == {
        "checkout_preview": 1,
        "terms_accepted": 1,
        "purchase_queued": 1,
        "cash_posted": 1,
        "license_issued": 1,
    }
    refs = {row["action"]: row["ref"] for row in state["audit"]}
    assert refs["cash_posted"] == str(cap["movement"]) and refs["license_issued"] == str(
        subscription["id"]
    )
    trace["empty_drain"] = drain(stores)
    after = read_state(stores)
    assert all(after[k] == state[k] for k in state if k != "observed_at")
    trace["after_empty_drain"] = after
    if destination := os.environ.get("GATE1_RECOVERY_EVIDENCE"):
        folder = Path(destination)
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f"{case}.json").open("x") as output:
            json.dump(trace, output, indent=2, default=str)
            output.write("\n")


def test_capture_commit_crash_then_expired_lease_redispatch():
    stores, trace = start_purchase()
    with probe(stores, "lease_committed", "capture_committed") as first:
        at(first, "lease_committed")
        held = trace["leased_before_capture"] = read_state(stores)
        op = assert_pending(held, trace["purchase_receipt"])
        assert not held["provider_register"] and not held["deliveries"] and not held["inbox"]
        until = op["lease_until"]
        trace["drain_during_lease"] = drain(stores)
        skipped = trace["after_early_exit"] = read_state(stores)
        assert skipped["observed_at"] < until
        assert all(skipped[k] == held[k] for k in held if k != "observed_at")
        resume(first)
        at(first, "capture_committed")
        trace["capture_kill"] = kill(first)
    crash = trace["after_capture_kill"] = read_state(stores)
    assert_unacked(crash, trace["purchase_receipt"])
    assert not crash["inbox"] and crash["observed_at"] < until
    wait_for_lease(stores, until)
    expired = trace["lease_expired"] = read_state(stores)
    assert single(expired["operations"])["lease_until"] == until <= expired["observed_at"]
    with probe(stores, "capture_committed") as second:
        at(second, "capture_committed")
        retried = trace["after_redispatch"] = read_state(stores)
        assert_unacked(retried, trace["purchase_receipt"])
        assert single(retried["operations"])["lease_until"] > until
        assert retried["provider_register"] == crash["provider_register"]
        resume(second)
        assert second.wait(timeout=15) == 0
        trace["recovery_worker"] = {"pid": second.pid, "returncode": second.returncode}
    finish(stores, "capture", trace)


def test_inbox_commit_crash_then_same_event_redelivery():
    stores, trace = start_purchase()
    # Chain the two crash windows to exercise delivery while the dispatch lease is live.
    with probe(stores, "capture_committed") as first:
        at(first, "capture_committed")
        trace["capture_kill"] = kill(first)
    crash = trace["after_capture_kill"] = read_state(stores)
    cap = assert_unacked(crash, trace["purchase_receipt"])
    assert not crash["inbox"]
    until = single(crash["operations"])["lease_until"]
    with probe(stores, "inbox_committed") as second:
        at(second, "inbox_committed")
        trace["inbox_kill"] = kill(second)
    saved = trace["after_inbox_kill"] = read_state(stores)
    assert saved["observed_at"] < until and single(saved["operations"])["lease_until"] == until
    assert assert_unacked(saved, trace["purchase_receipt"]) == cap
    assert single(saved["inbox"]) == {
        "event_id": cap["event_id"],
        "operation": cap["operation"],
        "movement": cap["movement"],
        "processed": False,
    }
    trace["recovery_worker"] = drain(stores)
    finish(stores, "inbox", trace, before_deadline=until)
