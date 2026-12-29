"""Local HTTP walkthrough with two independent cash registers and replay."""

import argparse
import json
from datetime import datetime, timedelta
from uuid import uuid4

from backend.core import Stores
from backend.payments import deliver_one, dispatch_one, settle_one
from demo.gate1 import snapshot
from demo.http import headers, local_http
from demo.setup import provision


def records(stores):
    result = snapshot(stores)
    with stores.connect() as db:
        result["quotes"] = db.execute("SELECT * FROM upgrade_quotes ORDER BY priced_at,id").fetchall()
        result["license_history"] = db.execute(
            "SELECT * FROM license_history ORDER BY superseded_at"
        ).fetchall()
    with stores.connect("provider") as db:
        result["provider_declines"] = db.execute(
            "SELECT * FROM declines ORDER BY declined_at"
        ).fetchall()
    return result


def run(stores):
    provision(stores)
    now = datetime.fromisoformat("2027-04-30T23:59:00+00:00")

    def clock():
        return now

    trace = {"run": stores.run, "http": []}
    with local_http(stores, clock) as client:

        def http(method, path, status, body=None, key=None, revision=None, actor="alice"):
            r = client.request(method, path, headers=headers(actor, key, revision), json=body)
            trace["http"].append(
                {
                    "method": method,
                    "path": path,
                    "actor": actor,
                    "status": r.status_code,
                    "body": r.json(),
                }
            )
            assert r.status_code == status, trace["http"][-1]
            return r.json()

        preview = http(
            "POST",
            "checkout-previews",
            201,
            {"workspace_id": "alpha", "offer_version": "starter-v1"},
            "preview",
        )
        base = http(
            "POST",
            "subscriptions",
            202,
            {"workspace_id": "alpha", "checkout_id": preview["checkout_id"], "consent": True},
            "purchase",
        )
        assert dispatch_one(stores, clock) and deliver_one(stores) and settle_one(stores, clock)
        sub = "subscriptions/" + base["subscription_id"]
        seats = "workspaces/alpha/active-seats"
        three = ["alice", "amy", "ada"]
        four = [*three, "ann"]
        revision = http("GET", sub, 200)["revision"]
        http("PUT", seats, 200, {"active_member_ids": three}, "roster", revision)

        now = datetime.fromisoformat("2027-05-15T23:58:59+00:00")
        offer = {"target_offer": "professional-v1"}
        earlier = http("POST", sub + "/quotes", 201, offer, "before-boundary")
        assert earlier["amount_cents"] == 1600
        now += timedelta(seconds=1)
        http("POST", sub + "/plan-changes", 410, {"quote_id": earlier["id"], "consent": True}, "expired")
        quote = http("POST", sub + "/quotes", 201, offer, "at-boundary")
        assert (
            quote["remaining_days"] == 15 and quote["total_days"] == 30 and quote["amount_cents"] == 1500
        )
        body = {"quote_id": quote["id"], "consent": True}
        receipt = http("POST", sub + "/plan-changes", 202, body, "accept")
        assert http("POST", sub + "/plan-changes", 202, body, "accept") == receipt
        trace["before_adjustment_capture"] = records(stores)
        assert dispatch_one(stores, clock)
        trace["provider_captured_before_settlement"] = records(stores)
        pending = http("GET", sub, 200)
        assert pending["plan"] == "starter-v1"
        http("PUT", seats, 409, {"active_member_ids": four}, "four-before", pending["revision"])
        # One billing day has elapsed. The accepted quote remains binding.
        now += timedelta(days=1, minutes=1)
        assert deliver_one(stores)
        capture = next(
            r
            for r in trace["provider_captured_before_settlement"]["provider_register"]
            if str(r["operation"]) == receipt["operation_id"]
        )
        event = {
            "operation_id": receipt["operation_id"],
            "movement_id": str(capture["movement"]),
            "event_id": str(capture["event_id"]),
        }
        http("POST", "simulator/events", 200, event, actor="simulator")
        http("POST", "simulator/events", 202, dict(event, event_id=str(uuid4())), actor="simulator")
        while settle_one(stores, clock):
            pass
        after = http("GET", sub, 200)
        assert after["plan"] == "professional-v1" and after["term_end"] == pending["term_end"]
        trace["after_settlement_before_roster_edit"] = records(stores)
        http("PUT", seats, 200, {"active_member_ids": four}, "four-after", after["revision"])
        assert http("GET", "workspaces/alpha/access?capability=export_csv", 200, actor="ann")["allowed"]
        trace["final"] = records(stores)
        final = trace["final"]
        assert sum(r["cents"] for r in final["journal"]) == 3400
        assert {r["movement"] for r in final["journal"]} == {
            r["movement"] for r in final["provider_register"]
        }
        assert len(final["journal"]) == len(final["provider_register"]) == 2 and len(final["seats"]) == 4
        assert final["license_history"][0]["plan"] == "starter-v1" and final["licenses"][0]["cap"] == 10
    return trace


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", default="up_" + uuid4().hex[:12])
    print(json.dumps(run(Stores(parser.parse_args().run)), indent=2, default=str))
