"""Run a real loopback HTTP purchase against two new local PostgreSQL databases."""

import argparse
import json
from datetime import datetime
from uuid import uuid4

from backend.core import Stores
from backend.payments import deliver_one, dispatch_one, settle_one
from demo.http import headers, local_http
from demo.setup import provision


def snapshot(stores):
    tables = (
        "subscriptions",
        "invoices",
        "operations",
        "journal",
        "licenses",
        "seats",
        "inbox",
        "exceptions",
        "audit",
    )
    with stores.connect() as db:
        data = {t: db.execute(f"SELECT * FROM {t} ORDER BY 1,2").fetchall() for t in tables}
    with stores.connect("provider") as db:
        data["provider_register"] = db.execute("SELECT * FROM captures ORDER BY operation").fetchall()
    return data


def run(stores):
    provision(stores)
    instant = datetime.fromisoformat("2027-04-30T23:58:30+00:00")

    def clock():
        return instant

    trace = []

    with local_http(stores, clock) as client:

        def http(method, path, status, *, actor="alice", key=None, revision=None, body=None):
            r = client.request(method, path, headers=headers(actor, key, revision), json=body)
            trace.append(
                {
                    "method": method,
                    "path": path,
                    "actor": actor,
                    "status": r.status_code,
                    "body": r.json(),
                }
            )
            assert r.status_code == status, trace[-1]
            return r.json()

        http("GET", "plans", 200)
        preview = http(
            "POST",
            "checkout-previews",
            201,
            key="preview-1",
            body={"workspace_id": "alpha", "offer_version": "starter-v1"},
        )
        instant = datetime.fromisoformat("2027-04-30T23:59:00+00:00")
        consent = {"workspace_id": "alpha", "checkout_id": preview["checkout_id"], "consent": True}
        buy = http("POST", "subscriptions", 202, key="buy-1", body=consent)
        assert http("POST", "subscriptions", 202, key="buy-1", body=consent) == buy
        assert datetime.fromisoformat(buy["term_end"]) == datetime.fromisoformat(
            "2027-05-30T23:59:00+00:00"
        )
        access = "workspaces/alpha/access?capability=export_csv"
        assert not http("GET", access, 200)["allowed"]
        assert dispatch_one(stores, clock)
        before = snapshot(stores)
        assert len(before["provider_register"]) == 1 and not before["journal"] and not before["licenses"]
        capture = before["provider_register"][0]
        event = {
            "operation_id": str(capture["operation"]),
            "event_id": str(capture["event_id"]),
            "movement_id": str(capture["movement"]),
        }
        instant = datetime.fromisoformat("2027-05-01T00:01:00+00:00")
        for code in (202, 200):
            http("POST", "simulator/events", code, actor="simulator", body=event)
        http("POST", "simulator/events", 202, actor="simulator", body=dict(event, event_id=str(uuid4())))
        # Simulate the provider losing its HTTP acknowledgement. Redelivery uses the original ID.
        assert deliver_one(stores)
        while settle_one(stores, clock):
            pass
        assert http("GET", access, 200)["allowed"]
        sub_path = "subscriptions/" + buy["subscription_id"]
        sub = http("GET", sub_path, 200)
        http(
            "PUT",
            "workspaces/alpha/active-seats",
            200,
            key="seat-1",
            revision=sub["revision"],
            body={"active_member_ids": ["alice", "amy", "ada"]},
        )
        http(
            "PUT",
            "workspaces/alpha/active-seats",
            409,
            key="seat-2",
            revision=sub["revision"] + 1,
            body={"active_member_ids": ["alice", "amy", "ada", "ann"]},
        )
        http("GET", sub_path, 404, actor="bob")
        http("GET", sub_path, 403, actor="amy")
        http("GET", buy["status_url"].removeprefix("/v1/"), 200)
        after = snapshot(stores)
        assert [
            len(after[t]) for t in ("provider_register", "journal", "invoices", "licenses", "seats")
        ] == [1, 1, 1, 1, 3]
        assert (
            after["journal"][0]["movement"] == capture["movement"]
            and after["journal"][0]["cents"] == 1900
        )
    return {
        "run": stores.run,
        "business_clock": "controlled UTC",
        "http": trace,
        "before_local_settlement": before,
        "after_replayed_delivery": after,
    }


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--run", default="demo_" + uuid4().hex[:12])
    print(json.dumps(run(Stores(p.parse_args().run)), default=str, indent=2))
