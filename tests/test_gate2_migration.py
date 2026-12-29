"""Apply Gate 2 to the signed-off Gate 1 walkthrough's paid financial rows."""

import json
from datetime import datetime
from uuid import uuid4

from psycopg import sql
from psycopg.types.json import Jsonb

from backend.core import ROOT, Stores
from demo.gate1 import snapshot
from demo.http import headers, local_http
from demo.migrate import migrate
from demo.setup import provision


def import_rows(db, table, rows):
    # All rows are from the repository's synthetic prior-version evidence.
    name = sql.Identifier(table)
    db.execute(
        sql.SQL(
            "INSERT INTO {} OVERRIDING SYSTEM VALUE SELECT * FROM jsonb_populate_recordset(NULL::{}, %s)"
        ).format(name, name),
        (Jsonb(rows),),
    )


def test_paid_gate1_rows_survive_repeatable_upgrade_migration():
    stores = Stores("migration_" + uuid4().hex[:12])
    provision(stores, gate1_only=True)
    evidence = json.loads((ROOT / "evidence/walkthrough.json").read_text())
    old = evidence["after_replayed_delivery"]
    preview = evidence["http"][1]["body"]
    with stores.connect() as db:
        db.execute(
            "INSERT INTO previews VALUES (%s,'alpha','alice',%s,%s,%s)",
            (
                preview["checkout_id"],
                preview["offer_version"],
                preview["previewed_at"],
                preview["expires_at"],
            ),
        )
        for table in (
            "subscriptions",
            "invoices",
            "operations",
            "inbox",
            "journal",
            "licenses",
            "seats",
            "audit",
        ):
            import_rows(db, table, old[table])
        db.execute(
            "SELECT setval(pg_get_serial_sequence('audit','sequence'),(SELECT max(sequence) FROM audit))"
        )
    with stores.connect("provider") as db:
        import_rows(db, "captures", old["provider_register"])
        db.execute("INSERT INTO deliveries SELECT event_id,true FROM captures")
    before = snapshot(stores)
    migrate(stores)
    migrate(stores)
    after = snapshot(stores)
    for table, rows in before.items():
        assert len(after[table]) == len(rows)
        for original, migrated in zip(rows, after[table], strict=True):
            assert all(migrated[column] == value for column, value in original.items())
    assert after["invoices"][0]["quote"] is None
    with local_http(stores, lambda: datetime.fromisoformat("2027-05-15T23:59:00+00:00")) as api:
        sub = old["subscriptions"][0]["id"]
        assert api.get("workspaces/alpha/access?capability=export_csv", headers=headers("amy")).json()[
            "allowed"
        ]
        q = api.post(
            f"subscriptions/{sub}/quotes",
            headers=headers(key="migrated"),
            json={"target_offer": "professional-v1"},
        )
        assert q.status_code == 201 and q.json()["amount_cents"] == 1500
