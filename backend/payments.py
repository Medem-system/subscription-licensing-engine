"""Durable purchase dispatch, independent simulator register and settlement."""

from . import simulator, upgrades
from .core import audit, reject


def dispatch_one(stores, clock):
    # Use database wall time for lease recovery, independent of the business clock.
    with stores.connect() as db:
        op = db.execute("""SELECT o.id,i.cents,i.currency,i.quote,i.id AS invoice,s.workspace
                           FROM operations o JOIN invoices i ON i.id=o.invoice
                           JOIN subscriptions s ON s.id=i.subscription
                           WHERE o.state='queued' AND (lease_until IS NULL OR lease_until<=clock_timestamp())
                           ORDER BY o.id LIMIT 1 FOR UPDATE OF o SKIP LOCKED""").fetchone()
        if not op:
            return False
        db.execute(
            "UPDATE operations SET lease_until=clock_timestamp()+interval '10 seconds' WHERE id=%s",
            (op["id"],),
        )
    with stores.connect("provider") as provider:
        confirmed = simulator.capture(provider, op, clock)
    with stores.connect() as db:
        if not confirmed:
            db.execute("SELECT id FROM workspaces WHERE id=%s FOR UPDATE", (op["workspace"],))
            changed = db.execute(
                "UPDATE operations SET state='declined',lease_until=NULL WHERE id=%s AND state='queued'",
                (op["id"],),
            )
            if changed.rowcount:
                db.execute("UPDATE invoices SET state='declined' WHERE id=%s", (op["invoice"],))
                audit(db, op["workspace"], "adapter", "upgrade_declined", op["id"], clock())
            return True
        db.execute(
            "UPDATE operations SET state='submitted',lease_until=NULL WHERE id=%s AND state='queued'",
            (op["id"],),
        )
    return True


def verified_capture(stores, operation, movement):
    with stores.connect("provider") as provider:
        record = provider.execute(
            "SELECT * FROM captures WHERE operation=%s AND movement=%s", (operation, movement)
        ).fetchone()
    if not record:
        reject(409, "unverified_provider_movement")
    return record


def receive(stores, event_id, operation, movement):
    verified_capture(stores, operation, movement)
    with stores.connect() as db:
        new = db.execute(
            """INSERT INTO inbox(event_id,operation,movement) VALUES (%s,%s,%s)
                            ON CONFLICT DO NOTHING RETURNING event_id""",
            (event_id, operation, movement),
        ).fetchone()
        saved = db.execute(
            "SELECT operation,movement FROM inbox WHERE event_id=%s", (event_id,)
        ).fetchone()
        if (saved["operation"], saved["movement"]) != (operation, movement):
            reject(409, "event_conflict")
    return bool(new)


def deliver_one(stores):
    with stores.connect("provider") as provider:
        delivery = provider.execute("""SELECT c.* FROM captures c JOIN deliveries d USING(event_id)
                                      WHERE NOT d.acknowledged LIMIT 1""").fetchone()
    if not delivery:
        return False
    receive(stores, delivery["event_id"], delivery["operation"], delivery["movement"])
    with stores.connect("provider") as provider:
        provider.execute(
            "UPDATE deliveries SET acknowledged=true WHERE event_id=%s", (delivery["event_id"],)
        )
    return True


def settle_one(stores, clock, before_commit=None):
    """The optional callable is an in-process test checkpoint, never an HTTP parameter."""
    with stores.connect() as db:
        event = db.execute("""SELECT * FROM inbox WHERE NOT processed ORDER BY event_id
                              LIMIT 1 FOR UPDATE SKIP LOCKED""").fetchone()
        if not event:
            return False
        record = verified_capture(stores, event["operation"], event["movement"])
        bill = db.execute(
            """SELECT s.id AS subscription,s.workspace,i.plan,s.term_end,i.quote,i.id AS invoice,
                                    i.cents,i.currency,p.cap FROM operations o JOIN invoices i ON i.id=o.invoice
                             JOIN subscriptions s ON s.id=i.subscription JOIN plans p ON p.version=i.plan
                             WHERE o.id=%s""",
            (record["operation"],),
        ).fetchone()
        db.execute("SELECT id FROM workspaces WHERE id=%s FOR UPDATE", (bill["workspace"],))
        if (record["cents"], record["currency"]) != (bill["cents"], bill["currency"]):
            reject(409, "provider_amount_mismatch")
        movement, op, ws = record["movement"], record["operation"], bill["workspace"]
        now = clock()
        prior = db.execute("SELECT movement FROM journal WHERE operation=%s", (op,)).fetchone()
        if prior:
            if prior["movement"] != movement:
                reject(409, "movement_conflict")
            audit(db, ws, "adapter", "duplicate_effect_suppressed", event["event_id"], now)
        else:
            db.execute(
                "INSERT INTO journal VALUES (%s,%s,%s,%s,%s,%s)",
                (
                    movement,
                    op,
                    bill["invoice"],
                    record["cents"],
                    record["currency"],
                    record["captured_at"],
                ),
            )
            db.execute("UPDATE invoices SET state='paid' WHERE id=%s", (bill["invoice"],))
            db.execute("UPDATE operations SET state='settled',lease_until=NULL WHERE id=%s", (op,))
            expired = now >= bill["term_end"]
            db.execute(
                "UPDATE subscriptions SET state=%s WHERE id=%s",
                ("expired" if expired else "active", bill["subscription"]),
            )
            if expired:
                db.execute(
                    "INSERT INTO exceptions(movement,reason) VALUES (%s,'term_elapsed_before_activation')",
                    (movement,),
                )
            elif bill["quote"]:
                upgrades.activate(db, bill, movement, now)
            else:
                db.execute(
                    "INSERT INTO licenses VALUES (%s,%s,%s,%s,%s,%s,%s)",
                    (
                        ws,
                        bill["subscription"],
                        bill["plan"],
                        movement,
                        bill["cap"],
                        now,
                        bill["term_end"],
                    ),
                )
                db.execute(
                    """INSERT INTO seats SELECT workspace,actor,1,%s FROM members
                              WHERE workspace=%s AND role='owner'""",
                    (bill["cap"], ws),
                )
            db.execute("UPDATE workspaces SET revision=revision+1 WHERE id=%s", (ws,))
            audit(db, ws, "adapter", "cash_posted", movement, now)
            audit(
                db,
                ws,
                "adapter",
                "expired_cash_exception" if expired else "license_issued",
                bill["subscription"],
                now,
            )
        db.execute("UPDATE inbox SET processed=true WHERE event_id=%s", (event["event_id"],))
        if before_commit is not None:
            before_commit(db)
    return True
